"""Shared bridge helpers, truthful refusals and request keys; no CAD or renderer calls."""
from concurrent.futures import Future
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

from PIL import Image
import pytest

from solidworks_mcp_pro import (_bridge_common as common, animation_bridge, appearance_bridge, bending_bridge,
                                camera_bridge, color_bridge, design_validation, diagnostics, named_camera_bridge,
                                pose_bridge, project_render_bridge, scene_bridge, variant_study, visualize_bridge,
                                visualize_macro, visualizelaunch)
from solidworks_mcp_pro.backend import NativeBackend
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.storage import exclusive_file
from test_appearance_bridge import Model as AppearanceModel
from test_color_bridge import Model as ColorModel
from test_project_render_bridge import package
from test_server import FakeBackend


@pytest.mark.parametrize("error", [
    color_bridge.ColorError, appearance_bridge.AppearanceError, scene_bridge.SceneError, camera_bridge.CameraError,
    named_camera_bridge.NamedCameraError, pose_bridge.PoseError, animation_bridge.AnimationError,
    bending_bridge.BendingError, diagnostics.DiagnosticError, design_validation.DesignValidationError,
    visualizelaunch.VisualizeLaunchError, visualize_bridge.VisualizeError, visualize_macro.VisualizeMacroError,
    project_render_bridge.ProjectRenderError,
])
def test_bridge_errors_share_code_message_and_mutation_flag(error):
    refusal = error("SOME_CODE", "what went wrong")
    assert isinstance(refusal, common.BridgeError) and isinstance(refusal, RuntimeError)
    assert str(refusal) == "SOME_CODE: what went wrong"
    assert (refusal.code, refusal.message, refusal.mutation_started) == ("SOME_CODE", "what went wrong", False)
    assert error("SOME_CODE", "x", mutation_started=True).mutation_started is True
    assert error("SOME_CODE", "x", mutation_started=None).mutation_started is None


def test_variant_study_errors_stay_value_errors():
    assert issubclass(variant_study.VariantStudyError, ValueError)
    assert variant_study._sha is common.sha256_file


def test_same_file_with_missing_files_and_bad_values(tmp_path):
    missing = tmp_path / "missing.sldprt"
    assert common.same_file(missing, str(tmp_path / "sub" / ".." / "missing.sldprt"))
    assert not common.same_file(missing, tmp_path / "other.sldprt")
    for value in (None, "", 7, "bad\x00name"):
        assert not common.same_file(value, missing) and not common.same_file(missing, value)
    assert not common.same_file("", Path.cwd())


@pytest.mark.skipif(os.name == "nt", reason="needs symbolic links without extra Windows rights")
def test_same_file_through_symlinked_folder(tmp_path):
    folder = tmp_path / "real"
    folder.mkdir()
    (folder / "part.sldprt").write_bytes(b"part")
    (tmp_path / "link").symlink_to(folder, target_is_directory=True)
    assert common.same_file(folder / "part.sldprt", tmp_path / "link" / "part.sldprt")


@pytest.fixture
def junction(tmp_path):
    if os.name != "nt":
        pytest.skip("directory junctions exist on Windows only")
    import _winapi
    folder, link = tmp_path / "real", tmp_path / "junction"
    folder.mkdir()
    _winapi.CreateJunction(str(folder), str(link))
    yield folder, link
    os.rmdir(link)


def test_same_file_through_directory_junction(junction):
    folder, link = junction
    (folder / "part.sldprt").write_bytes(b"part")
    (folder / "other.sldprt").write_bytes(b"part")
    assert common.same_file(folder / "part.sldprt", link / "part.sldprt")
    assert not common.same_file(folder / "part.sldprt", link / "other.sldprt")


async def test_junction_path_is_accepted_by_authorization_and_appearance_bridge(junction):
    folder, link = junction
    (folder / "press.sldasm").write_bytes(b"assembly")
    (folder / "steel.p2m").write_bytes(b"material")
    backend, _ = native_backend(AppearanceModel(folder / "press.sldasm"), editable=False)
    result = await backend.visualize("apply_appearances", document_path=str(link / "press.sldasm"), allow_edit=True,
                                     assignments=[{"component": "Frame-1", "material_path": str(folder / "steel.p2m")}])
    assert result["ok"], result


