"""Helpers shared by the PRO bridges: refusals, COM typing, file identity and renderer checks."""
from __future__ import annotations

import ctypes
import hashlib
import os
from pathlib import Path
import sys
from typing import Any


class BridgeError(RuntimeError):
    """A coded failure that says whether it may have changed anything.

    mutation_started False means nothing was changed, True that a change, export
    or render had started, None that the caller cannot tell.
    """

    def __init__(self, code: str, message: str, *, mutation_started: bool | None = False):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.mutation_started = mutation_started


def typed(value: Any, interface: str) -> Any:
    """The early-bound SOLIDWORKS wrapper; None and test doubles pass through."""
    if value is None or not hasattr(value, "_oleobj_"):
        return value
    # Use the independent session's matching early-bound SDK wrappers.
    # Do not attach to another instance or ask default dispatch for type info.
    from .native import binding

    return binding.wrap(value, getattr(binding.module(), interface))


def same_file(left: Any, right: Any) -> bool:
    """Whether two paths name one file, also through a link, junction or mapped drive."""
    if any(not isinstance(path, (str, os.PathLike)) or not os.fspath(path) for path in (left, right)):
        return False
    try:
        return os.path.samefile(left, right)
    except (OSError, ValueError):
        pass
    try:
        # A path that cannot be opened can still be compared by its spelling.
        if "\x00" in str(left) or "\x00" in str(right):
            return False
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))
    except (OSError, ValueError, TypeError):
        return False


def sha256_file(path: Path | str) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def image_content(image: Any) -> dict:
    """Luminance spread of a 64x64 copy; a blank frame has next to none."""
    from PIL import ImageStat

    sample = image.convert("L").resize((64, 64))
    low, high = sample.getextrema()
    deviation = ImageStat.Stat(sample).stddev[0]
    return {"content_uniform": deviation < 1.0 or high - low < 4,
            "luminance_stddev": round(deviation, 3), "luminance_span": high - low}


def flag_uniform_images(result: dict, images: list[dict]) -> None:
    """Warn in result about blank images; the render itself stays a success."""
    uniform = [image["path"] for image in images if image.get("content_uniform")]
    result["content_uniform"] = bool(uniform)
    if uniform:
        result["visual_review_required"] = True
        result["warnings"] = [*result.get("warnings", []), *(
            f"The rendered image is one uniform tone and may be blank; look at it before using it: {path}"
            for path in uniform)]


def renderer_snapshot(names: set[str] | frozenset[str]) -> list[dict]:
    """Running processes with one of the lowercase names, from the Windows process snapshot."""
    if sys.platform != "win32":
        raise BridgeError("WINDOWS_REQUIRED", "Native Visualize rendering requires Windows.")
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for name in ("Process32FirstW", "Process32NextW"):
        function = getattr(kernel, name)
        function.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        function.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise BridgeError("PROCESS_INSPECTION_FAILED",
                          f"Cannot inspect renderer process state: Windows error {ctypes.get_last_error()}.")
    found = []
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        more = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if str(entry.szExeFile).casefold() in names:
                found.append({"pid": int(entry.th32ProcessID), "name": str(entry.szExeFile)})
            more = kernel.Process32NextW(snapshot, ctypes.byref(entry))
        last_error = ctypes.get_last_error()
        if last_error != 18:  # ERROR_NO_MORE_FILES
            raise BridgeError("PROCESS_INSPECTION_FAILED",
                              f"Windows process enumeration did not complete: Windows error {last_error}.")
    finally:
        kernel.CloseHandle(snapshot)
    return sorted(found, key=lambda process: process["pid"])
