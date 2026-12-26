"""0.8.0 server wiring: error envelope, persistent registry, stall fail-fast, allow_edit, help, selftest."""
import asyncio
from contextlib import asynccontextmanager
import json
import time

import pytest

from solidworks_mcp_pro import server as server_module
from solidworks_mcp_pro.native.catalogue import list_tools as list_native_tools, tool_groups
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.storage import CadLease
from test_fast_server import WorkflowBackend
from test_server import FakeBackend


ENVELOPE = ("code", "message", "hint", "retryable", "mutation_started")
ALLOW_EDIT_TOOLS = (
    "pro_colorize", "pro_render_job", "pro_repair", "pro_visualize_appearances", "pro_visualize_scene",
    "pro_visualize_named_camera", "pro_assembly_pose", "pro_assembly_visibility", "pro_assembly_configure",
    "pro_sheet_bend",
)


class StallBackend(WorkflowBackend):
    def __init__(self, state="idle"):
        super().__init__()
        self.state = state

    def worker_health(self):
        return {"state": self.state}


async def make_app(tmp_path, monkeypatch, backend, profile="full"):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    app = ProApplication(backend, tmp_path / "workspace", tool_profile=profile)
    await app.initialize()
    return app


@pytest.mark.parametrize("profile", ["full", "compact"])
async def test_native_failure_carries_envelope_in_structured_and_text(tmp_path, monkeypatch, profile):
    backend = FakeBackend()
    app = await make_app(tmp_path, monkeypatch, backend, profile)
    result = await app.call("native_failure", {})
    assert result.isError is True
    text = json.loads(result.content[0].text)
    for payload in (result.structuredContent, text):
        for key in ENVELOPE:
            assert key in payload, (key, payload)
        assert payload["message"] == "TEST_NATIVE_FAILURE"
        assert isinstance(payload["retryable"], bool)
    if profile == "compact":
        assert result.structuredContent["details_uri"]
    await app.registry.drain()


async def test_schema_violation_names_json_pointer_field(tmp_path, monkeypatch):
    backend = WorkflowBackend()
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    result = await app.call("pro_colorize", {"document_path": "C:/m.sldprt", "request_id": "bad",
                                             "assignments": [{"color_rgb": [1, 2]}]})
    assert result.isError
    data = result.structuredContent
    assert data["code"] == "INVALID_ARGUMENT"
    assert data["field"] == "/assignments/0/color_rgb"
    assert data["mutation_started"] is False and data["retryable"] is False
    assert data["hint"]
    assert not backend.color_calls


async def test_request_ids_never_hit_capacity_and_conflicts_are_reported(tmp_path, monkeypatch):
    backend = WorkflowBackend()
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    for index in range(300):
        result = await app.call("pro_colorize", {"document_path": "C:/m.sldprt", "request_id": f"c{index}",
                                                 "assignments": [{"color_rgb": [1, 2, 3]}]})
        assert not result.isError, result.structuredContent
    assert len(backend.color_calls) == 300
    conflict = await app.call("pro_colorize", {"document_path": "C:/m.sldprt", "request_id": "c299",
                                               "assignments": [{"color_rgb": [9, 9, 9]}]})
    assert conflict.structuredContent["ok"] is False
    assert "different arguments" in conflict.structuredContent["message"]
    assert len(backend.color_calls) == 300
    assert all(len(value) == 64 for value in app.request_payloads.values())
    await app.registry.drain()


def test_key_bookkeeping_is_bounded_fifo(tmp_path):
    app = ProApplication(FakeBackend(), tmp_path / "workspace")
    for index in range(4100):
        app._key("x", f"r{index}", {"index": index})
    assert len(app.request_payloads) == 4096
    assert "x:r0" not in app.request_payloads and "x:r4099" in app.request_payloads


async def test_registry_journal_lives_in_workspace(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, FakeBackend())
    assert app.registry.journal_path == tmp_path / "workspace" / "operations.jsonl"


