"""See, edit and undo the model that is open in SOLIDWORKS.

NativeBackend.live finds the public functions of this module by name and runs
them on the CAD worker. The edit history of a document lives in memory, in the
rights record the session keeps for it, so it ends when the document is closed.
"""
from __future__ import annotations

from contextlib import contextmanager
import math
import re

from . import binding, features, topology
from .errors import CadError
from .session import disconnected, feature_walk, reverted, same_object


SECTIONS = ("document", "units", "features", "dimensions", "bounds", "selection", "mass", "components")
DEFAULT_SECTIONS = SECTIONS[:6]
MAX_DIMENSIONS = 32
MAX_GROUPS = 50
MAX_NAMES = 50  # Names listed in a refusal.
THIS_CONFIGURATION = features.CONFIGURATION_SCOPES["this"]
DRIVING = 2  # swDimensionDriving
VOLUME_TOLERANCE = 1e-6
# swSelectType_e
EDGE, FACE, DIMENSION, COMPONENT, FEATURE = 1, 2, 14, 20, 22
SKETCH, PLANE, AXIS = 9, 4, 5
FEATURE_TYPES = frozenset({FEATURE, SKETCH, PLANE, AXIS})
SELECTION_NAMES = {EDGE: "edge", FACE: "face", DIMENSION: "dimension", COMPONENT: "component", FEATURE: "feature",
                   SKETCH: "sketch", PLANE: "plane", AXIS: "axis", 3: "vertex", 10: "sketch_segment",
                   11: "sketch_point", 15: "note", 21: "mate"}
# Edits that neither add features nor set a dimension this module can put back.
IRREVERSIBLE = frozenset({"set_equation", "set_equations", "delete_equation", "set_material", "set_appearance",
                          "suppress_feature", "reorder_feature", "custom_properties", "configurations"})


def _refusal(code, message, **details):
    return CadError(code, message, mutation_started=False, **details)


@contextmanager
def _before_any_write():
    """Whatever is refused in here changed nothing, and says so."""
    try:
        yield
    except CadError as exc:
        exc.details.setdefault("mutation_started", False)
        raise


# The document of a call

def _active(session):
    return binding.wrap(session._ensure().ActiveDoc, "IModelDoc2")


def _is_document(model, document) -> bool:
    from .._bridge_common import same_file

    path = str(model.GetPathName() or "")
    return same_file(document, path) if path else document == str(model.GetTitle())


def _target(session, document):
    """The active document, which must be the named one or else the session's own target."""
    if document is None:
        return session._require_model()
    model = _active(session)
    if model is None:
        raise CadError("NO_ACTIVE_DOCUMENT", "An active part or assembly is required.")
    if not _is_document(model, document):
        raise CadError("DOCUMENT_MISMATCH", "document is not the path or title of the active document.",
                       document=str(document), active_document=str(model.GetPathName() or model.GetTitle()))
    return model


def _authorize(session, model, document, allow_edit) -> bool:
    """Refuse a document that cannot be edited; True when the caller still has to adopt it."""
    adopt = False
    if not session.rights(model)["editable"]:
        if allow_edit is not True:
            raise CadError("DOCUMENT_NOT_AUTHORIZED", "This changes an existing document; pass allow_edit=true together "
                           "with document, or open it with allow_edit=true.")
        if document is None:
            raise CadError("DOCUMENT_MISMATCH", "allow_edit adopts the active document only when document names it.",
                           active_document=str(model.GetPathName() or model.GetTitle()))
        adopt = True
    session._refuse_uneditable(model)
    return adopt


# Reading features and dimensions

def _user_kind(kind) -> bool:
    return kind not in features.TEMPLATE_TYPES and not kind.endswith("Folder")


def _tree(model) -> list[dict]:
    """Every feature with the top-level feature that owns it (itself when top-level)."""
    rows, parents = [], {}
    for feature, parent in features._walk(model):
        rows.append({"object": feature, "name": str(feature.Name), "type": str(feature.GetTypeName2())})
        if parent is not None:
            parents[rows[-1]["name"]] = parent
    # The history can list an absorbed sketch before the feature that owns it.
    loose = {row["name"] for row in rows if row["name"] not in parents and "ProfileFeature" in row["type"]
             and row["type"] != "OriginProfileFeature"}
    for row in rows if loose else ():
        if row["name"] not in loose and _user_kind(row["type"]):
            for child in features._absorbed(row["object"]):
                if child in loose:
                    parents.setdefault(child, row["name"])
    kinds = {row["name"]: row["type"] for row in rows}
    for row in rows:
        top, seen = row["name"], set()
        # A folder only groups features; it owns none of them.
        while top in parents and top not in seen and _user_kind(kinds.get(parents[top], "Folder")):
            seen.add(top)
            top = parents[top]
        row["top"] = top
    return rows


