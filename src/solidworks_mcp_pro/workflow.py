"""Validated, sequential CAD plans with session-local replay protection.

This module never retries a CAD operation and never promises plan rollback.
A cancelled invocation can have changed SolidWorks; its request ID is therefore
retained as indeterminate.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from contextlib import AbstractContextManager, asynccontextmanager, nullcontext
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Awaitable, Callable

from jsonschema.validators import validator_for

from .envelope import INDETERMINATE_FLAGS, _split_prefix, normalize_failure
from .native.catalogue import READ_ONLY
from .operations import _exception_attribute, _refused_unchanged
from .validation import augment_schema, guard_native_write, normalize_args, validate_result

MAX_STEPS = 32
MAX_PAYLOAD_BYTES = 256 * 1024
MAX_REQUESTS = 256
MAX_AUDIT_RECORDS = 256
MAX_AUDIT_BYTES = 5 * 1024 * 1024
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}\Z")
_CODE_TOOL = re.compile(
    r"(?:^|[^a-z0-9])(?:exec|execute|eval|shell|bash|powershell|python|vba|macro|script|"
    r"code|command|cmd|terminal|interpreter|javascript|subprocess)(?:[^a-z0-9]|$)",
    re.IGNORECASE,
)
# Vetted native features whose names only look like code execution.
_SAFE_TOOLS = frozenset({"add_shell"})


class PlanRejected(ValueError):
    """A plan refused before any call; field is a JSON pointer into the request."""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.field = field


def _pointer(*parts: Any) -> str:
    return "".join("/" + str(part).replace("~", "~0").replace("/", "~1") for part in parts)


def _rejection(exc: Exception, request_id: Any) -> dict:
    message = str(exc)
    result = {"ok": False, "status": "rejected", "code": _split_prefix(message)[0] or "INVALID_ARGUMENT",
              "error": message, "mutation_started": False, "executed_steps": 0}
    if type(request_id) is str:
        result["request_id"] = request_id
    if getattr(exc, "field", None) is not None:
        result["field"] = exc.field
    return result


def _exception_response(exc: Exception) -> dict:
    """The call may have changed CAD before raising, unless the exception says otherwise."""
    response = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:500]}"}
    for name in ("retryable", "mutation_started"):
        value = _exception_attribute(exc, name)
        if type(value) is bool:
            response[name] = value
    code = getattr(exc, "code", None)
    if isinstance(code, str) and code:
        response["code"] = code
    if response.get("mutation_started") is not False:
        response["outcome_may_be_indeterminate"] = True
    return response


def _json_bytes(value: Any) -> bytes:
    """Reject Python-only objects and nonfinite numbers rather than coercing."""
    def visit(item: Any, depth: int = 0) -> None:
        if depth > 64:
            raise ValueError("JSON nesting exceeds 64 levels")
        if item is None or type(item) in (str, bool, int, float):
            return
        if type(item) is list:
            for child in item:
                visit(child, depth + 1)
            return
        if type(item) is dict:
            for key, child in item.items():
                if type(key) is not str:
                    raise ValueError("JSON object keys must be strings")
                visit(child, depth + 1)
            return
        raise ValueError(f"Unsupported JSON value: {type(item).__name__}")

    visit(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


class WorkflowEngine:
    """Execute only prevalidated calls, recording outcomes without their arguments.

    ``tool_schemas`` may contain raw JSON schemas or MCP tool descriptors with
    ``inputSchema``. ``invoke`` returns a dict: ``ok=False`` or ``isError=True``
    stops the plan. All plans share ``execution_lock``; a caller can also use
    that lock for standalone native calls, but invoke must not reacquire it.

    Replay protection here covers the newest MAX_REQUESTS execution IDs: the
    oldest finished one is dropped first, a running one never. The server's
    operation registry and its journal protect dropped IDs. A plan that was
    refused before any change does not keep its ID.
    """

    def __init__(
        self,
        tool_schemas: dict[str, dict],
        invoke: Callable[[str, dict], Awaitable[dict]],
        audit_path: Path | None = None,
        *,
        execution_scope: Callable[[], AbstractContextManager] | None = None,
    ) -> None:
        self._validators = {}
        for name, descriptor in tool_schemas.items():
            schema = augment_schema(name, descriptor.get("inputSchema", descriptor))
            cls = validator_for(schema)
            cls.check_schema(schema)
            self._validators[name] = cls(deepcopy(schema))
        self._invoke = invoke
        self.audit_path = Path(audit_path) if audit_path is not None else None
        self.execution_lock = asyncio.Lock()
        self._execution_scope = execution_scope or nullcontext
        self._requests: OrderedDict[str, tuple[str, dict]] = OrderedDict()
        self._records: deque[dict] = deque(maxlen=MAX_AUDIT_RECORDS)

    @asynccontextmanager
    async def _execution_context(self):
        # Match standalone calls: queue within this server first, then acquire
        # the cross-process lease. Reversing these can reject our own queued plan.
        async with self.execution_lock:
            with self._execution_scope():
                yield

    def recent(self, limit: int = 20) -> list[dict]:
        """Return newest audit records in chronological order (1..256)."""
        if type(limit) is not int or not 1 <= limit <= MAX_AUDIT_RECORDS:
            raise ValueError("limit must be an integer between 1 and 256")
        return deepcopy(list(self._records)[-limit:])

    def _record(self, **fields: Any) -> str | None:
        record = {"timestamp": datetime.now(timezone.utc).isoformat(), **fields}
        self._records.append(record)
        if self.audit_path is not None:
            try:
                self.audit_path.parent.mkdir(parents=True, exist_ok=True)
                self._rotate_audit()
                with self.audit_path.open("a", encoding="utf-8", newline="\n") as stream:
                    stream.write(json.dumps(record, allow_nan=False, ensure_ascii=True) + "\n")
            except (OSError, ValueError) as exc:
                return f"Audit persistence failed: {type(exc).__name__}: {str(exc)[:300]}"
        return None

    def _rotate_audit(self) -> None:
        """Move a full audit file aside; a failed move only postpones it."""
        path = self.audit_path
        try:
            if path.stat().st_size > MAX_AUDIT_BYTES:
                os.replace(path, path.with_name(f"{path.stem}.1{path.suffix}"))
        except OSError:
            pass

    @staticmethod
    def _is_plan_tool(name: str) -> bool:
        return name in _SAFE_TOOLS or not (name.lower().startswith("pro_") or _CODE_TOOL.search(name))

    def check_step(self, index: int, name: str, arguments: dict) -> dict:
        """The normalized arguments of step index (from 1), or PlanRejected; makes no call."""
        pointer = ("steps", index - 1)
        if not self._is_plan_tool(name):
            raise PlanRejected(f"Step {index}: recursive or code-execution tool is not permitted",
                               _pointer(*pointer, "tool"))
        if name not in self._validators:
            raise PlanRejected(f"Step {index}: unknown tool {name!r}", _pointer(*pointer, "tool"))
        try:
            arguments = normalize_args(name, arguments)
        except ValueError as exc:
            raise PlanRejected(str(exc), _pointer(*pointer, "arguments")) from exc
        error = next(self._validators[name].iter_errors(arguments), None)
        if error is not None:
            location = "/".join(str(part) for part in error.absolute_path) or "arguments"
            raise PlanRejected(f"Step {index} ({name}), {location}: {error.message[:500]}",
                               _pointer(*pointer, "arguments", *error.absolute_path))
        return arguments

    async def run_call(self, name: str, arguments: dict) -> dict:
        """One native call with its result checked; an exception becomes a failed response."""
        try:
            response = await self._invoke(name, deepcopy(arguments))
            if type(response) is not dict:
                raise TypeError("Tool invocation must return a dict")
            response = validate_result(response)
            _json_bytes(response)
            return response
        except Exception as exc:
            return _exception_response(exc)

    def _validate(self, steps: list[dict], request_id: str, dry_run: bool) -> bytes:
        if type(request_id) is not str or not _REQUEST_ID.fullmatch(request_id):
            raise PlanRejected("request_id must be 1..128 letters, digits, dots, colons, underscores or hyphens",
                               "/request_id")
        if type(dry_run) is not bool:
            raise PlanRejected("dry_run must be a boolean", "/dry_run")
        if type(steps) is not list or not 1 <= len(steps) <= MAX_STEPS:
            raise PlanRejected("steps must contain between 1 and 32 calls", "/steps")
        payload = _json_bytes(steps)
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise PlanRejected("Plan JSON exceeds 256 KiB", "/steps")
        normalized_steps = []
        for index, step in enumerate(steps, start=1):
            pointer = ("steps", index - 1)
            if type(step) is not dict or set(step) != {"tool", "arguments"}:
                raise PlanRejected(f"Step {index} requires exactly tool and arguments", _pointer(*pointer))
            name, arguments = step["tool"], step["arguments"]
            if type(name) is not str or type(arguments) is not dict:
                raise PlanRejected(f"Step {index}: tool must be a string and arguments an object",
                                   _pointer(*pointer))
            normalized_steps.append({"tool": name, "arguments": self.check_step(index, name, arguments)})
        payload = _json_bytes(normalized_steps)
        if len(payload) > MAX_PAYLOAD_BYTES:
            raise PlanRejected("Normalized plan JSON exceeds 256 KiB", "/steps")
        return payload

    @staticmethod
    def _validate_outputs(steps: list[dict]) -> None:
        from .validation import FILE_WRITE_TOOLS

        targets = set()
        for index, step in enumerate(steps):
            name, arguments = step["tool"], step["arguments"]
            field = _pointer("steps", index, "arguments", "path")
            try:
                guard_native_write(name, arguments)
            except (ValueError, OSError) as exc:
                raise PlanRejected(str(exc), field) from exc
            if name in FILE_WRITE_TOOLS and arguments.get("path") is not None:
                target = os.path.normcase(str(Path(arguments["path"]).resolve()))
                if target in targets and not arguments.get("overwrite", False):
                    raise PlanRejected("OUTPUT_REUSED: a later plan step would overwrite an earlier output; "
                                       "use distinct paths or overwrite=true", field)
                targets.add(target)

    def precheck(self, steps: list[dict], *, request_id: str) -> dict | None:
        """The rejection of a malformed plan, or None; needs no lock and reads no files."""
        try:
            self._validate(steps, request_id, False)
        except (ValueError, TypeError, RecursionError) as exc:
            return _rejection(exc, request_id)
        return None

    def _remember(self, request_id: str, fingerprint: str, result: dict) -> None:
        while len(self._requests) >= MAX_REQUESTS:
            oldest = next((key for key, (_, kept) in self._requests.items() if kept["status"] != "running"), None)
            if oldest is None:
                break
            del self._requests[oldest]
        self._requests[request_id] = (fingerprint, result)

    @staticmethod
    def _step_failure(index: int, name: str, response: dict, changed: bool) -> dict:
        """The failing step's own code, message, hint and field, as the plan's failure."""
        failure = normalize_failure({**response, "ok": False})
        mutation_started = True if changed else failure["mutation_started"]
        message = f"Step {index} ({name}) failed: {failure['message'][:1000]}"
        if changed:
            message += " (changes of earlier steps remain)"
        result = {"code": failure["code"], "plan_code": "PLAN_STEP_FAILED", "error": message,
                  "hint": failure["hint"], "mutation_started": mutation_started,
                  "retryable": failure["retryable"] and mutation_started is not True}
        result.update({flag: True for flag in INDETERMINATE_FLAGS if response.get(flag) is True})
        if response.get("status") == "indeterminate":
            result["outcome_may_be_indeterminate"] = True
        if isinstance(response.get("field"), str):
            result["field"] = _pointer("steps", index - 1, "arguments") + (
                "/" + response["field"].lstrip("/") if response["field"].strip("/") else "")
        if isinstance(response.get("worker"), dict):
            result["worker"] = deepcopy(response["worker"])
        return result

    async def execute(self, steps: list[dict], *, request_id: str, dry_run: bool = True,
                      locked: bool = False) -> dict:
        """Validate all steps, then optionally execute in order and stop on failure.

        Failed/cancelled plans retain completed changes; inspect the document
        before issuing a new request ID. A dry run neither calls CAD nor
        reserves its request ID. With locked=True the caller already holds
        execution_lock and the execution scope, so neither is taken here.
        """
        try:
            payload = self._validate(steps, request_id, dry_run)
        except (ValueError, TypeError, RecursionError) as exc:
            return _rejection(exc, request_id)
        fingerprint = hashlib.sha256(payload).hexdigest()
        # Work from the validated snapshot even if the caller mutates its input.
        steps = json.loads(payload)
        warnings: list[str] = []

        def record(**fields: Any) -> None:
            warning = self._record(request_id=request_id, **fields)
            if warning and warning not in warnings:
                warnings.append(warning)

        def finish(result: dict) -> dict:
            if warnings:
                result["audit_warnings"] = warnings.copy()
            return result

        if dry_run:
            try:
                self._validate_outputs(steps)
            except (ValueError, OSError) as exc:
                return _rejection(exc, request_id)
            record(event="plan_validated", status="validated", step_count=len(steps), fingerprint=fingerprint)
            return finish({
                "ok": True, "status": "validated", "request_id": request_id,
                "dry_run": True, "executed_steps": 0,
                "steps": [{"index": i, "tool": step["tool"]} for i, step in enumerate(steps, 1)],
                "rollback": "not_attempted", "idempotency_scope": "current_process",
            })

        async with nullcontext() if locked else self._execution_context():
            previous = self._requests.get(request_id)
            if previous is not None:
                previous_fingerprint, result = previous
                if previous_fingerprint != fingerprint:
                    return _rejection(PlanRejected(
                        "OPERATION_KEY_CONFLICT: request_id was already used for a different plan",
                        "/request_id"), request_id)
                record(event="plan_replayed", status=result["status"])
                return finish({**deepcopy(result), "replayed": True})
            try:
                self._validate_outputs(steps)
            except (ValueError, OSError) as exc:
                return _rejection(exc, request_id)

            result = {
                "ok": False, "status": "running", "request_id": request_id,
                "dry_run": False, "steps": [], "completed_steps": 0, "executed_steps": 0,
                "rollback": "not_attempted", "idempotency_scope": "current_process",
            }
            self._remember(request_id, fingerprint, result)
            changed = False
            record(event="plan_started", status="running", step_count=len(steps), fingerprint=fingerprint)
            for index, step in enumerate(steps, 1):
                name = step["tool"]
                started = time.monotonic()
                record(event="step_started", step=index, tool=name, status="running")
                result["executed_steps"] = index
                try:
                    response = await self.run_call(name, step["arguments"])
                except asyncio.CancelledError:
                    result.update(
                        status="indeterminate", failed_step=index,
                        error="Invocation cancelled; the CAD operation may have completed. Inspect the document; do not retry blindly.",
                    )
                    result["steps"].append({"index": index, "tool": name, "ok": False, "status": "indeterminate"})
                    record(event="step_finished", step=index, tool=name, status="indeterminate",
                           duration_ms=round((time.monotonic() - started) * 1000, 3))
                    finish(result)
                    raise

                success = response.get("ok") is not False and response.get("isError") is not True
                result["steps"].append({"index": index, "tool": name, "ok": success, "result": deepcopy(response)})
                record(event="step_finished", step=index, tool=name,
                       status="completed" if success else "failed",
                       duration_ms=round((time.monotonic() - started) * 1000, 3))
                if not success:
                    result.update(status="failed", failed_step=index,
                                  **self._step_failure(index, name, response, changed))
                    if _refused_unchanged(result):
                        # Nothing changed, so the corrected plan may reuse this ID.
                        del self._requests[request_id]
                    record(event="plan_finished", status="failed", completed_steps=result["completed_steps"])
                    return deepcopy(finish(result))
                result["completed_steps"] = index
                changed = changed or name not in READ_ONLY

            result.update(ok=True, status="completed")
            record(event="plan_finished", status="completed", completed_steps=len(steps))
            return deepcopy(finish(result))
