"""PRO workflow tools: one call runs several CAD steps and keeps their evidence."""
from __future__ import annotations

from .design_validation import design_tools
from .fast_tools import ALLOW_EDIT, REQUEST, RGB_ASSIGNMENTS, STRING, TRANSFORMS, VIEW, object_schema
from .shot_pack import shot_tools
from .tool_registry import CHANGES, READS, pro_tool
from .variant_study import variant_tools


def _existing(contract):
    """Declare a workflow whose Tool object lives beside its implementation."""
    (tool,) = contract()
    return pro_tool(tool.name, tool.description, tool.inputSchema, annotations=tool.annotations, workflow=True)


@pro_tool(
    "pro_diagnose",
    "Read-only health scan of the exact active saved model. Reports errors, warnings and unchecked scopes. Deep checks are optional; never repairs.",
    object_schema({
        "document_path": STRING, "deep": {"type": "boolean", "default": False}, "result_view": VIEW,
    }, ("document_path",)),
    annotations=READS, workflow=True,
)
async def pro_diagnose(app, args):
    async def diagnose():
        result = await app.backend.health("diagnose", document_path=args["document_path"], deep=args.get("deep", False))
        result["operations"] = app.registry.list_recent()
        return result
    return await app.registry.run("pro_diagnose", lambda: app._locked(diagnose))


@pro_tool(
    "pro_repair",
    "Plan repairs first without changes. Only a separate action=apply executes that plan after stale-state checks. No guessed dimensions, equations or mates.",
    object_schema({
        "action": {"type": "string", "enum": ["plan", "apply"], "default": "plan"},
        "document_path": STRING, "plan_id": STRING,
        "actions": {"type": "array", "minItems": 1, "maxItems": 3, "uniqueItems": True,
                    "items": {"type": "string", "enum": ["reconnect", "resolve", "rebuild"]}},
        "components": {"type": "array", "minItems": 1, "maxItems": 128, "uniqueItems": True,
                       "items": STRING}, "allow_edit": dict(ALLOW_EDIT), "result_view": VIEW,
    }) | {
        "allOf": [{
            "if": {"properties": {"action": {"const": "apply"}}, "required": ["action"]},
            "then": {"required": ["plan_id"], "not": {"anyOf": [
                {"required": ["document_path"]}, {"required": ["actions"]}, {"required": ["components"]}]}},
            "else": {"required": ["document_path"], "not": {"required": ["plan_id"]}},
        }],
    },
    annotations=CHANGES, workflow=True,
)
async def pro_repair(app, args):
    action = args.get("action", "plan")
    values = {key: value for key, value in args.items() if key not in {"action", "result_view"}}
    key = "repair:" + args["plan_id"] if action == "apply" else None
    return await app.registry.run("pro_repair", lambda: app._locked(lambda: app.backend.health(action, **values)), key=key)


@pro_tool(
    "pro_colorize",
    "Batch RGB on the exact active saved part or named top-level assembly components. Preflights all targets, reads back colors, redraws once. No save or rebuild.",
    object_schema({
        "document_path": STRING, "assignments": RGB_ASSIGNMENTS, "request_id": REQUEST,
        "dry_run": {"type": "boolean", "default": False}, "allow_edit": dict(ALLOW_EDIT), "result_view": VIEW,
    }, ("document_path", "assignments", "request_id")),
    annotations=CHANGES, workflow=True,
)
async def pro_colorize(app, args):
    values = {"document_path": args["document_path"], "assignments": args["assignments"],
              "dry_run": args.get("dry_run", False)}
    # allow_edit=true is part of the request identity; the keyword reaches
    # the backend only when the client gave it.
    key = app._key("colorize", args["request_id"],
                    {**values, "allow_edit": True} if args.get("allow_edit") is True else values)
    if "allow_edit" in args:
        values["allow_edit"] = args["allow_edit"]
    return await app.registry.run("pro_colorize", lambda: app._locked(lambda: app.backend.colorize(**values)), key=key)


