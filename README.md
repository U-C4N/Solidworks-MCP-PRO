<!-- mcp-name: io.github.U-C4N/solidworks-mcp-pro -->

# SolidWorks MCP PRO

SolidWorks MCP PRO connects Claude, Codex and other AI assistants to the SOLIDWORKS window you have open. The assistant builds native features, changes dimensions and reads the results back from the model. It is a Model Context Protocol (MCP) server that runs on your own computer.

[![Version](https://img.shields.io/badge/version-v0.9.1-1f6feb)](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/CHANGELOG.md)
[![Tests](https://github.com/U-C4N/Solidworks-MCP-PRO/actions/workflows/test.yml/badge.svg?branch=main)](https://github.com/U-C4N/Solidworks-MCP-PRO/actions/workflows/test.yml)
[![Python](https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?logo=python&logoColor=white)](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/pyproject.toml)
[![Engine](https://img.shields.io/badge/CAD_tools-94_independent-2f6f3e)](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/native-engine.md)
[![License](https://img.shields.io/badge/license-MIT-57606a)](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/LICENSE)

![A request for a cast iron bearing housing, the finished SOLIDWORKS model, and a table with five asked and measured values: bearing seat 52.000 mm, seat depth 15.000 mm, flange 130.000 mm, bolt holes 9.000 mm, mass 1.709 kg.](https://raw.githubusercontent.com/U-C4N/Solidworks-MCP-PRO/main/docs/assets/hero.png)

[Quick start](#quick-start) | [What you can ask for](#what-you-can-ask-for) | [Tools and profiles](#tools-and-profiles) | [What was tested](#what-was-tested) | [Limits](#limits) | [Documentation](#documentation)

## See it work

![Animation: the housing grows feature by feature after a request. A second request changes the bearing seat from 52 to 62 mm, and a third one takes the change back.](https://raw.githubusercontent.com/U-C4N/Solidworks-MCP-PRO/main/docs/assets/demo.gif)

The three requests are examples. The pictures, times and masses come from running `pro_build`, `pro_edit` and `pro_undo` with version 0.9.1 on SOLIDWORKS 2026. For the animation the steps ran one by one. [This file](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/examples/bearing-housing.json) builds the whole housing in a single `pro_build` call.

- **Native features.** Sketches, extrusions, holes, patterns and fillets appear in the feature tree under readable names. You can go on editing them by hand.
- **Measured results.** Dimensions, mass, volume and clearances are read from the model. A check answers pass, fail or unknown, and an unknown never counts as a pass.
- **Care with your files.** The assistant may change the documents it created. An existing document needs `allow_edit=true` together with its name. `pro_undo` takes the assistant's own edits back, and `close_part` refuses to drop your unsaved changes.
- **Local.** The server talks to your MCP client over stdio and to SOLIDWORKS over COM. It opens no network port. What the assistant reads from a model goes to the AI service behind your client.

## Quick start

You need Windows, a licensed SOLIDWORKS and 64-bit Python 3.11, 3.12 or 3.13.

**1. Install the server** in PowerShell:

```powershell
git clone https://github.com/U-C4N/Solidworks-MCP-PRO.git
cd Solidworks-MCP-PRO
.\scripts\setup.ps1
```

**2. Connect your client.** Run the command for your client in the same window.

Claude Code:

```powershell
claude mcp add --scope user solidworks-pro -- "$PWD\.venv\Scripts\python.exe" -m solidworks_mcp_pro --tool-profile live
```

Codex:

```powershell
codex mcp add solidworks-pro -- "$PWD\.venv\Scripts\python.exe" -m solidworks_mcp_pro --tool-profile live
```

For Claude Desktop, open **Settings → Developer → Edit Config**, add the entry from `artifacts\configs\claude-desktop.json` and restart the app. Setup wrote that file with your own paths. The [client guide](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/clients.md) covers all three clients in detail.

**3. Open SOLIDWORKS and ask:**

> Run pro_doctor. Then model a 100 × 70 × 10 mm plate with four 8 mm holes, show it to me and tell me its mass.

If something does not work, `pro_doctor` names the problem and its fix. The same report is available without a client:

```powershell
.\.venv\Scripts\python.exe -m solidworks_mcp_pro --doctor
```

## What you can ask for

### Put parts together

![The bearing unit pulled apart: housing, bearing, shaft and six screws with item numbers, and the parts list with their quantities.](https://raw.githubusercontent.com/U-C4N/Solidworks-MCP-PRO/main/docs/assets/parts-list.png)

`check_interference` found no collision in the assembled unit, and `bom` counted its parts. For the picture, `set_component_transform` moved the parts apart.

### Check a design against its requirements

> Is the bearing seat 15 mm deep, and does the housing stay under 2 kg?

`pro_validate_design` compares dimensions, mass, volume, outer size and clearances with your limits. Every requirement gets its measured value, its tolerance and a result. The table in the first picture comes from such a check.

### Compare variants

> Try the flange with 8, 10 and 12 mm. The housing must stay under 1.6 kg and be at least 38 mm high.

| Flange | Mass | Height | Result |
|---:|---:|---:|---|
| 8 mm | 1.390 kg | 36 mm | Fails, too low |
| **10 mm** | **1.555 kg** | **38 mm** | **Passes** |
| 12 mm | 1.709 kg | 40 mm | Fails, too heavy |

`pro_variant_study` measured these values. It changes one or two dimensions on separate copies and ranks the valid ones by mass. The original file stays as it is.

### Make product pictures

![A photorealistic picture of the bearing unit: green painted housing, steel shaft and bearing, black screws.](https://raw.githubusercontent.com/U-C4N/Solidworks-MCP-PRO/main/docs/assets/render.jpg)

`pro_shot_pack` rendered this unit with SOLIDWORKS Visualize; the picture is cropped. One call makes up to 12 pictures and a contact sheet. You need an installed and licensed Visualize.

### And more

| You want to | What there is |
|---|---|
| Work on the model you have open | `pro_context` reads it and your selection, `pro_edit` changes dimensions, `pro_undo` goes back |
| Model freely | Sketches, extrusions, revolves, sweeps, lofts, ribs, shells, threads, patterns, equations and configurations |
| Deliver files | STEP, STL, 3MF, IGES and Parasolid files, PDF drawings, custom properties, parts lists as CSV |
| Prepare an assembly | Mates, poses, visibility, configurations, motion and collision checks, a copy with all its parts |
| Repair a model | `pro_diagnose` finds broken features, equations, references and mates; `pro_repair` plans the fix first |
| Change SOLIDWORKS settings | `pro_settings` previews, backs up, changes and restores 42 settings |
| Inspect meshes without SOLIDWORKS | STL checks, an HTML viewer and SVG previews |

## Tools and profiles

There are **136 tools**: 94 native + 42 PRO. The native tools are the CAD engine, written for this project. The PRO tools combine them into checked workflows. The [tool catalogue](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/native-engine.md#tool-catalogue) lists the native ones.

A profile decides which tools your client lists. A short list leaves the assistant more room for your work. Every tool can be called in every profile.

| Profile | Listed tools | Characters | Use it for |
|---|---:|---:|---|
| `live` | 11 | about 8,000 | New setups. `pro_call` runs every other tool. |
| `compact` | 20 | about 19,000 | Checks, studies, renders and plans. |
| `full` | 135 | about 131,000 | Every tool except `pro_call`. The default of the bare command. |

The commands above and the entries that setup writes select `live`. To change the profile, replace `live` in the command or the entry.

## Example calls

Your assistant writes these calls for you. They show what happens behind a request, and you can use them in your own scripts.

<details>
<summary><strong>Build a part in one call</strong></summary>

**Tool:** `pro_build`

```json
{"new": "part", "steps": [
  {"id": "plate", "tool": "add_box",
   "arguments": {"width_mm": 80, "height_mm": 60, "depth_mm": 8, "name": "Plate"}},
  {"id": "holes", "tool": "add_hole",
   "arguments": {"diameter_mm": 6, "name": "Holes",
                 "points_mm": [[10, 10], [70, 10], [10, 50], [70, 50]]}},
  {"id": "round", "tool": "add_fillet",
   "arguments": {"radius_mm": 4, "edges": "z", "name": "Fillet"}}
]}
```

All steps are checked before the first one runs. The answer has the volume, mass and outer size, the dimension names of each step, a small picture and a checkpoint for `pro_undo`.

</details>

<details>
<summary><strong>Change a dimension</strong></summary>

**Tool:** `pro_edit`

```json
{"set": {"Plate.depth": 10}}
```

`pro_undo` takes it back. A document that was open before also needs `"document": "<its path or title>"` and `"allow_edit": true`.

</details>

<details>
<summary><strong>Check requirements</strong></summary>

**Tool:** `pro_validate_design`

```json
{
  "document_path": "C:\\Models\\Bearing housing.SLDPRT",
  "assertions": [
    {"id": "seat depth", "kind": "dimension", "name": "D1@Bearing seat",
     "unit": "mm", "expected": 15, "abs_tolerance": 0.01},
    {"id": "flange", "kind": "bbox_size", "axis": "x",
     "unit": "mm", "expected": 130, "abs_tolerance": 0.01},
    {"id": "mass", "kind": "mass", "unit": "kg", "max": 2, "abs_tolerance": 0}
  ]
}
```

`ok: true` means that the checks ran. `passed: true` means that every requirement holds. The check does not rebuild or save the model.

</details>

<details>
<summary><strong>Compare variants</strong></summary>

**Tool:** `pro_variant_study`

```json
{
  "document_path": "C:\\Models\\Bearing housing.SLDPRT",
  "request_id": "flange-thickness-001",
  "parameters": [
    {"dimension": "D1@Flange", "unit": "mm", "values": [8, 10, 12]}
  ],
  "assertions": [
    {"id": "mass", "kind": "mass", "unit": "kg", "max": 1.6, "abs_tolerance": 0},
    {"id": "height", "kind": "bbox_size", "axis": "z",
     "unit": "mm", "min": 38, "abs_tolerance": 0.001}
  ],
  "dry_run": true
}
```

With `dry_run: true` you get the plan. With `false` it makes up to 16 copies, rebuilds and measures them, and writes CSV and JSON reports. It compares the values you give it. It is not a strength analysis.

</details>

<details>
<summary><strong>Render product pictures</strong></summary>

**Tool:** `pro_shot_pack`

```json
{
  "document_path": "C:\\Models\\Bearing unit.SLDASM",
  "request_id": "unit-shots-001",
  "render_route": "project",
  "shots": [
    {"name": "hero", "view": "isometric", "aspect": "square"},
    {"name": "front", "view": "front", "aspect": "landscape"},
    {"name": "portrait", "view": "custom", "from_direction": [1, 0.55, 1.4], "aspect": "portrait"}
  ],
  "passes": 100,
  "denoiser": true
}
```

The [workflow guide](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/engineering-workflows.md#product-shot-packs) explains the two render routes and what they need. A long job returns an `operation_id`. Ask `pro_operation` for its state instead of sending the job again.

</details>

<details>
<summary><strong>Change a SOLIDWORKS setting</strong></summary>

**Tool:** `pro_settings`

```json
{"action": "set", "values": {"save_reminder_interval": 15}, "dry_run": false}
```

Without `"dry_run": false` the call only shows what would change. The answer has a `backup_id`, and `{"action": "restore", "backup_id": "...", "dry_run": false}` brings the old value back.

</details>

## What was tested

| Check | Result for 0.9.1 |
|---|---|
| Live on SOLIDWORKS 2026 SP4.1 | All 94 CAD tools and 29 of the 42 PRO tools ran, and every case passed. The other 13 manage this server or need Visualize. |
| Without SOLIDWORKS | 2,894 tests passed. They use stand-ins for the SOLIDWORKS API, and GitHub runs them on Windows and Linux with Python 3.11 to 3.13. |
| Rendering | `pro_shot_pack` made the product picture above. The full rendering checks last ran with 0.7.0. |
| Not tested | Other SOLIDWORKS versions. A passing case proves only the inputs it used. |

The [test report](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/validation-v0.9.1.md) names every check, and the [evidence file](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/evidence/v0.9.1-live.json) holds the result of every case.

<details>
<summary><strong>Run the checks yourself</strong></summary>

```powershell
.\scripts\setup.ps1 -Dev
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src tests scripts benchmarks
.\.venv\Scripts\python.exe scripts\smoke_stdio.py
```

The live cases need an open SOLIDWORKS. They work only on documents they create, and they restore the settings they change. SOLIDWORKS adds their files to its recent documents, which pushes your own entries out of that list.

```powershell
.\.venv\Scripts\python.exe scripts\validate_live_090.py --list
.\.venv\Scripts\python.exe scripts\validate_live_090.py --confirm-live
```

</details>

## Limits

| For | You need |
|---|---|
| CAD tools | Windows and a licensed SOLIDWORKS |
| Rendering | An installed and licensed Visualize 2025 or newer. The `project` route needs 2026. |
| Mesh inspection and previews | Python only |

- **One job at a time.** All work in SOLIDWORKS runs one after the other. Other automation programs do not know about that queue.
- **Builds are not all or nothing.** If a step fails, the finished steps stay. `pro_build` with `"on_error": "rollback"` removes them.
- **Undo is for parts.** The checkpoints of `pro_undo` live in memory. They end with the document or the server.
- **Measured does not mean approved.** The numbers describe the model. They say nothing about its strength or whether a shop can make it.
- **Renders can differ from the viewport.** Visualize uses its own materials, so a color you set in SOLIDWORKS may look different there.

Results go to `Documents\Solidworks-MCP-PRO`. The environment variable `SW_MCP_PRO_WORKSPACE` names another folder. The entries that setup writes use it for the `artifacts` folder of the checkout.

## Documentation

| Topic | Read |
|---|---|
| Setup | [Clients](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/clients.md), [troubleshooting](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/troubleshooting.md), [versions and compatibility](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/compatibility.md) |
| Workflows | [Checks, variants and shot packs](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/engineering-workflows.md), [plans, repair and results](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/fast-workflows.md), [rendering](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/visualize.md), [animation](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/animation.md) |
| Inside | [Native engine](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/native-engine.md), [security](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/SECURITY.md), [contributing](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/CONTRIBUTING.md) |
| Versions | [Changelog](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/CHANGELOG.md), [test reports](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/docs/validation.md), [releases](https://github.com/U-C4N/Solidworks-MCP-PRO/releases) |

New in 0.9: live design with `pro_context`, `pro_build`, `pro_edit` and `pro_undo`, a doctor, 42 settings and six more CAD tools. 0.9.1 fixes what the first live run showed. The [changelog](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/CHANGELOG.md) lists every change.

## License

[MIT](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/LICENSE). The project uses the Python MCP SDK and the libraries in the [third-party notices](https://github.com/U-C4N/Solidworks-MCP-PRO/blob/main/THIRD_PARTY_NOTICES.md).

SOLIDWORKS and Visualize are trademarks of their owners. This project is independent of Dassault Systèmes.
