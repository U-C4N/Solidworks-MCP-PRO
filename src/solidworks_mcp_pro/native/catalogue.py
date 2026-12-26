"""Functional public signatures and independently implemented tool dispatch."""
from __future__ import annotations

from copy import deepcopy
from functools import lru_cache
from importlib import resources
import json

from mcp import types

from .errors import CadError


READ_ONLY = frozenset({"get_status", "list_documents", "list_bodies", "list_dimensions", "read_sketch",
    "list_features", "list_equations", "get_mass_properties", "get_bounding_box", "list_faces", "list_edges",
    "list_components", "get_assembly_bounding_box", "measure_distance", "check_printability", "slice_mesh",
    "compare_with_mesh", "check_interference", "measure"})
OFFLINE = frozenset({"slice_mesh"})
DOCUMENT_OPERATIONS = frozenset({"get_status", "new_part", "list_documents", "activate_document", "close_part",
    "save_part", "open_part", "new_assembly", "open_assembly", "save_assembly", "export", "screenshot", "make_drawing",
    "bom"})

# Tools that check edit rights themselves and record no undo unit: rebuild, and two that mix reads and writes.
SELF_GUARDED = frozenset({"rebuild", "custom_properties", "configurations"})


@lru_cache(maxsize=1)
def contracts() -> dict:
    return json.loads(resources.files(__package__).joinpath("contracts.json").read_text(encoding="utf-8"))


def _modules() -> dict:
    from . import assembly, documents, features, geometry, mesh, topology

    return {"documents": documents, "geometry": geometry, "features": features,
            "assembly": assembly, "topology": topology, "mesh": mesh}


def handler(name: str):
    if name not in contracts():
        raise CadError("UNKNOWN_TOOL", f"Unknown native tool {name!r}.")
    for module in _modules().values():
        if name in module.TOOLS:
            return module.TOOLS[name]
    raise CadError("ENGINE_CONTRACT_INCOMPLETE", f"Native implementation missing for {name!r}.")


def _described_schema(name: str, schema: dict) -> dict:
    """Return a copy of one contract schema with field descriptions filled in.

    A description already in contracts.json wins, then a "<tool>.<field>"
    override, then the generic text for that field name.
    """
    from .descriptions import FIELD_DESCRIPTIONS

    result = deepcopy(schema)
    for field, spec in result.get("properties", {}).items():
        if not isinstance(spec, dict) or spec.get("description"):
            continue
        text = FIELD_DESCRIPTIONS.get(f"{name}.{field}") or FIELD_DESCRIPTIONS.get(field)
        if text:
            spec["description"] = text
    return result


def list_tools() -> list[types.Tool]:
    from .descriptions import TOOL_DESCRIPTIONS

    return [types.Tool(name=name, description=TOOL_DESCRIPTIONS[name], inputSchema=_described_schema(name, schema))
            for name, schema in contracts().items()]


def tool_groups() -> dict[str, list[str]]:
    """Native tool names by implementing module, each list sorted."""
    known = contracts()
    return {group: sorted(name for name in module.TOOLS if name in known) for group, module in _modules().items()}


def validate_coverage() -> dict:
    """Return every implementation; contracts, handlers and descriptions must name the same tools."""
    from .descriptions import TOOL_DESCRIPTIONS

    places = {"contracts.json": set(contracts()),
              "TOOLS": {name for module in _modules().values() for name in module.TOOLS},
              "TOOL_DESCRIPTIONS": set(TOOL_DESCRIPTIONS)}
    known = set().union(*places.values())
    gaps = [f"{place} lacks {', '.join(sorted(known - names))}" for place, names in places.items() if known - names]
    if gaps:
        raise CadError("ENGINE_CONTRACT_INCOMPLETE", "The native catalogue is inconsistent: " + "; ".join(gaps) + ".")
    return {name: handler(name) for name in contracts()}
