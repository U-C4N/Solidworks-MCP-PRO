"""`solidworks-mcp-pro --selftest`: an installation check report that never launches SOLIDWORKS."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from importlib import metadata
import json
import os
from pathlib import Path
import sys
import tempfile

from . import __version__

CORE_PACKAGES = ("mcp", "jsonschema", "Pillow")
WINDOWS_PACKAGES = ("pywin32", "comtypes")


def _check(name: str, ok: bool, required: bool, detail: str) -> dict:
    return {"name": name, "ok": bool(ok), "required": bool(required), "detail": str(detail)}


def _packages(names: tuple[str, ...]) -> tuple[bool, str]:
    found, missing = [], []
    for name in names:
        try:
            found.append(f"{name} {metadata.version(name)}")
        except metadata.PackageNotFoundError:
            missing.append(name)
    detail = ", ".join(found) if found else "none found"
    if missing:
        detail += "; missing: " + ", ".join(missing)
    return not missing, detail


def _python_version() -> dict:
    ok = sys.version_info >= (3, 11)
    return _check("python_version", ok, True, f"{sys.version.split()[0]} (needs >= 3.11)")


def _native_catalogue() -> dict:
    try:
        from .native.catalogue import validate_coverage
        count = len(validate_coverage())
    except Exception as exc:  # noqa: BLE001 - the report records any failure
        return _check("native_catalogue", False, True, f"{type(exc).__name__}: {exc}")
    return _check("native_catalogue", count == 88, True, f"{count} native tools (expected 88)")


def _workspace_writable(workspace: Path | None) -> dict:
    if workspace is None:
        from .storage import default_workspace
        workspace = default_workspace()
    try:
        workspace = Path(workspace)
        workspace.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(prefix=".selftest-", dir=workspace)
        try:
            os.write(fd, b"ok")
        finally:
            os.close(fd)
            os.unlink(probe)
    except OSError as exc:
        return _check("workspace_writable", False, True, f"{workspace}: {exc}")
    return _check("workspace_writable", True, True, str(workspace))


def _solidworks_registered() -> dict:
    if sys.platform != "win32":
        return _check("solidworks_registered", False, False, "not Windows; registry not available")
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"SldWorks.Application\CurVer") as key:
            value, _kind = winreg.QueryValueEx(key, "")
    except (ImportError, OSError) as exc:
        return _check("solidworks_registered", False, False, f"HKCR\\SldWorks.Application\\CurVer not found: {exc}")
    return _check("solidworks_registered", True, False, str(value))


def _default_app_factory():
    """Attach to an already running SOLIDWORKS; never launches one (no Dispatch)."""
    import win32com.client
    return win32com.client.GetActiveObject("SldWorks.Application")


def _call(app, name: str):
    member = getattr(app, name)
    return member() if callable(member) else member


def _solidworks_running(attach: bool, app_factory) -> dict:
    if not attach:
        return _check("solidworks_running", False, False, "skipped")
    factory = app_factory or _default_app_factory
    try:
        app = factory()
        revision = _call(app, "RevisionNumber")
    except Exception as exc:  # noqa: BLE001 - no running instance is a normal outcome
        return _check("solidworks_running", False, False, f"no running instance: {type(exc).__name__}: {exc}")
    detail = f"revision {revision}"
    if hasattr(app, "GetCurrentLanguage"):
        try:
            detail += f", language {_call(app, 'GetCurrentLanguage')}"
        except Exception as exc:  # noqa: BLE001
            detail += f", language unknown ({type(exc).__name__})"
    return _check("solidworks_running", True, False, detail)


def run_selftest(*, attach: bool = True, app_factory=None, workspace: Path | None = None) -> dict:
    core_ok, core_detail = _packages(CORE_PACKAGES)
    win_ok, win_detail = _packages(WINDOWS_PACKAGES)
    on_windows = sys.platform == "win32"
    if not on_windows:
        win_detail = "not needed off Windows; " + win_detail
    checks = [
        _python_version(),
        _check("packages", core_ok, True, core_detail),
        _check("packages_windows", win_ok, on_windows, win_detail),
        _native_catalogue(),
        _workspace_writable(workspace),
        _solidworks_registered(),
        _solidworks_running(attach, app_factory),
    ]
    return {
        "ok": all(c["ok"] for c in checks if c["required"]),
        "version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "checks": checks,
    }


def _label(check: dict) -> str:
    if check["ok"]:
        return "PASS"
    if not check["required"]:
        return "SKIP"
    return "FAIL"


def selftest_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="solidworks-mcp-pro --selftest",
                                     description="Check this installation without launching SOLIDWORKS.")
    parser.add_argument("--offline", action="store_true", help="do not attach to a running SOLIDWORKS")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args([] if argv is None else argv)
    report = run_selftest(attach=not args.offline)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"solidworks-mcp-pro {report['version']} selftest ({report['generated_at']})")
        for check in report["checks"]:
            print(f"{_label(check)} {check['name']}: {check['detail']}")
        print("OK" if report["ok"] else "FAILED")
    return 0 if report["ok"] else 1
