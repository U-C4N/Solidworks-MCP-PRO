"""One diagnosis of this installation, for the tool pro_doctor and for --doctor.

Each check returns None when it passes, or its problems: what is wrong, how to
fix it and who may do that. Nothing here starts SOLIDWORKS, waits for a busy CAD
worker or edits the configuration of a client. Only fix="safe" changes anything:
it restores recorded temporary preferences, creates a missing workspace folder
and writes a client snippet into the workspace.
"""
from __future__ import annotations

from dataclasses import dataclass
from difflib import get_close_matches
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import struct
import sys
import tempfile
import time
from types import SimpleNamespace
from typing import Callable

from . import __version__
from .client_snippets import SERVER_NAME
from .connection_doctor import default_client_config_paths, inspect_client_config, runtime_identity, shared_workspaces
from .native import binding, dialogs, preference_guard
from .native.errors import CadError
from .native.worker import _resolve_budget, annotate_current
from .settings import CATALOGUE, STALL_ENV, _snippets, read_settings
from .storage import CadBusyError, CadLease


CORE_PACKAGES = ("mcp", "jsonschema", "Pillow")
WINDOWS_PACKAGES = ("pywin32", "comtypes")
QUICK = ("python_64bit", "packages", "install_metadata", "sw_registered", "sw_instances", "elevation", "dialogs",
         "worker", "pending_preferences", "workspace", "attached", "active_document")
FULL = (*QUICK, "client_config", "dialog_prone_options", "default_templates", "visualize_addin", "language", "memory")
# These ask SOLIDWORKS itself, on the CAD worker and only while it is idle.
LIVE = frozenset({"attached", "active_document", "dialog_prone_options", "default_templates", "language"})
SCOPES = {"quick": QUICK, "full": FULL}
FIXES = ("none", "safe")
LIVE_SECONDS = 5.0
QUEUE_SECONDS = 0.5
# Values with which SOLIDWORKS does not stop to ask.
PROMPT_FREE = {"rebuild_error_action": "stop", "rebuild_on_load": "always", "resolve_lightweight": "always",
               "load_references": "all", "show_whats_wrong": False, "save_reminder": False,
               "sketch_on_new_part": False}
TEMPLATES = ("template_part", "template_assembly", "template_drawing")
SNIPPET_FILE = "client-snippets-doctor.md"
MEMORY_SHARE = 0.7


class _Skip(Exception):
    """The check cannot tell; the text says why."""


# Probes of this computer. Each is imported or read late, so tests replace them.

