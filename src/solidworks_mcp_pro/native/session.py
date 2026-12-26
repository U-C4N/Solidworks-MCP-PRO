"""Independent, thread-owned CAD session and native mutation checkpoints."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import math
import os
import threading
import time
import traceback
from types import MethodType
from uuid import uuid4

from . import binding, dialogs, preference_guard, ENGINE_ID
from .catalogue import DOCUMENT_OPERATIONS, OFFLINE, READ_ONLY, SELF_GUARDED, contracts, handler
from .errors import CadError


# RPC_E_DISCONNECTED, CO_E_OBJNOTCONNECTED and RPC_S_SERVER_UNAVAILABLE.
DISCONNECT_CODES = frozenset({-2147417848, -2147220995, -2147023174})
# Mass-reader codes of a document that simply has no measurable solid.
UNMEASURABLE_CODES = frozenset({"NO_SOLID_GEOMETRY", "MASS_UNAVAILABLE", "SOLID_MASS_UNAVAILABLE"})
_UNCERTAIN = ("outcome_may_be_indeterminate", "changes_may_remain", "partial_state_possible")


def disconnected(exc) -> CadError | None:
    """CAD_DISCONNECTED when exc, or the error that caused it, is a lost COM connection."""
    cause = exc
    for _ in range(10):
        if cause is None:
            return None
        if getattr(cause, "hresult", None) in DISCONNECT_CODES:
            details = {key: value for key, value in (getattr(exc, "details", None) or {}).items()
                       if key != "mutation_started"}
            details.update(outcome_may_be_indeterminate=True, native_error=str(cause)[:500],
                           hint="Call get_status to attach again and see which documents are open, then check "
                                "the model before repeating the call.")
            return CadError("CAD_DISCONNECTED",
                            "SOLIDWORKS or the document closed or stopped responding during this call.", **details)
        cause = cause.__cause__
    return None


def reverted(failure, restore) -> CadError:
    """The failure of a self-guarded write after restore() put the old values back.

    restore returns whether it verified them; without that the outcome is uncertain.
    """
    rollback = {"attempted": True}
    try:
        rollback["verified"] = bool(restore())
    except Exception as exc:
        rollback.update(verified=False, error=str(exc)[:500])
    details = {**(getattr(failure, "details", None) or {}), "rollback": rollback}
    if not rollback["verified"]:
        details.update(outcome_may_be_indeterminate=True, mutation_started=True)
    return CadError(getattr(failure, "code", "NATIVE_OPERATION_FAILED"), getattr(failure, "message", str(failure)),
                    **details)


def _uncertain(failure) -> bool:
    """Whether a handler said itself that its own work may remain."""
    details = getattr(failure, "details", None) or {}
    nested = details.get("failure")
    return any(source.get(flag) is True for source in (details, nested if isinstance(nested, dict) else {})
               for flag in _UNCERTAIN)


def _same_signature(before, after) -> bool:
    if any(before[key] != after[key] for key in ("features", "native_errors", "configuration")):
        return False
    old, new = before["volume_mm3"], after["volume_mm3"]
    if old is None or new is None:
        return old is new
    return math.isclose(new, old, rel_tol=1e-9, abs_tol=1e-6)


def _path_key(document) -> str:
    return os.path.normcase(str(document.GetPathName()))


def _held_paths(document) -> set[str]:
    """Paths of the documents that an open assembly or drawing keeps loaded.

    A suppressed or lightweight component, and a view without its model, keep nothing.
    """
    kind = int(document.GetType())
    if kind == 2:
        components = binding.wrap(document, "IAssemblyDoc").GetComponents(False) or ()
        if not isinstance(components, (list, tuple)) or len(components) > 10000:
            raise CadError("COMPONENT_INVENTORY_INVALID", "Cannot verify retained source references.")
        components = (binding.wrap(component, "IComponent2") for component in components)
        holders = (component for component in components if component.GetModelDoc2() is not None)
    elif kind == 3:
        views = (binding.wrap(view, "IView").ReferencedDocument
                 for sheet in binding.wrap(document, "IDrawingDoc").GetViews() or () for view in sheet)
        holders = (binding.wrap(model, "IModelDoc2") for model in views if model is not None)
    else:
        return set()
    return {_path_key(holder) for holder in holders} - {""}


def same_object(first, second) -> bool:
    if first is None or second is None:
        return first is second
    try:
        return getattr(first, "_oleobj_", first) == getattr(second, "_oleobj_", second)
    except Exception as exc:
        # A closed native document can leave a disconnected Python proxy.
        # Comparing IUnknown identities may itself call QueryInterface.
        if getattr(exc, "hresult", None) in DISCONNECT_CODES:
            return False
        raise


def feature_walk(model):
    """Bounded native traversal, including absorbed sketches exactly once."""
    seen, stack = set(), [binding.wrap(model.FirstFeature(), "IFeature")]
    while stack:
        feature = stack.pop()
        if feature is None:
            continue
        key = (str(feature.Name), str(feature.GetTypeName2()))
        if key in seen:
            continue
        if len(seen) >= 10000:
            raise CadError("FEATURE_TRAVERSAL_LIMIT", "Native feature inventory exceeds its traversal limit.")
        seen.add(key)
        next_feature = binding.wrap(feature.GetNextFeature(), "IFeature")
        if next_feature is not None:
            stack.append(next_feature)
        child = binding.wrap(feature.GetFirstSubFeature(), "IFeature")
        siblings = set()
        while child is not None:
            child_key = (str(child.Name), str(child.GetTypeName2()))
            if child_key in siblings:
                raise CadError("FEATURE_TRAVERSAL_CYCLE", "Native subfeature inventory contains a cycle.")
            siblings.add(child_key)
            stack.append(child)
            child = binding.wrap(child.GetNextSubFeature(), "IFeature")
        yield feature


class NativeSession:
    def __init__(self, app=None):
        self._owner = threading.get_ident()
        self._sw, self._model = app, None
        self._documents_rights = []
        self._topology_cache = {}
        self.selection_tolerance_mm = 0.05
        self.last_receipt = None
        # The checkpoint opened by live.begin_group that further edits join.
        self.group = None
        # Preferences a crashed session left changed are restored once per
        # attached application; a failure is reported, never fatal.
        self._preferences_checked = False
        self.preference_restore_error = None

    @property
    def _mod(self):
        return binding.module()

    def _check_thread(self):
        if threading.get_ident() != self._owner:
            raise CadError("WRONG_COM_THREAD", "Native CAD access must stay on its owning STA worker.")

    def attach(self, *, launch=False):
        self._check_thread()
        if self._sw is not None:
            return self._sw
        if os.name != "nt":
            if launch:
                raise CadError("NATIVE_UNAVAILABLE", "SOLIDWORKS COM requires Windows.")
            return None
        import win32com.client
        try:
            raw = win32com.client.GetActiveObject("SldWorks.Application")
        except Exception:
            if not launch:
                processes = dialogs.find_solidworks_processes()
                if processes:
                    raise CadError(
                        "SOLIDWORKS_NOT_ATTACHABLE",
                        "SOLIDWORKS is running but cannot be reached: it is still starting or closing, or it and "
                        "this server run at different privilege levels (one of them as administrator).",
                        process_ids=[process["pid"] for process in processes], mutation_started=False) from None
                return None
            raw = win32com.client.Dispatch("SldWorks.Application")
        self._sw = binding.wrap(raw, "ISldWorks")
        return self._sw

    def _reattach_if_gone(self):
        self._check_thread()
        if self._sw is not None:
            try:
                self._sw.RevisionNumber()
                return
            except Exception as exc:
                # Do not reinterpret a busy/hung COM application as a license to
                # start another instance. Only a disconnected object is retired.
                if getattr(exc, "hresult", None) not in DISCONNECT_CODES:
                    raise
                self._sw, self._model = None, None
                self._preferences_checked = False
                self._documents_rights.clear()
                self._topology_cache.clear()
        self.attach()

    def _ensure(self):
        self._check_thread()
        if self._sw is None:
            self.attach()
        if self._sw is None:
            raise CadError("NOT_CONNECTED", "Start SOLIDWORKS, then call get_status to attach to it.")
        if not self._preferences_checked:
            self._preferences_checked = True
            try:
                preference_guard.restore_pending(self._sw)
                self.preference_restore_error = preference_guard.unrestored(self._sw)
            except Exception as exc:
                self.preference_restore_error = str(exc)
        return self._sw

    def _open_documents(self):
        app = self._ensure()
        raw = app.GetDocuments() or ()
        if not isinstance(raw, (tuple, list)) or len(raw) > 10000:
            raise CadError("DOCUMENT_INVENTORY_INVALID", "Native document inventory is unavailable or oversized.")
        return [binding.wrap(document, "IModelDoc2") for document in raw]

    def remember(self, model, *, editable=False, opened=False, created=False):
        """Add rights to a document; none is ever taken back.

        created marks a document this server made, whose unsaved state is not the user's work.
        """
        self._check_thread()
        for record in self._documents_rights:
            if same_object(record["model"], model):
                record.update(editable=record["editable"] or editable, opened=record["opened"] or opened,
                              created=record.get("created", False) or created)
                return
        self._documents_rights.append({"model": model, "editable": editable, "opened": opened,
                                       "created": created})

    def rights(self, model):
        self._check_thread()
        for record in self._documents_rights:
            if same_object(record["model"], model):
                record.setdefault("created", False)
                return record
        return {"editable": False, "opened": False, "created": False}

    def forget(self, model):
        """Retire ownership before CloseDoc can invalidate its COM proxies."""
        self._check_thread()
        self._documents_rights = [record for record in self._documents_rights
                                 if not same_object(record["model"], model)]

    def drop_target(self):
        """Forget a target whose native document is gone, without calling its proxy."""
        self._check_thread()
        self._documents_rights = [record for record in self._documents_rights if record["model"] is not self._model]
        self._model = None
        self._topology_cache = {}

    def _kept_by(self, documents, hidden) -> set[str]:
        """Paths of the documents that the given ones keep loaded, directly or through a hidden assembly."""
        paths, pending = set(), list(documents)
        while pending:
            try:
                held = _held_paths(pending.pop()) - paths
            except Exception:
                continue  # What it holds is then protected like any other hidden document.
            paths |= held
            pending += [doc for doc in hidden if _path_key(doc) in held]
        return paths

    def _hidden_with(self, model, others) -> tuple[set[str], list]:
        """Paths that other documents keep loaded, and the hidden documents that close with model.

        SOLIDWORKS unloads the hidden models of a closing assembly or drawing together with it.
        """
        hidden = [doc for doc in others if not doc.Visible]
        if not hidden:
            return set(), []
        own = self._kept_by([model], hidden)
        # Another document can keep model itself loaded, and with it everything that model uses.
        kept = self._kept_by([doc for doc in others if _path_key(doc) not in own or doc.Visible], [*hidden, model])
        return kept, [doc for doc in hidden if _path_key(doc) in own - kept]

    def unsaved_parts(self, model) -> list[str]:
        """Titles of the hidden documents with unsaved changes that would close with model."""
        if int(model.GetType()) not in (2, 3):
            return []
        others = [doc for doc in self._open_documents() if not same_object(doc, model)]
        # The file of an assembly contains its virtual parts, and SOLIDWORKS marks it as changed with them.
        return [str(doc.GetTitle()) for doc in self._hidden_with(model, others)[1]
                if bool(doc.GetSaveFlag()) and f"{os.sep}VC~~{os.sep}" not in str(doc.GetPathName())]

    def close_document(self, model, *, allow_referenced_hidden=False):
        """Close one document; hidden ones stay loaded, except the models that only this one uses."""
        self._check_thread()
        app = self._ensure()
        title, path = str(model.GetTitle()), str(model.GetPathName())
        others = [doc for doc in self._open_documents() if not same_object(doc, model)]
        kept, leaving = self._hidden_with(model, others)
        others = [doc for doc in others if not any(doc is part for part in leaving)]
        visibility = [(doc, bool(doc.Visible)) for doc in others]
        app_visible = getattr(app, "Visible", None)
        user_control = getattr(app, "UserControl", None)
        frame = binding.wrap(app.Frame(), "IFrame") if app_visible is False and callable(getattr(app, "Frame", None)) else None
        frame_invisible = bool(frame.KeepInvisible) if frame is not None else None
        original_rights = [(doc, dict(self.rights(doc))) for doc in (model, *leaving)]
        was_target = same_object(model, self._model)
        changed, failure, restoration_errors, forgotten = [], None, [], False
        retained = False
        try:
            if frame is not None and not frame_invisible:
                frame.KeepInvisible = True
                if not bool(frame.KeepInvisible):
                    raise CadError("FRAME_VISIBILITY_UNVERIFIED", "Cannot keep the original hidden application frame protected.")
            # CloseDoc also closes *all* non-active hidden documents. Protect
            # their UI lifetime first, regardless of this session's edit rights.
            # An assembly or drawing that stays open keeps its own models, and
            # showing each of them could open hundreds of windows.
            for doc in (doc for doc, visible in visibility if not visible):
                if not kept or _path_key(doc) not in kept:
                    changed.append(doc)
                    doc.Visible = True
                    if not bool(doc.Visible):
                        raise CadError("DOCUMENT_VISIBILITY_UNVERIFIED", "Cannot protect another hidden document before closing.")
            forgotten = True
            for doc in (model, *leaving):
                self.forget(doc)
            app.CloseDoc(title)
            remaining = self._open_documents()
            matches = [doc for doc in remaining if str(doc.GetTitle()) == title and str(doc.GetPathName()) == path]
            if matches:
                # Closing the window of a model that an assembly or drawing uses
                # leaves its data loaded. Accept this only with an actual
                # reference and hidden native window, never a generic bypass.
                referenced = False
                if allow_referenced_hidden and path and len(matches) == 1 and not bool(matches[0].Visible):
                    referenced = os.path.normcase(path) in self._kept_by(others, [])
                if not referenced:
                    raise CadError("DOCUMENT_CLOSE_UNVERIFIED", "The requested document remains open.")
                retained = True
            if any(not any(same_object(doc, current) for current in remaining) for doc in others):
                raise CadError("FOREIGN_DOCUMENT_CLOSED", "Another native document disappeared during CloseDoc.",
                               outcome_may_be_indeterminate=True)
            if was_target:
                self._model = None
        except Exception as exc:
            failure = exc
            for doc, rights in original_rights if forgotten else ():
                if not rights["editable"] and not rights["opened"]:
                    continue
                try:
                    survivor = next((open_ for open_ in self._open_documents() if same_object(open_, doc)), None)
                    if survivor is not None:
                        self.remember(survivor, editable=rights["editable"], opened=rights["opened"],
                                      created=rights["created"])
                        if "history" in rights:
                            self.rights(survivor)["history"] = rights["history"]
                except Exception:
                    pass
        finally:
            for doc in reversed(changed):
                try:
                    doc.Visible = False
                    if bool(doc.Visible):
                        raise RuntimeError("native visibility readback mismatch")
                except Exception as exc:
                    restoration_errors.append(str(exc))
            if frame is not None:
                try:
                    if bool(frame.KeepInvisible) != frame_invisible:
                        frame.KeepInvisible = frame_invisible
                    if bool(frame.KeepInvisible) != frame_invisible:
                        raise RuntimeError("native frame visibility readback mismatch")
                except Exception as exc:
                    restoration_errors.append(str(exc))
            if app_visible is not None:
                try:
                    if bool(app.Visible) != bool(app_visible):
                        if not app_visible and user_control is True:
                            # Visible=False alone cannot hide a user-controlled
                            # application; this native property retains control.
                            app.UserControlBackground = True
                            deadline = time.monotonic() + .25
                            while bool(app.Visible) != bool(app_visible):
                                remaining_time = deadline - time.monotonic()
                                if remaining_time <= 0:
                                    break
                                time.sleep(min(.02, remaining_time))
                        else:
                            app.Visible = app_visible
                    # Reassigning an already-selected background-control mode
                    # can leave the independent visibility flag unchanged.
                    if bool(app.Visible) != bool(app_visible):
                        app.Visible = app_visible
                    if not app_visible and user_control is True and bool(app.Visible):
                        # The retained local app proxy keeps the application
                        # alive while this synchronous three-setter sequence
                        # briefly satisfies Visible=False's control contract.
                        # Do not close documents or wait while control is off.
                        try:
                            app.UserControlBackground = False
                            if bool(app.UserControl):
                                raise RuntimeError("native background control could not be temporarily released")
                            app.Visible = False
                        finally:
                            app.UserControlBackground = True
                except Exception as exc:
                    restoration_errors.append(str(exc))
                # Always inspect the final control state, including when a
                # visibility setter or the control-restoration setter raised.
                try:
                    if bool(app.Visible) != bool(app_visible):
                        raise RuntimeError(f"native application visibility expected {bool(app_visible)!r}, actual {bool(app.Visible)!r}")
                except Exception as exc:
                    restoration_errors.append(str(exc))
                if user_control is not None:
                    try:
                        if bool(app.UserControl) != bool(user_control):
                            raise RuntimeError(f"native application user-control expected {bool(user_control)!r}, actual {bool(app.UserControl)!r}")
                    except Exception as exc:
                        restoration_errors.append(str(exc))
            # Later application/frame setters can affect document windows too.
            # Validate the complete final state, not only intermediate writes.
            for doc, visible in visibility:
                try:
                    if bool(doc.Visible) != visible:
                        raise RuntimeError("native final document visibility readback mismatch")
                except Exception as exc:
                    restoration_errors.append(str(exc))
            if frame is not None:
                try:
                    if bool(frame.KeepInvisible) != frame_invisible:
                        raise RuntimeError("native final frame visibility readback mismatch")
                except Exception as exc:
                    restoration_errors.append(str(exc))
            if restoration_errors:
                raise CadError("DOCUMENT_VISIBILITY_RESTORATION_FAILED", "; ".join(restoration_errors),
                               failure=str(failure) if failure else None, outcome_may_be_indeterminate=True)
        if failure:
            raise failure
        return {"closed": title, "ui_closed": True, "model_data_retained": retained,
                "native_window_hidden": True if retained else None,
                "other_documents_preserved": len(others), "visibility_restored": True}

    def _require_model(self):
        app = self._ensure()
        active = binding.wrap(app.ActiveDoc, "IModelDoc2")
        if active is None:
            raise CadError("NO_ACTIVE_DOCUMENT", "An active part, assembly or drawing is required.")
        if self._model is None:
            self._model = active
        elif not same_object(self._model, active):
            raise CadError("ACTIVE_DOCUMENT_CHANGED", "The active CAD document changed; explicitly activate the intended target.")
        return self._model

    def _require_part(self):
        model = self._require_model()
        if int(model.GetType()) != 1:
            raise CadError("PART_REQUIRED", "This operation requires a native part document.")
        return model

    def _require_assembly(self):
        model = self._require_model()
        if int(model.GetType()) != 2:
            raise CadError("ASSEMBLY_REQUIRED", "This operation requires a native assembly document.")
        return binding.wrap(model, "IAssemblyDoc")

    def _require_editable(self):
        model = self._require_model()
        if not self.rights(model)["editable"]:
            raise CadError("DOCUMENT_NOT_AUTHORIZED", "For an existing document, call activate_document with allow_edit=true before modeling.")
        self._refuse_uneditable(model)
        return model

    @staticmethod
    def _refuse_uneditable(model):
        """Refuse a document whose own state forbids an edit, whoever has the rights."""
        if model.IsOpenedReadOnly() or model.IsOpenedViewOnly():
            raise CadError("DOCUMENT_READ_ONLY", "The active model is read-only or view-only.")
        if model.GetActiveSketch2() is not None:
            raise CadError("USER_SKETCH_ACTIVE", "Finish the existing sketch before starting a separate modeling operation.")
        if not model.IsEditingSelf():
            raise CadError("IN_CONTEXT_EDIT_ACTIVE", "Finish the in-context edit before changing the target document.")

    def find_feature(self, name):
        if not isinstance(name, str) or not name:
            raise CadError("INVALID_REFERENCE", "An exact nonempty feature name is required.")
        values = [feature for feature in feature_walk(self._require_model()) if str(feature.Name) == name]
        if len(values) != 1:
            raise CadError("FEATURE_NOT_UNIQUE", f"Expected one native feature named {name!r}; found {len(values)}.")
        return values[0]

    def resolve_plane(self, name="front"):
        if not isinstance(name, str) or not name:
            raise CadError("INVALID_PLANE", "A native plane alias or exact feature name is required.")
        aliases = {"front": 0, "top": 1, "right": 2}
        if name.lower() in aliases:
            model = self._require_model()
            planes = [feature for feature in feature_walk(model) if str(feature.GetTypeName2()) == "RefPlane"]
            index = aliases[name.lower()]
            if len(planes) <= index:
                raise CadError("PLANE_NOT_FOUND", "The native template does not expose three reference planes.")
            return planes[index]
        return self.find_feature(name)

    def resolve_face(self, reference, point_mm=None, component=None):
        from .topology import resolve
        return resolve(self, reference, "face", component=component, point_mm=point_mm)

    def resolve_edges(self, edges=None, **filters):
        from .topology import resolve_edges
        return resolve_edges(self, edges, **filters)

    def select(self, entity, mark=0, append=False):
        if entity is None:
            raise CadError("ENTITY_NOT_FOUND", "Cannot select a missing native entity.")
        if not any(hasattr(entity, method) for method in ("Select4", "Select2", "Select")):
            entity = binding.wrap(entity, "IEntity")
        if hasattr(entity, "Select4"):
            manager = binding.wrap(self._require_model().SelectionManager, "ISelectionMgr")
            data = binding.wrap(manager.CreateSelectData(), "ISelectData")
            data.Mark = int(mark)
            selected = entity.Select4(bool(append), data)
        elif hasattr(entity, "Select2"):
            selected = entity.Select2(bool(append), int(mark))
        else:
            selected = entity.Select(bool(append))
        if selected is False:
            raise CadError("NATIVE_SELECTION_FAILED", "SOLIDWORKS refused the requested native entity selection.")
        return True

    def _command_in_progress(self, value):
        self._check_thread()
        if self._sw is None:
            return None
        previous = bool(self._sw.CommandInProgress)
        if value is None or previous == value:
            return None
        try:
            self._sw.CommandInProgress = bool(value)
            if bool(self._sw.CommandInProgress) != bool(value):
                raise CadError("COMMAND_MODE_UNVERIFIED", "Native command mode did not retain its requested state.")
        except Exception as exc:
            restored = False
            try:
                self._sw.CommandInProgress = previous
                restored = bool(self._sw.CommandInProgress) == previous
            except Exception:
                pass
            raise CadError("COMMAND_MODE_SETUP_FAILED", str(exc), restoration_verified=restored,
                           outcome_may_be_indeterminate=not restored) from exc
        return previous

    @contextmanager
    def _quiet_ui(self):
        saved = []
        model = self._model
        try:
            if model is not None:
                for target, attribute in ((binding.wrap(model.ActiveView, "IModelView"), "EnableGraphicsUpdate"),
                                          (binding.wrap(model.FeatureManager, "IFeatureManager"), "EnableFeatureTree")):
                    if target is not None:
                        previous = bool(getattr(target, attribute))
                        saved.append((target, attribute, previous))
                        setattr(target, attribute, False)
            yield
        finally:
            errors = []
            for target, attribute, previous in reversed(saved):
                try:
                    setattr(target, attribute, previous)
                    if bool(getattr(target, attribute)) != previous:
                        raise RuntimeError("readback mismatch")
                except Exception as exc:
                    errors.append(f"{attribute}: {exc}")
            if errors:
                raise CadError("UI_RESTORATION_FAILED", "; ".join(errors), outcome_may_be_indeterminate=True)

    def _snapshot(self, model):
        if model is None:
            return None
        native_features = list(feature_walk(model))
        features = [(str(item.Name), str(item.GetTypeName2())) for item in native_features]
        native_errors = set()
        for item in native_features:
            code, warning = item.GetErrorCode2()
            if code and not warning:
                native_errors.add((str(item.Name), str(item.GetTypeName2()), int(code)))
        volume = self._volume(model)
        return {**self._selection_snapshot(model), "features": features, "native_errors": native_errors,
                "volume_mm3": volume, "configuration": str(model.GetActiveConfiguration().Name)}

    @staticmethod
    def _volume(model) -> float | None:
        """Solid volume in mm3, 0 without a body and None when it cannot be measured."""
        from ..design_validation import _Reader
        try:
            if int(model.GetType()) == 1 and not binding.wrap(model, "IPartDoc").GetBodies2(0, False):
                return 0.0
            return _Reader(model).mass()["volume_mm3"]
        except Exception:
            return None

    @staticmethod
    def _selection_snapshot(model):
        """What _restore_selection needs to select the same entities again."""
        manager = binding.wrap(model.SelectionManager, "ISelectionMgr")
        count = int(manager.GetSelectedObjectCount2(-1))
        if not 0 <= count <= 10000:
            raise CadError("SELECTION_INVENTORY_INVALID", "Native selection inventory is oversized or invalid.")
        return {"model": model, "selection": [
            (manager.GetSelectedObject6(index, -1), int(manager.GetSelectedObjectMark(index)))
            for index in range(1, count + 1)]}

    def _restore_selection(self, snapshot):
        if snapshot is None:
            return
        model = snapshot["model"]
        model.ClearSelection2(True)
        manager = binding.wrap(model.SelectionManager, "ISelectionMgr")
        for entity, mark in snapshot["selection"]:
            if entity is None:
                raise CadError("SELECTION_RESTORATION_FAILED", "A previously selected entity no longer exists.")
            count = manager.AddSelectionListObject(entity, None)
            if not count:
                raise CadError("SELECTION_RESTORATION_FAILED", "Native selection-list restoration was refused.")
            index = int(manager.GetSelectedObjectCount2(-1))
            retained = manager.SetSelectedObjectMark(index, mark, 0)
            if retained is False or int(manager.GetSelectedObjectMark(index)) != mark:
                raise CadError("SELECTION_RESTORATION_FAILED", "Native selection marks could not be restored.")

    @staticmethod
    def _update_stamp(model):
        try:
            return int(model.GetUpdateStamp())
        except Exception:
            return None  # An unreadable stamp never proves that nothing changed.

    def _unchanged(self, model, snapshot, stamp) -> bool:
        if snapshot is None or stamp is None or self._update_stamp(model) != stamp:
            return False
        try:
            return _same_signature(snapshot, self._snapshot(model))
        except Exception:
            return False

    def _postconditions(self, model, before) -> list[tuple[str, str]]:
        """Names and types of the features after a healthy edit."""
        if not same_object(binding.wrap(self._ensure().ActiveDoc, "IModelDoc2"), model):
            raise CadError("ACTIVE_DOCUMENT_CHANGED", "The active target changed during native execution.",
                           outcome_may_be_indeterminate=True)
        errors, rows = [], []
        previous_errors = before.get("native_errors", set()) if before else set()
        for feature in feature_walk(model):
            rows.append((str(feature.Name), str(feature.GetTypeName2())))
            code, warning = feature.GetErrorCode2()
            if code and not warning and (str(feature.Name), str(feature.GetTypeName2()), int(code)) not in previous_errors:
                errors.append({"name": str(feature.Name), "native_code": int(code)})
        if errors:
            raise CadError("CAD_POSTCONDITION_FAILED", "New native feature errors were reported.", broken_features=errors)
        return rows

    def _run_self_guarded(self, name, function, args, kwargs):
        """These tools check and undo their own writes; the edit history needs the state around them."""
        action = kwargs.get("action", args[0] if args else None)
        if name == "rebuild" or action in (None, "get", "list"):
            return function(*args, **kwargs)
        from . import live
        before = live.observe(self)
        value = function(*args, **kwargs)
        if isinstance(value, dict) and value.get("ok") is True:
            live.record(self, name, self._model, before, value)
        return value

    def run_guarded(self, function, *args, **kwargs):
        """Record a native undo unit and keep restoration inside STA ownership."""
        self._check_thread()
        name = getattr(function, "__name__", "native_operation")
        if name in SELF_GUARDED:
            return self._run_self_guarded(name, function, args, kwargs)
        if name in DOCUMENT_OPERATIONS or name in READ_ONLY:
            return function(*args, **kwargs)
        model = self._require_editable()
        original_command = self._command_in_progress(True)
        snapshot, extension, recording, finished = None, None, False, False
        failure, value, rows = None, None, None
        stamp, unchanged = None, False
        receipt = {"operation": name, "native_engine": ENGINE_ID, "undo_recorded": False,
                   "rollback": {"attempted": False}}
        try:
            snapshot = self._snapshot(model)
            extension = binding.wrap(model.Extension, "IModelDocExtension")
            extension.StartRecordingUndoObject()
            recording = True
            stamp = self._update_stamp(model)
            with self._quiet_ui():
                value = function(*args, **kwargs)
                if not isinstance(value, dict) or value.get("ok") is not True:
                    raise CadError("NATIVE_OPERATION_FAILED", "Native handler did not report verified success.", failure=value)
                rows = self._postconditions(model, snapshot)
        except Exception as exc:
            failure = exc
        finally:
            try:
                target_retained = same_object(binding.wrap(self._sw.ActiveDoc, "IModelDoc2"), model)
            except Exception:
                target_retained = False
            receipt["active_target_retained"] = target_retained
            if not target_retained:
                failure = failure or CadError("ACTIVE_DOCUMENT_CHANGED", "The native target is no longer active.",
                                               outcome_may_be_indeterminate=True)
            if recording:
                try:
                    finished = bool(extension.FinishRecordingUndoObject2("PRO " + uuid4().hex[:12], False))
                    receipt["undo_recorded"] = finished
                    if not finished:
                        receipt["warning"] = "Native undo unit unavailable; successful native readback is not a rollback assurance."
                except Exception as exc:
                    failure = failure or CadError("UNDO_RECORD_FINISH_FAILED", str(exc), outcome_may_be_indeterminate=True)
            if failure is not None and recording and target_retained:
                # EditUndo2 after an edit that never happened could take back
                # the user's own last step instead.
                unchanged = self._unchanged(model, snapshot, stamp)
            if unchanged:
                receipt["rollback"]["not_needed"] = True
            elif failure is not None and recording and finished and target_retained:
                receipt["rollback"]["attempted"] = True
                try:
                    model.EditUndo2(1)
                    after = self._snapshot(model)
                    verified = snapshot["volume_mm3"] is not None and _same_signature(snapshot, after)
                    receipt["rollback"].update(verified=bool(verified), scope="native undo plus feature/configuration/volume signature")
                except Exception as exc:
                    receipt["rollback"].update(verified=False, error=str(exc))
            try:
                if target_retained:
                    self._restore_selection(snapshot)
                    receipt["selection_restored"] = True
                else:
                    receipt["selection_restored"] = False
                    receipt["selection_restore_skipped"] = "Active target changed; foreign document was preserved."
            except Exception as exc:
                # The edit itself stands, so a lost selection is only a warning.
                receipt.update(selection_restored=False, selection_restoration_error=str(exc))
                receipt.setdefault("warnings", []).append("selection_not_restored")
            if original_command is not None:
                try:
                    self._command_in_progress(original_command)
                except Exception as exc:
                    receipt["command_restoration_error"] = str(exc)
                    failure = failure or exc
            self.last_receipt = receipt
            self._topology_cache = {}
        if failure is not None:
            if unchanged and not _uncertain(failure):
                state = {"mutation_started": False}
            elif receipt["rollback"].get("verified"):
                state = {}
            else:
                state = {"outcome_may_be_indeterminate": True}
                if recording and not unchanged:
                    # Said outright, or a code such as DOCUMENT_NOT_AUTHORIZED reads as harmless.
                    state["mutation_started"] = True
            if isinstance(failure, CadError):
                failure.details.update(state, native_receipt=receipt)
                raise failure
            frames = [{"file": frame.filename.replace("\\", "/").rsplit("/", 1)[-1],
                       "function": frame.name, "line": frame.lineno}
                      for frame in traceback.extract_tb(failure.__traceback__)[-6:]]
            raise CadError("NATIVE_OPERATION_FAILED", str(failure), native_receipt=receipt, native_trace=frames,
                           **state) from failure
        from . import live
        checkpoint = live.record(self, name, model, snapshot, value, rows=rows)
        if checkpoint is not None:
            receipt["checkpoint"] = checkpoint
        return {**value, "native_receipt": receipt}

    def feature_result(self, feature, name=None, **extra):
        feature = binding.wrap(feature, "IFeature")
        if feature is None:
            raise CadError("FEATURE_CREATION_FAILED", "The native feature operation returned no feature.")
        if name:
            feature.Name = str(name)
        code, warning = feature.GetErrorCode2()
        if code and not warning:
            raise CadError("FEATURE_CREATION_FAILED", "The created feature reports a native rebuild error.",
                           feature=str(feature.Name), native_code=int(code))
        result = {"ok": True, "feature": str(feature.Name), "feature_type": str(feature.GetTypeName2()), **extra}
        try:
            result.update(self.get_mass_properties())
        except Exception as exc:
            if getattr(exc, "code", None) not in UNMEASURABLE_CODES:
                raise
            result["measurement_warning"] = str(exc)
        return result

    def invoke(self, name, arguments):
        self._check_thread()
        started = time.perf_counter()
        try:
            if name not in OFFLINE:
                self._reattach_if_gone()
            function = getattr(self, name)
            if name in READ_ONLY or name in OFFLINE or name in DOCUMENT_OPERATIONS:
                result = function(**arguments)
            else:
                result = self.run_guarded(function, **arguments)
            if not isinstance(result, dict):
                raise CadError("NATIVE_RESULT_INVALID", "Native operations must return structured evidence.")
        except Exception as exc:
            result = self._failed(exc)
        return {**result, "native_engine": ENGINE_ID, "native_duration_ms": round((time.perf_counter() - started) * 1000, 3)}

    @staticmethod
    def _failed(exc):
        exc = disconnected(exc) or exc
        if isinstance(exc, CadError):
            return exc.result()
        frames = [{"file": frame.filename.replace("\\", "/").rsplit("/", 1)[-1],
                   "function": frame.name, "line": frame.lineno}
                  for frame in traceback.extract_tb(exc.__traceback__)[-6:]]
        return {"ok": False, "code": "NATIVE_API_ERROR", "error": f"{type(exc).__name__}: {str(exc)[:1000]}",
                "native_trace": frames}

    def __getattr__(self, name):
        if name not in contracts():
            raise AttributeError(name)
        implementation = handler(name)
        @wraps(implementation)
        def method(session, *args, **kwargs):
            return implementation(session, *args, **kwargs)
        method.__name__ = name
        return MethodType(method, self)

    def dispose(self):
        self._check_thread()
        self._topology_cache.clear()
        self._documents_rights.clear()
        self._model, self._sw, self.group = None, None, None
        self._preferences_checked = False
