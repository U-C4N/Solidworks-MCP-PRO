import copy
import re

import pytest

from solidworks_mcp_pro.envelope import HINTS, PRE_MUTATION, RETRYABLE, normalize_failure
from solidworks_mcp_pro.native.catalogue import contracts


def test_success_is_unchanged():
    data = {"ok": True, "x": 1}
    assert normalize_failure(data) == {"ok": True, "x": 1}


def test_plain_code_and_string_error():
    out = normalize_failure({"ok": False, "code": "DOCUMENT_NOT_AUTHORIZED", "error": "msg"})
    assert out["code"] == "DOCUMENT_NOT_AUTHORIZED"
    assert out["message"] == "msg"
    assert out["hint"] == HINTS["DOCUMENT_NOT_AUTHORIZED"]
    assert out["retryable"] is False
    assert out["mutation_started"] is False
    assert out["error"] == "msg"


def test_error_dict_code():
    err = {"code": "VISUALIZE_RENDERER_BUSY", "message": "busy"}
    out = normalize_failure({"ok": False, "status": "failed", "error": dict(err)})
    assert out["code"] == "VISUALIZE_RENDERER_BUSY"
    assert out["message"] == "busy"
    assert out["retryable"] is True
    assert out["error"] == err
    assert out["status"] == "failed"


def test_message_prefix_replaces_generic_code():
    out = normalize_failure(
        {
            "ok": False,
            "code": "TOOL_ERROR",
            "error": "OUTPUT_EXISTS: choose a new path or explicitly pass overwrite=true",
        }
    )
    assert out["code"] == "OUTPUT_EXISTS"
    assert out["message"] == "choose a new path or explicitly pass overwrite=true"


@pytest.mark.parametrize("generic", ["OPERATION_FAILED", None])
def test_message_prefix_replaces_other_generic_or_missing(generic):
    data = {"ok": False, "error": "RELATIVE_PATH: use an absolute path"}
    if generic:
        data["code"] = generic
    out = normalize_failure(data)
    assert out["code"] == "RELATIVE_PATH"
    assert out["message"] == "use an absolute path"


def test_message_prefix_does_not_replace_specific_code():
    out = normalize_failure(
        {"ok": False, "code": "DOCUMENT_MISMATCH", "error": "OUTPUT_EXISTS: nope"}
    )
    assert out["code"] == "DOCUMENT_MISMATCH"


def test_error_code_and_changes_may_remain():
    out = normalize_failure(
        {
            "ok": False,
            "error_code": "CAD_POSTCONDITION_FAILED",
            "error": "x",
            "changes_may_remain": True,
        }
    )
    assert out["code"] == "CAD_POSTCONDITION_FAILED"
    assert out["mutation_started"] is True
    assert out["retryable"] is False
    assert out["error_code"] == "CAD_POSTCONDITION_FAILED"


def test_indeterminate_outcome_means_mutation_started():
    out = normalize_failure(
        {
            "ok": False,
            "code": "NATIVE_API_ERROR",
            "error": "x",
            "outcome_may_be_indeterminate": True,
        }
    )
    assert out["mutation_started"] is True
    assert out["retryable"] is False


def test_partial_state_possible_means_mutation_started():
    out = normalize_failure(
        {"ok": False, "code": "NATIVE_API_ERROR", "error": "x", "partial_state_possible": True}
    )
    assert out["mutation_started"] is True


def test_pre_mutation_code_beats_generic_flag():
    out = normalize_failure(
        {
            "ok": False,
            "code": "OUTPUT_EXISTS",
            "error": "x",
            "outcome_may_be_indeterminate": True,
        }
    )
    assert out["mutation_started"] is False


def test_exception_type_name_stripped_before_prefix_match():
    out = normalize_failure(
        {
            "ok": False,
            "status": "failed",
            "error": {
                "code": "OPERATION_FAILED",
                "message": "ValueError: OUTPUT_EXISTS: choose a new path",
            },
        }
    )
    assert out["code"] == "OUTPUT_EXISTS"
    assert out["message"] == "choose a new path"


def test_unknown_code_without_flags():
    out = normalize_failure({"ok": False, "code": "SOMETHING_NEW", "error": "x"})
    assert out["code"] == "SOMETHING_NEW"
    assert out["hint"] is None
    assert out["retryable"] is False
    assert out["mutation_started"] is None


def test_explicit_retryable_false_stays():
    out = normalize_failure(
        {"ok": False, "code": "NATIVE_QUEUE_FULL", "error": "x", "retryable": False}
    )
    assert out["retryable"] is False


