"""Lasting PRO bridge edits need edit rights; allow_edit adopts only the exact active document."""
from concurrent.futures import Future
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from solidworks_mcp_pro import (animation_bridge, appearance_bridge, backend as backend_module, bending_bridge,
                                camera_bridge, color_bridge, diagnostics, named_camera_bridge, pose_bridge,
                                project_render_bridge, render_state_bridge, scene_bridge, visibility_bridge,
                                visualize_bridge)
from solidworks_mcp_pro.backend import NativeBackend
from solidworks_mcp_pro.diagnostics import RepairPlans
from solidworks_mcp_pro.native import binding
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.render_job import run_render_job
from solidworks_mcp_pro.storage import ArtifactStore


class Worker:
    def __init__(self):
        self.inside = False

    def submit(self, fn):
        future = Future()
        self.inside = True
        try:
            future.set_result(fn())
        except BaseException as exc:
            future.set_exception(exc)
        finally:
            self.inside = False
        return future


class Doc:
    def __init__(self, path):
        self.path = path

    def GetPathName(self):
        return self.path


class Session:
    def __init__(self, active):
        self.app = SimpleNamespace(ActiveDoc=active)
        self.records = []
        self.flags = []

    def _reattach_if_gone(self):
        pass

    def _ensure(self):
        return self.app

    def _require_model(self):
        if self.app.ActiveDoc is None:
            raise CadError("NO_ACTIVE_DOCUMENT", "An active document is required.")
        return self.app.ActiveDoc

    def _command_in_progress(self, value):
        self.flags.append(value)
        return False

    def rights(self, model):
        return next((record for record in self.records if record["model"] is model),
                    {"editable": False, "opened": False})

    def remember(self, model, *, editable=False, opened=False):
        for record in self.records:
            if record["model"] is model:
                record.update(editable=record["editable"] or editable, opened=record["opened"] or opened)
                return
        self.records.append({"model": model, "editable": editable, "opened": opened})


@pytest.fixture
def document(tmp_path):
    return str(tmp_path / "press.sldasm")


def make_backend(active):
    session = Session(active)
    backend = NativeBackend.__new__(NativeBackend)
    backend.upstream = SimpleNamespace(_worker=Worker(), _session=session)
    backend.repair_plans = RepairPlans()
    return backend, session


def recorder(monkeypatch, module, name, calls):
    def bridge(*args, **kwargs):
        calls.append((name, kwargs))
        return {"ok": True, "bridge": name}
    monkeypatch.setattr(module, name, bridge)


ASSIGNMENTS = [{"component": "Handle-1", "color_rgb": [10, 20, 30]}]


async def test_colorize_without_rights_is_refused_before_bridge(monkeypatch, document):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    backend, session = make_backend(Doc(document))
    result = await backend.colorize(document_path=document, assignments=ASSIGNMENTS)
    assert result["ok"] is False and result["code"] == "DOCUMENT_NOT_AUTHORIZED"
    assert result["mutation_started"] is False and result["error"]
    assert calls == [] and session.flags == []


async def test_colorize_dry_run_needs_no_rights(monkeypatch, document):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    backend, _ = make_backend(Doc(document))
    assert (await backend.colorize(document_path=document, assignments=ASSIGNMENTS, dry_run=True))["ok"]
    assert len(calls) == 1


async def test_allow_edit_adopts_exact_active_document(monkeypatch, document):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    active = Doc(document)
    backend, session = make_backend(active)
    assert (await backend.colorize(document_path=document, assignments=ASSIGNMENTS, allow_edit=True))["ok"]
    assert calls == [("colorize", {"document_path": document, "assignments": ASSIGNMENTS})]
    assert session.rights(active)["editable"] is True


async def test_allow_edit_adopts_the_untyped_document_that_solidworks_returns(monkeypatch, document):
    class Untyped:
        """ActiveDoc as it comes: without its interface, GetPathName is already the text."""
        def __init__(self, typed):
            self._oleobj_, self.GetPathName = typed, typed.path
    calls, active = [], Doc(document)
    recorder(monkeypatch, color_bridge, "colorize", calls)
    monkeypatch.setattr(binding, "module", lambda: SimpleNamespace(IModelDoc2="IModelDoc2"))
    monkeypatch.setattr(binding, "wrap", lambda value, interface: getattr(value, "_oleobj_", value))
    backend, session = make_backend(Untyped(active))
    assert (await backend.colorize(document_path=document, assignments=ASSIGNMENTS, allow_edit=True))["ok"]
    assert len(calls) == 1 and session.rights(active)["editable"] is True


