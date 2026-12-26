"""Release-prep checks for 0.8.0: versions, manifest, CI and docs agree."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

import solidworks_mcp_pro

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.8.0"
NAME = "io.github.U-C4N/solidworks-mcp-pro"
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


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


def test_changelog_leads_with_080() -> None:
    changelog = _text("CHANGELOG.md")
    headings = [m.start() for m in re.finditer(r"^## ", changelog, flags=re.M)]
    assert headings
    first = changelog[headings[0]:]
    assert first.startswith("## 0.8.0")
    entry = first[: headings[1] - headings[0]] if len(headings) > 1 else first
    assert "No live SOLIDWORKS acceptance run" in entry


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
    ):
        assert code in doc


def test_security_and_contributing_without_email() -> None:
    for rel in ("SECURITY.md", "CONTRIBUTING.md"):
        path = ROOT / rel
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        assert text.strip()
        assert not EMAIL.search(text)


def test_guide_is_current() -> None:
    guide = _text("src/solidworks_mcp_pro/guide.md")
    assert "0.8.0" in guide
    assert "allow_edit" in guide
    assert "v0.7.0" not in guide
    start = guide.split("<!-- topic: start -->")[1].split("<!-- topic:")[0]
    assert "pro_doctor" in start and "--doctor" in start
