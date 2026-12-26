import pytest

from solidworks_mcp_pro.native import dialogs


@pytest.fixture(autouse=True)
def _isolated_pro_state_dir(monkeypatch, tmp_path_factory):
    # Preference markers and other per-user state never reach the real profile.
    # A separate factory folder keeps each test's own tmp_path untouched.
    monkeypatch.setenv("SOLIDWORKS_MCP_PRO_STATE_DIR", str(tmp_path_factory.mktemp("pro-state")))


@pytest.fixture(autouse=True)
def _no_running_solidworks(monkeypatch):
    # Whether this computer runs SOLIDWORKS must not change an offline result.
    monkeypatch.setattr(dialogs, "find_solidworks_processes", lambda: [], raising=False)
