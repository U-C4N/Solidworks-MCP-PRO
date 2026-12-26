"""Public contracts for the v0.6 engineering and presentation workflows."""
from mcp import types

from .tool_registry import REGISTRY


def release_tools() -> list[types.Tool]:
    from . import tools_core, tools_workflows  # noqa: F401 - declares the tools

    return [REGISTRY[name].tool() for name in (
        "pro_connection_doctor", "pro_validate_design", "pro_variant_study", "pro_shot_pack")]
