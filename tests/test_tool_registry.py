"""Each PRO tool is declared once; counts and profiles follow the declarations."""
import ast
from pathlib import Path

import pytest

from solidworks_mcp_pro import fast_tools, profiles, server, tool_registry
from solidworks_mcp_pro.native import catalogue, mesh
from solidworks_mcp_pro.native.descriptions import TOOL_DESCRIPTIONS
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.fast_tools import object_schema
from solidworks_mcp_pro.release_tools import release_tools
from solidworks_mcp_pro.tool_registry import CHANGES, ORDER_080, READS, REGISTRY, pro_tool


SOURCE = Path(server.__file__).parent
MODULES = {"tools_core": 13, "tools_workflows": 7, "tools_visualize": 9, "tools_assembly": 6}


@pytest.fixture
def scratch_registry():
    """Let a test declare tools without leaving them in the real registry."""
    declared = dict(REGISTRY)
    yield
    REGISTRY.clear()
    REGISTRY.update(declared)


def test_old_tools_keep_their_order_and_later_tools_follow(scratch_registry):
    assert len(ORDER_080) == len(set(ORDER_080)) == 35
    for name in ("pro_zz_first", "pro_aa_second"):
        @pro_tool(name, "Later tool.", object_schema({}), annotations=READS)
        async def later(app, args):
            return {"ok": True}
    names = [tool.name for tool in tool_registry.tools()]
    assert names[:35] == list(ORDER_080)
    assert names[-2:] == ["pro_zz_first", "pro_aa_second"]


def test_second_declaration_of_a_name_raises(scratch_registry):
    before = REGISTRY["pro_result"]
    with pytest.raises(ValueError, match="pro_result"):
        @pro_tool("pro_result", "Again.", object_schema({}), annotations=READS)
        async def again(app, args):
            return {"ok": True}
    assert REGISTRY["pro_result"] is before


def test_modules_hold_the_planned_tools():
    for module, count in MODULES.items():
        held = [spec for spec in REGISTRY.values() if spec.handler.__module__ == f"solidworks_mcp_pro.{module}"
                and spec.name in ORDER_080]
        assert len(held) == count, module


def test_listed_tools_are_copies_of_the_declarations():
    tool = server.pro_tools()[0]
    tool.inputSchema["properties"]["leak"] = {}
    tool.annotations.readOnlyHint = False
    fresh = server.pro_tools()[0]
    assert "leak" not in fresh.inputSchema["properties"] and fresh.annotations.readOnlyHint is True


def test_flags_match_080():
    assert server.LOCK_FREE == {
        "pro_capabilities", "pro_operations", "pro_operation", "pro_audit_tail", "pro_tool_help", "pro_result",
        "pro_inspect_stl", "pro_preview_stl", "pro_connection_doctor", "pro_visualize_render_project", "pro_call"}
    assert fast_tools.NEW_WORKFLOWS == {
        "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job", "pro_validate_design",
        "pro_variant_study", "pro_shot_pack"}
    assert {spec.name for spec in REGISTRY.values() if spec.raw and spec.name in ORDER_080} == {
        "pro_capabilities", "pro_tool_help", "pro_result", "pro_connection_doctor", "pro_capture_view"}
    plan = REGISTRY["pro_run_plan"]
    assert plan.skips_lock({}) and plan.skips_lock({"dry_run": True}) and not plan.skips_lock({"dry_run": False})
    assert REGISTRY["pro_result"].skips_lock({}) and not REGISTRY["pro_diagnose"].skips_lock({})


def test_old_entry_points_keep_their_meaning():
    assert [tool.name for tool in fast_tools.fast_tools()] == [
        "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job", "pro_result", "pro_tool_help"]
    assert [tool.name for tool in release_tools()] == [
        "pro_connection_doctor", "pro_validate_design", "pro_variant_study", "pro_shot_pack"]
    assert fast_tools.COMPACT_TOOLS is profiles.COMPACT_TOOLS
    assert server.READ_ONLY is catalogue.READ_ONLY


def test_profiles_need_neither_mcp_nor_com():
    tree = ast.parse((SOURCE / "profiles.py").read_text(encoding="utf-8"))
    imported = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert [node for node in imported if getattr(node, "module", None) != "__future__"] == []
    assert profiles.PROFILES == ("full", "compact", "live")
    assert profiles.published("new_part", "full") and not profiles.published("new_part", "compact")
    assert profiles.published("pro_result", "compact")
    assert profiles.COMPACT_TOOLS <= set(REGISTRY) and profiles.LIVE_TOOLS <= set(REGISTRY)
    assert profiles.published("pro_call", "live") and not profiles.published("pro_call", "full")
    with pytest.raises(ValueError, match="tool_profile"):
        profiles.published("pro_result", "tiny")


def test_dispatch_is_a_lookup():
    tree = ast.parse((SOURCE / "server.py").read_text(encoding="utf-8"))
    dispatch = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.AsyncFunctionDef) and node.name == "_dispatch")
    branches = [node for node in ast.walk(dispatch) if isinstance(node, ast.If)
                and any(isinstance(part, ast.Name) and part.id == "name" for part in ast.walk(node.test))]
    assert len(branches) <= 2
    assert not [node for node in ast.walk(dispatch) if isinstance(node, ast.Constant)
                and isinstance(node.value, str) and node.value.startswith("pro_")]


async def test_declared_tool_is_listed_validated_and_called_without_another_edit(scratch_registry, tmp_path):
    class Backend:
        instructions = ""

        async def list_tools(self):
            return []

        async def call(self, name, arguments):
            raise AssertionError("no CAD call expected")

    @pro_tool("pro_extra", "Extra.", object_schema({"n": {"type": "integer"}}, ("n",)), annotations=CHANGES)
    async def extra(app, args):
        return {"ok": True, "doubled": 2 * args["n"]}

    app = server.ProApplication(Backend(), tmp_path)
    await app.initialize()
    assert app.tools[-1].name == "pro_extra"
    assert (await app.call("pro_extra", {"n": 4})).structuredContent["doubled"] == 8
    assert (await app.call("pro_extra", {})).isError


def _add_native(monkeypatch, places):
    if "contracts.json" in places:
        monkeypatch.setitem(catalogue.contracts(), "fake_native", {"type": "object", "properties": {}})
    if "TOOLS" in places:
        monkeypatch.setitem(mesh.TOOLS, "fake_native", lambda session: {"ok": True})
    if "TOOL_DESCRIPTIONS" in places:
        monkeypatch.setitem(TOOL_DESCRIPTIONS, "fake_native", "A fake native tool.")


PLACES = ("contracts.json", "TOOLS", "TOOL_DESCRIPTIONS")


def test_native_tool_in_all_three_sets_needs_no_count_edit(monkeypatch):
    before = len(catalogue.validate_coverage())
    _add_native(monkeypatch, PLACES)
    implementations = catalogue.validate_coverage()
    assert len(implementations) == before + 1 == len(catalogue.contracts())
    assert implementations["fake_native"] is mesh.TOOLS["fake_native"]


@pytest.mark.parametrize("absent", PLACES)
def test_native_tool_in_two_sets_fails_and_is_named(monkeypatch, absent):
    _add_native(monkeypatch, [place for place in PLACES if place != absent])
    with pytest.raises(CadError) as caught:
        catalogue.validate_coverage()
    assert caught.value.code == "ENGINE_CONTRACT_INCOMPLETE"
    assert "fake_native" in str(caught.value) and absent in str(caught.value)
