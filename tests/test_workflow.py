import asyncio
from collections import OrderedDict
from contextlib import contextmanager
import json

import pytest

from solidworks_mcp_pro.envelope import HINTS
from solidworks_mcp_pro.native.catalogue import contracts
from solidworks_mcp_pro.results import step_receipts, summarize
from solidworks_mcp_pro.workflow import MAX_REQUESTS, WorkflowEngine


SCHEMAS = {
    "add_box": {
        "type": "object", "properties": {"width": {"type": "number", "exclusiveMinimum": 0}},
        "required": ["width"], "additionalProperties": False,
    },
    "get_status": {"type": "object", "additionalProperties": False},
    "pro_plan": {"type": "object"},
    "run_vba": {"type": "object"},
}


def step(width=10):
    return {"tool": "add_box", "arguments": {"width": width}}


def run(coro):
    return asyncio.run(coro)


def recorder(response=None):
    calls = []

    async def invoke(name, arguments):
        calls.append((name, arguments))
        return {"ok": True} if response is None else response

    return calls, invoke


def test_dry_run_validates_without_executing_or_reserving_id():
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke)
    result = run(engine.execute([step()], request_id="same"))
    assert result["ok"] and result["status"] == "validated"
    assert not calls
    assert run(engine.execute([step(20)], request_id="same", dry_run=False))["ok"]
    assert calls == [("add_box", {"width": 20})]


@pytest.mark.parametrize("steps", [
    [step(), step(-1)],
    [{"tool": "missing", "arguments": {}}],
    [{"tool": "pro_plan", "arguments": {}}],
    [{"tool": "run_vba", "arguments": {}}],
    [{"tool": "get_status", "arguments": [],}],
    [{"tool": "get_status", "arguments": {}, "extra": 1}],
    [step(float("nan"))], [step(float("inf"))],
    [step((1, 2))], [step({1: 2})], [], [step()] * 33,
])
def test_invalid_entire_plan_prevents_every_call(steps):
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke)
    result = run(engine.execute(steps, request_id="bad", dry_run=False))
    assert result["status"] == "rejected"
    assert not calls


def test_limits_and_request_id_validation():
    calls, invoke = recorder()
    engine = WorkflowEngine({"text": {"type": "object"}}, invoke)
    big = [{"tool": "text", "arguments": {"data": "x" * 262144}}]
    assert "256 KiB" in run(engine.execute(big, request_id="big"))["error"]
    for identifier in ("", "a" * 129, "bad\n", "../file", None):
        assert not run(engine.execute([step()], request_id=identifier))["ok"]
    assert not run(engine.execute([step()], request_id="ok", dry_run=1))["ok"]
    assert not calls


def test_idempotency_replays_immutable_result_and_rejects_different_plan():
    calls, invoke = recorder({"ok": True, "values": [1]})
    engine = WorkflowEngine(SCHEMAS, invoke)
    first = run(engine.execute([step()], request_id="once", dry_run=False))
    first["steps"][0]["result"]["values"].append(2)
    replay = run(engine.execute([step()], request_id="once", dry_run=False))
    assert replay["replayed"]
    assert replay["steps"][0]["result"]["values"] == [1]
    mismatch = run(engine.execute([step(2)], request_id="once", dry_run=False))
    assert mismatch["status"] == "rejected"
    assert len(calls) == 1


def test_failure_stops_after_first_failed_step_and_does_not_rollback():
    calls = []

    async def invoke(name, arguments):
        calls.append(arguments["width"])
        return {"ok": len(calls) != 2}

    engine = WorkflowEngine(SCHEMAS, invoke)
    result = run(engine.execute([step(1), step(2), step(3)], request_id="fail", dry_run=False))
    assert calls == [1, 2]
    assert result["status"] == "failed" and result["completed_steps"] == 1
    assert result["failed_step"] == 2 and result["rollback"] == "not_attempted"
    assert run(engine.execute([step(1), step(2), step(3)], request_id="fail", dry_run=False))["replayed"]
    assert calls == [1, 2]


def test_mcp_is_error_stops_plan():
    calls, invoke = recorder({"isError": True})
    result = run(WorkflowEngine(SCHEMAS, invoke).execute([step(), step()], request_id="mcp", dry_run=False))
    assert result["status"] == "failed" and len(calls) == 1


