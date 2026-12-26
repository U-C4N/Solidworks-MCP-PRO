"""One doctor for pro_doctor and --doctor: checks, safe fixes and the busy worker."""
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from solidworks_mcp_pro import __version__, doctor, server as server_module
from solidworks_mcp_pro.doctor import FULL, PROMPT_FREE, QUICK, Probes, diagnose_server
from solidworks_mcp_pro.native import binding, dialogs, preference_guard
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession
from solidworks_mcp_pro.native.worker import StaWorker, annotate_current
from solidworks_mcp_pro.profiles import COMPACT_TOOLS, LIVE_TOOLS
from solidworks_mcp_pro.server import ProApplication
from solidworks_mcp_pro.settings import CATALOGUE
from solidworks_mcp_pro.storage import CadLease
from test_server import FakeBackend


CLSID = "{666aaee2-7a21-40fc-b768-2078840a88c3}"
PROGRAM = r"C:\Program Files\SOLIDWORKS Corp\SLDWORKS.exe"
NUMBERS = {item.member: number for number, item in enumerate(CATALOGUE.values(), 1000)}
LIVE_IDS = ["attached", "active_document", "dialog_prone_options", "default_templates"]


def registry(command=PROGRAM, **extra):
    return {r"SldWorks.Application\CLSID": CLSID, rf"CLSID\{CLSID}\LocalServer32": command, **extra}.get


class FakeSolidworks:
    """An application whose options live in a dictionary by number."""

    def __init__(self, template):
        values = {"rebuild_error_action": 1, "rebuild_on_load": 1, "resolve_lightweight": 1, "load_references": 1,
                  "show_whats_wrong": False, "save_reminder": False, "sketch_on_new_part": False,
                  "template_part": template, "template_assembly": template, "template_drawing": template,
                  "template_folders": str(Path(template).parent)}
        self.values = {NUMBERS[CATALOGUE[key].member]: value for key, value in values.items()}
        self.writes, self.language, self.ActiveDoc = [], "english", None

    def set(self, key, value):
        self.values[NUMBERS[CATALOGUE[key].member]] = value

    def RevisionNumber(self):
        return "34.4.1"

    def GetCurrentLanguage(self):
        return self.language

    def _get(self, number):
        return self.values[number]

    def _set(self, number, value):
        self.writes.append((number, value))
        self.values[number] = value
        return True

    GetUserPreferenceToggle = GetUserPreferenceIntegerValue = GetUserPreferenceStringValue = _get
    SetUserPreferenceToggle = SetUserPreferenceIntegerValue = SetUserPreferenceStringValue = _set


class Backend(FakeBackend):
    """The catalogue of the MCP tests on a real CAD worker with a fake SOLIDWORKS."""

    def __init__(self, application):
        super().__init__()
        self.worker = StaWorker(lambda: NativeSession(application), dialog_probe=lambda: [])

    def worker_health(self):
        return self.worker.health()

    def probe(self, function):
        return self.worker.submit(lambda: function(self.worker.session))


@pytest.fixture
def healthy(tmp_path):
    """Probes of a computer without any problem."""
    return dict(bits=64, windows=True, registry=registry(), is_file=lambda path: path == PROGRAM or os.path.isfile(path),
                version=lambda name: __version__ if name == "solidworks-mcp-pro" else "1.0",
                processes=lambda: [{"pid": 8, "path": PROGRAM, "working_set_bytes": 1, "elevated": False}],
                elevated=lambda: False, dialogs=lambda: [], client_files=lambda: [],
                visualize_problem=lambda: None, total_memory=lambda: 100)


