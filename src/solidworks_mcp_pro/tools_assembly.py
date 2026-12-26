"""PRO tools for assembly configurations, poses and sheet-bending animation."""
from __future__ import annotations

from .fast_tools import ALLOW_EDIT, STRING, object_schema
from .tool_registry import CHANGES, READS, WRITES, pro_tool


async def _animation(app, name, action, args):
    return await app.registry.run(name, lambda: app._locked(lambda: app.backend.animation(action, **args)))


@pro_tool(
    "pro_assembly_configurations",
    "Inspect native assembly and component configurations of the exact saved assembly. No mutations.",
    object_schema({"document_path": STRING}, ("document_path",)),
    annotations=READS,
)
async def pro_assembly_configurations(app, args):
    return await _animation(app, "pro_assembly_configurations", "inspect", args)


@pro_tool(
    "pro_sheet_bend",
    "Create or update an owned geometric sheet-bending configuration in an exact saved part copy. Constant thickness, circular bends and conserved developed length; native solid volume is verified. This is geometric animation, not forming simulation. No save.",
    object_schema({
        "document_path": STRING,
        "angle_deg": {"type": "number", "anyOf": [{"const": 0}, {"minimum": 0.01, "maximum": 90}]},
        "bottom_offset_mm": {"type": "number", "minimum": -1000, "maximum": 1000, "default": 0},
        "configuration": {"type": "string", "pattern": "^MCP_Bend[A-Za-z0-9_-]{0,80}$", "default": "MCP_Bend"},
        "feature_name": {"type": "string", "pattern": "^MCP_Bend[A-Za-z0-9_-]{0,80}$", "default": "MCP_BendBody"},
        "suppress_features": {"type": "array", "minItems": 1, "maxItems": 64, "uniqueItems": True,
                              "items": {"type": "string", "minLength": 1, "maxLength": 256}},
        "length_mm": {"type": "number", "minimum": 0.1, "maximum": 10000, "default": 90},
        "depth_mm": {"type": "number", "minimum": 0.1, "maximum": 10000, "default": 80},
        "thickness_mm": {"type": "number", "minimum": 0.01, "maximum": 1000, "default": 1.5},
        "flat_mm": {"type": "number", "minimum": 0.1, "maximum": 10000, "default": 36},
        "inner_radius_mm": {"type": "number", "minimum": 0.01, "maximum": 1000, "default": 2},
        "allow_edit": dict(ALLOW_EDIT)}, ("document_path", "angle_deg", "suppress_features")),
    annotations=CHANGES,
)
async def pro_sheet_bend(app, args):
    return await _animation(app, "pro_sheet_bend", "bend", args)


@pro_tool(
    "pro_assembly_visibility",
    "Hide or show exact top-level components for staged assembly renders. Native readback and rollback on failure; no rebuild or save. dry_run with [] inventories visibility.",
    object_schema({
        "document_path": STRING, "dry_run": {"type": "boolean", "default": False}, "allow_edit": dict(ALLOW_EDIT),
        "components": {"type": "array", "maxItems": 128, "items": object_schema({
            "component": STRING, "visible": {"type": "boolean"}}, ("component", "visible"))}}, ("document_path", "components")) | {
        "allOf": [{
            "if": {"properties": {"dry_run": {"const": True}}, "required": ["dry_run"]},
            "else": {"properties": {"components": {"minItems": 1}}},
        }],
    },
    annotations=CHANGES,
)
async def pro_assembly_visibility(app, args):
    return await _animation(app, "pro_assembly_visibility", "visibility", args)


@pro_tool(
    "pro_assembly_configure",
    "Select an existing native assembly configuration OR exact top-level component configurations. Preflight, native readback and rollback on failure; no save.",
    object_schema({
        "document_path": STRING, "configuration": STRING, "allow_edit": dict(ALLOW_EDIT),
        "components": {"type": "array", "minItems": 1, "maxItems": 128,
            "items": object_schema({"component": STRING, "configuration": STRING}, ("component", "configuration"))}}, ("document_path",)) | {
        "oneOf": [{"required": ["configuration"]}, {"required": ["components"]}],
    },
    annotations=CHANGES,
)
async def pro_assembly_configure(app, args):
    return await _animation(app, "pro_assembly_configure", "configure", args)


@pro_tool(
    "pro_assembly_clone",
    "Create an isolated native Pack and Go copy with its referenced CAD files in a new absolute directory. Refuses existing destinations. Does not activate the copy.",
    object_schema({
        "document_path": STRING, "output_directory": STRING,
        "prefix": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,48}$", "default": "Animation_",
            "description": "Unique filename prefix; avoid names of documents already open in SOLIDWORKS."}}, ("document_path", "output_directory")),
    annotations=WRITES,
)
async def pro_assembly_clone(app, args):
    return await _animation(app, "pro_assembly_clone", "clone", args)


@pro_tool(
    "pro_assembly_pose",
    "Apply absolute transforms to exact top-level assembly components in a batch. Native readback and rollback on failure; no rebuild or save. Mates can override transforms on a later rebuild. dry_run=true inventories poses.",
    object_schema({
        "document_path": STRING, "dry_run": {"type": "boolean", "default": False}, "allow_edit": dict(ALLOW_EDIT),
        "transforms": {"type": "array", "maxItems": 128, "items": object_schema({
            "component": STRING,
            "position_mm": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
            "rotation_deg": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "number", "minimum": -3600, "maximum": 3600}}},
            ("component", "position_mm", "rotation_deg"))}}, ("document_path", "transforms")),
    annotations=CHANGES,
)
async def pro_assembly_pose(app, args):
    return await _animation(app, "pro_assembly_pose", "pose", args)
