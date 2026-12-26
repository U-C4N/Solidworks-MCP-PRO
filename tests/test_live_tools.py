"""The published pro_context, pro_edit and pro_undo, down to the CAD worker."""
import asyncio
import threading

import pytest

from solidworks_mcp_pro.backend import NativeBackend
from solidworks_mcp_pro.native import live
from solidworks_mcp_pro.native.worker import StaWorker
from solidworks_mcp_pro.profiles import published
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.tool_registry import REGISTRY

NAMES = ("pro_context", "pro_edit", "pro_undo")
HOLE = {"diameter_mm": 6, "x_mm": 10, "y_mm": 10}


class Dispatch:
    def __init__(self, runtime, plate):
        self.runtime, self.plate = runtime, plate

    async def list_tools(self):
        return []

    async def call_tool(self, name, arguments):
        make = {"add_box": self.plate.box, "add_hole": self.plate.hole, "add_fillet": self.plate.fillet}[name]
        return await asyncio.wrap_future(self.runtime._worker.submit(make))


class Runtime:
    INSTRUCTIONS = "Fake part."

    def __init__(self, plate):
        self._worker = StaWorker(lambda: plate.session)
        self._session = plate.session
        self.mcp = Dispatch(self, plate)


@pytest.fixture
async def desk(live_part, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    backend = NativeBackend.__new__(NativeBackend)
    backend.runtime = Runtime(live_part)
    live_part.session._owner = await asyncio.wrap_future(
        backend.runtime._worker.submit(threading.get_ident))
    app = ProApplication(backend, tmp_path / "work", tool_profile="live")
    await app.initialize()
    yield app, backend, live_part
    await app.registry.drain()
    backend.close()


async def test_the_loop_of_reading_editing_and_undoing(desk):
    app, backend, plate = desk
    await backend.call("add_box", {})
    await backend.call("add_hole", HOLE)
    seen = await app.call("pro_context", {})
    assert not seen.isError and seen.structuredContent["features"][1]["name"] == "Hole"
    plate.part.writes.clear()
    request = {"set": {"Hole.diameter": 8, "Plate.depth": 10}, "request_id": "bigger"}
    first = (await app.call("pro_edit", request)).structuredContent
    again = (await app.call("pro_edit", {**request, "dry_run": False})).structuredContent
    assert first["checkpoint"] == again["checkpoint"] == "cp_3" and again["replayed"] is True
    assert plate.part.writes.count("EditRebuild3") == 1
    undone = (await app.call("pro_undo", {"request_id": "back"})).structuredContent
    assert undone["verified"] and plate.part.value("diameter@Sketch2") == 6
    replay = (await app.call("pro_undo", {"to": "last", "request_id": "back"})).structuredContent
    assert replay["replayed"] is True and "Hole" in plate.part.names()


async def test_a_refused_edit_frees_its_request_id_and_adopts_nothing(desk):
    app, backend, plate = desk
    await backend.call("add_box", {})
    plate.session._documents_rights.clear()
    edit = {"set": {"D1@Plate": 9}, "request_id": "once", "allow_edit": True}
    wrong = (await app.call("pro_edit", {**edit, "document": "Other"})).structuredContent
    assert (wrong["code"], wrong["mutation_started"]) == ("DOCUMENT_MISMATCH", False) and wrong["hint"]
    assert plate.session._documents_rights == []
    done = (await app.call("pro_edit", {**edit, "document": "Parça1"})).structuredContent
    assert done["ok"] is True and done["changed"][0]["to"] == 9


@pytest.mark.parametrize("values", [{}, {f"D{n}@Plate": 1 for n in range(33)}])
async def test_a_wrong_number_of_dimensions_never_reaches_the_worker(desk, monkeypatch, values):
    app, backend, _ = desk
    monkeypatch.setattr(backend, "live", None)
    result = (await app.call("pro_edit", {"set": values})).structuredContent
    assert (result["code"], result["field"], result["mutation_started"]) == ("INVALID_ARGUMENT", "/set", False)


async def test_a_group_ends_with_the_operation_that_opened_it(desk):
    app, backend, plate = desk

    async def build():
        opened = await backend.live("begin_group")
        await backend.call("add_box", {})
        await backend.call("add_hole", HOLE)
        return opened
    # The registry runs every operation in a task of its own.
    result = await app.registry.run("build", build)
    assert result["checkpoint"] == "cp_1"
    await app.registry.run("outside", lambda: backend.call("add_fillet", {}))
    groups = plate.session._documents_rights[0]["history"]["groups"]
    assert [(group["id"], group["added"][::2]) for group in groups] == [("cp_1", ["Plate", "Hole"]),
                                                                       ("cp_2", ["Fillet"])]


async def test_only_public_functions_of_the_module_are_operations(desk):
    _, backend, _ = desk
    for name in ("_find", "CadError", "math", "missing", "feature_walk"):
        with pytest.raises(ValueError, match="Unsupported live operation"):
            await backend.live(name)


async def test_without_solidworks_or_document(desk, monkeypatch):
    app, _, plate = desk
    plate.app.ActiveDoc = None
    empty = (await app.call("pro_context", {})).structuredContent
    assert empty["ok"] is True and empty["document"] is None
    plate.session._sw = None
    monkeypatch.setattr(plate.session, "attach", lambda **_: None)
    result = (await app.call("pro_context", {})).structuredContent
    assert (result["code"], result["mutation_started"]) == ("NOT_CONNECTED", False)


def test_the_tools_are_published_short_and_annotated():
    for name in NAMES:
        spec = REGISTRY[name]
        assert all(published(name, profile) for profile in ("full", "compact", "live"))
        assert len(spec.description) <= 400 and spec.raw and not spec.lock_free
        assert spec.annotations.readOnlyHint is (name == "pro_context")
    assert callable(live.begin_group)
