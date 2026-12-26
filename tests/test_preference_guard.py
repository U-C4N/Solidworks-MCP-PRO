import json

import pytest

from solidworks_mcp_pro.native import geometry as g
from solidworks_mcp_pro.native import preference_guard as guard
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession


class App:
    """Fake ISldWorks preference surface; `sticky` toggles ignore writes."""

    def __init__(self, toggles=None, sticky=()):
        self.toggles = dict(toggles or {})
        self.sticky = set(sticky)
        self.writes = []

    def GetUserPreferenceToggle(self, index):
        return self.toggles.get(index, False)

    def SetUserPreferenceToggle(self, index, value):
        self.writes.append((index, value))
        if index not in self.sticky:
            self.toggles[index] = value


class Session:
    def __init__(self, app):
        self.app = app

    def _ensure(self):
        return self.app


def recorded():
    return [(entry["kind"], entry["id"], entry["original"]) for entry in guard.pending()]


def test_state_path_uses_the_isolated_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_PRO_STATE_DIR", str(tmp_path / "state"))
    assert guard.state_path() == tmp_path / "state" / "pending-preferences.json"


def test_state_path_falls_back_to_local_app_data_then_home(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_STATE_DIR")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert guard.state_path() == tmp_path / "local" / "solidworks-mcp-pro" / "pending-preferences.json"
    monkeypatch.delenv("LOCALAPPDATA")
    monkeypatch.setattr(guard.Path, "home", classmethod(lambda cls: tmp_path / "home"))
    assert guard.state_path() == tmp_path / "home" / ".solidworks-mcp-pro" / "pending-preferences.json"


def test_mark_writes_and_clear_deletes_the_marker():
    guard.mark(10, True)
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {
        "version": 2, "entries": [{"kind": "toggle", "id": 10, "original": True, "revision": None}]}
    guard.clear(10)
    assert not guard.state_path().exists()
    guard.clear(10)
    assert not guard.state_path().exists()


def test_mark_merges_and_clear_keeps_other_entries():
    guard.mark(10, True)
    guard.mark(11, False)
    assert recorded() == [("toggle", 10, True), ("toggle", 11, False)]
    guard.clear(10)
    assert recorded() == [("toggle", 11, False)]


def test_restore_pending_restores_and_removes_the_marker():
    guard.mark(10, True)
    app = App({10: False})
    assert guard.restore_pending(app) == [10]
    assert app.toggles[10] is True
    assert not guard.state_path().exists()


def test_restore_pending_without_marker_does_nothing():
    app = App({10: False})
    assert guard.restore_pending(app) == []
    assert app.writes == []


def test_restore_pending_tolerates_a_corrupt_marker():
    path = guard.state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    app = App({10: False})
    assert guard.restore_pending(app) == []
    assert app.writes == []


def test_restore_pending_keeps_the_marker_when_readback_fails():
    guard.mark(10, True)
    app = App({10: False}, sticky={10})
    assert guard.restore_pending(app) == []
    assert app.toggles[10] is False
    assert recorded() == [("toggle", 10, True)]


def test_dimension_input_marks_while_disabled_and_clears_after_verified_restore():
    app = App({10: True})
    with g._dimension_input(Session(app)):
        assert app.toggles[10] is False
        assert recorded() == [("toggle", 10, True)]
    assert app.toggles[10] is True
    assert not guard.state_path().exists()


def test_dimension_input_with_prompt_already_off_writes_no_marker():
    app = App({10: False})
    with g._dimension_input(Session(app)):
        assert not guard.state_path().exists()
    assert app.writes == []


def test_dimension_input_keeps_marker_when_restore_fails():
    app = App({10: True})

    def refuse_restore(index, value):
        app.writes.append((index, value))
        if not value:
            app.toggles[index] = False
    app.SetUserPreferenceToggle = refuse_restore
    with pytest.raises(CadError) as caught:
        with g._dimension_input(Session(app)):
            pass
    assert caught.value.code == "DIMENSION_PROMPT_RESTORE_FAILED"
    assert recorded() == [("toggle", 10, True)]


def test_session_restores_a_pending_preference_once_per_application():
    guard.mark(10, True)
    app = App({10: False})
    session = NativeSession(app=app)
    assert session._ensure() is app
    assert app.toggles[10] is True and app.writes == [(10, True)]
    assert not guard.state_path().exists()
    assert session.preference_restore_error is None
    guard.mark(10, True)
    app.toggles[10] = False
    assert session._ensure() is app
    assert app.writes == [(10, True)]


def test_session_records_restore_failure_and_still_returns_the_application(monkeypatch):
    def broken(app):
        raise OSError("state folder unavailable")
    monkeypatch.setattr(guard, "restore_pending", broken)
    app = App({10: False})
    session = NativeSession(app=app)
    assert session._ensure() is app
    assert session.preference_restore_error == "state folder unavailable"


def test_retired_application_is_checked_again_after_reattach(monkeypatch):
    calls = []
    monkeypatch.setattr(guard, "restore_pending", lambda app: calls.append(app) or [])

    class Gone(App):
        def RevisionNumber(self):
            error = RuntimeError("disconnected")
            error.hresult = -2147417848
            raise error

    old, new = Gone(), App()
    session = NativeSession(app=old)
    session._ensure()
    monkeypatch.setattr(session, "attach", lambda **kw: setattr(session, "_sw", new) or new)
    session._reattach_if_gone()
    assert session._ensure() is new
    assert calls == [old, new]


class Typed:
    """Every preference kind in one application of revision 34; `dead` refuses each further write."""

    def __init__(self, values, revision="34.1.0"):
        self.values, self.revision = dict(values), revision
        self.writes, self.dead, self.stuck = 0, False, set()

    def RevisionNumber(self):
        return self.revision

    def _get(self, kind, key):
        return self.values[kind, key]

    def _set(self, kind, key, value):
        if self.dead:
            raise RuntimeError("SOLIDWORKS is gone")
        self.writes += 1
        if (kind, key) not in self.stuck:
            self.values[kind, key] = value
        return True


for _kind, _suffix in (("toggle", "Toggle"), ("integer", "IntegerValue"), ("double", "DoubleValue"),
                       ("string", "StringValue")):
    setattr(Typed, "GetUserPreference" + _suffix, lambda self, key, kind=_kind: self._get(kind, key))
    setattr(Typed, "SetUserPreference" + _suffix, lambda self, key, value, kind=_kind: self._set(kind, key, value))


VALUES = {("toggle", 1): True, ("integer", 1): 7, ("double", 2): 0.25, ("string", 28): "C:\\Çelik;D:\\x"}


def test_every_kind_is_marked_restored_and_cleared():
    app = Typed(VALUES)
    with guard.temporary(app, [(kind, key, f"{kind} {key}") for kind, key in VALUES]) as before:
        assert before == VALUES and [entry["revision"] for entry in guard.pending()] == [34] * 4
        for kind, key in VALUES:
            guard.write(app, kind, key, {"toggle": False, "integer": 1, "double": 1.5, "string": ""}[kind])
        assert app.values != VALUES
    assert app.values == VALUES and guard.pending() == []


def test_a_crash_between_two_writes_is_restored_on_the_next_attach():
    app = Typed(VALUES)
    with pytest.raises(guard.PreferenceRestoreError) as caught:
        with guard.temporary(app, [("integer", 1, "quality"), ("string", 28, "folders")]):
            guard.write(app, "integer", 1, 1)
            app.dead = True
            guard.write(app, "string", 28, "")
    assert "SOLIDWORKS is gone" in str(caught.value.failure) and "quality" in str(caught.value)
    assert recorded() == [("integer", 1, 7), ("string", 28, VALUES["string", 28])]
    app.dead = False
    session = NativeSession(app=app)
    session._ensure()
    assert app.values == VALUES and guard.pending() == [] and session.preference_restore_error is None


def test_an_error_inside_the_block_still_restores():
    app = Typed(VALUES)
    with pytest.raises(ValueError):
        with guard.temporary(app, [("double", 2, "deviation")]):
            guard.write(app, "double", 2, 9.)
            raise ValueError("export failed")
    assert app.values == VALUES and guard.pending() == []


def test_a_version_1_file_is_still_restored():
    guard.state_path().write_text(json.dumps({"toggles": {"10": True, "x": True, "11": "no"}}), encoding="utf-8")
    assert recorded() == [("toggle", 10, True)]
    app = App({10: False})
    assert guard.restore_pending(app) == [10]
    assert app.toggles[10] is True and not guard.state_path().exists()


def test_entries_of_another_major_revision_wait_for_it():
    guard.mark(1, True, revision=33)
    guard.mark(2, 0.25, "double", revision=34)
    app = Typed({("toggle", 1): False, ("double", 2): 1.0})
    session = NativeSession(app=app)
    session._ensure()
    assert app.values == {("toggle", 1): False, ("double", 2): 0.25} and recorded() == [("toggle", 1, True)]
    assert session.preference_restore_error is None
    older = Typed({("toggle", 1): False}, "33.5.0")
    assert guard.restore_pending(older) == [1] and guard.pending() == []


def test_one_failed_entry_neither_stops_the_others_nor_disappears():
    guard.mark(1, 7, "integer")
    guard.mark(28, "C:\\x", "string")
    app = Typed({("integer", 1): 1, ("string", 28): ""})
    app.stuck.add(("integer", 1))
    session = NativeSession(app=app)
    session._ensure()
    assert recorded() == [("integer", 1, 7)] and app.values["string", 28] == "C:\\x"
    assert "integer 1" in session.preference_restore_error


def test_the_first_recorded_original_stays():
    guard.mark(10, True)
    guard.mark(10, False)
    assert recorded() == [("toggle", 10, True)]
    app = App({10: False})
    with guard.temporary(app, [("toggle", 10, "prompt")]):
        pass
    assert recorded() == [("toggle", 10, True)]


@pytest.mark.parametrize("entry", [
    {"kind": "toggle", "id": "10", "original": True}, {"kind": "toggle", "id": 10, "original": 1},
    {"kind": "colour", "id": 10, "original": 1}, {"kind": "double", "id": 10, "original": "1"}, 5])
def test_malformed_entries_are_ignored(entry):
    guard.state_path().write_text(json.dumps({"version": 2, "entries": [entry]}), encoding="utf-8")
    assert guard.pending() == []


def test_a_crash_with_the_dimension_prompt_off_is_repaired_on_the_next_attach():
    app = Typed({("toggle", 10): True})
    with pytest.raises(CadError) as caught:
        with g._dimension_input(Session(app)):
            assert app.values["toggle", 10] is False
            app.dead = True
            raise RuntimeError("crash")
    assert caught.value.code == "DIMENSION_PROMPT_RESTORE_FAILED" and recorded() == [("toggle", 10, True)]
    app.dead = False
    NativeSession(app=app)._ensure()
    assert app.values["toggle", 10] is True and guard.pending() == []
