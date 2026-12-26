"""pro_settings: catalogue, preview, verified change, backup and restore, all without SOLIDWORKS."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from solidworks_mcp_pro import settings as s
from solidworks_mcp_pro.backend import NativeBackend
from solidworks_mcp_pro.client_snippets import render_configurations
from solidworks_mcp_pro.native import binding, preference_guard
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession
from solidworks_mcp_pro.profiles import published
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.tool_registry import REGISTRY
from test_server import FakeBackend


# A copy of the table in the 0.9.0 spec: key, member, kind, values, risk.
SYSTEM = """
template_part|swDefaultTemplatePart|string|.prtdot|medium
template_assembly|swDefaultTemplateAssembly|string|.asmdot|medium
template_drawing|swDefaultTemplateDrawing|string|.drwdot|medium
always_default_templates|swAlwaysUseDefaultTemplates|toggle||low
template_folders|swFileLocationsDocumentTemplates|string|folders|medium
material_folders|swFileLocationsMaterialDatabases|string|folders|medium
default_save_folder|swFileLocationsDefaultSave|string|folder|low
autorecover|swAutoSaveEnable|toggle||high
autorecover_interval|swAutoSaveInterval|integer|0..120|medium
autorecover_folder|swAutoSaveDirectory|string|folder|medium
backup|swBackupEnable|toggle||medium
backup_copies|swBackupCopiesPerDocument|integer|1..10|low
save_reminder|swSaveReminderEnable|toggle||low
save_reminder_interval|swSaveReminderInterval|integer|1..60|low
input_dimension_value|swInputDimValOnCreate|toggle||low
automatic_relations|swSketchAutomaticRelations|toggle||medium
snapping|swSketchInference|toggle||medium
fully_defined_sketches|swFullyConstrainedSketchMode|toggle||high
sketch_on_new_part|swSketchCreateSketchOnNewPart|toggle||high
rebuild_error_action|swRebuildErrorAction|integer|stop 1, continue 2, prompt 3|medium
show_whats_wrong|swShowErrorsEveryRebuild|toggle||low
rebuild_on_load|swPerformanceAssemRebuildOnLoad|integer|prompt 0, always 1, never 2|medium
resolve_lightweight|swResolveLightweight|integer|prompt 0, always 1|medium
load_references|swLoadExternalReferences|integer|prompt 0, all 1, none 2, changed_only 3|medium
load_lightweight|swAutoLoadPartsLightweight|toggle||medium
verify_on_rebuild|swPerformanceVerifyOnRebuild|toggle||medium
undo_steps|swUndoStepsMaximum|integer|1..500|low
view_transition_s|swViewAnimationSpeed|double|0..3|low
anti_aliasing|swSystemOptionDisplayAntiAliasing|integer|none 1, edges 2, full_scene 3|low
english_feature_names|swUseEnglishLanguageFeatureNames|toggle||medium
stl_quality|swSTLQuality|integer|coarse 1, fine 2, custom 3|low
"""
DOCUMENT = """
unit_system|swUnitSystem|integer|CGS 1, MKS 2, IPS 3, Custom 4, MMGS 5|medium
length_unit|swUnitsLinear|integer|mm 0, cm 1, m 2, in 3, ft 4, ft_in 5, um 8, mil 9|medium
length_decimals|swUnitsLinearDecimalPlaces|integer|0..8|low
angle_unit|swUnitsAngular|integer|deg 0, deg_min 1, deg_min_sec 2, rad 3|medium
angle_decimals|swUnitsAngularDecimalPlaces|integer|0..8|low
mass_unit|swUnitsMassPropMass|integer|mg 1, g 2, kg 3, lb 4|medium
drafting_standard|swDetailingDimensionStandard|integer|ANSI 1, ISO 2, DIN 3, JIS 4, BS 5, GOST 6, GB 7|medium
shaded_quality|swImageQualityShaded|integer|coarse 1, fine 2, custom 3|low
show_planes|swDisplayPlanes|toggle||low
show_axes|swDisplayAxes|toggle||low
show_origins|swDisplayOrigins|toggle||low
"""


def rows(text, scope):
    return [(scope, *line.split("|")) for line in text.strip().splitlines()]


TABLE = rows(SYSTEM, "system") + rows(DOCUMENT, "document")
MEMBERS = {row[1]: row[2] for row in TABLE}
NUMBERS = {member: 100 + index for index, member in enumerate(MEMBERS.values())}
CONSTANTS = {**NUMBERS, "swAutoSaveIntervalMode": 301, "swAutoSaveIntervalMode_Changes": 1,
             "swAutoSaveIntervalMode_Minutes": 2, "swDetailingNoOptionSpecified": 0,
             "swSTLDeviation": 401, "swSTLAngleTolerance": 402, "swImageQualityShadedDeviation": 403}


def number(key):
    return NUMBERS[MEMBERS[key]]


class Store:
    """Preferences by number. `stuck` numbers ignore writes, `after_write` adds side effects."""

    def __init__(self, values=None):
        self.values, self.writes, self.stuck = dict(values or {}), [], set()
        self.after_write = lambda key, value: None

    def read(self, key, default):
        return self.values.get(key, default)

    def write(self, key, value):
        self.writes.append((key, value))
        if key in self.stuck:
            return
        self.values[key] = value
        self.after_write(key, value)


class Extension:
    def __init__(self):
        self.store = Store()

    def _get(self, key, option, default):
        assert option == 0
        return self.store.read(key, default)

    def _set(self, key, option, value):
        assert option == 0
        self.store.write(key, value)
        return True

    def GetUserPreferenceToggle(self, key, option):
        return self._get(key, option, False)

    def GetUserPreferenceInteger(self, key, option):
        return self._get(key, option, 0)

    def GetUserPreferenceDouble(self, key, option):
        return self._get(key, option, 0.0)

    SetUserPreferenceToggle = SetUserPreferenceInteger = SetUserPreferenceDouble = _set


def like_solidworks(store, quality, tolerances):
    """Coarse and fine bring their own tolerances; custom comes only from writing a tolerance."""
    write = store.write

    def coupled(key, value):
        if key == quality and value == 3:
            store.writes.append((key, value))
            return
        write(key, value)
        if key == quality:
            store.values.update({tolerance: value / 1000 for tolerance in tolerances})
        elif key in tolerances:
            store.values[quality] = 3
    store.write = coupled


class Model:
    def __init__(self, path, title="Part"):
        self.path, self.title, self.dirty, self.read_only = str(path), title, False, False
        self.Extension = Extension()

    def GetPathName(self):
        return self.path

    def GetTitle(self):
        return self.title

    def GetSaveFlag(self):
        return self.dirty or bool(self.Extension.store.writes)

    def IsOpenedReadOnly(self):
        return self.read_only

    def IsOpenedViewOnly(self):
        return False


class App:
    def __init__(self):
        self.store, self.ActiveDoc = Store(), None

    def RevisionNumber(self):
        return "34.1.0"

    def GetUserPreferenceToggle(self, key):
        return self.store.read(key, False)

    def GetUserPreferenceIntegerValue(self, key):
        return self.store.read(key, 1)

    def GetUserPreferenceDoubleValue(self, key):
        return self.store.read(key, 1.0)

    def GetUserPreferenceStringValue(self, key):
        return self.store.read(key, "")

    def SetUserPreferenceToggle(self, key, value):
        self.store.write(key, value)

    def SetUserPreferenceIntegerValue(self, key, value):
        self.store.write(key, value)
        return True

    SetUserPreferenceDoubleValue = SetUserPreferenceStringValue = SetUserPreferenceIntegerValue


@pytest.fixture
def cad(monkeypatch, tmp_path):
    def constant(name):
        if name not in CONSTANTS:
            raise CadError("NATIVE_CONSTANT_UNAVAILABLE", name)
        return CONSTANTS[name]
    monkeypatch.setattr(binding, "constant", constant)
    monkeypatch.setattr(binding, "wrap", lambda value, interface: value)
    app = App()
    part = tmp_path / "Parça.sldprt"
    part.write_bytes(b"x")
    app.ActiveDoc = Model(part)
    return NativeSession(app), app, app.ActiveDoc


def refused(code, *args, **options):
    with pytest.raises(CadError) as caught:
        s.run_settings(*args, **options)
    assert caught.value.code == code, caught.value
    return caught.value


def files():
    return sorted(s.backup_folder().glob("*")) if s.backup_folder().is_dir() else []


# Catalogue

def test_the_catalogue_is_the_table_of_the_spec():
    assert len(TABLE) == 42 and len(rows(SYSTEM, "system")) == 31
    def values(item):
        if item.labels:
            return ", ".join(f"{label} {value}" for label, value in item.labels.items())
        if item.limits:
            return f"{item.limits[0]}..{item.limits[1]}"
        return item.path or ""
    assert [(item.scope, item.key, item.member, item.kind, values(item), item.risk)
            for item in s.CATALOGUE.values()] == TABLE


def test_the_catalogue_and_the_backup_list_need_no_solidworks():
    listed = s.run_settings(None, "catalog")
    assert listed["ok"] and len([row for row in listed["settings"] if row["scope"] != "server"]) == 42
    by_key = {row["key"]: row for row in s.run_settings(None, "catalog", scope="document")["settings"]}
    assert len(by_key) == 11 and by_key["length_unit"]["values"][0] == "mm"
    assert s.run_settings(None, "backups") == {"ok": True, "backups": []}


# Reading

def test_get_returns_labels_and_the_autorecover_unit(cad):
    session, app, model = cad
    app.store.values.update({number("rebuild_error_action"): 3, number("autorecover"): True,
                             number("autorecover_interval"): 10, number("load_references"): 77, 301: 2})
    keys = ["rebuild_error_action", "autorecover", "autorecover_interval", "load_references"]
    result = s.run_settings(session, "get", keys=keys)
    assert result["values"] == {"rebuild_error_action": "prompt", "autorecover": True,
                                "autorecover_interval": 10, "load_references": 77}
    assert result["units"] == {"autorecover_interval": "minutes"} and result["unsupported"] == []
    app.store.values[301] = 1
    assert s.read_settings(session, ["autorecover_interval"])["units"] == {"autorecover_interval": "changes"}
    assert len(s.run_settings(session, "get")["values"]) == 31 and app.store.writes == []


def test_get_reads_the_active_document_and_checks_a_given_path(cad, tmp_path):
    session, app, model = cad
    model.Extension.store.values[number("unit_system")] = 5
    result = s.run_settings(session, "get", scope="document")
    assert result["values"]["unit_system"] == "MMGS" and len(result["values"]) == 11
    assert result["document_path"] == model.path
    refused("DOCUMENT_MISMATCH", session, "get", scope="document", document_path=str(tmp_path / "other.sldprt"))
    app.ActiveDoc = None
    refused("NO_ACTIVE_DOCUMENT", session, "get", scope="document")


def test_a_member_this_solidworks_does_not_know_is_unsupported(cad, monkeypatch):
    session, app, model = cad
    monkeypatch.delitem(CONSTANTS, MEMBERS["undo_steps"])
    result = s.run_settings(session, "get", keys=["undo_steps", "backup"])
    assert result["unsupported"] == ["undo_steps"] and result["values"] == {"backup": False}
    refused("SETTING_UNSUPPORTED", session, "set", values={"undo_steps": 5, "backup": True}, dry_run=False)
    assert app.store.writes == []


def test_an_unknown_key_is_refused_with_close_names(cad):
    error = refused("INVALID_ARGUMENT", cad[0], "get", keys=["undo_step"])
    assert error.details["did_you_mean"][0] == "undo_steps" and error.details["mutation_started"] is False
    error = refused("INVALID_ARGUMENT", cad[0], "set", values={"unit_system": "MMGS"})
    assert "document" in error.message


# Changing

@pytest.mark.parametrize("key, value", [
    ("undo_steps", 0), ("undo_steps", 501), ("undo_steps", True), ("undo_steps", 1.5), ("undo_steps", "9"),
    ("view_transition_s", 3.1), ("view_transition_s", float("nan")), ("autorecover", 1), ("autorecover", "true"),
    ("rebuild_error_action", "halt"), ("rebuild_error_action", 9), ("rebuild_error_action", True),
    ("template_part", "part.prtdot"), ("template_part", "MISSING"), ("template_part", "WRONG"), ("template_part", 3),
    ("template_part", "a\x00b"), ("template_folders", "FILE"), ("template_folders", "TWO;relative"),
    ("template_folders", ""), ("autorecover_folder", "TWO")])
def test_every_value_is_checked_before_any_write(cad, tmp_path, key, value):
    (tmp_path / "wrong.asmdot").write_bytes(b"x")
    names = {"MISSING": tmp_path / "missing.prtdot", "WRONG": tmp_path / "wrong.asmdot", "FILE": tmp_path / "wrong.asmdot"}
    if isinstance(value, str):
        value = str(names.get(value, value)).replace("TWO", f"{tmp_path};{tmp_path}")
    error = refused("INVALID_ARGUMENT", cad[0], "set", values={"backup": True, key: value}, dry_run=False)
    assert error.details["key"] == key and cad[1].store.writes == [] and files() == []


def test_a_preview_writes_nothing(cad):
    session, app, model = cad
    app.store.values[number("rebuild_error_action")] = 3
    result = s.run_settings(session, "set", values={"rebuild_error_action": "Stop", "backup": False})
    assert result["dry_run"] is True and result["unchanged"] == ["backup"]
    assert result["changes"] == [{"key": "rebuild_error_action", "from": "prompt", "to": "stop", "risk": "medium"}]
    assert app.store.writes == [] and files() == []


def test_a_change_is_backed_up_first_and_read_back(cad, tmp_path):
    session, app, model = cad
    template = tmp_path / "Şablon.PRTDOT"
    template.write_bytes(b"x")
    seen = []
    app.store.after_write = lambda key, value: seen.append(len(files()))
    result = s.run_settings(session, "set", dry_run=False, values={
        "template_part": str(template), "autorecover": True, "view_transition_s": 0})
    assert result["ok"] and result["verified"] and set(seen) == {1}
    assert app.store.values == {number("template_part"): str(template), number("autorecover"): True,
                                number("view_transition_s"): 0.0}
    data = json.loads((s.backup_folder() / f"{result['backup_id']}.json").read_text(encoding="utf-8"))
    assert set(data) == {"id", "time", "scope", "document_path", "revision", "before", "after"}
    assert data["before"] == {"template_part": "", "autorecover": False, "view_transition_s": 1.0}
    assert data["revision"] == 34 and data["scope"] == "system"
    again = s.run_settings(session, "set", dry_run=False, values={"autorecover": True})
    assert again["changes"] == [] and "backup_id" not in again and len(files()) == 1


def test_a_value_that_is_not_kept_restores_the_earlier_changes(cad):
    session, app, model = cad
    app.store.stuck.add(number("undo_steps"))
    error = refused("SETTING_NOT_RETAINED", session, "set", dry_run=False,
                    values={"backup": True, "undo_steps": 50, "stl_quality": "fine"})
    assert error.details["key"] == "undo_steps" and "undo_steps" in error.message
    assert error.details["rollback"] == {"attempted": True, "verified": True}
    assert app.store.values[number("backup")] is False and files() == []
    assert number("stl_quality") not in dict(app.store.writes)


def test_a_failed_rollback_is_reported_and_keeps_the_backup(cad):
    session, app, model = cad
    app.store.stuck.add(number("undo_steps"))
    app.store.after_write = lambda key, value: app.store.stuck.add(key)
    error = refused("SETTING_NOT_RETAINED", session, "set", dry_run=False, values={"backup": True, "undo_steps": 50})
    assert error.details["rollback"]["verified"] is False
    assert error.details["outcome_may_be_indeterminate"] is True
    assert files()[0].stem == error.details["backup_id"]


def test_a_rollback_goes_on_after_a_value_it_cannot_restore(cad):
    session, app, model = cad
    app.store.stuck.add(number("undo_steps"))
    app.store.after_write = lambda key, value: app.store.stuck.add(key) if key == number("backup") else None
    refused("SETTING_NOT_RETAINED", session, "set", dry_run=False,
            values={"backup": True, "backup_copies": 7, "undo_steps": 50})
    assert app.store.values[number("backup")] is True and app.store.values[number("backup_copies")] == 1


def test_a_setter_that_raises_or_refuses_counts_as_not_retained(cad):
    session, app, model = cad
    app.SetUserPreferenceIntegerValue = lambda key, value: False
    refused("SETTING_NOT_RETAINED", session, "set", dry_run=False, values={"undo_steps": 50})

    def broken(key, value):
        raise RuntimeError("refused by SOLIDWORKS")
    app.SetUserPreferenceToggle = broken
    assert "refused by SOLIDWORKS" in refused(
        "SETTING_NOT_RETAINED", session, "set", dry_run=False, values={"backup": True}).message


def test_a_setting_with_a_pending_temporary_value_is_refused(cad):
    session, app, model = cad
    session._ensure()
    preference_guard.mark(number("stl_quality"), 1, "integer")
    for dry_run in (True, False):
        error = refused("SETTING_PENDING_RESTORE", session, "set", dry_run=dry_run,
                        values={"backup": True, "stl_quality": "fine"})
        assert error.details["keys"] == ["stl_quality"]
    assert app.store.writes == [] and files() == []
    # The same number of another kind is another preference.
    preference_guard.clear(number("stl_quality"), "integer")
    preference_guard.mark(number("stl_quality"), True, "toggle")
    assert s.run_settings(session, "set", values={"stl_quality": "fine"})["ok"]


# Document scope

def couple_units(model):
    """Like SOLIDWORKS 2026: a system brings its units, a length makes it Custom, and only Custom takes a mass."""
    store = model.Extension.store
    system, length, mass = (number(key) for key in ("unit_system", "length_unit", "mass_unit"))
    store.values.update({system: 5, length: 0, mass: 2, number("length_decimals"): 2})
    units = {1: (1, 2), 2: (2, 3), 3: (3, 4), 5: (0, 2)}

    def effect(key, value):
        if key == length:
            store.values[system] = 4
        elif key in (system, mass) and store.values[system] != 4:
            store.values[mass] = units[store.values[system]][1]
            if key == system:
                store.values[length] = units[value][0]
    store.after_write = effect
    return store


def test_a_document_change_needs_the_path_and_the_rights(cad, tmp_path):
    session, app, model = cad
    change = {"scope": "document", "values": {"show_planes": True}, "dry_run": False}
    refused("DOCUMENT_MISMATCH", session, "set", **change)
    refused("DOCUMENT_MISMATCH", session, "set", **change, document_path=str(tmp_path / "b.sldprt"), allow_edit=True)
    refused("DOCUMENT_NOT_AUTHORIZED", session, "set", **change, document_path=model.path)
    preview = s.run_settings(session, "set", **{**change, "dry_run": True}, document_path=model.path)
    assert preview["requires_allow_edit"] is True and preview["document_dirty"] is False
    assert model.Extension.store.writes == [] and not session.rights(model)["editable"]
    model.read_only = True
    refused("DOCUMENT_READ_ONLY", session, "set", **change, document_path=model.path, allow_edit=True)
    model.read_only = False
    result = s.run_settings(session, "set", **change, document_path=model.path, allow_edit=True)
    assert result["document_dirty"] is True and result["document_path"] == model.path
    assert s.run_settings(session, "set", scope="document", document_path=model.path, dry_run=False,
                          values={"show_axes": True})["ok"]


def test_a_never_saved_document_is_named_by_its_title(cad):
    session, app, model = cad
    model.path, model.title = "", "Part7"
    result = s.run_settings(session, "set", scope="document", document_path="Part7", allow_edit=True,
                            dry_run=False, values={"show_axes": True})
    assert result["document_path"] == "Part7"
    refused("DOCUMENT_MISMATCH", session, "get", scope="document", document_path="Part8")


def units_of(store):
    return tuple(store.values[number(key)] for key in ("unit_system", "length_unit", "mass_unit"))


def test_the_unit_system_is_applied_before_the_other_units(cad):
    session, app, model = cad
    store = couple_units(model)
    document = {"document_path": model.path, "dry_run": False}
    result = s.run_settings(session, "set", scope="document", allow_edit=True, **document,
                            values={"mass_unit": "lb", "length_unit": "cm", "unit_system": "Custom"})
    assert store.writes == [(number("unit_system"), 4), (number("length_unit"), 1), (number("mass_unit"), 4)]
    assert "side_effects" not in result and units_of(store) == (4, 1, 4)
    undone = s.run_settings(session, "restore", backup_id=result["backup_id"], **document)
    assert undone["ok"] and undone["skipped"] == [] and undone["document_dirty"] is True
    assert units_of(store) == (5, 0, 2)


def test_units_that_change_along_are_reported_and_come_back(cad):
    session, app, model = cad
    store = couple_units(model)
    document = {"document_path": model.path, "dry_run": False}
    for values, along, after in (
            ({"unit_system": "IPS"}, [("length_unit", "mm", "in"), ("mass_unit", "g", "lb")], (3, 3, 4)),
            ({"length_unit": "in"}, [("unit_system", "MMGS", "Custom")], (4, 3, 2))):
        result = s.run_settings(session, "set", scope="document", allow_edit=True, values=values, **document)
        assert result["side_effects"] == [{"key": key, "from": old, "to": new} for key, old, new in along]
        assert units_of(store) == after
        s.run_settings(session, "restore", backup_id=result["backup_id"], **document)
        assert units_of(store) == (5, 0, 2)


@pytest.mark.parametrize("values", [{"mass_unit": "kg"}, {"unit_system": "IPS", "length_unit": "mm"}])
def test_units_that_do_not_fit_the_unit_system_name_custom(cad, values):
    session, app, model = cad
    store = couple_units(model)
    failure = refused("SETTING_NOT_RETAINED", session, "set", scope="document", document_path=model.path,
                      allow_edit=True, dry_run=False, values=values)
    assert "unit_system=Custom" in str(failure) and failure.details["rollback"]["verified"] is True
    assert units_of(store) == (5, 0, 2)


# Backups

def changed(session, **values):
    return s.run_settings(session, "set", values=values, dry_run=False)["backup_id"]


def test_a_custom_stl_quality_comes_back_with_its_tolerances(cad):
    session, app, _ = cad
    tolerances = {401: 0.00026595744680851064, 402: 0.17453}
    app.store.values.update({number("stl_quality"): 3, **tolerances})
    like_solidworks(app.store, number("stl_quality"), tolerances)
    done = s.run_settings(session, "set", values={"stl_quality": "coarse"}, dry_run=False)
    assert done["changes"][0]["from"] == "custom" and app.store.values[401] == 0.001
    s.run_settings(session, "restore", backup_id=done["backup_id"], dry_run=False)
    assert app.store.values == {number("stl_quality"): 3, **tolerances}
    # Asking for what is already there changes nothing.
    assert s.run_settings(session, "set", values={"stl_quality": "custom"}, dry_run=False)["changes"] == []


def test_a_custom_shaded_quality_comes_back_with_its_deviation(cad):
    session, app, model = cad
    store = model.Extension.store
    store.values.update({number("shaded_quality"): 3, 403: 3.186887195995491e-05})
    like_solidworks(store, number("shaded_quality"), {403})
    options = {"scope": "document", "document_path": str(model.GetPathName()), "allow_edit": True, "dry_run": False}
    done = s.run_settings(session, "set", values={"shaded_quality": "fine"}, **options)
    assert store.values[number("shaded_quality")] == 2
    s.run_settings(session, "restore", backup_id=done["backup_id"], document_path=options["document_path"],
                   allow_edit=True, dry_run=False)
    assert store.values == {number("shaded_quality"): 3, 403: 3.186887195995491e-05}


def test_a_custom_shaded_quality_comes_back_to_a_model_of_another_size(cad):
    session, app, model = cad
    store = model.Extension.store
    like_solidworks(store, number("shaded_quality"), {403})
    write, size = store.write, 0.05099019513592785
    # SOLIDWORKS rounds the deviation to steps of the model's size.
    store.write = lambda key, value: write(key, size / (size / value // 20 * 20) if key == 403 else value)
    store.write(403, 5e-05)
    assert store.values == {number("shaded_quality"): 3, 403: 5.099019513592785e-05}
    options = {"scope": "document", "document_path": str(model.GetPathName()), "allow_edit": True, "dry_run": False}
    done = s.run_settings(session, "set", values={"shaded_quality": "coarse"}, **options)
    size = 0.0707106781186548
    assert s.run_settings(session, "restore", backup_id=done["backup_id"], document_path=options["document_path"],
                          allow_edit=True, dry_run=False)["verified"] is True
    assert store.values == {number("shaded_quality"): 3, 403: pytest.approx(5.12396e-05, rel=1e-5)}


def test_restore_tells_two_custom_qualities_apart(cad):
    session, app, model = cad
    store = model.Extension.store
    like_solidworks(store, number("shaded_quality"), {403})
    options = {"document_path": str(model.GetPathName()), "allow_edit": True, "dry_run": False}
    store.write(403, 5e-05)
    done = s.run_settings(session, "set", scope="document", values={"shaded_quality": "fine"}, **options)
    store.write(403, 4e-05)  # The user has chosen another custom quality since.
    kept = s.run_settings(session, "restore", backup_id=done["backup_id"], **options)
    assert kept["skipped"] == [{"key": "shaded_quality", "reason": "changed since"}] and store.values[403] == 4e-05
    forced = s.run_settings(session, "restore", backup_id=done["backup_id"], force=True, **options)
    assert [row["key"] for row in forced["changes"]] == ["shaded_quality"] and store.values[403] == 5e-05
    # A model of another size may allow no closer value than the present one; then there is nothing to undo.
    write, count = store.write, len(files())
    store.write = lambda key, value: write(key, 4.5e-05 if key == 403 else value)
    store.write(403, 4.5e-05)
    again = s.run_settings(session, "restore", backup_id=done["backup_id"], force=True, **options)
    assert again["verified"] is True and "backup_id" not in again and len(files()) == count


@pytest.mark.parametrize("dry_run", [True, False])
def test_a_custom_quality_without_tolerances_says_what_to_choose(cad, dry_run):
    session, app, _ = cad
    failure = refused("INVALID_ARGUMENT", session, "set", values={"stl_quality": "custom", "undo_steps": 50},
                      dry_run=dry_run)
    assert "coarse or fine" in str(failure) and failure.details["mutation_started"] is False
    assert app.store.writes == [] and files() == []


def test_a_backup_of_0_9_0_without_tolerances_restores_the_other_settings(cad):
    session, app, _ = cad
    app.store.values.update({number("stl_quality"): 2, number("undo_steps"): 100})
    done = s.run_settings(session, "set", values={"stl_quality": "coarse", "undo_steps": 50}, dry_run=False)
    path = s.backup_folder() / f"{done['backup_id']}.json"
    backup = json.loads(path.read_text(encoding="utf-8"))
    backup["before"]["stl_quality"] = 3
    path.write_text(json.dumps(backup), encoding="utf-8")
    undone = s.run_settings(session, "restore", backup_id=done["backup_id"], dry_run=False)
    assert undone["skipped"] == [{"key": "stl_quality", "reason": "tolerances unknown"}]
    assert app.store.values == {number("stl_quality"): 1, number("undo_steps"): 100}


def test_the_number_of_copies_does_not_switch_backups_on(cad):
    session, app, _ = cad
    app.store.values.update({number("backup"): False, number("backup_copies"): 1})
    # SOLIDWORKS switches backups on when their number is written.
    app.store.after_write = lambda key, value: (
        app.store.values.update({number("backup"): True}) if key == number("backup_copies") else None)
    done = s.run_settings(session, "set", values={"backup_copies": 3}, dry_run=False)
    assert app.store.values == {number("backup"): False, number("backup_copies"): 3}
    assert "side_effects" not in done
    s.run_settings(session, "set", values={"backup": True, "backup_copies": 5}, dry_run=False)
    assert app.store.values == {number("backup"): True, number("backup_copies"): 5}
    s.run_settings(session, "set", values={"backup": False, "backup_copies": 2}, dry_run=False)
    assert app.store.values == {number("backup"): False, number("backup_copies"): 2}


def test_restore_previews_applies_and_backs_up_itself(cad):
    session, app, model = cad
    backup = changed(session, undo_steps=50, backup=True)
    preview = s.run_settings(session, "restore", backup_id=backup)
    assert preview["dry_run"] is True and len(files()) == 1 and app.store.values[number("undo_steps")] == 50
    assert preview["changes"][1] == {"key": "undo_steps", "from": 50, "to": 1, "risk": "low"}
    result = s.run_settings(session, "restore", backup_id=backup, dry_run=False)
    assert app.store.values == {number("undo_steps"): 1, number("backup"): False}
    assert result["backup_id"] != backup and len(files()) == 2
    s.run_settings(session, "restore", backup_id=result["backup_id"], dry_run=False)
    assert app.store.values[number("undo_steps")] == 50


def test_restore_skips_what_the_user_changed_since(cad):
    session, app, model = cad
    backup = changed(session, undo_steps=50, backup=True)
    app.store.values[number("undo_steps")] = 70
    result = s.run_settings(session, "restore", backup_id=backup, dry_run=False)
    assert result["skipped"] == [{"key": "undo_steps", "reason": "changed since"}]
    assert app.store.values == {number("undo_steps"): 70, number("backup"): False}
    forced = s.run_settings(session, "restore", backup_id=backup, dry_run=False, force=True)
    assert forced["skipped"] == [] and app.store.values[number("undo_steps")] == 1


def test_a_document_backup_restores_only_its_own_document(cad, tmp_path):
    session, app, model = cad
    result = s.run_settings(session, "set", scope="document", document_path=model.path, allow_edit=True,
                            dry_run=False, values={"show_planes": True})
    app.ActiveDoc = Model(tmp_path / "other.sldprt")
    refused("DOCUMENT_MISMATCH", session, "restore", backup_id=result["backup_id"], dry_run=False)
    refused("INVALID_ARGUMENT", session, "restore", backup_id=result["backup_id"], scope="system")
    assert app.ActiveDoc.Extension.store.writes == []


def test_the_newest_twenty_backups_stay(cad):
    session, app, model = cad
    made = [changed(session, undo_steps=value) for value in range(2, 25)]
    listed = s.run_settings(None, "backups")["backups"]
    assert [row["backup_id"] for row in listed] == made[:-21:-1]
    assert listed[0]["keys"] == ["undo_steps"] and listed[0]["scope"] == "system" and listed[0]["time"]


@pytest.mark.parametrize("damage", [
    lambda data: "{not json", lambda data: "[]", lambda data: json.dumps({**data, "id": "other"}),
    lambda data: json.dumps({**data, "scope": "server"}), lambda data: json.dumps({**data, "before": {}}),
    lambda data: json.dumps({**data, "before": {"undo_steps": "5"}}),
    lambda data: json.dumps({**data, "before": {"nope": 5}, "after": {"nope": 6}})])
def test_a_damaged_backup_changes_nothing(cad, damage):
    session, app, model = cad
    backup = changed(session, undo_steps=50)
    path = s.backup_folder() / f"{backup}.json"
    path.write_text(damage(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
    writes = list(app.store.writes)
    refused("SETTINGS_BACKUP_INVALID", session, "restore", backup_id=backup, dry_run=False, force=True)
    assert app.store.writes == writes and len(files()) == 1
    assert s.run_settings(None, "backups")["backups"] == [{"backup_id": backup, "damaged": True}]


@pytest.mark.parametrize("backup_id, code", [
    ("20260101T000000000000-abcdef", "SETTINGS_BACKUP_NOT_FOUND"), ("../pending-preferences", "INVALID_ARGUMENT"),
    (None, "INVALID_ARGUMENT")])
def test_an_unknown_backup_is_refused(cad, backup_id, code):
    refused(code, cad[0], "restore", backup_id=backup_id, dry_run=False)


@pytest.mark.parametrize("arguments", [
    {"action": "erase"}, {"action": "set"}, {"action": "set", "values": {}}, {"action": "set", "values": {"backup": True}, "keys": ["backup"]},
    {"action": "get", "values": {"backup": True}}, {"action": "get", "scope": "other"},
    {"action": "restore", "scope": "server", "backup_id": "x"}])
def test_arguments_that_do_not_belong_to_the_action_are_refused(cad, arguments):
    refused("INVALID_ARGUMENT", cad[0], **arguments)
    assert cad[1].store.writes == []


# The tool

@pytest.fixture
async def tool(cad, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_STALL_SECONDS", raising=False)
    calls = []

    class Backend(FakeBackend):
        async def settings(self, action, **options):
            calls.append(action)
            assert app.engine.execution_lock.locked()
            try:
                return s.run_settings(cad[0], action, **options)
            except CadError as exc:
                return exc.result()
    app = ProApplication(Backend(), tmp_path / "work space", tool_profile="live")
    await app.initialize()
    yield app, calls, cad[1]
    await app.registry.drain()


async def test_the_tool_takes_the_cad_lock_only_for_solidworks(tool):
    app, calls, native = tool
    async with app.engine.execution_lock:
        for arguments in ({"action": "catalog"}, {"action": "backups"}, {"action": "get", "scope": "server"}):
            assert not (await app.call("pro_settings", arguments)).isError
    assert calls == []
    result = await app.call("pro_settings", {"action": "get", "keys": ["backup"]})
    assert result.structuredContent["values"] == {"backup": False} and calls == ["get"]
    preview = await app.call("pro_settings", {"action": "set", "values": {"undo_steps": 9}})
    assert preview.structuredContent["dry_run"] is True and native.store.writes == []
    done = await app.call("pro_settings", {"action": "set", "values": {"undo_steps": 9}, "dry_run": False})
    assert done.structuredContent["changes"][0]["to"] == 9 and done.structuredContent["backup_id"]
    wrong = await app.call("pro_settings", {"action": "get", "keys": ["bakup"]})
    assert wrong.isError and wrong.structuredContent["did_you_mean"][0] == "backup"


def test_the_tool_is_published_everywhere_and_takes_no_request_id():
    assert all(published("pro_settings", profile) for profile in ("full", "compact", "live"))
    spec = REGISTRY["pro_settings"]
    assert "request_id" not in spec.schema["properties"] and spec.annotations.idempotentHint is True


async def test_server_settings_are_read_without_solidworks(tool, tmp_path):
    app, calls, native = tool
    values = (await app.call("pro_settings", {"action": "get", "scope": "server"})).structuredContent["values"]
    assert values == {"tool_profile": "live", "workspace": str(app.store.root), "stall_seconds": 300.0,
                      "state_dir": str(preference_guard.state_path().parent),
                      "journal_path": str(app.registry.journal_path)}


async def test_a_server_change_only_writes_a_snippet_file(tool, tmp_path):
    app, calls, native = tool
    target = str(tmp_path / "yeni çalışma")
    change = {"action": "set", "scope": "server", "values": {"tool_profile": "compact", "workspace": target}}
    before = set(app.store.root.iterdir())
    preview = (await app.call("pro_settings", change)).structuredContent
    assert preview["dry_run"] is True and preview["changes"][0] == {
        "key": "tool_profile", "from": "live", "to": "compact", "risk": "low"}
    assert set(app.store.root.iterdir()) == before
    done = (await app.call("pro_settings", {**change, "dry_run": False})).structuredContent
    path = Path(done["path"])
    assert done["restart_required"] is True and path.name.startswith("client-snippets-") and path.suffix == ".md"
    assert set(app.store.root.iterdir()) == {*before, path} and not Path(target).exists() and calls == []
    text = path.read_text(encoding="utf-8")
    import sys
    for snippet in render_configurations(sys.executable, target, str(app.store.root), tool_profile="compact").values():
        assert snippet.strip() in text


async def test_a_stall_budget_reaches_every_snippet(tool):
    app, calls, native = tool
    done = (await app.call("pro_settings", {"action": "set", "scope": "server", "dry_run": False,
                                            "values": {"stall_seconds": 600}})).structuredContent
    text = Path(done["path"]).read_text(encoding="utf-8")
    assert text.count("SOLIDWORKS_MCP_PRO_STALL_SECONDS") == 3 and '"600"' in text
    import tomllib
    toml = tomllib.loads(text.split("```toml\n")[1].split("```")[0])
    assert toml["mcp_servers"]["solidworks-pro"]["env"]["SOLIDWORKS_MCP_PRO_STALL_SECONDS"] == "600"


@pytest.mark.parametrize("values", [
    {"tool_profile": "tiny"}, {"tool_profile": ["live"]}, {"stall_seconds": 29}, {"stall_seconds": 86401},
    {"stall_seconds": True}, {"stall_seconds": "600"}, {"workspace": "relative"}, {"workspace": 3},
    {"state_dir": "C:/x"}, {"tool_profil": "live"}])
def test_server_values_are_checked(values, tmp_path):
    current = {"tool_profile": "full", "workspace": str(tmp_path), "stall_seconds": 300.0}
    refused("INVALID_ARGUMENT", None, "set", scope="server", values=values, dry_run=False, server=current)
    assert list(tmp_path.iterdir()) == []


async def test_the_backend_runs_settings_on_the_worker_and_returns_coded_failures(cad):
    from concurrent.futures import Future

    class Worker:
        def submit(self, function):
            future = Future()
            try:
                future.set_result(function())
            except Exception as exc:
                future.set_exception(exc)
            return future
    backend = object.__new__(NativeBackend)
    backend.runtime = SimpleNamespace(_worker=Worker(), _session=cad[0])
    assert (await backend.settings("get", keys=["backup"]))["values"] == {"backup": False}
    failure = await backend.settings("get", keys=["bakup"])
    assert failure["ok"] is False and failure["code"] == "INVALID_ARGUMENT" and failure["did_you_mean"]
