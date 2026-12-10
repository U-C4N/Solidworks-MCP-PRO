# Contributing

Thank you for helping. This page covers the development setup, tests, lint, the rules for live SOLIDWORKS tests, and the checklist a maintainer follows before any publish.

## Development setup

Use 64-bit Python 3.11–3.13 on Windows (3.12 is recommended for the COM setup). From the checkout:

```powershell
.\scripts\setup.ps1 -Dev
```

`-Dev` installs the package in editable mode with the `dev` extras (pytest, pytest-asyncio, Ruff). Users install without `-Dev`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\smoke_stdio.py
.\.venv\Scripts\python.exe -m solidworks_mcp_pro --selftest --offline
```

Tests are offline: they use fakes and never need SOLIDWORKS. Windows COM contract tests are skipped on Linux. Write the test first, then the change. Keep public tool names, argument names and defaults; new arguments are optional with a default that keeps today's behaviour.

## Lint

```powershell
.\.venv\Scripts\python.exe -m ruff check src tests scripts benchmarks
```

The rule set is `E4, E7, E9, F, B, PLE` with `B905` ignored, line length 110 (see `pyproject.toml`).

## Live SOLIDWORKS tests

- Live scripts and tests (`--live`, `-m live`, `scripts/*live*`) run only on a maintainer's machine with a licensed SOLIDWORKS session that the maintainer started. CI never runs them.
- Never launch SOLIDWORKS from code or tests (`Dispatch`). Code may attach to an already running instance; tests must use fakes.
- Live runs use newly generated scratch documents and need an initially empty session. Never point them at real customer models.
- Record live evidence in a versioned `docs/validation-*.md` with the exact SOLIDWORKS version and scope. Do not claim live verification for a release that had none.

## Pre-publish checklist

Nothing is uploaded automatically: CI builds and checks the distribution but has no upload step. Before any real publish to PyPI or the MCP Registry:

1. **Never upload without the maintainer.** Publishing is a manual maintainer action; contributors and automation do not run `twine upload` or registry publishing.
2. **Recheck the `server.json` schema URL.** It currently points to `https://static.modelcontextprotocol.io/schemas/2025-09-29/server.schema.json`; confirm this is still the current MCP Registry schema and validate `server.json` against it.
3. **Check the name clash.** Another GitHub project, ANYLXB/solidworks-mcp-pro, uses the same package and command name. The PyPI name `solidworks-mcp-pro` was still free on 2026-12-09; confirm it is still free (or owned by this project) before uploading.
4. Versions agree in `pyproject.toml`, `src/solidworks_mcp_pro/__init__.py` and both versions in `server.json` (`tests/test_packaging.py` checks this).
5. `python -m build` and `twine check dist/*` pass, and the installed wheel runs `solidworks-mcp-pro --version` and `solidworks-mcp-pro --selftest --offline`.
6. `CHANGELOG.md` states plainly whether the release had a live SOLIDWORKS acceptance run.

## Reporting security issues

See [SECURITY.md](SECURITY.md). Please do not file public issues for vulnerabilities.
