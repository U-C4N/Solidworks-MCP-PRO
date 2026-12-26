"""SOLIDWORKS settings by name: catalogue, reading, verified changes, backups and restore.

Only the catalogue knows which settings exist. The number of a preference comes
from the installed type library at run time; the numbers of the labels are the
documented values stored here. Everything but reading and writing SOLIDWORKS
itself works without a session.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import get_close_matches
from functools import partial
import json
import math
import os
from pathlib import Path
import re
import sys
from uuid import uuid4

from ._bridge_common import same_file
from .client_snippets import render_configurations
from .native import binding, preference_guard
from .native.errors import CadError
from .native.session import reverted
from .profiles import PROFILES


ACTIONS = ("catalog", "get", "set", "restore", "backups")
SCOPES = ("system", "document", "server")
MAX_BACKUPS = 20
STALL_ENV = "SOLIDWORKS_MCP_PRO_STALL_SECONDS"
STALL_LIMITS = (30, 86400)
SERVER_RISKS = {"tool_profile": "low", "workspace": "medium", "stall_seconds": "low"}
_BACKUP_ID = re.compile(r"\d{8}T\d{12}-[0-9a-f]{6}")
_DOCUMENT_SUFFIXES = {"toggle": "Toggle", "integer": "Integer", "double": "Double", "string": "String"}


@dataclass(frozen=True)
class Setting:
    key: str
    member: str
    kind: str
    risk: str
    scope: str = "system"
    labels: dict[str, int] | None = None
    limits: tuple[float, float] | None = None
    # A file suffix, "folder" or "folders" (joined with ;).
    path: str | None = None
    # The preferences that make up its custom value, which is then the list [custom, *tolerances]:
    # coarse and fine overwrite them, and SOLIDWORKS takes custom only through them.
    tolerances: tuple[str, ...] = ()

    def label(self, value):
        """The label of a native value; a number without one stays a number."""
        value = value[0] if isinstance(value, list) else value
        return next((label for label, number in (self.labels or {}).items() if number == value), value)

    def same(self, left, right, *, rounded=False) -> bool:
        """Whether two native values are equal; rounded also accepts what SOLIDWORKS makes of a written one."""
        if self.path is not None and isinstance(left, str) and isinstance(right, str):
            return _paths(left) == _paths(right)
        if isinstance(left, list) and isinstance(right, list):
            # It rounds the tolerance of a document to steps that depend on the size of the model.
            same = (partial(math.isclose, rel_tol=.5) if rounded and self.scope == "document"
                    else partial(preference_guard.same, "double"))
            return left[0] == right[0] and all(map(same, left[1:], right[1:]))
        left, right = (value[0] if isinstance(value, list) else value for value in (left, right))
        return preference_guard.same(self.kind, left, right)

    def valid(self, value) -> bool:
        """Whether a backup can hold this native value."""
        if isinstance(value, list):
            return (len(value) == len(self.tolerances) + 1 > 1 and value[0] == self.labels["custom"]
                    and all(preference_guard.valid("double", tolerance) for tolerance in value[1:]))
        return preference_guard.valid(self.kind, value)

    def writable(self, value) -> bool:
        """SOLIDWORKS takes a custom quality only together with its tolerances."""
        return not self.tolerances or value != self.labels["custom"]

    def row(self) -> dict:
        row = {"key": self.key, "scope": self.scope, "type": self.kind, "risk": self.risk}
        if self.labels:
            row["values"] = list(self.labels)
        if self.limits:
            row["range"] = list(self.limits)
        if self.path:
            row["path"] = {"folder": "existing folder", "folders": "existing folders joined with ;"}.get(
                self.path, f"existing {self.path} file")
        return row


def _paths(value: str) -> list[str]:
    return [os.path.normcase(os.path.normpath(part)) for part in value.split(";") if part]


def _labels(*names: str, first: int = 1) -> dict[str, int]:
    return {name: number for number, name in enumerate(names, first)}


_QUALITY = _labels("coarse", "fine", "custom")
CATALOGUE = {item.key: item for item in (
    Setting("template_part", "swDefaultTemplatePart", "string", "medium", path=".prtdot"),
    Setting("template_assembly", "swDefaultTemplateAssembly", "string", "medium", path=".asmdot"),
    Setting("template_drawing", "swDefaultTemplateDrawing", "string", "medium", path=".drwdot"),
    Setting("always_default_templates", "swAlwaysUseDefaultTemplates", "toggle", "low"),
    Setting("template_folders", "swFileLocationsDocumentTemplates", "string", "medium", path="folders"),
    Setting("material_folders", "swFileLocationsMaterialDatabases", "string", "medium", path="folders"),
    Setting("default_save_folder", "swFileLocationsDefaultSave", "string", "low", path="folder"),
    Setting("autorecover", "swAutoSaveEnable", "toggle", "high"),
    Setting("autorecover_interval", "swAutoSaveInterval", "integer", "medium", limits=(0, 120)),
    Setting("autorecover_folder", "swAutoSaveDirectory", "string", "medium", path="folder"),
    Setting("backup", "swBackupEnable", "toggle", "medium"),
    Setting("backup_copies", "swBackupCopiesPerDocument", "integer", "low", limits=(1, 10)),
    Setting("save_reminder", "swSaveReminderEnable", "toggle", "low"),
    Setting("save_reminder_interval", "swSaveReminderInterval", "integer", "low", limits=(1, 60)),
    Setting("input_dimension_value", "swInputDimValOnCreate", "toggle", "low"),
    Setting("automatic_relations", "swSketchAutomaticRelations", "toggle", "medium"),
    Setting("snapping", "swSketchInference", "toggle", "medium"),
    Setting("fully_defined_sketches", "swFullyConstrainedSketchMode", "toggle", "high"),
    Setting("sketch_on_new_part", "swSketchCreateSketchOnNewPart", "toggle", "high"),
    Setting("rebuild_error_action", "swRebuildErrorAction", "integer", "medium",
            labels=_labels("stop", "continue", "prompt")),
    Setting("show_whats_wrong", "swShowErrorsEveryRebuild", "toggle", "low"),
    Setting("rebuild_on_load", "swPerformanceAssemRebuildOnLoad", "integer", "medium",
            labels=_labels("prompt", "always", "never", first=0)),
    Setting("resolve_lightweight", "swResolveLightweight", "integer", "medium",
            labels=_labels("prompt", "always", first=0)),
    Setting("load_references", "swLoadExternalReferences", "integer", "medium",
            labels=_labels("prompt", "all", "none", "changed_only", first=0)),
    Setting("load_lightweight", "swAutoLoadPartsLightweight", "toggle", "medium"),
    Setting("verify_on_rebuild", "swPerformanceVerifyOnRebuild", "toggle", "medium"),
    Setting("undo_steps", "swUndoStepsMaximum", "integer", "low", limits=(1, 500)),
    Setting("view_transition_s", "swViewAnimationSpeed", "double", "low", limits=(0, 3)),
    Setting("anti_aliasing", "swSystemOptionDisplayAntiAliasing", "integer", "low",
            labels=_labels("none", "edges", "full_scene")),
    Setting("english_feature_names", "swUseEnglishLanguageFeatureNames", "toggle", "medium"),
    Setting("stl_quality", "swSTLQuality", "integer", "low", labels=_QUALITY,
            tolerances=("swSTLDeviation", "swSTLAngleTolerance")),
    Setting("unit_system", "swUnitSystem", "integer", "medium", "document",
            _labels("CGS", "MKS", "IPS", "Custom", "MMGS")),
    Setting("length_unit", "swUnitsLinear", "integer", "medium", "document",
            {"mm": 0, "cm": 1, "m": 2, "in": 3, "ft": 4, "ft_in": 5, "um": 8, "mil": 9}),
    Setting("length_decimals", "swUnitsLinearDecimalPlaces", "integer", "low", "document", limits=(0, 8)),
    Setting("angle_unit", "swUnitsAngular", "integer", "medium", "document",
            _labels("deg", "deg_min", "deg_min_sec", "rad", first=0)),
    Setting("angle_decimals", "swUnitsAngularDecimalPlaces", "integer", "low", "document", limits=(0, 8)),
    Setting("mass_unit", "swUnitsMassPropMass", "integer", "medium", "document", _labels("mg", "g", "kg", "lb")),
    Setting("drafting_standard", "swDetailingDimensionStandard", "integer", "medium", "document",
            _labels("ANSI", "ISO", "DIN", "JIS", "BS", "GOST", "GB")),
    Setting("shaded_quality", "swImageQualityShaded", "integer", "low", "document", _QUALITY,
            tolerances=("swImageQualityShadedDeviation",)),
    Setting("show_planes", "swDisplayPlanes", "toggle", "low", "document"),
    Setting("show_axes", "swDisplayAxes", "toggle", "low", "document"),
    Setting("show_origins", "swDisplayOrigins", "toggle", "low", "document"),
)}
# Writing one of these can change others: a unit system brings its units, and a chosen length unit makes it Custom.
UNIT_KEYS = ("unit_system", "length_unit", "length_decimals", "angle_unit", "angle_decimals", "mass_unit")
# Writing the first setting also switches the second one on, which nobody asked for.
SWITCHED_BY = {"backup_copies": "backup"}
# Catalogue order, in which unit_system comes before the units it changes; what a setting switches on follows it.
_ORDER = {key: float(index) for index, key in enumerate(CATALOGUE)}
_ORDER.update({switched: _ORDER[key] + 0.5 for key, switched in SWITCHED_BY.items()})


def _invalid(message: str, **details) -> CadError:
    return CadError("INVALID_ARGUMENT", message, mutation_started=False, **details)


def _known(keys, scope: str | None = None) -> list[str]:
    """The keys without repetition; an unknown one, or one of another scope, is refused."""
    if not isinstance(keys, (list, tuple, dict)) or not keys:
        raise _invalid("Name at least one setting.")
    for key in keys:
        if not isinstance(key, str) or key not in CATALOGUE:
            raise _invalid(f"There is no setting named {str(key)[:128]!r}; action=catalog lists them.",
                           key=str(key)[:128], did_you_mean=get_close_matches(str(key)[:128], CATALOGUE, n=3))
        if scope is not None and CATALOGUE[key].scope != scope:
            raise _invalid(f"{key} is a {CATALOGUE[key].scope} setting; pass scope={CATALOGUE[key].scope}.", key=key)
    return list(dict.fromkeys(keys))


def _value(item: Setting, value):
    """The native value of a requested one, or a refusal that says what is allowed."""
    def refuse(expected):
        return _invalid(f"{item.key} must be {expected}.", key=item.key)

    if item.kind == "toggle":
        if type(value) is not bool:
            raise refuse("true or false")
        return value
    if item.labels:
        names = {label.casefold(): number for label, number in item.labels.items()}
        if isinstance(value, str) and value.casefold() in names:
            return names[value.casefold()]
        if type(value) is int and value in names.values():
            return value
        raise refuse("one of " + ", ".join(item.labels))
    if item.limits:
        low, high = item.limits
        whole = item.kind == "integer"
        if type(value) not in ((int,) if whole else (int, float)) or not low <= value <= high:
            raise refuse(f"{'a whole number' if whole else 'a number'} from {low} to {high}")
        return value if whole else float(value)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise refuse(item.row()["path"])
    for part in value.split(";") if item.path == "folders" else [value]:
        path = Path(part)
        try:
            found = path.is_absolute() and (path.is_dir() if item.path in {"folder", "folders"}
                                            else path.is_file() and path.suffix.casefold() == item.path)
        except OSError:
            found = False
        if not found:
            raise refuse("the absolute path of an " + item.row()["path"])
    return value


class _Target:
    """Reads and writes the settings of one scope on one application or document."""

    def __init__(self, app, scope: str, model=None):
        self.app, self.scope, self.model = app, scope, model
        self.numbers: dict[str, int | None] = {}
        if scope == "document":
            self.extension = binding.wrap(model.Extension, "IModelDocExtension")
            self.option = binding.constant("swDetailingNoOptionSpecified")

    def number(self, key: str) -> int | None:
        """The preference number, or None when this SOLIDWORKS has no such member."""
        if key not in self.numbers:
            try:
                self.numbers[key] = binding.constant(CATALOGUE[key].member)
            except CadError as exc:
                if exc.code != "NATIVE_CONSTANT_UNAVAILABLE":
                    raise
                self.numbers[key] = None
        return self.numbers[key]

    def _get(self, kind: str, number: int):
        if self.scope == "system":
            return preference_guard.read(self.app, kind, number)
        value = getattr(self.extension, "GetUserPreference" + _DOCUMENT_SUFFIXES[kind])(number, self.option)
        return bool(value) if kind == "toggle" else value

    def _put(self, kind: str, number: int, value):
        if self.scope == "system":
            return preference_guard.write(self.app, kind, number, value)
        return getattr(self.extension, "SetUserPreference" + _DOCUMENT_SUFFIXES[kind])(number, self.option, value)

    def read(self, key: str):
        item = CATALOGUE[key]
        value = self._get(item.kind, self.number(key))
        if item.tolerances and value == item.labels["custom"]:
            return [value, *(self._get("double", binding.constant(member)) for member in item.tolerances)]
        return value

    def write(self, key: str, value) -> None:
        """Write and read back; anything but the value itself is SETTING_NOT_RETAINED."""
        item, number = CATALOGUE[key], self.number(key)
        try:
            if isinstance(value, list):
                for member, tolerance in zip(item.tolerances, value[1:]):
                    self._put("double", binding.constant(member), tolerance)
                accepted = self._put(item.kind, number, value[0])
            else:
                accepted = self._put(item.kind, number, value)
            actual = self.read(key)
        except Exception as exc:
            raise CadError("SETTING_NOT_RETAINED", f"SOLIDWORKS failed to set {key}: {str(exc)[:300]}", key=key) from exc
        # A toggle setter reports nothing useful, so only its readback counts.
        if accepted is False and item.kind != "toggle" or not item.same(actual, value, rounded=True):
            raise _not_retained(item, value, actual)


def _not_retained(item: Setting, value, actual) -> CadError:
    advice = " A unit system has units of its own; pass unit_system=Custom to choose them."
    return CadError("SETTING_NOT_RETAINED",
                    f"SOLIDWORKS did not keep {item.key}: wanted {item.label(value)!r}, it is {item.label(actual)!r}."
                    + (advice if item.key in UNIT_KEYS else ""),
                    key=item.key, wanted=item.label(value), actual=item.label(actual))


def _identity(model) -> str:
    """The full path, or the window title of a document that was never saved."""
    return str(model.GetPathName() or "") or str(model.GetTitle())


def _document(app, document_path: str | None):
    """The active document, which must be the one that document_path names."""
    model = binding.wrap(app.ActiveDoc, "IModelDoc2")
    if model is None:
        raise CadError("NO_ACTIVE_DOCUMENT", "Document settings need an active document.", mutation_started=False)
    if document_path is not None:
        path = str(model.GetPathName() or "")
        if not (same_file(document_path, path) if path else document_path == str(model.GetTitle())):
            raise CadError("DOCUMENT_MISMATCH", "document_path is not the active document.", mutation_started=False,
                           document_path=str(document_path), active_document_path=_identity(model))
    return model


def _target(session, scope: str, document_path: str | None = None) -> _Target:
    app = session._ensure()
    return _Target(app, scope, _document(app, document_path) if scope == "document" else None)


def _authorize(session, model, allow_edit: bool) -> None:
    if not allow_edit and not session.rights(model)["editable"]:
        raise CadError("DOCUMENT_NOT_AUTHORIZED",
                       "This changes the settings of an existing document; pass allow_edit=true for it.",
                       mutation_started=False)
    if model.IsOpenedReadOnly() or model.IsOpenedViewOnly():
        raise CadError("DOCUMENT_READ_ONLY", "The active document is read-only or view-only.", mutation_started=False)
    if allow_edit:
        session.remember(model, editable=True)


def _refuse_pending(target: _Target, keys) -> None:
    if target.scope != "system":
        return
    entries = preference_guard.pending()
    if not entries:
        return
    revision = preference_guard.major_revision(target.app)
    waiting = {(entry["kind"], entry["id"]) for entry in entries if preference_guard.applies(entry, revision)}
    blocked = [key for key in keys if (CATALOGUE[key].kind, target.number(key)) in waiting]
    if blocked:
        raise CadError("SETTING_PENDING_RESTORE",
                       "A temporary value of " + ", ".join(blocked) + " still has to be restored after a crash.",
                       keys=blocked, mutation_started=False)


def _ordered(keys) -> list[str]:
    """The keys in the order in which they have to be written."""
    return sorted(keys, key=_ORDER.__getitem__)


# Backups

def backup_folder() -> Path:
    return preference_guard.state_path().parent / "settings-backups"


def _backup_files() -> list[Path]:
    """Backup files, newest first; the time is part of the name."""
    try:
        return sorted((path for path in backup_folder().iterdir()
                       if path.suffix == ".json" and _BACKUP_ID.fullmatch(path.stem)), reverse=True)
    except FileNotFoundError:
        return []


def _new_backup_id(now: datetime) -> str:
    """A name after that of every existing backup, also when the clock stands still or was set back."""
    newest = next((path.stem.split("-")[0] for path in _backup_files()), "")
    if f"{now:%Y%m%dT%H%M%S%f}" <= newest:
        now = datetime.strptime(newest, "%Y%m%dT%H%M%S%f") + timedelta(microseconds=1)
    return f"{now:%Y%m%dT%H%M%S%f}-{uuid4().hex[:6]}"


def _load_backup(path: Path) -> dict:
    """A backup whose every part is usable, else SETTINGS_BACKUP_INVALID."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        before, after = data["before"], data["after"]
        usable = (data["id"] == path.stem and data["scope"] in ("system", "document") and type(data["time"]) is str
                  and before and set(before) == set(after)
                  and all(CATALOGUE[key].scope == data["scope"]
                          and CATALOGUE[key].valid(values[key])
                          for values in (before, after) for key in values)
                  and (data["scope"] == "system" or type(data["document_path"]) is str and data["document_path"]))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        usable = False
    if not usable:
        raise CadError("SETTINGS_BACKUP_INVALID", f"The settings backup {path.stem} is damaged; nothing was changed.",
                       backup_id=path.stem, mutation_started=False)
    return data