@pro_tool(
    "pro_render_job",
    "One job: diagnose, optional RGB, explicit explosion, framing, preview then final. Restores temporary poses/camera; leaves requested colors unsaved. Poll operation_id; do not resubmit.",
    object_schema({
        "document_path": STRING, "request_id": REQUEST,
        "mode": {"type": "string", "enum": ["normal", "exploded"], "default": "normal"},
        "transforms": TRANSFORMS, "assignments": RGB_ASSIGNMENTS,
        "view": {"type": "string", "enum": ["current", "front", "back", "left", "right", "top", "bottom", "isometric", "dimetric", "trimetric"], "default": "isometric"},
        "quality": {"type": "string", "enum": ["standard", "4k"], "default": "standard"},
        "width": {"type": "integer", "minimum": 64, "maximum": 4096},
        "height": {"type": "integer", "minimum": 64, "maximum": 4096},
        "passes": {"type": "integer", "minimum": 1, "maximum": 5000},
        "denoiser": {"type": "boolean", "default": True}, "allow_edit": dict(ALLOW_EDIT), "result_view": VIEW,
    }, ("document_path", "request_id")) | {
        "allOf": [{
            "if": {"properties": {"mode": {"const": "exploded"}}, "required": ["mode"]},
            "then": {"required": ["transforms"]}, "else": {"not": {"required": ["transforms"]}},
        }],
    },
    annotations=CHANGES, workflow=True,
)
async def pro_render_job(app, args):
    from .render_job import run_render_job
    values = {"document_path": args["document_path"], "mode": args.get("mode", "normal"),
              "view": args.get("view", "isometric"), "quality": args.get("quality", "standard"),
              "denoiser": args.get("denoiser", True)}
    values.update(width=args.get("width", 3840 if values["quality"] == "4k" else 1920),
                  height=args.get("height", 2160 if values["quality"] == "4k" else 1080),
                  passes=args.get("passes", 200))
    values.update({key: args[key] for key in ("transforms", "assignments", "width", "height", "passes") if key in args})
    key = app._key("render_job", args["request_id"],
                    {**values, "allow_edit": True} if args.get("allow_edit") is True else values)
    if "allow_edit" in args:
        values["allow_edit"] = args["allow_edit"]
    stage = {"value": "queued"}
    async def render_job():
        def progress(value):
            stage["value"] = value
        result = await run_render_job(app.backend, app.store, **values, progress=progress)
        if result.get("status") == "needs_repair":
            try:
                result["repair_plan"] = await app.backend.health("plan", document_path=args["document_path"])
            except Exception as exc:
                result["repair_plan"] = {"ok": False, "code": getattr(exc, "code", "REPAIR_PLAN_UNAVAILABLE"),
                                         "error": str(exc), "mutation_attempted": False}
        return app._job_artifacts(result)
    result = await app.registry.run("pro_render_job", lambda: app._locked(render_job), wait_seconds=0, key=key)
    if result.get("operation_id") and not result.get("replayed"):
        app.operation_stages[result["operation_id"]] = stage
    return result


@_existing(design_tools)
async def pro_validate_design(app, args):
    return await app.registry.run("pro_validate_design", lambda: app._locked(lambda: app.backend.design_validate(
        document_path=args["document_path"], assertions=args["assertions"])))


@_existing(variant_tools)
async def pro_variant_study(app, args):
    values = {"document_path": args["document_path"], "parameters": args["parameters"],
              "assertions": args.get("assertions"), "dry_run": args.get("dry_run", True)}
    key = None if values["dry_run"] else app._key("variant_study", args["request_id"], values)
    async def variants():
        result = await app.backend.variant_study(
            **values, output_directory=str(app.store.allocate("-variants")))
        return app._report_artifacts(result)
    return await app.registry.run("pro_variant_study", lambda: app._locked(variants), wait_seconds=0, key=key)


@_existing(shot_tools)
async def pro_shot_pack(app, args):
    from .shot_pack import run_shot_pack
    values = {"document_path": args["document_path"], "shots": args["shots"],
              "passes": args.get("passes", 100), "denoiser": args.get("denoiser", True),
              "render_route": args.get("render_route", "addin")}
    key = app._key("shot_pack", args["request_id"], values)
    stage = {"value": "queued"}
    async def shot_pack():
        result = await run_shot_pack(app.backend, app.store, **values,
                                    progress=lambda value: stage.update(value=value))
        return app._report_artifacts(app._job_artifacts(result))
    result = await app.registry.run("pro_shot_pack", lambda: app._locked(shot_pack), wait_seconds=0, key=key)
    if result.get("operation_id") and not result.get("replayed"):
        app.operation_stages[result["operation_id"]] = stage
    return result
