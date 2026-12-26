"""Background operations that outlive an individual MCP request's wait.

Only the server process owns these tasks. A request timeout or cancellation
does not cancel its CAD/render call. Process termination is outside this
guarantee; callers must inspect SolidWorks before resubmitting uncertain work.
An optional JSON-lines journal keeps key replay protection and last-known
status across restarts; work started but never finished reads back as
indeterminate.
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Awaitable, Callable
from uuid import uuid4

from .envelope import INDETERMINATE_FLAGS, PRE_MUTATION
from .storage import exclusive_file

_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")
_CODE_PREFIX = re.compile(r"([A-Z][A-Z0-9_]{2,63}): ")
_FINAL_STATUSES = frozenset({"completed", "failed", "indeterminate"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _error(code: str, message: str, *, status: str = "rejected", **extra) -> dict:
    return {"ok": False, "status": status, "error": {"code": code, "message": message}, **extra}


def _exception_attribute(exc: BaseException, name: str):
    value = getattr(exc, name, None)
    if value is None:
        details = getattr(exc, "details", None)
        if isinstance(details, dict):
            value = details.get(name)
    return value


def _failure_from_exception(exc: Exception) -> dict:
    """Keep a stable UPPER_SNAKE code and retry evidence carried by the exception."""
    text = str(exc)
    code = getattr(exc, "code", None)
    message = None
    if isinstance(code, str) and _CODE.fullmatch(code):
        own_message = getattr(exc, "message", None)
        if isinstance(own_message, str):
            message = own_message
        elif text.startswith(code + ": "):
            message = text[len(code) + 2:]
        else:
            message = text
    else:
        code = None
        match = _CODE_PREFIX.match(text)
        if match:
            code, message = match.group(1), text[match.end():]
    if code is None:
        code, message = "OPERATION_FAILED", f"{type(exc).__name__}: {text}"
    extra: dict = {}
    retryable = _exception_attribute(exc, "retryable")
    if type(retryable) is bool:
        extra["retryable"] = retryable
    mutation_started = _exception_attribute(exc, "mutation_started")
    if type(mutation_started) is bool:
        extra["mutation_started"] = mutation_started
    # ValueErrors are pre-COM validation failures; nothing was sent to CAD.
    if mutation_started is not False and not isinstance(exc, ValueError):
        extra["outcome_may_be_indeterminate"] = True
    return _error(code, message[:500], status="failed", **extra)


def _refused_unchanged(result: dict) -> bool:
    """A refusal that started no change, so a corrected retry may reuse its key.

    Any code counts when nothing in the result hints at a change; a code from
    PRE_MUTATION is only ever used before one, so it counts on its own.
    """
    if result.get("ok") is not False or result.get("mutation_started") is not False:
        return False
    if result.get("status") == "indeterminate":
        return False
    code = result.get("code")
    error = result.get("error")
    if not isinstance(code, str) and isinstance(error, dict):
        code = error.get("code")
    if code == "CAD_POSTCONDITION_FAILED":
        return False
    return code in PRE_MUTATION or not any(result.get(flag) is True for flag in INDETERMINATE_FLAGS)


@dataclass
class _Operation:
    operation_id: str
    name: str
    key: str | None
    started_at: str
    started_monotonic: float
    status: str = "running"
    finished_at: str | None = None
    duration_ms: float | None = None
    result: dict | None = None
    task: asyncio.Task | None = None

    def metadata(self) -> dict:
        return {
            "operation_id": self.operation_id,
            "name": self.name,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_ms": self.duration_ms,
        }


class OperationRegistry:
    """Retain strong task references and poll results without automatic retries.

    Capacity includes active and finished operations. At capacity the oldest
    completed/failed operation is evicted first, then the oldest indeterminate
    one; running operations are never evicted. An evicted operation leaves a
    tombstone (id, name, key, last status) so its key can never start a second
    mutation: replaying it returns OPERATION_RESULT_EXPIRED, polling its id
    returns OPERATION_EXPIRED. Tombstones are bounded by max_tombstones.

    A failure that says it started no change (mutation_started false) and shows
    no sign of one, such as NATIVE_WORKER_STALLED or DOCUMENT_NOT_AUTHORIZED,
    releases its key: the result stays readable by operation id and carries
    request_key_released, and the same key may start the corrected call.

    The same key and name reuses its task/result. The caller must separately
    validate that a reused key refers to the same payload (WorkflowEngine does
    this for plans). With journal_path, key protection and last-known status
    survive a restart; journal I/O failures never fail an operation and are
    kept in journal_error.
    """

    def __init__(
        self,
        max_operations: int = 256,
        *,
        journal_path: Path | str | None = None,
        max_tombstones: int = 4096,
    ) -> None:
        if type(max_operations) is not int or max_operations < 1:
            raise ValueError("max_operations must be a positive integer")
        if type(max_tombstones) is not int or max_tombstones < 1:
            raise ValueError("max_tombstones must be a positive integer")
        self.max_operations = max_operations
        self.max_tombstones = max_tombstones
        self.journal_path: Path | None = None if journal_path is None else Path(journal_path)
        self.journal_error: str | None = None
        self._operations: dict[str, _Operation] = {}
        self._keys: dict[str, str] = {}
        self._tombstones: dict[str, dict] = {}
        self._tombstone_keys: dict[str, str] = {}
        # Latest journal record per operation, ordered by most recent event.
        self._journal_records: dict[str, dict] = {}
        self._journal_lines = 0
        self._load_journal()

    def holds_key(self, key: str) -> bool:
        """Whether key still guards an operation or its tombstone against a second run."""
        return key in self._keys or key in self._tombstone_keys

    def _release_key(self, operation: _Operation) -> None:
        if self._keys.get(operation.key) == operation.operation_id:
            del self._keys[operation.key]
        # The finished journal record then carries no key, so a restart keeps it free.
        operation.key = None
        operation.result["request_key_released"] = True

    # -- tombstones -------------------------------------------------------

    def _add_tombstone(self, tombstone: dict) -> None:
        operation_id = tombstone["operation_id"]
        self._tombstones.pop(operation_id, None)
        self._tombstones[operation_id] = tombstone
        if tombstone["key"] is not None:
            self._tombstone_keys[tombstone["key"]] = operation_id
        while len(self._tombstones) > self.max_tombstones:
            oldest_id = next(iter(self._tombstones))
            oldest = self._tombstones.pop(oldest_id)
            if oldest["key"] is not None and self._tombstone_keys.get(oldest["key"]) == oldest_id:
                del self._tombstone_keys[oldest["key"]]

    def _evict(self, operation: _Operation) -> None:
        del self._operations[operation.operation_id]
        if operation.key is not None and self._keys.get(operation.key) == operation.operation_id:
            del self._keys[operation.key]
        self._add_tombstone({
            "operation_id": operation.operation_id,
            "name": operation.name,
            "key": operation.key,
            "status": operation.status,
            "finished_at": operation.finished_at,
        })

    @staticmethod
    def _expired(code: str, tombstone: dict, **extra) -> dict:
        if tombstone["finished_at"] is None:
            message = (
                "The server restarted before this operation finished; CAD may have changed. "
                "Inspect SolidWorks before submitting new work."
            )
        else:
            message = (
                f"The operation finished ({tombstone['status']}) but its result is no longer retained; "
                "it will not be run again."
            )
        return _error(
            code, message, status="expired",
            operation_id=tombstone["operation_id"], operation_status=tombstone["status"],
            name=tombstone["name"], finished_at=tombstone["finished_at"], **extra,
        )

    # -- journal ----------------------------------------------------------

    def _load_journal(self) -> None:
        if self.journal_path is None:
            return
        try:
            self._journal_records, self._journal_lines, _ = self._read_journal()
        except FileNotFoundError:
            return
        except OSError as exc:
            self.journal_error = f"{type(exc).__name__}: {exc}"
            return
        for record in self._journal_records.values():
            finished = record["event"] == "finished"
            self._add_tombstone({
                "operation_id": record["operation_id"],
                "name": record["name"],
                "key": record["key"],
                "status": record["status"] if finished else "indeterminate",
                "finished_at": record.get("at") if finished else None,
            })

    def _read_journal(self) -> tuple[dict[str, dict], int, int]:
        """The latest record per operation by most recent event, the line count and the byte size."""
        raw = self.journal_path.read_bytes()
        records: dict[str, dict] = {}
        count = 0
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            count += 1
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if self._valid_record(record):
                records.pop(record["operation_id"], None)
                records[record["operation_id"]] = record
        return records, count, len(raw)

    @staticmethod
    def _valid_record(record) -> bool:
        if not isinstance(record, dict):
            return False
        if record.get("event") not in ("started", "finished"):
            return False
        if not isinstance(record.get("operation_id"), str) or not record["operation_id"]:
            return False
        if not isinstance(record.get("name"), str):
            return False
        if record.get("key") is not None and not isinstance(record.get("key"), str):
            return False
        record.setdefault("key", None)
        if record["event"] == "finished" and record.get("status") not in _FINAL_STATUSES:
            return False
        return record.get("at") is None or isinstance(record.get("at"), str)

    def _journal(self, event: str, operation: _Operation) -> None:
        if self.journal_path is None:
            return
        record = {
            "event": event,
            "operation_id": operation.operation_id,
            "name": operation.name,
            "key": operation.key,
            "status": operation.status,
            "at": operation.finished_at if event == "finished" else operation.started_at,
        }
        self._journal_records.pop(operation.operation_id, None)
        self._journal_records[operation.operation_id] = record
        try:
            self.journal_path.parent.mkdir(parents=True, exist_ok=True)
            with self.journal_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=True) + "\n")
            self._journal_lines += 1
            if self._journal_lines > 4 * self.max_tombstones:
                self._compact_journal()
        except (OSError, ValueError) as exc:
            self.journal_error = f"{type(exc).__name__}: {exc}"

    def _compact_journal(self) -> None:
        """Rewrite the journal with the latest max_tombstones operations.

        Still-running operations always keep their started record, so a
        restart reads them back as indeterminate. Other servers may share the
        file: records this registry never saw are kept too (their own latest
        max_tombstones, and every one without a finish), written last so that
        a reader with the same bound still finds them. When another server is
        compacting or appends meanwhile, this one tries again at its next event.
        """
        path = self.journal_path
        with exclusive_file(path.with_name(path.name + ".lock")) as held:
            if not held:
                return
            on_disk, _, size = self._read_journal()
            own = {
                # Another server may have finished an operation that was running when we loaded it.
                operation_id: record if operation_id in self._operations else on_disk.get(operation_id, record)
                for operation_id, record in self._journal_records.items()
            }
            latest = set(list(own)[-self.max_tombstones:])
            own = {
                operation_id: record for operation_id, record in own.items()
                if operation_id in latest or (
                    operation_id in self._operations and self._operations[operation_id].status == "running"
                )
            }
            foreign = {operation_id: record for operation_id, record in on_disk.items()
                       if operation_id not in self._journal_records}
            latest = set(list(foreign)[-self.max_tombstones:])
            foreign = {operation_id: record for operation_id, record in foreign.items()
                       if operation_id in latest or record["event"] == "started"}
            kept = [*own.values(), *foreign.values()]
            temporary = path.with_name(path.name + ".tmp")
            with temporary.open("w", encoding="utf-8") as handle:
                for record in kept:
                    handle.write(json.dumps(record, ensure_ascii=True) + "\n")
            if path.stat().st_size != size:
                return
            os.replace(temporary, path)
        self._journal_records = own
        self._journal_lines = len(kept)

    @staticmethod
    def _validate_wait(wait_seconds: float) -> None:
        if (
            type(wait_seconds) not in (int, float)
            or not math.isfinite(wait_seconds)
            or not 0 <= wait_seconds <= 20
        ):
            raise ValueError("wait_seconds must be finite and between 0 and 20")

    def _make_room(self) -> bool:
        if len(self._operations) < self.max_operations:
            return True
        for evictable in ({"completed", "failed"}, {"indeterminate"}):
            for operation in self._operations.values():
                if operation.status in evictable:
                    self._evict(operation)
                    return True
        return False

    async def _perform(self, operation: _Operation, factory: Callable[[], Awaitable[dict]]) -> dict:
        try:
            result = await factory()
            if type(result) is not dict:
                raise TypeError("Operation factory must return a dictionary")
            # Convert to a detached JSON value; reject nonfinite or nonserializable results.
            result = json.loads(json.dumps(result, allow_nan=False, ensure_ascii=True))
            if result.get("status") == "indeterminate":
                operation.status = "indeterminate"
            elif result.get("ok") is False or result.get("isError") is True:
                operation.status = "failed"
            else:
                operation.status = "completed"
            operation.result = result
        except asyncio.CancelledError:
            # Only explicit task cancellation/process shutdown can reach here.
            # A cancelled CAD await does not prove the native call stopped.
            operation.status = "indeterminate"
            operation.result = _error(
                "OPERATION_INDETERMINATE",
                "The operation task was cancelled. CAD/rendering may have completed; inspect before retrying.",
                status="indeterminate",
            )
        except Exception as exc:
            operation.status = "failed"
            operation.result = _failure_from_exception(exc)
        finally:
            operation.finished_at = _now()
            operation.duration_ms = round((time.monotonic() - operation.started_monotonic) * 1000, 3)
            if (operation.key is not None and operation.status == "failed"
                    and isinstance(operation.result, dict) and _refused_unchanged(operation.result)):
                self._release_key(operation)
            self._journal("finished", operation)
        return self._result(operation)

    @staticmethod
    def _result(operation: _Operation) -> dict:
        if operation.status == "running":
            return {
                "ok": True, "status": "running", "operation_status": "running",
                "operation_id": operation.operation_id, "name": operation.name,
                "started_at": operation.started_at,
                "message": "Operation continues in the server; poll this operation_id. Do not resubmit the CAD call.",
            }
        result = deepcopy(operation.result or {})
        result["operation_id"] = operation.operation_id
        result["operation_status"] = operation.status
        result.setdefault("status", operation.status)
        return result

    async def _wait(self, operation: _Operation, wait_seconds: float) -> dict:
        task = operation.task
        if task is None:
            raise RuntimeError("Operation was not scheduled")
        if not task.done():
            # asyncio.wait never cancels its input tasks, including when this
            # waiter is cancelled. Unlike wait_for it has no timeout side effect.
            await asyncio.wait({task}, timeout=wait_seconds)
        if task.done():
            # Shield also preserves ownership if cancellation arrives while
            # retrieving a completed task's result.
            await asyncio.shield(task)
        return self._result(operation)

    async def run(
        self,
        name: str,
        factory: Callable[[], Awaitable[dict]],
        *,
        wait_seconds: float = 20,
        key: str | None = None,
    ) -> dict:
        """Start once, returning its result or a handle within at most 20 seconds."""
        try:
            self._validate_wait(wait_seconds)
            if type(name) is not str or not name.strip() or len(name) > 200:
                raise ValueError("name must contain 1..200 characters")
            if key is not None and (type(key) is not str or not key or len(key) > 256):
                raise ValueError("key must be a nonempty string of at most 256 characters")
            if not callable(factory):
                raise ValueError("factory must be callable")
        except ValueError as exc:
            return _error("INVALID_ARGUMENT", str(exc))

        if key is not None and key in self._keys:
            operation = self._operations[self._keys[key]]
            if operation.name != name:
                return _error("OPERATION_KEY_CONFLICT", "This key already belongs to a different operation name")
            result = await self._wait(operation, wait_seconds)
            result["replayed"] = True
            return result
        if key is not None and key in self._tombstone_keys:
            tombstone = self._tombstones[self._tombstone_keys[key]]
            if tombstone["name"] != name:
                return _error("OPERATION_KEY_CONFLICT", "This key already belongs to a different operation name")
            return self._expired("OPERATION_RESULT_EXPIRED", tombstone, replayed=True)

        if not self._make_room():
            return _error(
                "OPERATION_CAPACITY", "Registry is full of running operations; no new work was started.",
            )

        operation_id = "op_" + uuid4().hex
        operation = _Operation(operation_id, name, key, _now(), time.monotonic())
        self._operations[operation_id] = operation
        if key is not None:
            self._keys[key] = operation_id
        self._journal("started", operation)
        operation.task = asyncio.create_task(self._perform(operation, factory), name=f"solidworks:{operation_id}")
        return await self._wait(operation, wait_seconds)

    async def poll(self, operation_id: str, wait_seconds: float = 0) -> dict:
        """Read/wait for an existing operation without submitting another call."""
        try:
            self._validate_wait(wait_seconds)
        except ValueError as exc:
            return _error("INVALID_ARGUMENT", str(exc))
        if type(operation_id) is not str:
            return _error("OPERATION_NOT_FOUND", "Unknown operation_id")
        if operation_id not in self._operations:
            if operation_id in self._tombstones:
                return self._expired("OPERATION_EXPIRED", self._tombstones[operation_id])
            return _error("OPERATION_NOT_FOUND", "Unknown operation_id")
        return await self._wait(self._operations[operation_id], wait_seconds)

    def list_recent(self) -> list[dict]:
        """Metadata only, newest first; results are available via poll."""
        return [operation.metadata() for operation in reversed(list(self._operations.values()))]

    async def drain(self, timeout: float | None = None) -> bool:
        """Wait for unfinished work before normal server shutdown.

        Return True once nothing runs, or False when timeout seconds pass
        first; without a timeout the wait is unlimited. Neither a timeout nor
        cancelling the draining caller touches the registry's operation tasks:
        they continue and another drain/poll can join them. Stop accepting MCP
        requests before draining; operations added during a wait are picked up
        on the next pass.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        while pending := {
            operation.task for operation in self._operations.values()
            if operation.task is not None and not operation.task.done()
        }:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            # asyncio.wait never cancels the tasks it waits for.
            await asyncio.wait(pending, timeout=remaining)
        return True
