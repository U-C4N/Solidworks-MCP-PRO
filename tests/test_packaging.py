"""Release-prep checks for 0.9.1: versions, manifest, CI and docs agree."""

from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator
import pytest

import solidworks_mcp_pro
from solidworks_mcp_pro import server, settings, tool_registry
from solidworks_mcp_pro.native.catalogue import contracts
from solidworks_mcp_pro.profiles import PROFILES, published
from solidworks_mcp_pro.storage import CadBusyError
from test_publish import Backend

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.9.1"
NAME = "io.github.U-C4N/solidworks-mcp-pro"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
USER_PATH = re.compile(r"[\\/]+(?:users|home)[\\/]+[^\s\\/<>%\"'`]+", re.I)
LIVE_SCRIPT = ROOT / "scripts" / "validate_live_090.py"
LIVE_CASES = [
    "empty_undo_recording", "chamfer_one_edge", "chamfer_30_degrees", "sweep_start", "delete_with_absorbed",
    "four_hole_cut", "cut_revolve", "save_copy_keeps_path", "close_refuses_unsaved", "custom_property",
    "configuration", "unit_system_and_length_unit", "setting_set_and_restore", "stl_per_component_names",
    "view_repaint_between_steps", "small_preview_not_cropped", "context_selection", "edit_and_undo",
    "design_on_an_opened_part", "context_of_an_assembly",
    "bracket_build_time", "pipe_in_space", "profiles_on_a_face", "measure_and_rename", "bom_counts_and_csv",
    "internal_threads", "hole_on_split_face", "build_rolls_back", "undo_refuses_foreign_change",
    "closed_by_the_user", "part_used_by_an_assembly", "changed_part_of_an_assembly", "drawing_keeps_its_part",
    "drawing_keeps_its_assembly", "box_while_shift_is_held", "opened_assembly_needs_allow_edit",
    "cameras_material_and_scene", "assembly_copy", "sheet_bending", "plan_of_steps", "pictures_and_meshes",
    "doctor_reaches_solidworks", "coupled_settings", "every_document_setting", "every_system_setting",
]
# Fixed, so that the check needs no git and also runs from a source archive.
PUBLIC_FILES = (
    "README.md", "CHANGELOG.md", "SECURITY.md", "docs/clients.md", "docs/troubleshooting.md",
    "docs/compatibility.md", "docs/fast-workflows.md", "docs/engineering-workflows.md", "docs/native-engine.md",
    "docs/validation.md", "docs/validation-v0.9.1.md", "docs/evidence/v0.9.1-live.json",
    "configs/claude-code.example.json", "configs/claude-desktop.example.json", "configs/codex.example.toml",
    "src/solidworks_mcp_pro/guide.md", "scripts/validate_live_090.py", "docs/examples/bearing-housing.json",
)
REPOSITORY = "U-C4N/Solidworks-MCP-PRO"


def _pyproject() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _server_json() -> dict:
    return json.loads((ROOT / "server.json").read_text(encoding="utf-8"))


def _text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_versions_agree() -> None:
    manifest = _server_json()
    assert _pyproject()["project"]["version"] == VERSION
    assert solidworks_mcp_pro.__version__ == VERSION
    assert manifest["version"] == VERSION
    assert manifest["packages"][0]["version"] == VERSION
    assert f"badge/version-v{VERSION}-" in _text("README.md")
    assert f"(currently {VERSION})" in _text("SECURITY.md")
    assert f"Version {VERSION}." in _text("src/solidworks_mcp_pro/guide.md")


def test_mcp_pin() -> None:
    deps = _pyproject()["project"]["dependencies"]
    assert "mcp>=1.30,<2" in deps
    assert not any(dep.startswith("mcp==") for dep in deps)


