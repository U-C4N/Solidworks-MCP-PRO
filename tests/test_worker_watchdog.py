"""STA watchdog: stall detection, fast failure, dialog reporting, message filter lifetime."""
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from solidworks_mcp_pro.backend import NativeBackend
from solidworks_mcp_pro.native import dialogs, runtime
from solidworks_mcp_pro.native import worker as worker_module
from solidworks_mcp_pro.native.dialogs import find_solidworks_processes
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.worker import StaWorker, annotate_current
from test_independent_worker import Apartment, OwnedSession


@pytest.fixture
def apartment(monkeypatch):
    fake = Apartment()
    monkeypatch.setitem(sys.modules, "pythoncom", fake)
    monkeypatch.setattr(worker_module, "os", SimpleNamespace(name="nt"))
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_STALL_SECONDS", raising=False)
    return fake


@pytest.fixture
def filter_calls(apartment, monkeypatch):
    def install(**kwargs):
        apartment.calls.append(("filter_install", threading.get_ident()))

        def uninstall():
            apartment.calls.append(("filter_uninstall", threading.get_ident()))

        return uninstall

    monkeypatch.setattr(worker_module.message_filter, "install", install)
    return apartment.calls


def wait_for(predicate, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_fresh_worker_is_idle(filter_calls):
    worker = StaWorker(OwnedSession)
    try:
        health = worker.health()
        assert health["state"] == "idle"
        assert health["queued"] == 0
        assert health["current_label"] is None
        assert health["dialogs"] == []
        assert health["budget_s"] == 300.0
    finally:
        worker.shutdown()
    assert worker.health()["state"] == "closed"


def test_default_dialog_probe_is_find_blocking_dialogs(filter_calls, monkeypatch):
    probed = []

    def recorder(**kwargs):
        probed.append(kwargs)
        return [{"title": "SOLIDWORKS", "class": "#32770", "pid": 1}]

    monkeypatch.setattr(dialogs, "find_blocking_dialogs", recorder)
    release = threading.Event()
    worker = StaWorker(OwnedSession, stall_seconds=0.2)
    try:
        worker.submit(lambda: release.wait(5))
        assert wait_for(lambda: worker.health()["dialogs"] != [])
        assert probed
        assert worker.health()["dialogs"] == [{"title": "SOLIDWORKS", "class": "#32770", "pid": 1}]
    finally:
        release.set()
        worker.shutdown()


def test_stall_fails_new_and_queued_work_and_recovers(filter_calls):
    release = threading.Event()
    started = threading.Event()
    ran = []
    worker = StaWorker(OwnedSession, stall_seconds=0.2, dialog_probe=lambda: [])

    def slow():
        annotate_current(label="slow")
        started.set()
        assert release.wait(10)
        return "slow done"

    try:
        blocking = worker.submit(slow)
        assert started.wait(2)
        queued = worker.submit(lambda: ran.append("queued"))
        assert worker.health()["state"] == "busy"
        assert worker.health()["queued"] == 1
        assert wait_for(lambda: worker.health()["state"] == "stalled")
        health = worker.health()
        assert health["current_label"] == "slow"
        assert health["current_for_s"] >= 0.2
        assert health["queued"] == 0

        with pytest.raises(CadError) as queued_error:
            queued.result(timeout=2)
        assert queued_error.value.code == "NATIVE_WORKER_STALLED"
        assert queued_error.value.details["retryable"] is True
        assert queued_error.value.details["mutation_started"] is False

        refused = worker.submit(lambda: ran.append("refused"))
        with pytest.raises(CadError) as refused_error:
            refused.result(timeout=2)
        assert refused_error.value.code == "NATIVE_WORKER_STALLED"
        assert refused_error.value.details["retryable"] is True
        assert refused_error.value.details["mutation_started"] is False

        release.set()
        assert blocking.result(timeout=2) == "slow done"
        assert wait_for(lambda: worker.health()["state"] == "idle")
        assert worker.submit(lambda: "fresh").result(timeout=2) == "fresh"
        assert ran == []
    finally:
        release.set()
        worker.shutdown()


def test_announced_budget_keeps_long_call_busy(filter_calls):
    states = []
    worker = StaWorker(OwnedSession, stall_seconds=0.2, dialog_probe=lambda: [])

    def long_call():
        annotate_current(label="visualize", budget_s=5)
        deadline = time.monotonic() + 0.6
        while time.monotonic() < deadline:
            states.append(worker.health()["state"])
            time.sleep(0.02)
        return worker.health()["budget_s"]

    try:
        assert worker.submit(long_call).result(timeout=5) == 5.0
        assert states and set(states) == {"busy"}
    finally:
        worker.shutdown()


def test_dialog_probe_runs_only_while_stalled(filter_calls):
    probed = []
    release = threading.Event()

    def probe():
        probed.append("called")
        return [{"title": "Rebuild Errors", "class": "#32770", "pid": 9}]

    worker = StaWorker(OwnedSession, stall_seconds=0.2, dialog_probe=probe)
    try:
        time.sleep(0.3)
        assert probed == []
        blocking = worker.submit(lambda: release.wait(5))
        time.sleep(0.1)
        assert probed == []
        assert wait_for(lambda: worker.health()["dialogs"] != [])
        assert worker.health()["dialogs"] == [{"title": "Rebuild Errors", "class": "#32770", "pid": 9}]
        release.set()
        blocking.result(timeout=2)
        assert wait_for(lambda: worker.health()["state"] == "idle")
        assert worker.health()["dialogs"] == []
        count = len(probed)
        time.sleep(0.3)
        assert len(probed) == count
    finally:
        release.set()
        worker.shutdown()


def test_raising_dialog_probe_reports_no_dialogs(filter_calls):
    release = threading.Event()
    called = threading.Event()

    def probe():
        called.set()
        raise RuntimeError("EnumWindows failed")

    worker = StaWorker(OwnedSession, stall_seconds=0.2, dialog_probe=probe)
    try:
        worker.submit(lambda: release.wait(5))
        assert wait_for(lambda: worker.health()["state"] == "stalled")
        assert called.wait(3)
        assert worker.health()["dialogs"] == []
    finally:
        release.set()
        worker.shutdown()


def test_message_filter_lifetime_on_sta_thread(filter_calls, apartment):
    worker = StaWorker(OwnedSession)
    assert worker.submit(lambda: "ok").result(timeout=2) == "ok"
    worker.shutdown()
    names = [call[0] for call in apartment.calls if call[0] != "pump"]
    assert names == ["initialize", "filter_install", "filter_uninstall", "uninitialize"]
    assert {call[1] for call in apartment.calls} == {worker.thread_id}


@pytest.mark.parametrize("value", [0, -1])
def test_non_positive_stall_seconds_rejected(filter_calls, value):
    with pytest.raises(CadError) as error:
        StaWorker(OwnedSession, stall_seconds=value)
    assert error.value.code == "INVALID_STALL_SECONDS"


def test_env_stall_seconds(filter_calls, monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_PRO_STALL_SECONDS", "7")
    worker = StaWorker(OwnedSession)
    try:
        assert worker.health()["budget_s"] == 7.0
    finally:
        worker.shutdown()


def test_annotate_outside_worker_is_noop():
    assert annotate_current(label="x") is None
    assert annotate_current(label="x", budget_s=3) is None


def test_find_blocking_dialogs_filters_process_class_and_visibility():
    windows = [
        {"class": "#32770", "title": "SOLIDWORKS", "visible": True, "process": "sldworks.exe", "pid": 5},
        {"class": "#32770", "title": "Other", "visible": True, "process": "notepad.exe", "pid": 6},
        {"class": "#32770", "title": "Hidden", "visible": False, "process": "SLDWORKS.exe", "pid": 5},
    ]
    assert dialogs.find_blocking_dialogs(windows=windows) == [
        {"title": "SOLIDWORKS", "class": "#32770", "pid": 5}
    ]


def test_find_blocking_dialogs_caps_results():
    windows = [
        {"class": "#32770", "title": f"Dialog {index}", "visible": True, "process": "SLDWORKS.exe", "pid": 5}
        for index in range(25)
    ]
    assert len(dialogs.find_blocking_dialogs(windows=windows)) == 10


def test_find_blocking_dialogs_live_enumeration_does_not_raise():
    assert isinstance(dialogs.find_blocking_dialogs(), list)


@pytest.mark.parametrize("fails", [False, True])
async def test_a_call_that_outlives_its_budget_returns_its_own_outcome(filter_calls, fails):
    worker = StaWorker(OwnedSession, stall_seconds=0.05, dialog_probe=lambda: [])

    def invoke(name, arguments):
        # Wait for the watchdog itself: a fixed sleep loses the race on a busy computer.
        assert wait_for(lambda: worker.health()["state"] == "stalled")
        if fails:
            raise ValueError("own failure")
        return {"ok": True, "made": name}

    engine = SimpleNamespace(_worker=worker, _session=SimpleNamespace(invoke=invoke))
    engine.mcp = runtime._Dispatch(engine)
    backend = NativeBackend.__new__(NativeBackend)
    backend.runtime = engine
    try:
        for _ in range(20):
            if fails:
                with pytest.raises(ValueError, match="own failure"):
                    await backend.call("add_box", {})
            else:
                assert (await backend.call("add_box", {}))["made"] == "add_box"
            assert worker.health()["state"] == "idle"
    finally:
        worker.shutdown()


@pytest.mark.parametrize("code", ["NATIVE_WORKER_STALLED", "WORKER_CLOSED", "NATIVE_QUEUE_FULL"])
async def test_a_refused_drain_never_replaces_the_result(code):
    from concurrent.futures import Future

    class RefusingWorker:
        def submit(self, function):
            future = Future()
            future.set_exception(CadError(code, "refused", mutation_started=False))
            return future

    async def call_tool(name, arguments):
        return {"ok": True, "tool": name}

    backend = NativeBackend.__new__(NativeBackend)
    backend.runtime = SimpleNamespace(_worker=RefusingWorker(), mcp=SimpleNamespace(call_tool=call_tool))
    assert (await backend.call("add_box", {}))["tool"] == "add_box"


def test_shutdown_of_a_stalled_worker_is_bounded(filter_calls):
    release = threading.Event()
    worker = StaWorker(OwnedSession, stall_seconds=0.1, dialog_probe=lambda: [])
    try:
        worker.submit(lambda: release.wait(20))
        assert wait_for(lambda: worker.health()["state"] == "stalled")
        started = time.monotonic()
        worker.shutdown()
        assert time.monotonic() - started < 3
    finally:
        release.set()
    # The abandoned thread still cleans up once its call returns.
    assert wait_for(lambda: worker.health()["state"] == "closed")
    assert wait_for(lambda: worker.session.disposals == [worker.thread_id])


def test_shutdown_of_a_healthy_worker_waits_for_its_work(filter_calls):
    worker = StaWorker(OwnedSession, dialog_probe=lambda: [])
    done = []
    worker.submit(lambda: (time.sleep(2.3), done.append(True)))
    worker.shutdown()
    assert done == [True] and worker.session.disposals == [worker.thread_id]


def test_solidworks_processes_are_matched_by_exact_name(monkeypatch):
    monkeypatch.setattr(dialogs, "_process_names", lambda: [(7, "sldworks_fs.exe"), (9, "sldworks.exe"), (3, "SLDWORKS.exe")],
                        raising=False)
    monkeypatch.setattr(dialogs, "_process_details", lambda pid: ("C:/SW/SLDWORKS.exe", 1000) if pid == 3 else (None, None),
                        raising=False)
    assert find_solidworks_processes() == [
        {"pid": 3, "path": "C:/SW/SLDWORKS.exe", "working_set_bytes": 1000},
        {"pid": 9, "path": None, "working_set_bytes": None}]


def test_process_listing_failure_is_an_empty_list(monkeypatch):
    def fail():
        raise OSError("snapshot refused")
    monkeypatch.setattr(dialogs, "_process_names", fail, raising=False)
    assert find_solidworks_processes() == []


@pytest.mark.skipif(sys.platform != "win32", reason="Toolhelp needs Windows")
def test_process_listing_reads_this_process():
    import os
    assert os.getpid() in {pid for pid, _name in dialogs._process_names()}
    path, working_set = dialogs._process_details(os.getpid())
    assert os.path.isfile(path) and working_set > 0