def _version(name: str) -> str | None:
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def read_registry(key: str) -> str | None:
    """The default value of a 64-bit HKEY_CLASSES_ROOT key, or None."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as handle:
            value, kind = winreg.QueryValueEx(handle, "")
        if not isinstance(value, str):
            return None
        return winreg.ExpandEnvironmentStrings(value) if kind == winreg.REG_EXPAND_SZ else value
    except (ImportError, OSError):
        return None


def _total_memory() -> int | None:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class MemoryStatus(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD)] + [
            (name, ctypes.c_ulonglong) for name in (
                "ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile", "ullTotalVirtual",
                "ullAvailVirtual", "ullAvailExtendedVirtual")]

    status = MemoryStatus()
    status.dwLength = ctypes.sizeof(status)
    return int(status.ullTotalPhys) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) else None


def _visualize_problem() -> str | None:
    try:
        from .visualize_bridge import _installed_addin_path
        _installed_addin_path()
    except Exception as exc:  # noqa: BLE001 - every failure means that rendering is not available
        return str(exc)
    return None


def _try_write(folder: Path) -> None:
    with tempfile.TemporaryFile(prefix=".doctor-", dir=folder) as stream:
        stream.write(b"ok")


@dataclass(frozen=True)
class Probes:
    bits: int = struct.calcsize("P") * 8
    windows: bool = os.name == "nt"
    version: Callable[[str], str | None] = _version
    registry: Callable[[str], str | None] = read_registry
    is_file: Callable[[str], bool] = os.path.isfile
    try_write: Callable[[Path], None] = _try_write
    processes: Callable[[], list[dict]] = lambda: dialogs.find_solidworks_processes()
    elevated: Callable[[], bool | None] = lambda: dialogs.process_elevated(os.getpid())
    dialogs: Callable[[], list[dict]] = lambda: dialogs.find_blocking_dialogs()
    client_files: Callable[[], list[Path]] = lambda: default_client_config_paths()
    visualize_problem: Callable[[], str | None] = _visualize_problem
    total_memory: Callable[[], int | None] = _total_memory


@dataclass(frozen=True)
class _Context:
    probes: Probes
    profile: str
    workspace: Path
    health: dict
    # What SOLIDWORKS answered, or the reason why it was not asked.
    live: dict | str


def _finding(check: str, severity: str, what: str, fix: str, fix_kind: str = "manual", via: dict | None = None) -> dict:
    row = {"id": check, "severity": severity, "what": " ".join(what.split())[:400], "fix": fix, "fix_kind": fix_kind}
    return row if via is None else {**row, "via": via}


# Checks without SOLIDWORKS

def missing_packages(version: Callable[[str], str | None], *, windows: bool) -> list[str]:
    return [name for name in CORE_PACKAGES + (WINDOWS_PACKAGES if windows else ()) if version(name) is None]


def _python_64bit(context):
    if context.probes.bits != 64:
        return _finding("python_64bit", "error", f"This is a {context.probes.bits}-bit Python; SOLIDWORKS needs 64-bit.",
                        "Install 64-bit Python 3.11 or newer and install this server with it.")


def _packages(context):
    missing = missing_packages(context.probes.version, windows=context.probes.windows)
    if missing:
        return _finding("packages", "error", "Missing Python packages: " + ", ".join(missing),
                        "pip install " + " ".join(missing))


def _install_metadata(context):
    installed = context.probes.version("solidworks-mcp-pro")
    if installed != __version__:
        return _finding("install_metadata", "warning", f"The installed package says {installed or 'nothing'}, the "
                        f"running code is {__version__}.", "pip install -e .")


def _server_path(command: str, is_file: Callable[[str], bool]) -> str | None:
    """The program of a LocalServer32 command, quoted or not, without its arguments."""
    quoted = re.match(r'\s*"([^"]+)"', command)
    if quoted:
        candidates = [quoted[1]]
    else:
        # An unquoted path may contain spaces, so every .exe can be its end.
        command = command.strip()
        candidates = [command[:match.end()] for match in re.finditer(r"\.exe(?=\s|$)", command, re.I)]
    return next((path for path in candidates if is_file(path)), None)


def solidworks_registration(registry: Callable[[str], str | None], is_file: Callable[[str], bool]) -> dict:
    """{ok, detail} of the COM registration; CurVer is optional and only names the version."""
    clsid = registry(r"SldWorks.Application\CLSID")
    if not clsid:
        return {"ok": False, "detail": r"HKCR\SldWorks.Application\CLSID not found"}
    command = registry(rf"CLSID\{clsid}\LocalServer32")
    if not command:
        return {"ok": False, "detail": rf"HKCR\CLSID\{clsid}\LocalServer32 not found"}
    path = _server_path(command, is_file)
    if path is None:
        return {"ok": False, "detail": f"The registered program does not exist: {command}"}
    version = registry(rf"CLSID\{clsid}\ProgID") or registry(r"SldWorks.Application\CurVer") or "SldWorks.Application"
    return {"ok": True, "detail": f"{version}, {path}"}


def _sw_registered(context):
    found = solidworks_registration(context.probes.registry, context.probes.is_file)
    if not found["ok"]:
        return _finding("sw_registered", "error", "SOLIDWORKS is not registered: " + found["detail"],
                        "Install SOLIDWORKS, or repair it with its installer.")


def _sw_instances(context):
    pids = [str(process["pid"]) for process in context.probes.processes()]
    if len(pids) > 1:
        return _finding("sw_instances", "warning", f"{len(pids)} SOLIDWORKS processes run: " + ", ".join(pids),
                        "Save your work and close all but the one you want to use.")


def _elevation(context):
    server = context.probes.elevated()
    others = {process.get("elevated") for process in context.probes.processes()} - {None}
    if server is None or not others - {server}:
        return None
    higher, lower = ("This server", "SOLIDWORKS") if server else ("SOLIDWORKS", "this server")
    return _finding("elevation", "warning", f"{higher} runs as administrator and {lower} does not, so they cannot "
                    "reach each other.", "Restart both with the same rights, best without administrator rights.")


def _dialogs(context):
    return [_finding("dialogs", "warning", f"A SOLIDWORKS dialog is open: {item['title'] or 'without a title'}",
                     "Ask the user to answer it in SOLIDWORKS.") for item in context.probes.dialogs()]


def _worker(context):
    state = context.health.get("state")
    if state == "stalled":
        return _finding("worker", "error", f"The CAD worker is stalled in {_label(context.health)} for "
                        f"{context.health.get('current_for_s') or 0:.0f} s.",
                        "Answer the open dialog in SOLIDWORKS; without one, wait or restart SOLIDWORKS.")
    if state == "closed":
        return _finding("worker", "error", "The CAD worker of this server has ended.", "Restart this server.")
    if state not in ("idle", "busy"):
        raise _Skip("this server has no CAD worker")


def _pending_preferences(context):
    entries = preference_guard.pending()
    if not entries:
        return None
    if context.health.get("state") in ("busy", "stalled"):
        # The running call may have recorded them and restores them itself.
        raise _Skip("worker busy: " + _label(context.health))
    names = ", ".join(f"{entry['kind']} {entry['id']}" for entry in entries)
    problem = context.live.get("restore_problem") if isinstance(context.live, dict) else None
    return _finding("pending_preferences", "warning", f"Temporary SOLIDWORKS options are not restored: {names}"
                    + (f" ({problem})" if problem else ""),
                    "Open the SOLIDWORKS version that was in use, then call pro_doctor with fix=safe.", "auto_safe")


def _workspace(context):
    root = context.workspace
    elsewhere = "Make it writable, or start the server with another --workspace."
    try:
        if root.is_dir():
            context.probes.try_write(root)
            return None
        parent = next((folder for folder in root.parents if folder.exists()), None)
        if not root.exists() and parent is not None and parent.is_dir() and os.access(parent, os.W_OK):
            return _finding("workspace", "warning", f"The workspace folder does not exist: {root}",
                            "Create it; pro_doctor with fix=safe does.", "auto_safe")
        problem = "it is not a folder" if root.exists() else "it cannot be created"
    except OSError as exc:
        problem = exc.strerror or type(exc).__name__
    return _finding("workspace", "error", f"The workspace cannot be used: {root}: {problem}", elsewhere)


_CLIENT_FIXES = {
    "CLIENT_CONFIG_UNREADABLE": "Correct the syntax of this file.",
    "CLIENT_SERVER_DISABLED": "Enable the entry in the client if you want to use it.",
    "CLIENT_WORKSPACE_SHARED": "Give each entry its own SW_MCP_PRO_WORKSPACE.",
}


def _client_config(context):
    reports = [inspect_client_config(path, expected_python=sys.executable) for path in context.probes.client_files()]
    found = []
    for report in reports:
        rows = [(None, issue) for issue in report["issues"]]
        for server in report["servers"]:
            codes = {issue["code"] for issue in server["issues"]}
            rows += [(server["name"], issue) for issue in server["issues"]
                     if not (issue["code"] == "CLIENT_PYTHON_MISMATCH" and "CLIENT_EXECUTABLE_MISSING" in codes)]
        for name, issue in rows:
            # A client that does not use this server is no problem.
            if issue["code"] == "CLIENT_SERVER_NOT_FOUND":
                continue
            manual = _CLIENT_FIXES.get(issue["code"])
            found.append(_finding("client_config", "warning",
                                  report["path"] + (f", entry {name}" if name else "") + ": " + issue["message"],
                                  manual or "Replace the entry; pro_doctor with fix=safe writes a correct snippet.",
                                  "manual" if manual else "auto_safe"))
    for issue in shared_workspaces(reports):
        found.append(_finding("client_config", "warning", f"{issue['message']} {', '.join(issue['entries'])}",
                              _CLIENT_FIXES[issue["code"]]))
    return found


def _visualize_addin(context):
    problem = context.probes.visualize_problem()
    if problem:
        return _finding("visualize_addin", "info", "Photorealistic rendering is not available: " + problem,
                        "Install SOLIDWORKS Visualize if you want to render.")


def _memory(context):
    used = [process.get("working_set_bytes") or 0 for process in context.probes.processes()]
    if not used:
        return None
    total = context.probes.total_memory()
    if not total:
        raise _Skip("the memory of this computer cannot be read")
    if sum(used) > MEMORY_SHARE * total:
        return _finding("memory", "warning", f"SOLIDWORKS uses {sum(used) / 2**30:.1f} of {total / 2**30:.1f} GB memory.",
                        "Save your work and restart SOLIDWORKS.")


# Checks that ask SOLIDWORKS

def _answer(context, part: str):
    """One part of what SOLIDWORKS answered; without an answer the check is skipped."""
    if isinstance(context.live, str):
        raise _Skip(context.live)
    if "problem" in context.live:
        raise _Skip("SOLIDWORKS is not attached")
    value = context.live[part]
    if isinstance(value, Exception):
        raise _Skip("SOLIDWORKS did not answer: " + " ".join(str(value).split())[:200])
    return value


def _attached(context):
    if isinstance(context.live, dict) and "problem" in context.live:
        return _finding("attached", "warning", context.live["problem"],
                        "Start SOLIDWORKS with the same rights as this server, wait until it is ready, "
                        "then call get_status.")
    if isinstance(context.live, str):
        raise _Skip(context.live)


def _active_document(context):
    document = _answer(context, "active_document")
    if document and document["protected"]:
        return _finding("active_document", "warning", f"{document['title']} is open read-only or view-only.",
                        "Reopen it with write access, or save a copy, before editing it.")


def _setting_call(key: str, value) -> dict:
    return {"tool": "pro_settings", "arguments": {"action": "set", "scope": "system", "values": {key: value},
                                                  "dry_run": False}}


def _dialog_prone_options(context):
    values = _answer(context, "dialog_prone_options")["values"]
    return [_finding("dialog_prone_options", "warning", f"{key} is {json.dumps(values[key])}; SOLIDWORKS may stop "
                     "to ask or refuse edits.", f"Ask the user, then set it to {json.dumps(wanted)}.", "confirm",
                     _setting_call(key, wanted))
            for key, wanted in PROMPT_FREE.items() if key in values and values[key] != wanted]


def _default_templates(context):
    values = _answer(context, "default_templates")["values"]
    found = []
    for key in TEMPLATES:
        path = values.get(key)
        if key not in values or path and context.probes.is_file(path):
            continue
        what = f"{key} names no existing file: {path or 'empty'}"
        candidate = _template(values.get("template_folders") or "", CATALOGUE[key].path)
        if candidate:
            found.append(_finding("default_templates", "warning", what, f"Ask the user, then use {candidate}.",
                                  "confirm", _setting_call(key, candidate)))
        else:
            found.append(_finding("default_templates", "warning", what,
                                  "Choose one in SOLIDWORKS under Options, Default Templates."))
    return found


def _template(folders: str, suffix: str) -> str | None:
    for folder in filter(None, folders.split(";")):
        try:
            files = sorted(path for path in Path(folder).iterdir() if path.suffix.casefold() == suffix)
        except OSError:
            continue
        if files:
            return str(files[0])
    return None


def _language(context):
    language = str(_answer(context, "language") or "")
    if language and language.casefold() != "english":
        return _finding("language", "info", f"SOLIDWORKS runs in {language}; planes and features have localized names.",
                        "Use the names that pro_context or list_features return.")


CHECKS = {check: globals()["_" + check] for check in FULL}


# Asking SOLIDWORKS

def _label(health: dict) -> str:
    return health.get("current_label") or "a CAD call"


def _read_live(session, wanted: set[str], restore: bool) -> dict:
    """Runs on the CAD worker. Attaches to a running SOLIDWORKS and never starts one."""
    annotate_current(label="pro_doctor")
    try:
        session._reattach_if_gone()
        app = session.attach()
    except CadError as exc:
        return {"problem": exc.message}
    except Exception as exc:  # noqa: BLE001 - a rejected call is an answer too
        return {"problem": f"SOLIDWORKS does not answer: {exc}"}
    if app is None:
        return {"problem": "SOLIDWORKS is not running."}
    facts = {}
    if restore:
        try:
            # Another PRO process may be inside a temporary change of its own.
            with CadLease():
                preference_guard.restore_pending(app)
                session._preferences_checked = True
                session.preference_restore_error = preference_guard.unrestored(app)
            facts["restore_problem"] = session.preference_restore_error and "not all values were kept"
        except CadBusyError:
            facts["restore_problem"] = "another call is using SOLIDWORKS"
        except Exception as exc:  # noqa: BLE001
            facts["restore_problem"] = str(exc)
    # session._ensure() would restore recorded preferences, also with fix=none.
    reader = SimpleNamespace(_ensure=lambda: app)

    def document():
        model = binding.wrap(app.ActiveDoc, "IModelDoc2")
        return model and {"title": str(model.GetTitle()),
                          "protected": bool(model.IsOpenedReadOnly() or model.IsOpenedViewOnly())}

    readers = {"active_document": document,
               "dialog_prone_options": lambda: read_settings(reader, list(PROMPT_FREE)),
               "default_templates": lambda: read_settings(reader, [*TEMPLATES, "template_folders"]),
               "language": lambda: app.GetCurrentLanguage()}
    for part in wanted & set(readers):
        try:
            facts[part] = readers[part]()
        except Exception as exc:  # noqa: BLE001 - each check reports its own failure
            facts[part] = exc
    return facts


def _ask_solidworks(backend, health: dict, wanted: set[str], restore: bool) -> dict | str:
    """What SOLIDWORKS says, or why it was not asked. Never waits for another call."""
    state, probe = health.get("state"), getattr(backend, "probe", None)
    if state in ("busy", "stalled") or state == "idle" and health.get("queued"):
        return "worker busy: " + _label(health)
    if state != "idle" or not callable(probe):
        return "this server has no CAD worker" if state != "closed" else "worker closed"
    future = probe(lambda session: _read_live(session, wanted, restore))
    started = time.monotonic()
    try:
        try:
            return future.result(QUEUE_SECONDS)
        except TimeoutError:
            if future.cancel():
                # Another call was faster; the job never started.
                return "worker busy: " + _label(backend.worker_health())
            return future.result(max(0, LIVE_SECONDS - (time.monotonic() - started)))
    except TimeoutError:
        return f"SOLIDWORKS did not answer within {LIVE_SECONDS:g} s"
    except Exception as exc:  # noqa: BLE001 - a refused job is a reason, not a crash
        return str(exc)[:200]


# Fixes

def _write_snippets(profile: str, workspace: Path) -> Path:
    values = {"tool_profile": profile, "workspace": str(workspace), "stall_seconds": _resolve_budget(None)}
    contents = _snippets(values, workspace, with_stall=bool(os.environ.get(STALL_ENV, "").strip()))
    parts = ["# SolidWorks MCP PRO client snippets",
             f"Replace the {SERVER_NAME} entry of your client with one of these yourself, then restart the client."]
    parts += [f"## {name}\n\n```{name.rsplit('.', 1)[1]}\n{text.strip()}\n```" for name, text in contents.items()]
    path = workspace / SNIPPET_FILE
    path.write_text("\n\n".join(parts) + "\n", encoding="utf-8", newline="\n")
    return path


def _run(check: str, context: _Context) -> list[dict] | str:
    """The findings of one check, or the reason why it was skipped."""
    try:
        found = CHECKS[check](context)
    except _Skip as exc:
        return str(exc)
    except Exception as exc:  # noqa: BLE001 - one broken probe must not hide the other checks
        return f"the check failed: {type(exc).__name__}: {str(exc)[:200]}"
    return [found] if isinstance(found, dict) else found or []


def _selected(scope: str, fix: str, only) -> tuple[str, ...]:
    def invalid(message, **details):
        return CadError("INVALID_ARGUMENT", message, mutation_started=False, **details)

    if scope not in SCOPES:
        raise invalid("scope must be quick or full.")
    if fix not in FIXES:
        raise invalid("fix must be none or safe.")
    if only is None:
        return SCOPES[scope]
    for check in only:
        if check not in FULL:
            raise invalid(f"There is no check {str(check)[:128]!r}; use " + ", ".join(FULL) + ".",
                          did_you_mean=get_close_matches(str(check)[:128], FULL, n=3))
    return tuple(check for check in FULL if check in only)


def diagnose_server(app, *, scope: str = "quick", fix: str = "none", only=None, probes: Probes | None = None) -> dict:
    """Run the checks of a scope, or exactly those that only names, and list the problems.

    app needs tool_profile, store.root and backend. A client file stays as it is, so
    its finding remains after fix="safe" and then names the snippet to merge.
    """
    checks, probes = _selected(scope, fix, only), probes or Probes()
    backend, workspace = app.backend, Path(app.store.root)
    read_health = getattr(backend, "worker_health", None)
    health = read_health() if callable(read_health) else {"state": "unavailable"}
    restore = fix == "safe" and "pending_preferences" in checks and bool(preference_guard.pending())
    wanted = LIVE & set(checks)
    live = _ask_solidworks(backend, health, wanted, restore) if wanted or restore else "not asked"
    context = _Context(probes, app.tool_profile, workspace, health, live)
    results = {check: _run(check, context) for check in checks}
    fixed = ["pending_preferences"] if restore and results["pending_preferences"] == [] else []

    def fixable(check):
        rows = results.get(check)
        return [row for row in rows if row["fix_kind"] == "auto_safe"] if isinstance(rows, list) else []

    if fix == "safe" and fixable("workspace"):
        try:
            workspace.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass  # The check below says what is wrong with it.
        results["workspace"] = _run("workspace", context)
        if results["workspace"] == []:
            fixed.append("workspace")
    if fix == "safe" and fixable("client_config"):
        try:
            path = _write_snippets(app.tool_profile, workspace)
        except (OSError, ValueError) as exc:
            for row in fixable("client_config"):
                row.update(fix=f"Correct the entry; no snippet could be written: {str(exc)[:200]}", fix_kind="manual")
        else:
            fixed.append("client_config")
            for row in fixable("client_config"):
                row.update(fix=f"Replace the entry with the one in {path}, then restart the client.",
                           fix_kind="manual")

    findings = [row for rows in results.values() if isinstance(rows, list) for row in rows]
    severities = {row["severity"] for row in findings}
    status = "blocked" if "error" in severities else "degraded" if "warning" in severities else "ready"
    return {"ok": status != "blocked", "status": status,
            "server": {"version": __version__, "profile": app.tool_profile, "workspace": str(workspace)},
            "findings": findings,
            "passed": [check for check, rows in results.items() if rows == []],
            "skipped": [{"id": check, "why": rows} for check, rows in results.items() if isinstance(rows, str)],
            "fixed": fixed}


# Command line

def safe_output() -> None:
    """A path outside the code page of a redirected console must not end the program."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")


