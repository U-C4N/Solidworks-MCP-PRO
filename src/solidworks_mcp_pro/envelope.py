"""One error envelope for every failed tool result.

``normalize_failure`` takes a tool result dict and, when it describes a
failure, returns a new dict that keeps every existing key and adds the
top-level ``code``, ``message``, ``hint``, ``retryable`` and
``mutation_started`` keys. Successful results come back as an unchanged copy.
"""

from __future__ import annotations

import re
from typing import Any

HINTS: dict[str, str] = {
    "DOCUMENT_NOT_AUTHORIZED": (
        "Pass allow_edit=true for a document you opened yourself, or open it with this server first."
    ),
    "DOCUMENT_MISMATCH": (
        "Re-read the active document and pass the path or title of the document you mean to change."
    ),
    "DOCUMENT_READ_ONLY": (
        "Close the document in SOLIDWORKS and reopen it with write access, or save to a new path."
    ),
    "NOT_CONNECTED": "Start SOLIDWORKS, then call `get_status` to attach to it before trying again.",
    "NO_ACTIVE_DOCUMENT": "Open or create a document in SOLIDWORKS, then call the tool again.",
    "ACTIVE_DOCUMENT_CHANGED": (
        "Check which document is active now and repeat the call against the intended document."
    ),
    "OUTPUT_EXISTS": "Choose a new output path or pass overwrite=true to replace the existing file.",
    "OUTPUT_IS_DIRECTORY": "Pass a file path, not a directory, as the output path.",
    "OUTPUT_DIRECTORY_NOT_EMPTY": (
        "Choose an empty or new output directory, or pass overwrite=true if replacing it is intended."
    ),
    "RELATIVE_PATH": "Pass an absolute path, such as C:\\Work\\part.sldprt, instead of a relative one.",
    "INVALID_ARGUMENT": "Fix the argument named in field or message and call the tool again.",
    "LARGE_FILE_OPT_IN_REQUIRED": (
        "Pass allow_large=true to confirm that processing this large file is intended."
    ),
    "SAVE_PATH_REQUIRED": "Pass an absolute save path because this document has never been saved.",
    "OPERATION_CAPACITY": (
        "Wait for a running operation to finish or cancel one, then start this operation again."
    ),
    "OPERATION_EXPIRED": (
        "Its result is no longer stored, so inspect the document and use a new request_id for new work."
    ),
    "OPERATION_RESULT_EXPIRED": (
        "This request_id was already used, so inspect the document and use a new request_id for new work."
    ),
    "OPERATION_KEY_CONFLICT": (
        "Use a new idempotency key, or resend the exact same arguments with the existing key."
    ),
    "NATIVE_WORKER_STALLED": (
        "Wait a moment and retry, or close any open SOLIDWORKS dialog that may be blocking the worker."
    ),
    "NATIVE_QUEUE_FULL": "Wait for queued native calls to finish, then retry this call.",
    "VISUALIZE_RENDERER_BUSY": "Wait for the current Visualize render to finish, then retry.",
    "RENDERER_BUSY": "Wait for the running Visualize renderer to finish, then retry.",
    "CAD_BUSY": (
        "Another SolidWorks MCP PRO process is using SOLIDWORKS, so wait for it or close it, then retry."
    ),
    "OUTPUT_REUSED": "Give each plan step its own output path, or pass overwrite=true on the later step.",
    "WORKER_CLOSED": "The server is shutting down, so restart it and then call the tool.",
    "UNSAVED_CHANGES_PRESENT": (
        "Ask the user whether to keep the unsaved changes, then save the document or discard them explicitly."
    ),
    "SOLIDWORKS_NOT_ATTACHABLE": (
        "Wait until SOLIDWORKS has started, and run it and this server with the same Windows privileges."
    ),
    "CAD_POSTCONDITION_FAILED": (
        "Inspect the document state, undo any partial change if needed, and adjust the request."
    ),
    "SETTING_NOT_RETAINED": (
        "See rollback for the other values of this call; leave this setting out or change it in SOLIDWORKS."
    ),
    "SETTING_PENDING_RESTORE": (
        "Restart this server with SOLIDWORKS open so that it restores the earlier value, then try again."
    ),
    "SETTING_UNSUPPORTED": "Leave out the settings named in keys; this SOLIDWORKS version does not have them.",
    "SETTINGS_BACKUP_INVALID": "Choose another backup from pro_settings action=backups.",
    "SETTINGS_BACKUP_NOT_FOUND": "Use a backup_id from pro_settings action=backups.",
    "SETTINGS_BACKUP_FAILED": "Make the state folder writable; settings are changed only after a backup.",
    "DIMENSION_NOT_FOUND": "Use an exact dimension name from pro_context or `list_dimensions`.",
    "DIMENSION_ALIAS_AMBIGUOUS": "Use one of the exact names in candidates.",
    "DIMENSION_DRIVEN": "Change a driving dimension or the equation that controls this one.",
    "DIMENSION_VALUE_NOT_RETAINED": (
        "See rollback for the state of the model, then try a value that the model and its equations allow."
    ),
    "CHECKPOINT_DIVERGED": (
        "The model was changed outside this server, so read it with pro_context and undo in SOLIDWORKS or by hand."
    ),
    "CHECKPOINT_UNKNOWN": "Use last or a checkpoint named in checkpoints; they end with the document or the server.",
    "DEPENDENT_FEATURES": "Remove or change the features in dependents first, or keep this checkpoint.",
    "REFERENCING_EQUATIONS_PRESENT": "Change or delete the equations that name the feature or dimension first.",
    "UNDO_UNSUPPORTED_DOCUMENT": "Checkpoints work only in parts, so take this change back with Undo in SOLIDWORKS.",
    "UNDO_NOT_POSSIBLE": "Undo to a later checkpoint, or activate the configuration that the message asks for.",
    "UNDO_NOT_VERIFIED": "Read the model with pro_context and compare it with mismatches before you go on.",
    "STEP_NOT_ALLOWED": (
        "Leave this step out: use new to create a document, and open, activate or close documents in separate calls."
    ),
    "STEP_NEEDS_PLAN": "Run this step with pro_run_plan, first as a dry run and then with dry_run=false.",
    "REFERENCE_NOT_FOUND": "Refer to a value that the earlier step returns, or write the name itself.",
    "DRAWING_ISOMETRIC_UNAVAILABLE": (
        "Insert a named view such as front, top or right instead of the isometric view."
    ),
}

