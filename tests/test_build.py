"""pro_build: many native steps in one call, checked before the first of them runs."""
import base64
from io import BytesIO
import json
from pathlib import Path

from mcp import types
from PIL import Image
import pytest

from solidworks_mcp_pro.native import catalogue
from solidworks_mcp_pro.profiles import published
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.tool_registry import REGISTRY


BRACKET = [
    {"id": "plate", "tool": "add_box", "arguments": {"width_mm": 80, "height_mm": 60, "depth_mm": 8, "name": "Plate"}},
    {"id": "holes", "tool": "add_hole", "arguments": {
        "diameter_mm": 6, "points_mm": [[10, 10], [70, 10], [10, 50], [70, 50]], "name": "Holes"}},
    {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 4, "name": "Fillet"}},
]
SKETCH = {"tool": "add_sketch", "arguments": {"plane": "front", "start_mm": [0, 0], "segments": [{"line": [1, 0]}]}}


class Backend:
    """The real native catalogue with canned results and a log of every CAD job."""
    instructions = "Fake CAD."

    def __init__(self):
        self.log = []
        self.failures = {}
        self.kind, self.created = "part", False

    async def list_tools(self):
        return catalogue.list_tools()

    async def call(self, name, arguments):
        self.log.append((name, arguments))
        if name in self.failures:
            return dict(self.failures[name])
        if name.startswith("new_"):
            return {"ok": True, "title": "Part2", "type": 1, "created": True, "template": "C:/x.prtdot"}
        if name in catalogue.READ_ONLY:
            return {"ok": True, "count": 1, "faces": [{"id": "face:1"}]}
        feature = arguments.get("name", name)
        result = {"ok": True, "feature": feature, "native_receipt": {"undo_recorded": True},
                  "dimensions": {"depth": f"D1@{feature}", "width": f"D1@Sketch of {feature}",
                                 "height": f"D2@Sketch of {feature}"}}
        if name != "add_sketch":
            result["mass_properties"] = {"volume_mm3": 38400.0}
        return result

    async def live(self, operation, **values):
        self.log.append((operation, values))
        if operation in self.failures:
            return dict(self.failures[operation])
        if operation == "adopt":
            return {"ok": True, "title": "Mine", "type": self.kind, "created": self.created}
        if operation == "begin_group":
            return {"ok": True, "checkpoint": "cp_1"}
        if operation == "undo":
            return {"ok": True, "to": values["to"], "verified": True, "not_reverted": []}
        if operation == "show":
            if values.get("path"):
                Image.new("RGB", (512, 288), "navy").save(values["path"])
            return {"ok": True}
        assert operation == "measured"
        return {"ok": True, "title": "Part2", "result": {
            "volume_mm3": 37367.336293, "mass_kg": 0.291465, "bounds_mm": {"min": [0, 0, 0], "max": [80, 60, 8]}}}

    def names(self):
        return [name for name, _ in self.log]


