"""Generate reviewable client snippets without editing any client configuration."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile

# The snippets come from this checkout, whether or not the package is installed.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from solidworks_mcp_pro.client_snippets import render_configurations, toml_string  # noqa: E402,F401
from solidworks_mcp_pro.profiles import PROFILES  # noqa: E402


def _atomic_write(path: Path, content: str) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n", dir=path.parent, prefix=".swpro-config-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def generate_configs(root: Path, output: Path | None = None, *, tool_profile: str = "live") -> dict[str, Path]:
    """Write only the three generated snippet files under output (default artifacts/configs)."""
    root = Path(root).resolve()
    destination = Path(output).resolve() if output is not None else root / "artifacts" / "configs"
    python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    contents = render_configurations(str(python), str(root / "artifacts"), str(root), tool_profile=tool_profile)
    destination.mkdir(parents=True, exist_ok=True)
    for name, content in contents.items():
        _atomic_write(destination / name, content)
    return {name: destination / name for name in contents}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Destination for generated snippets (default: repository/artifacts/configs)")
    parser.add_argument("--tool-profile", choices=PROFILES, default="live")
    args = parser.parse_args(argv)
    result = generate_configs(Path(__file__).resolve().parents[1], args.output, tool_profile=args.tool_profile)
    # Windows redirected consoles can use a legacy code page. Files still use
    # UTF-8; printing a path must not make a successful generation fail.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    for path in result.values():
        print(path)
    print("Generated snippets only; existing Codex and Claude settings were not edited.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
