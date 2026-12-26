<!-- mcp-name: io.github.U-C4N/solidworks-mcp-pro -->

<div align="center">

# SolidWorks MCP PRO

**An independent CAD automation engine. Verified geometry. Native product renders.**

[![Version](https://img.shields.io/badge/version-v0.9.1-14b8a6)](CHANGELOG.md)
[![Python](https://img.shields.io/badge/Python-3.11%E2%80%933.13-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![Platform](https://img.shields.io/badge/native_CAD-Windows-0078D4)](#requirements)
[![Engine](https://img.shields.io/badge/CAD_tools-94_independent-22c55e)](docs/native-engine.md)
[![License](https://img.shields.io/badge/license-MIT-slategray)](LICENSE)

[Quick start](#quick-start) &nbsp;·&nbsp; [What you can do](#what-you-can-do) &nbsp;·&nbsp; [Examples](#workflow-examples) &nbsp;·&nbsp; [Native engine](docs/native-engine.md) &nbsp;·&nbsp; [Verification](#verification)

</div>

![Design with intent. Deliver with evidence.](docs/assets/banner.svg)

A local **Model Context Protocol (MCP) server** that connects an AI assistant to your running SOLIDWORKS session. Build and inspect native models, test explicit requirements, compare isolated part variants, and produce real SOLIDWORKS Visualize images—with measurements and artifacts you can inspect.

**94 independently implemented CAD tools.** The native binding, STA worker, document policy, geometry operations and transaction guard live in this repository. SOLIDWORKS supplies the licensed CAD application and geometry kernel. [Engine architecture and tool catalogue](docs/native-engine.md).

### What's new in 0.9

- **Tested live:** 0.9.1 ran on SOLIDWORKS 2026 and fixes the mistakes that run showed, such as wrong thread sizes and assemblies that kept their parts loaded. [What was checked](docs/validation-v0.9.1.md).
- **Live design:** the assistant reads the open model and your selection (`pro_context`), builds a part in one call (`pro_build`), changes dimensions (`pro_edit`) and takes its own edits back (`pro_undo`).
- **Doctor:** `pro_doctor` and `--doctor` list what is wrong with the installation, each problem with its fix.
- **Settings:** `pro_settings` reads, previews, changes and restores 42 SOLIDWORKS settings, such as templates, units and AutoRecover.
- **Safer documents:** `close_part` refuses to drop your unsaved changes, and saving a protected document to a new path writes a copy.
- **Fewer tokens:** the new `live` profile lists 11 tools in about 8,000 characters; the 123 tools of 0.8.0 shrank from 136,297 to 118,849.
- **Six new CAD tools:** custom properties, configurations, renaming, revolved cuts, measuring and a bill of materials. One call can cut up to 64 equal holes.
- **Corrected geometry:** swept profiles, chamfers from a face, internal threads and holes on split faces.

Every tool of 0.8.0 keeps its name, inputs and defaults; the [changelog](CHANGELOG.md) lists the behaviour changes.

| All tools | Parameter studies | Product shot packs |
|:---:|:---:|:---:|
| **136 tools** | **Up to 16 variants** | **Up to 12 shots** |
| 94 native + 42 PRO | 1–2 driving dimensions | Square, landscape, portrait |

### Tool profiles

A profile decides which tools the client lists. Every tool can be called in every profile.

| Profile | Listed tools | Use it for |
|---|---:|---|
| `live` | 11 | New setups: working on the open model. `pro_call` runs every other tool. |
| `compact` | 20 | Workflows: checks, studies, renders and plans, plus the live design tools. |
| `full` | 135 | Every tool except `pro_call`. The default of the bare command. |

## What you can do

| Your task | What PRO delivers |
|---|---|
| **Design together on the open model** | The model and your selection in one read, exact dimension changes, and an undo that is checked. |
| **Build a part from dimensions** | Native sketches and features through the CAD tools, followed by measurements and a viewport image. |
| **Check a design against requirements** | Actual values, tolerances, and separate **pass / fail / unknown** results for dimensions, mass, volume, bounds, and supported component clearances. |
| **Compare thicknesses or sizes** | Independent part copies, rebuild and dimension checks, a mass-based ranking of valid candidates, and CSV/JSON reports. |
| **Create product images** | Aspect-matched previews, final native PNGs, a contact sheet, and a manifest with image hashes. |
| **Inspect an assembly** | Components, references, mates, configuration state, and optional native geometry/interference checks. |
| **Prepare a rendering scene** | Installed appearances, RGB overrides, HDRI/background controls, supported lighting settings, and cameras. |
| **Find out what is wrong** | A doctor that lists only problems with Python, packages, SOLIDWORKS, dialogs, the workspace and the client setup, each with its fix. |
| **Manage SOLIDWORKS settings** | 42 settings by name, with a preview, a backup, a readback and a restore. |

**Try asking your connected assistant:**

> Create a 100 × 70 × 10 mm plate with four Ø8 mm mounting holes and a Ø24 mm center hole. Check its volume against the analytic value, then show the native model.

> Compare 6, 8, and 10 mm thicknesses on separate copies. Keep the source unchanged, check the requirements, and rank valid candidates by mass.

> Produce a square hero shot, a landscape front view, and a portrait product shot. Use the project rendering route and show the contact sheet.

### Real output, from the v0.7.0 acceptance run

![Native SOLIDWORKS Visualize product shots in three aspect ratios](docs/assets/product-shot-pack-v0.7.0.png)

<p align="center"><sub>A newly generated test plate, rendered locally through the explicit project-camera route. These are native render outputs, not AI-generated product images.</sub></p>

The acceptance fixture also verified a **40 mm component clearance**, three independently generated thickness variants, and restoration of the original camera and active document. [Read the evidence and scope](docs/validation-v0.7.0.md).

## Quick start

Use **64-bit Python 3.11–3.13**; Python **3.12** is recommended for this local COM setup. Native CAD requires Windows and licensed SOLIDWORKS. Rendering additionally requires an installed, licensed Visualize setup.

```powershell
git clone https://github.com/U-C4N/Solidworks-MCP-PRO.git
cd Solidworks-MCP-PRO
.\scripts\setup.ps1
.\.venv\Scripts\python.exe -m solidworks_mcp_pro --version
.\.venv\Scripts\python.exe -m solidworks_mcp_pro --selftest
```

Contributors use `.\scripts\setup.ps1 -Dev` for the test and lint tools; see [CONTRIBUTING.md](CONTRIBUTING.md).

Setup generates client snippets in `artifacts/configs/`. Merge the appropriate snippet into your existing client configuration, then reconnect the MCP server. Existing client settings are preserved. [Complete client setup](docs/clients.md).

<details>
<summary><strong>Example: local stdio configuration</strong></summary>

Replace the checkout path with your actual location. The generated snippet already contains your absolute paths.

```toml
[mcp_servers.solidworks-pro]
command = "C:/path/to/Solidworks-MCP-PRO/.venv/Scripts/python.exe"
args = ["-m", "solidworks_mcp_pro", "--tool-profile", "live"]
cwd = "C:/path/to/Solidworks-MCP-PRO"
startup_timeout_sec = 30
tool_timeout_sec = 180
```

</details>

Once connected:

1. If anything does not work, call `pro_doctor`. It names the problems and their fixes.
2. Call the native `get_status` to attach to an already running SOLIDWORKS session.
3. For rendering, explicitly load the installed add-in with `pro_visualize_status(load_if_missing=true)` if needed.
4. Use the workflows below. Poll long-running work instead of submitting it again.

Generated client snippets select `live`. Choose another profile with `python scripts/configure_clients.py --tool-profile compact` or `full`.

## Workflow examples

### Build a bracket in one call

**Tool:** `pro_build`

```json
{"new": "part", "steps": [
  {"id": "plate", "tool": "add_box", "arguments": {"width_mm": 80, "height_mm": 60, "depth_mm": 8, "name": "Plate"}},
  {"id": "holes", "tool": "add_hole", "arguments": {"diameter_mm": 6, "points_mm": [[10, 10], [70, 10], [10, 50], [70, 50]], "name": "Holes"}},
  {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 4, "edges": "z", "name": "Fillet"}}
]}
```

**Result:** The new part, its volume, mass and bounds, the dimension names of each step, a small picture and a checkpoint. All steps are checked before the first one runs.

Then change it with `pro_edit`, for example `{"set": {"Plate.depth": 10}}`, and take that back with `pro_undo`. An existing document needs `allow_edit=true` together with its name.

### Ask the doctor

```powershell
.\.venv\Scripts\python.exe -m solidworks_mcp_pro --doctor --live
```

The tool `pro_doctor` with `{"scope": "full"}` gives the same report to the assistant. `fix=safe` repairs only what needs no decision; everything else is left to you. The doctor never starts SOLIDWORKS.

### Change a SOLIDWORKS setting

**Tool:** `pro_settings`

```json
{"action": "set", "values": {"save_reminder_interval": 15}, "dry_run": false}
```

Without `dry_run: false` the call only shows what would change. The answer has a `backup_id`; `{"action": "restore", "backup_id": "...", "dry_run": false}` brings the old value back.

### 1. Verify design requirements

**Tool:** `pro_validate_design`

Check explicit dimensions, mass, volume, axis-aligned bounds, or supported exact component-pair distances. Every assertion includes a unit and tolerance.

<details>
<summary><strong>Request: 10 mm thickness and mass below 1 kg</strong></summary>

```json
{
  "document_path": "C:\\Models\\Plate.SLDPRT",
  "assertions": [
    {"id": "thickness", "kind": "dimension", "name": "D1@BlockExtrude", "unit": "mm", "expected": 10, "abs_tolerance": 0.01},
    {"id": "weight", "kind": "mass", "unit": "kg", "max": 1, "abs_tolerance": 0}
  ]
}
```

Use the exact dimension name from your model. `D1@BlockExtrude` is an example, not a universal feature name.

</details>

**Result:** Per-requirement actual values, effective tolerances, counts, and evidence. `ok:true` means the checks completed; `passed:true` additionally means every requirement held. Unavailable or uncertain measurements are **unknown**, never a pass. The scan does not rebuild, save, or activate another document.

### 2. Compare isolated parameter variants

**Tool:** `pro_variant_study`

Evaluate explicit combinations of one or two driving dimensions on fresh copies of a saved, self-contained part. The Cartesian product is limited to 16 candidates.

<details>
<summary><strong>Request: plan 6 / 8 / 10 mm thickness variants</strong></summary>

```json
{
  "document_path": "C:\\Models\\Plate.SLDPRT",
  "request_id": "plate-thickness-001",
  "parameters": [
    {"dimension": "D1@BlockExtrude", "unit": "mm", "values": [6, 8, 10]}
  ],
  "dry_run": true
}
```

Review the plan, then execute the same definition with `dry_run:false`. Optional `assertions` use the design-validation contract.

</details>

**Result:** Separate `.sldprt` files, rebuild and signed-dimension readbacks, mass/volume/bounds, valid-candidate rankings, and CSV/JSON reports. Source bytes and the open source's observed state are checked; only owned copies are closed. This compares supplied alternatives—it is not a strength analysis or an automatic optimizer.

### 3. Generate a product shot pack

**Tool:** `pro_shot_pack`

Render up to 12 explicit views with matching preview/final aspect ratios, then collect the images into a labelled contact sheet and manifest.

<details>
<summary><strong>Request: square hero, landscape front, portrait custom view</strong></summary>

```json
{
  "document_path": "C:\\Models\\Plate.SLDPRT",
  "request_id": "plate-shots-001",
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

Presets are 1024×1024, 1920×1080, and 1080×1920. Supply both `width` and `height` to override a preset, up to 4096 pixels per edge.

</details>

| Render route | Camera behavior | Requirements |
|---|---|---|
| **`project`** — used above | Fits an explicit perspective camera to verified native bounds and the output aspect ratio. Exports once, then renders owned SVPJ copies. | Compatible installed Offline Renderer and 2026 grouped export. |
| **`addin`** — default | Transfers the current native model-view framing. Portrait composition may crop differently from the viewport. | Installed/licensed Visualize and 2025+ add-in API. |

The project route supports isometric/front/back/left/right and world-Y-up custom directions, with zoom-out factors of 0.25–1. Unsupported directions are rejected before CAD work. Routes do not silently fall back. Project-copy ground shadows are on and reflections off. [Full framing contract](docs/engineering-workflows.md#product-shot-packs).

**Result:** Native PNGs, exact dimensions and SHA-256 hashes, previews, a contact sheet, and a JSON manifest. The original model-view camera is restored and verified. Image integrity does not certify artistic quality or material fidelity.

### Follow long-running work

A render or variant execution returns an `operation_id`. Poll `pro_operation` with `wait_seconds:20`. Retrieve a final image with `pro_result(kind="image")`; the default shot-pack image is the contact sheet. Select `artifact_id` for a particular shot.

Concise responses retain counts, failures, cleanup and report links. Full evidence is available through `details_uri` or `pro_result(kind="details")`.

## More of the toolkit

- **Native modeling:** Independent sketches, extrusions, revolutions, sweeps, lofts, holes, ribs, patterns, shelling, body operations, dimensions, equations, materials, drawings and export.
- **Health and repair:** Feature/equation/reference/mate diagnosis, optional deep checks, repair planning and separately authorized application.
- **Presentation:** RGB batches, installed `.p2m` appearances, HDRI/background controls, supported light settings, model-view and named cameras.
- **Assembly preparation:** Reference-preserving cloning, configuration selection, explicit poses and visibility control.
- **Offline inspection:** STL topology/bounds/volume inspection, standalone HTML viewers, and SVG previews.
- **Animation groundwork:** Native frame-preparation tools and geometric sheet bending. [Animation scope](docs/animation.md).

## Verification

**0.9.1 is checked by offline unit tests with fakes, by Ruff and by a live run on SOLIDWORKS 2026 SP4.1.** The live run covers all 94 CAD tools and 29 of the 42 PRO tools; the other 13 manage this server or need SOLIDWORKS Visualize. [What was and was not checked](docs/validation-v0.9.1.md). The GitHub matrix covers Windows/Linux with Python 3.11–3.13, plus a Windows wheel build that runs `twine check` and the installed `--selftest --offline`; Windows COM contracts are skipped on Linux.

**v0.7.0 live evidence:** all 88 CAD tools of that version had passing native fixtures, combining the full catalogue run and a disclosed focused UI-restoration retest, with the independent engine tested with the external CAD MCP package uninstalled. [Exact coverage and evidence](docs/validation-v0.7.0.md).

Real v0.7.0 acceptance on **SOLIDWORKS 2026 SP4.1** checked analytic plate volume, an intentionally failing requirement, three isolated variants, assembly bounds/clearance/mass, add-in renders, project-camera shot packs, and verified cleanup. This is evidence for the documented fixture and installation, not universal CAD or renderer compatibility.

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m ruff check src tests scripts benchmarks
.\.venv\Scripts\python.exe scripts\smoke_stdio.py
```

The live cases need an open SOLIDWORKS. They work only on documents they create, restore the settings they change and write a JSON receipt. SOLIDWORKS adds their files to its recent documents, which pushes your own entries out of that list:

```powershell
.\.venv\Scripts\python.exe scripts\validate_live_090.py --list
.\.venv\Scripts\python.exe scripts\validate_live_090.py --confirm-live
```

The earlier native acceptance uses newly generated scratch documents and requires an initially empty running SOLIDWORKS session:

```powershell
.\.venv\Scripts\python.exe scripts\validate_render_live.py --live --load-addin --output artifacts\render-check-new
.\.venv\Scripts\python.exe scripts\validate_native_core_live.py --live --group all --output artifacts\native-core-check-new
.\.venv\Scripts\python.exe scripts\validate_engineering_live.py --live --render --render-route project --output artifacts\engineering-check-new
```

[Verification report](docs/validation-v0.7.0.md) · [Portable native evidence](docs/evidence/v0.7.0-native.json) · [GitHub Actions](https://github.com/U-C4N/Solidworks-MCP-PRO/actions)

## Requirements

| Capability | Required environment |
|---|---|
| Offline mesh tools and portable tests | Python 3.11–3.13; no SOLIDWORKS session required. |
| Native CAD workflows | Windows, installed/licensed SOLIDWORKS. |
| Add-in rendering | Installed/licensed Visualize with 2025+ add-in API. |
| Part-grouped SVPJ export / native project opening | 2026+ API. |
| Project shot-pack route | Compatible installed Visualize Offline Renderer plus grouped export. |

### Operating boundaries

- All native COM work is serialized on one STA worker. Independent automation clients do not share PRO's lease.
- Plans are sequential and non-atomic. Earlier successful steps may remain after a later failure.
- Request-ID replay protection and last-known operation status persist in `<workspace>/operations.jsonl`. After a restart or uncertain timeout, inspect native state before resubmitting.
- Model identity, dimension names, tolerances, material choices, and movement targets must be explicit. Measurements do not establish manufacturing correctness.
- Native scene/RealView behavior depends on the local installation. RGB readback does not prove Visualize `.p2m` fidelity.
- Checkpoints of `pro_undo` work in parts, live in memory and end with the document or the server.
- The connection doctor checks identity and catalogue evidence; it does not start CAD. An offline doctor report cannot establish another chat's live connection.

Outputs default to `Documents/Solidworks-MCP-PRO`. Override with `SW_MCP_PRO_WORKSPACE`; generated client snippets use the checkout's `artifacts/` directory.

## Architecture

```mermaid
flowchart LR
    A[MCP client] --> B[Schema and workflow validation]
    B --> C[Operation registry and CAD lease]
    C --> D[Independent engine / single COM STA]
    D --> E[SOLIDWORKS]
    D --> F[Visualize]
    E --> G[Measurements and native files]
    F --> H[PNG images and manifests]
```

## Documentation

| Get connected | Workflows and evidence | Rendering and internals |
|---|---|---|
| [Client setup](docs/clients.md) | [Engineering workflows](docs/engineering-workflows.md) | [Visualize integration](docs/visualize.md) |
| [Troubleshooting](docs/troubleshooting.md) | [Changelog](CHANGELOG.md) | [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) |
| [Configuration examples](configs/) | [v0.7.0 verification](docs/validation-v0.7.0.md) | [Animation groundwork](docs/animation.md) |
| [Releases and packages](https://github.com/U-C4N/Solidworks-MCP-PRO/releases) | [Earlier workflow contracts](docs/fast-workflows.md) | [Historical performance evidence](docs/performance-benchmark.md) |

## License

The current CAD automation engine is implemented in this repository and requires no external CAD MCP engine. The project uses the Python MCP SDK and the libraries listed in [third-party notices](THIRD_PARTY_NOTICES.md). Versioned reports describe the implementation used by that release; historical benchmark timings do not measure the new engine.

Released under the **[MIT license](LICENSE)**. SOLIDWORKS and Visualize are trademarks of their respective owners. This is an independent integration.