def _dimensions(tree, limit=None) -> list[dict]:
    result, names = [], set()
    for row in tree:
        for entry in features._feature_dimensions(row["object"]):
            if entry["name"] in names:
                continue
            names.add(entry["name"])
            result.append({**entry, "feature": row["top"], "sub": row["name"]})
            if limit is not None and len(result) > limit:
                return result
    return result


def _broken(model) -> set:
    return {(entry["name"], entry["code"]) for entry in features._feature_errors(model)}


def _bounds(model):
    """Bounds of the solid bodies, or None for a model without one."""
    from ..design_validation import DesignValidationError, _Reader

    try:
        value = _Reader(model).bounds()
    except DesignValidationError as exc:
        if exc.code == "NO_SOLID_GEOMETRY":
            return None
        raise CadError(exc.code, str(exc)) from exc
    return {"min": topology._rounded(value["min_mm"]), "max": topology._rounded(value["max_mm"])}


def _public(raw, unit):
    return topology._rounded(raw * 1000 if unit == "mm" else math.degrees(raw))


# Selection

def _selected(model):
    """The selection manager and how many objects the user selected."""
    manager = binding.wrap(model.SelectionManager, "ISelectionMgr")
    count = int(manager.GetSelectedObjectCount2(-1))
    if not 0 <= count <= 10000:
        raise CadError("SELECTION_INVENTORY_INVALID", "Native selection inventory is oversized or invalid.")
    return manager, count


def _component(manager, index, model):
    if int(model.GetType()) != 2:
        return None
    return binding.wrap(manager.GetSelectedObjectsComponent4(index, -1), "IComponent2")


def _owners(kind, entity) -> list:
    """The features a selected face, edge or feature belongs to."""
    if kind == FACE:
        faces = [entity]
    elif kind == EDGE:
        faces = [face for face in topology.items(binding.wrap(entity, "IEdge").GetTwoAdjacentFaces2(), "edge faces")
                 if face is not None]
    else:
        return [binding.wrap(entity, "IFeature")]
    found = {}
    for face in faces:
        feature = binding.wrap(binding.wrap(face, "IFace2").GetFeature(), "IFeature")
        if feature is not None:
            found.setdefault(str(feature.Name), feature)
    return list(found.values())


def _family_dimensions(feature) -> list[str]:
    """Names of the dimensions of a feature and of the sketches it absorbed."""
    names, todo, seen = [], [feature], set()
    while todo:
        current = todo.pop(0)
        name = str(current.Name)
        if name in seen:
            continue
        seen.add(name)
        names += [entry["name"] for entry in features._feature_dimensions(current) if entry["name"] not in names]
        child = binding.wrap(current.GetFirstSubFeature(), "IFeature")
        while child is not None and len(seen) + len(todo) < 20000:
            todo.append(child)
            child = binding.wrap(child.GetNextSubFeature(), "IFeature")
    return names


def _selection_row(model, manager, index) -> dict:
    row = {}
    try:
        kind = int(manager.GetSelectedObjectType3(index, -1))
        row["type"] = SELECTION_NAMES.get(kind, f"type_{kind}")
        if kind not in {FACE, EDGE, DIMENSION, COMPONENT, FEATURE}:
            return row
        entity = manager.GetSelectedObject6(index, -1)
        component = _component(manager, index, model)
        if component is not None:
            row["name" if kind == COMPONENT else "component"] = str(component.Name2)
        elif kind == COMPONENT:
            row["name"] = str(binding.wrap(entity, "IComponent2").Name2)
        if kind == DIMENSION:
            shown = binding.wrap(entity, "IDisplayDimension")
            row["name"] = str(binding.wrap(shown.GetDimension2(0), "IDimension").GetNameForSelection())
        elif kind == EDGE:
            row["length_mm"] = topology._rounded(topology.edge_length_mm(entity))
            row["features"] = [str(feature.Name) for feature in _owners(kind, entity)]
        elif kind in {FACE, FEATURE}:
            owners = _owners(kind, entity)
            row["feature"] = str(owners[0].Name) if owners else None
            if kind == FACE:
                surface = binding.wrap(binding.wrap(entity, "IFace2").GetSurface(), "ISurface")
                row["surface"] = topology._surface_name(surface)
                if row["surface"] == "cylinder":
                    row["radius_mm"] = topology._rounded(float(surface.CylinderParams[6]) * 1000)
            row["dimensions"] = _family_dimensions(owners[0]) if owners else []
        return row
    except Exception as exc:
        if disconnected(exc) is not None:
            raise
        return {"type": row.get("type", "unknown"), "error": str(exc)[:200]}


# pro_context

