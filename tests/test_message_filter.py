"""OLE message filter: retry policy, opt-out and failure isolation."""
import os
import threading

import pytest

from solidworks_mcp_pro.native import message_filter


def test_retry_delay_policy():
    assert message_filter.retry_delay_ms(0, 2) == 250
    assert message_filter.retry_delay_ms(29_999, 1) == 250
    assert message_filter.retry_delay_ms(30_000, 2) == -1
    assert message_filter.retry_delay_ms(10, 0) == -1
    assert message_filter.retry_delay_ms(1000, 1, budget_ms=1000) == -1


def test_rpc_constants():
    assert message_filter.RPC_E_CALL_REJECTED == -2147418111
    assert message_filter.RPC_E_SERVERCALL_RETRYLATER == -2147417846


def test_env_opt_out_never_registers(monkeypatch):
    monkeypatch.setenv("SOLIDWORKS_MCP_PRO_MESSAGE_FILTER", "0")
    calls = []
    uninstall = message_filter.install(register=lambda value: calls.append(value))
    assert callable(uninstall)
    assert uninstall() is None
    assert calls == []


def test_install_registers_filter_and_uninstall_restores_previous(monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_MESSAGE_FILTER", raising=False)
    previous = object()
    calls = []

    def register(value):
        calls.append(value)
        return previous if len(calls) == 1 else None

    uninstall = message_filter.install(register=register)
    assert len(calls) == 1
    installed = calls[0]
    assert installed.RetryRejectedCall(None, 1000, 2) == 250
    assert installed.HandleInComingCall(0, None, 0, None) == 0
    assert installed.MessagePending(None, 0, 0) == 2
    assert message_filter.last_install_error is None
    uninstall()
    assert calls[1] is previous
    uninstall()
    assert len(calls) == 2


def test_register_failure_returns_noop_and_records_error(monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_MESSAGE_FILTER", raising=False)

    def register(value):
        raise OSError("CoRegisterMessageFilter refused")

    uninstall = message_filter.install(register=register)
    assert callable(uninstall)
    assert uninstall() is None
    assert "OSError" in message_filter.last_install_error


@pytest.mark.skipif(os.name != "nt", reason="needs a real COM apartment")
def test_real_install_on_sta_thread(monkeypatch):
    monkeypatch.delenv("SOLIDWORKS_MCP_PRO_MESSAGE_FILTER", raising=False)
    outcome = {}

    def run():
        import pythoncom

        pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
        try:
            uninstall = message_filter.install()
            outcome["callable"] = callable(uninstall)
            outcome["error"] = message_filter.last_install_error
            uninstall()
            outcome["uninstalled"] = True
        except BaseException as exc:  # pragma: no cover - reported below
            outcome["exception"] = repr(exc)
        finally:
            pythoncom.CoUninitialize()

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(timeout=20)
    assert "exception" not in outcome, outcome
    assert outcome == {"callable": True, "error": None, "uninstalled": True}