def _list_backups(scope: str | None) -> dict:
    listed = []
    for path in _backup_files():
        try:
            data = _load_backup(path)
        except CadError:
            listed.append({"backup_id": path.stem, "damaged": True})
            continue
        if scope in (None, data["scope"]):
            row = {"backup_id": path.stem, "time": data["time"], "scope": data["scope"], "keys": list(data["before"])}
            listed.append({**row, "document_path": data["document_path"]} if data["scope"] == "document" else row)
    return {"ok": True, "backups": listed}


# Reading and changing SOLIDWORKS

def read_settings(session, keys) -> dict:
    """Current values by key, labels where the catalogue has them.

    Returns values, unsupported (keys this SOLIDWORKS does not know) and units.
    Document settings are those of the active document.
    """
    keys = _known(keys)
    targets = {scope: _target(session, scope) for scope in ("system", "document")
               if any(CATALOGUE[key].scope == scope for key in keys)}
    return _read(targets, keys)


def _read(targets: dict[str, _Target], keys: list[str]) -> dict:
    values, unsupported, units = {}, [], {}
    for key in keys:
        target = targets[CATALOGUE[key].scope]
        if target.number(key) is None:
            unsupported.append(key)
            continue
        values[key] = CATALOGUE[key].label(target.read(key))
        if key == "autorecover_interval":
            unit = _autorecover_unit(target.app)
            if unit:
                units[key] = unit
    return {"values": values, "unsupported": unsupported, "units": units}