def test_retryable_code_is_retryable_by_default():
    out = normalize_failure({"ok": False, "code": "NATIVE_QUEUE_FULL", "error": "x"})
    assert out["retryable"] is True
    assert out["mutation_started"] is False


def test_mutation_started_blocks_retry():
    out = normalize_failure(
        {"ok": False, "code": "NATIVE_QUEUE_FULL", "error": "x", "mutation_started": True}
    )
    assert out["mutation_started"] is True
    assert out["retryable"] is False


def test_is_error_without_ok_is_failure():
    out = normalize_failure({"isError": True, "error": "x"})
    assert out["code"] == "TOOL_ERROR"
    assert out["message"] == "x"
    assert out["retryable"] is False
    assert out["isError"] is True


def test_field_kept_and_input_not_mutated():
    data = {
        "ok": False,
        "code": "INVALID_ARGUMENT",
        "error": {"code": "INVALID_ARGUMENT", "message": "bad"},
        "field": "/path",
    }
    snapshot = copy.deepcopy(data)
    out = normalize_failure(data)
    assert out["field"] == "/path"
    assert data == snapshot
    assert out is not data


def test_success_returns_new_dict():
    data = {"ok": True, "x": 1}
    out = normalize_failure(data)
    assert out is not data


HINT_CODES = [
    "DOCUMENT_NOT_AUTHORIZED",
    "DOCUMENT_MISMATCH",
    "DOCUMENT_READ_ONLY",
    "NOT_CONNECTED",
    "NO_ACTIVE_DOCUMENT",
    "ACTIVE_DOCUMENT_CHANGED",
    "OUTPUT_EXISTS",
    "OUTPUT_IS_DIRECTORY",
    "OUTPUT_DIRECTORY_NOT_EMPTY",
    "RELATIVE_PATH",
    "INVALID_ARGUMENT",
    "LARGE_FILE_OPT_IN_REQUIRED",
    "SAVE_PATH_REQUIRED",
    "OPERATION_CAPACITY",
    "OPERATION_EXPIRED",
    "OPERATION_RESULT_EXPIRED",
    "OPERATION_KEY_CONFLICT",
    "NATIVE_WORKER_STALLED",
    "NATIVE_QUEUE_FULL",
    "VISUALIZE_RENDERER_BUSY",
    "CAD_POSTCONDITION_FAILED",
    "DRAWING_ISOMETRIC_UNAVAILABLE",
    "CAD_BUSY",
    "OUTPUT_REUSED",
    "WORKER_CLOSED",
    "UNSAVED_CHANGES_PRESENT",
    "SOLIDWORKS_NOT_ATTACHABLE",
    "RENDERER_BUSY",
]


@pytest.mark.parametrize("code", HINT_CODES)
def test_hint_exists_and_is_one_sentence(code):
    hint = HINTS[code]
    assert isinstance(hint, str)
    assert 1 <= len(hint) <= 200
    assert hint.isascii()
    assert hint.endswith(".")
    assert hint.count(". ") == 0


@pytest.mark.parametrize("code", [
    "CAD_BUSY", "OUTPUT_REUSED", "WORKER_CLOSED", "UNSAVED_CHANGES_PRESENT", "SOLIDWORKS_NOT_ATTACHABLE",
    "VISUALIZE_RENDERER_BUSY", "RENDERER_BUSY",
])
def test_refusals_before_any_change_say_so(code):
    assert code in PRE_MUTATION
    out = normalize_failure({"ok": False, "code": code, "error": "x"})
    assert out["mutation_started"] is False and out["hint"]
    assert out["retryable"] is (code in {"CAD_BUSY", "VISUALIZE_RENDERER_BUSY", "RENDERER_BUSY"})
    assert (code in RETRYABLE) is out["retryable"]


def test_hints_name_only_real_tools_and_arguments():
    named = {code: re.findall(r"`([^`]+)`", hint) for code, hint in HINTS.items()}
    assert "get_status" in named["NOT_CONNECTED"]
    assert "connect " not in HINTS["NOT_CONNECTED"]
    assert {name for names in named.values() for name in names} <= set(contracts())
    assert "allow_large=true" in HINTS["LARGE_FILE_OPT_IN_REQUIRED"]


@pytest.mark.parametrize("code", ["OPERATION_EXPIRED", "OPERATION_RESULT_EXPIRED"])
def test_expired_operations_are_never_advised_to_run_again(code):
    hint = HINTS[code].lower()
    assert "inspect the document" in hint and "new request_id" in hint
    assert "again" not in hint
