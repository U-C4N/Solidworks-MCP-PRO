"""The one place where a PRO tool is declared: contract, handler and call policy.

A tools_*.py module declares each tool with @pro_tool on its handler,
`async def handler(app, args) -> dict`; server.py imports those modules.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Awaitable, Callable

from mcp import types


# Tool annotations: only reads, writes new output files, changes existing work.
READS = types.ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
WRITES = types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False)
CHANGES = types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

# tools/list order of 0.8.0; later tools follow in declaration order.
ORDER_080 = (
    "pro_capabilities", "pro_run_plan", "pro_operations", "pro_operation", "pro_audit_tail", "pro_inspect_stl",
    "pro_preview_stl", "pro_preview_model", "pro_capture_view", "pro_verify_volume", "pro_visualize_status",
    "pro_visualize_render", "pro_visualize_export", "pro_visualize_render_project", "pro_visualize_open_project",
    "pro_visualize_appearances", "pro_visualize_scene", "pro_visualize_camera", "pro_assembly_configurations",
    "pro_visualize_named_camera", "pro_sheet_bend", "pro_assembly_visibility", "pro_assembly_configure",
    "pro_assembly_clone", "pro_assembly_pose", "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job",
    "pro_result", "pro_tool_help", "pro_connection_doctor", "pro_validate_design", "pro_variant_study",
    "pro_shot_pack",
)


@dataclass(frozen=True)
class ProTool:
    name: str
    description: str
    schema: dict
    annotations: types.ToolAnnotations
    handler: Callable[..., Awaitable[dict]]
    # Never waits on the execution lock, so it also runs while the STA worker
    # is stalled. A callable decides from the arguments of one call.
    lock_free: bool | Callable[[dict], bool] = False
    # A server-side workflow: summarised, with its evidence kept as an artifact.
    workflow: bool = False
    # The reply is never summarised.
    raw: bool = False

    def skips_lock(self, args: dict) -> bool:
        return self.lock_free(args) if callable(self.lock_free) else self.lock_free

    def tool(self) -> types.Tool:
        """A fresh MCP descriptor; callers may change it."""
        return types.Tool(name=self.name, description=self.description, inputSchema=deepcopy(self.schema),
                          annotations=self.annotations.model_copy())


REGISTRY: dict[str, ProTool] = {}


def pro_tool(name: str, description: str, schema: dict, *, annotations: types.ToolAnnotations,
             lock_free: bool | Callable[[dict], bool] = False, workflow: bool = False, raw: bool = False):
    """Declare a PRO tool on its handler, which stays an ordinary function."""
    def declare(handler):
        if name in REGISTRY:
            raise ValueError(f"PRO tool {name} is already declared in {REGISTRY[name].handler.__module__}")
        REGISTRY[name] = ProTool(name, description, schema, annotations, handler, lock_free, workflow, raw)
        return handler
    return declare


def tools() -> list[types.Tool]:
    """Descriptors of every declared tool, in tools/list order."""
    later = [name for name in REGISTRY if name not in ORDER_080]
    return [REGISTRY[name].tool() for name in (*ORDER_080, *later)]
