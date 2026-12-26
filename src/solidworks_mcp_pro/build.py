"""pro_build: check many native steps at once, run them one by one and answer briefly.

Every step is a CAD job of its own, so SOLIDWORKS repaints between them. All
steps share one checkpoint and one CAD lock.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
import time
from uuid import uuid4

from .envelope import INDETERMINATE_FLAGS, normalize_failure
from .native.catalogue import READ_ONLY
from .results import step_receipts
from .workflow import MAX_PAYLOAD_BYTES, PlanRejected, _exception_response, _json_bytes, _pointer, _rejection


MAX_STEPS = 64
# These would take the build to another document.
DOCUMENT_STEPS = frozenset({"new_part", "new_assembly", "open_part", "open_assembly", "activate_document",
                            "close_part"})
DESTRUCTIVE_STEPS = frozenset({"delete_component", "replace_component"})
DEFAULTS = {"new": None, "document": None, "allow_edit": False, "on_error": "keep", "preview": "small"}
PLACEHOLDER = "reference"
_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")


@dataclass(frozen=True)
class Step:
    id: str
    tool: str
    arguments: dict
    has_references: bool


# Checks before the first CAD call

def _reference(value, known, field):
    """(step id, path) of one reference to an earlier step."""
    text = value.get("$ref")
    if len(value) != 1 or not isinstance(text, str):
        raise PlanRejected('A reference is {"$ref": "<step id>.feature"} or {"$ref": "<step id>.dimensions.<role>"}',
                           field)
    step, _, path = text.partition(".")
    if step not in known:
        raise PlanRejected(f"{text[:200]!r} does not name an earlier step", field)
    if path != "feature" and path.removeprefix("dimensions.") in (path, ""):
        raise PlanRejected(f"{text[:200]!r}: only feature and dimensions.<role> can be referred to", field)
    return step, path


def _replace(value, field, replace):
    """A copy of value in which replace(reference, field) stands for every reference."""
    if isinstance(value, dict):
        if "$ref" in value:
            return replace(value, field)
        return {key: _replace(item, field + _pointer(key), replace) for key, item in value.items()}
    if isinstance(value, list):
        return [_replace(item, field + _pointer(index), replace) for index, item in enumerate(value)]
    return value


def _with_placeholders(arguments, known, field) -> tuple[dict, list]:
    """The arguments with a plain string for every reference, and the references."""
    references = []

    def placeholder(value, place):
        references.append(_reference(value, known, place))
        return PLACEHOLDER
    return _replace(arguments, field, placeholder), references


def _refuse_risky(tool, arguments, index):
    risky = None
    if tool in DESTRUCTIVE_STEPS:
        risky = _pointer("steps", index, "tool")
    else:
        names = ("with_children", "with_equations") if tool == "delete_feature" else ("overwrite",)
        name = next((name for name in names if arguments.get(name) is True), None)
        if name is not None:
            risky = _pointer("steps", index, "arguments", name)
    if risky is not None:
        raise PlanRejected(f"STEP_NEEDS_PLAN: {tool} deletes or replaces existing work here", risky)


def _checked(app, values) -> list[Step]:
    """The steps in the form they will run, or PlanRejected; makes no CAD call and reads no file."""
    if values["new"] is not None and values["document"] is not None:
        raise PlanRejected("Give new or document, not both", "/document")
    if values["new"] == "assembly" and values["on_error"] == "rollback":
        raise PlanRejected("Checkpoints work only in parts, so an assembly cannot be rolled back", "/on_error")
    steps, known = [], set()
    if not 1 <= len(values["steps"]) <= MAX_STEPS:
        raise PlanRejected(f"steps must contain between 1 and {MAX_STEPS} calls", "/steps")
    if len(_json_bytes(values["steps"])) > MAX_PAYLOAD_BYTES:
        raise PlanRejected("The steps exceed 256 KiB of JSON", "/steps")
    for index, step in enumerate(values["steps"]):
        identity, tool = step.get("id", f"s{index + 1}"), step["tool"]
        if not _ID.fullmatch(identity):
            raise PlanRejected("An id is 1 to 32 letters, digits, underscores or hyphens",
                               _pointer("steps", index, "id"))
        if identity in known:
            raise PlanRejected(f"The id {identity!r} is used twice", _pointer("steps", index, "id"))
        if tool in DOCUMENT_STEPS or tool.startswith("pro_"):
            raise PlanRejected(f"STEP_NOT_ALLOWED: {tool} cannot be a build step", _pointer("steps", index, "tool"))
        arguments, references = _with_placeholders(step["arguments"], known, _pointer("steps", index, "arguments"))
        _refuse_risky(tool, arguments, index)
        arguments = app.engine.check_step(index + 1, tool, arguments)
        steps.append(Step(identity, tool, step["arguments"] if references else arguments, bool(references)))
        known.add(identity)
    return steps


def _refusal(exc, request_id) -> dict:
    return {**_rejection(exc, request_id), "status": "failed"}


# Running

async def _live(app, operation, **values) -> dict:
    try:
        return await app.backend.live(operation, **values)
    except Exception as exc:
        return _exception_response(exc)


def _resolved(app, step, index, results) -> dict:
    """The arguments of a step with the real value of every reference."""
    if not step.has_references:
        return step.arguments

    def look_up(value, field):
        identity, path = _reference(value, results, field)
        source = results[identity]
        if path == "feature":
            found, names = source.get("feature"), []
        else:
            names = source.get("dimensions") if isinstance(source.get("dimensions"), dict) else {}
            found = names.get(path.removeprefix("dimensions."))
        if not isinstance(found, str):
            raise PlanRejected(f"REFERENCE_NOT_FOUND: step {identity!r} returned no {path[:200]}"
                               + (f"; its dimensions are {', '.join(names)}" if names else ""), field)
        return found
    arguments = _replace(step.arguments, _pointer("steps", index, "arguments"), look_up)
    return app.engine.check_step(index + 1, step.tool, arguments)


def _makes_solid(response, assembly) -> bool:
    measured = response.get("mass_properties")
    volume = measured.get("volume_mm3") if isinstance(measured, dict) else None
    return assembly or isinstance(volume, (int, float)) and volume > 0


def _step_field(response, index):
    field = response.get("field")
    if not isinstance(field, str) or field.startswith("/steps/"):
        return field if isinstance(field, str) else None
    return _pointer("steps", index, "arguments") + ("/" + field.strip("/") if field.strip("/") else "")


def _describe_failure(reply, step, index, response, changed) -> None:
    failure = normalize_failure({**response, "ok": False})
    mutation_started = True if changed else failure["mutation_started"]
    reply.update(code=failure["code"], error=f"Step {index + 1} ({step.tool}) failed; see failed.",
                 hint=failure["hint"], mutation_started=mutation_started,
                 retryable=failure["retryable"] and mutation_started is not True,
                 failed={"step": index + 1, "id": step.id, "tool": step.tool, "code": failure["code"],
                         "message": failure["message"][:1000], "hint": failure["hint"]})
    reply.update({flag: True for flag in INDETERMINATE_FLAGS if response.get(flag) is True})
    field = _step_field(response, index)
    if field is not None:
        reply["field"] = field
    if isinstance(response.get("worker"), dict):
        reply["worker"] = deepcopy(response["worker"])


async def _roll_back(app, checkpoint) -> dict:
    result = await _live(app, "undo", to=checkpoint)
    if result.get("ok") is not False:
        left = {"not_reverted": result["not_reverted"]} if result.get("not_reverted") else {}
        return {"to": checkpoint, "verified": result.get("verified") is True, **left}
    failure = normalize_failure(result)
    return {"to": checkpoint, "verified": False,
            **{key: failure[key] for key in ("code", "message", "hint")}}


async def _open(app, values) -> dict:
    """The document of the build: a new one, or the active one that may be edited."""
    if values["new"] is not None:
        return await app.engine.run_call("new_" + values["new"], {})
    return await _live(app, "adopt", document=values["document"], allow_edit=values["allow_edit"],
                       undoable=values["on_error"] == "rollback")


async def _show(app, reply, warnings, *, frame, picture=False) -> None:
    """Redraw the model; whatever goes wrong here never fails the build."""
    path = app.store.allocate(".png") if picture else None
    shown = await _live(app, "show", frame=frame, **({"path": str(path)} if picture else {}))
    if shown.get("ok") is False:
        failure = normalize_failure(shown)
        warnings.append(f"The view was not shown: {failure['code']}: {failure['message'][:300]}")
    elif picture:
        try:
            uri = app.store.register(path, "image/png")
        except (OSError, ValueError) as exc:
            warnings.append(f"The preview could not be attached: {str(exc)[:300]}")
        else:
            reply.update(preview=str(path), image_artifacts=[uri.rsplit("/", 1)[1]])


async def _run(app, steps, values, request_id, stage) -> dict:
    engine = app.engine
    try:
        engine._validate_outputs([{"tool": step.tool, "arguments": step.arguments} for step in steps])
    except (ValueError, OSError) as exc:
        return _refusal(exc, request_id)
    warnings = []

    def record(event, **fields):
        warning = engine._record(request_id=request_id, event=event, **fields)
        if warning and warning not in warnings:
            warnings.append(warning)

    record("build_started", status="running", step_count=len(steps))
    opened = await _open(app, values)
    if opened.get("ok") is False:
        record("build_finished", status="failed", completed_steps=0)
        return {**normalize_failure(opened), "status": "failed", "request_id": request_id}
    created = values["new"] is not None
    assembly = values["new"] == "assembly" or opened.get("type") == "assembly"
    # Only the camera of a document that this server made is moved.
    frame = created or opened.get("created") is True
    reply = {"ok": False, "status": "failed", "request_id": request_id, "checkpoint": None,
             "document": {"title": opened.get("title"), "created": created}, "steps": []}
    if not assembly:
        group = await _live(app, "begin_group")
        if group.get("ok") is False:
            failure = normalize_failure(group)
            record("build_finished", status="failed", completed_steps=0)
            return {**reply, **{key: failure[key] for key in ("code", "message", "hint", "retryable")},
                    "mutation_started": True if created else failure["mutation_started"]}
        reply["checkpoint"] = group["checkpoint"]

    results, changed, solid, failed = {}, created, False, False
    for index, step in enumerate(steps):
        stage["value"] = f"step {index + 1} of {len(steps)}: {step.tool}"
        started = time.monotonic()
        record("step_started", step=index + 1, tool=step.tool, status="running")
        try:
            arguments = _resolved(app, step, index, results)
        except ValueError as exc:
            response = _rejection(exc, None)
        else:
            response = await engine.run_call(step.tool, arguments)
        failed = response.get("ok") is False or response.get("isError") is True
        duration = round((time.monotonic() - started) * 1000)
        record("step_finished", step=index + 1, tool=step.tool, status="failed" if failed else "completed",
               duration_ms=duration)
        if failed:
            _describe_failure(reply, step, index, response, changed)
            break
        results[step.id] = {key: response[key] for key in ("feature", "dimensions") if key in response}
        receipt = step_receipts([{"tool": step.tool, "ok": True, "result": response}])[0]
        reply["steps"].append({"id": step.id, "tool": step.tool, "ms": duration, **{
            key: value for key, value in receipt.items() if key not in ("index", "tool", "ok")}})
        if step.tool in READ_ONLY:
            continue
        changed = True
        if not solid and _makes_solid(response, assembly):
            solid = True
            if index + 1 < len(steps):  # The view at the end follows at once otherwise.
                await _show(app, reply, warnings, frame=frame)

    stage["value"] = "finishing"
    if failed and values["on_error"] == "rollback":
        reply["rolled_back"] = await _roll_back(app, reply["checkpoint"])
        if reply["rolled_back"]["verified"]:
            for flag in INDETERMINATE_FLAGS:
                reply.pop(flag, None)
    restored = reply.get("rolled_back", {}).get("verified") is True
    if changed:
        await _show(app, reply, warnings, frame=frame,
                    picture=values["preview"] == "small" and not restored and bool(reply["steps"]))
    measured = await _live(app, "measured")
    if measured.get("ok") is False:
        failure = normalize_failure(measured)
        warnings.append(f"The model was not measured: {failure['code']}: {failure['message'][:300]}")
    else:
        reply["document"]["title"] = measured["title"]  # Saving changes it.
        reply["result"] = measured["result"]
    if not failed:
        reply.update(ok=True, status="completed")
    record("build_finished", status=reply["status"], completed_steps=len(reply["steps"]))
    if warnings:
        reply["warnings"] = warnings
    return reply


async def run_build(app, args) -> dict:
    """Validate the whole build, then run it as one operation of the registry."""
    request_id = args.get("request_id") or "build_" + uuid4().hex[:12]
    values = {**DEFAULTS, **{key: value for key, value in args.items() if key not in ("request_id", "dry_run")}}
    try:
        steps = _checked(app, values)
        if args.get("dry_run") is True:
            app.engine._validate_outputs([{"tool": step.tool, "arguments": step.arguments} for step in steps])
            return {"ok": True, "status": "validated", "request_id": request_id,
                    "steps": [{"id": step.id, "tool": step.tool} for step in steps]}
    except (ValueError, TypeError, OSError, RecursionError) as exc:
        return _refusal(exc, request_id)
    key = app._key("build", request_id, values)
    stage = {"value": "queued"}
    result = await app.registry.run(
        "pro_build", lambda: app._locked(lambda: _run(app, steps, values, request_id, stage)), key=key)
    if result.get("operation_status") == "running" and not result.get("replayed"):
        app.operation_stages[result["operation_id"]] = stage
    return result