def test_exception_is_recorded_without_retry():
    async def invoke(name, arguments):
        raise RuntimeError("COM disconnected")

    engine = WorkflowEngine(SCHEMAS, invoke)
    result = run(engine.execute([step()], request_id="exception", dry_run=False))
    assert result["status"] == "failed"
    assert result["steps"][0]["result"]["outcome_may_be_indeterminate"]


def test_concurrent_plans_are_serial_and_same_id_deduplicates():
    async def scenario():
        calls = []

        async def invoke(name, arguments):
            calls.append(arguments["width"])
            await asyncio.sleep(0)
            return {"ok": True}

        engine = WorkflowEngine(SCHEMAS, invoke)
        results = await asyncio.gather(
            engine.execute([step(1), step(2)], request_id="a", dry_run=False),
            engine.execute([step(3), step(4)], request_id="b", dry_run=False),
            engine.execute([step(1), step(2)], request_id="a", dry_run=False),
        )
        assert calls == [1, 2, 3, 4]
        assert results[2]["replayed"]

    run(scenario())


def test_cancelled_call_is_indeterminate_and_never_reexecuted():
    async def scenario():
        started = asyncio.Event()
        calls = []

        async def invoke(name, arguments):
            calls.append(arguments)
            started.set()
            await asyncio.Event().wait()

        engine = WorkflowEngine(SCHEMAS, invoke)
        task = asyncio.create_task(engine.execute([step(), step()], request_id="cancelled", dry_run=False))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        replay = await engine.execute([step(), step()], request_id="cancelled", dry_run=False)
        assert replay["status"] == "indeterminate" and replay["replayed"]
        assert len(calls) == 1 and replay["completed_steps"] == 0

    run(scenario())


def test_audit_jsonl_has_outcomes_without_arguments(tmp_path):
    path = tmp_path / "nested" / "audit.jsonl"
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke, path)
    assert run(engine.execute([step(123.456)], request_id="audit", dry_run=False))["ok"]
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    assert [item["event"] for item in records] == ["plan_started", "step_started", "step_finished", "plan_finished"]
    assert records[2]["duration_ms"] >= 0
    assert "123.456" not in path.read_text(encoding="utf-8")
    assert engine.recent(2) == records[-2:]
    recent = engine.recent()
    recent[0]["event"] = "changed"
    assert engine.recent()[0]["event"] == "plan_started"
    for limit in (0, 257, True):
        with pytest.raises(ValueError):
            engine.recent(limit)


def test_audit_failure_is_explicit_but_does_not_lose_cad_success(tmp_path):
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("exists", encoding="utf-8")
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke, blocker / "audit.jsonl")
    result = run(engine.execute([step()], request_id="audit-fail", dry_run=False))
    assert result["ok"] and result["audit_warnings"] and len(calls) == 1
    assert len(engine.recent()) == 4


def test_the_257th_plan_runs_and_only_the_oldest_finished_id_is_dropped():
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke)
    engine._requests["busy"] = ("fingerprint", {"status": "running"})
    for index in range(257):
        assert run(engine.execute([step()], request_id=f"r{index}", dry_run=False))["ok"]
    assert len(calls) == 257
    assert isinstance(engine._requests, OrderedDict) and len(engine._requests) == MAX_REQUESTS == 256
    # The running id is the oldest of all and still kept.
    assert list(engine._requests)[:2] == ["busy", "r2"]
    assert run(engine.execute([step()], request_id="r256", dry_run=False))["replayed"]
    assert len(calls) == 257


def test_audit_memory_is_bounded():
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke)
    for index in range(300):
        run(engine.execute([step()], request_id=f"dry-{index}"))
    assert len(engine.recent(256)) == 256


def test_descriptor_input_schema_supported():
    calls, invoke = recorder()
    engine = WorkflowEngine({"add_box": {"inputSchema": SCHEMAS["add_box"]}}, invoke)
    assert run(engine.execute([step()], request_id="descriptor", dry_run=False))["ok"]


