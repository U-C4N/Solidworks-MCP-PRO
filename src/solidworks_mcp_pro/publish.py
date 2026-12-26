"""What clients see: lean tool descriptors, small inline images and the guide by topic.

Nothing here decides what a call may do. The server validates every call
against the full schemas, so a lean schema only has to be shorter and never
stricter than the full one.
"""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from importlib import resources
from io import BytesIO
import re

from mcp import types

from .design_validation import KINDS, UNITS, assertion_schema


# The hint values the MCP specification assumes when a hint is absent.
HINT_DEFAULTS = {"readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True}
NULL = {"type": "null"}
_TOPIC = re.compile(r"^<!-- topic: ([a-z]+) -->$", re.M)


def _flat_assertions(schema: dict) -> dict:
    """One item shape for all kinds instead of an exclusive branch per kind."""
    text, number = {"type": "string"}, {"type": "number"}
    tolerance = {"type": "number", "minimum": 0}
    return {"type": "array", "minItems": schema["minItems"], "maxItems": schema["maxItems"],
            "description": ("Give expected, or min and/or max. dimension: name, mm or deg; "
                            "mass: kg; volume: mm3; bbox_size: axis, mm; distance: component_a, component_b, mm."),
            "items": {"type": "object", "required": ["id", "kind", "unit", "abs_tolerance"], "properties": {
                "id": text, "kind": {"enum": sorted(KINDS)}, "unit": {"enum": sorted({"deg", *UNITS.values()})},
                "expected": number, "min": number, "max": number, "abs_tolerance": tolerance,
                "rel_tolerance": {**tolerance, "maximum": 1, "default": 0},
                "name": text, "axis": {"enum": ["x", "y", "z"]}, "component_a": text, "component_b": text}}}


def _without_null(node: dict) -> dict:
    """Drop the null branch of an anyOf and merge a single branch that is left."""
    branches = [branch for branch in node["anyOf"] if branch != NULL]
    if len(branches) == len(node["anyOf"]) or not branches:
        return node
    rest = {key: value for key, value in node.items() if key != "anyOf"}
    return {**branches[0], **rest} if len(branches) == 1 else {**rest, "anyOf": branches}


def lean_schema(schema: dict) -> dict:
    """A shorter schema that accepts at least everything the given one accepts."""
    node = dict(schema)
    if node.get("additionalProperties") is False:
        del node["additionalProperties"]
    if node.get("required") == []:
        del node["required"]
    if node.get("type") == "string" and node.get("minLength") == 1 and node.get("maxLength") == 4096:
        del node["minLength"], node["maxLength"]
    if "default" in node and node["default"] is None and "anyOf" in node:
        lean = _without_null(node)
        if lean is not node:
            node = lean
            del node["default"]
            if len(node.get("allOf", [])) == 1 and "anyOf" in node["allOf"][0]:
                node["allOf"] = [_without_null(node["allOf"][0])]
    if len(node.get("allOf", [])) == 1:
        # The wrapped constraint is the stricter of two that say the same thing.
        (constraint,) = node.pop("allOf")
        node.update(constraint)
        return lean_schema(node)
    if isinstance(node.get("properties"), dict):
        node["properties"] = {name: lean_schema(value) for name, value in node["properties"].items()}
    if isinstance(node.get("items"), dict):
        node["items"] = lean_schema(node["items"])
    for union in ("allOf", "anyOf"):
        if union in node:
            node[union] = [lean_schema(branch) for branch in node[union]]
    # A looser branch inside not, if or oneOf would make the whole schema
    # stricter, so those stay as they are.
    return node


def lean_tool(tool: types.Tool) -> types.Tool:
    """A copy of the descriptor for tools/list and pro_tool_help."""
    schema = deepcopy(tool.inputSchema)
    assertions = schema.get("properties", {}).get("assertions")
    if assertions is not None and assertions == assertion_schema():
        schema["properties"]["assertions"] = _flat_assertions(assertions)
    annotations = None
    if tool.annotations is not None:
        hints = {key: value for key, value in tool.annotations.model_dump(exclude_none=True).items()
                 if key not in HINT_DEFAULTS or value is not HINT_DEFAULTS[key]}
        annotations = types.ToolAnnotations(**hints) if hints else None
    return tool.model_copy(update={"inputSchema": lean_schema(schema), "annotations": annotations})


def image_size(raw: bytes) -> tuple[int, int]:
    """Width and height from the header; the pixels are not decoded."""
    from PIL import Image

    with Image.open(BytesIO(raw)) as image:
        return image.size


def shrink_image(raw: bytes, max_px: int) -> tuple[bytes, int, int]:
    """Scale a PNG or JPEG so its long side is at most max_px; smaller ones pass unchanged."""
    from PIL import Image

    with Image.open(BytesIO(raw)) as image:
        width, height = image.size
        longest = max(width, height)
        if longest <= max_px:
            return raw, width, height
        size = (max(1, round(width * max_px / longest)), max(1, round(height * max_px / longest)))
        kind = image.format
        if image.mode not in ("L", "LA", "RGB", "RGBA", "CMYK"):
            # Palette and bilevel pictures cannot be resampled smoothly.
            image = image.convert("RGBA" if "transparency" in image.info else "RGB")
        small = image.resize(size, Image.Resampling.LANCZOS)
    stream = BytesIO()
    small.save(stream, kind, **({"quality": 90} if kind == "JPEG" else {"optimize": True}))
    return stream.getvalue(), *size


@lru_cache(maxsize=1)
def guide_text() -> str:
    """The whole guide: the index followed by every topic section."""
    return resources.files("solidworks_mcp_pro").joinpath("guide.md").read_text(encoding="utf-8")


def guide_index() -> str:
    return _TOPIC.split(guide_text())[0].strip()


def guide_topics() -> dict[str, str]:
    """Section text by topic name, in the order of the file."""
    parts = _TOPIC.split(guide_text())
    return {name: text.strip() for name, text in zip(parts[1::2], parts[2::2])}