RETRYABLE: frozenset[str] = frozenset(
    {
        "NATIVE_QUEUE_FULL",
        "NATIVE_WORKER_STALLED",
        "VISUALIZE_RENDERER_BUSY",
        "RENDERER_BUSY",
        "CAD_BUSY",
        "OPERATION_CAPACITY",
    }
)

PRE_MUTATION: frozenset[str] = frozenset(
    {
        "DOCUMENT_NOT_AUTHORIZED",
        "DOCUMENT_MISMATCH",
        "DOCUMENT_READ_ONLY",
        "NOT_CONNECTED",
        "NO_ACTIVE_DOCUMENT",
        "OUTPUT_EXISTS",
        "OUTPUT_IS_DIRECTORY",
        "OUTPUT_DIRECTORY_NOT_EMPTY",
        "RELATIVE_PATH",
        "INVALID_ARGUMENT",
        "LARGE_FILE_OPT_IN_REQUIRED",
        "SAVE_PATH_REQUIRED",
        "OPERATION_CAPACITY",
        "OPERATION_KEY_CONFLICT",
        "OPERATION_RESULT_EXPIRED",
        "NATIVE_WORKER_STALLED",
        "NATIVE_QUEUE_FULL",
        "CAD_BUSY",
        "OUTPUT_REUSED",
        "WORKER_CLOSED",
        "UNSAVED_CHANGES_PRESENT",
        "SETTING_PENDING_RESTORE",
        "SETTING_UNSUPPORTED",
        "SETTINGS_BACKUP_INVALID",
        "SETTINGS_BACKUP_NOT_FOUND",
        "SETTINGS_BACKUP_FAILED",
        "SOLIDWORKS_NOT_ATTACHABLE",
        "VISUALIZE_RENDERER_BUSY",
        "RENDERER_BUSY",
        "DIMENSION_ALIAS_AMBIGUOUS",
        "DIMENSION_DRIVEN",
        "CHECKPOINT_DIVERGED",
        "CHECKPOINT_UNKNOWN",
        "DEPENDENT_FEATURES",
        "REFERENCING_EQUATIONS_PRESENT",
        "UNDO_UNSUPPORTED_DOCUMENT",
        "UNDO_NOT_POSSIBLE",
        "STEP_NOT_ALLOWED",
        "STEP_NEEDS_PLAN",
    }
)

