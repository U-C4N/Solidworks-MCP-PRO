"""Independent native engine adapter; every CAD access stays on its own STA."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
from typing import Any

from mcp import types

from ._bridge_common import same_file, typed
from .native.errors import CadError
from .native.session import disconnected
from .native.worker import annotate_current
from .validation import guard_native_write, normalize_args, validate_result

# A Visualize render or project export can legitimately hold the STA for hours.
VISUALIZE_BUDGET_S = 21600
VARIANT_STUDY_BUDGET_S = 7200
_LONG_VISUALIZE = frozenset({"render", "export_project"})
_GATED_VISUALIZE = frozenset({"apply_appearances", "apply_scene", "named_camera"})
_GATED_ANIMATION = frozenset({"pose", "visibility", "bend", "configure"})
# The edit group this operation opened with live("begin_group"). Every operation
# runs in its own task, so a call from outside never sees the group as its own.
_EDIT_GROUP: ContextVar[object | None] = ContextVar("edit_group", default=None)


def _require_target(session, document_path) -> None:
    """Attach the session's target, unless the call names its own document.

    A bridge that receives document_path checks the active document itself, so a
    user who switched documents gets that check instead of ACTIVE_DOCUMENT_CHANGED.
    The session keeps the target it had.
    """
    try:
        session._require_model()
    except Exception as exc:
        if document_path is None or getattr(exc, "code", None) != "ACTIVE_DOCUMENT_CHANGED":
            raise


def _authorize(session, app, document_path, allow_edit) -> dict | None:
    """Refuse a lasting edit of the active document unless it carries edit rights.

    allow_edit adopts the active document only when it is the file that
    document_path names. Returns a failure result instead of raising; None allows the call.
    """
    # Without its interface the path of the document cannot be read.
    model = typed(getattr(app, "ActiveDoc", None), "IModelDoc2")
    if model is None:
        return CadError("NO_ACTIVE_DOCUMENT", "An active part or assembly is required.",
                        mutation_started=False).result()
    if allow_edit is True:
        try:
            active_path = model.GetPathName()
        except Exception:
            active_path = None
        if not same_file(document_path, active_path):
            return CadError("DOCUMENT_MISMATCH",
                            "allow_edit adopts only the active document whose path equals document_path.",
                            mutation_started=False, document_path=None if document_path is None else str(document_path),
                            active_document_path=active_path if isinstance(active_path, str) else None).result()
        session.remember(model, editable=True)
        return None
    if session.rights(model)["editable"]:
        return None
    return CadError("DOCUMENT_NOT_AUTHORIZED",
                    "This edit changes an existing document; pass allow_edit=true for the exact active document "
                    "or open it with allow_edit=true.", mutation_started=False).result()


def _connected(session, function):
    """Run function on the live SOLIDWORKS; a connection lost on the way gets its own code."""
    # A session stand-in with a fixed application has nothing to attach again.
    getattr(session, "_reattach_if_gone", lambda: None)()
    try:
        return function()
    except Exception as exc:
        lost = disconnected(exc)
        if lost is None:
            raise
        raise lost from exc


class NativeBackend:
    def __init__(self) -> None:
        from .native.runtime import IndependentRuntime
        self.runtime = IndependentRuntime()
        from .diagnostics import RepairPlans
        self.repair_plans = RepairPlans()

    @property
    def upstream(self):
        """Compatibility alias for older PRO integrations; this is our own runtime."""
        return self.runtime

    @upstream.setter
    def upstream(self, runtime):
        self.runtime = runtime

    @property
    def instructions(self) -> str:
        return self.runtime.INSTRUCTIONS

    async def list_tools(self) -> list[types.Tool]:
        return await self.runtime.mcp.list_tools()

    async def call(self, name: str, arguments: dict[str, Any]) -> dict:
        arguments = guard_native_write(name, normalize_args(name, arguments))
        self._leave_foreign_group()
        worker = getattr(self.runtime, "_worker", None)
        if worker is not None and name in {"get_status", "get_mass_properties"}:
            def read():
                session = self.runtime._session
                annotate_current(label=name)
                try:
                    session._reattach_if_gone()
                    method = getattr(session, name)
                    # Assembly mass includes an EditRebuild during bounding-box
                    # evaluation. Keep the original guard for that path.
                    if name == "get_mass_properties" and int(session._require_model().GetType()) != 1:
                        return session.run_guarded(method, **arguments)
                    return method(**arguments)
                except Exception as exc:
                    return self.runtime._failure(exc)
            return validate_result(await asyncio.shield(asyncio.wrap_future(worker.submit(read))))
        try:
            result = await self.runtime.mcp.call_tool(name, arguments)
        finally:
            # A cancelled await cannot stop COM. Drain the worker before
            # releasing the outer operation lease.
            worker = getattr(self.runtime, "_worker", None)
            if worker is not None:
                try:
                    await asyncio.shield(asyncio.wrap_future(worker.submit(lambda: None)))
                except CadError:
                    # The worker refused the empty drain job (stalled, closing or
                    # full). That says nothing about the call that already ran.
                    pass
        if isinstance(result, dict):
            return validate_result(result)
        if isinstance(result, tuple) and len(result) == 2:
            if isinstance(result[1], dict):
                return validate_result(result[1])
            result = result[0]
        for block in result:
            if isinstance(block, types.TextContent):
                try:
                    value = json.loads(block.text)
                except (ValueError, TypeError):
                    continue
                if isinstance(value, dict):
                    return validate_result(value)
        raise RuntimeError("Unexpected native runtime response; refusing to report success")

    async def visualize(self, operation: str, *, allow_edit: bool = False, **kwargs) -> dict:
        from . import visualize_bridge
        worker = getattr(self.runtime, "_worker", None)
        if worker is None:
            return {"ok": False, "code": "NATIVE_UNAVAILABLE",
                    "error": "Visualize requires Windows and SOLIDWORKS 2025 or newer"}
        if operation == "render_project":
            # A saved .svpj renders offline: it needs neither SOLIDWORKS nor the
            # CAD worker, which stays free for other calls during the render.
            from . import project_render_bridge
            return await asyncio.shield(asyncio.to_thread(project_render_bridge.render, **kwargs))

        def run():
            session = self.runtime._session
            annotate_current(label=f"visualize.{operation}",
                             budget_s=VISUALIZE_BUDGET_S if operation in _LONG_VISUALIZE else None)
            values = dict(kwargs)
            exact_active = values.pop("_exact_active", False)
            return _connected(session, lambda: attached(session, values, exact_active))

        def attached(session, values, exact_active):
            app = session._ensure()
            exact_bridge = exact_active and operation in {"apply_appearances", "apply_scene", "configure_camera", "named_camera"}
            exact_document = operation in {"render", "export_project"} and "document_path" in values
            if exact_document:
                from .render_state_bridge import _model
                _model(app, values.pop("document_path"))
            if operation not in ("status", "enable", "open_project") and not exact_bridge and not exact_document:
                _require_target(session, values.get("document_path"))
            lasting = operation in _GATED_VISUALIZE and values.get("dry_run") is not True and not (
                operation == "named_camera" and values.get("action", "inspect") == "inspect")
            if lasting:
                refused = _authorize(session, app, values.get("document_path"), allow_edit)
                if refused is not None:
                    return refused
            if operation == "apply_appearances":
                from . import appearance_bridge
                return appearance_bridge.apply(app, **values)
            if operation == "apply_scene":
                from . import scene_bridge
                return scene_bridge.apply(app, **values)
            if operation == "configure_camera":
                from . import camera_bridge
                return camera_bridge.configure_camera(app, **values)
            if operation == "named_camera":
                from . import named_camera_bridge
                return named_camera_bridge.configure(app, **values)
            return getattr(visualize_bridge, operation)(app, **values)

        return await asyncio.shield(asyncio.wrap_future(worker.submit(run)))

    def guide(self) -> str:
        return self.runtime.guide()

    async def _workflow_native(self, function) -> dict:
        """Submit once and retain native ownership through cancellation.

        The enclosing operation owns the CAD lease. A cancelled await must not
        allow its cleanup to race a still-running STA mutation.
        """
        worker = getattr(self.runtime, "_worker", None)
        if worker is None:
            return {"ok": False, "code": "NATIVE_UNAVAILABLE", "error": "Windows and SOLIDWORKS required"}
        future = asyncio.wrap_future(worker.submit(lambda: _connected(self.runtime._session, function)))
        cancelled = False
        while True:
            try:
                result = await asyncio.shield(future)
                break
            except asyncio.CancelledError:
                if future.cancelled():
                    raise
                cancelled = True
            except Exception:
                if cancelled:
                    raise asyncio.CancelledError() from None
                raise
        if cancelled:
            raise asyncio.CancelledError()
        return result

    def _plan_document(self, plan_id):
        plans = getattr(getattr(self, "repair_plans", None), "_plans", None)
        record = plans.get(plan_id) if isinstance(plans, dict) and isinstance(plan_id, str) else None
        plan = record.get("plan") if isinstance(record, dict) else None
        return plan.get("document_path") if isinstance(plan, dict) else None

    async def health(self, operation: str, *, allow_edit: bool = False, **kwargs) -> dict:
        def run():
            from .diagnostics import diagnose
            session = self.runtime._session
            annotate_current(label=f"health.{operation}")
            if operation == "apply":
                requested = kwargs.pop("document_path", None)
                stored = self._plan_document(kwargs.get("plan_id"))
                if requested is not None and stored is not None and not same_file(requested, stored):
                    return CadError("DOCUMENT_MISMATCH", "document_path differs from the repair plan's document.",
                                    mutation_started=False, document_path=str(requested),
                                    plan_document_path=str(stored)).result()
                document_path = stored if stored is not None else requested
                # An unknown plan is rejected by RepairPlans.apply before any change.
                if document_path is not None:
                    refused = _authorize(session, session._ensure(), document_path, allow_edit)
                    if refused is not None:
                        return refused
            previous = None
            try:
                # The application flag batches COM reads without touching the
                # model, activating documents or creating an undo transaction.
                try:
                    previous = session._command_in_progress(True)
                except Exception:
                    if operation == "apply":
                        raise
                if operation == "diagnose":
                    return diagnose(session, **kwargs)
                if operation == "plan":
                    return self.repair_plans.plan(session, **kwargs)
                if operation == "apply":
                    return self.repair_plans.apply(session, **kwargs)
                raise ValueError("Unsupported health operation")
            finally:
                if previous is not None:
                    session._command_in_progress(previous)
        return await self._workflow_native(run)

    async def colorize(self, *, allow_edit: bool = False, **kwargs) -> dict:
        def run():
            from .color_bridge import colorize
            session = self.runtime._session
            annotate_current(label="colorize")
            app = session._ensure()
            if kwargs.get("dry_run") is not True:
                refused = _authorize(session, app, kwargs.get("document_path"), allow_edit)
                if refused is not None:
                    return refused
            previous = session._command_in_progress(True)
            try:
                return colorize(app, **kwargs)
            finally:
                session._command_in_progress(previous)
        return await self._workflow_native(run)

    async def settings(self, action: str, **options) -> dict:
        """Read, change or restore SOLIDWORKS settings; see settings.run_settings."""
        def run():
            from .settings import run_settings
            annotate_current(label=f"settings.{action}")
            return run_settings(self.runtime._session, action, **options)
        try:
            return await self._workflow_native(run)
        except CadError as exc:
            return exc.result()

    def _leave_foreign_group(self) -> None:
        """Close an edit group that another operation opened; this call is outside it."""
        session = getattr(self.runtime, "_session", None)
        group = getattr(session, "group", None)
        if group is not None and group is not _EDIT_GROUP.get():
            session.group = None

    async def live(self, operation: str, **kwargs) -> dict:
        """Run one public function of native/live.py on the CAD worker."""
        from .native import live
        function = None if operation.startswith("_") else getattr(live, operation, None)
        if getattr(function, "__module__", None) != live.__name__:
            raise ValueError("Unsupported live operation: " + operation)

        def run():
            annotate_current(label=f"live.{operation}")
            return function(self.runtime._session, **kwargs)
        try:
            result = await self._workflow_native(run)
        except CadError as exc:
            return exc.result()
        if operation == "begin_group" and isinstance(result, str):
            _EDIT_GROUP.set(self.runtime._session.group)
            return {"ok": True, "checkpoint": result}
        return result

    async def design_validate(self, **kwargs) -> dict:
        """Read exact active geometry without activating, rebuilding or saving."""
        def run():
            from .design_validation import validate_design
            annotate_current(label="design_validate")
            return validate_design(self.runtime._session._sw, **kwargs)
        return await self._workflow_native(run)

    async def variant_study(self, **kwargs) -> dict:
        """Run isolated part copies on the single native STA worker."""
        def run():
            from .variant_study import run_variant_study
            annotate_current(label="variant_study", budget_s=VARIANT_STUDY_BUDGET_S)
            return run_variant_study(self.runtime._session._sw, **kwargs)
        return await self._workflow_native(run)

    async def camera_state(self, action: str, **kwargs) -> dict:
        def run():
            from .render_state_bridge import camera_state
            annotate_current(label=f"camera_state.{action}")
            return camera_state(self.runtime._session._ensure(), action, **kwargs)
        return await self._workflow_native(run)

    async def pose_state(self, action: str, **kwargs) -> dict:
        if action != "restore":
            raise ValueError("Unsupported pose state operation")
        def run():
            from .render_state_bridge import restore_poses
            annotate_current(label="pose_state.restore")
            session = self.runtime._session
            previous = session._command_in_progress(True)
            try:
                return restore_poses(session._ensure(), **kwargs)
            finally:
                session._command_in_progress(previous)
        return await self._workflow_native(run)

    async def animation(self, operation: str, *, allow_edit: bool = False, **kwargs) -> dict:
        worker = getattr(self.runtime, "_worker", None)
        if worker is None:
            return {"ok": False, "code": "NATIVE_UNAVAILABLE", "error": "Assembly animation requires Windows and SOLIDWORKS"}

        def run():
            session = self.runtime._session
            annotate_current(label=f"animation.{operation}")
            return _connected(session, lambda: attached(session))

        def attached(session):
            from . import animation_bridge
            app = session._ensure()
            values = dict(kwargs)
            exact_active = values.pop("_exact_active", False)
            if not exact_active or operation not in {"pose", "visibility", "bend"}:
                _require_target(session, values.get("document_path"))
            if operation in _GATED_ANIMATION and values.get("dry_run") is not True:
                refused = _authorize(session, app, values.get("document_path"), allow_edit)
                if refused is not None:
                    return refused
            if operation in {"pose", "visibility", "bend"}:
                if operation == "pose":
                    from .pose_bridge import pose as target
                elif operation == "visibility":
                    from .visibility_bridge import visibility as target
                else:
                    from .bending_bridge import apply as target
                previous = session._command_in_progress(True)
                try:
                    return target(app, **values)
                finally:
                    session._command_in_progress(previous)
            if operation not in {"inspect", "configure", "clone"}:
                raise ValueError("Unsupported assembly animation operation")
            return getattr(animation_bridge, operation)(app, **values)

        return await asyncio.shield(asyncio.wrap_future(worker.submit(run)))

    def worker_health(self) -> dict:
        """The STA worker's state (idle/busy/stalled/closed) without queuing work."""
        worker = getattr(getattr(self, "runtime", None), "_worker", None)
        health = getattr(worker, "health", None)
        if not callable(health):
            return {"state": "unavailable"}
        try:
            report = health()
        except Exception:
            return {"state": "unavailable"}
        return report if isinstance(report, dict) else {"state": "unavailable"}

    def probe(self, function):
        """Queue function(session) on the CAD worker; returns its concurrent Future."""
        return self.runtime._worker.submit(lambda: function(self.runtime._session))

    def close(self) -> None:
        worker = getattr(self.runtime, "_worker", None)
        if worker is not None:
            worker.shutdown()