def _autorecover_unit(app) -> str | None:
    try:
        mode = app.GetUserPreferenceIntegerValue(binding.constant("swAutoSaveIntervalMode"))
        return {binding.constant("swAutoSaveIntervalMode_Changes"): "changes",
                binding.constant("swAutoSaveIntervalMode_Minutes"): "minutes"}.get(mode)
    except CadError as exc:
        if exc.code != "NATIVE_CONSTANT_UNAVAILABLE":
            raise
        return None


def _change(key: str, old, new) -> dict:
    item = CATALOGUE[key]
    return {"key": key, "from": item.label(old), "to": item.label(new)}


def _put_back(target: _Target, before: dict) -> bool:
    """Write every differing value of before, then verify all of them."""
    for key in _ordered(before):
        try:
            if not CATALOGUE[key].same(target.read(key), before[key]):
                target.write(key, before[key])
        except Exception:
            continue  # The others are still restored; the check below finds this one.
    return all(CATALOGUE[key].same(target.read(key), value, rounded=True) for key, value in before.items())


def _apply(target: _Target, wanted: dict, watched: dict) -> dict:
    """Back up, write and verify wanted values; returns backup_id and side effects.

    watched holds the values before the call of every key that may change.
    """
    now = datetime.now(timezone.utc)
    try:
        backup_id = _new_backup_id(now)
    except (OSError, ValueError) as exc:
        raise CadError("SETTINGS_BACKUP_FAILED", f"The settings backups cannot be read: {exc}",
                       mutation_started=False) from exc
    path = backup_folder() / f"{backup_id}.json"
    backup = {"id": backup_id, "time": now.isoformat(), "scope": target.scope,
              "document_path": _identity(target.model) if target.scope == "document" else None,
              "revision": preference_guard.major_revision(target.app),
              "before": watched, "after": {**watched, **wanted}}
    try:
        preference_guard.write_json(path, backup)
    except OSError as exc:
        raise CadError("SETTINGS_BACKUP_FAILED", f"The settings backup cannot be written: {exc}",
                       mutation_started=False) from exc
    try:
        for key in _ordered(wanted):
            if not CATALOGUE[key].same(target.read(key), wanted[key]):
                target.write(key, wanted[key])
        after = {key: target.read(key) for key in watched}
        for key in _ordered(wanted):
            # A later write can have changed an earlier one.
            if not CATALOGUE[key].same(after[key], wanted[key], rounded=True):
                raise _not_retained(CATALOGUE[key], wanted[key], after[key])
    except Exception as exc:
        failure = reverted(exc, lambda: _put_back(target, watched))
        if failure.details["rollback"]["verified"]:
            path.unlink(missing_ok=True)
        else:
            failure.details["backup_id"] = backup_id
        raise failure from exc
    moved = [key for key in watched if not CATALOGUE[key].same(watched[key], after[key])]
    if not moved:  # SOLIDWORKS rounded the new tolerance to the present one, so there is nothing to undo.
        path.unlink(missing_ok=True)
        return {"verified": True}
    result = {"backup_id": backup_id, "verified": True}
    side_effects = [_change(key, watched[key], after[key]) for key in _ordered(moved) if key not in wanted]
    if side_effects:
        result["side_effects"] = side_effects
    try:
        # The backup now names exactly what changed, side effects included.
        preference_guard.write_json(path, {**backup, "before": {key: watched[key] for key in moved},
                                           "after": {key: after[key] for key in moved}})
        for old in _backup_files()[MAX_BACKUPS:]:
            old.unlink(missing_ok=True)
    except OSError as exc:
        result["warnings"] = [f"The settings backup could not be updated: {str(exc)[:300]}"]
    return result


