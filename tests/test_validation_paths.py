import os

import pytest

from solidworks_mcp_pro.validation import normalize_args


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