def context(session, include=None, max_items=100) -> dict:
    """What is open, built, dimensioned and selected; changes nothing, not even the session's target."""
    wanted = list(DEFAULT_SECTIONS if include is None else include)
    unknown = [name for name in wanted if name not in SECTIONS]
    if unknown:
        raise _refusal("INVALID_ARGUMENT", "include accepts " + ", ".join(SECTIONS) + ".", field="/include")
    if type(max_items) is not int or not 1 <= max_items <= 500:
        raise _refusal("INVALID_ARGUMENT", "max_items must be 1 to 500.", field="/max_items")
    model = _active(session)
    if model is None:
        return {"ok": True, "document": None}
    result, truncated, errors, shared = {"ok": True}, [], {}, {}
    part_or_assembly = int(model.GetType()) in (1, 2)

    def tree():
        if "tree" not in shared:
            shared["tree"] = _tree(model)
        return shared["tree"]

    def cut(name, rows):
        if len(rows) > max_items:
            truncated.append(name)
        return rows[:max_items]

    def document():
        kind = int(model.GetType())
        configuration = binding.wrap(model.GetActiveConfiguration(), "IConfiguration") if kind in (1, 2) else None
        return {"title": str(model.GetTitle()), "path": str(model.GetPathName() or ""),
                "type": {1: "part", 2: "assembly", 3: "drawing"}.get(kind, "unknown"),
                "dirty": bool(model.GetSaveFlag()), "editable": bool(session.rights(model)["editable"]),
                "configuration": None if configuration is None else str(configuration.Name),
                "is_target": session._model is None or same_object(session._model, model)}

    def units():
        from ..settings import CATALOGUE

        extension, values = binding.wrap(model.Extension, "IModelDocExtension"), {}
        for name, key, number in (("system", "unit_system", 263), ("length", "length_unit", 47)):
            value = int(extension.GetUserPreferenceInteger(number, 0))
            values[name] = next((label for label, known in CATALOGUE[key].labels.items() if known == value), value)
        return values

    def feature_rows():
        rows = []
        for row in tree():
            code, warning = row["object"].GetErrorCode2()
            broken = bool(code) and not warning
            # An absorbed sketch is part of its feature, unless it is the one that failed.
            if _user_kind(row["type"]) and (row["top"] == row["name"] or broken):
                rows.append({"name": row["name"], "type": row["type"], **({"error": int(code)} if broken else {})})
        return cut("features", rows)

    def dimensions():
        roles = _roles(session, model)
        rows = []
        for entry in _dimensions(tree(), max_items):
            role = next((key for key, name in roles.get(entry["feature"], {}).items() if name == entry["name"]), None)
            rows.append({"name": entry["name"], "feature": entry["feature"], **({"role": role} if role else {}),
                         "value": topology._rounded(entry["value"]), "unit": entry["unit"],
                         "driving": entry["driving"]})
        return cut("dimensions", rows)

    def selection():
        manager, count = _selected(model)
        if count > max_items:
            truncated.append("selection")
        return [_selection_row(model, manager, index) for index in range(1, min(count, max_items) + 1)]

    def mass():
        from ..design_validation import _Reader

        return {key: topology._rounded(value) for key, value in _Reader(model).mass().items()}

    def components():
        if int(model.GetType()) != 2:
            return []
        values = topology.items(binding.wrap(model, "IAssemblyDoc").GetComponents(True), "assembly components")
        rows = []
        for value in values[:max_items + 1]:
            component = binding.wrap(value, "IComponent2")
            rows.append({"name": str(component.Name2), "path": str(component.GetPathName()),
                         **({"suppressed": True} if int(component.GetSuppression2()) == 0 else {})})
        return cut("components", rows)

    readers = {"document": ("document", document), "units": ("units", units), "features": ("features", feature_rows),
               "dimensions": ("dimensions", dimensions), "bounds": ("bounds_mm", lambda: _bounds(model)),
               "selection": ("selection", selection), "mass": ("mass", mass), "components": ("components", components)}
    for name in SECTIONS:
        if name not in wanted:
            continue
        key, read = readers[name]
        if name in {"bounds", "mass"} and not part_or_assembly:
            result[key] = None
            continue
        try:
            result[key] = read()
        except Exception as exc:
            if disconnected(exc) is not None:
                raise
            # One unreadable part of a model does not hide the rest of it.
            result[key] = None
            errors[name] = str(exc)[:200]
    if truncated:
        result["truncated"] = truncated
    if errors:
        result["errors"] = errors
    return result


# Edit history

def _history(session, model) -> dict:
    record = session.rights(model)
    return record.setdefault("history", {"count": 0, "groups": [], "roles": {}, "reached": None})


def _roles(session, model) -> dict:
    return session.rights(model).get("history", {}).get("roles", {})


def _rows(rows) -> list[tuple[str, str]]:
    """Folders come and go with their content, so they say nothing about the model."""
    return [(name, kind) for name, kind in rows if not kind.endswith("Folder")]


def _signature(session, model, rows=None, volume=None) -> dict:
    if rows is None:
        rows = [(str(feature.Name), str(feature.GetTypeName2())) for feature in feature_walk(model)]
    return {"features": _rows(rows), "volume_mm3": session._volume(model) if volume is None else volume,
            "configuration": str(binding.wrap(model.GetActiveConfiguration(), "IConfiguration").Name)}


