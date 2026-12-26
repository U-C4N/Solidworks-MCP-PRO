import os

from jsonschema import Draft202012Validator
import pytest

from solidworks_mcp_pro.native.catalogue import contracts
from solidworks_mcp_pro.native.descriptions import FIELD_DESCRIPTIONS
from solidworks_mcp_pro.validation import augment_schema, guard_native_write, normalize_args


def home(*parts):
    return os.path.abspath(os.path.join(os.path.expanduser("~"), *parts))


def test_tilde_expands_and_save_part_gains_suffix():
    assert normalize_args("save_part", {"path": "~/x/part"})["path"] == home("x", "part.sldprt")


def test_percent_variable_expands(tmp_path, monkeypatch):
    monkeypatch.setenv("PRO_TEST_DIR", str(tmp_path))
    result = normalize_args("export", {"path": "%PRO_TEST_DIR%/a.step"})
    assert result["path"] == os.path.abspath(os.path.join(str(tmp_path), "a.step"))


def test_dollar_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("b", "SHOULD_NOT_APPEAR")
    path = str(tmp_path / "a$b" / "x.step")
    result = normalize_args("export", {"path": path})["path"]
    assert "$b" in result and "SHOULD_NOT_APPEAR" not in result


@pytest.mark.parametrize("path", ["a.step", "%PRO_UNDEFINED_VAR%/a.step"])
def test_relative_output_is_rejected(path, monkeypatch):
    monkeypatch.delenv("PRO_UNDEFINED_VAR", raising=False)
    with pytest.raises(ValueError) as caught:
        normalize_args("export", {"path": path})
    assert str(caught.value).startswith("RELATIVE_PATH:")


def test_open_part_expands_and_rejects_relative():
    assert normalize_args("open_part", {"path": "~/p.sldprt"})["path"] == home("p.sldprt")
    with pytest.raises(ValueError, match="^RELATIVE_PATH:"):
        normalize_args("open_part", {"path": "p.sldprt"})
    with pytest.raises(ValueError, match="^RELATIVE_PATH:"):
        normalize_args("open_assembly", {"path": "p.sldasm"})


def test_document_path_expands_but_relative_passes_through():
    assert normalize_args("pro_colorize", {"document_path": "~/a.sldasm"})["document_path"] == home("a.sldasm")
    assert normalize_args("pro_colorize", {"document_path": "a.sldasm"})["document_path"] == "a.sldasm"


