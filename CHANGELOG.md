# Changelog

## 0.9.1 — 2026-12-27

Live SOLIDWORKS acceptance: 0.9.1 is the first version since 0.7.0 that ran in a real
session. The run and a review of its results led to every fix below. What was checked, and
what was not, is in [docs/validation-v0.9.1.md](docs/validation-v0.9.1.md).

All 136 tools of 0.9.0 keep their names, inputs and defaults.

### Fixes: wrong results

- `add_box` works while you hold Shift. SOLIDWORKS reads the keyboard when it draws a
  rectangle: with Shift down, even while you type in another program, it draws a square
  with equal sides. The call failed with `DIMENSION_READBACK_FAILED`.
- `add_thread` cuts the size you ask for. SOLIDWORKS takes any text as a size: for `M6x1`,
  which its list spells `M6x1.0`, it cut an M1.2x0.25 thread and the tool reported success.
  The size is now looked up by its numbers and read back from the finished thread. A size
  the installed profile lacks is `INVALID_THREAD_SIZE` with the closest ones.
- `pro_settings` no longer loses a custom STL quality or a custom shaded quality. Choosing
  `coarse` or `fine` overwrote your own tolerances, and `restore` failed. They are now part
  of the backup and come back with it. A backup that 0.9.0 made without them restores the
  other settings and names the quality in `skipped`.
- `pro_settings` no longer switches backups on when it sets the number of backup copies.
- `pro_settings` reports and restores the unit system when you change only a unit of a
  document. SOLIDWORKS then makes the unit system `Custom`; the answer kept silent about it,
  and `restore` left it that way. A unit that the unit system refuses, such as `mass_unit`,
  now names `unit_system=Custom` as the way to set it.

### Fixes: assemblies and documents

- Closing an assembly releases its parts. They stayed loaded without a window, their files
  stayed locked, and closing the assembly a second time failed with
  `DOCUMENT_VISIBILITY_RESTORATION_FAILED`. The same goes for a drawing and its models.
  Closing is also faster.
- A part that another open assembly has suppressed or lightweight no longer counts as used
  by it. SOLIDWORKS closed such a part, and its unsaved changes were gone.
- `open_part` and `open_assembly` make a document that is already loaded the active one.
  They reported success, and the next call failed with `ACTIVE_DOCUMENT_CHANGED`.
- `close_part` closes the window of a part that was opened while an assembly held it, and
  of a part or an assembly that an open drawing shows.

### Fixes: inputs that were refused

- `allow_edit=true` works in the PRO tools. For colors, repairs, assembly configurations,
  visibility, poses, sheet bending, appearances, scenes and named cameras it was refused
  with `DOCUMENT_MISMATCH`, even with the right `document_path`, since 0.8.0. These tools
  only worked without it, on documents that the server had created or opened for editing.
- `add_swept_pipe` and `add_swept_profile` accept a path of `[x, y, z]` points, as their
  descriptions say, so a pipe can run in three directions.
- `add_extruded_profile_on_face` and `cut_profile_on_face` accept `[x, y]` points in the
  sketch of the face, and `add_extruded_profile` accepts `[x, y, z]` points on its plane.

### Behaviour changes

- `close_part` on an assembly or drawing refuses to throw away unsaved changes in a part
  that would close with it (`UNSAVED_CHANGES_PRESENT`, with the names in `documents`). With
  `discard_changes=true`, `discarded_documents` names those parts.
- `pro_assembly_clone` names the parts it cannot copy before it writes anything
  (`PACK_AND_GO_SOURCE_UNAVAILABLE`). SOLIDWORKS packs no virtual parts and no parts in the
  temporary folder; the tool left an incomplete copy and an unclear error.
- `pro_visualize_appearances` refuses `color_rgb` together with the stock file `color.p2m`,
  which always shows the color of the component. `pro_colorize` sets that color.
- `pro_settings` refuses `stl_quality=custom` and `shaded_quality=custom` with the advice to
  choose `coarse` or `fine`, already in the preview, unless the value is custom already.

### Documentation

- The README is new. Its pictures and numbers come from one bearing housing that 0.9.1
  built, changed, checked, assembled and rendered on SOLIDWORKS 2026. The `pro_build` call
  for it is in [docs/examples/bearing-housing.json](docs/examples/bearing-housing.json).
- The tests check every example call in the README against the schema of its tool, and every
  link into the repository.

## 0.9.0 — 2026-12-26

No live SOLIDWORKS acceptance run: 0.9.0 is verified by offline unit tests and fakes
only. `scripts/validate_live_090.py` holds the live cases; it has not been run. The
live evidence in [docs/validation-v0.7.0.md](docs/validation-v0.7.0.md) belongs to 0.7.0.

