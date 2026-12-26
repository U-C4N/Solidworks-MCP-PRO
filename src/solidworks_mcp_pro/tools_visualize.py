"""PRO tools for the SOLIDWORKS Visualize add-in and the model's render setup."""
from __future__ import annotations

from .fast_tools import ALLOW_EDIT, REQUEST, STRING, object_schema
from .tool_registry import CHANGES, WRITES, pro_tool


@pro_tool(
    "pro_visualize_status",
    "Detect SOLIDWORKS Visualize add-in API (2025+). Explicit load_if_missing=true loads the registered Visualize add-in for this session, then probes it.",
    object_schema({"load_if_missing": {"type": "boolean", "default": False}}),
    annotations=WRITES,
)
async def pro_visualize_status(app, args):
    action = "enable" if args.get("load_if_missing", False) else "status"
    return await app.registry.run("pro_visualize_status", lambda: app._locked(lambda: app.backend.visualize(action)))


@pro_tool(
    "pro_visualize_render",
    "Photorealistic render via the official SOLIDWORKS Visualize add-in API. Returns operation_id immediately: poll pro_operation. Uses current scene/materials; requires a licensed installed Visualize add-in. Never repeat a running request_id.",
    object_schema({
        "request_id": REQUEST,
        "width": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 1280},
        "height": {"type": "integer", "minimum": 64, "maximum": 4096, "default": 720},
        "passes": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 250},
        "denoiser": {"type": "boolean", "default": False},
        "image_format": {"type": "string", "enum": ["png", "jpeg"], "default": "png"}}, ("request_id",)),
    annotations=WRITES,
)
async def pro_visualize_render(app, args):
    key = app._key("render", args["request_id"], args)
    async def render():
        result = await app.backend.visualize("render", output_dir=app.store.allocate("-render"),
            width=args.get("width", 1280), height=args.get("height", 720),
            passes=args.get("passes", 250), denoiser=args.get("denoiser", False),
            image_format=args.get("image_format", "png"), job_name="render")
        return app._render_artifacts(result)
    return await app.registry.run("pro_visualize_render", lambda: app._locked(render), wait_seconds=0, key=key)


@pro_tool(
    "pro_visualize_export",
    "Export current CAD to a native .SVPJ Visualize project. Grouping requires Visualize 2026 API.",
    object_schema({"grouping": {"type": "string", "enum": ["appearance", "part", "none"], "default": "part"}}),
    annotations=WRITES,
)
async def pro_visualize_export(app, args):
    path = app.store.allocate(".svpj")
    return await app.registry.run("pro_visualize_export", lambda: app._locked(lambda: app.backend.visualize(
        "export_project", path=path, grouping=args.get("grouping", "part"))))


@pro_tool(
    "pro_visualize_render_project",
    "Render a native Visualize project through the installed Offline Renderer. Optionally pin its active camera to a reference project and adjust ground shadows/reflections on a new copy. Source projects remain unchanged. Poll pro_operation; do not repeat a running request_id.",
    object_schema({
        "request_id": REQUEST,
        "project_path": STRING, "reference_project_path": STRING,
        "camera_position_mm": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
        "camera_target_mm": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
        "vertical_fov_deg": {"type": "number", "minimum": 1, "maximum": 150},
        "ground_reflections": {"type": "boolean", "default": False},
        "ground_shadows": {"type": "boolean", "default": True},
        "width": {"type": "integer", "minimum": 128, "maximum": 4096, "default": 1920},
        "height": {"type": "integer", "minimum": 128, "maximum": 4096, "default": 1080},
        "passes": {"type": "integer", "minimum": 1, "maximum": 5000, "default": 32},
        "denoiser": {"type": "boolean", "default": True}}, ("request_id", "project_path")) | {
        "dependentRequired": {
            "camera_position_mm": ["camera_target_mm"], "camera_target_mm": ["camera_position_mm"],
        },
        "not": {
            "properties": {"ground_reflections": {"const": True}, "ground_shadows": {"const": False}},
            "required": ["ground_reflections", "ground_shadows"],
        },
    },
    annotations=WRITES, lock_free=True,
)
async def pro_visualize_render_project(app, args):
    key = app._key("render_project", args["request_id"], args)
    async def render_project():
        values = {k: v for k, v in args.items() if k != "request_id"}
        values["output_directory"] = str(app.store.allocate("-project-render"))
        return app._render_artifacts(await app.backend.visualize("render_project", **values))
    return await app.registry.run("pro_visualize_render_project", render_project, wait_seconds=0, key=key)


