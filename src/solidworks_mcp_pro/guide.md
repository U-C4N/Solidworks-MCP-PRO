# SolidWorks MCP PRO agent guide

Version 0.9.0. This is the index. Read only the topic you need: `pro_tool_help {"topic": "rights"}` or the resource `solidworks-pro://guide/rights`; `solidworks-pro://guide/all` is the whole text. Native geometry conventions are in `solidworks://guide`.

## Always

- Units are millimetres, degrees and kilograms.
- Create new documents for new designs and preserve the user's documents. An existing document changes only after an explicit allow_edit=true (topic rights).
- Read code, message and hint of a failure and fix the call. Repeat it unchanged only when retryable=true; inspect the document first when mutation_started is true or null (topic errors).
- A call that takes long returns a running operation_id. Poll it with pro_operation wait_seconds=20. Never resubmit it: a client timeout does not stop CAD or a render.
- NATIVE_WORKER_STALLED means SOLIDWORKS is waiting, usually for a dialog. Ask the user to answer it.
- Report real measurements and show the real image. Never call a mesh preview or the viewport a photorealistic render, and never guess a dimension or a missing reference.

## Finding a tool

- `pro_tool_help {"query": "hole"}` finds tools by word, `{"tools": ["add_box", "add_hole"]}` returns up to 8 schemas in one call, and without arguments it lists every tool by group.
- Every tool can be called in every profile; a profile only decides what the tool list shows. Native tools also run as steps of pro_run_plan. In the live profile pro_call runs any tool by name.

## Topics

- start: which server this is, a first part, tool profiles
- rights: which calls need edit rights and how to get them
- errors: failure fields, stalled worker, retries and lost operations
- modeling: plans, dry runs, measuring, meshes, diagnosis and repair
- live: working with the user on the open model
- rendering: Visualize, render jobs, shot packs, scenes, cameras, appearances
- settings: tool profiles, workspace and environment variables
- studies: design checks and variant studies
- files: outputs, overwriting, artifacts, results on demand

<!-- topic: start -->
# Start

This server owns an independent native CAD automation engine; no other CAD MCP server is needed.

When anything does not work, call pro_doctor first. It checks Python, packages, the SOLIDWORKS registration and processes, open dialogs, the CAD worker, the workspace and the active document, and lists only problems. scope=full adds client files, SOLIDWORKS options that stop for a question, default templates, Visualize, language and memory; only=[check ids] runs just those. It never starts SOLIDWORKS and never waits for a running call: such checks are listed in skipped. status is blocked when CAD work cannot run, degraded when it can, else ready.

fix_kind says who may repair a finding. auto_safe: fix=safe does it (restore recorded temporary options, create the workspace folder, write a client snippet to merge). confirm: ask the user, then make the call in via. manual: tell the user the sentence in fix. The command --doctor prints the same report; --live adds the full scope and --json prints JSON.

pro_connection_doctor establishes this running server's identity and actual tool profile. The offline --connection-doctor command and the connection_doctor module never establish another client's live connection. Correct a source/package version mismatch by installing, do not hide it. No doctor call launches configured commands or starts CAD.

get_status attaches to the running SOLIDWORKS without creating a document.

A first part: new_part, then features, as steps of one pro_run_plan. Dry-run it, execute it with a unique request_id, check it with pro_verify_volume, look at it with pro_capture_view, and save it with save_part to a new path.

<!-- topic: rights -->
# Edit rights

Documents this server created are editable. Existing documents require explicit allow_edit=true on open_part, open_assembly or activate_document before mutation.

close_part(save=True) and save_part/save_assembly onto the document's own file need edit rights (DOCUMENT_NOT_AUTHORIZED). Modeling tools and close_part(save=True) refuse read-only and view-only documents with DOCUMENT_READ_ONLY.