def _watched(target: _Target, keys, current: dict) -> dict:
    """Values before a change: the keys themselves and what changes with them."""
    along = [*(UNIT_KEYS if set(UNIT_KEYS) & set(keys) else ()),
             *(SWITCHED_BY[key] for key in keys if key in SWITCHED_BY)]
    return {**{key: target.read(key) for key in along if target.number(key) is not None}, **current}


def _finish(session, target: _Target, wanted: dict, current: dict, result: dict, *, dry_run: bool, allow_edit: bool,
            keep: dict | None = None) -> dict:
    """Preview or apply wanted; keep names values that must survive side effects."""
    _refuse_pending(target, wanted)
    changing = [key for key in _ordered(wanted) if not CATALOGUE[key].same(current[key], wanted[key])]
    result = {"ok": True, "dry_run": dry_run, "scope": target.scope,
              "changes": [{**_change(key, current[key], wanted[key]), "risk": CATALOGUE[key].risk} for key in changing],
              "unchanged": [key for key in _ordered(wanted) if key not in changing], **result}
    if target.scope == "document":
        result["document_path"] = _identity(target.model)
        if dry_run:
            result["requires_allow_edit"] = not session.rights(target.model)["editable"]
    if not dry_run:
        if target.scope == "document":
            _authorize(session, target.model, allow_edit)
        if changing:
            watched = _watched(target, changing, current)
            switched = {key: watched[key] for key in SWITCHED_BY.values() if key in watched}
            result.update(_apply(target, {**switched, **(keep or {}), **wanted}, watched))
    if target.scope == "document":
        result["document_dirty"] = bool(target.model.GetSaveFlag())
    return result