@pytest.fixture
async def app(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    app = ProApplication(Backend(), tmp_path / "work", tool_profile="live")
    await app.initialize()
    yield app
    await app.registry.drain()


async def build(app, steps, **values):
    return (await app.call("pro_build", {"steps": steps, **values})).structuredContent


async def test_the_bracket_takes_one_short_call(app):
    request = types.CallToolRequest(params=types.CallToolRequestParams(
        name="pro_build", arguments={"new": "part", "steps": BRACKET}))
    result = (await app.server.request_handlers[types.CallToolRequest](request)).root
    text = next(block.text for block in result.content if block.type == "text")
    data = json.loads(text)
    assert not result.isError and len(text) <= 1200
    assert data["ok"] is True and data["status"] == "completed" and data["checkpoint"] == "cp_1"
    assert data["document"] == {"title": "Part2", "created": True} and data["request_id"]
    assert [(row["id"], row["tool"], row["feature"]) for row in data["steps"]] == [
        ("plate", "add_box", "Plate"), ("holes", "add_hole", "Holes"), ("round", "add_fillet", "Fillet")]
    assert data["steps"][0]["dimensions"]["depth"] == "D1@Plate" and data["steps"][0]["ms"] >= 0
    assert data["result"]["mass_kg"] == 0.291465 and "failed" not in data and "rolled_back" not in data
    (picture,) = [block for block in result.content if block.type == "image"]
    assert Image.open(BytesIO(base64.b64decode(picture.data))).size == (512, 288)
    assert Path(data["preview"]).is_file()
    assert app.backend.names() == ["new_part", "begin_group", "add_box", "show", "add_hole", "add_fillet",
                                   "show", "measured"]
    assert [values["frame"] for name, values in app.backend.log if name == "show"] == [True, True]


async def test_the_first_solid_is_framed_once_and_a_user_document_never(app):
    await build(app, [SKETCH, *BRACKET], new="part", preview="none")
    assert app.backend.names()[2:6] == ["add_sketch", "add_box", "show", "add_hole"]
    assert app.backend.names().count("show") == 2 and "path" not in dict(app.backend.log)["show"]
    app.backend.log.clear()
    data = await build(app, BRACKET, document="Mine", allow_edit=True)
    assert app.backend.log[0] == ("adopt", {"document": "Mine", "allow_edit": True, "undoable": False})
    assert {values["frame"] for name, values in app.backend.log if name == "show"} == {False}
    assert data["document"]["created"] is False


async def test_a_failed_step_keeps_or_rolls_back_the_rest(app):
    app.backend.failures["add_fillet"] = {"ok": False, "code": "FILLET_FAILED", "error": "Radius too large.",
                                          "mutation_started": False, "field": "/radius_mm"}
    kept = await build(app, BRACKET, new="part")
    assert (kept["ok"], kept["status"], kept["code"]) == (False, "failed", "FILLET_FAILED")
    assert kept["mutation_started"] is True and kept["field"] == "/steps/2/arguments/radius_mm"
    assert kept["failed"] == {"step": 3, "id": "round", "tool": "add_fillet", "code": "FILLET_FAILED",
                              "message": "Radius too large.", "hint": None}
    assert [row["id"] for row in kept["steps"]] == ["plate", "holes"] and "undo" not in app.backend.names()
    app.backend.log.clear()
    back = await build(app, BRACKET, new="part", on_error="rollback")
    assert [values for name, values in app.backend.log if name == "undo"] == [{"to": "cp_1"}]
    assert back["rolled_back"] == {"to": "cp_1", "verified": True} and back["document"]["created"] is True
    assert "preview" not in back and back["failed"]["step"] == 3


async def test_a_refused_rollback_is_reported(app):
    app.backend.failures.update(
        add_hole={"ok": False, "code": "HOLE_FAILED", "error": "No."},
        undo={"ok": False, "code": "CHECKPOINT_DIVERGED", "error": "Changed outside."})
    back = (await build(app, BRACKET, new="part", on_error="rollback"))["rolled_back"]
    assert back["verified"] is False and back["code"] == "CHECKPOINT_DIVERGED" and back["hint"]


async def test_references_take_the_real_value(app):
    steps = [{"id": "body", "tool": "add_box", "arguments": {**BRACKET[0]["arguments"], "name": "Gövde"}},
             {"tool": "set_dimension", "arguments": {
                 "dimension_name": {"$ref": "body.dimensions.depth"}, "value_mm": 9}},
             {"tool": "rename_feature", "arguments": {"name": {"$ref": "body.feature"}, "new_name": "Taban"}}]
    data = await build(app, steps, new="part")
    calls = dict(app.backend.log)
    assert calls["set_dimension"]["dimension_name"] == "D1@Gövde" and calls["rename_feature"]["name"] == "Gövde"
    assert [row["id"] for row in data["steps"]] == ["body", "s2", "s3"]
    steps[1]["arguments"]["dimension_name"] = {"$ref": "body.dimensions.radius"}
    app.backend.log.clear()
    missing = await build(app, steps, new="part")
    assert missing["code"] == "REFERENCE_NOT_FOUND" and "depth" in missing["failed"]["message"]
    assert missing["field"] == "/steps/1/arguments/dimension_name" and "set_dimension" not in app.backend.names()


def changed(index, **values):
    steps = [dict(step) for step in BRACKET]
    steps[index] = {**steps[index], **values}
    return steps


@pytest.mark.parametrize("steps, code, field", [
    (changed(1, id="plate"), "INVALID_ARGUMENT", "/steps/1/id"),
    (changed(1, id="a b"), "INVALID_ARGUMENT", "/steps/1/id"),
    (changed(1, id="x" * 33), "INVALID_ARGUMENT", "/steps/1/id"),
    (changed(1, id="a\n"), "INVALID_ARGUMENT", "/steps/1/id"),
    (changed(2, tool="add_filet"), "INVALID_ARGUMENT", "/steps/2/tool"),
    (changed(2, arguments={"radius_mm": -1}), "INVALID_ARGUMENT", "/steps/2/arguments/radius_mm"),
    (changed(2, arguments={"radius_mm": {"$ref": "plate.feature"}}), "INVALID_ARGUMENT",
     "/steps/2/arguments/radius_mm"),
    *((changed(2, arguments={"radius_mm": 4, "edges": {"$ref": ref}}), "INVALID_ARGUMENT", "/steps/2/arguments/edges")
      for ref in ("nobody.feature", "round.feature", "plate.volume", "plate.dimensions", "plate", 3)),
    (changed(0, arguments={**BRACKET[0]["arguments"], "name": {"$ref": "holes.feature"}}), "INVALID_ARGUMENT",
     "/steps/0/arguments/name"),
    (changed(2, arguments={"radius_mm": 4, "edges": {"$ref": "plate.feature", "x": 1}}), "INVALID_ARGUMENT",
     "/steps/2/arguments/edges"),
    *((changed(1, tool=tool, arguments={}), "STEP_NOT_ALLOWED", "/steps/1/tool") for tool in (
        "new_part", "new_assembly", "open_part", "open_assembly", "activate_document", "close_part", "pro_edit",
        "pro_build")),
    (changed(1, tool="delete_component", arguments={"component": "a-1"}), "STEP_NEEDS_PLAN", "/steps/1/tool"),
    (changed(1, tool="replace_component", arguments={"name": "a-1", "path": "C:/b.sldprt"}), "STEP_NEEDS_PLAN",
     "/steps/1/tool"),
    (changed(1, tool="delete_feature", arguments={"name": "Plate", "with_children": True}), "STEP_NEEDS_PLAN",
     "/steps/1/arguments/with_children"),
    (changed(1, tool="delete_feature", arguments={"name": "Plate", "with_equations": True}), "STEP_NEEDS_PLAN",
     "/steps/1/arguments/with_equations"),
    (changed(1, tool="save_part", arguments={"path": "C:/x/y.sldprt", "overwrite": True}), "STEP_NEEDS_PLAN",
     "/steps/1/arguments/overwrite"),
])
async def test_a_wrong_step_is_refused_before_any_cad_call(app, steps, code, field):
    data = await build(app, steps, new="part")
    assert (data["code"], data["field"], data["mutation_started"]) == (code, field, False)
    assert app.backend.log == []
    if code == "STEP_NEEDS_PLAN":
        assert "pro_run_plan" in data["hint"]


async def test_outputs_are_protected_like_in_plans(app, tmp_path):
    old = tmp_path / "old.step"
    old.write_text("x")
    export = {"tool": "export", "arguments": {"path": str(old)}}
    data = await build(app, [*BRACKET, export], new="part", request_id="files")
    assert (data["code"], data["field"]) == ("OUTPUT_EXISTS", "/steps/3/arguments/path")
    twice = {"tool": "export", "arguments": {"path": str(tmp_path / "new.step")}}
    data = await build(app, [*BRACKET, twice, twice], new="part", dry_run=True)
    assert (data["code"], data["field"]) == ("OUTPUT_REUSED", "/steps/4/arguments/path")
    assert app.backend.log == []
    # The refusal changed nothing, so the corrected call may use the same request_id.
    assert (await build(app, [*BRACKET, twice], new="part", request_id="files"))["ok"] is True


async def test_64_steps_pass_and_65_are_refused(app):
    steps = [SKETCH] * 64
    data = await build(app, steps, new="part")
    assert data["ok"] is True and len(data["steps"]) == 64 and data["steps"][-1]["id"] == "s64"
    app.backend.log.clear()
    data = await build(app, [*steps, SKETCH], new="part")
    assert (data["code"], data["field"], data["mutation_started"]) == ("INVALID_ARGUMENT", "/steps", False)
    assert app.backend.log == []


async def test_the_document_must_be_named_new_or_editable(app):
    data = await build(app, BRACKET, new="part", document="Mine")
    assert (data["code"], data["field"]) == ("INVALID_ARGUMENT", "/document") and app.backend.log == []
    data = await build(app, BRACKET, new="assembly", on_error="rollback")
    assert (data["code"], data["field"]) == ("INVALID_ARGUMENT", "/on_error") and app.backend.log == []
    app.backend.failures["adopt"] = {"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "No."}
    data = await build(app, BRACKET, request_id="again")
    assert (data["code"], data["mutation_started"]) == ("DOCUMENT_NOT_AUTHORIZED", False)
    assert app.backend.names() == ["adopt"] and data["request_key_released"] is True


async def test_an_assembly_is_built_without_a_checkpoint(app):
    app.backend.kind = "assembly"
    data = await build(app, [{"tool": "insert_component", "arguments": {"path": "C:/a.sldprt"}}])
    assert data["ok"] is True and data["checkpoint"] is None and "begin_group" not in app.backend.names()


async def test_a_dry_run_starts_nothing(app):
    data = await build(app, BRACKET, new="part", dry_run=True)
    assert data["ok"] is True and data["status"] == "validated" and app.backend.log == []
    assert data["steps"] == [{"id": step["id"], "tool": step["tool"]} for step in BRACKET]


async def test_a_repeated_request_returns_the_first_result(app):
    first = await build(app, BRACKET, new="part", request_id="one")
    count = len(app.backend.log)
    again = await build(app, BRACKET, new="part", request_id="one", on_error="keep")
    assert again["replayed"] is True and again["steps"] == first["steps"] and len(app.backend.log) == count
    other = await build(app, BRACKET[:2], new="part", request_id="one")
    assert other["code"] == "OPERATION_KEY_CONFLICT" and len(app.backend.log) == count
    # The id the server made works the same way.
    made = await build(app, BRACKET, new="part")
    count = len(app.backend.log)
    assert (await build(app, BRACKET, new="part", request_id=made["request_id"]))["replayed"] is True
    assert len(app.backend.log) == count


async def test_a_poll_shows_the_whole_build(app):
    done = await build(app, BRACKET, new="part")
    polled = await app.call("pro_operation", {"operation_id": done["operation_id"]})
    assert polled.structuredContent["steps"] == done["steps"]
    assert "details_uri" not in polled.structuredContent


async def test_a_view_that_cannot_be_shown_is_a_warning(app):
    app.backend.failures["show"] = {"ok": False, "code": "SCREENSHOT_CAPTURE_FAILED", "error": "Refused."}
    data = await build(app, BRACKET, new="part")
    assert data["ok"] is True and "preview" not in data
    assert any("SCREENSHOT_CAPTURE_FAILED" in warning for warning in data["warnings"])


async def test_read_only_steps_carry_their_result(app):
    data = await build(app, [*BRACKET, {"id": "look", "tool": "list_faces", "arguments": {}}], new="part")
    assert data["steps"][3]["result"]["faces"] == [{"id": "face:1"}]


def test_the_tool_is_published_everywhere_and_short():
    assert all(published("pro_build", profile) for profile in ("full", "compact", "live"))
    assert len(REGISTRY["pro_build"].description) <= 400