PRO tools that leave a lasting change in the active document change only documents this server opened with allow_edit=true: pro_colorize, pro_repair action=apply, pro_render_job colors/poses, pro_visualize_appearances, pro_visualize_scene, pro_visualize_named_camera, pro_assembly_pose, pro_assembly_visibility, pro_assembly_configure and pro_sheet_bend. Otherwise they fail with DOCUMENT_NOT_AUTHORIZED.

Pass allow_edit=true on the PRO call to adopt the active document for that edit. Adoption happens only when the active document's path equals document_path, otherwise DOCUMENT_MISMATCH (NO_ACTIVE_DOCUMENT when no document is active).

Not gated: dry runs, inspection, cloning to copies, diagnosis, repair plans, design validation, variant studies, camera framing that render jobs restore, and rendering/export.

<!-- topic: errors -->
# Errors, stalls and retries

Every failed result carries top-level code (UPPER_SNAKE), message, hint (or null), retryable (bool) and mutation_started (true, false, or null when unknown). Schema violations also carry field, a JSON pointer to the bad argument. Older keys such as error, error_code and status remain. docs/troubleshooting.md lists the codes.

Read hint and fix the call. Retry unchanged only when retryable=true, and inspect the document first when mutation_started is true or null. A refusal that changed nothing (mutation_started=false, such as DOCUMENT_NOT_AUTHORIZED or NATIVE_WORKER_STALLED) carries request_key_released=true: the corrected call may reuse the same request_id or repair plan_id.

Stalled worker. All COM work runs on one STA worker. A call running past its budget (300 s by default, SOLIDWORKS_MCP_PRO_STALL_SECONDS; long Visualize work announces 6 h) marks the worker stalled. While stalled, new and queued calls fail fast with NATIVE_WORKER_STALLED (retryable=true, mutation_started=false) and the running call is never interrupted. The failure lists visible SOLIDWORKS dialog titles: ask the user to answer or close that dialog, then poll pro_operation or retry once the worker recovers. Do not resubmit the stalled work itself.

Long calls. They return a running operation_id. Poll it; never blindly retry after a timeout. Work already submitted to COM cannot be aborted by cancelling an MCP request. pro_operations finds a lost ID. At session capacity, finish and inspect operations before restarting. Normal stdio EOF drains tasks; force-killing the server does not.

Replay. Request replay protection and last-known status persist in the workspace journal operations.jsonl. A replayed key whose result was evicted returns OPERATION_RESULT_EXPIRED and never re-runs CAD. Work interrupted by a restart reads back as indeterminate, so inspect before resubmitting.

Undo verification covers the reported feature/configuration/error/volume signature and does not prove every internal CAD state was restored. An unavailable rollback stays explicitly unverified.

<!-- topic: modeling -->
# Modeling

Plan the features, then pro_run_plan (dry_run is the default), then the same plan with dry_run=false and a unique request_id, then pro_verify_volume and pro_capture_view. result_view=summary returns one short row per step; full returns every native result.

A dry run validates every step's schema, documented input relationships and output targets before any mutation. It does not prove that the geometry is feasible. Stop on the first failed measurement. A reported failed rebuild or broken feature becomes CAD_POSTCONDITION_FAILED and stops the following steps. A plan failure does not undo earlier successes.

Health. pro_diagnose(document_path) reads the health of the active model; warnings, errors and unknown checks are distinct. deep=true adds body/interference checks and may mark an unchanged assembly dirty through native Done(); that verified side effect is reported and never cleared or saved.

Repair. pro_repair(action=plan, document_path) creates detached steps without changing CAD. Only a separate user instruction authorizes pro_repair(action=apply, plan_id), which needs edit rights or allow_edit=true. Stale plans and repeated attempts are guarded. Never guess dimensions, delete mates or substitute missing references.

Meshes. STL has no unit metadata; coordinates are assumed to be mm. Mesh volume is reported only for watertight, consistently oriented, nondegenerate triangles. Self-intersections and disconnected-shell winding need independent inspection; topology checks alone do not prove manufacturability.