@pytest.fixture
def cad(tmp_path, monkeypatch):
    monkeypatch.setattr(binding, "constant", NUMBERS.__getitem__)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    if sys.platform == "win32":
        import win32com.client
        monkeypatch.setattr(win32com.client, "Dispatch", lambda *_: pytest.fail("Dispatch must never be called"))
        monkeypatch.setattr(win32com.client, "GetActiveObject", lambda *_: (_ for _ in ()).throw(OSError("none")))
    template = tmp_path / "templates" / "Part.prtdot"
    template.parent.mkdir()
    template.write_bytes(b"")
    application = FakeSolidworks(str(template))
    backend = Backend(application)
    workspace = tmp_path / "work"
    workspace.mkdir()
    yield SimpleNamespace(tool_profile="live", store=SimpleNamespace(root=workspace), backend=backend, sw=application)
    backend.worker.shutdown()


def only(app, healthy, check, *, fix="none", **changes):
    return diagnose_server(app, scope="full", fix=fix, only=[check], probes=Probes(**{**healthy, **changes}))


def test_a_healthy_quick_reply_is_short(cad, healthy):
    report = diagnose_server(cad, probes=Probes(**healthy))
    assert report["ok"] and report["status"] == "ready" and report["passed"] == list(QUICK)
    assert report["findings"] == report["skipped"] == report["fixed"] == []
    assert report["server"] == {"version": __version__, "profile": "live", "workspace": str(cad.store.root)}
    report["server"]["workspace"] = "C:/Users/someone/Documents/Solidworks-MCP-PRO"
    assert len(json.dumps(report, separators=(",", ":"))) <= 700
    full = diagnose_server(cad, scope="full", probes=Probes(**healthy))
    assert full["status"] == "ready" and full["passed"] == list(FULL), full
    assert not cad.sw.writes


def without(name):
    return lambda wanted: None if wanted == name else __version__


@pytest.mark.parametrize("check, changes", [
    ("python_64bit", {"bits": 32}), ("packages", {"version": without("pywin32")}),
    ("sw_registered", {"registry": lambda key: None}), ("sw_registered", {"registry": registry(r"C:\gone\SLDWORKS.exe")}),
    ("workspace", {"try_write": lambda folder: (_ for _ in ()).throw(PermissionError(13, "Permission denied"))})])
def test_what_stops_cad_work_is_blocked(cad, healthy, check, changes):
    report = diagnose_server(cad, probes=Probes(**{**healthy, **changes}))
    assert report["status"] == "blocked" and report["ok"] is False
    (row,) = report["findings"]
    assert row["id"] == check and row["severity"] == "error" and row["fix"] and row["fix_kind"] == "manual"


def test_windows_packages_are_not_missed_elsewhere(cad, healthy):
    assert only(cad, healthy, "packages", version=without("pywin32"), windows=False)["status"] == "ready"


def test_a_file_in_place_of_the_workspace_is_blocked(cad, healthy, tmp_path):
    cad.store.root = tmp_path / "file"
    cad.store.root.write_bytes(b"")
    assert only(cad, healthy, "workspace", fix="safe")["status"] == "blocked"


@pytest.mark.parametrize("installed", ["0.1.0", None])
def test_stale_install_metadata_is_degraded(cad, healthy, installed):
    report = only(cad, healthy, "install_metadata", version=lambda name: installed)
    assert report["ok"] and report["status"] == "degraded"
    assert report["findings"][0]["fix"] == "pip install -e ." and report["findings"][0]["fix_kind"] == "manual"


@pytest.mark.parametrize("command", [
    PROGRAM, f'"{PROGRAM}"', f'"{PROGRAM}" /automation', f"{PROGRAM} -Embedding", f" {PROGRAM} /x a.exe"])
def test_registration_accepts_every_form_of_the_command(command):
    assert "CurVer" not in str(registry(command))
    found = doctor.solidworks_registration(registry(command), lambda path: path == PROGRAM)
    assert found["ok"] and PROGRAM in found["detail"]


