# Compatibility matrix

What has and has not been verified, per SOLIDWORKS version and UI language. "Live acceptance" means the
acceptance suite ran against a licensed, running SOLIDWORKS session. Everything else is covered by unit
tests with fake COM objects only.

No live run exists for 0.9.0. Every combination below is therefore **not verified live** for 0.9.0; the one
live result belongs to v0.7.0.

| SOLIDWORKS | Language | Verification level | Notes |
|---|---|---|---|
| 2026 SP4.1 | English | Not verified live (0.9.0) | Developed against the type information of this version; `scripts/validate_live_090.py` has not been run. |
| 2025, 2027 and other languages | Any | Not verified live (0.9.0) | Settings that a version does not know are reported as unsupported. The rows below still apply. |
| 2025 | English | Not verified live | Uses the same API calls as 2026; expected to work, no live run. |
| 2025 | Other | Not verified live | Carries the 0.8.0 localized isometric view lookup; no live run. |
| 2026 SP4.1 | English | **Live acceptance** (v0.7.0) | The only configuration with a live acceptance run. |
| 2026 | Other | Not verified live | Carries the 0.8.0 localized isometric view lookup (standard view matching view id 7 when `*Isometric` is absent); no live run. |
| 2027 | English | Not verified live | Carries the 0.8.0 `keep_inside` change (mid-plane blind cut instead of the flipped through-all cut 2027 refuses); no live run. |
| 2027 | Other | Not verified live | Carries both the 0.8.0 `keep_inside` and the localized isometric changes; no live run. |

In short: live acceptance exists only for **2026 SP4.1, English, v0.7.0**. SOLIDWORKS 2027 and
non-English installs carry the 0.8.0 `keep_inside` and isometric changes, but no live run has confirmed
them yet.

## Check your installation

`solidworks-mcp-pro --doctor` lists problems and their fixes. For a result per check, run the selftest from the environment where the server is installed:

```powershell
solidworks-mcp-pro --selftest            # also attaches to a running SOLIDWORKS (never launches one)
solidworks-mcp-pro --selftest --offline  # skips SOLIDWORKS attachment
```

Each line reads `PASS|FAIL|SKIP name: detail`. The command exits 0 when every required check passes and
1 otherwise. The checks are:

- `python_version`: Python 3.11 or newer.
- `packages`: mcp, jsonschema and Pillow are installed.
- `packages_windows`: pywin32 and comtypes (required on Windows only).
- `native_catalogue`: all 94 native tools have an implementation.
- `workspace_writable`: the output workspace accepts a file (the probe file is removed).
- `solidworks_registered`: `HKCR\SldWorks.Application` is registered (informational).
- `solidworks_running`: the revision and UI language of an already running SOLIDWORKS, found with
  `GetActiveObject` only (informational).

## Report a result

To help fill in this matrix, start SOLIDWORKS, then run:

```powershell
solidworks-mcp-pro --selftest --json > selftest.json
```

Open an issue at https://github.com/U-C4N/Solidworks-MCP-PRO/issues with the title
`Compatibility: SOLIDWORKS <version> <language>`, attach `selftest.json`, and say which tools you used
and whether they worked (for example a `keep_inside` cut or `make_drawing`). Remove any paths you do not
want to share before posting.
