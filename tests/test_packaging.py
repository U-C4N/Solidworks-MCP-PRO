"""Release-prep checks for 0.9.0: versions, manifest, CI and docs agree."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

import solidworks_mcp_pro
from solidworks_mcp_pro import server, tool_registry
from solidworks_mcp_pro.native.catalogue import contracts
from solidworks_mcp_pro.profiles import PROFILES, published

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.9.0"
NAME = "io.github.U-C4N/solidworks-mcp-pro"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
USER_PATH = re.compile(r"[\\/]+(?:users|home)[\\/]+[^\s\\/<>%\"'`]+", re.I)
LIVE_SCRIPT = ROOT / "scripts" / "validate_live_090.py"
LIVE_CASES = [
    "empty_undo_recording", "chamfer_one_edge", "chamfer_30_degrees", "sweep_start", "delete_with_absorbed",
    "four_hole_cut", "cut_revolve", "save_copy_keeps_path", "close_refuses_unsaved", "custom_property",
    "configuration", "unit_system_and_length_unit", "setting_set_and_restore", "stl_per_component_names",
    "view_repaint_between_steps", "small_preview_not_cropped", "context_selection", "edit_and_undo",
    "bracket_build_time",
]
# Fixed, so that the check needs no git and also runs from a source archive.
PUBLIC_FILES = (
    "README.md", "CHANGELOG.md", "SECURITY.md", "docs/clients.md", "docs/troubleshooting.md",
    "docs/compatibility.md", "docs/fast-workflows.md", "docs/engineering-workflows.md", "docs/native-engine.md",
    "docs/validation.md", "configs/claude-code.example.json", "configs/claude-desktop.example.json",
    "configs/codex.example.toml", "src/solidworks_mcp_pro/guide.md", "scripts/validate_live_090.py",
)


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
    assert entry.split("\n\n")[1].startswith("No live SOLIDWORKS acceptance run: ")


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