def test_server_manifest() -> None:
    manifest = _server_json()
    assert manifest["name"] == NAME
    assert manifest["$schema"] == "https://static.modelcontextprotocol.io/schemas/2025-09-29/server.schema.json"
    package = manifest["packages"][0]
    assert package["registryType"] == "pypi"
    assert package["identifier"] == "solidworks-mcp-pro"
    assert package["transport"] == {"type": "stdio"}
    assert 0 < len(manifest["description"]) <= 100


def test_readme_registry_name_and_user_quickstart() -> None:
    readme = _text("README.md")
    assert f"mcp-name: {NAME}" in readme
    index = readme.index("setup.ps1")
    assert not readme[index + len("setup.ps1"):].startswith(" -Dev")


def test_changelog_leads_with_this_version() -> None:
    changelog = _text("CHANGELOG.md")
    headings = [m.start() for m in re.finditer(r"^## ", changelog, flags=re.M)]
    assert headings
    first = changelog[headings[0]:]
    assert re.match(rf"## {re.escape(VERSION)} — \d{{4}}-\d{{2}}-\d{{2}}\n", first)
    entry = first[: headings[1] - headings[0]] if len(headings) > 1 else first
    assert entry.split("\n\n")[1].startswith("Live SOLIDWORKS acceptance: ")


def test_readme_counts_match_the_code() -> None:
    readme = _text("README.md")
    native, pro = len(contracts()), len(tool_registry.REGISTRY)
    names = [*contracts(), *(tool.name for tool in server.pro_tools())]
    listed = {profile: sum(published(name, profile) for name in names) for profile in PROFILES}
    assert (native, pro, native + pro, listed["full"]) == (94, 42, 136, 135)
    assert f"badge/CAD_tools-{native}_independent" in readme
    assert f"**{native + pro} tools**" in readme
    assert f"{native} native + {pro} PRO" in readme
    for profile, count in listed.items():
        assert re.search(rf"^\| `{profile}` \| {count} \|", readme, flags=re.M), profile


