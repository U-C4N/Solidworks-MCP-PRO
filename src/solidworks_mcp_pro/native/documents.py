"""Independent native document, export, drawing and viewport operations."""
from __future__ import annotations

from contextlib import nullcontext
import hashlib
import math
import os
from pathlib import Path
from uuid import uuid4

from . import binding, message_filter, preference_guard, ENGINE_ID
from .errors import CadError
from .session import DISCONNECT_CODES, UNMEASURABLE_CODES, feature_walk, reverted, same_object

_SAVE_AS_SILENT, _SAVE_AS_COPY = 1, 2  # swSaveAsOptions_Silent, swSaveAsOptions_Copy
_PROPERTY_TEXT, _PROPERTY_REPLACE = 30, 2  # swCustomInfoText, swCustomPropertyReplaceValue
_PROPERTY_MISSING = 1  # swCustomInfoGetResult_NotPresent
MAX_PROPERTIES = 64
ISOMETRIC_VIEW_ID = 7  # swIsometricView
SMALL_VIEW_PX = 512
# Changed for one STL or 3MF export; in the order in which they are restored.
_STL_PREFERENCES = (
    ("toggle", "swSTLBinaryFormat"), ("toggle", "swSTLDontTranslateToPositive"), ("integer", "swExportStlUnits"),
    ("toggle", "swSTLComponentsIntoOneFile"), ("toggle", "swSTLCheckForInterference"), ("toggle", "swSTLPreview"),
    ("toggle", "swSTLShowInfoOnSave"), ("double", "swSTLDeviation"), ("double", "swSTLAngleTolerance"),
    ("integer", "swSTLQuality"))


def _file(path, suffix=None, *, exists=False):
    if not isinstance(path, str) or not path or "\x00" in path:
        raise CadError("INVALID_PATH", "A nonempty local file path is required.")
    target = Path(path).expanduser()
    if suffix and not target.suffix:
        target = target.with_suffix(suffix)
    if str(target).startswith(("\\\\", "//")) or target.is_symlink():
        raise CadError("INVALID_PATH", "Use a regular local file, not a network path or symbolic link.")
    target = target.resolve()
    if exists and not target.is_file():
        raise CadError("FILE_NOT_FOUND", f"The requested file does not exist: {target}")
    if not exists:
        target.parent.mkdir(parents=True, exist_ok=True)
    return target


def _evidence(path):
    if not path.is_file() or path.is_symlink() or not path.stat().st_size:
        raise CadError("NATIVE_FILE_OUTPUT_MISSING", f"Native output was not written: {path}")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest}


def _row(session, model):
    rights = session.rights(model)
    return {"title": str(model.GetTitle()), "path": str(model.GetPathName()), "type": int(model.GetType()),
            "dirty": bool(model.GetSaveFlag()), "editable": rights["editable"], "opened_by_session": rights["opened"]}