def _same_volume(first, second) -> bool:
    if first is None or second is None:
        return first is second
    return math.isclose(first, second, rel_tol=VOLUME_TOLERANCE, abs_tol=1e-6)


def _same_state(first, second) -> bool:
    return (first is not None and second is not None and _rows(first["features"]) == _rows(second["features"])
            and first["configuration"] == second["configuration"]
            and _same_volume(first["volume_mm3"], second["volume_mm3"]))


def observe(session) -> dict | None:
    """The state before an edit that takes no snapshot itself; None when it cannot be read."""
    try:
        return _signature(session, session._require_model())
    except Exception:
        return None


def _new_group(history, tool, before) -> dict:
    groups = history["groups"]
    # begin_group was called, but nothing followed it.
    if groups and groups[-1]["empty"]:
        groups.pop()
    history["count"] += 1
    group = {"id": f"cp_{history['count']}", "tool": tool, "added": [], "dimensions": {}, "renames": [],
             "not_reverted": [], "removed": False, "empty": True, "mixed": False,
             # Somebody else changed the model since the previous group.
             "foreign": bool(groups) and not _same_state(groups[-1]["signature"], before),
             "volume_before": None if before is None else before["volume_mm3"], "signature": before}
    groups.append(group)
    del groups[:-MAX_GROUPS]
    history["reached"] = None
    return group


def begin_group(session) -> str:
    """Open one checkpoint that the following edits join; returns its id.

    The next begin_group or a call that does not belong to it closes the group.
    """
    with _before_any_write():
        model = session._require_editable()
        group = _new_group(_history(session, model), "group", _signature(session, model))
    session.group = group
    return group["id"]


def record(session, tool, model, before, value, *, rows=None, dimensions=None) -> str | None:
    """Add one finished edit to the history of its document; returns the checkpoint id.

    Never raises: the edit stands. An edit that cannot be described leaves a
    group without a signature, so that no undo ever runs across it.
    """
    if value.get("dry_run") is True or value.get("changed") is False:
        return None
    try:
        if int(model.GetType()) != 1:
            return None  # pro_undo works on parts only; measuring a large assembly here would be wasted.
        history = _history(session, model)
        after = None
        try:
            measured = value.get("mass_properties")
            measured = measured.get("volume_mm3") if isinstance(measured, dict) else None
            after = _signature(session, model, rows, measured)
        except Exception:
            pass
        known = {name for name, _ in _rows(before["features"])} if before is not None else None
        current = [name for name, _ in after["features"]] if after is not None else []
        renames = [(value["previous_name"], value["name"])] if tool == "rename_feature" else []
        skipped = {name for pair in renames for name in pair}
        added = [name for name in current if known is not None and name not in known and name not in skipped]
        removed = known is not None and after is not None and bool(known - set(current) - skipped)
        old = dict(dimensions or {})
        if tool == "set_dimension":
            raw = value["previous_value"]
            old[value["dimension"]] = raw / 1000 if value["unit"] == "mm" else math.radians(raw)
        lasting = tool in IRREVERSIBLE or not (added or removed or renames or old or tool == "delete_feature")
        if lasting and tool not in IRREVERSIBLE and _same_state(before, after):
            return None
        joined = session.group is not None and bool(history["groups"]) and history["groups"][-1] is session.group
        if joined:
            group = history["groups"][-1]
            group["mixed"] = group["mixed"] or not _same_state(group["signature"], before)
        else:
            session.group = None
            group = _new_group(history, tool, before)
        for previous_name, name in renames:
            _follow_rename(history, previous_name, name)
        group["empty"] = False
        group["added"] += [name for name in added if name not in group["added"]]
        group["removed"] = group["removed"] or removed or tool == "delete_feature"
        group["renames"] += renames
        if lasting and tool not in group["not_reverted"]:
            group["not_reverted"].append(tool)
        for name, raw in old.items():
            group["dimensions"].setdefault(name, {"value": raw, "configuration": before and before["configuration"]})
        group["signature"] = after
        group["mixed"] = group["mixed"] or after is None or before is None and tool not in IRREVERSIBLE
        if isinstance(value.get("feature"), str) and isinstance(value.get("dimensions"), dict):
            history["roles"][value["feature"]] = {role: name for role, name in value["dimensions"].items()
                                                  if isinstance(name, str)}
        return group["id"]
    except Exception:
        _spoil(session, model)
        return None


def _spoil(session, model) -> None:
    """Make every existing checkpoint of the document refuse, because an edit went unrecorded."""
    try:
        groups = _history(session, model)["groups"]
        if groups:
            groups[-1].update(signature=None, mixed=True)
    except Exception:
        pass


def _feature_of(dimension) -> str:
    parts = dimension.split("@")
    return parts[1] if len(parts) > 1 else ""