All 123 tools of 0.8.0 keep their names, inputs and defaults.

### Behaviour changes

- `close_part` refuses to throw away unsaved changes in a document the server did not
  create or import (`UNSAVED_CHANGES_PRESENT`); pass `save=true` or
  `discard_changes=true`.
- `save_part` and `save_assembly` to a new path without edit rights write a copy, and
  the open document keeps its own file.
- A failed plan reports the code of the step that failed instead of `TOOL_ERROR`.
- `--doctor` prints readable text. `--doctor --json` prints JSON and keeps the keys
  `python`, `platform`, `packages` and `workspace`.
- `pro_capture_view` attaches a picture of at most 1024 px by default; the file on disk
  keeps its full size.
- A result that carries an image has no `structuredContent`; its data is the JSON text.
- `compact` lists `pro_doctor` instead of `pro_connection_doctor`, which can still be
  called.
- Newly generated client snippets use the `live` profile. The bare command still uses
  `full`, and existing client files are not changed.
- The resource `solidworks-pro://guide` returns an index; the whole text is at
  `solidworks-pro://guide/all`.
- A self-intersecting profile, and a tangent segment directly after a spline, are
  refused. 0.8.0 passed both to SOLIDWORKS with wrong results.

### Fixes: your documents and sessions

- A call that finishes after its time budget returns its real result instead of
  `NATIVE_WORKER_STALLED`, so a retry no longer runs the change twice.
- A refusal that changed nothing no longer triggers an undo, which could take back your
  own last step.
- After a SOLIDWORKS restart the next call attaches again. A connection lost during a
  call is `CAD_DISCONNECTED`, and a running SOLIDWORKS that cannot be reached is
  `SOLIDWORKS_NOT_ATTACHABLE` instead of "start SOLIDWORKS".
- `get_status` works after you close the document the server was using.
- A part that an open assembly also uses can be closed.
- `rebuild` on a model with a broken feature lists that feature.
- A surface-only import and a per-component STL export are no longer reported as failed
  after they succeeded.
- Temporary SOLIDWORKS preferences are recorded before they change and are restored after
  a crash.

### Fixes: plans and operations

- `pro_run_plan` accepts new plans after 256 finished ones, and repair plans no longer
  run out after 128.
- `pro_run_plan` accepts `add_shell`.
- A refusal that changed nothing says `mutation_started: false`, and the corrected call
  may use the same `request_id`. A busy second server is `CAD_BUSY` and can be retried.
- A plan that waits for a stalled worker answers `NATIVE_WORKER_STALLED`, with the open
  dialogs, also in short replies.
- Two servers on one workspace no longer erase each other's replay records.
- The server exits when its client disconnects, even while a SOLIDWORKS call hangs.

### Fixes: geometry

- `add_swept_profile` places the profile at the start of the path, not at the origin.
- `add_chamfer` with `from_face` no longer selects the whole face, and it reports whether
  the direction was confirmed. `tangent_propagation` can be turned off.
- `delete_feature` lists the absorbed sketches it deletes; `with_absorbed=false` keeps
  them.
- `add_fillet` with `skip_shorter_mm` works.
- Modeled internal threads M3 to M12 fit standard tap drills.
- Holes on a face that is split into coplanar parts use the part under the point.
- A disabled equation no longer breaks the equation tools and `delete_feature`.
- A straight point inside a path no longer breaks its bend radius.
- Choosing edges by ID scans the model once, not once per ID.

### Fixes: rendering and checks

- A valid suppression equation no longer blocks render jobs.
- A project render leaves SOLIDWORKS free for other calls, and its time limit grows with
  the work.
- A blank render is flagged.
- Shot packs refuse unsupported sizes and directions before the export.
- Scene and appearance dry runs work on read-only documents.
- A successful Visualize export leaves no scratch folder.
- ASCII STL files with Turkish names are read.
- `--selftest --json` works, and the self-test no longer calls an installed SOLIDWORKS
  unregistered.

### Fewer tokens

- Size of `tools/list` in characters of compact JSON, for the same tools: the 123 tools of
  0.8.0 went from 136,297 to 118,078, and the 14 tools of the old `compact` from 20,447
  to 13,934. With the new tools, `full` has 129,971, `compact` 19,236 and `live` 7,941.
  Calls are still checked against the full schemas.
- `pro_tool_help` returns up to 8 schemas in one call, finds tools by word, suggests close
  names and serves the guide by topic.
- `list_faces`, `list_edges` and `list_features` accept `fields`, `limit`, `offset` and
  `compact`.
