import asyncio
import json
import time

import pytest

from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.operations import OperationRegistry, _refused_unchanged
from solidworks_mcp_pro.storage import ArtifactStore, CadBusyError, CadLease, exclusive_file


def run(coro):
    return asyncio.run(coro)


async def good():
    return {"ok": True, "values": [1]}


def test_result_is_json_safe_detached_and_enriched():
    async def scenario():
        registry = OperationRegistry()
        result = await registry.run("model", good)
        assert result["ok"] and result["status"] == "completed"
        assert result["operation_status"] == "completed"
        operation_id = result["operation_id"]
        result["values"].append(2)
        assert (await registry.poll(operation_id))["values"] == [1]
        metadata = registry.list_recent()[0]
        assert metadata["finished_at"] and metadata["duration_ms"] >= 0
        assert "values" not in metadata

    run(scenario())


def test_timeout_keeps_work_running_and_poll_returns_result():
    async def scenario():
        gate = asyncio.Event()
        calls = []

        async def factory():
            calls.append("started")
            await gate.wait()
            calls.append("finished")
            return {"ok": True, "volume_mm3": 100}

        registry = OperationRegistry()
        result = await registry.run("cad", factory, wait_seconds=0)
        assert result["status"] == "running"
        assert (await registry.poll(result["operation_id"]))["status"] == "running"
        gate.set()
        finished = await registry.poll(result["operation_id"], wait_seconds=1)
        assert finished["volume_mm3"] == 100
        assert calls == ["started", "finished"]

    run(scenario())


def test_cancelled_mcp_waiter_does_not_cancel_factory():
    async def scenario():
        started = asyncio.Event()
        finish = asyncio.Event()
        calls = []

        async def factory():
            started.set()
            try:
                await finish.wait()
            except asyncio.CancelledError:
                calls.append("cancelled")
                raise
            calls.append("finished")
            return {"ok": True}

        registry = OperationRegistry()
        waiter = asyncio.create_task(registry.run("cad", factory))
        await started.wait()
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        metadata = registry.list_recent()[0]
        assert metadata["status"] == "running"
        finish.set()
        result = await registry.poll(metadata["operation_id"], wait_seconds=1)
        assert result["ok"] and calls == ["finished"]

    run(scenario())


def test_cancelled_poll_does_not_cancel_factory():
    async def scenario():
        gate = asyncio.Event()

        async def factory():
            await gate.wait()
            return {"ok": True}

        registry = OperationRegistry()
        started = await registry.run("cad", factory, wait_seconds=0)
        waiter = asyncio.create_task(registry.poll(started["operation_id"], wait_seconds=20))
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        gate.set()
        assert (await registry.poll(started["operation_id"], wait_seconds=1))["ok"]

    run(scenario())


def test_same_key_concurrently_submits_once_and_name_conflict_rejects():
    async def scenario():
        calls = []

        async def factory():
            calls.append(1)
            await asyncio.sleep(0)
            return {"ok": True}

        registry = OperationRegistry()
        results = await asyncio.gather(*(
            registry.run("plan", factory, key="once") for _ in range(5)
        ))
        assert len(calls) == 1
        assert len({result["operation_id"] for result in results}) == 1
        assert sum(result.get("replayed", False) for result in results) == 4
        conflict = await registry.run("other", factory, key="once")
        assert conflict["error"]["code"] == "OPERATION_KEY_CONFLICT"
        assert len(calls) == 1

    run(scenario())


def test_factory_exception_is_failed_and_keyed_replay_does_not_retry():
    async def scenario():
        calls = []

        async def factory():
            calls.append(1)
            raise RuntimeError("native call failed")

        registry = OperationRegistry()
        result = await registry.run("cad", factory, key="failure")
        assert not result["ok"] and result["status"] == "failed"
        assert result["error"]["code"] == "OPERATION_FAILED"
        assert result["outcome_may_be_indeterminate"]
        assert (await registry.run("cad", factory, key="failure"))["replayed"]
        assert len(calls) == 1

    run(scenario())


@pytest.mark.parametrize("value", [None, [], {"n": float("nan")}, {"data": object()}])
def test_invalid_factory_result_becomes_structured_failure(value):
    async def scenario():
        async def factory():
            return value

        result = await OperationRegistry().run("bad", factory)
        assert not result["ok"] and result["status"] == "failed"
        assert result["error"]["code"] == "OPERATION_FAILED"

    run(scenario())