def _follow_rename(history, old, new) -> None:
    def moved(name):
        parts = name.split("@")
        if len(parts) > 1 and parts[1] == old:
            parts[1] = new
        return "@".join(parts)

    for group in history["groups"]:
        group["added"] = [new if name == old else name for name in group["added"]]
        group["dimensions"] = {moved(name): value for name, value in group["dimensions"].items()}
    history["roles"] = {new if feature == old else feature: {role: moved(name) for role, name in names.items()}
                        for feature, names in history["roles"].items()}


# pro_edit

def requested(values) -> dict[str, float]:
    """The dimensions of one edit, checked without a COM call."""
    if not isinstance(values, dict) or not 1 <= len(values) <= MAX_DIMENSIONS:
        raise _refusal("INVALID_ARGUMENT", f"set takes 1 to {MAX_DIMENSIONS} dimensions.", field="/set")
    for key, value in values.items():
        if not isinstance(key, str) or not key.strip() or len(key) > 1024:
            raise _refusal("INVALID_ARGUMENT", "Every key must be a dimension name.", field="/set")
        if type(value) not in (int, float) or not math.isfinite(value):
            pointer = key.replace("~", "~0").replace("/", "~1")
            raise _refusal("INVALID_ARGUMENT", f"The value of {key!r} must be a finite number.",
                           field="/set/" + pointer)
    return {key: float(value) for key, value in values.items()}


def _selected_features(model, key) -> list[str]:
    manager, count = _selected(model)
    kind = int(manager.GetSelectedObjectType3(1, -1)) if count == 1 else None
    if kind not in {FACE, EDGE} | FEATURE_TYPES:
        raise CadError("DIMENSION_NOT_FOUND", "Select exactly one face, edge or feature in SOLIDWORKS to use selected.",
                       key=key, selected_count=count)
    component = _component(manager, 1, model)
    if component is not None:
        raise CadError("DIMENSION_NOT_FOUND", "The selection belongs to a component; open its part to edit it.",
                       key=key, component=str(component.Name2))
    return [str(feature.Name) for feature in _owners(kind, manager.GetSelectedObject6(1, -1))]


def _find(model, key, entries, roles) -> str:
    """The exact name of the one dimension a key stands for; never a guess."""
    if any(entry["name"] == key for entry in entries):
        return key
    if key.startswith("selected."):
        pairs = [(name, key.partition(".")[2]) for name in _selected_features(model, key)]
    elif "@" in key:
        if binding.wrap(model.Parameter(key), "IDimension") is not None:
            return key  # A dimension that is not shown; _dimension checks its exact name.
        pairs = [(_feature_of(key), None)]
    else:
        # A feature name may contain dots itself.
        pairs = [(key[:dot], key[dot + 1:]) for dot, letter in enumerate(key) if letter == "."]
    matches, nearby = [], []
    for feature, role in pairs:
        own = [entry for entry in entries if feature in (entry["feature"], entry["sub"])]
        nearby += [entry["name"] for entry in own if entry["name"] not in nearby]
        if role is None:
            continue
        told = roles.get(feature, {}).get(role)
        found = [entry["name"] for entry in own if entry["name"] == told] or [
            entry["name"] for entry in own if entry["name"].partition("@")[0] == role]
        matches += [name for name in found if name not in matches]
    if len(matches) > 1:
        raise CadError("DIMENSION_ALIAS_AMBIGUOUS", f"{key!r} matches several dimensions; use one exact name.",
                       key=key, candidates=matches)
    if not matches:
        raise CadError("DIMENSION_NOT_FOUND", f"No dimension matches {key!r}.", key=key, names=nearby[:MAX_NAMES])
    return matches[0]


def _write(dimension, raw, name) -> None:
    code = int(dimension.SetSystemValue3(raw, THIS_CONFIGURATION, None))
    if code:
        raise CadError("DIMENSION_VALUE_NOT_RETAINED", f"SOLIDWORKS refused the value of {name!r}.",
                       dimension=name, native_code=code)


def _raw(model, name) -> float:
    dimension, _ = features._dimension(model, name)
    return features._number(dimension.SystemValue, "Native dimension")


