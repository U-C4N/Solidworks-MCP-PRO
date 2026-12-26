"""A bounded, drainable COM apartment with explicit thread ownership.

A watchdog thread marks the worker ``stalled`` when the running call outlives its
budget. While stalled, queued-but-unstarted work and new submissions fail fast with
NATIVE_WORKER_STALLED; the running call is never interrupted.
"""
from __future__ import annotations

from concurrent.futures import Future
import math
import os
from os import environ
from queue import Empty, Full, Queue
import threading
import time
from typing import Callable

from . import dialogs, message_filter
from .errors import CadError

DEFAULT_STALL_SECONDS = 300.0
_STALL_ENV = "SOLIDWORKS_MCP_PRO_STALL_SECONDS"
_WATCHDOG_INTERVAL_S = 0.05
_DIALOG_PROBE_INTERVAL_S = 1.0
_STALLED_JOIN_S = 2.0

_local = threading.local()


def _positive_seconds(value) -> float | None:
    if type(value) is bool or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and value > 0 else None


def _resolve_budget(stall_seconds) -> float:
    if stall_seconds is not None:
        budget = _positive_seconds(stall_seconds)
        if budget is None:
            raise CadError("INVALID_STALL_SECONDS", "Stall budget must be a positive number of seconds.",
                           stall_seconds=stall_seconds)
        return budget
    raw = environ.get(_STALL_ENV, "").strip()
    if raw:
        try:
            budget = _positive_seconds(float(raw))
        except ValueError:
            budget = None
        if budget is not None:
            return budget
    return DEFAULT_STALL_SECONDS


def annotate_current(*, label: str | None = None, budget_s: float | None = None) -> None:
    """Name the running native call and/or announce its own stall budget.

    Only effective on a StaWorker thread; elsewhere it does nothing.
    """
    worker = getattr(_local, "worker", None)
    if worker is None:
        return None
    worker._annotate(label, budget_s)
    return None


class _Running:
    __slots__ = ("started", "label", "budget")

    def __init__(self, budget: float):
        self.started = time.monotonic()
        self.label = None
        self.budget = budget