@pro_tool(
    "pro_visualize_open_project",
    "Request opening an existing local .SVPJ project through the native SOLIDWORKS Visualize 2026+ API, without UI automation. Reports API acceptance only; project loading is not independently verified.",
    object_schema({"path": STRING}, ("path",)),
    annotations=WRITES,
)
async def pro_visualize_open_project(app, args):
    return await app.registry.run("pro_visualize_open_project", lambda: app._locked(lambda: app.backend.visualize(
        "open_project", path=args["path"])))


@pro_tool(
    "pro_visualize_appearances",
    "Apply installed .p2m appearances to exact named components of the specified saved assembly. Validates every target before mutation; does not save the assembly or change its scene.",
    object_schema({
        "document_path": STRING,
        "dry_run": {"type": "boolean", "default": False}, "allow_edit": dict(ALLOW_EDIT),
        "assignments": {"type": "array", "minItems": 1, "maxItems": 128,
            "items": object_schema({"component": STRING, "material_path": STRING,
                "color_rgb": {"type": "array", "minItems": 3, "maxItems": 3,
                    "items": {"type": "integer", "minimum": 0, "maximum": 255}}},
                ("component", "material_path"))}}, ("document_path", "assignments")),
    annotations=CHANGES,
)
async def pro_visualize_appearances(app, args):
    edit = {"allow_edit": args["allow_edit"]} if "allow_edit" in args else {}
    return await app.registry.run("pro_visualize_appearances", lambda: app._locked(lambda: app.backend.visualize(
        "apply_appearances", document_path=args["document_path"], assignments=args["assignments"],
        dry_run=args.get("dry_run", False), **edit)))


@pro_tool(
    "pro_visualize_scene",
    "Inspect or configure the exact saved model's native scene/HDRI, environment rotation, floor shadows/reflections and exact named lights. dry_run=true inventories current scene and light names without applying changes. Does not save. Visualize fidelity requires a rendered check.",
    object_schema({
        "document_path": STRING, "scene_path": STRING, "hdri_path": STRING,
        "environment_rotation_deg": {"type": "number", "minimum": 0, "maximum": 360},
        "background_type": {"type": "string", "enum": ["environment", "plain", "gradient"],
            "description": "Explicit backdrop mode. Overrides the environment default selected by hdri_path."},
        "background_top_rgb": {"type": "array", "minItems": 3, "maxItems": 3,
            "items": {"type": "integer", "minimum": 0, "maximum": 255},
            "description": "RGB for the effective plain or gradient background."},
        "background_bottom_rgb": {"type": "array", "minItems": 3, "maxItems": 3,
            "items": {"type": "integer", "minimum": 0, "maximum": 255},
            "description": "Bottom RGB for the effective gradient background only."},
        "floor_shadows": {"type": "boolean"}, "floor_reflections": {"type": "boolean"},
        "disable_light_names": {"type": "array", "minItems": 0, "maxItems": 64,
            "uniqueItems": True, "items": STRING},
        "disable_light_ids": {"type": "array", "minItems": 0, "maxItems": 64,
            "uniqueItems": True, "items": {"type": "integer", "minimum": 0, "maximum": 255},
            "description": "Exact native IDs from a fresh scene inspection; use instead of names when names are duplicated."},
        "dry_run": {"type": "boolean", "default": False}, "allow_edit": dict(ALLOW_EDIT)}, ("document_path",)) | {
        "not": {
            "properties": {"floor_reflections": {"const": True}, "floor_shadows": {"const": False}},
            "required": ["floor_reflections", "floor_shadows"],
        },
        "allOf": [
            {"not": {
                "properties": {"disable_light_names": {"minItems": 1}, "disable_light_ids": {"minItems": 1}},
                "required": ["disable_light_names", "disable_light_ids"],
            }},
            {"not": {
                "properties": {"disable_light_ids": {"minItems": 1}},
                "required": ["scene_path", "disable_light_ids"],
            }},
            {"if": {
                "anyOf": [
                    {"properties": {"background_type": {"const": "environment"}}, "required": ["background_type"]},
                    {"required": ["hdri_path"], "not": {"required": ["background_type"]}},
                ]},
             "then": {"not": {"anyOf": [
                 {"required": ["background_top_rgb"]}, {"required": ["background_bottom_rgb"]},
             ]}}},
            {"if": {"properties": {"background_type": {"const": "plain"}}, "required": ["background_type"]},
             "then": {"not": {"required": ["background_bottom_rgb"]}}},
            {"if": {"required": ["scene_path"], "anyOf": [
                {"required": ["background_top_rgb"]}, {"required": ["background_bottom_rgb"]},
            ]}, "then": {"required": ["background_type"]}},
        ],
    },
    annotations=CHANGES,
)
async def pro_visualize_scene(app, args):
    return await app.registry.run("pro_visualize_scene", lambda: app._locked(lambda: app.backend.visualize(
        "apply_scene", **args)))