def test_native_failure_and_workflow_status_are_preserved():
    async def scenario():
        async def factory():
            return {"ok": False, "status": "rejected", "error": "Invalid plan"}

        result = await OperationRegistry().run("plan", factory)
        assert result["status"] == "rejected" and result["operation_status"] == "failed"
        assert result["error"] == "Invalid plan"

    run(scenario())


def test_capacity_never_evicts_running_tasks():
    async def scenario():
        gate = asyncio.Event()

        async def factory():
            await gate.wait()
            return {"ok": True}

        registry = OperationRegistry(1)
        first = await registry.run("running", factory, wait_seconds=0)
        refused = await registry.run("new", good)
        assert refused["error"]["code"] == "OPERATION_CAPACITY"
        assert registry.list_recent()[0]["operation_id"] == first["operation_id"]
        gate.set()
        await registry.poll(first["operation_id"], wait_seconds=1)

    run(scenario())


def test_capacity_evicts_oldest_completed_unkeyed_only():
    async def scenario():
        registry = OperationRegistry(2)
        first = await registry.run("first", good)
        keyed = await registry.run("keyed", good, key="keep")
        third = await registry.run("third", good)
        assert third["ok"]
        expired = await registry.poll(first["operation_id"])
        assert expired["error"]["code"] == "OPERATION_EXPIRED"
        assert expired["operation_status"] == "completed"
        assert expired["operation_id"] == first["operation_id"]
        assert (await registry.poll(keyed["operation_id"]))["ok"]
        assert len(registry.list_recent()) == 2
        assert registry.list_recent()[0]["name"] == "third"

    run(scenario())


def test_keyed_completed_entries_are_tombstoned_and_never_rerun():
    async def scenario():
        calls = []

        async def factory():
            calls.append(1)
            return {"ok": True}

        registry = OperationRegistry(1)
        first = await registry.run("cad", factory, key="keep")
        assert (await registry.run("new", good))["ok"]
        replay = await registry.run("cad", factory, key="keep")
        assert replay["ok"] is False
        assert replay["error"]["code"] == "OPERATION_RESULT_EXPIRED"
        assert replay["replayed"] is True
        assert replay["operation_id"] == first["operation_id"]
        assert replay["operation_status"] == "completed"
        conflict = await registry.run("other", factory, key="keep")
        assert conflict["error"]["code"] == "OPERATION_KEY_CONFLICT"
        assert len(calls) == 1

    run(scenario())


def test_cancelled_factory_is_indeterminate_and_evicted_last():
    async def scenario():
        async def factory():
            raise asyncio.CancelledError()

        registry = OperationRegistry(1)
        result = await registry.run("cad", factory)
        assert result["status"] == "indeterminate"
        assert result["error"]["code"] == "OPERATION_INDETERMINATE"
        assert (await registry.run("next", good))["ok"]
        expired = await registry.poll(result["operation_id"])
        assert expired["error"]["code"] == "OPERATION_EXPIRED"
        assert expired["operation_status"] == "indeterminate"

    run(scenario())


def test_indeterminate_is_evicted_after_completed():
    async def scenario():
        async def cancelled():
            raise asyncio.CancelledError()

        registry = OperationRegistry(2)
        lost = await registry.run("lost", cancelled)
        done = await registry.run("done", good)
        assert (await registry.run("next", good))["ok"]
        assert (await registry.poll(lost["operation_id"]))["status"] == "indeterminate"
        assert (await registry.poll(done["operation_id"]))["error"]["code"] == "OPERATION_EXPIRED"

    run(scenario())


def test_many_sequential_keyed_runs_never_lock_out():
    async def scenario():
        registry = OperationRegistry(256)
        for index in range(300):
            assert (await registry.run("cad", good, key=f"k{index}"))["ok"]

    run(scenario())


def test_tombstones_are_bounded():
    async def scenario():
        registry = OperationRegistry(1, max_tombstones=2)
        ids = [(await registry.run(f"n{index}", good))["operation_id"] for index in range(4)]
        assert (await registry.poll(ids[0]))["error"]["code"] == "OPERATION_NOT_FOUND"
        assert (await registry.poll(ids[1]))["error"]["code"] == "OPERATION_EXPIRED"
        assert (await registry.poll("op_never_seen"))["error"]["code"] == "OPERATION_NOT_FOUND"

    run(scenario())
    for maximum in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            OperationRegistry(1, max_tombstones=maximum)


