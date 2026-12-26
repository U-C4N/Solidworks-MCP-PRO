"""pro_context, pro_edit and pro_undo on a stateful fake part, without SOLIDWORKS."""
import json
from types import SimpleNamespace

import pytest

from conftest import FakeEdge, FakeFace
from solidworks_mcp_pro.envelope import HINTS, PRE_MUTATION, normalize_failure
from solidworks_mcp_pro.native import live
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession

EDGE, FACE, DIMENSION, COMPONENT, FEATURE = 1, 2, 14, 20, 22


def refused(code, function, *args, **kwargs):
    with pytest.raises(CadError) as caught:
        function(*args, **kwargs)
    assert caught.value.code == code, caught.value
    return caught.value.details


def same(cad, before):
    assert (cad.part.names(), cad.part.volume, cad.part.stamp) == before


def state(cad):
    return cad.part.names(), cad.part.volume, cad.part.stamp


# pro_context

def test_context_describes_the_open_part_in_one_short_reply(plate):
    before, target = state(plate), plate.session._model
    result = live.context(plate.session)
    assert result["document"] == {"title": "Parça1", "path": "", "type": "part", "dirty": True, "editable": True,
                                  "configuration": "Default", "is_target": True}
    assert result["units"] == {"system": "MMGS", "length": "mm"}
    assert result["features"] == [{"name": "Plate", "type": "Extrusion"}, {"name": "Hole", "type": "Cut"},
                                  {"name": "Fillet", "type": "Fillet"}]
    assert {"name": "diameter@Sketch2", "feature": "Hole", "role": "diameter", "value": 6, "unit": "mm",
            "driving": True} in result["dimensions"]
    assert {"name": "D1@Plate", "feature": "Plate", "role": "depth", "value": 8, "unit": "mm",
            "driving": True} in result["dimensions"]
    assert result["bounds_mm"] == {"min": [0, 0, 0], "max": [80, 60, 8]}
    assert result["selection"] == [] and "mass" not in result and "truncated" not in result
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":"))) <= 1500
    same(plate, before)
    assert plate.session._model is target and plate.part.writes == []


def test_context_never_moves_the_target_or_needs_rights(plate):
    other = NativeSession(plate.app)
    assert live.context(other)["document"]["editable"] is False
    assert other._model is None and other._documents_rights == []
    foreign = SimpleNamespace()
    other._model = foreign
    assert live.context(other)["document"]["is_target"] is False
    assert other._model is foreign


def test_context_without_solidworks_or_document(plate, monkeypatch):
    plate.app.ActiveDoc = None
    assert live.context(plate.session) == {"ok": True, "document": None}
    lost = NativeSession()
    monkeypatch.setattr(lost, "attach", lambda **_: None)
    refused("NOT_CONNECTED", live.context, lost)


def test_context_sections_limits_and_broken_features(plate):
    plate.part.feature("Hole").error = 5
    result = live.context(plate.session, include=["features", "dimensions", "mass", "components"], max_items=2)
    assert set(result) == {"ok", "features", "dimensions", "mass", "components", "truncated"}
    assert result["truncated"] == ["features", "dimensions"]
    assert result["features"][1] == {"name": "Hole", "type": "Cut", "error": 5}
    assert len(result["dimensions"]) == 2 and result["components"] == []
    assert result["mass"]["volume_mm3"] == pytest.approx(plate.part.volume * 1e9)
    assert refused("INVALID_ARGUMENT", live.context, plate.session, include=["bogus"])["field"] == "/include"


def test_context_of_an_empty_part_has_no_bounds(live_part):
    result = live.context(live_part.session)
    assert result["bounds_mm"] is None and result["features"] == [] and "errors" not in result


def test_context_keeps_the_readable_sections(plate, monkeypatch):
    monkeypatch.setattr(plate.part, "GetUserPreferenceInteger", lambda *_: 1 / 0)
    result = live.context(plate.session)
    assert result["units"] is None and "division" in result["errors"]["units"] and result["features"]


