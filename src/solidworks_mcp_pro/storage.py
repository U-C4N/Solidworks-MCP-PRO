"""Task-owned output storage and a cross-process CAD-operation lease."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
from uuid import uuid4

MAX_ARTIFACTS = 512


def default_workspace() -> Path:
    return Path(os.environ.get("SW_MCP_PRO_WORKSPACE", str(Path.home() / "Documents" / "Solidworks-MCP-PRO"))).resolve()


class ArtifactStore:
    """Files of one workspace plus an index of the newest MAX_ARTIFACTS published ones."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.items: dict[str, tuple[Path, str]] = {}

    def allocate(self, suffix: str) -> Path:
        return self.root / (uuid4().hex + suffix)

    def register(self, path: Path, mime: str) -> str:
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(self.root):
            raise ValueError("Only files generated in the output workspace can be published")
        key = uuid4().hex + resolved.suffix.lower()
        self.items[key] = resolved, mime
        # Only the index is bounded; the files stay in the workspace.
        while len(self.items) > MAX_ARTIFACTS:
            self.items.pop(next(iter(self.items)), None)
        return "solidworks-pro://artifact/" + key

    def read(self, key: str) -> tuple[bytes, str]:
        if key not in self.items:
            raise ValueError("Unknown artifact; generate it in this server session first")
        path, mime = self.items[key]
        if not path.resolve(strict=True).is_relative_to(self.root):
            raise ValueError("Artifact moved outside workspace")
        if path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("Artifact too large for an MCP resource; open the local file")
        return path.read_bytes(), mime


class CadBusyError(RuntimeError):
    """Another process holds the CAD lease; nothing was sent to SOLIDWORKS."""
    code = "CAD_BUSY"
    retryable = True
    mutation_started = False


def _try_lock(path: Path):
    """The open, locked file, or None when another holder has it. Never waits."""
    path.parent.mkdir(parents=True, exist_ok=True)
    file = path.open("a+b")
    try:
        file.seek(0, 2)
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
    except BaseException:
        file.close()
        raise
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file


def _unlock(file) -> None:
    try:
        file.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(file.fileno(), fcntl.LOCK_UN)
    finally:
        file.close()


@contextmanager
def exclusive_file(path: Path | str):
    """Yield whether this block holds the operating-system lock on path; never wait.

    The lock ends with the block or the process. The file itself stays on disk.
    """
    file = _try_lock(Path(path))
    try:
        yield file is not None
    finally:
        if file is not None:
            _unlock(file)


class CadLease:
    """Nonblocking advisory lock shared by PRO instances, not unrelated MCP servers."""
    def __init__(self, path: Path | None = None):
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache")))
        self.path = path or base / "Solidworks-MCP-PRO" / "cad.lock"
        self.file = None

    def __enter__(self):
        self.file = _try_lock(self.path)
        if self.file is None:
            raise CadBusyError("Another PRO process is using CAD. Check its status before retrying.")
        return self

    def __exit__(self, *args):
        if self.file is not None:
            file, self.file = self.file, None
            _unlock(file)