def edit(session, set, document=None, allow_edit=False, dry_run=False) -> dict:
    """Set several dimensions with one rebuild, or leave all of them as they were."""
    wanted = requested(set)
    with _before_any_write():
        model = _target(session, document)
        if int(model.GetType()) not in (1, 2):
            raise CadError("MODEL_REQUIRED", "Dimensions are edited in a part or an assembly.")
        adopt = not dry_run and _authorize(session, model, document, allow_edit)
        entries, roles, plan = _dimensions(_tree(model)), _roles(session, model), []
        for key, value in wanted.items():
            name = _find(model, key, entries, roles)
            dimension, unit = features._dimension(model, name)
            if int(dimension.DrivenState) != DRIVING:
                raise CadError("DIMENSION_DRIVEN", f"{name!r} is driven by other dimensions and cannot be set.",
                               key=key, dimension=name)
            if any(item["name"] == name for item in plan):
                raise CadError("INVALID_ARGUMENT", f"Two keys stand for {name!r}.", field="/set", dimension=name)
            plan.append({"name": name, "key": key, "unit": unit, "value": value,
                         "old": features._number(dimension.SystemValue, "Native dimension"),
                         "new": value / 1000 if unit == "mm" else math.radians(value)})
        if dry_run:
            return {"ok": True, "dry_run": True, "dimensions": [
                {"name": item["name"], "key": item["key"], "value": _public(item["old"], item["unit"]),
                 "unit": item["unit"]} for item in plan]}
        if adopt:
            session.remember(model, editable=True)
        before, broken = _signature(session, model), _broken(model)
        previous = session._command_in_progress(True)

    def restore():
        for item in plan:
            features._dimension(model, item["name"])[0].SetSystemValue3(item["old"], THIS_CONFIGURATION, None)
        rebuilt = bool(model.EditRebuild3())
        return rebuilt and _broken(model) <= broken and all(
            math.isclose(_raw(model, item["name"]), item["old"], rel_tol=1e-10, abs_tol=1e-12) for item in plan)

    session.group = None
    session._topology_cache = {}
    try:
        try:
            for item in plan:
                _write(features._dimension(model, item["name"])[0], item["new"], item["name"])
            rebuilt = bool(model.EditRebuild3())
            lost = []
            for item in plan:
                item["actual"] = _raw(model, item["name"])
                if not math.isclose(item["actual"], item["new"], rel_tol=1e-10, abs_tol=1e-9):
                    lost.append(item["name"])
            if lost:
                raise CadError("DIMENSION_VALUE_NOT_RETAINED", "SOLIDWORKS did not keep every requested value.",
                               dimensions=lost)
            failed = sorted(_broken(model) - broken)
            if not rebuilt or failed:
                raise CadError("DIMENSION_POSTCONDITION_FAILED", "The model did not rebuild with the new values.",
                               broken_features=[{"name": name, "code": code} for name, code in failed])
        except Exception as exc:
            raise reverted(exc, restore) from exc
        volume = session._volume(model)
        checkpoint = record(session, "pro_edit", model, before, {}, dimensions={
            item["name"]: item["old"] for item in plan})
    finally:
        session._topology_cache = {}
        if previous is not None:
            session._command_in_progress(previous)
    try:
        bounds = _bounds(model)
    except CadError:
        bounds = None  # The edit stands without its measurement.
    return {"ok": True, "changed": [{"name": item["name"], "key": item["key"], "from": _public(item["old"], item["unit"]),
                                     "to": _public(item["actual"], item["unit"]), "unit": item["unit"]}
                                    for item in plan],
            "volume_mm3": topology._rounded(volume), "bounds_mm": bounds, "checkpoint": checkpoint}


# pro_build

def adopt(session, document=None, allow_edit=False, undoable=False) -> dict:
    """Make the active document the target of a build, if it may be edited; undoable refuses an assembly."""
    with _before_any_write():
        model = _active(session) if document is None else _target(session, document)
        if model is None:
            raise CadError("NO_ACTIVE_DOCUMENT", "An active part or assembly is required.")
        kind = int(model.GetType())
        if kind not in (1, 2):
            raise CadError("MODEL_REQUIRED", "Features are built in a part or an assembly.")
        if undoable and kind != 1:
            raise CadError("UNDO_UNSUPPORTED_DOCUMENT", "Checkpoints work only in parts, so an assembly cannot be "
                           "rolled back.")
        adopting = _authorize(session, model, document, allow_edit)
        if document is None:
            session._require_model()
        elif not same_object(session._model, model):
            session._model, session._topology_cache = model, {}
        if adopting:
            session.remember(model, editable=True)
        return {"ok": True, "title": str(model.GetTitle()), "type": "part" if kind == 1 else "assembly",
                "created": bool(session.rights(model)["created"])}


def show(session, frame=False, path=None) -> dict:
    """Redraw the target, framed as a whole when asked, and save a small picture of that view to path."""
    from . import documents

    model = session._require_model()
    documents.refresh_view(model, frame=frame)
    return {"ok": True, **({} if path is None else documents.small_view(model, path))}


def measured(session) -> dict:
    """Title, volume, mass and bounds of the target; None for what a model without a solid does not have."""
    from ..design_validation import DesignValidationError, _Reader

    model = session._require_model()
    try:
        mass = _Reader(model).mass()
    except DesignValidationError:
        mass = {}
    try:
        bounds = _bounds(model)
    except CadError:
        bounds = None
    return {"ok": True, "title": str(model.GetTitle()), "result": {
        "volume_mm3": topology._rounded(mass.get("volume_mm3")), "mass_kg": topology._rounded(mass.get("mass_kg")),
        "bounds_mm": bounds}}


# pro_undo

def _diverged(message):
    return CadError("CHECKPOINT_DIVERGED", message)