def test_a_sketch_listed_before_its_feature_still_belongs_to_it(plate):
    hole = plate.part.feature("Hole")
    plate.part.features.insert(5, hole.subs[0])
    result = live.context(plate.session)
    assert "Sketch2" not in [row["name"] for row in result["features"]]
    assert next(row for row in result["dimensions"] if row["name"] == "diameter@Sketch2")["feature"] == "Hole"


def test_context_describes_every_kind_of_selection(plate):
    hole, box = plate.part.feature("Hole"), plate.part.feature("Plate")
    wall = FakeFace(hole, .003)
    plate.select(FACE, wall)
    plate.select(EDGE, FakeEdge(wall, FakeFace(box), length=.0188))
    plate.select(DIMENSION, plate.part.Parameter("D1@Plate"))
    plate.select(COMPONENT, SimpleNamespace(Name2="Bolt-1"))
    plate.select(FEATURE, hole)
    plate.select(15, object())
    plate.select(FACE, object())
    items = list(plate.part.SelectionManager.items)
    rows = live.context(plate.session, include=["selection"])["selection"]
    assert rows[:6] == [
        {"type": "face", "feature": "Hole", "surface": "cylinder", "radius_mm": 3, "dimensions": ["diameter@Sketch2"]},
        {"type": "edge", "length_mm": 18.8, "features": ["Hole", "Plate"]},
        {"type": "dimension", "name": "D1@Plate"}, {"type": "component", "name": "Bolt-1"},
        {"type": "feature", "feature": "Hole", "dimensions": ["diameter@Sketch2"]}, {"type": "note"}]
    assert set(rows[6]) == {"type", "error"} and rows[6]["type"] == "face"
    assert plate.part.SelectionManager.items == items


# pro_edit

def test_three_dimensions_take_one_rebuild(plate):
    result = live.edit(plate.session, {"D1@Plate": 10, "Plate.width": 100, "Hole.diameter": 8})
    assert plate.part.writes == ["SetSystemValue3"] * 3 + ["EditRebuild3"]
    assert result["changed"] == [
        {"name": "D1@Plate", "key": "D1@Plate", "from": 8, "to": 10, "unit": "mm"},
        {"name": "width@Sketch1", "key": "Plate.width", "from": 80, "to": 100, "unit": "mm"},
        {"name": "diameter@Sketch2", "key": "Hole.diameter", "from": 6, "to": 8, "unit": "mm"}]
    assert result["volume_mm3"] == pytest.approx(plate.part.volume * 1e9)
    assert result["bounds_mm"]["max"] == [100, 60, 10] and result["checkpoint"] == "cp_4"
    assert plate.app.CommandInProgress is False


@pytest.mark.parametrize("key, name", [("Plate.depth", "D1@Plate"), ("Plate.D1", "D1@Plate"),
                                       ("Sketch1.height", "height@Sketch1"), ("Fillet.D1", "D1@Fillet")])
def test_a_role_is_a_told_name_or_the_part_before_the_at_sign(plate, key, name):
    result = live.edit(plate.session, {key: 5}, dry_run=True)
    assert [row["name"] for row in result["dimensions"]] == [name] and plate.part.writes == []


def test_a_dotted_feature_name_and_an_undisplayed_dimension_are_found(live_part):
    live_part.box("Gövde v1.2")
    result = live.edit(live_part.session, {"Gövde v1.2.depth": 9}, dry_run=True)
    assert result["dimensions"][0]["name"] == "D1@Gövde v1.2"
    box = live_part.part.feature("Gövde v1.2")
    box.GetFirstDisplayDimension = lambda: None
    assert live.edit(live_part.session, {"D1@Gövde v1.2": 9}, dry_run=True)["dimensions"][0]["value"] == 8