async def test_allow_edit_compares_normalized_paths(monkeypatch, tmp_path):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    active = Doc(str(tmp_path / "sub" / ".." / "press.sldasm"))
    backend, session = make_backend(active)
    assert (await backend.colorize(document_path=str(tmp_path / "press.sldasm"), assignments=ASSIGNMENTS,
                                   allow_edit=True))["ok"]
    assert session.rights(active)["editable"] is True


async def test_allow_edit_never_adopts_another_active_document(monkeypatch, document, tmp_path):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    active = Doc(str(tmp_path / "other.sldasm"))
    backend, session = make_backend(active)
    result = await backend.colorize(document_path=document, assignments=ASSIGNMENTS, allow_edit=True)
    assert result["ok"] is False and result["code"] == "DOCUMENT_MISMATCH"
    assert result["mutation_started"] is False
    assert calls == [] and session.records == [] and session.rights(active)["editable"] is False


async def test_allow_edit_without_active_document(monkeypatch, document):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    backend, session = make_backend(None)
    result = await backend.colorize(document_path=document, assignments=ASSIGNMENTS, allow_edit=True)
    assert result["ok"] is False and result["code"] == "NO_ACTIVE_DOCUMENT"
    assert calls == [] and session.records == []


async def test_existing_edit_rights_reach_bridge_without_allow_edit(monkeypatch, document):
    calls = []
    recorder(monkeypatch, color_bridge, "colorize", calls)
    active = Doc(document)
    backend, session = make_backend(active)
    session.remember(active, editable=True)
    assert (await backend.colorize(document_path=document, assignments=ASSIGNMENTS))["ok"]
    assert len(calls) == 1


GATED = [
    ("visualize", "apply_appearances", appearance_bridge, "apply", {"assignments": ASSIGNMENTS}, True),
    ("visualize", "apply_scene", scene_bridge, "apply", {"floor_shadows": True}, True),
    ("visualize", "named_camera", named_camera_bridge, "configure",
     {"action": "apply", "position_mm": [1, 2, 3], "target_mm": [0, 0, 0]}, False),
    ("animation", "pose", pose_bridge, "pose", {"transforms": []}, True),
    ("animation", "visibility", visibility_bridge, "visibility",
     {"components": [{"component": "Sheet-1", "visible": True}]}, True),
    ("animation", "bend", bending_bridge, "apply", {"angle_deg": 45, "suppress_features": ["Flat"]}, False),
    ("animation", "configure", animation_bridge, "configure", {"configuration": "Open"}, False),
]


@pytest.mark.parametrize("kind,operation,module,method,arguments,has_dry_run", GATED)
async def test_lasting_bridge_edits_are_gated(monkeypatch, document, kind, operation, module, method, arguments,
                                              has_dry_run):
    calls = []
    recorder(monkeypatch, module, method, calls)
    active = Doc(document)
    backend, session = make_backend(active)
    values = {"document_path": document, **arguments}
    refused = await getattr(backend, kind)(operation, **values)
    assert refused["ok"] is False and refused["code"] == "DOCUMENT_NOT_AUTHORIZED"
    assert refused["mutation_started"] is False and calls == []
    if has_dry_run:
        assert (await getattr(backend, kind)(operation, **values, dry_run=True))["ok"]
        assert len(calls) == 1 and session.records == []
    assert (await getattr(backend, kind)(operation, **values, allow_edit=True))["ok"]
    assert calls[-1] == (method, values)
    assert session.rights(active)["editable"] is True