def _set(session, scope: str, values, document_path, *, dry_run: bool, allow_edit: bool) -> dict:
    keys = _known(values, scope)
    wanted = {key: _value(CATALOGUE[key], values[key]) for key in keys}
    target = _target(session, scope, document_path)
    if scope == "document" and document_path is None:
        raise CadError("DOCUMENT_MISMATCH", "Pass document_path, the full path of the active document.",
                       mutation_started=False, active_document_path=_identity(target.model))
    unsupported = [key for key in keys if target.number(key) is None]
    if unsupported:
        raise CadError("SETTING_UNSUPPORTED", "This SOLIDWORKS version does not have: " + ", ".join(unsupported),
                       keys=unsupported, mutation_started=False)
    current = {key: target.read(key) for key in keys}
    for key in keys:
        if not CATALOGUE[key].writable(wanted[key]) and not CATALOGUE[key].same(current[key], wanted[key]):
            raise _invalid(f"SOLIDWORKS takes {key}=custom only with tolerances; choose coarse or fine.", key=key)
    return _finish(session, target, wanted, current, {}, dry_run=dry_run, allow_edit=allow_edit)


def _restore(session, scope: str | None, backup_id, document_path, *, dry_run: bool, allow_edit: bool,
             force: bool) -> dict:
    if not isinstance(backup_id, str) or not _BACKUP_ID.fullmatch(backup_id):
        raise _invalid("restore needs a backup_id; action=backups lists them.")
    path = backup_folder() / f"{backup_id}.json"
    if not path.is_file():
        raise CadError("SETTINGS_BACKUP_NOT_FOUND", f"There is no settings backup {backup_id}.", mutation_started=False)
    backup = _load_backup(path)
    if scope not in (None, backup["scope"]):
        raise _invalid(f"This is a backup of {backup['scope']} settings.")
    target = _target(session, backup["scope"], document_path)
    if backup["scope"] == "document":
        _document(target.app, backup["document_path"])
    before, wanted, current, skipped = backup["before"], {}, {}, []
    for key in _ordered(before):
        if target.number(key) is None:
            skipped.append({"key": key, "reason": "unsupported"})
            continue
        current[key] = target.read(key)
        same = CATALOGUE[key].same
        if same(current[key], before[key]):
            wanted[key] = before[key]
        elif not CATALOGUE[key].writable(before[key]):  # A backup of 0.9.0 holds no tolerances.
            skipped.append({"key": key, "reason": "tolerances unknown"})
        elif force or same(current[key], backup["after"][key], rounded=True):
            wanted[key] = before[key]
        else:
            skipped.append({"key": key, "reason": "changed since"})
    # Restoring unit_system must not overwrite a unit that the user chose since.
    keep = {key: value for key, value in current.items() if key not in wanted} if "unit_system" in wanted else {}
    return _finish(session, target, wanted, current, {"skipped": skipped, "restored_from": backup_id},
                   dry_run=dry_run, allow_edit=allow_edit, keep=keep)


