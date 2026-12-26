"""Which tools each tool profile publishes. Imports neither mcp nor COM code."""
from __future__ import annotations


PROFILES = ("full", "compact")
COMPACT_TOOLS = frozenset({
    "pro_capabilities", "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job",
    "pro_operation", "pro_operations", "pro_result", "pro_run_plan", "pro_tool_help", "pro_connection_doctor",
    "pro_validate_design", "pro_variant_study", "pro_shot_pack",
})


def published(name: str, profile: str) -> bool:
    """True when tools/list of this profile contains the tool."""
    if profile not in PROFILES:
        raise ValueError("tool_profile must be " + " or ".join(PROFILES))
    return profile == "full" or name in COMPACT_TOOLS
