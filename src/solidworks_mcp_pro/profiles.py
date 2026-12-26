"""Which tools each tool profile publishes. Imports neither mcp nor COM code."""
from __future__ import annotations


PROFILES = ("full", "compact", "live")
COMPACT_TOOLS = frozenset({
    "pro_capabilities", "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job",
    "pro_operation", "pro_operations", "pro_result", "pro_run_plan", "pro_tool_help", "pro_doctor",
    "pro_validate_design", "pro_variant_study", "pro_shot_pack", "pro_capture_view", "pro_settings",
    "pro_context", "pro_build", "pro_edit", "pro_undo",
})
# A short list for working on the open model; pro_call reaches every other tool.
LIVE_TOOLS = frozenset({
    "pro_capture_view", "pro_tool_help", "pro_call", "pro_operation", "pro_result", "pro_settings",
    "pro_context", "pro_build", "pro_edit", "pro_undo", "pro_doctor",
})


def published(name: str, profile: str) -> bool:
    """True when tools/list of this profile contains the tool."""
    if profile not in PROFILES:
        raise ValueError("tool_profile must be " + " or ".join(PROFILES))
    if profile == "full":
        # The full profile lists every tool that pro_call could reach.
        return name != "pro_call"
    return name in (LIVE_TOOLS if profile == "live" else COMPACT_TOOLS)