def test_journal_survives_restart(tmp_path):
    journal = tmp_path / "ops.jsonl"

    async def first_process():
        registry = OperationRegistry(journal_path=journal)
        assert registry.journal_path == journal
        return await registry.run("cad", good, key="a")

    first = run(first_process())
    assert first["ok"]

    async def second_process():
        calls = []

        async def factory():
            calls.append(1)
            return {"ok": True}

        registry = OperationRegistry(journal_path=journal)
        replay = await registry.run("cad", factory, key="a")
        assert replay["error"]["code"] == "OPERATION_RESULT_EXPIRED"
        assert replay["replayed"] is True and replay["operation_id"] == first["operation_id"]
        assert not calls
        polled = await registry.poll(first["operation_id"])
        assert polled["error"]["code"] == "OPERATION_EXPIRED"
        assert polled["operation_status"] == "completed"
        assert registry.journal_error is None

    run(second_process())


def test_journal_started_only_reloads_as_indeterminate(tmp_path):
    journal = tmp_path / "ops.jsonl"
    record = {"event": "started", "operation_id": "op_x", "name": "cad", "key": "k",
              "status": "running", "at": "2026-12-10T00:00:00+00:00"}
    journal.write_text(json.dumps(record) + "\n", encoding="utf-8")

    async def scenario():
        registry = OperationRegistry(journal_path=journal)
        polled = await registry.poll("op_x")
        assert polled["error"]["code"] == "OPERATION_EXPIRED"
        assert polled["operation_status"] == "indeterminate"
        assert "restart" in polled["error"]["message"]
        replay = await registry.run("cad", good, key="k")
        assert replay["error"]["code"] == "OPERATION_RESULT_EXPIRED"
        assert replay["operation_status"] == "indeterminate"

    run(scenario())


def test_journal_garbage_missing_folder_and_compaction(tmp_path):
    garbage = tmp_path / "garbage.jsonl"
    finished = {"event": "finished", "operation_id": "op_ok", "name": "cad", "key": None,
                "status": "failed", "at": "2026-12-10T00:00:00+00:00"}
    garbage.write_text(
        "not json\n[1, 2]\n{\"event\": \"other\"}\n\n" + json.dumps(finished) + "\n{broken",
        encoding="utf-8",
    )
    nested = tmp_path / "missing" / "deeper" / "ops.jsonl"
    compact = tmp_path / "compact.jsonl"

    async def scenario():
        registry = OperationRegistry(journal_path=garbage)
        polled = await registry.poll("op_ok")
        assert polled["error"]["code"] == "OPERATION_EXPIRED"
        assert polled["operation_status"] == "failed"
        assert (await registry.run("cad", good))["ok"]

        registry = OperationRegistry(journal_path=nested)
        assert (await registry.run("cad", good))["ok"]
        assert nested.is_file()

        registry = OperationRegistry(journal_path=compact, max_tombstones=2)
        for index in range(12):
            assert (await registry.run("cad", good, key=f"k{index}"))["ok"]
        assert len(compact.read_text(encoding="utf-8").splitlines()) <= 8
        assert registry.journal_error is None

        reloaded = OperationRegistry(journal_path=compact, max_tombstones=2)
        assert (await reloaded.run("cad", good, key="k11"))["error"]["code"] == "OPERATION_RESULT_EXPIRED"

    run(scenario())


def test_journal_write_error_never_fails_operation(tmp_path):
    directory = tmp_path / "journal_is_a_directory"
    directory.mkdir()

    async def scenario():
        registry = OperationRegistry(journal_path=directory)
        result = await registry.run("cad", good, key="a")
        assert result["ok"] and result["status"] == "completed"
        assert registry.journal_error

    run(scenario())


class CodedError(RuntimeError):
    def __init__(self, message, code, retryable):
        super().__init__(message)
        self.code = code
        self.retryable = retryable


def test_exception_code_and_retryable_survive():
    async def scenario():
        async def busy():
            raise CodedError("renderer busy", "VISUALIZE_RENDERER_BUSY", True)

        result = await OperationRegistry().run("render", busy)
        assert result["status"] == "failed"
        assert result["error"]["code"] == "VISUALIZE_RENDERER_BUSY"
        assert result["retryable"] is True

        async def plain():
            raise RuntimeError("boom")

        result = await OperationRegistry().run("render", plain)
        assert result["error"]["code"] == "OPERATION_FAILED"

        async def bad_code():
            raise CodedError("lower", "lower_case", False)

        result = await OperationRegistry().run("render", bad_code)
        assert result["error"]["code"] == "OPERATION_FAILED"

    run(scenario())