# Settings of this server

def _server_value(key: str, value):
    if key == "tool_profile":
        if not isinstance(value, str) or value not in PROFILES:
            raise _invalid("tool_profile must be " + " or ".join(PROFILES) + ".", key=key)
    elif key == "stall_seconds":
        low, high = STALL_LIMITS
        if type(value) not in (int, float) or not low <= value <= high:
            raise _invalid(f"stall_seconds must be a number from {low} to {high}.", key=key)
    elif (not isinstance(value, str) or any(ord(character) < 32 or 0xD800 <= ord(character) <= 0xDFFF
                                            for character in value)
          or not Path(value).is_absolute() or Path(value).is_file()):
        raise _invalid("workspace must be the absolute path of a folder.", key=key)
    return value


def _snippets(values: dict, folder: Path, *, with_stall: bool) -> dict[str, str]:
    """The client snippets, with the stall budget where it is not the default."""
    contents = render_configurations(sys.executable, values["workspace"], str(folder),
                                     tool_profile=values["tool_profile"])
    if not with_stall:
        return contents
    seconds = f"{values['stall_seconds']:g}"
    for name, text in contents.items():
        if name.endswith(".toml"):
            # The environment table is the last one of the snippet.
            contents[name] = f'{text.rstrip()}\n{STALL_ENV} = "{seconds}"\n'
            continue
        data = json.loads(text)
        for server in data["mcpServers"].values():
            server["env"][STALL_ENV] = seconds
        contents[name] = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    return contents


