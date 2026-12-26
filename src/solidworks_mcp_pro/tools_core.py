"""PRO tools for identity, help, operations, plans and model evidence."""
from __future__ import annotations

import asyncio
import math
from pathlib import Path

from . import __version__
from .fast_tools import REQUEST, STRING, VIEW, object_schema
from .profiles import COMPACT_TOOLS
from .tool_registry import CHANGES, READS, WRITES, pro_tool
from .visualization import inspect_stl


ERROR_ENVELOPE = ["code", "message", "hint", "retryable", "mutation_started", "field"]
WAIT = {"type": "number", "minimum": 0, "maximum": 20, "default": 0}


@pro_tool(
    "pro_capabilities",
    "Report exact versions, tools, units and verification limits. No CAD required.",
    object_schema({}),
    annotations=READS, lock_free=True, raw=True,
)
async def pro_capabilities(app, args):
    return {"ok": True, "version": __version__, "native_engine": "solidworks-mcp-pro-native",
        "external_cad_engine_required": False,
        "native_tool_count": app._native_tool_count, "pro_tool_count": app._pro_tool_count,
        "tool_profile": app.tool_profile, "published_tool_count": len(app.tools),
        "units": {"length": "mm", "angle": "degrees", "mass": "kg"}, "transport": "stdio",
        "workspace": str(app.store.root), "visualize": "Official add-in API, SW2025+; grouping SW2026+",
        "operations_journal": str(app.registry.journal_path),
        "worker": app._worker_health() or {"state": "unavailable"},
        "error_envelope": list(ERROR_ENVELOPE),
        "limits": ["Replay protection persists across restarts in the workspace journal operations.jsonl",
                   "Plans are sequential, not atomic",
                   "PRO lock does not coordinate unrelated MCP servers", "STL units assumed mm"]}


@pro_tool(
    "pro_operations",
    "List running/recent operations without calling COM. Use after timeout or cancellation.",
    object_schema({}),
    annotations=READS, lock_free=True,
)
async def pro_operations(app, args):
    return {"ok": True, "operations": app.registry.list_recent()}


@pro_tool(
    "pro_operation",
    "Poll an operation; use wait_seconds=20 to avoid frequent polling. A client timeout does not cancel CAD/render; do not resubmit.",
    object_schema({"operation_id": STRING, "wait_seconds": WAIT, "result_view": VIEW,
        "include_images": {"type": "boolean"}}, ("operation_id",)),
    annotations=READS, lock_free=True,
)
async def pro_operation(app, args):
    result = await app.registry.poll(args["operation_id"], args.get("wait_seconds", 0))
    if args["operation_id"] in app.operation_stages and result.get("operation_status") == "running":
        result["stage"] = app.operation_stages[args["operation_id"]]["value"]
    return result


@pro_tool(
    "pro_tool_help",
    "Get an exact native or PRO tool schema on demand; without tool, list native tools by group, PRO tools and the compact set. Native tools can be used through pro_run_plan; PRO workflows are not plan steps. No CAD call.",
    object_schema({
        "tool": STRING,
    }),
    annotations=READS, lock_free=True, raw=True,
)
async def pro_tool_help(app, args):
    if "tool" not in args:
        from .native.catalogue import tool_groups
        return {"ok": True, "groups": tool_groups(),
                "pro_tools": sorted(t for t in app.all_tools if t.startswith("pro_")),
                "compact_tools": sorted(COMPACT_TOOLS),
                "note": "Call pro_tool_help with tool for its exact schema; native tools run through pro_run_plan."}
    tool = app.all_tools.get(args["tool"])
    if tool is None:
        raise ValueError("Unknown tool: " + args["tool"])
    return {"ok": True, "tool": tool.model_dump(mode="json", by_alias=True, exclude_none=True),
            "native_plan_step": not tool.name.startswith("pro_")}


@pro_tool(
    "pro_result",
    "Retrieve an existing operation's full evidence or one image without rerunning CAD. Polling is image-free; use kind=image once for delivery.",
    object_schema({
        "operation_id": STRING,
        "kind": {"type": "string", "enum": ["details", "image"], "default": "details"},
        "artifact_id": STRING,
    }, ("operation_id",)),
    annotations=READS, lock_free=True, raw=True,
)
async def pro_result(app, args):
    result = await app.registry.poll(args["operation_id"], 0)
    if result.get("operation_status") == "running" or result.get("ok") is False and "operation_id" not in result:
        return result
    if result.get("status") == "expired":
        return result
    if args.get("kind", "details") == "image":
        keys = result.get("image_artifacts", [])
        wanted = args.get("artifact_id")
        if wanted is not None and wanted not in keys:
            raise ValueError("Image artifact does not belong to this operation")
        if not keys:
            raise ValueError("This operation has no verified image artifacts")
        key = wanted or keys[-1]
        if key not in app.store.items:
            raise ValueError("This image is no longer indexed; open its local path from kind=details")
        path, mime = app.store.items[key]
        return {"ok": True, "operation_id": args["operation_id"], "path": str(path),
                "source_operation_ok": result.get("ok"), "operation_status": result.get("operation_status"),
                "mime_type": mime, "image_artifacts": [key], "uri": "solidworks-pro://artifact/" + key}
    return result


@pro_tool(
    "pro_audit_tail",
    "Return recent plan audit entries; records omit full CAD arguments.",
    object_schema({"limit": {"type": "integer", "minimum": 1, "maximum": 256, "default": 20}}),
    annotations=READS, lock_free=True,
)
async def pro_audit_tail(app, args):
    return {"ok": True, "records": app.engine.recent(args.get("limit", 20))}