async def test_stalled_worker_fails_fast_without_native_call(tmp_path, monkeypatch):
    backend = StallBackend("stalled")
    app = await make_app(tmp_path, monkeypatch, backend)
    result = await app.call("get_status", {})
    data = result.structuredContent
    assert result.isError and data["code"] == "NATIVE_WORKER_STALLED"
    assert data["retryable"] is True and data["mutation_started"] is False
    assert data["worker"] == {"state": "stalled"}
    assert backend.calls == []


async def test_waiting_call_stops_once_worker_stalls(tmp_path, monkeypatch):
    backend = StallBackend("busy")
    app = await make_app(tmp_path, monkeypatch, backend)
    lock = app.engine.execution_lock
    await lock.acquire()
    try:
        async def flip():
            await asyncio.sleep(0.2)
            backend.state = "stalled"
        flipper = asyncio.create_task(flip())
        started = time.monotonic()
        result = await asyncio.wait_for(app.call("get_status", {}), timeout=3)
        assert time.monotonic() - started < 3
        await flipper
    finally:
        lock.release()
    assert result.structuredContent["code"] == "NATIVE_WORKER_STALLED"
    assert result.structuredContent["retryable"] is True
    assert backend.calls == []
    # The abandoned wait never keeps the lock.
    backend.state = "idle"
    after = await asyncio.wait_for(app.call("get_status", {}), timeout=3)
    assert not after.isError and backend.calls == [("get_status", {})]
    assert not lock.locked()


async def test_stalled_worker_blocks_real_plan_but_not_dry_run(tmp_path, monkeypatch):
    backend = StallBackend("stalled")
    app = await make_app(tmp_path, monkeypatch, backend)
    executed = []
    original = app.engine.execute

    async def execute(steps, **kwargs):
        executed.append(kwargs)
        return await original(steps, **kwargs)

    app.engine.execute = execute
    steps = [{"tool": "new_part", "arguments": {}}]
    result = await app.call("pro_run_plan", {"request_id": "p1", "dry_run": False, "steps": steps})
    assert result.structuredContent["code"] == "NATIVE_WORKER_STALLED"
    assert executed == [] and backend.calls == []
    dry = await app.call("pro_run_plan", {"request_id": "p2", "steps": steps})
    assert not dry.isError and executed == [{"request_id": "p2", "dry_run": True}]


async def test_capabilities_name_journal_worker_and_envelope(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, FakeBackend())
    data = (await app.call("pro_capabilities", {})).structuredContent
    limits = " ".join(data["limits"])
    assert "Replay protection lasts one server process" not in limits
    assert "operations.jsonl" in limits
    assert data["worker"] == {"state": "unavailable"}
    assert data["error_envelope"] == ["code", "message", "hint", "retryable", "mutation_started", "field"]
    stalled = await make_app(tmp_path / "other", monkeypatch, StallBackend("busy"))
    assert (await stalled.call("pro_capabilities", {})).structuredContent["worker"] == {"state": "busy"}


async def test_tool_help_without_tool_lists_groups(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, WorkflowBackend(), "compact")
    result = await app.call("pro_tool_help", {})
    assert not result.isError, result.structuredContent
    data = result.structuredContent
    assert data["groups"] == tool_groups()
    assert data["pro_tools"] == sorted(data["pro_tools"]) and "pro_colorize" in data["pro_tools"]
    assert data["compact_tools"] == sorted(data["compact_tools"]) and "pro_tool_help" in data["compact_tools"]
    unknown = await app.call("pro_tool_help", {"tool": "no_such_tool"})
    assert unknown.isError


