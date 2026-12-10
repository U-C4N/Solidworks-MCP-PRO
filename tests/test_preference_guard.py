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
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"10": True}}
    guard.clear(10)
    assert not guard.state_path().exists()
    guard.clear(10)
    assert not guard.state_path().exists()


def test_mark_merges_and_clear_keeps_other_entries():
    guard.mark(10, True)
    guard.mark(11, False)
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"10": True, "11": False}}
    guard.clear(10)
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"11": False}}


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
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"10": True}}


def test_dimension_input_marks_while_disabled_and_clears_after_verified_restore():
    app = App({10: True})
    with g._dimension_input(Session(app)):
        assert app.toggles[10] is False
        assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"10": True}}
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
    assert json.loads(guard.state_path().read_text(encoding="utf-8")) == {"toggles": {"10": True}}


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