class StaWorker:
    def __init__(self, factory: Callable, *, capacity: int = 128, stall_seconds: float | None = None,
                 dialog_probe=None):
        if type(capacity) is not int or capacity <= 0:
            raise CadError("INVALID_QUEUE_CAPACITY", "Native queue capacity must be a positive integer.")
        self._budget = _resolve_budget(stall_seconds)
        self._dialog_probe = dialog_probe
        self._queue = Queue(maxsize=capacity)
        self._closing = False
        self._closed = False
        self._state_lock = threading.Lock()
        self._current: _Running | None = None
        self._stalled = False
        self._dialogs: list = []
        self._watchdog_stop = threading.Event()
        self._ready = Future()
        self._thread = threading.Thread(target=self._run, args=(factory,), name="PRO native CAD STA", daemon=True)
        self._thread.start()
        self.session = self._ready.result(timeout=20)
        self._watchdog = threading.Thread(target=self._watch, name="PRO native CAD watchdog", daemon=True)
        self._watchdog.start()

    @property
    def thread_id(self):
        return self._thread.ident

    # -- STA thread -------------------------------------------------------------------
    def _install_filter(self):
        try:
            uninstall = message_filter.install()
        except Exception:
            return None
        return uninstall if callable(uninstall) else None

    @staticmethod
    def _uninstall_filter(uninstall):
        if uninstall is not None:
            try:
                uninstall()
            except Exception:
                pass

    def _run(self, factory):
        _local.worker = self
        pythoncom = None
        initialized = False
        uninstall_filter = None
        try:
            if os.name == "nt":
                import pythoncom
                pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
                initialized = True
                uninstall_filter = self._install_filter()
            session = factory()
            self._ready.set_result(session)
        except BaseException as exc:
            self._ready.set_exception(exc)
            self._uninstall_filter(uninstall_filter)
            if initialized:
                pythoncom.CoUninitialize()
            with self._state_lock:
                self._closed = True
            return
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.03)
                except Empty:
                    if pythoncom is not None:
                        pythoncom.PumpWaitingMessages()
                    continue
                if item is None:
                    self._queue.task_done()
                    break
                future, function = item
                try:
                    if future.set_running_or_notify_cancel():
                        with self._state_lock:
                            self._current = _Running(self._budget)
                        value = error = None
                        try:
                            value = function()
                        except BaseException as exc:
                            error = exc
                        # A caller that wakes up on this future may submit at
                        # once; it must not still find its own call stalled.
                        with self._state_lock:
                            self._current = None
                            self._stalled = False
                            self._dialogs = []
                        if error is not None:
                            future.set_exception(error)
                        else:
                            future.set_result(value)
                        value = error = None
                finally:
                    self._queue.task_done()
                if pythoncom is not None:
                    pythoncom.PumpWaitingMessages()
        finally:
            try:
                session.dispose()
            finally:
                self._uninstall_filter(uninstall_filter)
                if pythoncom is not None:
                    pythoncom.CoUninitialize()
                with self._state_lock:
                    self._closed = True

    def _annotate(self, label, budget_s):
        budget = None
        if budget_s is not None:
            budget = _positive_seconds(budget_s)
            if budget is None:
                raise CadError("INVALID_STALL_SECONDS", "Announced call budget must be a positive number of seconds.",
                               budget_s=budget_s)
        with self._state_lock:
            current = self._current
            if current is None:
                return
            if label is not None:
                current.label = str(label)
            if budget is not None:
                current.budget = budget

    # -- watchdog thread -----------------------------------------------------------------
    def _stall_error(self, current: _Running | None) -> CadError:
        details = {"retryable": True, "mutation_started": False}
        if current is not None:
            details.update(current_label=current.label, budget_s=current.budget,
                           current_for_s=round(time.monotonic() - current.started, 3))
        return CadError("NATIVE_WORKER_STALLED",
                        "The native CAD worker is stalled on a long-running call; this work was not started. "
                        "Check SOLIDWORKS for an open dialog, then retry.", **details)

    def _drain_queued_locked(self) -> list:
        """Remove unstarted work (keeping the shutdown sentinel); caller holds _state_lock."""
        queue = self._queue
        with queue.mutex:
            kept, removed = [], []
            for item in queue.queue:
                (kept if item is None else removed).append(item)
            if not removed:
                return []
            queue.queue.clear()
            queue.queue.extend(kept)
            queue.unfinished_tasks -= len(removed)
            if queue.unfinished_tasks <= 0:
                queue.all_tasks_done.notify_all()
            queue.not_full.notify(len(removed))
        return removed

    def _watch(self):
        last_probe = None
        while not self._watchdog_stop.wait(_WATCHDOG_INTERVAL_S):
            removed = []
            error = None
            with self._state_lock:
                if self._closed:
                    return
                current = self._current
                if current is not None and not self._stalled \
                        and time.monotonic() - current.started > current.budget:
                    self._stalled = True
                    last_probe = None
                    removed = self._drain_queued_locked()
                    error = self._stall_error(current)
                stalled = self._stalled
            for future, _function in removed:
                if future.set_running_or_notify_cancel():
                    future.set_exception(error)
            if not stalled:
                last_probe = None
                continue
            now = time.monotonic()
            if last_probe is not None and now - last_probe < _DIALOG_PROBE_INTERVAL_S:
                continue
            last_probe = now
            found = self._probe_dialogs()
            with self._state_lock:
                if self._stalled and self._current is current:
                    self._dialogs = found

    def _probe_dialogs(self) -> list:
        probe = self._dialog_probe or dialogs.find_blocking_dialogs
        try:
            found = probe()
        except Exception:
            return []
        return list(found) if isinstance(found, (list, tuple)) else []

    # -- caller threads -------------------------------------------------------------------
    def health(self) -> dict:
        with self._state_lock:
            current = self._current
            if self._stalled:
                state = "stalled"
            elif current is not None:
                state = "busy"
            elif self._closing or self._closed:
                state = "closed"
            else:
                state = "idle"
            with self._queue.mutex:
                queued = sum(1 for item in self._queue.queue if item is not None)
            return {
                "state": state,
                "current_label": current.label if current is not None else None,
                "current_for_s": round(time.monotonic() - current.started, 3) if current is not None else None,
                "budget_s": current.budget if current is not None else self._budget,
                "queued": queued,
                "dialogs": list(self._dialogs) if self._stalled else [],
            }

    def submit(self, function: Callable) -> Future:
        future = Future()
        with self._state_lock:
            if self._closing:
                future.set_exception(CadError("WORKER_CLOSED", "The native worker is shutting down.",
                                              mutation_started=False))
                return future
            if self._stalled:
                future.set_exception(self._stall_error(self._current))
                return future
            try:
                self._queue.put_nowait((future, function))
            except Full:
                future.set_exception(CadError("NATIVE_QUEUE_FULL", "Native work queue is full; inspect running operations.",
                                              mutation_started=False))
        return future

    def shutdown(self):
        """Drain and join the worker; a stalled one is abandoned after a short wait.

        Its thread is a daemon and still disposes the session once its call returns.
        """
        if threading.get_ident() == self._thread.ident:
            raise CadError("WORKER_SHUTDOWN_CONTEXT", "Drain and close the native worker from its owning application thread.")
        with self._state_lock:
            if self._closing:
                return
            self._closing = True
        # Shutdown is called only after the application has drained its jobs.
        self._queue.put(None)
        give_up_at = None
        while self._thread.is_alive():
            self._thread.join(_WATCHDOG_INTERVAL_S)
            with self._state_lock:
                stalled = self._stalled
            if not stalled:
                give_up_at = None
            elif give_up_at is None:
                give_up_at = time.monotonic() + _STALLED_JOIN_S
            elif time.monotonic() >= give_up_at:
                break
        self._watchdog_stop.set()