def test_sha256_file(tmp_path):
    path = tmp_path / "x"
    path.write_bytes(b"abc")
    assert common.sha256_file(path) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_image_content_flags_uniform_frames_only():
    assert common.image_content(Image.new("RGB", (640, 360), (0, 0, 0)))["content_uniform"]
    assert common.image_content(Image.linear_gradient("L").resize((640, 360)))["content_uniform"] is False
    small_part = Image.new("RGB", (640, 640), "white")
    small_part.paste((0, 0, 0), (300, 300, 340, 340))
    assert common.image_content(small_part)["content_uniform"] is False


class Worker:
    def submit(self, fn):
        future = Future()
        try:
            future.set_result(fn())
        except BaseException as exc:
            future.set_exception(exc)
        return future


def native_backend(model, *, editable=True, changed=False):
    def require_model():
        if changed:
            raise CadError("ACTIVE_DOCUMENT_CHANGED", "The active CAD document changed.")
        return model

    session = SimpleNamespace(_ensure=lambda: SimpleNamespace(ActiveDoc=model), _require_model=require_model,
                              _reattach_if_gone=lambda: None, _command_in_progress=lambda flag: False,
                              _model="earlier target", rights=lambda document: {"editable": editable},
                              remember=lambda document, **kwargs: None)
    backend = NativeBackend.__new__(NativeBackend)
    backend.runtime = SimpleNamespace(_worker=Worker(), _session=session)
    return backend, session


class AppBackend(FakeBackend):
    """Fake native tools; colour, appearance and render calls take the real backend path."""

    def __init__(self, model=None):
        super().__init__()
        self.native, self.session = native_backend(model)

    async def colorize(self, **kwargs):
        return await self.native.colorize(**kwargs)

    async def visualize(self, operation, **kwargs):
        return await self.native.visualize(operation, **kwargs)