def test_selected_means_the_one_selected_face_edge_or_feature(plate):
    hole, box = plate.part.feature("Hole"), plate.part.feature("Plate")
    refused("DIMENSION_NOT_FOUND", live.edit, plate.session, {"selected.diameter": 9})
    for kind, entity in ((FACE, FakeFace(hole, .003)), (EDGE, FakeEdge(FakeFace(hole, .003), FakeFace(box))),
                         (FEATURE, hole)):
        plate.part.SelectionManager.items = [(kind, entity, None)]
        result = live.edit(plate.session, {"selected.diameter": 9}, dry_run=True)
        assert result["dimensions"][0]["name"] == "diameter@Sketch2"
    plate.select(FEATURE, box)
    assert refused("DIMENSION_NOT_FOUND", live.edit, plate.session, {"selected.diameter": 9})["selected_count"] == 2
    assert plate.part.writes == []


def test_a_selection_inside_a_component_is_not_mistaken_for_an_own_feature(plate):
    plate.part.kind = 2
    plate.select(FACE, FakeFace(plate.part.feature("Hole"), .003), SimpleNamespace(Name2="Plate-1"))
    details = refused("DIMENSION_NOT_FOUND", live._find, plate.part, "selected.diameter",
                      live._dimensions(live._tree(plate.part)), {})
    assert details["component"] == "Plate-1"


def test_every_name_is_checked_before_the_first_write(plate):
    edit, before = live.edit, state(plate)
    details = refused("DIMENSION_NOT_FOUND", edit, plate.session, {"D1@Plate": 9, "Plate.radius": 1})
    assert details["names"] == ["D1@Plate", "width@Sketch1", "height@Sketch1"]
    assert refused("DIMENSION_NOT_FOUND", edit, plate.session, {"D9@Plate": 9})["names"] == ["D1@Plate"] + [
        "width@Sketch1", "height@Sketch1"]
    plate.part.Parameter("D1@Fillet").DrivenState = 1
    refused("DIMENSION_DRIVEN", edit, plate.session, {"D1@Plate": 9, "Fillet.D1": 1})
    assert refused("INVALID_ARGUMENT", edit, plate.session, {"D1@Plate": 9, "Plate.depth": 7})["field"] == "/set"
    same(plate, before)


def test_an_ambiguous_role_names_its_candidates(live_part):
    live_part.box()
    twin = live_part.part.add("Twin", "Cut", sketch_dimensions=[("D1", .001)], dimensions=[("D1", .002)])
    details = refused("DIMENSION_ALIAS_AMBIGUOUS", live.edit, live_part.session, {"Twin.D1": 3})
    assert details["candidates"] == ["D1@Twin", f"D1@{twin.subs[0].name}"]
    assert details["mutation_started"] is False


@pytest.mark.parametrize("values", [{}, {f"D{n}@Plate": 1 for n in range(33)}, None])
def test_a_wrong_number_of_dimensions_is_refused_without_com(values):
    details = refused("INVALID_ARGUMENT", live.edit, None, values)
    assert details["field"] == "/set" and details["mutation_started"] is False


@pytest.mark.parametrize("value", [True, "5", float("nan"), None])
def test_a_value_must_be_a_finite_number(value):
    assert refused("INVALID_ARGUMENT", live.edit, None, {"a/b": value})["field"] == "/set/a~1b"


def test_thirty_two_dimensions_work(live_part):
    live_part.box()
    live_part.hole("Holes", *([5] * 32))
    names = [dimension.GetNameForSelection() for dimension in live_part.part.feature("Holes").subs[0].dimensions]
    live_part.part.writes.clear()
    assert len(live.edit(live_part.session, dict.fromkeys(names, 4))["changed"]) == 32
    assert live_part.part.writes.count("EditRebuild3") == 1


def test_angles_are_degrees(plate):
    plate.part.Parameter("D1@Fillet").kind = 1
    result = live.edit(plate.session, {"D1@Fillet": 90})
    assert result["changed"][0]["to"] == 90 and result["changed"][0]["unit"] == "deg"
    assert plate.part.Parameter("D1@Fillet").raw == pytest.approx(1.5707963)