@pytest.mark.parametrize("kind,operation,module,method,arguments,_", GATED)
async def test_gated_bridge_refuses_mismatched_adoption(monkeypatch, document, tmp_path, kind, operation, module,
                                                        method, arguments, _):
    calls = []
    recorder(monkeypatch, module, method, calls)
    active = Doc(str(tmp_path / "other.sldasm"))
    backend, session = make_backend(active)
    result = await getattr(backend, kind)(operation, document_path=document, **arguments, allow_edit=True)
    assert result["ok"] is False and result["code"] == "DOCUMENT_MISMATCH"
    assert calls == [] and session.records == []


async def test_named_camera_inspection_is_not_gated(monkeypatch, document):
    calls = []
    recorder(monkeypatch, named_camera_bridge, "configure", calls)
    backend, _ = make_backend(Doc(document))
    assert (await backend.visualize("named_camera", document_path=document, action="inspect"))["ok"]
    assert len(calls) == 1


@pytest.mark.parametrize("kind,operation,module,method,arguments", [
    ("visualize", "configure_camera", camera_bridge, "configure_camera", {"action": "apply", "view": "front"}),
    ("animation", "inspect", animation_bridge, "inspect", {}),
    ("animation", "clone", animation_bridge, "clone", {"output_directory": "copy"}),
])
async def test_temporary_or_copy_operations_are_not_gated(monkeypatch, document, kind, operation, module, method,
                                                          arguments):
    calls = []
    recorder(monkeypatch, module, method, calls)
    backend, session = make_backend(Doc(document))
    assert (await getattr(backend, kind)(operation, document_path=document, **arguments))["ok"]
    assert len(calls) == 1 and session.records == []


async def test_diagnose_plan_and_state_restoration_are_not_gated(monkeypatch, document):
    backend, session = make_backend(Doc(document))
    monkeypatch.setattr(diagnostics, "diagnose", lambda session, **kwargs: {"ok": True, "healthy": True})
    backend.repair_plans.plan = lambda session, **kwargs: {"ok": True, "status": "planned"}
    monkeypatch.setattr(render_state_bridge, "camera_state", lambda app, action, **kwargs: {"ok": True})
    monkeypatch.setattr(render_state_bridge, "restore_poses", lambda app, **kwargs: {"ok": True, "verified": True})
    assert (await backend.health("diagnose", document_path=document))["ok"]
    assert (await backend.health("plan", document_path=document))["ok"]
    assert (await backend.camera_state("capture", document_path=document))["ok"]
    assert (await backend.pose_state("restore", document_path=document, states=[]))["ok"]
    assert session.records == []


def plan_backend(monkeypatch, active, document):
    backend, session = make_backend(active)
    backend.repair_plans._plans["repair-1"] = {"plan": {"document_path": document}, "result": None}
    applied = []
    backend.repair_plans.apply = lambda session, plan_id: applied.append(plan_id) or {"ok": True, "status": "applied"}
    return backend, session, applied


async def test_repair_apply_is_gated_on_the_plan_document(monkeypatch, document):
    active = Doc(document)
    backend, session, applied = plan_backend(monkeypatch, active, document)
    refused = await backend.health("apply", plan_id="repair-1")
    assert refused["code"] == "DOCUMENT_NOT_AUTHORIZED" and applied == []
    assert (await backend.health("apply", plan_id="repair-1", allow_edit=True))["ok"]
    assert applied == ["repair-1"] and session.rights(active)["editable"] is True


async def test_repair_apply_refuses_adoption_of_another_document(monkeypatch, document, tmp_path):
    backend, session, applied = plan_backend(monkeypatch, Doc(str(tmp_path / "other.sldasm")), document)
    result = await backend.health("apply", plan_id="repair-1", allow_edit=True)
    assert result["code"] == "DOCUMENT_MISMATCH" and applied == [] and session.records == []


async def test_project_render_stays_offline(monkeypatch):
    def offline():
        raise CadError("NOT_CONNECTED", "Start SOLIDWORKS")
    expected = {"ok": True, "images": [{"path": "render.png"}]}
    monkeypatch.setattr(project_render_bridge, "render", lambda **kwargs: expected)
    backend, session = make_backend(None)
    session._ensure = offline
    assert await backend.visualize("render_project", project_path="p.svpj", output_directory="out") == expected


