import io
import json
import sys
from pathlib import Path

import pytest

from solidworks_mcp_pro import selftest
from solidworks_mcp_pro.native.catalogue import contracts


def _check(report, name):
    return next(c for c in report["checks"] if c["name"] == name)


class FakeApp:
    def RevisionNumber(self):
        return "34.1.0"

    def GetCurrentLanguage(self):
        return "turkish"


def test_report_shape(tmp_path):
    report = selftest.run_selftest(attach=False, workspace=tmp_path)
    assert {"ok", "version", "generated_at", "checks"} <= set(report)
    for check in report["checks"]:
        assert {"name", "ok", "required", "detail"} <= set(check)
    names = {c["name"] for c in report["checks"]}
    assert {"python_version", "packages", "native_catalogue", "workspace_writable",
            "solidworks_registered", "solidworks_running"} <= names
    json.dumps(report)


def test_catalogue_and_workspace(tmp_path):
    before = sorted(tmp_path.iterdir())
    report = selftest.run_selftest(attach=False, workspace=tmp_path)
    catalogue = _check(report, "native_catalogue")
    assert catalogue["ok"] is True
    assert catalogue["detail"].split()[0] == str(len(contracts()))
    assert _check(report, "workspace_writable")["ok"] is True
    assert sorted(tmp_path.iterdir()) == before


def test_offline_skips_running(tmp_path):
    running = _check(selftest.run_selftest(attach=False, workspace=tmp_path), "solidworks_running")
    assert running["ok"] is False
    assert running["required"] is False
    assert running["detail"] == "skipped"


def test_fake_app_reports_revision_and_language(tmp_path):
    report = selftest.run_selftest(attach=True, app_factory=FakeApp, workspace=tmp_path)
    running = _check(report, "solidworks_running")
    assert running["ok"] is True
    assert "34.1.0" in running["detail"]
    assert "turkish" in running["detail"]


def test_raising_factory_does_not_change_overall_ok(tmp_path):
    def boom():
        raise RuntimeError("no instance")

    good = selftest.run_selftest(attach=True, app_factory=FakeApp, workspace=tmp_path)
    bad = selftest.run_selftest(attach=True, app_factory=boom, workspace=tmp_path)
    running = _check(bad, "solidworks_running")
    assert running["ok"] is False
    assert running["required"] is False
    assert bad["ok"] == good["ok"]


def test_ok_is_and_of_required(tmp_path):
    report = selftest.run_selftest(attach=False, workspace=tmp_path)
    assert report["ok"] == all(c["ok"] for c in report["checks"] if c["required"])


@pytest.mark.skipif(sys.platform != "win32", reason="pywin32 only on Windows")
def test_default_attach_never_dispatches(tmp_path, monkeypatch):
    import win32com.client

    def no_active(*_args, **_kwargs):
        raise OSError("Operation unavailable")

    def no_dispatch(*_args, **_kwargs):
        pytest.fail("Dispatch must never be called")

    monkeypatch.setattr(win32com.client, "GetActiveObject", no_active)
    monkeypatch.setattr(win32com.client, "Dispatch", no_dispatch)
    report = selftest.run_selftest(attach=True, workspace=tmp_path)
    running = _check(report, "solidworks_running")
    assert running["ok"] is False
    assert running["required"] is False


def test_solidworks_checks_never_required(tmp_path):
    report = selftest.run_selftest(attach=True, app_factory=FakeApp, workspace=tmp_path)
    assert _check(report, "solidworks_registered")["required"] is False
    assert _check(report, "solidworks_running")["required"] is False


def test_windows_packages_optional_off_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(selftest.sys, "platform", "linux")
    report = selftest.run_selftest(attach=False, workspace=tmp_path)
    names = {c["name"]: c for c in report["checks"]}
    windows = names.get("packages_windows")
    assert windows is not None
    assert windows["required"] is False
    assert names["solidworks_registered"]["required"] is False


@pytest.mark.parametrize("ok,code", [(True, 0), (False, 1)])
def test_main_json(monkeypatch, capsys, ok, code):
    seen = {}

    def fake(*, attach=True, app_factory=None, workspace=None):
        seen["attach"] = attach
        return {"ok": ok, "version": "x", "generated_at": "t",
                "checks": [{"name": "python_version", "ok": ok, "required": True, "detail": "d"}]}

    monkeypatch.setattr(selftest, "run_selftest", fake)
    assert selftest.selftest_main(["--offline", "--json"]) == code
    data = json.loads(capsys.readouterr().out)
    assert "checks" in data
    assert seen["attach"] is False


def test_main_text(monkeypatch, capsys):
    def fake(*, attach=True, app_factory=None, workspace=None):
        return {"ok": True, "version": "x", "generated_at": "t", "checks": [
            {"name": "a", "ok": True, "required": True, "detail": "fine"},
            {"name": "b", "ok": False, "required": True, "detail": "bad"},
            {"name": "solidworks_running", "ok": False, "required": False, "detail": "skipped"}]}

    monkeypatch.setattr(selftest, "run_selftest", fake)
    assert selftest.selftest_main([]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "PASS a: fine" in out
    assert "FAIL b: bad" in out
    assert "SKIP solidworks_running: skipped" in out


def test_compatibility_doc():
    text = (Path(__file__).parents[1] / "docs" / "compatibility.md").read_text(encoding="utf-8")
    for needle in ("2027", "2026 SP4.1", "--selftest"):
        assert needle in text


def test_registration_needs_no_curver_key(tmp_path, monkeypatch):
    program = tmp_path / "SLDWORKS.exe"
    program.write_bytes(b"")
    keys = {r"SldWorks.Application\CLSID": "{1}", r"CLSID\{1}\LocalServer32": str(program),
            r"CLSID\{1}\ProgID": "SldWorks.Application.34"}
    monkeypatch.setattr(selftest.sys, "platform", "win32")
    monkeypatch.setattr(selftest, "read_registry", keys.get)
    found = _check(selftest.run_selftest(attach=False, workspace=tmp_path), "solidworks_registered")
    assert found["ok"] and "SldWorks.Application.34" in found["detail"] and found["required"] is False
    monkeypatch.setattr(selftest, "read_registry", lambda key: None)
    missing = _check(selftest.run_selftest(attach=False, workspace=tmp_path), "solidworks_registered")
    assert not missing["ok"] and missing["required"] is False


def test_text_survives_a_legacy_code_page(monkeypatch):
    raw = io.BytesIO()
    monkeypatch.setattr(selftest.sys, "stdout", io.TextIOWrapper(raw, encoding="cp1254"))
    monkeypatch.setattr(selftest, "run_selftest", lambda **_: {"ok": True, "version": "x", "generated_at": "t", "checks": [
        {"name": "workspace_writable", "ok": True, "required": True, "detail": "C:/çalışma_日本"}]})
    assert selftest.selftest_main([]) == 0
    sys.stdout.flush()
    assert "çalışma_\\u65e5\\u672c" in raw.getvalue().decode("cp1254")