def doctor_main(workspace: Path, *, tool_profile: str = "full", live: bool = False, as_json: bool = False) -> int:
    """--doctor: print the report; 1 only when the status is blocked."""
    from .backend import NativeBackend
    safe_output()
    workspace = Path(workspace).resolve()
    try:
        backend = NativeBackend()
    except Exception:  # noqa: BLE001 - the checks without SOLIDWORKS say what is missing
        backend = None
    # Not a ProApplication: that would create the workspace it has to check.
    app = SimpleNamespace(tool_profile=tool_profile, store=SimpleNamespace(root=workspace), backend=backend)
    try:
        report = diagnose_server(app, scope="full" if live else "quick")
    finally:
        # A worker that still waits for SOLIDWORKS ends with this process.
        if backend is not None and backend.worker_health().get("state") == "idle":
            backend.close()
    if as_json:
        print(json.dumps({"python": platform.python_version(), "platform": platform.platform(),
                          "packages": runtime_identity()["package_versions"], "workspace": str(workspace), **report},
                         indent=2))
    else:
        for row in report["findings"]:
            via = f" [{row['via']['tool']} {json.dumps(row['via']['arguments'], ensure_ascii=False)}]" if "via" in row else ""
            print(f"{row['severity'].upper()} {row['id']}: {row['what']} Fix: {row['fix']}{via}")
        print("status: " + report["status"])
    return 0 if report["ok"] else 1