def test_processes_rights_and_dialogs_are_findings(cad, healthy):
    normal, elevated = {"pid": 4, "elevated": False}, {"pid": 8, "elevated": True}
    report = only(cad, healthy, "sw_instances", processes=lambda: [normal, normal])
    assert report["status"] == "degraded" and report["findings"][0]["fix_kind"] == "manual"
    assert "administrator" in only(cad, healthy, "elevation", processes=lambda: [elevated])["findings"][0]["what"]
    assert only(cad, healthy, "elevation", processes=lambda: [normal], elevated=lambda: True)["findings"]
    for processes, server in (([{"pid": 4}], False), ([elevated], True), ([elevated], None), ([], False)):
        assert not only(cad, healthy, "elevation", processes=lambda p=processes: p,
                        elevated=lambda s=server: s)["findings"]
    report = only(cad, healthy, "dialogs", dialogs=lambda: [{"title": "Kaydet?"}, {"title": ""}])
    assert len(report["findings"]) == 2 and "Kaydet?" in report["findings"][0]["what"]


def test_processes_say_whether_they_are_elevated(monkeypatch):
    monkeypatch.undo()  # The shared fixture replaces the listing.
    monkeypatch.setattr(dialogs, "_process_names", lambda: [(pid, "SLDWORKS.exe") for pid in (4, 8, 12)])
    monkeypatch.setattr(dialogs, "_process_details", lambda pid: (None, None))
    monkeypatch.setattr(dialogs, "process_elevated", {4: True, 8: False, 12: None}.get)
    assert [row.get("elevated") for row in dialogs.find_solidworks_processes()] == [True, False, None]


@pytest.mark.skipif(sys.platform != "win32", reason="process tokens need Windows")
def test_the_rights_of_this_process_are_readable():
    assert dialogs.process_elevated(os.getpid()) in (True, False)


@pytest.fixture
def busy(cad):
    release, running = threading.Event(), threading.Event()

    def call():
        annotate_current(label="export")
        running.set()
        release.wait(5)
    cad.backend.worker.submit(call)
    assert running.wait(2)
    yield cad
    release.set()


def test_a_busy_worker_is_never_waited_for(busy, healthy):
    started = time.monotonic()
    report = diagnose_server(busy, scope="full", only=[check for check in FULL if check != "language"],
                             probes=Probes(**healthy))
    assert time.monotonic() - started < 1
    assert report["skipped"] == [{"id": check, "why": "worker busy: export"} for check in LIVE_IDS]
    assert report["status"] == "ready" and "worker" in report["passed"]


def test_a_call_that_is_faster_is_not_waited_for_either(busy, healthy, monkeypatch):
    # The worker looked idle and another call started just before the question was queued.
    monkeypatch.setattr(doctor, "QUEUE_SECONDS", .05)
    real = busy.backend.worker_health
    answers = iter([{"state": "idle", "queued": 0}])
    monkeypatch.setattr(busy.backend, "worker_health", lambda: next(answers, None) or real())
    assert only(busy, healthy, "attached")["skipped"] == [{"id": "attached", "why": "worker busy: export"}]


def test_records_of_a_running_call_are_not_a_problem(busy, healthy):
    preference_guard.mark(5, True)
    report = only(busy, healthy, "pending_preferences", fix="safe")
    assert report["skipped"][0]["why"] == "worker busy: export" and not report["fixed"]
    assert preference_guard.pending()


def test_worker_states(healthy, tmp_path):
    def report(state):
        backend = SimpleNamespace(worker_health=lambda: {"state": state, "current_label": "render", "current_for_s": 400})
        return diagnose_server(SimpleNamespace(tool_profile="full", store=SimpleNamespace(root=tmp_path), backend=backend),
                               only=["worker", "attached"], probes=Probes(**healthy))
    assert report("stalled")["status"] == "blocked" and "render" in report("stalled")["findings"][0]["what"]
    assert report("closed")["status"] == "blocked"
    assert [row["id"] for row in report("unavailable")["skipped"]] == ["worker", "attached"]


def test_a_solidworks_that_is_not_running_is_not_started(cad, healthy):
    cad.backend.worker.session._sw = None
    report = diagnose_server(cad, scope="full", probes=Probes(**healthy))
    assert report["status"] == "degraded" and [row["id"] for row in report["findings"]] == ["attached"]
    assert {row["id"] for row in report["skipped"]} == {"active_document", "dialog_prone_options", "default_templates",
                                                        "language"}