def _undo_plan(model, groups, state) -> dict:
    """Everything an undo of these groups will do; refuses whatever could not be done."""
    if any(group["mixed"] for group in groups) or any(group["foreign"] for group in groups[1:]):
        raise _diverged("The document was also changed outside this server after that checkpoint.")
    if any(group["removed"] for group in groups):
        raise CadError("UNDO_NOT_POSSIBLE", "A feature was deleted after that checkpoint; it cannot be brought back.",
                       checkpoints=[group["id"] for group in groups if group["removed"]])
    tree = _tree(model)
    present = {row["name"]: row for row in tree}
    targets = [name for group in reversed(groups) for name in reversed(group["added"]) if name in present]
    chosen = set(targets)
    outside = []
    for name in targets:
        children = [str(binding.wrap(child, "IFeature").Name) for child in
                    features._array(present[name]["object"].GetChildren(), "dependent features")]
        children += [present[name]["top"]]
        outside += [child for child in children if child not in chosen and child not in outside]
    if outside:
        raise CadError("DEPENDENT_FEATURES", "Other features depend on what this would delete.",
                       dependents=outside[:MAX_NAMES])

    dimensions = {}
    for group in reversed(groups):  # The oldest value of a dimension wins.
        dimensions.update({name: old for name, old in group["dimensions"].items() if _feature_of(name) not in chosen})
    if any(old["configuration"] != state["configuration"] for old in dimensions.values()):
        raise CadError("UNDO_NOT_POSSIBLE", "Dimensions were changed in another configuration; activate it first.",
                       configurations=sorted({str(old["configuration"]) for old in dimensions.values()}))
    restored = []
    for name, old in dimensions.items():
        try:
            dimension, unit = features._dimension(model, name)
        except CadError as exc:
            raise _diverged(f"The dimension {name!r} cannot be found any more.") from exc
        if int(dimension.DrivenState) != DRIVING:
            raise _diverged(f"The dimension {name!r} is driven now.")
        restored.append({"name": name, "unit": unit, "raw": old["value"]})

    renames, names = [], {row["name"] for row in tree} - chosen
    for group in reversed(groups):
        for old, new in reversed(group["renames"]):
            if new in names:
                names = (names - {new}) | {old}
                renames.append((new, old))
    mentions = [f'@{name}"'.casefold() for name in (*targets, *(new for new, _ in renames))]
    written = {f'"{item["name"]}"'.casefold() for item in restored}
    equations = []
    if mentions or written:
        manager = features._equation_manager(model)
        for text in (str(manager.Equation(index)) for index in range(int(manager.GetCount()))):
            low = text.casefold()
            if any(mention in low for mention in mentions) or low.partition("=")[0].strip() in written:
                equations.append(text)
    if equations:
        raise CadError("REFERENCING_EQUATIONS_PRESENT", "Equations refer to what this would undo; change them first.",
                       equations=equations[:MAX_NAMES])
    expected = [(_renamed(name, renames), kind) for name, kind in state["features"] if name not in chosen]
    return {"targets": targets, "restored": restored, "renames": renames, "expected": sorted(expected),
            "removed": [name for name in targets if present[name]["top"] == name],
            "not_reverted": [{"checkpoint": group["id"], "tool": tool} for group in groups
                             for tool in group["not_reverted"]]
                            + [entry for group in groups for entry in group.get("left_over", [])]}


def _renamed(name, renames) -> str:
    for current, earlier in renames:
        if name == current:
            name = earlier
    return name


def _present(model, name):
    return next((feature for feature, _ in features._walk(model) if str(feature.Name) == name), None)


def _delete(model, feature, name, chosen) -> None:
    """Delete one feature; its sketches go with it only when they are to be undone as well."""
    absorbed = features._absorbed(feature)
    model.ClearSelection2(True)
    if not feature.Select2(False, 0):
        raise CadError("FEATURE_DELETE_FAILED", f"SOLIDWORKS did not select {name!r}.", feature=name)
    options = features.DELETE_ABSORBED if chosen.issuperset(absorbed) else 0
    if not features._extension(model).DeleteSelection2(options):
        raise CadError("FEATURE_DELETE_FAILED", f"SOLIDWORKS refused to delete {name!r}.", feature=name)