def test_prefixed_value_error_keeps_code_and_is_not_indeterminate():
    async def scenario():
        async def factory():
            raise ValueError("OUTPUT_EXISTS: choose a new path or explicitly pass overwrite=true")

        result = await OperationRegistry().run("export", factory)
        assert result["status"] == "failed"
        assert result["error"]["code"] == "OUTPUT_EXISTS"
        assert result["error"]["message"] == "choose a new path or explicitly pass overwrite=true"
        assert result.get("outcome_may_be_indeterminate") is not True

    run(scenario())


def test_cad_error_details_survive():
    async def scenario():
        async def factory():
            raise CadError("NATIVE_WORKER_STALLED", "x", retryable=True, mutation_started=False)

        result = await OperationRegistry().run("cad", factory)
        assert result["error"]["code"] == "NATIVE_WORKER_STALLED"
        assert result["error"]["message"] == "x"
        assert result["retryable"] is True
        assert result["mutation_started"] is False
        assert result.get("outcome_may_be_indeterminate") is not True

    run(scenario())


@pytest.mark.parametrize("wait", [-1, 21, float("nan"), float("inf"), True, "1"])
def test_invalid_wait_is_rejected_without_scheduling(wait):
    async def scenario():
        registry = OperationRegistry()
        result = await registry.run("bad", good, wait_seconds=wait)
        assert result["error"]["code"] == "INVALID_ARGUMENT"
        assert not registry.list_recent()
        assert (await registry.poll("missing", wait_seconds=wait))["error"]["code"] == "INVALID_ARGUMENT"

    run(scenario())


def test_unknown_operation_and_invalid_arguments():
    async def scenario():
        registry = OperationRegistry()
        for identifier in ("missing", [], None):
            assert (await registry.poll(identifier))["error"]["code"] == "OPERATION_NOT_FOUND"
        for name in ("", " " * 2, "x" * 201, None):
            assert not (await registry.run(name, good))["ok"]
        for key in ("", "x" * 257, 1):
            assert not (await registry.run("good", good, key=key))["ok"]
        assert not (await registry.run("good", None))["ok"]
        assert not registry.list_recent()

    run(scenario())
    for maximum in (0, -1, True, 1.5):
        with pytest.raises(ValueError):
            OperationRegistry(maximum)


def test_drain_waits_for_running_work_before_shutdown():
    async def scenario():
        gate = asyncio.Event()

        async def factory():
            await gate.wait()
            return {"ok": True}

        registry = OperationRegistry()
        result = await registry.run("cad", factory, wait_seconds=0)
        draining = asyncio.create_task(registry.drain())
        await asyncio.sleep(0)
        assert not draining.done()
        gate.set()
        await draining
        assert (await registry.poll(result["operation_id"]))["status"] == "completed"
        await registry.drain()  # no pending operations is immediately safe

    run(scenario())


def test_cancelled_drain_does_not_cancel_operation_tasks():
    async def scenario():
        gate = asyncio.Event()
        calls = []

        async def factory():
            try:
                await gate.wait()
            except asyncio.CancelledError:
                calls.append("cancelled")
                raise
            calls.append("finished")
            return {"ok": True}

        registry = OperationRegistry()
        result = await registry.run("render", factory, wait_seconds=0)
        draining = asyncio.create_task(registry.drain())
        await asyncio.sleep(0)
        draining.cancel()
        with pytest.raises(asyncio.CancelledError):
            await draining
        assert (await registry.poll(result["operation_id"]))["status"] == "running"
        assert not calls
        gate.set()
        await registry.drain()
        assert calls == ["finished"]

    run(scenario())