PRO instances share a cross-process CAD lease, but unrelated SolidWorks automation does not. Avoid controlling one CAD session from several independent servers. Native operations verify active-target identity, feature errors and restoration receipts. There is no raw VBA, Python or shell execution tool.

<!-- topic: live -->
# Working on the open model

The live profile lists a few tools for designing together with the user; every other tool runs through pro_call {tool, arguments} with the same validation, rights, locks and reply as a direct call. Find a tool with pro_tool_help query and read its schema with tools.

pro_build creates a part in one call. A bracket with four holes and round corners:

```json
{"new": "part", "steps": [
  {"id": "plate", "tool": "add_box", "arguments": {"width_mm": 80, "height_mm": 60, "depth_mm": 8, "name": "Plate"}},
  {"id": "holes", "tool": "add_hole", "arguments": {"diameter_mm": 6, "points_mm": [[10, 10], [70, 10], [10, 50], [70, 50]], "name": "Holes"}},
  {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 4, "edges": "z", "name": "Fillet"}}
]}
```

All steps are checked before the first one runs, so no dry run is needed. A later step can use the result of an earlier one: `{"$ref": "plate.feature"}` or `{"$ref": "plate.dimensions.depth"}`. Without new the steps go to the active document, which needs edit rights, or document together with allow_edit=true. A failed step stops the build; on_error=rollback then takes back the steps before it (parts only). Saved files stay. Steps that overwrite files, delete dependent features or replace components need pro_run_plan (STEP_NEEDS_PLAN). A build that takes long returns a running operation_id: poll it.

Then work in a loop: pro_context reads the model and what the user selected, pro_edit changes dimensions such as `{"set": {"Plate.depth": 10}}`, and pro_undo takes the last change back, or everything from a checkpoint on. pro_undo after pro_build removes the whole build. Look at the result and tell the user what changed.

pro_capture_view returns the picture itself, at most 1024 px on the long side by default. Pass max_px (256 to 2576) to see fine detail. The full-size PNG stays at path. When the host cannot show images, give the user the local path.

The user can change the model at any time. Entity IDs expire after edits, so list faces or edges again instead of reusing old IDs.

<!-- topic: rendering -->
# Rendering

Render job. Prefer pro_render_job(document_path, request_id) for a diagnosed preview and final. It uses the exact active saved model, the current scene and explicit optional RGB assignments. The default preview is 960x540/50 passes, the final 1920x1080/200, denoiser on; quality=4k selects a 3840x2160 final. mode=exploded requires explicit top-level component position_mm and rotation_deg transforms, at most 128; no disassembly is inferred. Temporary matrices and the model-view camera are restored and verified; requested colors remain unsaved. No automatic save or repair occurs. Named cameras are refused before mutation. Native RGB readback does not prove Visualize P2M fidelity; show the real final image for review.

Shot pack. pro_shot_pack(document_path, request_id, shots) makes 1..12 explicit native product shots. A shot has a unique ASCII name, a view, optional aspect square/landscape/portrait, optional width+height together, and optional zoom_factor. custom requires from_direction and optional up_direction. Previews preserve the exact requested aspect; final PNGs, a contact sheet and a JSON manifest are generated from the current scene/materials. It does not save, recolor, pose or infer an explosion. Restoration of the original model-view camera is verified before the lease is released. A named active camera is refused by the existing checkpoint guard. Image integrity is not aesthetic acceptance. The default pro_result image is the contact sheet; select artifact_id for a particular final.

Portrait framing. For stable portraits choose pro_shot_pack(render_route="project"). It reads verified native bounds, exports one part-grouped SVPJ (2026+) and renders owned copies through the installed Offline Renderer with explicit perspective fit cameras. Supported directions are iso/isometric/front/back/left/right and custom with world-Y up; zoom_factor 0.25..1. Other directions, up vectors and crop zooms are rejected before native work. Previews and finals keep the exact target ratio, and the fit uses the smaller horizontal/vertical half-FOV. Project-copy ground shadows are on and reflections off. The default render_route="addin" uses model-view transfer, which can crop portrait images regardless of the local viewport zoom; show the actual image. No silent route fallback is permitted or claimed.

