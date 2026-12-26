"""Crash-safe record of SOLIDWORKS user preferences changed temporarily.

A system preference lives in the SOLIDWORKS registry, so one changed for a
single native call stays changed when this process dies before restoring it.
`temporary` records the values to restore before the first write and drops the
record once the restore is verified; `restore_pending` puts back whatever a
crashed session left behind.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import math
import os
from pathlib import Path
from uuid import uuid4

FILE_NAME = "pending-preferences.json"
# Kind -> ending of ISldWorks.Get/SetUserPreference...
SUFFIXES = {"toggle": "Toggle", "integer": "IntegerValue", "double": "DoubleValue", "string": "StringValue"}
_TYPES = {"toggle": (bool,), "integer": (int,), "double": (int, float), "string": (str,)}


class PreferenceRestoreError(RuntimeError):
    """A temporary change could not be taken back; its record stays for the next session."""

    def __init__(self, problems: list[str], failure: BaseException | None):
        super().__init__("; ".join(problems))
        self.failure = failure


def state_path() -> Path:
    folder = os.environ.get("SOLIDWORKS_MCP_PRO_STATE_DIR")
    if folder:
        return Path(folder) / FILE_NAME
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "solidworks-mcp-pro" / FILE_NAME
    return Path.home() / ".solidworks-mcp-pro" / FILE_NAME


def valid(kind: str, value) -> bool:
    """Whether value has the type of this preference kind."""
    return type(value) in _TYPES.get(kind, ()) and (kind != "double" or math.isfinite(value))


def same(kind: str, left, right) -> bool:
    if kind == "double" and valid(kind, left) and valid(kind, right):
        return math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-12)
    return left == right


def read(app, kind: str, pref_id: int):
    value = getattr(app, "GetUserPreference" + SUFFIXES[kind])(pref_id)
    return bool(value) if kind == "toggle" else value


def write(app, kind: str, pref_id: int, value):
    return getattr(app, "SetUserPreference" + SUFFIXES[kind])(pref_id, value)


def major_revision(app) -> int | None:
    """34 for SOLIDWORKS 2026; None when the application does not say."""
    try:
        return int(str(app.RevisionNumber()).split(".")[0])
    except Exception:
        return None


def pending() -> list[dict]:
    """Recorded originals; a missing, unreadable or malformed record counts as none."""
    try:
        data = json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    toggles = data.get("toggles")
    # Version 1 knew only toggles, by number.
    entries = [{"kind": "toggle", "id": int(key), "original": value, "revision": None}
               for key, value in toggles.items()
               if key.isascii() and key.isdigit()] if isinstance(toggles, dict) else []
    if isinstance(data.get("entries"), list):
        entries += data["entries"]
    return [{"kind": entry["kind"], "id": entry["id"], "original": entry["original"], "revision": entry["revision"]}
            for entry in entries
            if isinstance(entry, dict) and type(entry.get("id")) is int and type(entry.get("kind")) is str
            and valid(entry["kind"], entry.get("original"))
            and type(entry.setdefault("revision", None)) in (int, type(None))]


def applies(entry: dict, revision: int | None) -> bool:
    """Each major version keeps its own registry; an unknown revision matches every one."""
    return entry["revision"] is None or revision is None or entry["revision"] == revision


def write_json(path: Path, value) -> None:
    """Replace path with value as one step, so a crash leaves the old or the new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_file = path.with_name(f"{path.name}.{uuid4().hex}.tmp")
    try:
        temporary_file.write_text(json.dumps(value, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        os.replace(temporary_file, path)
    except BaseException:
        try:
            temporary_file.unlink()
        except OSError:
            pass
        raise


def _write(entries: list[dict]) -> None:
    if entries:
        write_json(state_path(), {"version": 2, "entries": entries})
    else:
        state_path().unlink(missing_ok=True)


def _key(entry: dict) -> tuple:
    return entry["kind"], entry["id"], entry["revision"]


def _add(entries: list[dict]) -> list[dict]:
    """Record entries; returns those that were not recorded yet.

    An original that is already there is older and therefore the user's own.
    """
    current = pending()
    known = {_key(entry) for entry in current}
    added = [entry for entry in entries if _key(entry) not in known]
    if added:
        _write(current + added)
    return added


def _drop(entries: list[dict]) -> None:
    # Read again so an entry made meanwhile by another process is not lost.
    keys = {_key(entry) for entry in entries}
    if keys and state_path().exists():
        _write([entry for entry in pending() if _key(entry) not in keys])


def mark(pref_id: int, original, kind: str = "toggle", *, revision: int | None = None) -> None:
    _add([{"kind": kind, "id": pref_id, "original": original, "revision": revision}])


def clear(pref_id: int, kind: str = "toggle") -> None:
    """Drop the record of one preference for every revision."""
    _drop([entry for entry in pending() if (entry["kind"], entry["id"]) == (kind, pref_id)])


def _put_back(app, wanted: list[tuple]) -> list[str | None]:
    """Write (kind, id, original) in order, then verify all; one problem or None per item.

    Preferences can change one another, so nothing is verified before the last write.
    """
    problems: list[str | None] = [None] * len(wanted)
    for index, (kind, pref_id, original) in enumerate(wanted):
        try:
            if not same(kind, read(app, kind, pref_id), original):
                write(app, kind, pref_id, original)
        except Exception as exc:
            problems[index] = str(exc)
    for index, (kind, pref_id, original) in enumerate(wanted):
        try:
            value = read(app, kind, pref_id)
            if same(kind, value, original):
                problems[index] = None
            else:
                problems[index] = problems[index] or f"expected {original!r}, native readback {value!r}"
        except Exception as exc:
            problems[index] = str(exc)
    return problems


@contextmanager
def temporary(app, preferences: list[tuple]):
    """Restore preferences, given as (kind, id, name), when the block ends.

    Yields {(kind, id): original}. They are restored in the given order. When one
    cannot be restored, PreferenceRestoreError names it and all records stay.
    """
    originals = {(kind, pref_id): read(app, kind, pref_id) for kind, pref_id, _ in preferences}
    revision = major_revision(app)
    try:
        added = _add([{"kind": kind, "id": pref_id, "original": original, "revision": revision}
                      for (kind, pref_id), original in originals.items()])
    except OSError:
        # The record is a crash safeguard only; an unwritable state folder must
        # not block modelling or turn a verified restore into a failure.
        added = []
    failure = None
    try:
        yield originals
    except BaseException as exc:
        failure = exc
        raise
    finally:
        problems = _put_back(app, [(kind, pref_id, originals[kind, pref_id]) for kind, pref_id, _ in preferences])
        named = [f"{name}: {problem}" for (_, _, name), problem in zip(preferences, problems) if problem]
        if named:
            raise PreferenceRestoreError(named, failure) from failure
        try:
            _drop(added)
        except OSError:
            pass


def restore_pending(app) -> list[int]:
    """Restore recorded preferences on `app`; returns the ids verified as restored.

    An entry of another major revision, or whose readback still differs, stays
    recorded for a later session.
    """
    entries = pending()
    if not entries:
        return []
    revision = major_revision(app)
    entries = [entry for entry in entries if applies(entry, revision)]
    problems = _put_back(app, [(entry["kind"], entry["id"], entry["original"]) for entry in entries])
    restored = [entry for entry, problem in zip(entries, problems) if problem is None]
    _drop(restored)
    return [entry["id"] for entry in restored]


def unrestored(app) -> str | None:
    """What restore_pending could not put back on this application, or None."""
    entries = pending()
    if not entries:
        return None
    revision = major_revision(app)
    left = [f"{entry['kind']} {entry['id']}" for entry in entries if applies(entry, revision)]
    return "Temporary SOLIDWORKS preferences are not restored yet: " + ", ".join(left) if left else None