@pytest.mark.parametrize("fault", ["refused", "ignored", "broken", "rebuild"])
def test_one_failure_restores_every_value(plate, fault):
    part, volume = plate.part, plate.part.volume
    code = "DIMENSION_VALUE_NOT_RETAINED"
    if fault in ("refused", "ignored"):
        getattr(part, fault + "_dimensions").add("diameter")
    elif fault == "broken":
        code = "DIMENSION_POSTCONDITION_FAILED"
        part.break_on_rebuild = part.feature("Fillet"), lambda model: model.value("D1@Plate") > 8
    else:
        code = "DIMENSION_POSTCONDITION_FAILED"
        original, answers = part.EditRebuild3, [False, True, True]
        part.EditRebuild3 = lambda: original() and answers.pop(0)
    details = refused(code, live.edit, plate.session, {"D1@Plate": 10, "Hole.diameter": 8})
    assert details["rollback"] == {"attempted": True, "verified": True}
    assert (part.value("D1@Plate"), part.value("diameter@Sketch2")) == (8, 6) and part.volume == volume
    assert part.writes.count("EditRebuild3") == (2 if fault != "refused" else 1)
    assert live.undo(plate.session)["removed_features"] == ["Fillet"]


def test_an_unverified_restore_is_said(plate):
    plate.part.EditRebuild3 = lambda: False
    details = refused("DIMENSION_POSTCONDITION_FAILED", live.edit, plate.session, {"D1@Plate": 10})
    assert details["rollback"]["verified"] is False and details["outcome_may_be_indeterminate"] is True


# Rights

def test_only_the_named_document_is_adopted(plate, tmp_path):
    session, before = NativeSession(plate.app), state(plate)
    values = {"D1@Plate": 9}
    refused("DOCUMENT_NOT_AUTHORIZED", live.edit, session, values)
    refused("DOCUMENT_MISMATCH", live.edit, session, values, allow_edit=True)
    session = NativeSession(plate.app)
    refused("DOCUMENT_MISMATCH", live.edit, session, values, document="Other", allow_edit=True)
    refused("DOCUMENT_NOT_AUTHORIZED", live.edit, session, values, document="Parça1")
    refused("DIMENSION_NOT_FOUND", live.edit, session, {"nope": 1}, document="Parça1", allow_edit=True)
    assert live.edit(session, values, document="Parça1", allow_edit=True, dry_run=True)["dry_run"] is True
    assert session._documents_rights == [] and session._model is None
    same(plate, before)
    assert live.edit(session, values, document="Parça1", allow_edit=True)["checkpoint"] == "cp_1"
    assert session.rights(plate.part)["editable"] is True
    plate.part.path = str(tmp_path / "plate.sldprt")
    refused("DOCUMENT_MISMATCH", live.edit, session, values, document="Parça1")
    assert live.edit(session, {"D1@Plate": 8}, document=plate.part.path)["ok"] is True


def test_a_read_only_document_is_not_adopted(plate):
    session, plate.part.read_only = NativeSession(plate.app), True
    details = refused("DOCUMENT_READ_ONLY", live.edit, session, {"D1@Plate": 9}, document="Parça1", allow_edit=True)
    assert details["mutation_started"] is False and session._documents_rights == []


def test_undo_needs_rights_a_part_and_the_named_document(plate):
    refused("DOCUMENT_MISMATCH", live.undo, plate.session, document="Other")
    refused("DOCUMENT_NOT_AUTHORIZED", live.undo, NativeSession(plate.app))
    plate.part.kind = 2
    refused("UNDO_UNSUPPORTED_DOCUMENT", live.undo, plate.session)


# History and pro_undo

def test_undo_last_then_the_rest(plate):
    result = live.undo(plate.session)
    assert result["to"] == "cp_3" and result["removed_features"] == ["Fillet"]
    assert result["verified"] and result["fully_reverted"] and result["not_reverted"] == []
    assert plate.part.names() == ["Plate", "Sketch1", "Hole", "Sketch2"]
    assert plate.part.writes == ["DeleteSelection2", "EditRebuild3"]
    result = live.undo(plate.session, "cp_1")
    assert result["undone"] == ["cp_2", "cp_1"] and result["removed_features"] == ["Hole", "Plate"]
    assert plate.part.names() == [] and plate.part.volume == 0
    plate.part.writes.clear()
    again = live.undo(plate.session, "cp_1")
    assert again["already_there"] is True and plate.part.writes == []
    refused("CHECKPOINT_UNKNOWN", live.undo, plate.session)
    refused("CHECKPOINT_UNKNOWN", live.undo, plate.session, "cp_2")