def _identity_evidence(model):
    """Read diagnostic identity without letting a stale proxy mask the cause."""
    if model is None:
        return {"available": False}
    evidence = {"available": True}
    for key, method in (("title", "GetTitle"), ("path", "GetPathName"), ("type", "GetType")):
        try:
            evidence[key] = getattr(model, method)()
        except Exception as exc:
            evidence[key+"_error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
    return evidence


def _target_title(session):
    """(title, lost) of the session target; lost means its native document is gone."""
    model = session._model
    if model is None:
        return None, False
    title, error = None, None
    try:
        title = str(model.GetTitle())
    except Exception as exc:
        if getattr(exc, "hresult", None) in DISCONNECT_CODES:
            return None, True
        error = exc
    try:
        documents = session._open_documents()
    except Exception:
        # A busy application says nothing about the document.
        if error is not None:
            raise error from None
        return title, False
    try:
        present = any(same_object(document, model) for document in documents)
    except Exception:
        present = error is None
    if present and error is not None:
        raise error
    return (title, False) if present else (None, True)


def _process_id(app):
    try:
        return int(app.GetProcessID())
    except Exception:
        return None


def get_status(session):
    session._reattach_if_gone()
    warnings = [f"{label}: {text}" for label, text in (
        ("A preference changed by an earlier session was not restored", session.preference_restore_error),
        ("The COM message filter was not installed", message_filter.last_install_error)) if text]
    notices = {"warnings": warnings} if warnings else {}
    if session._sw is None:
        return {"ok": True, "connected": False, "native_engine": ENGINE_ID, "active_document": None,
                "current_part": None, "process_id": None,
                "note": "No running SOLIDWORKS connection; CAD is never launched by a status query.", **notices}
    current, lost = _target_title(session)
    if lost:
        session.drop_target()
        notices["target_lost"] = True
    active = binding.wrap(session._sw.ActiveDoc, "IModelDoc2")
    return {"ok": True, "connected": True, "native_engine": ENGINE_ID,
            "revision": str(session._sw.RevisionNumber()),
            "active_document": _row(session, active) if active is not None else None,
            "current_part": current, "process_id": _process_id(session._sw),
            "thread_id": session._owner, **notices}


def list_documents(session):
    if session.attach() is None:
        return {"ok": True, "documents": [], "count": 0, "connected": False}
    values = [_row(session, document) for document in session._open_documents()]
    return {"ok": True, "documents": values, "count": len(values)}


def _new(session, kind):
    app = session._ensure()
    preference = {1: "swDefaultTemplatePart", 2: "swDefaultTemplateAssembly", 3: "swDefaultTemplateDrawing"}[kind]
    template = str(app.GetUserPreferenceStringValue(binding.constant(preference)))
    if not template or not Path(template).is_file():
        raise CadError("DEFAULT_TEMPLATE_MISSING", f"Configure the native default {preference} template first.")
    paper = binding.constant("swDwgPaperA4size") if kind == 3 else 0
    previous_command = session._command_in_progress(True)
    try:
        model = binding.wrap(app.NewDocument(template, paper, 0.297 if kind == 3 else 0.0,
                                            0.21 if kind == 3 else 0.0), "IModelDoc2")
        if model is None or int(model.GetType()) != kind:
            raise CadError("DOCUMENT_CREATE_FAILED", "The native default template did not produce the requested document type.")
        if not same_object(binding.wrap(app.ActiveDoc, "IModelDoc2"), model):
            raise CadError("DOCUMENT_CREATE_UNVERIFIED", "The newly created document is not active.", outcome_may_be_indeterminate=True)
        session._model = model
        session.remember(model, editable=True, opened=True, created=True)
        session._topology_cache = {}
        return {"ok": True, "title": str(model.GetTitle()), "type": kind, "created": True, "saved": False,
                "template": template, "units": {"length": "mm", "angle": "degrees", "mass": "kg"}}
    finally:
        if previous_command is not None:
            session._command_in_progress(previous_command)


def new_part(session):
    return _new(session, 1)


def new_assembly(session):
    return _new(session, 2)


def _activate(app, model):
    """Make an open document the active one and read that back."""
    returned = app.ActivateDoc3(str(model.GetTitle()), False, 1, 0)
    active = binding.wrap(returned[0] if isinstance(returned, (tuple, list)) else returned, "IModelDoc2")
    if (active is None or not same_object(active, model)
            or not same_object(binding.wrap(app.ActiveDoc, "IModelDoc2"), active)):
        raise CadError("DOCUMENT_ACTIVATION_FAILED", "Native activation did not select the exact requested document.")
    return active


def activate_document(session, title, allow_edit=False):
    if not isinstance(title, str) or not title or type(allow_edit) is not bool:
        raise CadError("INVALID_ARGUMENT", "Use an exact document title and boolean allow_edit.")
    app = session._ensure()
    candidates = [model for model in session._open_documents() if str(model.GetTitle()) == title]
    if len(candidates) != 1:
        raise CadError("DOCUMENT_NOT_UNIQUE", f"Found {len(candidates)} open documents with that exact title.")
    model = _activate(app, candidates[0])
    session._model = model
    session.remember(model, editable=allow_edit)
    session._topology_cache = {}
    return {"ok": True, "document": _row(session, model), "title": title}


def _open(session, path, kind, allow_large, allow_edit):
    if type(allow_large) is not bool or type(allow_edit) is not bool:
        raise CadError("INVALID_ARGUMENT", "allow_large and allow_edit must be booleans.")
    target = _file(path, exists=True)
    if target.stat().st_size > 30 * 1024 * 1024 and not allow_large:
        raise CadError("LARGE_FILE_OPT_IN_REQUIRED", "Files over 30 MiB require allow_large=true.")
    app = session._ensure()
    # A part that only an assembly holds has no window; opening it gives it one that this session may close.
    previous = [document for document in session._open_documents() if document.Visible]
    native = target.suffix.lower() in {".sldprt", ".sldasm"}
    if native:
        if target.suffix.lower() != {1: ".sldprt", 2: ".sldasm"}[kind]:
            raise CadError("DOCUMENT_TYPE_MISMATCH", "Use the matching part or assembly tool for this file.")
        response = app.OpenDoc6(str(target), kind, 1, "", 0, 0)
    else:
        if kind != 1 or target.suffix.lower() not in {".step", ".stp", ".iges", ".igs", ".x_t", ".x_b", ".sat", ".3mf"}:
            raise CadError("IMPORT_FORMAT_UNSUPPORTED", "This part import format is not supported.")
        import_data = app.GetImportFileData(str(target))
        response = app.LoadFile4(str(target), "", import_data, 0)
    raw = response[0] if isinstance(response, (tuple, list)) else response
    model = binding.wrap(raw, "IModelDoc2")
    if model is None or (isinstance(response, (tuple, list)) and len(response) > 1 and response[1]):
        raise CadError("DOCUMENT_OPEN_FAILED", "The native open/import API did not report a usable document.")
    newly_opened = not any(same_object(model, document) for document in previous)
    if int(model.GetType()) != kind:
        if newly_opened:
            session.close_document(model)
        raise CadError("DOCUMENT_TYPE_MISMATCH", "The opened/imported document has the wrong native type.")
    if native and Path(model.GetPathName()).resolve() != target:
        raise CadError("DOCUMENT_PATH_MISMATCH", "Native open returned a different document.")
    if not same_object(binding.wrap(app.ActiveDoc, "IModelDoc2"), model):
        # SOLIDWORKS returns a document that is already loaded but leaves the other one active.
        _activate(app, model)
    session._model = model
    session.remember(model, editable=allow_edit or not native, opened=newly_opened,
                     created=newly_opened and not native)
    session._topology_cache = {}
    result = {"ok": True, "title": str(model.GetTitle()), "document": _row(session, model),
              "imported": not native, "source_path": str(target)}
    if not native:
        try:
            result.update(session.get_mass_properties())
        except Exception as exc:
            if getattr(exc, "code", None) not in UNMEASURABLE_CODES:
                raise
            result["measurement_warning"] = str(exc)
    return result


def open_part(session, path, allow_large=False, allow_edit=False):
    return _open(session, path, 1, allow_large, allow_edit)


def open_assembly(session, path, allow_large=False, allow_edit=False):
    return _open(session, path, 2, allow_large, allow_edit)


def _save_native(model, target, *, require_identity=True, options=_SAVE_AS_SILENT, evidence=True):
    returned = model.SaveAs3(str(target), 0, options)
    if type(returned) not in (int, bool):
        raise CadError("NATIVE_SAVE_RESULT_INVALID", "The native save API did not return its required error code.")
    if isinstance(returned, bool) and not returned:
        raise CadError("NATIVE_SAVE_FAILED", "The native save API returned false.")
    if type(returned) is int and returned != 0:
        raise CadError("NATIVE_SAVE_FAILED", "The native save API reported an error.", native_code=returned)
    written = _evidence(target) if evidence else {}
    if require_identity and (Path(model.GetPathName()).resolve() != target or bool(model.GetSaveFlag())):
        raise CadError("NATIVE_SAVE_UNVERIFIED", "Saved document identity or clean-state readback did not match.")
    return {"ok": True, "saved": True, **written}


def _require_rights_to_overwrite_own_file(session, model, target):
    """Re-saving a document over its own file needs edit rights; a copy elsewhere does not."""
    existing = str(model.GetPathName())
    if not existing:
        return
    if os.path.normcase(str(target)) == os.path.normcase(str(Path(existing).resolve())):
        if not session.rights(model)["editable"]:
            raise CadError("DOCUMENT_NOT_AUTHORIZED",
                           "Overwriting this document's own file requires allow_edit=true when it is opened or activated.")


def _save_as(session, model, target):
    """Save to target; without edit rights only as a copy that leaves the open document alone."""
    _require_rights_to_overwrite_own_file(session, model, target)
    if session.rights(model)["editable"]:
        return {**_save_native(model, target), "saved_as_copy": False, "document_path": str(model.GetPathName())}
    before = str(model.GetPathName())
    result = _save_native(model, target, require_identity=False, options=_SAVE_AS_SILENT | _SAVE_AS_COPY)
    if str(model.GetPathName()) != before:
        raise CadError("NATIVE_SAVE_UNVERIFIED", "Saving a copy unexpectedly moved the open document to the new file.",
                       original_path=before, current_path=str(model.GetPathName()), outcome_may_be_indeterminate=True)
    return {**result, "saved_as_copy": True, "document_path": before}


def save_part(session, path):
    target = _file(path, ".sldprt")
    if target.suffix.lower() != ".sldprt":
        raise CadError("DOCUMENT_TYPE_MISMATCH", "Save a native part with the .sldprt extension.")
    return _save_as(session, session._require_part(), target)


def save_assembly(session, path):
    model = session._require_model()
    if int(model.GetType()) != 2:
        raise CadError("ASSEMBLY_REQUIRED", "Saving an assembly requires an assembly target.")
    target = _file(path, ".sldasm")
    if target.suffix.lower() != ".sldasm":
        raise CadError("DOCUMENT_TYPE_MISMATCH", "Save a native assembly with the .sldasm extension.")
    return _save_as(session, model, target)


def close_part(session, save=False, discard_changes=False):
    if type(save) is not bool or type(discard_changes) is not bool:
        raise CadError("INVALID_ARGUMENT", "save and discard_changes must be boolean.")
    if save and discard_changes:
        raise CadError("INVALID_ARGUMENT", "Pass save=true or discard_changes=true, not both.")
    model = session._require_model()
    rights = session.rights(model)
    if not rights["opened"] and not rights["editable"]:
        raise CadError("DOCUMENT_NOT_AUTHORIZED", "This session did not open or adopt the target document.")
    if save:
        if not rights["editable"]:
            raise CadError("DOCUMENT_NOT_AUTHORIZED",
                           "Saving on close requires edit rights; open or activate the document with allow_edit=true.")
        if bool(model.IsOpenedReadOnly()) or bool(model.IsOpenedViewOnly()):
            raise CadError("DOCUMENT_READ_ONLY", "The document is open read-only or view-only and cannot be saved in place.")
        existing = str(model.GetPathName())
        if not existing:
            raise CadError("SAVE_PATH_REQUIRED", "Use save_part/save_assembly with an explicit new path first.")
    dirty = not save and bool(model.GetSaveFlag())
    own, unsaved = dirty and not rights["created"], session.unsaved_parts(model)
    if (own or unsaved) and not discard_changes:
        # Everything at once: discard_changes=true drops the changes of all of them.
        problems = [f"{str(model.GetTitle())!r} has unsaved changes that may be the user's; "
                    "close it with save=true or discard_changes=true."] if own else []
        if unsaved:
            has, it = ("has", "it") if len(unsaved) == 1 else ("have", "them")
            problems.append(f"{', '.join(unsaved)} would close with this document and {has} unsaved changes that may "
                            f"be the user's; save {it} first or close with discard_changes=true.")
        raise CadError("UNSAVED_CHANGES_PRESENT", " ".join(problems), mutation_started=False,
                       **({"documents": unsaved} if unsaved else {}))
    if save:
        _save_native(model, Path(existing).resolve())
    closed = session.close_document(model, allow_referenced_hidden=True)
    session._model = None
    session._topology_cache = {}
    # An assembly or drawing that still uses the document keeps its data, unsaved changes included.
    retained = closed["model_data_retained"]
    result = {"ok": True, **closed, "saved": save, "still_referenced": retained,
              "discarded_unsaved_changes": dirty and not retained or bool(unsaved)}
    return {**result, "discarded_documents": unsaved} if unsaved else result


def property_manager(model, configuration=""):
    """The custom properties of the file, or of one configuration."""
    extension = binding.wrap(model.Extension, "IModelDocExtension")
    return binding.wrap(extension.CustomPropertyManager(configuration), "ICustomPropertyManager")


def read_property(manager, name, cached=False):
    """(text, evaluated text) of one custom property, or None when it does not exist."""
    status, value, resolved, *_ = manager.Get6(name, cached)
    return None if int(status) == _PROPERTY_MISSING else (str(value), str(resolved))


def _property_name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 255 or any(ord(c) < 32 for c in value):
        raise CadError("INVALID_ARGUMENT", "Property names are nonempty text of at most 255 characters.")
    return value


def _property_text(value):
    if type(value) is bool:
        return "Yes" if value else "No"
    if type(value) in (int, float) and math.isfinite(value):
        return format(value, ".15g") if type(value) is float else str(value)
    if isinstance(value, str) and len(value) <= 4096 and "\x00" not in value:
        return value
    raise CadError("INVALID_ARGUMENT", "Property values are text of at most 4096 characters, finite numbers or booleans.")


def custom_properties(session, action="get", configuration="", properties=None, names=None):
    if action not in {"get", "set", "delete"} or not isinstance(configuration, str):
        raise CadError("INVALID_ARGUMENT", "action must be get, set or delete, and configuration a name or empty.")
    if (action == "set") != (properties is not None) or (action == "delete") != (names is not None):
        raise CadError("INVALID_ARGUMENT", "set needs properties, delete needs names, and get takes neither.")
    if action == "set":
        if not isinstance(properties, dict):
            raise CadError("INVALID_ARGUMENT", "properties must be an object of name and value.")
        wanted = [(_property_name(name), _property_text(value)) for name, value in properties.items()]
    elif action == "delete":
        if not isinstance(names, (list, tuple)):
            raise CadError("INVALID_ARGUMENT", "names must be a list of property names.")
        wanted = [(_property_name(name), None) for name in names]
    if action != "get" and (not 1 <= len(wanted) <= MAX_PROPERTIES
                            or len({name.casefold() for name, _ in wanted}) != len(wanted)):
        raise CadError("INVALID_ARGUMENT", f"Give 1 to {MAX_PROPERTIES} different property names; case does not count.")
    model = session._require_model() if action == "get" else session._require_editable()
    cached = False
    if configuration:
        known = [str(name) for name in model.GetConfigurationNames() or ()]
        if configuration not in known:
            raise CadError("CONFIGURATION_NOT_FOUND", f"No configuration is named {configuration!r}.",
                           available=known[:50])
        # Evaluating an inactive configuration could make SOLIDWORKS switch to it.
        cached = configuration != str(binding.wrap(model.GetActiveConfiguration(), "IConfiguration").Name)
    manager = property_manager(model, configuration)

    def read(name):
        return read_property(manager, name, cached)

    def present():
        return [str(name) for name in manager.GetNames() or ()]

    if action == "get":
        rows = []
        for name in present():
            value, resolved = read(name) or ("", "")
            rows.append({"name": name, "value": value, "resolved": resolved})
        return {"ok": True, "configuration": configuration, "count": len(rows), "properties": rows}
    existing = {name.casefold(): name for name in present()}
    missing = [name for name, _ in wanted if name.casefold() not in existing]
    if action == "delete" and missing:
        raise CadError("PROPERTY_NOT_FOUND", "Nothing was deleted, because some properties do not exist.",
                       missing=missing, mutation_started=False)
    wanted = [(existing.get(name.casefold(), name), value) for name, value in wanted]
    before = {name: (int(manager.GetType2(name)), read(name)[0]) if name.casefold() in existing else None
              for name, _ in wanted}

    def restore():
        for name, old in before.items():
            if old is not None:
                manager.Add3(name, *old, _PROPERTY_REPLACE)
            elif read(name) is not None:
                manager.Delete2(name)
        return all((read(name) or (None,))[0] == (old[1] if old else None) for name, old in before.items())

    try:
        for name, value in wanted:
            if action == "delete":
                code = int(manager.Delete2(name))
                if code or read(name) is not None:
                    raise CadError("PROPERTY_DELETE_FAILED", f"SOLIDWORKS kept the property {name!r}.", native_code=code)
                continue
            code = int(manager.Add3(name, _PROPERTY_TEXT, value, _PROPERTY_REPLACE))
            actual = (read(name) or (None,))[0]
            if code or actual != value:
                raise CadError("PROPERTY_NOT_RETAINED", f"SOLIDWORKS did not keep the value of {name!r}.",
                               native_code=code, expected=value, actual=actual)
    except Exception as exc:
        raise reverted(exc, restore) from exc
    previous = {name: old[1] if old else None for name, old in before.items()}
    if action == "delete":
        return {"ok": True, "configuration": configuration, "saved": False,
                "deleted": [{"name": name, "previous": previous[name]} for name, _ in wanted]}
    return {"ok": True, "configuration": configuration, "saved": False,
            "changed": [{"name": name, "value": value, "previous": previous[name]} for name, value in wanted]}


def rebuild(session, top_only=False):
    if type(top_only) is not bool:
        raise CadError("INVALID_ARGUMENT", "top_only must be boolean.")
    model = session._require_editable()
    session._topology_cache = {}
    result = bool(model.ForceRebuild3(top_only))
    broken = []
    for feature in feature_walk(model):
        code, warning = feature.GetErrorCode2()
        if code and not warning:
            broken.append({"name": str(feature.Name), "native_code": int(code)})
    # Reported, never undone: the server turns a broken model into CAD_POSTCONDITION_FAILED.
    return {"ok": True, "rebuild_ok": result, "broken_features": broken}


def _stl_files(folder):
    """State of every STL file in folder, to tell rewritten files from untouched ones."""
    return {path: (path.stat().st_mtime_ns, path.stat().st_size) for path in folder.glob("*.stl")}


def export(session, path, file_format=None, quality="fine", deviation_mm=None, angle_deg=None, per_component=False):
    model = session._require_model()
    aliases = {"step": ".step", "stl": ".stl", "iges": ".igs", "parasolid": ".x_t", "3mf": ".3mf"}
    if file_format is not None and (not isinstance(file_format, str) or file_format.lower() not in aliases):
        raise CadError("EXPORT_FORMAT_UNSUPPORTED", "file_format must name STEP, STL, IGES, Parasolid or 3MF.")
    suffix = aliases.get(str(file_format).lower()) if file_format else None
    target = _file(path, suffix)
    if target.suffix.lower() not in {".step", ".stp", ".stl", ".iges", ".igs", ".x_t", ".x_b", ".3mf"}:
        raise CadError("EXPORT_FORMAT_UNSUPPORTED", "Use STEP, STL, IGES, Parasolid or 3MF output.")
    if quality not in {"coarse", "fine"} or type(per_component) is not bool:
        raise CadError("INVALID_ARGUMENT", "quality must be coarse/fine and per_component must be boolean.")
    if suffix is not None:
        equivalent = {".step": {".step", ".stp"}, ".igs": {".igs", ".iges"},
                      ".x_t": {".x_t", ".x_b"}}.get(suffix, {suffix})
        if target.suffix.lower() not in equivalent:
            raise CadError("EXPORT_FORMAT_MISMATCH", "The output extension conflicts with the requested file_format.")
    if per_component and target.suffix.lower() != ".stl":
        raise CadError("COMPONENT_EXPORT_FORMAT_UNSUPPORTED", "Separate component files require STL output.")
    if deviation_mm is not None and (type(deviation_mm) not in (int, float) or not math.isfinite(deviation_mm) or deviation_mm <= 0):
        raise CadError("INVALID_ARGUMENT", "Custom tessellation deviation must be positive finite mm.")
    if angle_deg is not None and (type(angle_deg) not in (int, float) or not math.isfinite(angle_deg) or not 0 < angle_deg < 180):
        raise CadError("INVALID_ARGUMENT", "Custom tessellation angle must be between 0 and 180 degrees.")
    app = session._ensure()
    previous_files = _stl_files(target.parent) if per_component else {}
    original_path = str(model.GetPathName())
    # Preset quality and tolerance setters can change one another, so the whole
    # group is captured, recorded and restored, tolerances before quality.
    settings = [(kind, binding.constant(name), name) for kind, name in _STL_PREFERENCES] \
        if target.suffix.lower() in {".stl", ".3mf"} else []
    keys = {name: (kind, key) for kind, key, name in settings}

    def preference(name, value):
        kind, key = keys[name]
        if preference_guard.read(app, kind, key) != value:
            preference_guard.write(app, kind, key, value)
        if preference_guard.read(app, kind, key) != value:
            raise CadError("EXPORT_PREFERENCE_REJECTED", f"Native export preference {name} was not retained.")
    try:
        with preference_guard.temporary(app, settings) if settings else nullcontext() as previous:
            if settings:
                preference("swSTLBinaryFormat", True)
                preference("swSTLDontTranslateToPositive", True)
                preference("swExportStlUnits", binding.constant("swMM"))
                custom = deviation_mm is not None or angle_deg is not None
                preference("swSTLQuality", binding.constant(
                    "swSTLQuality_Custom" if custom else "swSTLQuality_Fine" if quality == "fine" else "swSTLQuality_Coarse"))
                preference("swSTLComponentsIntoOneFile", not per_component)
                if custom:
                    preference("swSTLDeviation", deviation_mm / 1000 if deviation_mm is not None
                               else previous[keys["swSTLDeviation"]])
                    preference("swSTLAngleTolerance", math.radians(angle_deg) if angle_deg is not None
                               else previous[keys["swSTLAngleTolerance"]])
                    preference("swSTLQuality", binding.constant("swSTLQuality_Custom"))
            # SOLIDWORKS names the component files itself and may write none at target.
            result = _save_native(model, target, require_identity=False, evidence=not per_component)
            files = [target] if not per_component else sorted(
                file for file, state in _stl_files(target.parent).items() if previous_files.get(file) != state)
            if not files:
                raise CadError("NATIVE_FILE_OUTPUT_MISSING", "Component export wrote no STL file.")
            if str(model.GetPathName()) != original_path:
                raise CadError("EXPORT_SOURCE_IDENTITY_CHANGED", "Native export unexpectedly changed the source document path.",
                               original_path=original_path, current_path=str(model.GetPathName()),
                               outcome_may_be_indeterminate=True)
            result.update(files=[_evidence(file) for file in files], saved_model=False,
                          frame="active_model", source_path_unchanged=True)
    except preference_guard.PreferenceRestoreError as exc:
        raise CadError("EXPORT_SETTINGS_RESTORE_FAILED", str(exc),
                       failure=str(exc.failure) if exc.failure else None, outcome_may_be_indeterminate=True) from exc
    return result


def _save_view(model, target, width, height) -> list[int]:
    """Write the current view to target through a temporary bitmap; returns the size in pixels."""
    from PIL import Image
    bitmap = target.parent / (uuid4().hex + ".bmp")
    try:
        if not model.SaveBMP(str(bitmap), width, height):
            raise CadError("SCREENSHOT_CAPTURE_FAILED", "Native viewport capture was refused.")
        with Image.open(bitmap) as image:
            image.load()
            image.convert("RGB").save(target)
            return list(image.size)
    finally:
        if bitmap.is_file():
            bitmap.unlink()


def refresh_view(model, *, frame=False):
    """Redraw the model; frame also turns the camera to an isometric view of all of it."""
    if frame:
        model.ShowNamedView2("", ISOMETRIC_VIEW_ID)
        model.ViewZoomtofit2()
    model.GraphicsRedraw2()


def small_view(model, path, width=SMALL_VIEW_PX) -> dict:
    """Save the current view as a small PNG with the proportions of its window; the camera stays."""
    target = _file(path, ".png")
    view = binding.wrap(model.ActiveView, "IModelView")
    across, down = (int(view.FrameWidth), int(view.FrameHeight)) if view is not None else (0, 0)
    if across <= 0 or down <= 0:
        raise CadError("SCREENSHOT_CAPTURE_FAILED", "The model has no visible window to capture.")
    size = _save_view(model, target, width, max(1, round(width * down / across)))
    return {"path": str(target), "size_px": size}


def screenshot(session, path, view="iso", zoom_mm=None, show_planes=False, from_dir=None):
    from ..camera_bridge import _state, _restore, view_rotation, STANDARD_VIEWS, _math_object
    model, app = session._require_model(), session._ensure()
    target = _file(path, ".png")
    if target.suffix.lower() not in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp"}:
        raise CadError("IMAGE_FORMAT_UNSUPPORTED", "Use PNG, JPG, TIFF or BMP output.")
    if type(show_planes) is not bool or view not in {"iso", *STANDARD_VIEWS}:
        raise CadError("INVALID_ARGUMENT", "Use a standard view and boolean show_planes.")
    if zoom_mm is not None:
        if (not isinstance(zoom_mm, (tuple, list)) or len(zoom_mm) != 2
                or any(not isinstance(p, (tuple, list)) or len(p) != 3 for p in zoom_mm)
                or any(type(v) not in (int, float) or not math.isfinite(v) for p in zoom_mm for v in p)):
            raise CadError("INVALID_ARGUMENT", "zoom_mm requires two finite 3D corner points in mm.")
    snapshot = _state(model)
    extension = binding.wrap(model.Extension, "IModelDocExtension")
    option = binding.constant("swDetailingNoOptionSpecified")
    flags, result, failure = [], None, None
    try:
        for name in ("swDisplayPlanes", "swDisplayAxes"):
            key = binding.constant(name)
            before = bool(extension.GetUserPreferenceToggle(key, option))
            flags.append((key, before))
            extension.SetUserPreferenceToggle(key, option, show_planes)
        if from_dir is not None:
            orientation = view_rotation(from_dir)
            binding.wrap(model.ActiveView, "IModelView").Orientation3 = _math_object(app, "transform", [*orientation, 0, 0, 0, 1, 0, 0, 0])
        else:
            model.ShowNamedView2("", STANDARD_VIEWS["isometric" if view == "iso" else view])
        if zoom_mm is None:
            model.ViewZoomtofit2()
        else:
            model.ViewZoomTo2(*(float(v) / 1000 for p in zoom_mm for v in p))
        model.GraphicsRedraw2()
        native_view = binding.wrap(model.ActiveView, "IModelView")
        width = max(64, min(2048, int(native_view.FrameWidth)))
        height = max(64, min(2048, int(native_view.FrameHeight)))
        size = _save_view(model, target, width, height)
        result = {"ok": True, **_evidence(target), "size_px": size, "kind": "native_viewport_not_photorealistic_render"}
    except Exception as exc:
        failure = exc
    finally:
        restored = _restore(app, model, snapshot)
        for key, value in reversed(flags):
            extension.SetUserPreferenceToggle(key, option, value)
            if bool(extension.GetUserPreferenceToggle(key, option)) != value:
                restored["verified"] = False
        if not restored.get("verified"):
            raise CadError("VIEW_RESTORATION_FAILED", "Viewport state restoration could not be verified.",
                           restoration=restored, outcome_may_be_indeterminate=True)
    if failure:
        raise failure
    return result


def _standard_view_like(names, orientation_of, target):
    """Return the first standard ("*"-prefixed) view whose 3x3 rotation matches target."""
    expected = [float(value) for value in list(target)[:9]]
    for name in names:
        if not isinstance(name, str) or not name.startswith("*"):
            continue
        values = [float(value) for value in list(orientation_of(name) or ())[:9]]
        if len(values) == 9 and len(expected) == 9 and all(
                abs(actual - wanted) <= 1e-3 for actual, wanted in zip(values, expected)):
            return name
    raise CadError("DRAWING_ISOMETRIC_UNAVAILABLE",
                   "No standard model view of the source part matches the isometric orientation.")


def _isometric_view_name(source):
    """Name the source part's isometric model view in any UI language.

    Returns (name, source_view_changed). English installs list "*Isometric" and
    the source view is untouched; localized installs are matched by orientation,
    which requires showing views on the active source part.
    """
    names = [str(name) for name in (source.GetModelViewNames() or ())]
    if "*Isometric" in names:
        return "*Isometric", False

    def orientation():
        view = binding.wrap(source.ActiveView, "IModelView")
        return tuple(binding.wrap(view.Orientation3, "IMathTransform").ArrayData)

    source.ShowNamedView2("", ISOMETRIC_VIEW_ID)
    target = orientation()

    def orientation_of(name):
        source.ShowNamedView2(name, -1)
        return orientation()

    return _standard_view_like(names, orientation_of, target), True


def make_drawing(session, path):
    source = session._require_part()
    source_path = str(source.GetPathName())
    source_title = str(source.GetTitle())
    if not source_path or not Path(source_path).is_file():
        raise CadError("SAVED_PART_REQUIRED", "Save the native part before creating a referenced drawing.")
    target = _file(path, ".slddrw")
    if target.suffix.lower() not in {".pdf", ".slddrw"}:
        raise CadError("DRAWING_FORMAT_UNSUPPORTED", "Use an editable .slddrw or a .pdf output.")
    app, drawing, result = session._ensure(), None, None
    isometric, source_view_changed = _isometric_view_name(source)
    try:
        _new(session, 3)
        drawing = session._model
        doc = binding.wrap(drawing, "IDrawingDoc")
        if not doc.Create1stAngleViews2(source_path):
            raise CadError("DRAWING_VIEWS_FAILED", "Native first-angle drawing views could not be created.")
        iso = doc.CreateDrawViewFromModelView3(source_path, isometric, 0.22, 0.15, 0.0)
        if iso is None:
            raise CadError("DRAWING_ISOMETRIC_FAILED", "Native isometric drawing view was not created.")
        annotations = doc.InsertModelAnnotations3(0, 8, True, False, False, False) or ()
        result = _save_native(drawing, target, require_identity=target.suffix.lower() == ".slddrw")
        result.update(projection="first_angle", views=["front", "top", "right", "isometric"],
                      dimension_count=len(annotations) if isinstance(annotations, (tuple, list)) else None,
                      referenced_model=source_path, isometric_view=isometric,
                      source_view_changed=source_view_changed)
    finally:
        if drawing is not None:
            session.close_document(drawing)
        returned = app.ActivateDoc3(source_title, False, 1, 0)
        restored = binding.wrap(returned[0] if isinstance(returned, (tuple, list)) else returned, "IModelDoc2")
        active = binding.wrap(app.ActiveDoc, "IModelDoc2")
        identities = {"returned": _identity_evidence(restored), "active": _identity_evidence(active),
                      "source": _identity_evidence(source), "requested_title": source_title,
                      "requested_path": source_path}
        checks = {"returned_available": restored is not None,
                  "source_path_matches": identities["returned"].get("path") == source_path}
        for key, first, second in (("active_matches_returned", active, restored),
                                   ("returned_matches_source", restored, source)):
            try:
                checks[key] = same_object(first, second)
            except Exception as exc:
                checks[key] = False
                identities[key+"_error"] = f"{type(exc).__name__}: {str(exc)[:500]}"
        if not all(checks.values()):
            raise CadError("DOCUMENT_RESTORATION_FAILED", "Original drawing-source activation could not be verified.",
                           identity=identities, checks=checks, outcome_may_be_indeterminate=True)
        session._model = restored
    return result


TOOLS = {name: value for name, value in globals().copy().items() if name in {
    "get_status", "new_part", "new_assembly", "list_documents", "activate_document", "open_part", "open_assembly",
    "save_part", "save_assembly", "close_part", "rebuild", "export", "screenshot", "make_drawing", "custom_properties"}}
