"""Independent dispatch runtime; no external CAD MCP package is imported."""
from __future__ import annotations

import asyncio
from importlib import resources

from .catalogue import list_tools, validate_coverage
from .errors import CadError
from .session import NativeSession, disconnected
from .worker import StaWorker, annotate_current


INSTRUCTIONS = (
    "Independent SolidWorks MCP PRO native engine. Public units are millimetres, degrees and kilograms. "
    "The default box profile is on Front (XY), extruded along +Z; SOLIDWORKS world up is +Y. "
    "Call get_status to attach to running CAD. Create new documents for modeling. "
    "Existing documents require explicit allow_edit=true on open_part/open_assembly/activate_document. "
    "Tools use the exact active target and never silently retarget another document. "
    "Read native failures, postconditions, rollback scope and measurements. Do not repeat uncertain operations. "
    "Entity IDs expire after model/configuration changes. Read solidworks://guide."
)


# Announced stall budgets (seconds) for native tools that legitimately run long.
CALL_BUDGETS = {name: 1800.0 for name in (
    "export", "make_drawing", "open_part", "open_assembly", "save_part", "save_assembly",
    "check_interference", "check_motion", "swept_region", "insert_component", "replace_component")}


def failure(exc):
    exc = disconnected(exc) or exc
    if isinstance(exc, CadError):
        return exc.result()
    return {"ok": False, "code": "NATIVE_API_ERROR", "error": f"{type(exc).__name__}: {str(exc)[:1000]}"}


class _Dispatch:
    def __init__(self, runtime):
        self.runtime = runtime

    async def list_tools(self):
        return list_tools()

    async def call_tool(self, name, arguments):
        def run():
            annotate_current(label=name, budget_s=CALL_BUDGETS.get(name))
            return self.runtime._session.invoke(name, arguments)
        future = self.runtime._worker.submit(run)
        return await asyncio.shield(asyncio.wrap_future(future))


class IndependentRuntime:
    INSTRUCTIONS = INSTRUCTIONS
    _failure = staticmethod(failure)

    def __init__(self):
        validate_coverage()
        self._worker = StaWorker(NativeSession)
        self._session = self._worker.session
        self.mcp = _Dispatch(self)

    @staticmethod
    def guide():
        return resources.files(__package__).joinpath("guide.md").read_text(encoding="utf-8")

