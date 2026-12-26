# v0.9.1 verification — 27 December 2026

0.9.1 is the first version since 0.7.0 that ran in a real SOLIDWORKS session. The run
showed mistakes that offline tests with fakes cannot show. They are fixed in this
version, and the [changelog](../CHANGELOG.md) lists them. The results below belong to
the final code.

Environment: Windows 11 x64, Python 3.12.16, SOLIDWORKS 2026 SP4.1 (API revision
`34.4.1`) with an English interface and Turkish feature names. SOLIDWORKS was already
open, and the computer was in normal use during the run.

## Automated checks

- **2,894 tests passed**, 1 was skipped.
- Ruff, the stdio smoke test and `--selftest --offline` passed.

## Live checks

| What ran | Result |
|---|---|
| `validate_native_core_live.py`: one fixture for each of 88 CAD tools | 88 of 88 passed, and every fixture was closed again |
| `validate_live_090.py`: 45 cases for the tools, corrections and settings of 0.9, the other 6 CAD tools, and the PRO tools for assemblies, views, plans and files | 45 of 45 passed |
| `validate_engineering_live.py` without rendering: volume, clearance, mass, three variants | passed, run from the built package |
| `validate_fast_live.py` without rendering: diagnosis, repair plan, colors, poses | passed |

All 94 CAD tools and 29 of the 42 PRO tools ran this way. Of the other 13, 6 only read or
manage this server (`pro_capabilities`, `pro_tool_help`, `pro_call`, `pro_operation`,
`pro_operations`, `pro_audit_tail`) and 7 need SOLIDWORKS Visualize.
[Evidence](evidence/v0.9.1-live.json) holds the result of every case and the hashes of the
tested source files.

Every run worked on documents it created itself and closed them again. The 31 system
settings that `pro_settings` knows were read before and after: none of them differs.

## How SOLIDWORKS 2026 behaves

- It reads the keyboard when it draws a rectangle. While Shift is down, also in another
  program, it draws a square and ties its sides together. `add_box` removes that relation.
  Lines, circles, arcs, splines and dimensions do not depend on held keys.
- An assembly keeps only its resolved components loaded, and a drawing the models of its
  views. When a program closes it, SOLIDWORKS unloads them and drops their unsaved
  changes without a question. `close_part` names those parts and refuses first.
- Pack and Go treats parts in the temporary folder of Windows like virtual parts: the copy
  keeps using the originals. `pro_assembly_clone` refuses before it writes anything.
- A document that gets a length unit of its own leaves its unit system for `Custom`.
  `pro_settings` lists that under `side_effects`, and `restore` takes it back.

## What was not checked

- Any SOLIDWORKS version other than 2026 SP4.1.
- The rendering checks for Visualize. Their last evidence is from
  [0.7.0](validation-v0.7.0.md). Outside these checks, `pro_shot_pack` rendered the product
  picture of the README with this version (`project` route, 3000 × 2000 pixels).
- Scene files (`.p2s`). They need RealView, which SOLIDWORKS could not enable here.
- The three settings with a high risk (`autorecover`, `fully_defined_sketches` and
  `sketch_on_new_part`), and three folder settings that are empty in this installation.
- `pro_doctor` with `fix=safe`, `pro_repair` on a model that is really damaged, and
  threads in other standards than metric.
- Every optional input of every tool. A passing case proves its own inputs only.

## Run it yourself

Install the checkout with `pip install -e .`, open SOLIDWORKS and close your documents. The
first two scripts ask for an empty session; the last one also works next to open documents.
SOLIDWORKS adds the files of every run to its recent documents, so a full run pushes your
own entries out of that list.

```powershell
.\.venv\Scripts\python.exe scripts\validate_native_core_live.py --live --group all --output artifacts\core-new
.\.venv\Scripts\python.exe scripts\validate_engineering_live.py --live --output artifacts\engineering-new
.\.venv\Scripts\python.exe scripts\validate_live_090.py --confirm-live
```