def _headings(text: str) -> set[str]:
    """The anchors that GitHub gives to the headings of a Markdown text."""
    titles = re.findall(r"^#{1,6} +(.+?) *$", text, flags=re.M)
    return {re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") for title in titles}


def test_readme_links_lead_somewhere() -> None:
    readme = _text("README.md")
    # A package index shows the same text, where a relative link or picture leads nowhere.
    assert re.findall(r"\]\((?!https://|#)[^)]*\)", readme) == []
    links = re.findall(rf"https://(?:github\.com/{REPOSITORY}/blob|raw\.githubusercontent\.com/{REPOSITORY})"
                       r"/main/([^\s)#]+)#?([\w-]*)", readme)
    assert len(links) > 10
    for path, anchor in links:
        assert (ROOT / path).is_file(), path
        assert not anchor or anchor in _headings(_text(path)), f"{path}#{anchor}"
    assert set(re.findall(r"\]\(#([\w-]+)\)", readme)) <= _headings(readme)


def test_shown_calls_fit_the_tools() -> None:
    """Every call in the README and in docs/examples passes the schema of its tool."""
    schemas = {**contracts(), **{tool.name: tool.inputSchema for tool in server.pro_tools()}}
    shown = [(tool, json.loads(text)) for tool, text in
             re.findall(r"\*\*Tool:\*\* `(\w+)`\s+```json\n(.*?)```", _text("README.md"), flags=re.S)]
    assert {tool for tool, _ in shown} >= {"pro_build", "pro_edit", "pro_validate_design", "pro_variant_study",
                                           "pro_shot_pack", "pro_settings"}
    examples = sorted((ROOT / "docs" / "examples").glob("*.json"))
    assert examples
    shown += [("pro_build", json.loads(path.read_text(encoding="utf-8"))) for path in examples]
    for tool, arguments in shown:
        Draft202012Validator(schemas[tool]).validate(arguments)
        for step in arguments.get("steps", ()):
            values = {key: "earlier result" if isinstance(value, dict) and "$ref" in value else value
                      for key, value in step["arguments"].items()}
            Draft202012Validator(schemas[step["tool"]]).validate(values)


def test_client_guide_names_the_profiles() -> None:
    clients = _text("docs/clients.md")
    for profile in PROFILES:
        assert f"`{profile}`" in clients


@pytest.mark.parametrize("rel", PUBLIC_FILES)
def test_no_personal_data(rel) -> None:
    text = _text(rel)
    assert text.strip()
    assert not EMAIL.search(text)
    assert not USER_PATH.search(text)


def test_ruff_rules() -> None:
    lint = _pyproject()["tool"]["ruff"]["lint"]
    assert "B" in lint["select"]
    assert "PLE" in lint["select"]
    assert "B905" in lint["ignore"]


def test_ci_builds_without_upload() -> None:
    workflow = _text(".github/workflows/test.yml")
    for needle in ("'3.13'", "python -m build", "twine check", "--selftest --offline"):
        assert needle in workflow
    assert "twine upload" not in workflow
    assert "pypi-publish" not in workflow


def test_troubleshooting_codes() -> None:
    doc = _text("docs/troubleshooting.md")
    for code in (
        "DOCUMENT_NOT_AUTHORIZED",
        "NATIVE_WORKER_STALLED",
        "RELATIVE_PATH",
        "OUTPUT_EXISTS",
        "OPERATION_RESULT_EXPIRED",
        "VISUALIZE_RENDERER_BUSY",
        "UNSAVED_CHANGES_PRESENT",
        "SOLIDWORKS_NOT_ATTACHABLE",
        "CAD_DISCONNECTED",
        "CAD_BUSY",
        "SETTING_NOT_RETAINED",
        "SETTING_PENDING_RESTORE",
        "CHECKPOINT_DIVERGED",
        "DEPENDENT_FEATURES",
        "STEP_NEEDS_PLAN",
    ):
        section = doc.split(f"### {code}\n", 1)[1].split("\n### ", 1)[0]
        assert "**Meaning:**" in section and "**What to do:**" in section
    assert 0 < doc.index("--doctor") < doc.index("--selftest")


def test_live_acceptance_script_lists_cases_without_com() -> None:
    code = (
        "import runpy, sys\n"
        "sys.argv = ['validate_live_090.py', '--list']\n"
        "try:\n"
        "    runpy.run_path(%r, run_name='__main__')\n"
        "except SystemExit as done:\n"
        "    assert not done.code\n"
        "assert not {'pythoncom', 'win32com', 'comtypes'} & set(sys.modules)\n"
    ) % str(LIVE_SCRIPT)
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert [line.split()[0] for line in done.stdout.splitlines()] == LIVE_CASES


def _literal(node):
    """The value of an argument, or ... when it is only known in a live run."""
    try:
        return ast.literal_eval(node)
    except ValueError:
        return ...


async def test_live_acceptance_calls_fit_the_tools(tmp_path, monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(LIVE_SCRIPT.parent))
    script = importlib.import_module(LIVE_SCRIPT.stem)
    app = server.ProApplication(Backend(), tmp_path)
    await app.initialize()
    schemas = app.schemas
    signature, calls = inspect.signature(script.Live.call), 0
    for node in ast.walk(ast.parse(LIVE_SCRIPT.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in ("call", "reply") and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "live"):
            continue
        calls += 1
        where, tool = f"line {node.lineno}", ast.literal_eval(node.args[0])
        given = {word.arg: _literal(word.value) for word in node.keywords if word.arg}
        signature.bind(None, *[_literal(value) for value in node.args], **given)  # `name` once named the tool itself.
        given.pop("refused", None)
        schema = schemas[tool]
        assert set(given) <= set(schema["properties"]), where
        if all(word.arg for word in node.keywords) and len(node.args) == 1:
            assert set(schema.get("required", ())) <= set(given), where
        for key, value in given.items():
            if value is not ...:
                assert not list(Draft202012Validator(schema["properties"][key]).iter_errors(value)), f"{where}: {key}"
    assert calls > 60


def test_live_cases_do_not_share_file_names() -> None:
    users = {}  # All cases of a run work in one folder.
    for case in LIVE_SCRIPT.read_text(encoding="utf-8").split("\n@case\n")[1:]:
        for name in set(re.findall(r'"([\w-]+\.(?:sld\w+|stl|csv))"', case)):
            users.setdefault(name.casefold(), []).append(case.split("(", 1)[0])
    assert len(users) > 15
    assert {name: cases for name, cases in users.items() if len(cases) > 1} == {}


async def test_live_acceptance_gives_every_setting_back(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(LIVE_SCRIPT.parent))
    script = importlib.import_module(LIVE_SCRIPT.stem)
    values = {}

    class Target:
        def __init__(self, app, scope):
            assert scope == "system"

        def number(self, key):
            return None if key == "anti_aliasing" else 1

        def read(self, key):
            return values.setdefault(key, [3, 0.001, 0.1] if key == "stl_quality" else 1)

        def write(self, key, value):
            values[key] = value
    monkeypatch.setattr(settings, "_Target", Target)
    live = script.Live(None, None, None)

    async def native(function):
        return function(SimpleNamespace(_ensure=lambda: None))
    live.native = native
    own = await live.settings()
    assert own["stl_quality"] == [3, 0.001, 0.1] and "anti_aliasing" not in own and "unit_system" not in own
    values.update(stl_quality=1, undo_steps=7)
    found = await live.settings(own)
    assert (found["stl_quality"], found["undo_steps"]) == (1, 7)
    assert await live.settings() == own
    monkeypatch.setattr(Target, "write", lambda self, key, value: None)
    values["undo_steps"] = 7
    with pytest.raises(RuntimeError, match="did not come back"):
        await live.settings(own)


@pytest.fixture
def live_run(monkeypatch, tmp_path):
    """The live script with two cases, one setting and a server without SOLIDWORKS."""
    monkeypatch.syspath_prepend(str(LIVE_SCRIPT.parent))
    script = importlib.import_module(LIVE_SCRIPT.stem)
    now, backups = {"undo_steps": 100}, []

    async def nothing(*args, **values):
        return None

    async def change(live):
        now["undo_steps"] = 7
        backups.append(settings.backup_folder())

    async def read(live, own=None):
        found = dict(now)
        if own is not None:
            now.update(own)
        return found

    async def call(live, tool, arguments=None, /, **values):
        return {"connected": True, "revision": "34"}
    app = SimpleNamespace(initialize=nothing, registry=SimpleNamespace(drain=nothing))
    monkeypatch.setattr("solidworks_mcp_pro.backend.NativeBackend", lambda: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr("solidworks_mcp_pro.server.ProApplication", lambda backend, folder: app)
    monkeypatch.setattr(script, "CASES", {"first": change, "second": change})
    for name, function in (("settings", read), ("call", call), ("native", nothing), ("close_owned", nothing)):
        monkeypatch.setattr(script.Live, name, function)
    return SimpleNamespace(script=script, now=now, backups=backups, folder=tmp_path, output=tmp_path / "receipt.json")


async def test_live_run_gives_the_settings_back_and_leaves_the_backups_of_the_user_alone(live_run) -> None:
    usual = settings.backup_folder()
    receipt = await live_run.script.run(["first", "second"], live_run.folder, live_run.output)
    assert [row["settings_put_back"] for row in receipt["cases"]] == [["undo_steps"]] * 2
    assert receipt["settings_are_back"] is True and live_run.now == {"undo_steps": 100}
    assert live_run.backups == [live_run.folder / "settings-backups"] * 2 and settings.backup_folder() == usual


async def test_live_run_says_when_the_settings_are_not_back(live_run, monkeypatch, capsys) -> None:
    async def refuse(live, own=None):
        if own is not None:
            raise RuntimeError("these settings of the user did not come back: undo_steps")
        return dict(live_run.now)
    monkeypatch.setattr(live_run.script.Live, "settings", refuse)
    receipt = await live_run.script.run(["first", "second"], live_run.folder, live_run.output)
    assert [row["name"] for row in receipt["cases"]] == ["first"] and receipt["ok"] is False
    assert "undo_steps" in receipt["cases"][0]["settings_error"] and receipt["settings_are_back"] is False
    saved = live_run.folder / "settings-before.json"
    assert f'--put-back "{saved}"' in capsys.readouterr().err
    assert json.loads(saved.read_text(encoding="utf-8")) == {"undo_steps": 100}
    assert json.loads(live_run.output.read_text(encoding="utf-8")) == receipt


async def test_live_run_restores_the_settings_of_an_earlier_run(live_run) -> None:
    live_run.now["undo_steps"] = 7
    receipt = await live_run.script.run([], live_run.folder, live_run.output, {"undo_steps": 100})
    assert receipt["ok"] is True and receipt["cases"] == [] and live_run.now == {"undo_steps": 100}


def test_put_back_takes_only_a_file_with_usable_settings(live_run, tmp_path, capsys) -> None:
    parser, file = argparse.ArgumentParser(), tmp_path / "settings-before.json"
    file.write_text('{"undo_steps": 100, "stl_quality": [3, 0.001, 0.1]}', encoding="utf-8")
    assert live_run.script._settings_in(file, parser) == {"undo_steps": 100, "stl_quality": [3, 0.001, 0.1]}
    for text in ('{}', '[1]', '{"undo_steps": "many"}', '{"unknown": 1}', '{"unit_system": 3}', 'no json'):
        file.write_text(text, encoding="utf-8")
        with pytest.raises(SystemExit):
            live_run.script._settings_in(file, parser)
    assert "--put-back needs" in capsys.readouterr().err


async def test_live_acceptance_waits_while_another_server_uses_solidworks(monkeypatch) -> None:
    monkeypatch.syspath_prepend(str(LIVE_SCRIPT.parent))
    script = importlib.import_module(LIVE_SCRIPT.stem)
    asked = []

    async def locked(factory):
        asked.append("native")
        if len(asked) < 3:
            raise CadBusyError("busy")
        return {"value": 5}

    async def call(tool, arguments):
        asked.append(tool)
        answer = {"ok": False, "code": "CAD_BUSY", "message": "busy"} if len(asked) < 5 else {"ok": True}
        return SimpleNamespace(structuredContent=answer)
    live = script.Live(SimpleNamespace(_locked=locked, call=call), None, None)
    assert await live.native(None) == 5 and asked == ["native"] * 3
    assert await live.call("get_status") == {"ok": True} and asked[3:] == ["get_status"] * 2
    monkeypatch.setattr(script, "BUSY_SECONDS", -1)
    asked.clear()
    with pytest.raises(CadBusyError):
        await live.native(None)


def test_live_acceptance_script_needs_confirmation() -> None:
    done = subprocess.run([sys.executable, str(LIVE_SCRIPT)], capture_output=True, text=True, timeout=30)
    assert done.returncode == 2 and "--confirm-live" in done.stderr


def test_security_and_contributing_without_email() -> None:
    for rel in ("SECURITY.md", "CONTRIBUTING.md"):
        path = ROOT / rel
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        assert text.strip()
        assert not EMAIL.search(text)


def test_guide_is_current() -> None:
    guide = _text("src/solidworks_mcp_pro/guide.md")
    assert VERSION in guide
    assert "allow_edit" in guide
    assert "v0.7.0" not in guide
    start = guide.split("<!-- topic: start -->")[1].split("<!-- topic:")[0]
    assert "pro_doctor" in start and "--doctor" in start
