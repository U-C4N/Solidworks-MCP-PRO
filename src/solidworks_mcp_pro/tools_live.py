"""PRO tools for working on the open model together with the user."""
from __future__ import annotations

from .build import MAX_STEPS, run_build
from .fast_tools import REQUEST, STRING, object_schema
from .native.errors import CadError
from .native.live import DEFAULT_SECTIONS, MAX_DIMENSIONS, SECTIONS, requested
from .tool_registry import CHANGES, READS, pro_tool


DOCUMENT = {**STRING, "description": "Path of the active document, or its window title while it was never saved."}
ALLOW_EDIT = {"type": "boolean", "default": False, "description": "Adopt the active document when document names it."}
DRY_RUN = {"type": "boolean", "default": False}


async def _change(app, name, operation, args):
    """Run one edit; a request_id makes a repeated call return the first result."""
    values = {key: value for key, value in args.items() if key != "request_id"}
    key = None
    if "request_id" in args and values.get("dry_run") is not True:
        # Spelling out a default does not make it another request.
        identity = {field: value for field, value in values.items() if value is not False}
        key = app._key(operation, args["request_id"], identity)
    return await app.registry.run(name, lambda: app._locked(lambda: app.backend.live(operation, **values)), key=key)


@pro_tool(
    "pro_context",
    "Read the open model in one call: document, units, features, dimensions by feature, bounds and what the user "
    "selected. Add mass or components with include. Changes nothing.",
    object_schema({
        "include": {"type": "array", "minItems": 1, "uniqueItems": True,
                    "items": {"type": "string", "enum": list(SECTIONS)}, "default": list(DEFAULT_SECTIONS)},
        "max_items": {"type": "integer", "minimum": 1, "maximum": 500, "default": 100},
    }),
    annotations=READS, raw=True,
)
async def pro_context(app, args):
    return await app.registry.run("pro_context", lambda: app._locked(lambda: app.backend.live("context", **args)))


@pro_tool(
    "pro_build",
    "Create a part (new) or add features to the open model: up to 64 native tools in one call, no dry run needed. "
    'A string argument can use an earlier result: {"$ref": "plate.feature"} or {"$ref": "plate.dimensions.depth"}. '
    "Returns measurements, a small picture and a checkpoint for pro_undo.",
    object_schema({
        "steps": {"type": "array", "minItems": 1, "maxItems": MAX_STEPS, "items": object_schema({
            "id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,32}$"},
            "tool": STRING, "arguments": {"type": "object"}}, ("tool", "arguments"))},
        "new": {"type": "string", "enum": ["part", "assembly"]},
        "document": DOCUMENT,
        "allow_edit": ALLOW_EDIT,
        "on_error": {"type": "string", "enum": ["keep", "rollback"], "default": "keep",
                     "description": "Keep the finished steps, or take all of them back (parts only)."},
        "dry_run": DRY_RUN,
        "preview": {"type": "string", "enum": ["small", "none"], "default": "small"},
        "request_id": REQUEST,
    }, ("steps",)),
    annotations=CHANGES, lock_free=lambda args: args.get("dry_run") is True, raw=True,
)
async def pro_build(app, args):
    return await run_build(app, args)


@pro_tool(
    "pro_edit",
    "Change dimensions of the open model with one rebuild; if one fails, all keep their old values. Keys: exact name "
    "(D1@Plate), feature.role (Plate.depth) or selected.role for the selected face, edge or feature. Values in mm or "
    "degrees. Returns a checkpoint for pro_undo.",
    object_schema({
        "set": {"type": "object", "maxProperties": MAX_DIMENSIONS,
                "additionalProperties": {"type": "number"}},
        "document": DOCUMENT,
        "allow_edit": ALLOW_EDIT,
        "dry_run": DRY_RUN, "request_id": REQUEST,
    }, ("set",)),
    annotations=CHANGES, raw=True,
)
async def pro_edit(app, args):
    try:
        requested(args["set"])  # Before the call takes the lock, a request_id or the CAD worker.
    except CadError as exc:
        return exc.result()
    return await _change(app, "pro_edit", "edit", args)


@pro_tool(
    "pro_undo",
    "Take back edits of this server in the open part: last is the newest edit, cp_N everything from checkpoint N on. "
    "Checks the result; refuses when the user changed the model since. not_reverted lists what stays.",
    object_schema({
        "to": {"type": "string", "pattern": "^(last|cp_[0-9]{1,9})$", "default": "last"},
        "document": DOCUMENT, "dry_run": DRY_RUN, "request_id": REQUEST,
    }),
    annotations=CHANGES, raw=True,
)
async def pro_undo(app, args):
    return await _change(app, "pro_undo", "undo", {"to": "last", **args})
