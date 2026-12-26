"""Small public contracts for server-side workflows and on-demand results."""
from mcp import types

from .profiles import COMPACT_TOOLS  # noqa: F401 - re-exported
from .tool_registry import REGISTRY


VIEW = {"type": "string", "enum": ["summary", "full"]}
STRING = {"type": "string", "minLength": 1, "maxLength": 4096}
REQUEST = {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,128}$"}
ALLOW_EDIT = {"type": "boolean", "default": False,
              "description": "Adopt the active document for this edit when its path equals document_path."}


def object_schema(properties, required=()):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False}


RGB_ASSIGNMENTS = {"type": "array", "minItems": 1, "maxItems": 128, "items": object_schema({
    "component": STRING,
    "color_rgb": {"type": "array", "minItems": 3, "maxItems": 3,
                  "items": {"type": "integer", "minimum": 0, "maximum": 255}},
}, ("color_rgb",))}
TRANSFORMS = {"type": "array", "minItems": 1, "maxItems": 128, "items": object_schema({
    "component": STRING,
    "position_mm": {"type": "array", "minItems": 3, "maxItems": 3,
                    "items": {"type": "number", "minimum": -1000000, "maximum": 1000000}},
    "rotation_deg": {"type": "array", "minItems": 3, "maxItems": 3,
                     "items": {"type": "number", "minimum": -3600, "maximum": 3600}},
}, ("component", "position_mm", "rotation_deg"))}


def _listed(names):
    return [REGISTRY[name].tool() for name in names]


def fast_tools() -> list[types.Tool]:
    from . import tools_core, tools_workflows  # noqa: F401 - declares the tools

    return _listed(("pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job", "pro_result", "pro_tool_help"))


def __getattr__(name):
    # Derived on use: tools_workflows itself needs the schema parts above.
    if name == "NEW_WORKFLOWS":
        from . import tools_workflows  # noqa: F401 - declares the workflows

        return frozenset(spec.name for spec in REGISTRY.values() if spec.workflow)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