def test_dry_run_only_lists(plate):
    live.edit(plate.session, {"D1@Plate": 10, "Hole.diameter": 8})
    before = state(plate)
    result = live.undo(plate.session, "cp_2", dry_run=True)
    assert result["removed_features"] == ["Fillet", "Hole"] and result["dry_run"] is True
    assert result["restored_dimensions"] == [{"name": "D1@Plate", "to": 8, "unit": "mm"}]
    same(plate, before)
    assert live.undo(plate.session)["to"] == "cp_4"


def test_the_oldest_value_of_a_dimension_comes_back(plate):
    volume = plate.part.volume
    live.edit(plate.session, {"D1@Plate": 10})
    plate.native("set_dimension", dimension_name="D1@Plate", value_mm=12)
    plate.part.writes.clear()
    live.undo(plate.session, "cp_4")
    assert plate.part.value("D1@Plate") == 8 and plate.part.volume == pytest.approx(volume)
    assert plate.part.writes == ["SetSystemValue3", "EditRebuild3"]


def test_a_feature_of_the_user_in_between_diverges(plate):
    plate.part.add("Mine", "Cut", sketch_dimensions=[("D1", .001)])
    before = state(plate)
    for to in ("last", "cp_1"):
        assert refused("CHECKPOINT_DIVERGED", live.undo, plate.session, to)["mutation_started"] is False
    same(plate, before)
    # An edit after it can be undone alone, but no undo runs across the user's feature.
    plate.hole("Second")
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session, "cp_1")
    assert live.undo(plate.session)["removed_features"] == ["Second"]
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session)
    assert "Mine" in plate.part.names()


def test_a_changed_volume_or_configuration_diverges_also_after_an_undo(plate):
    live.undo(plate.session)
    plate.part.Parameter("D1@Plate").raw = .009
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session, "cp_3")
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session)
    plate.part.Parameter("D1@Plate").raw = .008
    plate.part.configuration = "Long"
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session)


def test_a_renamed_box_is_still_found(live_part):
    live_part.box()
    live.edit(live_part.session, {"Plate.depth": 10})
    live_part.native("rename_feature", name="Plate", new_name="Gövde")
    assert live.edit(live_part.session, {"Gövde.depth": 11}, dry_run=True)["dimensions"][0]["name"] == "D1@Gövde"
    assert live.undo(live_part.session, "cp_2")["renamed"] == [{"from": "Gövde", "to": "Plate"}]
    assert live_part.part.value("D1@Plate") == 8
    live_part.native("rename_feature", name="Plate", new_name="Gövde")
    assert live.undo(live_part.session, "cp_1")["removed_features"] == ["Gövde"]
    assert live_part.part.names() == []


def test_a_chain_of_renames_goes_back(live_part):
    live_part.box("A")
    for old, new in (("A", "B"), ("B", "A"), ("A", "C")):
        live_part.native("rename_feature", name=old, new_name=new)
    live.edit(live_part.session, {"D1@C": 9})
    live.undo(live_part.session, "cp_2")
    assert live_part.part.names()[0] == "A" and live_part.part.value("D1@A") == 8


def test_a_failed_deletion_keeps_the_groups_and_can_be_finished(plate):
    plate.part.refused_deletions.add("Hole")
    details = refused("FEATURE_DELETE_FAILED", live.undo, plate.session, "cp_1")
    assert details["changes_may_remain"] is True and details["mutation_started"] is True
    assert normalize_failure({"ok": False, "code": "FEATURE_DELETE_FAILED", **details})["mutation_started"] is True
    assert plate.part.names() == ["Plate", "Sketch1", "Hole", "Sketch2"]
    plate.part.refused_deletions.clear()
    assert live.undo(plate.session, "cp_1")["removed_features"] == ["Hole", "Plate"]