def test_worker_health_reports_worker_or_unavailable():
    backend = NativeBackend.__new__(NativeBackend)
    backend.upstream = SimpleNamespace(_worker=SimpleNamespace(health=lambda: {"state": "idle", "queued": 0}))
    assert backend.worker_health() == {"state": "idle", "queued": 0}
    backend.upstream = SimpleNamespace(_worker=None)
    assert backend.worker_health() == {"state": "unavailable"}
    backend.upstream = SimpleNamespace(_worker=SimpleNamespace())
    assert backend.worker_health() == {"state": "unavailable"}


class JobBackend:
    def __init__(self):
        self.calls = []
        self.matrix = [1.0] * 16

    async def health(self, action, **kwargs):
        return {"ok": True, "healthy": True, "errors": []}

    async def colorize(self, **kwargs):
        self.calls.append(("colorize", deepcopy(kwargs)))
        return {"ok": True}

    async def animation(self, action, **kwargs):
        self.calls.append((action, deepcopy(kwargs)))
        if kwargs.get("dry_run"):
            return {"ok": True, "read_only": False, "components": [
                {"component": "Handle-1", "transform": list(self.matrix), "rigid_unit_scale": True,
                 "suppressed": False}]}
        return {"ok": True, "verified": True}

    async def camera_state(self, action, **kwargs):
        if action == "capture":
            return {"ok": True, "state": {"view": "original"}}
        return {"ok": True, "verified": True}

    async def pose_state(self, action, **kwargs):
        return {"ok": True, "verified": True}

    async def visualize(self, operation, **kwargs):
        if operation != "render":
            return {"ok": True}
        directory = Path(kwargs["output_dir"])
        directory.mkdir()
        Image.new("RGB", (kwargs["width"], kwargs["height"]), "navy").save(directory / "render.png")
        return {"ok": True, "images": [{"path": str(directory / "render.png")}]}


@pytest.mark.parametrize("allow_edit", [None, True])
async def test_render_job_passes_allow_edit_only_when_requested(tmp_path, allow_edit):
    path = tmp_path / "Assembly.sldasm"
    path.write_bytes(b"fixture")
    backend = JobBackend()
    extra = {} if allow_edit is None else {"allow_edit": True}
    result = await run_render_job(backend, ArtifactStore(tmp_path / "output"), document_path=str(path),
                                  mode="exploded", width=128, height=96, **extra,
                                  transforms=[{"component": "Handle-1", "position_mm": [1, 2, 3],
                                               "rotation_deg": [0, 0, 0]}],
                                  assignments=[{"component": "Handle-1", "color_rgb": [1, 2, 3]}])
    assert result["ok"], result
    mutating = [kwargs for _, kwargs in backend.calls if not kwargs.get("dry_run")]
    assert [name for name, kwargs in backend.calls if not kwargs.get("dry_run")] == ["colorize", "pose"]
    for kwargs in mutating:
        if allow_edit:
            assert kwargs["allow_edit"] is True
        else:
            assert "allow_edit" not in kwargs
    assert all("allow_edit" not in kwargs for _, kwargs in backend.calls if kwargs.get("dry_run"))


@pytest.fixture
def annotations(monkeypatch):
    seen = []
    monkeypatch.setattr(backend_module, "annotate_current",
                        lambda **kwargs: seen.append(kwargs), raising=True)
    return seen


@pytest.mark.parametrize("operation,module,method,arguments", [
    ("render", visualize_bridge, "render", {"output_dir": "render"}),
    ("export_project", visualize_bridge, "export_project", {"path": "model.svpj"}),
])
async def test_long_visualize_work_announces_six_hour_budget(monkeypatch, annotations, document, operation, module,
                                                             method, arguments):
    backend, _ = make_backend(Doc(document))
    monkeypatch.setattr(module, method, lambda *args, **kwargs: {"ok": True, "budgets": list(annotations)})
    result = await backend.visualize(operation, **arguments)
    assert any(item.get("budget_s") == 21600 for item in result["budgets"])


async def test_colorize_labels_its_native_call(monkeypatch, annotations, document):
    backend, _ = make_backend(Doc(document))
    monkeypatch.setattr(color_bridge, "colorize", lambda *args, **kwargs: {"ok": True})
    assert (await backend.colorize(document_path=document, assignments=ASSIGNMENTS, dry_run=True))["ok"]
    assert {"label": "colorize"} in annotations