def test_nul_rejected_and_idempotent(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        normalize_args("export", {"path": str(tmp_path / "a\x00.step")})
    monkeypatch.setenv("PRO_TEST_DIR", str(tmp_path))
    once = normalize_args("save_part", {"path": "%PRO_TEST_DIR%/p", "overwrite": True})
    assert normalize_args("save_part", once) == once
    doc = normalize_args("pro_colorize", {"document_path": "~/a.sldasm"})
    assert normalize_args("pro_colorize", doc) == doc


def test_bom_path_is_optional_and_ends_in_csv(tmp_path):
    assert normalize_args("bom", {"level": "top"}) == {"level": "top"}
    assert normalize_args("bom", {"path": None}) == {"path": None}
    assert guard_native_write("bom", {"overwrite": True}) == {}
    path = normalize_args("bom", {"path": str(tmp_path / "parts")})["path"]
    assert path.endswith("parts.csv")
    (tmp_path / "parts.csv").write_text("x")
    with pytest.raises(ValueError, match="^OUTPUT_EXISTS"):
        guard_native_write("bom", {"path": path})
    assert guard_native_write("bom", {"path": path, "overwrite": True}) == {"path": path}
    with pytest.raises(ValueError, match="^RELATIVE_PATH"):
        normalize_args("bom", {"path": "parts.csv"})


def accepted(tool, **arguments):
    schema = augment_schema(tool, contracts()[tool])
    return Draft202012Validator(schema).is_valid(normalize_args(tool, arguments))


def test_point_inputs_accept_exactly_the_sizes_they_describe():
    checked, wrong = set(), []
    for tool, contract in contracts().items():
        properties = augment_schema(tool, contract)["properties"]
        for field in {"points_mm", "path_mm", "profile_mm", "start_mm", "end_mm", "toward_mm", "about_mm",
                      "point_mm", "offset_mm", "from_dir"} & set(properties):
            text = FIELD_DESCRIPTIONS.get(f"{tool}.{field}") or FIELD_DESCRIPTIONS[field]
            described = {size for size, form in ((2, "[x, y]"), (3, "[x, y, z]")) if form in text}
            many = field in {"points_mm", "path_mm", "profile_mm"}
            validator = Draft202012Validator(properties[field])
            taken = {size for size in (1, 2, 3, 4)
                     if validator.is_valid([[i * 7 + 1] * size for i in range(3)] if many else [1] * size)}
            checked.add((tool, field))
            if taken != described:
                wrong.append((tool, field, sorted(described), sorted(taken)))
    assert not wrong and len(checked) > 20
    for tool in ("add_swept_pipe", "add_swept_profile"):
        assert (tool, "path_mm") in checked


def test_points_of_one_profile_have_one_size():
    assert accepted("add_swept_pipe", diameter_mm=4, path_mm=[[0, 0, 0], [50, 0, 0], [50, 30, 40]])
    assert accepted("add_swept_pipe", diameter_mm=4, path_mm=[[0, 0], [50, 0]])
    assert not accepted("add_swept_pipe", diameter_mm=4, path_mm=[[0, 0, 0], [50, 0]])
    assert not accepted("add_swept_pipe", diameter_mm=4, path_mm=[[0, 0, 0]])


def test_hole_schemas_accept_one_centre_form():
    assert accepted("add_hole", diameter_mm=5, x_mm=1, y_mm=2)
    assert accepted("add_hole", diameter_mm=5, points_mm=[[1, 2]] * 64)
    assert not accepted("add_hole", diameter_mm=5, points_mm=[[1, 2]] * 65)
    assert not accepted("add_hole", diameter_mm=5, points_mm=[[1, 2, 3]])
    assert accepted("add_hole_on_face", diameter_mm=5, face="+z", points_mm=[[1, 2, 3]])
    for tool, arguments in (("add_hole", {}), ("add_hole", {"x_mm": 1}), ("add_hole", {"x_mm": 1, "points_mm": [[1, 2]]}),
                            ("add_hole_on_face", {"x_mm": 1, "y_mm": 2})):
        with pytest.raises(ValueError, match="^INVALID_ARGUMENT: "):
            normalize_args(tool, arguments)


@pytest.mark.parametrize("tool,good,bad", [
    ("cut_revolve", {"profile_mm": [[1, 0], [2, 0], [2, 1]]}, {"profile_mm": [[1, 0], [2, 0]]}),
    ("custom_properties", {"action": "set", "properties": {"Malzeme": "Çelik", "n": 2, "b": True}},
     {"action": "set", "properties": {"a": None}}),
    ("custom_properties", {}, {"action": "list"}),
    ("configurations", {"action": "set_dimension", "scope": "named", "configurations": ["S"]}, {"action": "copy"}),
    ("list_faces", {"fields": ["id"], "limit": 500, "offset": 0, "compact": True}, {"limit": 501}),
    ("list_edges", {"limit": 1}, {"limit": 0}),
    ("list_features", {"compact": True, "user_only": True}, {"offset": -1}),
    ("bom", {"level": "top", "properties": ["PartNo"], "overwrite": False}, {"level": "indented"}),
    ("measure", {"a": "+z", "b": None}, {"b": "+z"}),
    ("rename_feature", {"name": "a", "new_name": "b"}, {"name": "a"})])
def test_new_inputs_are_checked_by_schema(tool, good, bad):
    assert accepted(tool, **good) and not accepted(tool, **bad)