def test_an_undo_that_misses_the_old_volume_is_a_failure(plate):
    plate.part.feature("Plate").removes = 0
    original = plate.part.EditRebuild3

    def shrink():
        plate.part.feature("Plate").removes = 1e-6
        return original()
    plate.part.EditRebuild3 = shrink
    details = refused("UNDO_NOT_VERIFIED", live.undo, plate.session)
    assert details["mismatches"] == ["volume"] and details["changes_may_remain"] is True


def test_dependent_features_and_equations_refuse_before_a_write(plate):
    stranger = SimpleNamespace(Name="Mine")
    plate.part.feature("Fillet").GetChildren = lambda: [stranger]
    assert refused("DEPENDENT_FEATURES", live.undo, plate.session)["dependents"] == ["Mine"]
    plate.part.feature("Fillet").GetChildren = lambda: []
    plate.part.equations = ['"D1@Fillet" = "D1@Plate" / 2']
    assert refused("REFERENCING_EQUATIONS_PRESENT", live.undo, plate.session)["equations"] == plate.part.equations
    plate.part.equations = []
    live.edit(plate.session, {"D1@Plate": 9})
    plate.part.equations = ['"D1@Plate" = 9']
    plate.part.writes.clear()
    refused("REFERENCING_EQUATIONS_PRESENT", live.undo, plate.session)
    assert plate.part.writes == []


def test_no_undo_across_a_deletion(plate):
    def remove():
        plate.part.features.remove(plate.part.feature("Fillet"))
        return {"ok": True, "deleted": True}
    plate.run("delete_feature", remove)
    plate.hole("Second")
    before = state(plate)
    assert refused("UNDO_NOT_POSSIBLE", live.undo, plate.session, "cp_4")["checkpoints"] == ["cp_4"]
    refused("UNDO_NOT_POSSIBLE", live.undo, plate.session, "cp_1")
    same(plate, before)
    assert live.undo(plate.session)["removed_features"] == ["Second"]


def test_what_stays_is_listed_until_the_end(plate):
    plate.run("set_material", lambda: {"ok": True, "material": "Steel"})
    plate.run("suppress_feature", lambda: {"ok": True, "changed": False})
    plate.part.writes.clear()
    result = live.undo(plate.session)
    assert result["not_reverted"] == [{"checkpoint": "cp_4", "tool": "set_material"}]
    assert result["fully_reverted"] is False and plate.part.writes == []
    assert live.undo(plate.session, "cp_4")["fully_reverted"] is False
    result = live.undo(plate.session)
    assert result["removed_features"] == ["Fillet"]
    assert result["not_reverted"] == [{"checkpoint": "cp_4", "tool": "set_material"}]


def test_a_self_guarded_write_is_recorded_and_a_read_is_not(plate):
    def custom_properties(action="get"):
        return {"ok": True}
    for action in ("get", "set", "get"):
        plate.session.run_guarded(custom_properties, action=action)
    assert [group["tool"] for group in plate.session.rights(plate.part)["history"]["groups"]][3:] == ["custom_properties"]
    assert live.undo(plate.session, dry_run=True)["not_reverted"][0]["tool"] == "custom_properties"


def test_an_earlier_sketch_survives_the_undo_of_its_feature(live_part):
    part = live_part.part
    live_part.box()

    def draw():
        part.features.append(part.sketch())
        return {"ok": True, "feature": part.features[-1].name}

    def extrude():
        sketch = part.features.pop()
        part.add("Boss", "Boss", sketched=False).subs.append(sketch)
        return {"ok": True, "feature": "Boss"}
    live_part.run("add_sketch", draw)
    live_part.run("extrude_sketch", extrude)
    assert live.undo(live_part.session)["removed_features"] == ["Boss"]
    assert part.names() == ["Plate", "Sketch1", "Sketch2"]
    live_part.run("extrude_sketch", extrude)
    live.undo(live_part.session, "cp_2")
    assert part.names() == ["Plate", "Sketch1"]


