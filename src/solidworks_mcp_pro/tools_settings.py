"""PRO tools for settings and for the health of this installation."""
from __future__ import annotations

import asyncio

from mcp import types

from .doctor import FIXES, FULL, SCOPES as DOCTOR_SCOPES, diagnose_server
from .fast_tools import STRING, object_schema
from .native.errors import CadError
from .native.preference_guard import state_path
from .native.worker import _resolve_budget
from .settings import ACTIONS, SCOPES, needs_solidworks, run_settings
from .tool_registry import pro_tool


def server_values(app) -> dict:
    """The current settings of this server; all but the first three are only reported."""
    return {"tool_profile": app.tool_profile, "workspace": str(app.store.root),
            "stall_seconds": _resolve_budget(None), "state_dir": str(state_path().parent),
            "journal_path": str(app.registry.journal_path)}


@pro_tool(
    "pro_settings",
    "List, read, change and restore SOLIDWORKS settings by name, such as units, templates and save options. "
    "catalog lists keys and values. set and restore only preview unless dry_run=false; changes are backed up and read "
    "back. scope=document needs document_path. scope=server writes a client snippet.",
    object_schema({
        "action": {"type": "string", "enum": list(ACTIONS)},
        "scope": {"type": "string", "enum": list(SCOPES), "description": "system unless given."},
        "keys": {"type": "array", "minItems": 1, "maxItems": 42, "items": STRING},
        "values": {"type": "object", "minProperties": 1, "maxProperties": 42,
                   "additionalProperties": {"type": ["boolean", "number", "string"]}},
        "document_path": STRING,
        "allow_edit": {"type": "boolean", "default": False},
        "dry_run": {"type": "boolean", "default": True},
        "backup_id": STRING,
        "force": {"type": "boolean", "default": False,
                  "description": "Restore also what changed since the backup."},
    }, ("action",)),
    # Repeating a call gives the same state, so it needs no request_id.
    annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True,
                                      openWorldHint=False),
    lock_free=lambda args: not needs_solidworks(args["action"], args.get("scope")), raw=True,
)
async def pro_settings(app, args):
    if needs_solidworks(args["action"], args.get("scope")):
        return await app.registry.run("pro_settings", lambda: app._locked(lambda: app.backend.settings(**args)))
    try:
        return await asyncio.to_thread(run_settings, None, **args, server=server_values(app))
    except CadError as exc:
        return exc.result()


@pro_tool(
    "pro_doctor",
    "Find what is wrong with this server, SOLIDWORKS or the client setup. Lists only problems, each with its fix; "
    "never starts SOLIDWORKS or waits for a running call. scope=full adds client files, SOLIDWORKS options and "
    "templates. fix=safe repairs what needs no decision. For fix_kind=confirm ask the user, then make the call in via.",
    object_schema({
        "scope": {"type": "string", "enum": list(DOCTOR_SCOPES), "default": "quick"},
        "fix": {"type": "string", "enum": list(FIXES), "default": "none"},
        "only": {"type": "array", "minItems": 1, "maxItems": len(FULL), "items": STRING,
                 "description": "Run just these check ids."},
    }),
    annotations=types.ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True,
                                      openWorldHint=False),
    # Never behind a render or a stall: that is when it is needed. It asks SOLIDWORKS only while the worker is idle.
    lock_free=lambda args: True, raw=True,
)
async def pro_doctor(app, args):
    try:
        report = await asyncio.to_thread(diagnose_server, app, **args)
    except CadError as exc:
        return exc.result()
    if not report["ok"]:
        # The failure envelope names the first problem that stops CAD work.
        first = next(row for row in report["findings"] if row["severity"] == "error")
        report.update(code="SERVER_BLOCKED", error=first["what"], hint=first["fix"],
                      mutation_started=bool(report["fixed"]))
    return report