RELEASED_REFUSALS = [
    {"ok": False, "code": "NATIVE_WORKER_STALLED", "error": "stalled", "mutation_started": False},
    {"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "no rights", "mutation_started": False},
    {"ok": False, "status": "rejected", "mutation_started": False,
     "error": {"code": "DOCUMENT_MISMATCH", "message": "other document"}},
]


@pytest.mark.parametrize("refusal", RELEASED_REFUSALS)
def test_refusal_that_changed_nothing_releases_its_key(tmp_path, refusal):
    journal = tmp_path / "ops.jsonl"

    async def first_process():
        calls = []

        async def refused():
            calls.append("refused")
            return dict(refusal)

        async def accepted():
            calls.append("accepted")
            return {"ok": True}

        registry = OperationRegistry(journal_path=journal)
        first = await registry.run("cad", refused, key="k")
        assert first["ok"] is False and first["request_key_released"] is True
        assert "replayed" not in first and not registry.holds_key("k")
        # The refused operation stays readable by its id.
        assert (await registry.poll(first["operation_id"]))["request_key_released"] is True
        second = await registry.run("cad", accepted, key="k")
        assert second["ok"] is True and "replayed" not in second
        assert calls == ["refused", "accepted"] and registry.holds_key("k")
        return second

    second = run(first_process())

    async def second_process():
        registry = OperationRegistry(journal_path=journal)
        replay = await registry.run("cad", good, key="k")
        assert replay["error"]["code"] == "OPERATION_RESULT_EXPIRED"
        assert replay["operation_id"] == second["operation_id"]

    run(second_process())


def test_released_key_stays_free_after_restart(tmp_path):
    journal = tmp_path / "ops.jsonl"

    async def first_process():
        async def refused():
            return {"ok": False, "code": "NATIVE_WORKER_STALLED", "error": "stalled", "mutation_started": False}

        registry = OperationRegistry(journal_path=journal)
        assert (await registry.run("cad", refused, key="k"))["request_key_released"] is True

    run(first_process())

    async def second_process():
        registry = OperationRegistry(journal_path=journal)
        assert not registry.holds_key("k")
        result = await registry.run("cad", good, key="k")
        assert result["ok"] is True and "replayed" not in result

    run(second_process())


@pytest.mark.parametrize("failure", [
    {"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "x", "mutation_started": True},
    {"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "x"},
    {"ok": False, "code": "CAD_POSTCONDITION_FAILED", "error": "x", "mutation_started": False},
    {"ok": False, "status": "indeterminate", "code": "NATIVE_WORKER_STALLED", "mutation_started": False},
])
def test_failure_that_may_have_changed_cad_keeps_its_key(failure):
    async def scenario():
        calls = []

        async def factory():
            calls.append(1)
            return dict(failure)

        registry = OperationRegistry()
        first = await registry.run("cad", factory, key="k")
        assert "request_key_released" not in first and registry.holds_key("k")
        assert (await registry.run("cad", factory, key="k"))["replayed"] is True
        assert len(calls) == 1

    run(scenario())


def test_unkeyed_refusal_is_not_marked_released():
    async def scenario():
        async def refused():
            return {"ok": False, "code": "NATIVE_WORKER_STALLED", "error": "stalled", "mutation_started": False}

        result = await OperationRegistry().run("cad", refused)
        assert "request_key_released" not in result

    run(scenario())


def test_busy_lease_is_a_retryable_refusal_that_frees_its_key():
    assert (CadBusyError.code, CadBusyError.retryable, CadBusyError.mutation_started) == ("CAD_BUSY", True, False)

    async def scenario():
        async def busy():
            raise CadBusyError("Another PRO process is using CAD.")

        registry = OperationRegistry()
        first = await registry.run("cad", busy, key="k")
        assert first["error"]["code"] == "CAD_BUSY"
        assert first["retryable"] is True and first["mutation_started"] is False
        assert "outcome_may_be_indeterminate" not in first
        assert first["request_key_released"] is True
        second = await registry.run("cad", good, key="k")
        assert second["ok"] is True and "replayed" not in second

    run(scenario())


@pytest.mark.parametrize("extra, released", [
    ({}, True),
    ({"changes_may_remain": False}, True),
    ({"changes_may_remain": True}, False),
    ({"outcome_may_be_indeterminate": True}, False),
    ({"partial_state_possible": True}, False),
    ({"status": "indeterminate"}, False),
    ({"mutation_started": None}, False),
    ({"mutation_started": 0}, False),
    ({"code": "CAD_POSTCONDITION_FAILED"}, False),
    # A pre-mutation code stays sufficient on its own.
    ({"code": "OUTPUT_EXISTS", "partial_state_possible": True}, True),
])
def test_refused_unchanged_accepts_any_code_without_a_trace_of_change(extra, released):
    failure = {"ok": False, "code": "COMPONENT_NOT_UNIQUE", "mutation_started": False, **extra}
    assert _refused_unchanged(failure) is released

    async def scenario():
        async def factory():
            return dict(failure)

        registry = OperationRegistry()
        result = await registry.run("cad", factory, key="k")
        assert result.get("request_key_released", False) is released
        assert registry.holds_key("k") is not released

    run(scenario())


def test_exclusive_file_is_nonblocking_and_reusable(tmp_path):
    path = tmp_path / "nested" / "x.lock"
    with exclusive_file(path) as first:
        assert first is True
        started = time.monotonic()
        with exclusive_file(path) as second:
            assert second is False
        assert time.monotonic() - started < 0.5
        # A refused holder must not free the first one's lock.
        with exclusive_file(path) as third:
            assert third is False
    with exclusive_file(path) as again:
        assert again is True


def test_cad_lease_still_excludes_a_second_holder(tmp_path):
    with CadLease(tmp_path / "cad.lock"):
        with pytest.raises(CadBusyError):
            with CadLease(tmp_path / "cad.lock"):
                pass
    with CadLease(tmp_path / "cad.lock"):
        pass


async def finish_many(registry, prefix, count):
    for index in range(count):
        assert (await registry.run("cad", good, key=f"{prefix}{index}"))["ok"]


@pytest.mark.parametrize("reader_bound", [4, 4096])
def test_compaction_keeps_records_of_another_server(tmp_path, reader_bound):
    journal = tmp_path / "ops.jsonl"

    async def scenario():
        a = OperationRegistry(journal_path=journal, max_tombstones=4)
        b = OperationRegistry(journal_path=journal, max_tombstones=4)
        await finish_many(a, "a", 3)
        assert (await b.run("cad", good, key="kb"))["ok"]
        await finish_many(a, "later", 20)
        assert a.journal_error is None
        assert len(journal.read_text(encoding="utf-8").splitlines()) < 20
        third = OperationRegistry(journal_path=journal, max_tombstones=reader_bound)
        replay = await third.run("cad", good, key="kb")
        assert replay["error"]["code"] == "OPERATION_RESULT_EXPIRED"
        assert replay["operation_status"] == "completed"
        assert third.holds_key("later19")

    run(scenario())


def test_compaction_is_skipped_while_another_server_holds_the_journal_lock(tmp_path):
    journal = tmp_path / "ops.jsonl"

    async def scenario():
        a = OperationRegistry(journal_path=journal, max_tombstones=4)
        b = OperationRegistry(journal_path=journal, max_tombstones=4)
        assert (await b.run("cad", good, key="kb"))["ok"]
        with exclusive_file(tmp_path / "ops.jsonl.lock") as held:
            assert held
            await finish_many(a, "a", 15)
            assert len(journal.read_text(encoding="utf-8").splitlines()) == 32
        assert a.journal_error is None
        everything = OperationRegistry(journal_path=journal)
        assert everything.holds_key("kb") and all(everything.holds_key(f"a{i}") for i in range(15))
        await finish_many(a, "next", 1)
        assert len(journal.read_text(encoding="utf-8").splitlines()) < 16

    run(scenario())


def test_compaction_does_not_revert_a_record_another_server_finished(tmp_path):
    journal = tmp_path / "ops.jsonl"

    async def scenario():
        gate = asyncio.Event()

        async def slow():
            await gate.wait()
            return {"ok": True}

        b = OperationRegistry(journal_path=journal, max_tombstones=4)
        started = await b.run("cad", slow, key="kb", wait_seconds=0)
        a = OperationRegistry(journal_path=journal, max_tombstones=8)
        gate.set()
        await b.drain()
        await finish_many(a, "a", 5)
        a._compact_journal()
        third = OperationRegistry(journal_path=journal)
        assert (await third.poll(started["operation_id"]))["operation_status"] == "completed"

    run(scenario())


def test_bounded_drain_reports_whether_work_is_left():
    async def scenario():
        gate = asyncio.Event()

        async def factory():
            await gate.wait()
            return {"ok": True}

        registry = OperationRegistry()
        assert await registry.drain(timeout=0.05) is True
        running = await registry.run("cad", factory, wait_seconds=0)
        started = time.monotonic()
        assert await registry.drain(timeout=0.05) is False
        assert time.monotonic() - started < 1
        assert (await registry.poll(running["operation_id"]))["status"] == "running"
        gate.set()
        assert await registry.drain(timeout=1) is True
        assert await registry.drain() is True

    run(scenario())


def test_artifact_index_keeps_the_newest_512_and_deletes_no_file(tmp_path):
    store = ArtifactStore(tmp_path)
    path = tmp_path / "a.json"
    path.write_text("{}", encoding="utf-8")
    keys = [store.register(path, "application/json").rsplit("/", 1)[1] for _ in range(515)]
    assert list(store.items) == keys[3:]
    assert path.exists()
