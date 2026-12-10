"""0.8.0 server wiring: error envelope, persistent registry, stall fail-fast, allow_edit, help, selftest."""
import asyncio
import json
import time

import pytest

from solidworks_mcp_pro import server as server_module
from solidworks_mcp_pro.native.catalogue import tool_groups
from solidworks_mcp_pro.server import ProApplication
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


@pytest.mark.parametrize("argv, expected", [(["--selftest"], []), (["--selftest", "--offline"], ["--offline"])])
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