async def test_allow_edit_schemas_and_forwarding(tmp_path, monkeypatch):
    backend = WorkflowBackend()
    app = await make_app(tmp_path, monkeypatch, backend)
    for name in ALLOW_EDIT_TOOLS:
        prop = app.schemas[name]["properties"]["allow_edit"]
        assert prop["type"] == "boolean" and prop["default"] is False, name
        assert prop["description"]
    args = {"document_path": "C:/m.sldprt", "assignments": [{"color_rgb": [1, 2, 3]}]}
    plain = await app.call("pro_colorize", {**args, "request_id": "plain"})
    assert not plain.isError
    assert "allow_edit" not in backend.color_calls[-1]
    adopted = await app.call("pro_colorize", {**args, "request_id": "adopt", "allow_edit": True})
    assert not adopted.isError
    assert backend.color_calls[-1]["allow_edit"] is True
    scene = await app.call("pro_visualize_scene", {"document_path": "C:/m.sldasm", "allow_edit": True,
                                                   "environment_rotation_deg": 10})
    assert not scene.isError and backend.visualize_calls[-1][1]["allow_edit"] is True
    appearances = await app.call("pro_visualize_appearances", {"document_path": "C:/m.sldasm", "allow_edit": True,
        "assignments": [{"component": "A-1", "material_path": "C:/a.p2m"}]})
    assert not appearances.isError and backend.visualize_calls[-1][1]["allow_edit"] is True
    await app.registry.drain()


async def test_render_job_forwards_allow_edit(tmp_path, monkeypatch):
    import solidworks_mcp_pro.render_job as render_job
    seen = []

    async def fake_run(backend, store, **kwargs):
        seen.append(kwargs)
        return {"ok": True, "status": "completed"}

    monkeypatch.setattr(render_job, "run_render_job", fake_run)
    app = await make_app(tmp_path, monkeypatch, WorkflowBackend())
    for request_id, extra in (("r1", {}), ("r2", {"allow_edit": True})):
        started = await app.call("pro_render_job", {"document_path": "C:/m.sldprt", "request_id": request_id, **extra})
        await app.call("pro_operation", {"operation_id": started.structuredContent["operation_id"], "wait_seconds": 1})
    assert "allow_edit" not in seen[0]
    assert seen[1]["allow_edit"] is True
    await app.registry.drain()


@pytest.mark.parametrize("argv, expected", [(["--selftest"], []), (["--selftest", "--offline"], ["--offline"]),
                                            (["--selftest", "--json"], ["--json"])])
def test_main_selftest_flags(monkeypatch, argv, expected):
    import solidworks_mcp_pro.selftest as selftest
    received = []

    def fake(args):
        received.append(args)
        return 7

    monkeypatch.setattr(selftest, "selftest_main", fake)
    with pytest.raises(SystemExit) as exit_info:
        server_module.main(argv)
    assert exit_info.value.code == 7
    assert received == [expected]


def test_instructions_mention_allow_edit(tmp_path):
    app = ProApplication(FakeBackend(), tmp_path / "workspace")
    assert "allow_edit" in app.server.instructions