Single render. pro_visualize_status, then pro_visualize_render(request_id, width, height, passes, image_format, denoiser), then pro_operation(operation_id). The actual SOLIDWORKS Visualize add-in renders the current model's appearances and scene. The add-in API requires SolidWorks 2025+ and an appropriately installed and licensed Visualize. Grouped native SVPJ export uses 2026+; appearance grouping can use the 2025 API. Never describe an offline mesh preview or the SolidWorks viewport as a photorealistic Visualize render.

Appearances. Inspect with pro_visualize_appearances(document_path, assignments, dry_run=true) first: it validates exact component targets and shows their current appearance collections. dry_run=false (with allow_edit=true for an active document this server did not open) applies local .p2m render appearances to the active saved assembly's current display state. Optional color_rgb [0..255, 0..255, 0..255] requests a color override, but a native .p2m material can reset that color during application. A mismatched read-back fails after application; arbitrary custom RGB support is not guaranteed. Work on an authorized render copy, validate the returned assignment results, then render a small material check. This changes assembly appearances without saving or modifying referenced part files. A failed batch can leave partial changes; inspect its report before retrying.

Projects. pro_visualize_export creates an .svpj, and pro_visualize_open_project(path) sends an existing local project to the Visualize application through the native IVisualizeAddinManager2.LaunchVisualize API (2026+). The open call does not need an active CAD document. No screen clicks, shell or arbitrary command execution are involved. launch_requested confirms native API acceptance only; project_loaded=null means that loading was not independently verified. Do not describe a window-title change or GPU-device initialization as proof that the project loaded.

Scene and light. Inspect pro_visualize_scene(document_path, dry_run=true), then apply (allow_edit=true adopts the active document) an existing local .p2s scene and/or .hdr/.exr environment. Inserting a .p2s requires RealView; the tested GPU/installation could not enable it and insertion failed, while direct HDRI assignment to the existing scene was verified. Do not assume preset insertion is supported on every GPU. environment_rotation_deg is 0..360 degrees. Optional floor_shadows and floor_reflections request native floor settings; reflections cannot be requested with shadows disabled. The native API can reject or couple floor changes. A failed readback is reported as failure, potentially after partial changes, rather than guaranteed floor support.

Disable up to 64 lights by unique exact disable_light_names, or by disable_light_ids from the fresh native inventory when names are duplicated; do not supply both nonempty lists. Inserting a scene can replace light IDs, so scene_path and a nonempty disable_light_ids list require separate calls with a fresh inspection between them. Disabling targets both native viewport and render-light flags. An HDRI containing studio light panels supplies softbox-style illumination; this tool does not create a separate Visualize softbox light object. Scene changes are not saved automatically; check a native preview before the final render.

Backdrop. background_type="environment", "plain" or "gradient" selects the native backdrop. hdri_path defaults it to environment unless background_type explicitly overrides it. background_top_rgb controls a plain or gradient background; background_bottom_rgb is valid only for a gradient. Colors are three integers 0..255. Native HDRI lighting and a separate plain backdrop may transfer differently to Visualize, so verify the rendered result. PhotoView RenderingBrightness is not exposed as a scene argument: a native 0.8-to-2.0 readback change produced no demonstrated Visualize exposure change in the controlled render comparison. Do not advertise native PhotoView brightness as a verified Visualize exposure control.

Camera. pro_visualize_camera(document_path, action="inspect") reads the active model-view framing. action="apply" sets a standard view, or view="custom" with from_direction pointing from the model toward the camera and optional up_direction (default [0,1,0]); these are directions, not positions in millimetres. Use nonzero, nonparallel vectors. fit=true optionally fits the model, then zoom_factor (0.25..2) adjusts its framing. perspective=true enables native perspective; object_sizes_away (1..20) is a distance in object sizes, not a focal length. This edits the native active view rather than creating a named camera feature. No automatic save or depth-of-field/lens control is implied. Inspect the actual Visualize preview to confirm the transfer of composition.

