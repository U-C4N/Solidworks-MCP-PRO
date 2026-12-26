"""Every native tool and field carries a real, unit-bearing description."""
from __future__ import annotations

import json

import pytest

from solidworks_mcp_pro.native.catalogue import READ_ONLY, contracts, list_tools, tool_groups
from solidworks_mcp_pro.native.descriptions import FIELD_DESCRIPTIONS, TOOL_DESCRIPTIONS


def test_every_contract_has_exactly_one_tool_description():
    assert set(TOOL_DESCRIPTIONS) == set(contracts())
    assert len(TOOL_DESCRIPTIONS) == len(contracts())


@pytest.mark.parametrize("name", sorted(contracts()))
def test_tool_description_length_and_no_placeholder(name):
    text = TOOL_DESCRIPTIONS[name]
    assert 40 <= len(text) <= 700, (name, len(text))
    assert "through the independent native SOLIDWORKS engine" not in text


@pytest.mark.parametrize("name", sorted(READ_ONLY))
def test_read_only_tools_say_so(name):
    assert "Read-only" in TOOL_DESCRIPTIONS[name]


@pytest.mark.parametrize("name", ["activate_document", "open_part", "open_assembly", "close_part"])
def test_edit_rights_tools_name_allow_edit(name):
    assert "allow_edit" in TOOL_DESCRIPTIONS[name]


def test_field_descriptions_are_nonempty_text():
    assert FIELD_DESCRIPTIONS
    for key, value in FIELD_DESCRIPTIONS.items():
        assert isinstance(key, str) and key
        assert isinstance(value, str) and value.strip(), key
        if "." in key:
            tool, prop = key.split(".", 1)
            assert tool in contracts(), key
            assert prop in contracts()[tool].get("properties", {}), key


def test_list_tools_applies_tool_and_field_descriptions():
    tools = list_tools()
    assert len(tools) == len(contracts())
    for tool in tools:
        assert tool.description == TOOL_DESCRIPTIONS[tool.name]
        for prop, schema in tool.inputSchema.get("properties", {}).items():
            text = schema.get("description")
            assert isinstance(text, str) and text.strip(), (tool.name, prop)
            if prop.endswith("_mm"):
                assert "mm" in text, (tool.name, prop, text)
            if prop.endswith("_deg"):
                assert "degree" in text, (tool.name, prop, text)


def test_tool_specific_field_override_wins_over_generic():
    by_name = {tool.name: tool for tool in list_tools()}
    for key, value in FIELD_DESCRIPTIONS.items():
        if "." not in key:
            continue
        tool, prop = key.split(".", 1)
        if "description" in contracts()[tool]["properties"][prop]:
            continue
        assert by_name[tool].inputSchema["properties"][prop]["description"] == value


def test_list_tools_never_mutates_contracts():
    before = json.dumps(contracts(), sort_keys=True)
    list_tools()
    list_tools()
    assert json.dumps(contracts(), sort_keys=True) == before


def test_tool_groups_partition_the_catalogue():
    groups = tool_groups()
    assert set(groups) == {"documents", "geometry", "features", "assembly", "topology", "mesh"}
    seen = set()
    for values in groups.values():
        assert values == sorted(values)
        assert not seen & set(values)
        seen |= set(values)
    assert seen == set(contracts())
    assert "open_part" in groups["documents"]


def test_allow_edit_text_does_not_promise_to_take_rights_back():
    field = {tool.name: tool for tool in list_tools()}["activate_document"].inputSchema["properties"]["allow_edit"]
    assert "does not take back" in field["description"]


def test_close_part_offers_an_explicit_discard():
    field = {tool.name: tool for tool in list_tools()}["close_part"].inputSchema["properties"]["discard_changes"]
    assert field["default"] is False and field["type"] == "boolean" and "unsaved" in field["description"]
    assert "UNSAVED_CHANGES_PRESENT" in TOOL_DESCRIPTIONS["close_part"]


def test_self_guarded_tools_exist_and_are_neither_reads_nor_document_operations():
    from solidworks_mcp_pro.native.catalogue import DOCUMENT_OPERATIONS, SELF_GUARDED
    assert SELF_GUARDED == {"rebuild", "custom_properties", "configurations"} and SELF_GUARDED <= set(contracts())
    assert not SELF_GUARDED & (READ_ONLY | DOCUMENT_OPERATIONS)


def test_hole_wizard_size_names_both_spellings():
    field = {tool.name: tool for tool in list_tools()}["add_hole_wizard"].inputSchema["properties"]["size"]
    assert "M6 for clearance holes, M6x1.0 for tapped holes" in field["description"]


@pytest.mark.parametrize("tool,field", [("add_chamfer", "tangent_propagation"), ("delete_feature", "with_absorbed")])
def test_new_options_default_to_the_former_behaviour(tool, field):
    assert contracts()[tool]["properties"][field] == {"default": True, "type": "boolean"}


def test_new_tools_are_classified_by_what_they_do():
    from solidworks_mcp_pro.native.catalogue import DOCUMENT_OPERATIONS, SELF_GUARDED
    new = {"custom_properties", "configurations", "rename_feature", "cut_revolve", "measure", "bom"}
    assert new <= set(contracts())
    assert "measure" in READ_ONLY and "bom" in DOCUMENT_OPERATIONS and "bom" not in READ_ONLY
    assert not {"rename_feature", "cut_revolve"} & (READ_ONLY | DOCUMENT_OPERATIONS | SELF_GUARDED)
    assert "feature:<name>:" in FIELD_DESCRIPTIONS["face"]


def test_cut_revolve_takes_the_arguments_of_add_revolved_profile():
    boss, cut = contracts()["add_revolved_profile"], contracts()["cut_revolve"]
    assert list(boss["properties"]) == list(cut["properties"]) and boss["required"] == cut["required"]


@pytest.mark.parametrize("name", sorted(contracts()))
def test_contract_fields_and_defaults_are_the_handler_signature(name):
    import inspect

    from solidworks_mcp_pro.native.catalogue import handler
    parameters = list(inspect.signature(handler(name)).parameters.values())[1:]
    fields = contracts()[name].get("properties", {})
    assert {p.name for p in parameters if not p.name.startswith("_")} == set(fields)
    for parameter in parameters:
        if "default" in fields.get(parameter.name, {}):
            assert parameter.default == fields[parameter.name]["default"], (name, parameter.name)
