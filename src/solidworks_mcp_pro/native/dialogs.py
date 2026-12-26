"""Find SOLIDWORKS processes and their modal dialogs through plain Win32 calls (never COM).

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


def _process_names() -> list[tuple[int, str]]:
    """(pid, image name) of every process from a Toolhelp snapshot.

    Unlike opening each process, the snapshot also names elevated ones.
    """
    if os.name != "nt":
        return []
    import ctypes
    from ctypes import wintypes

    class ProcessEntry32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for step in (kernel.Process32FirstW, kernel.Process32NextW):
        step.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry32W))
        step.restype = wintypes.BOOL
    snapshot = kernel.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if snapshot in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    names = []
    try:
        entry = ProcessEntry32W()
        entry.dwSize = ctypes.sizeof(entry)
        available = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while available:
            names.append((int(entry.th32ProcessID), str(entry.szExeFile)))
            available = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    return names


def _process_details(pid: int) -> tuple[str | None, int | None]:
    """(image path, working set in bytes); None for what this user may not read."""
    import ctypes
    from ctypes import wintypes

    class MemoryCounters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
            (name, ctypes.c_size_t) for name in (
                "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                  ctypes.POINTER(wintypes.DWORD))
    kernel.K32GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
    handle = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None, None
    try:
        size = wintypes.DWORD(32768)
        path = ctypes.create_unicode_buffer(size.value)
        named = kernel.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size))
        counters = MemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        measured = kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        return (path.value if named else None), (int(counters.WorkingSetSize) if measured else None)
    finally:
        kernel.CloseHandle(handle)


def process_elevated(pid: int) -> bool | None:
    """Whether a process runs as administrator; None when this user may not know."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    security.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    security.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD))
    process = kernel.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not process:
        return None
    token = wintypes.HANDLE()
    try:
        if not security.OpenProcessToken(process, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
            return None
        elevated, size = wintypes.DWORD(), wintypes.DWORD()
        read = security.GetTokenInformation(token, 20, ctypes.byref(elevated),  # TokenElevation
                                            ctypes.sizeof(elevated), ctypes.byref(size))
        return bool(elevated.value) if read else None
    finally:
        if token:
            kernel.CloseHandle(token)
        kernel.CloseHandle(process)


def find_solidworks_processes() -> list[dict]:
    """Running SLDWORKS.exe as {pid, path, working_set_bytes}, by pid; [] on any error.

    elevated (true or false) is added when this user may know it.
    """
    try:
        found = []
        for pid in sorted(pid for pid, name in _process_names() if name.casefold() == "sldworks.exe"):
            path, working_set = _process_details(pid)
            row = {"pid": pid, "path": path, "working_set_bytes": working_set}
            elevated = process_elevated(pid)
            found.append(row if elevated is None else {**row, "elevated": elevated})
        return found
    except Exception:
        return []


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