- The short reply of a plan carries small measurements and the new feature and dimension
  names, so no second call is needed for them.

### Doctor

- `pro_doctor` and `--doctor` share one report. It lists only problems, each with its fix
  and who may apply it. It never starts SOLIDWORKS and never waits for a running call.

### Settings

- `pro_settings` lists, reads, previews, changes and restores 42 SOLIDWORKS settings.
  A change is backed up first and read back; a value that SOLIDWORKS does not keep takes
  the whole call back.
- `scope=server` writes a client snippet for the tool profile, workspace or time budget.

### Live design

- New `live` profile with 11 tools; `pro_call` runs any other tool by name.
- `pro_context` reads the open model and your selection in one call.
- `pro_build` runs up to 64 steps in one call, redraws between them and attaches a small
  picture.
- `pro_edit` changes up to 32 dimensions with one rebuild, or none of them.
- `pro_undo` returns a part to a checkpoint and checks the result. It refuses when the
  model was changed outside the server.

### New native tools

- `custom_properties`, `configurations`, `rename_feature`, `cut_revolve`, `measure` and
  `bom`.
- `add_hole` and `add_hole_on_face` cut up to 64 holes in one feature with `points_mm`.
- Faces can be named by feature and direction, such as `feature:Plate:+z`.

## 0.8.0 — 2026-12-10

No live SOLIDWORKS acceptance run: 0.8.0 is verified by offline unit tests and fakes
only. The live evidence in [docs/validation-v0.7.0.md](docs/validation-v0.7.0.md)
belongs to 0.7.0.

- R1 Write authorization: `close_part(save=True)` and saves onto a document's own
  file need edit rights; lasting PRO bridge edits need rights or `allow_edit=true`,
  which adopts the active document only when its path equals `document_path`.
- R2 Hung COM calls: the STA worker reports a stall after its budget (300 s,
  `SOLIDWORKS_MCP_PRO_STALL_SECONDS`), new work fails fast with
  `NATIVE_WORKER_STALLED`, open SOLIDWORKS dialogs are listed, and an OLE message
  filter retries busy-server rejections for up to 30 s.
- R3 Operation registry: finished operations become bounded tombstones persisted in
  `operations.jsonl`; replaying an evicted key returns `OPERATION_RESULT_EXPIRED`
  and never re-runs CAD, and codes such as `OUTPUT_EXISTS` survive. A keyed call
  refused before any change (`mutation_started: false` with a pre-mutation code
  such as `NATIVE_WORKER_STALLED` or `DOCUMENT_NOT_AUTHORIZED`) releases its key
  (`request_key_released: true`), so the corrected retry runs instead of replaying
  the refusal.
- R4 One error envelope: every failure carries `code`, `message`, `hint`,
  `retryable`, `mutation_started`, and `field` for schema violations.
- R5 Paths: `~` and `%NAME%` are expanded, and relative output/open paths fail with
  `RELATIVE_PATH` instead of resolving against the server's working directory.
- R6 SOLIDWORKS 2027 and non-English installs: `keep_inside` cuts use a mid-plane
  blind cut, `make_drawing` finds the isometric view by orientation, and the input
  dimension preference is restored after a crash.
- R7 Discoverability: real descriptions for all 88 native tools and their fields,
  grouped `pro_tool_help`, `solidworks-mcp-pro --selftest [--offline]` and
  `docs/compatibility.md`.
- R8 Packaging prep (nothing uploaded): `mcp>=1.30,<2`, classifiers, `server.json`
  for the MCP Registry, Ruff `B`/`PLE`, and a CI matrix for Python 3.11–3.13 with a
  wheel build, `twine check` and an installed-wheel self-test.
- R9 Docs: `docs/troubleshooting.md`, `SECURITY.md`, `CONTRIBUTING.md`, a user
  quickstart without `-Dev`, and an updated agent guide.

## 0.7.0 — 2026-11-04

- Replace the external CAD MCP runtime and adapted guard with an independent
  88-tool engine: native SDK binding, bounded STA worker, document/session policy,
  geometry, features, assemblies, topology and offline mesh operations.
- Preserve public tool names and units while requiring explicit edit authorization
  for existing documents. Reject silently changed active targets and stale entity IDs.
- Check native features, errors and measurements. Record undo availability, verify
  the observed rollback signature, and report uncertain outcomes explicitly.
- Retain the 35 PRO tools, compact workflow profile, rendering and engineering
  workflows on the independent runtime. Remove the external CAD engine dependency.
- Add separate native acceptance recipes for all 88 tools, with analytic geometry
  expectations, prerequisite failures and owned-document cleanup evidence.