def test_dimensions_of_another_configuration_wait_for_it(plate):
    live.edit(plate.session, {"D1@Plate": 9})

    def configurations(action, name):
        plate.part.configuration = name
        return {"ok": True}
    plate.session.run_guarded(configurations, "activate", name="Long")
    refused("UNDO_NOT_POSSIBLE", live.undo, plate.session, "cp_4")
    plate.session.run_guarded(configurations, "activate", name="Default")
    assert live.undo(plate.session, "cp_4")["restored_dimensions"][0]["to"] == 8


def test_a_group_holds_every_edit_until_it_is_closed(live_part):
    assert live.begin_group(live_part.session) == "cp_1"
    live_part.box()
    live_part.hole()
    assert live.begin_group(live_part.session) == "cp_2"
    live_part.fillet()
    live_part.session.group = None
    live_part.hole("Outside")
    groups = live_part.session.rights(live_part.part)["history"]["groups"]
    assert [group["id"] for group in groups] == ["cp_1", "cp_2", "cp_3"]
    live.undo(live_part.session, "cp_2")
    assert live_part.part.names() == ["Plate", "Sketch1", "Hole", "Sketch2"]
    live.undo(live_part.session)
    assert live_part.part.names() == []


def test_an_empty_group_is_no_undo_step(plate):
    assert live.begin_group(plate.session) == "cp_4"
    assert live.undo(plate.session, "cp_4")["removed_features"] == [] and plate.part.writes == []
    live.begin_group(plate.session)
    assert live.undo(plate.session)["removed_features"] == ["Fillet"]


def test_a_change_of_the_user_inside_a_group_blocks_it(live_part):
    live.begin_group(live_part.session)
    live_part.box()
    live_part.part.add("Mine", "Cut", sketch_dimensions=[("D1", .001)])
    live_part.hole()
    refused("CHECKPOINT_DIVERGED", live.undo, live_part.session, "cp_1")


def test_fifty_groups_are_kept_and_closing_forgets_them(plate):
    for step in range(55):
        live.edit(plate.session, {"D1@Plate": 8 + step % 2})
    groups = plate.session.rights(plate.part)["history"]["groups"]
    assert len(groups) == live.MAX_GROUPS and groups[-1]["id"] == "cp_58"
    refused("CHECKPOINT_UNKNOWN", live.undo, plate.session, "cp_1")
    plate.session.forget(plate.part)
    plate.session.remember(plate.part, editable=True)
    refused("CHECKPOINT_UNKNOWN", live.undo, plate.session)


def test_an_edit_that_cannot_be_recorded_stands_and_blocks_undo(plate, monkeypatch):
    monkeypatch.setattr(live, "_signature", lambda *_: 1 / 0)
    assert plate.hole("Second")["ok"] is True
    monkeypatch.undo()
    refused("CHECKPOINT_DIVERGED", live.undo, plate.session)


@pytest.mark.parametrize("to", ["", "cp_", "cp_x", "first", None])
def test_a_malformed_checkpoint_is_refused(to):
    assert refused("INVALID_ARGUMENT", live.undo, None, to)["field"] == "/to"


@pytest.mark.parametrize("code", [
    "DIMENSION_ALIAS_AMBIGUOUS", "DIMENSION_DRIVEN", "CHECKPOINT_DIVERGED", "CHECKPOINT_UNKNOWN", "DEPENDENT_FEATURES",
    "REFERENCING_EQUATIONS_PRESENT", "UNDO_UNSUPPORTED_DOCUMENT", "UNDO_NOT_POSSIBLE"])
def test_the_new_refusals_have_hints_and_changed_nothing(code):
    assert code in PRE_MUTATION
    assert HINTS[code].isascii() and HINTS[code].endswith(".") and len(HINTS[code]) <= 200