@pytest.mark.parametrize("name", ["run_code", "powershell.run", "run-command", "shell", "execute_python"])
def test_code_execution_tools_cannot_enter_plans(name):
    calls, invoke = recorder()
    engine = WorkflowEngine({name: {"type": "object"}}, invoke)
    result = run(engine.execute([{"tool": name, "arguments": {}}], request_id="code", dry_run=False))
    assert result["status"] == "rejected" and not calls


def test_execution_scope_is_acquired_after_serial_lock_and_released_on_failure():
    events = []
    calls, invoke = recorder({"ok": False})

    @contextmanager
    def scope():
        assert engine.execution_lock.locked()
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    engine = WorkflowEngine(SCHEMAS, invoke, execution_scope=scope)
    assert run(engine.execute([step()], request_id="dry"))["ok"]
    assert not events
    result = run(engine.execute([step()], request_id="scope", dry_run=False))
    assert result["status"] == "failed"
    assert events == ["enter", "exit"]
    assert not engine.execution_lock.locked()


def test_every_native_tool_passes_the_code_tool_filter():
    calls, invoke = recorder()
    engine = WorkflowEngine({name: {"type": "object"} for name in contracts()}, invoke)
    for name in contracts():
        assert WorkflowEngine._is_plan_tool(name), name
    assert run(engine.execute([{"tool": "add_shell", "arguments": {"thickness_mm": 2}}], request_id="shell"))["ok"]
    assert not WorkflowEngine._is_plan_tool("add_shell_command")


NATIVE = {name: contracts()[name] for name in ("add_box", "add_fillet", "list_faces", "new_part", "save_part")}
BOX = {"width_mm": 10, "height_mm": 10, "depth_mm": 5}


def box(**changes):
    return {"tool": "add_box", "arguments": {**BOX, **changes}}


@pytest.mark.parametrize("dry_run", [True, False])
def test_rejected_plan_names_code_and_field_and_frees_its_request_id(dry_run):
    calls, invoke = recorder()
    engine = WorkflowEngine(NATIVE, invoke)
    result = run(engine.execute([box(), box(width_mm="ten")], request_id="fix", dry_run=dry_run))
    assert result["status"] == "rejected" and result["code"] == "INVALID_ARGUMENT"
    assert result["mutation_started"] is False and result["executed_steps"] == 0
    assert result["field"] == "/steps/1/arguments/width_mm"
    assert not calls
    assert run(engine.execute([box(), box()], request_id="fix", dry_run=False))["ok"]
    assert len(calls) == 2


@pytest.mark.parametrize("steps, field", [
    ([], "/steps"),
    ([{"tool": "missing", "arguments": {}}], "/steps/0/tool"),
    ([{"tool": "add_box"}], "/steps/0"),
    ([box(), {"tool": "add_box", "arguments": {"width_mm": 1}}], "/steps/1/arguments"),
])
def test_rejected_plan_points_at_the_wrong_part(steps, field):
    calls, invoke = recorder()
    result = run(WorkflowEngine(NATIVE, invoke).execute(steps, request_id="where"))
    assert (result["code"], result["field"]) == ("INVALID_ARGUMENT", field)


@pytest.mark.parametrize("dry_run", [True, False])
def test_output_refusals_keep_their_own_code(tmp_path, dry_run):
    calls, invoke = recorder()
    engine = WorkflowEngine(NATIVE, invoke)
    taken = tmp_path / "taken.sldprt"
    taken.write_bytes(b"x")
    def save(path):
        return {"tool": "save_part", "arguments": {"path": str(path)}}
    exists = run(engine.execute([save(taken)], request_id="out", dry_run=dry_run))
    reused = run(engine.execute([save(tmp_path / "n"), save(tmp_path / "n")], request_id="out", dry_run=dry_run))
    relative = run(engine.execute([save("n")], request_id="out", dry_run=dry_run))
    assert [item["code"] for item in (exists, reused, relative)] == ["OUTPUT_EXISTS", "OUTPUT_REUSED", "RELATIVE_PATH"]
    assert [item["field"] for item in (exists, reused, relative)] == [
        "/steps/0/arguments/path", "/steps/1/arguments/path", "/steps/0/arguments"]
    assert all(item["mutation_started"] is False for item in (exists, reused, relative))
    assert run(engine.execute([save(tmp_path / "n")], request_id="out", dry_run=False))["ok"]


