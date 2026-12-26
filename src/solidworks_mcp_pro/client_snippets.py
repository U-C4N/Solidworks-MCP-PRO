"""Client configuration snippets as text; nothing here writes a file or edits a client."""
from __future__ import annotations

import json

from .profiles import PROFILES


SERVER_NAME = "solidworks-pro"


def toml_string(value: str) -> str:
    """Encode a TOML basic string, including Windows separators and Unicode."""
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError("Paths containing unpaired Unicode surrogates cannot be configured")
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def render_configurations(python: str, workspace: str, cwd: str, *, tool_profile: str = "live") -> dict[str, str]:
    """Render independent Codex, Claude Desktop, and Claude Code snippets."""
    if tool_profile not in PROFILES:
        raise ValueError("tool_profile must be " + " or ".join(PROFILES))
    arguments = ["-m", "solidworks_mcp_pro", "--tool-profile", tool_profile]
    environment = {"SW_MCP_PRO_WORKSPACE": workspace}
    server = {"command": python, "args": arguments, "env": environment}
    toml = "\n".join([
        "# Generated snippet. Merge this table into your Codex config.toml.",
        f"[mcp_servers.{SERVER_NAME}]",
        f"command = {toml_string(python)}",
        "args = [" + ", ".join(toml_string(arg) for arg in arguments) + "]",
        f"cwd = {toml_string(cwd)}",
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 180",
        "",
        f"[mcp_servers.{SERVER_NAME}.env]",
        f"SW_MCP_PRO_WORKSPACE = {toml_string(workspace)}",
        "",
    ])
    return {
        "codex.toml": toml,
        "claude-desktop.json": json.dumps({"mcpServers": {SERVER_NAME: server}}, indent=2, ensure_ascii=False) + "\n",
        "claude-code.json": json.dumps({"mcpServers": {SERVER_NAME: {"type": "stdio", **server}}}, indent=2, ensure_ascii=False) + "\n",
    }