GENERIC_CODES: frozenset[str] = frozenset({"TOOL_ERROR", "OPERATION_FAILED"})
DEFAULT_CODE = "TOOL_ERROR"

_EXCEPTION_PREFIX = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception): ")
_CODE_PREFIX = re.compile(r"^([A-Z][A-Z0-9_]{2,63}): ")
INDETERMINATE_FLAGS = ("outcome_may_be_indeterminate", "changes_may_remain", "partial_state_possible")
_FAILED_STATUSES = frozenset({"failed", "error"})


def _is_failure(data: dict[str, Any]) -> bool:
    ok = data.get("ok")
    if ok is not None:
        return ok is False
    if data.get("isError") is True:
        return True
    return str(data.get("status") or "").lower() in _FAILED_STATUSES


def _code_value(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _raw_message(data: dict[str, Any]) -> str:
    error = data.get("error")
    if isinstance(error, dict):
        for key in ("message", "error", "detail"):
            value = error.get(key)
            if isinstance(value, str) and value:
                return value
    elif isinstance(error, str) and error:
        return error
    value = data.get("message")
    if isinstance(value, str) and value:
        return value
    if error is not None and not isinstance(error, dict):
        return str(error)
    return ""


def _split_prefix(message: str) -> tuple[str | None, str]:
    """Return (code prefix, rest) or (None, original message)."""
    stripped = _EXCEPTION_PREFIX.sub("", message, count=1)
    match = _CODE_PREFIX.match(stripped)
    if match is None:
        return None, message
    return match.group(1), stripped[match.end():]


def normalize_failure(data: dict) -> dict:
    """Return a copy of ``data`` with the error-envelope keys added on failure."""
    out = dict(data)
    if not _is_failure(data):
        return out

    error = data.get("error")
    error_dict = error if isinstance(error, dict) else {}
    code = (
        _code_value(data.get("code"))
        or _code_value(error_dict.get("code"))
        or _code_value(data.get("error_code"))
    )

    raw = _raw_message(data)
    prefix, rest = _split_prefix(raw)
    message = raw
    if prefix is not None and (code is None or code in GENERIC_CODES or code == prefix):
        code = prefix
        message = rest
    if code is None:
        code = DEFAULT_CODE
    if not message:
        message = code

    explicit_mutation = data.get("mutation_started")
    if isinstance(explicit_mutation, bool):
        mutation_started: bool | None = explicit_mutation
    elif code in PRE_MUTATION:
        mutation_started = False
    elif any(data.get(flag) is True for flag in INDETERMINATE_FLAGS):
        mutation_started = True
    else:
        mutation_started = None

    explicit_retryable = data.get("retryable")
    if isinstance(explicit_retryable, bool):
        retryable = explicit_retryable
    else:
        retryable = code in RETRYABLE and mutation_started is not True

    existing_hint = data.get("hint")
    hint = existing_hint if isinstance(existing_hint, str) and existing_hint else HINTS.get(code)

    out["code"] = code
    out["message"] = message
    out["hint"] = hint
    out["retryable"] = retryable
    out["mutation_started"] = mutation_started
    return out