@pro_tool(
    "pro_visualize_camera",
    "Inspect or apply the exact saved model's active view orientation, framing and perspective for Visualize. This configures the model view, not a named camera entity or lens. No save. For custom orientation, from_direction points from model toward camera and up_direction is the desired up axis.",
    object_schema({
        "document_path": STRING,
        "action": {"type": "string", "enum": ["inspect", "apply"], "default": "inspect"},
        "view": {"type": "string", "enum": ["current", "front", "back", "left", "right", "top", "bottom", "isometric", "dimetric", "trimetric", "custom"], "default": "isometric"},
        "from_direction": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}},
        "up_direction": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number"}},
        "fit": {"type": "boolean", "default": True},
        "zoom_factor": {"type": "number", "minimum": 0.25, "maximum": 2, "default": 1},
        "perspective": {"type": "boolean", "default": False},
        "object_sizes_away": {"type": "number", "minimum": 1, "maximum": 20, "default": 3,
            "description": "Perspective distance in object sizes, used only when perspective is true; not millimetres."}}, ("document_path",)) | {
        "allOf": [{
            "if": {"properties": {"view": {"const": "custom"}}, "required": ["view"]},
            "then": {"required": ["from_direction"]},
            "else": {"not": {"anyOf": [{"required": ["from_direction"]}, {"required": ["up_direction"]}]}},
        }],
    },
    annotations=CHANGES,
)
async def pro_visualize_camera(app, args):
    return await app.registry.run("pro_visualize_camera", lambda: app._locked(lambda: app.backend.visualize(
        "configure_camera", **args)))


@pro_tool(
    "pro_visualize_named_camera",
    "Inspect, create or update an owned native camera with absolute position/target in millimetres. Can activate, deactivate or delete only owned MCP cameras. Lens fields are readback-only. No save; verify actual Visualize export framing.",
    object_schema({
        "document_path": STRING,
        "action": {"type": "string", "enum": ["inspect", "apply", "deactivate", "delete"], "default": "inspect"},
        "name": {"type": "string", "pattern": "^MCP_[A-Za-z0-9_-]{1,80}$", "default": "MCP_Video"},
        "position_mm": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
        "target_mm": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
        "roll_deg": {"type": "number", "minimum": -3600, "maximum": 3600, "default": 0},
        "activate": {"type": "boolean", "default": True}, "allow_edit": dict(ALLOW_EDIT)}, ("document_path",)) | {
        "allOf": [{
            "if": {"properties": {"action": {"const": "apply"}}, "required": ["action"]},
            "then": {"required": ["position_mm", "target_mm"]},
            "else": {"not": {"anyOf": [{"required": ["position_mm"]}, {"required": ["target_mm"]}]},
                     "properties": {"roll_deg": {"const": 0}, "activate": {"const": True}}},
        }],
    },
    annotations=CHANGES,
)
async def pro_visualize_named_camera(app, args):
    return await app.registry.run("pro_visualize_named_camera", lambda: app._locked(lambda: app.backend.visualize(
        "named_camera", **args)))
