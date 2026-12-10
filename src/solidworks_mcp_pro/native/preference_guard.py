"""Crash-safe record of SOLIDWORKS user preferences changed temporarily.

A user-preference toggle lives in the SOLIDWORKS registry, so a toggle turned
off for one native call stays off when this process dies before restoring it.
`mark` records the value to restore before the change, `clear` drops it once the
restore is verified, and `restore_pending` puts back whatever a crashed session
left behind.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import uuid4

FILE_NAME = "pending-preferences.json"


def state_path() -> Path:
    folder = os.environ.get("SOLIDWORKS_MCP_PRO_STATE_DIR")
    if folder:
        return Path(folder) / FILE_NAME
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "solidworks-mcp-pro" / FILE_NAME
    return Path.home() / ".solidworks-mcp-pro" / FILE_NAME


def _read() -> dict[str, bool]:
    """Pending toggles; a missing, unreadable or malformed marker counts as none."""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    toggles = data.get("toggles") if isinstance(data, dict) else None
    if not isinstance(toggles, dict):
        return {}
    pending = {}
    for key, value in toggles.items():
        if isinstance(key, str) and key.isdigit() and type(value) is bool:
            pending[key] = value
    return pending


def _write(toggles: dict[str, bool]) -> None:
    path = state_path()
    if not toggles:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps({"toggles": toggles}, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def mark(pref_id: int, original: bool) -> None:
    toggles = _read()
    toggles[str(int(pref_id))] = bool(original)
    _write(toggles)


def clear(pref_id: int) -> None:
    path = state_path()
    if not path.exists():
        return
    toggles = _read()
    toggles.pop(str(int(pref_id)), None)
    _write(toggles)


def restore_pending(app) -> list[int]:
    """Restore recorded toggles on `app`; returns the ids verified as restored.

    A toggle whose readback still differs keeps its marker for a later session.
    """
    toggles = _read()
    if not toggles:
        return []
    restored = []
    for key, original in sorted(toggles.items(), key=lambda item: int(item[0])):
        pref_id = int(key)
        if bool(app.GetUserPreferenceToggle(pref_id)) != original:
            app.SetUserPreferenceToggle(pref_id, original)
        if bool(app.GetUserPreferenceToggle(pref_id)) == original:
            restored.append(pref_id)
    if restored:
        # Re-read so a mark made meanwhile by another process is not dropped.
        current = _read()
        for pref_id in restored:
            current.pop(str(pref_id), None)
        _write(current)
    return restored