def test_a_read_only_document_is_a_finding(cad, healthy):
    cad.sw.ActiveDoc = SimpleNamespace(GetTitle=lambda: "Gövde", IsOpenedReadOnly=lambda: True,
                                       IsOpenedViewOnly=lambda: False)
    assert "Gövde" in only(cad, healthy, "active_document")["findings"][0]["what"]


def test_each_prompting_option_is_one_finding_with_its_call(cad, healthy):
    for key, value in {"rebuild_error_action": 3, "rebuild_on_load": 0, "resolve_lightweight": 0, "load_references": 0,
                       "show_whats_wrong": True, "save_reminder": True, "sketch_on_new_part": True}.items():
        cad.sw.set(key, value)
    report = only(cad, healthy, "dialog_prone_options", fix="safe")
    assert [row["via"] for row in report["findings"]] == [
        {"tool": "pro_settings", "arguments": {"action": "set", "scope": "system", "values": {key: wanted},
                                               "dry_run": False}} for key, wanted in PROMPT_FREE.items()]
    assert {row["fix_kind"] for row in report["findings"]} == {"confirm"}
    assert report["status"] == "degraded" and report["fixed"] == [] and not cad.sw.writes


def test_a_missing_template_offers_an_existing_one(cad, healthy):
    existing = cad.sw.values[NUMBERS["swDefaultTemplatePart"]]
    cad.sw.set("template_part", "C:/gone.prtdot")
    cad.sw.set("template_drawing", "")
    part, drawing = only(cad, healthy, "default_templates")["findings"]
    assert part["via"]["arguments"]["values"] == {"template_part": existing} and part["fix_kind"] == "confirm"
    assert drawing["fix_kind"] == "manual" and "via" not in drawing


def test_information_does_not_degrade(cad, healthy):
    cad.sw.language = "turkish"
    report = diagnose_server(cad, scope="full", probes=Probes(**{**healthy, "visualize_problem": lambda: "not found"}))
    assert [row["id"] for row in report["findings"]] == ["visualize_addin", "language"] and report["status"] == "ready"


def test_memory(cad, healthy):
    large = [{"pid": 4, "working_set_bytes": 80}]
    assert only(cad, healthy, "memory", processes=lambda: large)["status"] == "degraded"
    assert only(cad, healthy, "memory", processes=lambda: large, total_memory=lambda: None)["skipped"]


def test_a_broken_probe_does_not_hide_the_others(cad, healthy):
    report = diagnose_server(cad, probes=Probes(**{**healthy, "dialogs": lambda: 1 / 0}))
    assert [row["id"] for row in report["skipped"]] == ["dialogs"] and len(report["passed"]) == len(QUICK) - 1


def test_fix_none_changes_nothing_and_safe_restores_options(cad, healthy):
    number = NUMBERS[CATALOGUE["save_reminder"].member]
    cad.sw.values[number] = True
    preference_guard.mark(number, False)
    (row,) = diagnose_server(cad, scope="full", only=["pending_preferences", "dialog_prone_options"],
                             probes=Probes(**healthy))["findings"][:1]
    assert row["id"] == "pending_preferences" and row["fix_kind"] == "auto_safe"
    assert preference_guard.pending() and not cad.sw.writes
    with CadLease():
        report = only(cad, healthy, "pending_preferences", fix="safe")
    assert "another call" in report["findings"][0]["what"] and not report["fixed"] and not cad.sw.writes
    report = only(cad, healthy, "pending_preferences", fix="safe")
    assert report["fixed"] == ["pending_preferences"] and report["status"] == "ready"
    assert cad.sw.writes == [(number, False)] and not preference_guard.pending()


def test_records_of_another_version_stay(cad, healthy):
    preference_guard.mark(1, True, revision=33)
    report = only(cad, healthy, "pending_preferences", fix="safe")
    assert not report["fixed"] and report["findings"] and len(preference_guard.pending()) == 1