@pytest.fixture
async def application(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    apps = []

    async def make(model=None):
        app = ProApplication(AppBackend(model), tmp_path / "workspace")
        await app.initialize()
        apps.append(app)
        return app
    yield make
    for app in apps:
        await app.registry.drain()


async def finish(app, result):
    data = result.structuredContent
    if data.get("operation_status") == "running":
        data = (await app.call("pro_operation", {"operation_id": data["operation_id"],
                                                 "wait_seconds": 10})).structuredContent
    return data


def refused_unchanged(data, code):
    assert data["ok"] is False and data["code"] == code
    assert data["mutation_started"] is False and data.get("outcome_may_be_indeterminate") is not True
    return True


async def test_colorize_typo_then_corrected_call_with_the_same_request_id_runs(application, tmp_path):
    path = tmp_path / "press.sldasm"
    path.write_bytes(b"assembly")
    app = await application(ColorModel(path))
    arguments = {"document_path": str(path), "request_id": "paint",
                 "assignments": [{"component": "Frame-9", "color_rgb": [1, 2, 3]}]}
    typo = await finish(app, await app.call("pro_colorize", arguments))
    assert refused_unchanged(typo, "COMPONENT_NOT_UNIQUE") and typo["request_key_released"] is True
    arguments["assignments"][0]["component"] = "Frame-1"
    fixed = await finish(app, await app.call("pro_colorize", arguments))
    assert fixed["ok"] and fixed["verified"], fixed


async def test_appearances_on_a_wrong_document_path_then_corrected_call_runs(application, tmp_path):
    path, other, material = (tmp_path / name for name in ("press.sldasm", "other.sldasm", "steel.p2m"))
    for file in (path, other, material):
        file.write_bytes(b"fixture")
    app = await application(AppearanceModel(path))
    arguments = {"document_path": str(other),
                 "assignments": [{"component": "Frame-1", "material_path": str(material)}]}
    assert refused_unchanged(await finish(app, await app.call("pro_visualize_appearances", arguments)),
                             "DOCUMENT_MISMATCH")
    arguments["document_path"] = str(path)
    assert (await finish(app, await app.call("pro_visualize_appearances", arguments)))["ok"]


@pytest.fixture
def renderer(tmp_path, monkeypatch):
    executable = tmp_path / "OfflineRenderer.exe"
    executable.write_bytes(b"fixture, never executed")
    monkeypatch.setattr(project_render_bridge, "RENDERER_PATH", executable)
    running = []
    monkeypatch.setattr(project_render_bridge, "_running_renderers", lambda: list(running))

    def launch(argv, directory, timeout):
        Image.linear_gradient("L").resize((192, 128)).save(directory / "render.png")
        return {"pid": 100, "exit_code": 0}
    monkeypatch.setattr(project_render_bridge, "_launch", launch)
    return running


async def test_busy_renderer_is_retryable_and_frees_the_request_id(application, renderer, tmp_path):
    source = package(tmp_path / "scene.svpj")
    app = await application()
    arguments = {"project_path": str(source), "request_id": "shot", "width": 192, "height": 128}
    renderer.append({"pid": 9, "name": "OfflineRenderer.exe"})
    busy = await finish(app, await app.call("pro_visualize_render_project", arguments))
    assert refused_unchanged(busy, "RENDERER_BUSY") and busy["retryable"] is True
    renderer.clear()
    done = await finish(app, await app.call("pro_visualize_render_project", arguments))
    assert done["ok"] and len(done["image_artifacts"]) == 1, done


def test_second_render_is_busy_while_this_or_another_process_holds_the_lock(renderer, tmp_path):
    source = package(tmp_path / "scene.svpj")
    lock = project_render_bridge._lock_path()
    assert lock == Path(os.environ["SOLIDWORKS_MCP_PRO_STATE_DIR"]) / "render.lock"
    with exclusive_file(lock) as held:
        assert held
        with pytest.raises(project_render_bridge.ProjectRenderError, match="RENDERER_BUSY") as caught:
            project_render_bridge.render(source, tmp_path / "out", width=192, height=128)
        assert caught.value.mutation_started is False and not (tmp_path / "out").exists()
    holder = subprocess.Popen([sys.executable, "-c",
        "import sys\nfrom solidworks_mcp_pro.storage import exclusive_file\n"
        "with exclusive_file(sys.argv[1]) as held:\n print(held, flush=True)\n sys.stdin.read()", str(lock)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "True"
        with pytest.raises(project_render_bridge.ProjectRenderError, match="RENDERER_BUSY"):
            project_render_bridge.render(source, tmp_path / "out", width=192, height=128)
    finally:
        holder.communicate("")
    assert project_render_bridge.render(source, tmp_path / "out", width=192, height=128)["ok"]


async def test_status_answers_while_a_project_render_runs(application, monkeypatch, tmp_path):
    app = await application()
    app.backend.session._reattach_if_gone = lambda: pytest.fail("offline render touched CAD")

    def slow(**kwargs):
        time.sleep(0.5)
        return {"ok": True, "images": []}
    monkeypatch.setattr(project_render_bridge, "render", slow)
    started = await app.call("pro_visualize_render_project", {"project_path": "C:/a.svpj", "request_id": "slow"})
    assert started.structuredContent["operation_status"] == "running"
    before = time.perf_counter()
    assert not (await app.call("get_status", {})).isError
    assert time.perf_counter() - before < 0.3
    assert (await finish(app, started))["ok"]


async def test_switched_document_reaches_the_bridge_and_keeps_the_session_target(tmp_path):
    path = tmp_path / "press.sldasm"
    path.write_bytes(b"assembly")
    (tmp_path / "steel.p2m").write_bytes(b"material")
    backend, session = native_backend(AppearanceModel(path), changed=True)
    result = await backend.visualize("apply_appearances", document_path=str(path), dry_run=True,
        assignments=[{"component": "Frame-1", "material_path": str(tmp_path / "steel.p2m")}])
    assert result["ok"] and session._model == "earlier target"
    with pytest.raises(CadError, match="ACTIVE_DOCUMENT_CHANGED"):
        await backend.visualize("render", output_dir=tmp_path / "render")


@pytest.mark.parametrize("operation,module,name", [
    ("pose", pose_bridge, "pose"), ("inspect", animation_bridge, "inspect"),
    ("configure", animation_bridge, "configure"), ("clone", animation_bridge, "clone")])
async def test_switched_document_reaches_assembly_bridges(monkeypatch, operation, module, name):
    backend, session = native_backend(object(), changed=True)
    monkeypatch.setattr(module, name, lambda app, **kwargs: {"ok": True, **kwargs})
    result = await backend.animation(operation, document_path="C:/press.sldasm")
    assert result == {"ok": True, "document_path": "C:/press.sldasm"} and session._model == "earlier target"


async def test_render_project_without_native_runtime_is_unavailable():
    backend = NativeBackend.__new__(NativeBackend)
    backend.runtime = SimpleNamespace(_worker=None)
    result = await backend.visualize("render_project", project_path="p.svpj", output_directory="out")
    assert result["ok"] is False and result["code"] == "NATIVE_UNAVAILABLE"
