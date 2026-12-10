"""Find modal SOLIDWORKS dialogs through plain Win32 window enumeration (never COM).

A stalled STA call is usually waiting on a message box; reporting its title tells the
user what to click. Only window class, title, visibility and owning process are read.
"""
from __future__ import annotations

import os

_DIALOG_CLASS = "#32770"
_MAX_DIALOGS = 10
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_VM_READ = 0x0010


def _process_image_name(pid: int, win32api, win32process) -> str | None:
    for access in (_PROCESS_QUERY_LIMITED_INFORMATION | _PROCESS_VM_READ,
                   _PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ):
        handle = None
        try:
            handle = win32api.OpenProcess(access, False, pid)
            path = win32process.GetModuleFileNameEx(handle, 0)
            return os.path.basename(str(path))
        except Exception:
            continue
        finally:
            if handle is not None:
                try:
                    win32api.CloseHandle(handle)
                except Exception:
                    pass
    return None


def _enumerate_dialog_windows() -> list[dict]:
    """Visible #32770 top-level windows with their process image name."""
    if os.name != "nt":
        return []
    try:
        import win32api
        import win32gui
        import win32process
    except Exception:
        return []
    handles = []

    def collect(hwnd, _):
        handles.append(hwnd)
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        return []
    names: dict[int, str | None] = {}
    windows = []
    for hwnd in handles:
        try:
            window_class = win32gui.GetClassName(hwnd)
            if window_class != _DIALOG_CLASS:
                continue
            visible = bool(win32gui.IsWindowVisible(hwnd))
            if not visible:
                continue
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
        except Exception:
            continue
        if pid not in names:
            names[pid] = _process_image_name(pid, win32api, win32process)
        if names[pid] is None:
            continue
        windows.append({"class": window_class, "title": title, "visible": visible,
                        "process": names[pid], "pid": pid})
    return windows


def find_blocking_dialogs(*, windows=None, process_name: str = "SLDWORKS.exe") -> list[dict]:
    """Visible dialog-class windows owned by ``process_name`` (at most 10, titles only)."""
    if windows is None:
        try:
            windows = _enumerate_dialog_windows()
        except Exception:
            return []
    wanted = process_name.casefold()
    found = []
    for window in windows:
        try:
            if window.get("class") != _DIALOG_CLASS or not window.get("visible"):
                continue
            if str(window.get("process") or "").casefold() != wanted:
                continue
            found.append({"title": str(window.get("title") or ""), "class": _DIALOG_CLASS,
                          "pid": window.get("pid")})
        except Exception:
            continue
        if len(found) >= _MAX_DIALOGS:
            break
    return found