<!-- topic: settings -->
# Server settings

Tool profiles, chosen with --tool-profile when the client starts the server: full lists every tool except pro_call and is the default of the bare command; compact lists the workflows; live lists a short set for working on the open model. pro_capabilities and pro_doctor name the profile in use. A profile never blocks a call by name. Changing it means editing the client's own configuration and restarting the server; this server never edits a client file. scripts/configure_clients.py writes snippets to merge.

- --workspace or SW_MCP_PRO_WORKSPACE: folder for outputs, the audit and the operation journal; default Documents/Solidworks-MCP-PRO.
- SOLIDWORKS_MCP_PRO_STALL_SECONDS: seconds before a running call counts as stalled; default 300.
- SOLIDWORKS_MCP_PRO_MESSAGE_FILTER=0: turns off the automatic retry of calls that a busy SOLIDWORKS rejects.
- SOLIDWORKS_MCP_PRO_STATE_DIR: folder for the record of SOLIDWORKS options to restore after a crash.

<!-- topic: studies -->
# Checks and studies

Design checks. pro_validate_design(document_path, assertions) checks explicit requirements on the exact active saved part or assembly. An assertion has a unique id, kind, unit, abs_tolerance and expected or min/max. Kinds: dimension (exact name, mm/deg), mass (kg), volume (mm3), bbox_size (axis x/y/z, mm), distance (exact component_a/component_b, mm). The relative tolerance defaults to zero. ok=true means the requested checks completed; passed=true additionally means every requirement held. Failed conditions remain failed; unknown native measurements are never a pass. The scan does not rebuild, save, activate documents or change the selection. Distance is unsigned and zero does not establish an interference-free fit. The state comparison covers the top model metadata and file stat, not a full recursive geometry snapshot.

Variant studies. Call pro_variant_study(document_path, request_id, parameters, dry_run=true) before execution. Supply one or two exact dimensions with mm/deg units and explicit value arrays; the Cartesian product is limited to 16. dry_run writes nothing. Execute with dry_run=false and the same request_id after reviewing the plan. The source must be a saved self-contained .sldprt, clean if open; external references are refused. Every candidate starts from an independent copy, has its dimensions read back and its rebuild and feature errors checked, then mass, volume and tight bounds are measured. Optional assertions use the same design contract. The lightest valid candidate is ranked first; this is not an optimizer or a strength analysis. Source bytes and open-source metadata are rechecked, owned copies closed, and the prior active document restored. Reports include CSV/JSON paths and resource URIs.

<!-- topic: files -->
# Files and results

Paths. Paths for save, export, screenshot, make_drawing and open must be absolute after ~ and %NAME% expansion, otherwise RELATIVE_PATH.

Overwriting. save_part, save_assembly, export, screenshot and make_drawing refuse an existing normalized output path unless overwrite=true is supplied. Use a new path or obtain the user's authorization to replace the file. Per-component exports require an empty destination directory by default because SOLIDWORKS chooses the component filenames. These checks are not atomic against unrelated applications writing at the same time.

Artifacts. Output files use unique names. Only registered server-produced files are readable as solidworks-pro://artifact resources. Large files remain local paths. The audit contains plan outcomes and timings without full arguments.

Results on demand. Workflow and compact replies are concise; the full evidence is at details_uri or pro_result(operation_id, kind=details). Workflow polls are image-free; deliver the real final once with pro_result(operation_id, kind=image). Retrieval never repeats CAD.

Images. pro_capture_view, pro_result kind=image and successful render polls attach the image, scaled to max_px on the long side; image gives the shown and the source size and the file on disk keeps its full size. Show these real images when the host supports them, otherwise the returned local paths.

Viewers. pro_preview_model and pro_preview_stl write standalone offline HTML viewers that need no network or CDN. A host's optional visualization plugin is separate and is not invoked by this server.