@pro_tool(
    "pro_run_plan",
    "Validate an entire native CAD plan before execution. Dry run defaults true. request_id prevents repeat execution in this process. Partial successes remain on failure; no plan rollback.",
    object_schema({
        "steps": {"type": "array", "minItems": 1, "maxItems": 32, "items": object_schema({"tool": STRING, "arguments": {"type": "object"}}, ("tool", "arguments"))},
        "request_id": REQUEST,
        "dry_run": {"type": "boolean", "default": True}}, ("steps", "request_id")),
    annotations=CHANGES, lock_free=lambda args: args.get("dry_run", True),
)
async def pro_run_plan(app, args):
    dry_run = args.get("dry_run", True)
    if dry_run:
        return await app.engine.execute(args["steps"], request_id=args["request_id"], dry_run=True)
    key = app._key("plan", args["request_id"], args)
    async def plan():
        # A malformed plan is refused at once instead of queuing for CAD.
        rejected = app.engine.precheck(args["steps"], request_id=args["request_id"])
        if rejected is not None:
            return rejected
        return await app._locked(lambda: app.engine.execute(
            args["steps"], request_id=args["request_id"], dry_run=False, locked=True))
    return await app.registry.run("pro_run_plan", plan, key=key)


@pro_tool(
    "pro_inspect_stl",
    "Inspect local STL bounds/topology/volume. STL has no units: coordinates assumed mm. No SolidWorks required.",
    object_schema({"path": STRING}, ("path",)),
    annotations=READS, lock_free=True,
)
async def pro_inspect_stl(app, args):
    return {"ok": True, **await asyncio.to_thread(inspect_stl, Path(args["path"]))}


@pro_tool(
    "pro_preview_stl",
    "Make an offline orbit/zoom/wireframe HTML viewer or SVG from a local STL. This is a mesh preview, not Visualize photorealistic rendering.",
    object_schema({"path": STRING, "format": {"type": "string", "enum": ["html", "svg"], "default": "html"}, "title": STRING}, ("path",)),
    annotations=WRITES, lock_free=True,
)
async def pro_preview_stl(app, args):
    return await asyncio.to_thread(app._preview, Path(args["path"]), args.get("format", "html"), args.get("title", "SolidWorks MCP PRO"))


@pro_tool(
    "pro_preview_model",
    "Export current CAD model to STL and create a standalone offline 3D viewer.",
    object_schema({"title": STRING}),
    annotations=WRITES,
)
async def pro_preview_model(app, args):
    async def preview():
        stl = app.store.allocate(".stl")
        result = await app.backend.call("export", {"path": str(stl), "quality": "fine"})
        if result.get("ok") is False:
            return result
        return await asyncio.to_thread(app._preview, stl, "html", args.get("title", "SolidWorks MCP PRO"))
    return await app.registry.run("pro_preview_model", lambda: app._locked(preview))


@pro_tool(
    "pro_capture_view",
    "Capture current CAD model and return actual PNG image content to Codex/Claude.",
    object_schema({"view": {"type": "string", "enum": ["iso", "front", "back", "left", "right", "top", "bottom"], "default": "iso"}}),
    annotations=WRITES,
)
async def pro_capture_view(app, args):
    async def capture():
        path = app.store.allocate(".png")
        result = await app.backend.call("screenshot", {"path": str(path), "view": args.get("view", "iso")})
        if result.get("ok") is False:
            return result
        uri = app.store.register(path, "image/png")
        return {"ok": True, "path": str(path), "uri": uri, "image_artifacts": [uri.rsplit("/", 1)[1]]}
    return await app.registry.run("pro_capture_view", lambda: app._locked(capture))


@pro_tool(
    "pro_verify_volume",
    "Compare measured CAD volume with an independent expected value in mm3.",
    object_schema({"expected_mm3": {"type": "number", "exclusiveMinimum": 0}, "relative_tolerance": {"type": "number", "minimum": 0, "maximum": 0.1, "default": 0.001}}, ("expected_mm3",)),
    annotations=READS,
)
async def pro_verify_volume(app, args):
    async def verify():
        result = await app.backend.call("get_mass_properties", {})
        if result.get("ok") is False:
            return result
        actual = float(result["mass_properties"]["volume_mm3"])
        expected = args["expected_mm3"]
        if not math.isfinite(actual):
            raise ValueError("Measured volume is not finite")
        relative_error = abs(actual - expected) / expected
        tolerance = args.get("relative_tolerance", 0.001)
        return {"ok": relative_error <= tolerance, "passed": relative_error <= tolerance,
            "actual_mm3": actual, "expected_mm3": expected, "relative_error": relative_error,
            "relative_tolerance": tolerance}
    return await app.registry.run("pro_verify_volume", lambda: app._locked(verify))


@pro_tool(
    "pro_connection_doctor",
    "Read-only identity and tool-profile report from this running PRO server. "
    "Optionally inspect conventional client settings without executing commands or exposing secrets. "
    "Does not attach to CAD or establish render availability.",
    # Spelled out: the published 0.8.0 schema has no "required" key.
    {"type": "object", "properties": {
        "include_client_configs": {"type": "boolean", "default": False},
    }, "additionalProperties": False},
    annotations=READS, lock_free=True, raw=True,
)
async def pro_connection_doctor(app, args):
    from .connection_doctor import build_connection_report, default_client_config_paths
    return await asyncio.to_thread(build_connection_report,
        tool_profile=app.tool_profile, published_tools=app.tools,
        native_tools=[t for t in app.all_tools.values() if not t.name.startswith("pro_")],
        pro_tools=[t for t in app.all_tools.values() if t.name.startswith("pro_")],
        compact_tools=COMPACT_TOOLS,
        client_configs=default_client_config_paths() if args.get("include_client_configs", False) else ())