def test_only_fix_safe_creates_the_workspace(cad, healthy):
    cad.store.root = cad.store.root / "neu" / "日本"
    report = only(cad, healthy, "workspace")
    assert report["status"] == "degraded" and report["findings"][0]["fix_kind"] == "auto_safe"
    assert not cad.store.root.exists()
    report = only(cad, healthy, "workspace", fix="safe")
    assert report["fixed"] == ["workspace"] and report["status"] == "ready" and cad.store.root.is_dir()


def client(path, *entries, project=None):
    servers = {f"solidworks-{index}": entry for index, entry in enumerate(entries)}
    data = {"mcpServers": servers} if project is None else {"projects": {project: {"mcpServers": servers}}}
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def entry(workspace, command=sys.executable):
    return {"command": command, "args": ["-m", "solidworks_mcp_pro"], "env": {"SW_MCP_PRO_WORKSPACE": str(workspace)}}


def test_client_files_and_the_corrected_snippet(cad, healthy, tmp_path):
    root = cad.store.root
    good = client(tmp_path / "good.json", entry(root))
    empty = client(tmp_path / "empty.json")
    assert only(cad, healthy, "client_config", client_files=lambda: [good, empty])["status"] == "ready"
    stale = client(tmp_path / ".claude.json", entry(tmp_path / "gone", str(tmp_path / "old" / "python.exe")),
                   project="C:/work")
    before = stale.read_bytes()
    report = only(cad, healthy, "client_config", client_files=lambda: [stale])
    assert len(report["findings"]) == 2 and {row["fix_kind"] for row in report["findings"]} == {"auto_safe"}
    assert list(root.iterdir()) == []
    for _ in range(2):  # Again: the same single file.
        report = only(cad, healthy, "client_config", client_files=lambda: [stale], fix="safe")
        (snippet,) = root.iterdir()
        assert report["fixed"] == ["client_config"] and stale.read_bytes() == before
        assert all(str(snippet) in row["fix"] for row in report["findings"])
    text = snippet.read_text(encoding="utf-8")
    data = json.loads(text.split("```json\n")[1].split("```")[0])
    (server,) = data["mcpServers"].values()
    assert server["command"] == sys.executable and server["env"]["SW_MCP_PRO_WORKSPACE"] == str(root)
    assert server["args"][-1] == "live"


def test_entries_that_share_a_workspace_need_a_decision(cad, healthy, tmp_path):
    files = [client(tmp_path / "a.json", entry(cad.store.root)), client(tmp_path / "b.json", entry(cad.store.root))]
    report = only(cad, healthy, "client_config", client_files=lambda: files, fix="safe")
    (row,) = report["findings"]
    assert "a.json" in row["what"] and "b.json" in row["what"] and row["fix_kind"] == "manual"
    assert not report["fixed"] and list(cad.store.root.iterdir()) == []


@pytest.mark.parametrize("options", [{"only": ["worker", "wroker"]}, {"scope": "deep"}, {"fix": "all"}])
def test_unknown_choices_are_refused(cad, healthy, options):
    with pytest.raises(CadError) as failure:
        diagnose_server(cad, probes=Probes(**healthy), **options)
    assert failure.value.code == "INVALID_ARGUMENT"
    if "only" in options:
        assert failure.value.details["did_you_mean"][0] == "worker"


# The tool

@pytest.fixture
async def application(cad, healthy, tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "Probes", lambda: Probes(**healthy))
    app = ProApplication(cad.backend, tmp_path / "work", tool_profile="live")
    await app.initialize()
    return app


async def test_the_tool_answers_while_a_call_holds_the_lock(application, busy):
    async with application.engine.execution_lock:
        started = time.monotonic()
        result = await application.call("pro_doctor", {})
        assert time.monotonic() - started < 1
    assert not result.isError and result.structuredContent["status"] == "ready"
    assert [row["id"] for row in result.structuredContent["skipped"]] == ["attached", "active_document"]
    assert not application.registry.list_recent()