def _carry_out(session, model, plan, volume_before, broken) -> dict:
    """Delete, restore, rename and rebuild once; returns the verified new state."""
    chosen = set(plan["targets"])
    # Consumers first; a sketch that outlived its feature follows on its own.
    for name in [*plan["removed"], *(name for name in plan["targets"] if name not in plan["removed"])]:
        feature = _present(model, name)
        if feature is not None:
            _delete(model, feature, name, chosen)
    for item in plan["restored"]:
        _write(features._dimension(model, item["name"])[0], item["raw"], item["name"])
    for new, old in plan["renames"]:
        feature = _present(model, new)
        if feature is not None:
            feature.Name = old
    rebuilt = bool(model.EditRebuild3())
    state = _signature(session, model)
    problems = []
    if not rebuilt or not _broken(model) <= broken:
        problems.append("rebuild")
    if sorted(state["features"]) != plan["expected"]:
        problems.append("features")
    for item in plan["restored"]:
        parts = item["name"].split("@")
        parts[1] = _renamed(parts[1], plan["renames"])
        if not math.isclose(_raw(model, "@".join(parts)), item["raw"], rel_tol=1e-10, abs_tol=1e-9):
            problems.append(item["name"])
    if not plan["not_reverted"] and not _same_volume(state["volume_mm3"], volume_before):
        problems.append("volume")
    if problems:
        raise CadError("UNDO_NOT_VERIFIED", "The model does not match the checkpoint after the undo.",
                       mismatches=problems, expected_volume_mm3=volume_before, volume_mm3=state["volume_mm3"])
    return state


def undo(session, to="last", dry_run=False, document=None) -> dict:
    """Return a part to the state before checkpoint `to`, verify it and forget the undone groups."""
    if not isinstance(to, str) or to != "last" and not re.fullmatch(r"cp_\d{1,9}", to):
        raise _refusal("INVALID_ARGUMENT", "to is last or a checkpoint such as cp_3.", field="/to")
    with _before_any_write():
        model = _target(session, document)
        if int(model.GetType()) != 1:
            raise CadError("UNDO_UNSUPPORTED_DOCUMENT", "Checkpoints can be undone only in a part.")
        _authorize(session, model, document, False)
        history = _history(session, model)
        groups = history["groups"]
        if to == "last":
            index = next((i for i in range(len(groups) - 1, -1, -1) if not groups[i]["empty"]), None)
        else:
            index = next((i for i, group in enumerate(groups) if group["id"] == to), None)
        reached = history["reached"]
        if index is None and not (reached and reached["id"] == to):
            raise CadError("CHECKPOINT_UNKNOWN", "Nothing recorded can be undone." if to == "last" else
                           f"{to} is not a recorded checkpoint of this document.",
                           checkpoints=[group["id"] for group in groups])
        state = _signature(session, model)
        if not _same_state(state, reached["signature"] if index is None else groups[-1]["signature"]):
            raise _diverged("The document was changed outside this server after the newest checkpoint.")
        if index is None:
            return {"ok": True, "to": to, "already_there": True, "fully_reverted": not reached["not_reverted"],
                    "not_reverted": reached["not_reverted"]}
        chosen = groups[index:]
        plan = _undo_plan(model, chosen, state)
        answer = {"ok": True, "to": chosen[0]["id"], "undone": [group["id"] for group in reversed(chosen)],
                  "removed_features": plan["removed"],
                  "restored_dimensions": [{"name": item["name"], "to": _public(item["raw"], item["unit"]),
                                           "unit": item["unit"]} for item in plan["restored"]],
                  **({"renamed": [{"from": new, "to": old} for new, old in plan["renames"]]}
                     if plan["renames"] else {}),
                  "not_reverted": plan["not_reverted"], "fully_reverted": not plan["not_reverted"]}
        if dry_run:
            return {**answer, "dry_run": True}
        writes = bool(plan["targets"] or plan["restored"] or plan["renames"])
        broken = _broken(model)
        selection = session._selection_snapshot(model) if writes else None
        previous = session._command_in_progress(True) if writes else None
    if writes:
        session._topology_cache = {}
        try:
            state = _carry_out(session, model, plan, chosen[0]["volume_before"], broken)
        except Exception as exc:
            try:
                # The groups stay, so the same call can finish what is left.
                groups[-1]["signature"] = _signature(session, model)
            except Exception:
                groups[-1]["signature"] = None
            raise CadError(getattr(exc, "code", "UNDO_FAILED"), getattr(exc, "message", str(exc)[:500]),
                           **{**(getattr(exc, "details", None) or {}), "changes_may_remain": True,
                              "mutation_started": True, "to": chosen[0]["id"]}) from exc
        finally:
            session._topology_cache = {}
            if selection["selection"]:
                try:
                    session._restore_selection(selection)
                except Exception:
                    answer["warnings"] = ["selection_not_restored"]
            if previous is not None:
                session._command_in_progress(previous)
    del groups[index:]
    session.group = None
    for new, old in plan["renames"]:
        _follow_rename(history, new, old)
    for name in plan["targets"]:
        history["roles"].pop(name, None)
    if groups:
        # What could not be taken back is still there when an older group is undone.
        groups[-1].setdefault("left_over", []).extend(plan["not_reverted"])
        if not chosen[0]["foreign"]:
            groups[-1]["signature"] = state
    history["reached"] = {"id": chosen[0]["id"], "signature": state, "not_reverted": plan["not_reverted"]}
    return {**answer, "verified": True, "volume_mm3": topology._rounded(state["volume_mm3"])}