class RefusingBackend(StallBackend):
    """Refuses lasting edits until allow_edit=true, as _authorize does."""

    REFUSAL = {"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "no rights", "mutation_started": False}

    async def health(self, operation, **kwargs):
        if operation == "apply" and kwargs.get("allow_edit") is not True:
            self.health_calls.append((operation, dict(kwargs)))
            return dict(self.REFUSAL)
        return await super().health(operation, **kwargs)

    async def colorize(self, **kwargs):
        if kwargs.get("dry_run") is not True and kwargs.get("allow_edit") is not True:
            self.color_calls.append(dict(kwargs))
            return dict(self.REFUSAL)
        return await super().colorize(**kwargs)


async def test_refused_repair_apply_can_be_retried_with_allow_edit(tmp_path, monkeypatch):
    backend = RefusingBackend()
    app = await make_app(tmp_path, monkeypatch, backend)
    refused = await app.call("pro_repair", {"action": "apply", "plan_id": "rp_test"})
    assert refused.structuredContent["code"] == "DOCUMENT_NOT_AUTHORIZED"
    assert refused.structuredContent["request_key_released"] is True
    applied = await app.call("pro_repair", {"action": "apply", "plan_id": "rp_test", "allow_edit": True})
    assert not applied.isError and not applied.structuredContent.get("replayed")
    assert [call[1].get("allow_edit") for call in backend.health_calls] == [None, True]
    again = await app.call("pro_repair", {"action": "apply", "plan_id": "rp_test", "allow_edit": True})
    assert again.structuredContent["replayed"] is True and len(backend.health_calls) == 2


async def test_refused_colorize_can_reuse_its_request_id_with_allow_edit(tmp_path, monkeypatch):
    backend = RefusingBackend()
    app = await make_app(tmp_path, monkeypatch, backend)
    args = {"document_path": "C:/m.sldprt", "assignments": [{"color_rgb": [1, 2, 3]}], "request_id": "c1"}
    refused = await app.call("pro_colorize", args)
    assert refused.structuredContent["code"] == "DOCUMENT_NOT_AUTHORIZED"
    adopted = await app.call("pro_colorize", {**args, "allow_edit": True})
    assert not adopted.isError and backend.color_calls[-1]["allow_edit"] is True
    # Once the key belongs to work that ran, other arguments still conflict.
    conflict = await app.call("pro_colorize", {**args, "assignments": [{"color_rgb": [9, 9, 9]}]})
    assert conflict.structuredContent["code"] == "OPERATION_KEY_CONFLICT"


async def test_keyed_call_stalled_while_queued_can_reuse_its_request_id(tmp_path, monkeypatch):
    backend = StallBackend("busy")
    app = await make_app(tmp_path, monkeypatch, backend)
    args = {"document_path": "C:/m.sldprt", "assignments": [{"color_rgb": [1, 2, 3]}], "request_id": "q1"}
    lock = app.engine.execution_lock
    await lock.acquire()
    try:
        async def flip():
            await asyncio.sleep(0.2)
            backend.state = "stalled"
        flipper = asyncio.create_task(flip())
        stalled = await asyncio.wait_for(app.call("pro_colorize", args), timeout=3)
        await flipper
    finally:
        lock.release()
    assert stalled.structuredContent["code"] == "NATIVE_WORKER_STALLED"
    assert stalled.structuredContent["request_key_released"] is True and backend.color_calls == []
    backend.state = "idle"
    retried = await asyncio.wait_for(app.call("pro_colorize", args), timeout=3)
    assert not retried.isError and not retried.structuredContent.get("replayed")
    assert len(backend.color_calls) == 1


async def test_plan_stalled_after_dispatch_can_reuse_its_request_id(tmp_path, monkeypatch):
    backend = StallBackend("idle")
    app = await make_app(tmp_path, monkeypatch, backend)
    checks = []
    original = app._stalled

    def stalled_once_inside_plan():
        checks.append(1)
        # The first check is _dispatch's; the second is the one inside plan().
        if len(checks) == 2:
            return {"ok": False, "code": "NATIVE_WORKER_STALLED", "error": "stalled",
                    "worker": {"state": "stalled"}, "retryable": True, "mutation_started": False}
        return original()

    monkeypatch.setattr(app, "_stalled", stalled_once_inside_plan)
    args = {"request_id": "p9", "dry_run": False, "steps": [{"tool": "new_part", "arguments": {}}]}
    first = await app.call("pro_run_plan", args)
    assert first.structuredContent["code"] == "NATIVE_WORKER_STALLED" and backend.calls == []
    second = await app.call("pro_run_plan", args)
    assert not second.isError and not second.structuredContent.get("replayed")
    assert backend.calls == [("new_part", {})]


class NativeCatalogueBackend(StallBackend):
    async def list_tools(self):
        return list_native_tools()


BOX = {"width_mm": 10, "height_mm": 10, "depth_mm": 5}


async def test_rejected_plan_can_be_corrected_with_the_same_request_id(tmp_path, monkeypatch):
    backend = NativeCatalogueBackend()
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    def plan(width):
        return {"request_id": "p", "dry_run": False, "steps": [
            {"tool": "add_box", "arguments": BOX}, {"tool": "add_box", "arguments": {**BOX, "width_mm": width}}]}
    rejected = (await app.call("pro_run_plan", plan("ten"))).structuredContent
    assert rejected["code"] == "INVALID_ARGUMENT" and rejected["status"] == "rejected"
    assert rejected["field"] == "/steps/1/arguments/width_mm" and rejected["mutation_started"] is False
    assert rejected["request_key_released"] is True and backend.calls == []
    corrected = await app.call("pro_run_plan", plan(20))
    assert not corrected.isError and len(backend.calls) == 2


async def test_invalid_plan_is_rejected_at_once_while_cad_is_in_use(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, NativeCatalogueBackend("busy"))
    async with app.engine.execution_lock:
        result = await asyncio.wait_for(app.call("pro_run_plan", {
            "request_id": "p", "dry_run": False, "steps": [{"tool": "add_box", "arguments": {}}]}), timeout=2)
    assert result.structuredContent["code"] == "INVALID_ARGUMENT"


async def test_more_than_256_plans_and_dropped_ids_stay_protected(tmp_path, monkeypatch):
    monkeypatch.setattr("solidworks_mcp_pro.workflow.MAX_REQUESTS", 2)
    backend = StallBackend()
    app = await make_app(tmp_path, monkeypatch, backend)
    def plan(index):
        return {"request_id": f"p{index}", "dry_run": False, "steps": [{"tool": "new_part", "arguments": {}}]}
    for index in range(5):
        assert not (await app.call("pro_run_plan", plan(index))).isError
    assert "p0" not in app.engine._requests
    assert (await app.call("pro_run_plan", plan(0))).structuredContent["replayed"] is True
    assert len(backend.calls) == 5


async def test_plan_waiting_on_the_lock_stops_once_worker_stalls(tmp_path, monkeypatch):
    backend = StallBackend("busy")
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    args = {"request_id": "w", "dry_run": False, "steps": [{"tool": "new_part", "arguments": {}}]}
    lock = app.engine.execution_lock
    await lock.acquire()
    try:
        async def flip():
            await asyncio.sleep(0.2)
            backend.state = "stalled"
        flipper = asyncio.create_task(flip())
        result = await asyncio.wait_for(app.call("pro_run_plan", args), timeout=3)
        await flipper
    finally:
        lock.release()
    data = result.structuredContent
    assert data["code"] == "NATIVE_WORKER_STALLED" and data["worker"] == {"state": "stalled"}
    assert data["request_key_released"] is True and backend.calls == []
    backend.state = "idle"
    assert not (await asyncio.wait_for(app.call("pro_run_plan", args), timeout=3)).isError
    assert not lock.locked()


async def test_busy_lease_is_reported_and_the_same_call_runs_later(tmp_path, monkeypatch):
    backend = StallBackend()
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    color = {"document_path": "C:/m.sldprt", "assignments": [{"color_rgb": [1, 2, 3]}], "request_id": "b"}
    plan = {"request_id": "b", "dry_run": False, "steps": [{"tool": "new_part", "arguments": {}}]}
    with CadLease():
        for name, args in (("pro_colorize", color), ("pro_run_plan", plan)):
            data = (await app.call(name, args)).structuredContent
            assert data["code"] == "CAD_BUSY" and data["hint"], name
            assert data["retryable"] is True and data["mutation_started"] is False
            assert data["request_key_released"] is True
    assert backend.calls == [] and backend.color_calls == []
    for name, args in (("pro_colorize", {**color, "assignments": [{"color_rgb": [9, 9, 9]}]}), ("pro_run_plan", plan)):
        result = await app.call(name, args)
        assert not result.isError and not result.structuredContent.get("replayed"), name


async def test_compact_plan_reply_shows_the_measurement(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, StallBackend(), "compact")
    data = (await app.call("pro_run_plan", {"request_id": "m", "dry_run": False, "steps": [
        {"tool": "get_mass_properties", "arguments": {}}]})).structuredContent
    assert data["step_results"][0]["result"]["mass_properties"]["volume_mm3"] == 1000
    assert data["request_id"] == "m" and data["completed_steps"] == 1


async def test_calls_without_an_operation_write_no_details_file(tmp_path, monkeypatch):
    backend = StallBackend()
    app = await make_app(tmp_path, monkeypatch, backend, "compact")
    for index in range(5):
        listed = await app.call("pro_operations", {})
        dry = await app.call("pro_run_plan", {"request_id": f"d{index}", "steps": [
            {"tool": "new_part", "arguments": {}}]})
        assert not listed.isError and not dry.isError
        assert "details_uri" not in listed.structuredContent and "details_uri" not in dry.structuredContent
    assert not list(app.store.root.glob("*-details.json")) and not app.store.items
    # A refused workflow has no operation id but keeps its full evidence.
    backend.state = "stalled"
    refused = await app.call("pro_diagnose", {"document_path": "C:/m.sldprt"})
    assert refused.structuredContent["details_uri"] and refused.structuredContent["worker"] == {"state": "stalled"}


async def test_details_dropped_from_the_index_are_published_again(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, StallBackend(), "compact")
    first = (await app.call("pro_diagnose", {"document_path": "C:/m.sldprt"})).structuredContent
    app.store.items.clear()
    again = (await app.call("pro_operation", {"operation_id": first["operation_id"]})).structuredContent
    assert again["details_path"] == first["details_path"]
    assert again["details_uri"].rsplit("/", 1)[1] in app.store.items


@pytest.mark.parametrize("kind", ["image", "details"])
async def test_pro_result_reports_an_expired_operation(tmp_path, monkeypatch, kind):
    first = await make_app(tmp_path, monkeypatch, StallBackend())
    done = await first.call("pro_diagnose", {"document_path": "C:/m.sldprt"})
    restarted = await make_app(tmp_path, monkeypatch, StallBackend())
    data = (await restarted.call("pro_result", {
        "operation_id": done.structuredContent["operation_id"], "kind": kind})).structuredContent
    assert data["code"] == "OPERATION_EXPIRED" and data["status"] == "expired"
    assert data["operation_status"] == "completed"


async def run_serve(tmp_path, monkeypatch, state, release_after=None):
    """serve() with a client that leaves while one call is still running."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    backend = StallBackend(state)
    backend.closed = False
    backend.close = lambda: setattr(backend, "closed", True)
    gate = asyncio.Event()
    apps = []

    class App(ProApplication):
        async def initialize(self):
            await super().initialize()
            apps.append(self)

    @asynccontextmanager
    async def client_that_leaves():
        async def hang():
            await gate.wait()
            return {"ok": True}
        await apps[0].registry.run("stuck_tool", hang, wait_seconds=0)
        if release_after is not None:
            asyncio.get_running_loop().call_later(release_after, gate.set)
        raise ConnectionError("client left")
        yield

    monkeypatch.setattr(server_module, "NativeBackend", lambda: backend)
    monkeypatch.setattr(server_module, "ProApplication", App)
    monkeypatch.setattr(server_module, "stdio_server", client_that_leaves)
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(server_module.serve(tmp_path / "workspace"), timeout=8)
    gate.set()
    await apps[0].registry.drain()
    return backend


async def test_shutdown_leaves_a_stalled_worker_and_names_the_work(tmp_path, monkeypatch, capsys):
    backend = await run_serve(tmp_path, monkeypatch, "stalled")
    lines = capsys.readouterr().err.strip().splitlines()
    assert len(lines) == 1 and "stuck_tool" in lines[0] and "op_" in lines[0]
    assert backend.closed


async def test_shutdown_waits_for_healthy_work(tmp_path, monkeypatch, capsys):
    backend = await run_serve(tmp_path, monkeypatch, "busy", release_after=2.3)
    assert capsys.readouterr().err == "" and backend.closed
