"""OLE message filter for the STA: retry calls SOLIDWORKS rejects while it is busy.

SOLIDWORKS answers RPC_E_CALL_REJECTED / RPC_E_SERVERCALL_RETRYLATER while a modal
operation runs. With this filter registered, COM retries such a call every
``step_ms`` until ``budget_ms`` has elapsed and only then cancels it.
"""
from __future__ import annotations

import os
from typing import Callable

RPC_E_CALL_REJECTED = -2147418111  # 0x80010001
RPC_E_SERVERCALL_RETRYLATER = -2147417846  # 0x8001010A

_IID_IMESSAGEFILTER = "{00000016-0000-0000-C000-000000000046}"
_SERVERCALL_ISHANDLED = 0
_SERVERCALL_REJECTED = 1
_SERVERCALL_RETRYLATER = 2
_PENDINGMSG_WAITDEFPROCESS = 2
_OPT_OUT_VALUES = {"0", "false", "off", "no"}

last_install_error: str | None = None


def retry_delay_ms(elapsed_ms: int, reject_type: int, *, budget_ms: int = 30000, step_ms: int = 250) -> int:
    """Milliseconds to wait before retrying a rejected call, or -1 to cancel it."""
    if reject_type in (_SERVERCALL_REJECTED, _SERVERCALL_RETRYLATER) and elapsed_ms < budget_ms:
        return step_ms
    return -1


class MessageFilter:
    """Plain-Python IMessageFilter policy; the COM wrapper delegates here."""

    def __init__(self, budget_ms: int = 30000):
        self.budget_ms = budget_ms

    def HandleInComingCall(self, dwCallType, htaskCaller, dwTickCount, lpInterfaceInfo):  # noqa: N802
        return _SERVERCALL_ISHANDLED

    def RetryRejectedCall(self, htaskCallee, dwTickCount, dwRejectType):  # noqa: N802
        return retry_delay_ms(int(dwTickCount), int(dwRejectType), budget_ms=self.budget_ms)

    def MessagePending(self, htaskCallee, dwTickCount, dwPendingType):  # noqa: N802
        return _PENDINGMSG_WAITDEFPROCESS


def _noop() -> None:
    return None


def _opted_out() -> bool:
    return os.environ.get("SOLIDWORKS_MCP_PRO_MESSAGE_FILTER", "").strip().lower() in _OPT_OUT_VALUES


_com_api = None


def _load_com_api():
    """Define IMessageFilter and its COM server once (comtypes is imported lazily)."""
    global _com_api
    if _com_api is not None:
        return _com_api
    import ctypes
    from ctypes import POINTER, c_ulong, c_void_p

    from comtypes import COMMETHOD, GUID, COMObject, IUnknown

    DWORD = c_ulong  # IMessageFilter methods return DWORD values, not HRESULTs.

    class IMessageFilter(IUnknown):
        _iid_ = GUID(_IID_IMESSAGEFILTER)
        _methods_ = [
            COMMETHOD([], DWORD, "HandleInComingCall",
                      (["in"], DWORD, "dwCallType"), (["in"], c_void_p, "htaskCaller"),
                      (["in"], DWORD, "dwTickCount"), (["in"], c_void_p, "lpInterfaceInfo")),
            COMMETHOD([], DWORD, "RetryRejectedCall",
                      (["in"], c_void_p, "htaskCallee"), (["in"], DWORD, "dwTickCount"),
                      (["in"], DWORD, "dwRejectType")),
            COMMETHOD([], DWORD, "MessagePending",
                      (["in"], c_void_p, "htaskCallee"), (["in"], DWORD, "dwTickCount"),
                      (["in"], DWORD, "dwPendingType")),
        ]

    class ComMessageFilter(COMObject):
        _com_interfaces_ = [IMessageFilter]

        def __init__(self, policy):
            super().__init__()
            self._policy = policy

        # A ``this`` parameter makes comtypes return our value verbatim instead of S_OK.
        def IMessageFilter_HandleInComingCall(self, this, call_type, caller, tick, info):  # noqa: N802
            try:
                return self._policy.HandleInComingCall(call_type, caller, tick, info) & 0xFFFFFFFF
            except Exception:
                return _SERVERCALL_ISHANDLED

        def IMessageFilter_RetryRejectedCall(self, this, callee, tick, reject_type):  # noqa: N802
            try:
                return self._policy.RetryRejectedCall(callee, tick, reject_type) & 0xFFFFFFFF
            except Exception:
                return 0xFFFFFFFF  # -1: cancel the call

        def IMessageFilter_MessagePending(self, this, callee, tick, pending_type):  # noqa: N802
            try:
                return self._policy.MessagePending(callee, tick, pending_type) & 0xFFFFFFFF
            except Exception:
                return _PENDINGMSG_WAITDEFPROCESS

    ole32 = ctypes.OleDLL("ole32")  # private instance: argtypes here never leak to other users
    register = ole32.CoRegisterMessageFilter
    register.argtypes = [POINTER(IUnknown), POINTER(POINTER(IUnknown))]
    _com_api = (IMessageFilter, ComMessageFilter, register)
    return _com_api


_APTTYPE_STA, _APTTYPE_MAINSTA = 0, 3


def _require_sta() -> None:
    """CoRegisterMessageFilter crashes inside ole32 on a thread without COM; check first.

    Runs before comtypes is imported, because that import initializes COM itself.
    """
    import ctypes

    apartment_type = ctypes.WinDLL("ole32").CoGetApartmentType
    apartment_type.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
    apartment_type.restype = ctypes.c_long
    kind, qualifier = ctypes.c_int(-1), ctypes.c_int(0)
    hr = apartment_type(ctypes.byref(kind), ctypes.byref(qualifier))
    if hr != 0 or kind.value not in (_APTTYPE_STA, _APTTYPE_MAINSTA):
        raise RuntimeError(f"message filter needs a single-threaded apartment (hr={hr & 0xFFFFFFFF:#010x}, "
                           f"apartment type={kind.value})")


def _com_register(value):
    """CoRegisterMessageFilter(value); returns the previously registered filter or None."""
    from ctypes import POINTER, byref

    _require_sta()
    from comtypes import IUnknown

    interface, server, register = _load_com_api()
    keep_alive = None
    if isinstance(value, MessageFilter):
        keep_alive = server(value)
        value = keep_alive.QueryInterface(interface)
    previous = POINTER(IUnknown)()
    register(value, byref(previous))  # OleDLL raises OSError on a failed HRESULT
    del keep_alive  # COM now holds its own reference to the server object
    return previous if previous else None


def install(*, budget_ms: int = 30000, register=None) -> Callable[[], None]:
    """Register the retrying filter on the calling STA; return an idempotent uninstall.

    Never raises: off Windows, with ``SOLIDWORKS_MCP_PRO_MESSAGE_FILTER=0`` or on any
    failure it returns a no-op (the failure text is kept in ``last_install_error``).
    """
    global last_install_error
    last_install_error = None
    if _opted_out():
        return _noop
    if register is None:
        if os.name != "nt":
            return _noop
        register = _com_register
    try:
        previous = register(MessageFilter(budget_ms))
    except Exception as exc:
        last_install_error = f"{type(exc).__name__}: {exc}"
        return _noop
    done = []

    def uninstall() -> None:
        if done:
            return None
        done.append(True)
        try:
            register(previous)
        except Exception:
            pass
        return None

    return uninstall