def scripted(*responses):
    calls = []

    async def invoke(name, arguments):
        calls.append(name)
        response = responses[len(calls) - 1]
        if isinstance(response, Exception):
            raise response
        return response

    return calls, invoke


NO_EDGES = {"ok": False, "code": "NO_EDGES", "error": "No edges match", "mutation_started": False,
            "hint": "Call list_edges first."}
FILLET = {"tool": "add_fillet", "arguments": {"radius_mm": 1}}


def test_failed_plan_carries_the_failing_steps_own_code_after_a_change():
    calls, invoke = scripted({"ok": True, "feature": "Box1"}, NO_EDGES)
    engine = WorkflowEngine(NATIVE, invoke)
    result = run(engine.execute([box(), FILLET], request_id="f", dry_run=False))
    assert result["status"] == "failed" and result["code"] == "NO_EDGES"
    assert result["plan_code"] == "PLAN_STEP_FAILED"
    assert (result["failed_step"], result["completed_steps"]) == (2, 1)
    assert result["hint"] == "Call list_edges first."
    assert result["mutation_started"] is True and result["retryable"] is False
    assert result["error"].startswith("Step 2 (add_fillet) failed: No edges match")
    assert run(engine.execute([box(), FILLET], request_id="f", dry_run=False))["replayed"]
    assert calls == ["add_box", "add_fillet"]


def test_failed_plan_that_changed_nothing_frees_its_request_id():
    calls, invoke = scripted({"ok": True, "faces": []}, NO_EDGES, {"ok": True})
    engine = WorkflowEngine(NATIVE, invoke)
    faces = {"tool": "list_faces", "arguments": {}}
    result = run(engine.execute([faces, FILLET], request_id="f", dry_run=False))
    assert result["code"] == "NO_EDGES" and result["mutation_started"] is False
    corrected = run(engine.execute([box()], request_id="f", dry_run=False))
    assert corrected["ok"] and "replayed" not in corrected


@pytest.mark.parametrize("response, mutated, free", [
    ({**NO_EDGES, "changes_may_remain": True}, False, False),
    ({**NO_EDGES, "status": "indeterminate"}, False, False),
    ({"ok": False, "error": "x"}, None, False),
    (RuntimeError("COM disconnected"), True, False),
    (ValueError("OUTPUT_EXISTS: taken"), False, True),
])
def test_uncertain_first_step_keeps_the_request_id(response, mutated, free):
    calls, invoke = scripted(response)
    engine = WorkflowEngine(NATIVE, invoke)
    result = run(engine.execute([FILLET], request_id="u", dry_run=False))
    assert result["mutation_started"] is mutated
    assert ("u" not in engine._requests) is free


def test_busy_step_keeps_its_code_and_retry_flag_only_without_changes():
    busy = {"ok": False, "code": "NATIVE_QUEUE_FULL", "error": "full", "retryable": True, "mutation_started": False}
    for first, retryable in (({"ok": True}, False), (busy, True)):
        calls, invoke = scripted(first, busy)
        result = run(WorkflowEngine(NATIVE, invoke).execute([box(), box()], request_id="q", dry_run=False))
        assert result["code"] == "NATIVE_QUEUE_FULL" and result["retryable"] is retryable
        assert result["hint"] == HINTS["NATIVE_QUEUE_FULL"]


def test_step_field_is_reported_from_the_plan_root():
    calls, invoke = scripted({"ok": False, "code": "INVALID_ARGUMENT", "error": "bad", "field": "/radius_mm"})
    result = run(WorkflowEngine(NATIVE, invoke).execute([FILLET], request_id="q", dry_run=False))
    assert result["field"] == "/steps/0/arguments/radius_mm"


def test_locked_execution_takes_neither_lock_nor_scope():
    calls, invoke = recorder()

    def scope():
        raise AssertionError("The caller already holds the lease")

    async def scenario():
        engine = WorkflowEngine(SCHEMAS, invoke, execution_scope=scope)
        async with engine.execution_lock:
            return await asyncio.wait_for(
                engine.execute([step()], request_id="held", dry_run=False, locked=True), timeout=2)

    assert run(scenario())["ok"] and len(calls) == 1