def _set_server(server: dict, values, *, dry_run: bool) -> dict:
    if not isinstance(values, dict) or not values:
        raise _invalid("Name at least one setting.")
    for key in values:
        if key not in SERVER_RISKS:
            raise _invalid(f"{str(key)[:128]!r} cannot be set here; use " + ", ".join(SERVER_RISKS) + ".",
                           key=str(key)[:128], did_you_mean=get_close_matches(str(key)[:128], SERVER_RISKS, n=3))
    wanted = {key: _server_value(key, values[key]) for key in SERVER_RISKS if key in values}
    changing = [key for key in wanted if wanted[key] != server[key]]
    result = {"ok": True, "dry_run": dry_run, "scope": "server",
              "changes": [{"key": key, "from": server[key], "to": wanted[key], "risk": SERVER_RISKS[key]}
                          for key in changing],
              "unchanged": [key for key in wanted if key not in changing]}
    if dry_run:
        return result
    folder = Path(server["workspace"])
    contents = _snippets({**server, **wanted}, folder,
                         with_stall="stall_seconds" in wanted or bool(os.environ.get(STALL_ENV, "").strip()))
    parts = ["# SolidWorks MCP PRO client snippets",
             "Merge one of these into the configuration of your client yourself, then restart the client."]
    parts += [f"## {name}\n\n```{name.rsplit('.', 1)[1]}\n{text.strip()}\n```" for name, text in contents.items()]
    path = folder / f"client-snippets-{datetime.now():%Y%m%d-%H%M%S-%f}.md"
    try:
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write("\n\n".join(parts) + "\n")
    except OSError as exc:
        raise CadError("SNIPPET_NOT_WRITTEN", f"The snippet file cannot be written: {exc}",
                       mutation_started=False) from exc
    return {**result, "path": str(path), "restart_required": True}