async def test_repair_apply_refuses_a_path_other_than_the_plans(monkeypatch, document, tmp_path):
    backend, session, applied = plan_backend(monkeypatch, Doc(document), document)
    result = await backend.health("apply", plan_id="repair-1", document_path=str(tmp_path / "other.sldasm"),
                                  allow_edit=True)
    assert result["code"] == "DOCUMENT_MISMATCH" and applied == [] and session.records == []


@pytest.mark.parametrize("name,budget", [("export", 1800), ("open_part", 1800), ("save_assembly", 1800),
                                         ("make_drawing", 1800), ("get_status", None),
                                         ("check_interference", 1800), ("check_motion", 1800),
                                         ("swept_region", 1800), ("insert_component", 1800),
                                         ("replace_component", 1800)])
async def test_native_dispatch_labels_calls_with_tool_name(monkeypatch, name, budget):
    from solidworks_mcp_pro.native import runtime
    seen = []
    monkeypatch.setattr(runtime, "annotate_current", lambda **kwargs: seen.append(kwargs))
    session = SimpleNamespace(invoke=lambda tool, arguments: {"ok": True, "tool": tool})
    dispatch = runtime._Dispatch(SimpleNamespace(_worker=Worker(), _session=session))
    assert (await dispatch.call_tool(name, {}))["tool"] == name
    assert seen == [{"label": name, "budget_s": budget}]


async def test_variant_study_announces_two_hour_budget(monkeypatch, annotations):
    from solidworks_mcp_pro import variant_study
    monkeypatch.setattr(variant_study, "run_variant_study", lambda app, **kwargs: {"ok": True})
    backend = NativeBackend.__new__(NativeBackend)
    backend.upstream = SimpleNamespace(_worker=Worker(), _session=SimpleNamespace(
        _sw=object(), _reattach_if_gone=lambda: None))
    assert (await backend.variant_study())["ok"]
    assert any(item.get("budget_s") == 7200 for item in annotations)


class ComFailure(RuntimeError):
    hresult = -2147023174


ROUTES = [
    (color_bridge, "colorize", lambda backend, path: backend.colorize(document_path=path, assignments=ASSIGNMENTS,
                                                                      dry_run=True)),
    (visualize_bridge, "status", lambda backend, path: backend.visualize("status")),
    (animation_bridge, "inspect", lambda backend, path: backend.animation("inspect", document_path=path)),
]


@pytest.mark.parametrize("module,name,call", ROUTES)
async def test_bridge_calls_attach_again_first_and_once(monkeypatch, document, module, name, call):
    backend, session = make_backend(Doc(document))
    order = []
    monkeypatch.setattr(session, "_reattach_if_gone", lambda: order.append("reattach"))
    monkeypatch.setattr(module, name, lambda *args, **kwargs: order.append("bridge") or {"ok": True})
    assert (await call(backend, document))["ok"]
    assert order == ["reattach", "bridge"]


@pytest.mark.parametrize("module,name,call", ROUTES)
async def test_a_bridge_call_that_loses_solidworks_says_so(monkeypatch, document, module, name, call):
    backend, _ = make_backend(Doc(document))

    def lost(*args, **kwargs):
        raise ComFailure("RPC server is unavailable")

    monkeypatch.setattr(module, name, lost)
    with pytest.raises(CadError) as caught:
        await call(backend, document)
    assert caught.value.code == "CAD_DISCONNECTED"
    assert caught.value.details["outcome_may_be_indeterminate"] is True
    assert "get_status" in caught.value.details["hint"]


async def test_render_project_never_looks_for_solidworks(monkeypatch, document):
    backend, session = make_backend(Doc(document))
    monkeypatch.setattr(session, "_reattach_if_gone", lambda: pytest.fail("offline render touched CAD"))
    monkeypatch.setattr(project_render_bridge, "render", lambda **kwargs: {"ok": True})
    assert (await backend.visualize("render_project", project_path="p.svpj", output_directory="out"))["ok"]