def test_large_audit_file_is_rotated_before_the_next_append(tmp_path, monkeypatch):
    monkeypatch.setattr("solidworks_mcp_pro.workflow.MAX_AUDIT_BYTES", 200)
    path = tmp_path / "audit.jsonl"
    path.write_text("x" * 201 + "\n", encoding="utf-8")
    (tmp_path / "audit.1.jsonl").write_text("older", encoding="utf-8")
    calls, invoke = recorder()
    engine = WorkflowEngine(SCHEMAS, invoke, path)
    assert "audit_warnings" not in run(engine.execute([step()], request_id="a"))
    assert (tmp_path / "audit.1.jsonl").read_text(encoding="utf-8") == "x" * 201 + "\n"
    assert json.loads(path.read_text(encoding="utf-8"))["event"] == "plan_validated"


def test_step_receipts_keep_measurements_and_feature_names():
    faces = {"ok": True, "faces": ["f" * 100]}
    size = len(json.dumps(faces, separators=(",", ":")))
    steps = [
        {"index": 1, "tool": "add_box", "ok": True, "result": {
            "ok": True, "feature": "Box1", "dimensions": {"width": "D1@Sketch1"}, "volume_mm3": 5.0, "noise": 1}},
        {"index": 2, "tool": "list_faces", "ok": True, "result": faces},
        {"index": 3, "tool": "set_dimension", "ok": True, "result": {"ok": True, "previous_value": 1, "value": 2}},
        {"index": 4, "tool": "add_fillet", "ok": False, "result": NO_EDGES},
        {"index": 5, "tool": "add_box", "ok": False, "status": "indeterminate"},
    ]
    rows = step_receipts(steps, limit=size)
    assert rows == [
        {"index": 1, "tool": "add_box", "ok": True, "feature": "Box1", "dimensions": {"width": "D1@Sketch1"},
         "volume_mm3": 5.0},
        {"index": 2, "tool": "list_faces", "ok": True, "result": faces},
        {"index": 3, "tool": "set_dimension", "ok": True, "previous_value": 1, "value": 2},
        {"index": 4, "tool": "add_fillet", "ok": False, "code": "NO_EDGES", "message": "No edges match",
         "hint": "Call list_edges first."},
        {"index": 5, "tool": "add_box", "ok": False, "status": "indeterminate"},
    ]
    assert all(list(row)[:3] == ["index", "tool", "ok"] for row in rows)
    assert step_receipts(steps, limit=size - 1)[1] == {
        "index": 2, "tool": "list_faces", "ok": True, "omitted_chars": size}
    rows[1]["result"]["faces"].clear()
    assert faces["faces"]


def test_summary_keeps_plan_evidence_and_worker():
    data = {"ok": False, "worker": {"state": "stalled", "dialogs": ["Rebuild Errors"]}, "failed_step": 1,
            "completed_steps": 0, "request_id": "r", "plan_code": "PLAN_STEP_FAILED",
            "steps": [{"index": 1, "tool": "add_fillet", "ok": False, "result": NO_EDGES}]}
    summary = summarize(data)
    for key in ("worker", "failed_step", "completed_steps", "request_id", "plan_code"):
        assert summary[key] == data[key]
    assert summary["step_results"] == step_receipts(data["steps"]) and "steps" not in summary
    # Repair steps and validated dry-run steps are not receipts.
    assert "step_results" not in summarize({"ok": True, "plan_id": "p", "steps": [{"action": "rebuild"}]})
    assert "step_results" not in summarize({"ok": True, "steps": [{"index": 1, "tool": "add_box"}]})


def test_a_plan_may_leave_out_the_path_of_a_bom(tmp_path):
    calls, invoke = recorder()
    engine = WorkflowEngine({"bom": contracts()["bom"]}, invoke)
    plain = {"tool": "bom", "arguments": {}}
    result = run(engine.execute([plain, plain], request_id="bom"))
    assert result["ok"] and result["status"] == "validated", result
    written = {"tool": "bom", "arguments": {"path": str(tmp_path / "a.csv")}}
    assert run(engine.execute([written, written], request_id="bom"))["code"] == "OUTPUT_REUSED"
    assert run(engine.execute([plain], request_id="bom", dry_run=False))["ok"] and calls == [("bom", {})]