- Verify all 88 distinct tools across a full catalogue run and focused native
  retesting. Publish 1,684 automated tests plus independent engineering, add-in
  rendering and project-shot-pack evidence with source hashes and exact scope.

## 0.5.0 — 2026-11-03

- Diagnose exact active saved models, with optional native geometry/interference checks. Plan repairs without changes; apply separately with stale-state and replay checks.
- Recognize reported mate errors, failing features and broken equations as failed postconditions while preserving warning-only evidence.
- Batch RGB with complete preflight, native readback, no-op skipping, one redraw and verified rollback, including previously absent overrides.
- Orchestrate static normal/exploded preview and final renders under one operation/lease. Restore exact matrices and model-view camera without saving or rebuilding posed models.
- Offer a ten-tool compact profile, on-demand tool schemas, concise results backed by full evidence, image-free workflow polling and explicit image retrieval. Existing launches default to full; generated snippets select compact.
- Provide separately labelled discovery/envelope benchmarks and opt-in native scratch acceptance. No universal speed or token percentage is claimed; native RGB readback does not establish P2M render fidelity.

## 0.4.0 — 2026-11-03

- Provide 17 PRO tools (105 total), adding native Visualize project launch, component appearance assignment, scene/HDRI/light controls and active-view camera framing.
- Run native rendering and 2026 grouped project export through fixed internal SOLIDWORKS macros to preserve the UI apartment required by material conversion. No arbitrary macro input or Computer Use is exposed.
- Validate exact active saved CAD paths, appearance targets, native light IDs, camera vectors and post-application readbacks. Keep partial-state and unsupported-setting failures explicit; no automatic scene or camera save is implied.
- Retain decoded image dimensions, output hashes, stage timing and background-operation tracking. Verify real 4K Visualize output, native camera framing, HDRI assignment and light disabling separately from the historical CAD speed benchmark.
- Document the observed RealView prerequisite for scene preset insertion and native floor-setting limitations. Validate the integrated source with 561 tests and Ruff; build local wheel and source ZIP artifacts.

## 0.3.0 — 2026-11-03

- Enter SOLIDWORKS command mode before capturing feature history. Preserve the complete snapshot, exception rollback, original quiet-UI scope and prior command flag restoration.
- Attach before the command-mode guard on the first `new_part`, so its `NewDocument` runs in command mode too. Other tools do not gain eager connection side effects.
- Compile and check MCP tool schemas once at initialization, while normalizing and validating every request through the same PRO validator. Remove the SDK's duplicate per-call schema meta-validation.
- Benchmark current PRO, frozen 0.2.0 and four unchanged rivals with retained warm-ups and six counterbalanced repetitions. Close the measured CAD fixture before running default-policy probes on a separate fixture.
- Retain historical measurements; publish source digests, independent volume/bounds checks, per-stage distributions and scoped speed comparisons.

## 0.2.0 — 2026-11-03

- Benchmark unmodified, pinned hjbaard, HarrierPigeon, soheil-mp and Andrew implementations through MCP stdio; serial native CAD cases use a separate COM volume/bounds oracle. Keep discovery, geometry, default safety policies and speed measurements separate.
- Reject malformed nested geometry, nonfinite/overflowing numbers and documented invalid size relationships before CAD. Validate all plan inputs and output targets before any step runs.
- Stop plans when native responses report a failed rebuild or broken features even if their `ok` flag is true.
- Refuse existing native save/export/screenshot/drawing output by default; explicit `overwrite:true` allows intentional replacement. Account for added native suffixes and per-component export collisions.
- Avoid feature-history snapshots and UI redraw work for part mass-property reads; keep the original guarded path for assemblies and all modelling mutations.
- Publish raw benchmark evidence, repeated descriptive statistics, new regression tests and remaining limitations. No universal speed or capability supremacy is claimed.

## 0.1.0 — 2026-11-03

- Extend `solidworks-mcp==0.19.0` with 13 PRO tools (101 total).
- Official SOLIDWORKS Visualize add-in: detect/load, photorealistic PNG/JPEG rendering, native SVPJ export, restored settings and decoded output validation.
- Typed Visualize COM vtable calls on the existing STA worker; avoids the live-tested pywin32 IDispatch return-interface failure.
- Background operations, polling, request deduplication and cross-process PRO lease.
- Complete-plan schema validation, sequential execution, failure stop and plan audit.
- Inline model screenshots, expected-volume comparison and offline STL viewer/SVG/topology inspection.
- Codex/Claude configuration generator, Windows setup, protocol smoke tests and source/wheel packaging.

See README.md for current capabilities and tested limits; versioned validation files retain historical evidence. There is no blanket superiority or all-version compatibility claim.