async def test_the_tool_reports_blocked_and_unknown_checks(application, healthy, monkeypatch):
    refused = await application.call("pro_doctor", {"only": ["nothing"]})
    assert refused.isError and refused.structuredContent["code"] == "INVALID_ARGUMENT"
    monkeypatch.setattr(doctor, "Probes", lambda: Probes(**{**healthy, "bits": 32}))
    result = (await application.call("pro_doctor", {})).structuredContent
    assert result["status"] == "blocked" and result["code"] == "SERVER_BLOCKED" and "32-bit" in result["message"]
    assert result["hint"] == result["findings"][0]["fix"] and result["mutation_started"] is False


def test_profiles_publish_the_doctor():
    assert "pro_doctor" in COMPACT_TOOLS and "pro_doctor" in LIVE_TOOLS
    assert "pro_connection_doctor" not in COMPACT_TOOLS


# The command line

@pytest.fixture
def command(cad, healthy, monkeypatch):
    """main() on the fake worker; returns (exit code, output)."""
    from solidworks_mcp_pro import backend

    def run(*argv, encoding="utf-8", **changes):
        monkeypatch.setattr(backend, "NativeBackend", lambda: cad.backend)
        monkeypatch.setattr(cad.backend, "close", lambda: None, raising=False)
        monkeypatch.setattr(doctor, "Probes", lambda: Probes(**{**healthy, **changes}))
        raw = io.BytesIO()
        with monkeypatch.context() as patch:
            patch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding=encoding, newline="\n"))
            code = 0
            try:
                server_module.main(["--workspace", str(cad.store.root), *argv])
            except SystemExit as stop:
                code = stop.code
            sys.stdout.flush()
            return code, raw.getvalue().decode(encoding)
    return run


def test_command_prints_findings_and_a_status(command, cad):
    assert command("--doctor") == (0, "status: ready\n")
    code, output = command("--doctor", processes=lambda: [{"pid": 4}, {"pid": 8}])
    lines = output.splitlines()
    assert code == 0 and len(lines) == 2 and "sw_instances" in lines[0] and lines[1] == "status: degraded"
    code, output = command("--doctor", bits=32)
    assert code == 1 and output.splitlines()[-1] == "status: blocked"
    cad.sw.set("save_reminder", True)
    assert command("--doctor")[1] == "status: ready\n"
    assert 'pro_settings {"action": "set"' in command("--doctor", "--live")[1]


def test_command_json_keeps_the_old_keys(command, cad):
    code, output = command("--doctor", "--json")
    data = json.loads(output)
    assert code == 0 and data["status"] == "ready" and data["workspace"] == str(cad.store.root)
    assert {"python", "platform", "packages", "workspace"} <= set(data) and "mcp" in data["packages"]


def test_command_survives_a_legacy_code_page(command, cad):
    cad.store.root = cad.store.root / "çalışma_日本"
    code, output = command("--doctor", encoding="cp1254")
    assert code == 0 and "çalışma_\\u65e5\\u672c" in output and not cad.store.root.exists()


def test_command_without_a_native_engine_still_answers(command, monkeypatch, capsys, cad, healthy):
    from solidworks_mcp_pro import backend
    monkeypatch.setattr(backend, "NativeBackend", lambda: 1 / 0)
    monkeypatch.setattr(doctor, "Probes", lambda: Probes(**{**healthy, "version": without("pywin32")}))
    assert doctor.doctor_main(cad.store.root) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "status: blocked"


@pytest.mark.parametrize("argv", [["--json"], ["--live"], ["--selftest", "--live"], ["--doctor", "--offline"]])
def test_flags_belong_to_their_command(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        server_module.main(argv)
    assert stop.value.code == 2


def test_selftest_json_works_through_main(command, monkeypatch, cad):
    monkeypatch.setenv("SW_MCP_PRO_WORKSPACE", str(cad.store.root))
    code, output = command("--selftest", "--offline", "--json")
    assert code == 0 and json.loads(output)["ok"] is True