# Entry point

def needs_solidworks(action: str, scope: str | None = None) -> bool:
    return action not in ("catalog", "backups") and scope != "server"


_OPTIONS = {"catalog": {"scope"}, "backups": {"scope"}, "get": {"scope", "keys", "document_path"},
            "set": {"scope", "values", "document_path", "allow_edit", "dry_run"},
            "restore": {"scope", "backup_id", "document_path", "allow_edit", "dry_run", "force"}}


def run_settings(session, action: str, *, scope: str | None = None, keys=None, values=None,
                 document_path: str | None = None, allow_edit: bool = False, dry_run: bool = True,
                 backup_id: str | None = None, force: bool = False, server: dict | None = None) -> dict:
    """Run one pro_settings action; a refusal or failure is a CadError.

    session may be None unless needs_solidworks(action, scope). server holds the
    current settings of this server for scope=server.
    """
    if action not in ACTIONS:
        raise _invalid("action must be one of " + ", ".join(ACTIONS) + ".")
    if scope is not None and scope not in SCOPES:
        raise _invalid("scope must be one of " + ", ".join(SCOPES) + ".")
    given = {"keys": keys is not None, "values": values is not None, "backup_id": backup_id is not None}
    extra = [name for name, present in given.items() if present and name not in _OPTIONS[action]]
    if extra:
        raise _invalid(f"action={action} does not take " + ", ".join(extra) + ".")
    if action == "catalog":
        rows = [item.row() for item in CATALOGUE.values()]
        rows += [{"key": "tool_profile", "scope": "server", "type": "string", "risk": "low", "values": list(PROFILES)},
                 {"key": "workspace", "scope": "server", "type": "string", "risk": "medium", "path": "absolute folder"},
                 {"key": "stall_seconds", "scope": "server", "type": "double", "risk": "low",
                  "range": list(STALL_LIMITS)}]
        return {"ok": True, "settings": [row for row in rows if scope in (None, row["scope"])]}
    if action == "backups":
        return _list_backups(scope)
    if scope == "server":
        if action == "restore":
            raise _invalid("Server settings have no backup; nothing but a snippet file is ever written.")
        if server is None:
            raise _invalid("Server settings are available only through the running server.")
        if action == "set":
            return _set_server(server, values, dry_run=dry_run)
        unknown = [key for key in keys or () if key not in server]
        if unknown:
            raise _invalid(f"There is no server setting named {str(unknown[0])[:128]!r}.", key=str(unknown[0])[:128],
                           did_you_mean=get_close_matches(str(unknown[0])[:128], server, n=3))
        return {"ok": True, "scope": "server", "values": {key: server[key] for key in keys or server}}
    if action == "restore":
        return _restore(session, scope, backup_id, document_path, dry_run=dry_run, allow_edit=allow_edit, force=force)
    scope = scope or "system"
    if action == "set":
        return _set(session, scope, values, document_path, dry_run=dry_run, allow_edit=allow_edit)
    wanted = _known(keys, scope) if keys is not None else [key for key, item in CATALOGUE.items() if item.scope == scope]
    target = _target(session, scope, document_path)
    result = {"ok": True, "scope": scope, **_read({scope: target}, wanted)}
    return {**result, "document_path": _identity(target.model)} if scope == "document" else result
