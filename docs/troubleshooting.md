# Troubleshooting

Every failed tool result carries the same top-level fields:

| Field | Meaning |
|---|---|
| `code` | An UPPER_SNAKE error code, listed below. |
| `message` | What went wrong, in plain words. |
| `hint` | What to do next, or `null` when there is no generic advice. |
| `retryable` | `true` when the same call may succeed later without changes. |
| `mutation_started` | `false`: nothing was changed. `true`: the document may have changed. `null`: unknown, so inspect the document before retrying. |
| `field` | For schema violations, a JSON pointer to the bad argument (for example `/assignments/0/color_rgb`). |

Older keys such as `error`, `error_code` and `status` are still present for compatibility.

To check an installation without touching CAD, run:

```powershell
solidworks-mcp-pro --selftest --offline
```

Without `--offline` the self-test also looks for an already running SOLIDWORKS instance. It never starts SOLIDWORKS.

## Codes

### DOCUMENT_NOT_AUTHORIZED

**Meaning:** The call would change an existing document that this server did not open with edit rights. Since 0.8.0 this also covers `close_part(save=True)`, saving onto a document's own file, and lasting PRO edits (colorize, repair apply, Visualize appearances/scene/named camera, assembly pose/visibility/configure, sheet bend). Nothing was changed.

**What to do:** Open the document through this server with `open_part`/`open_assembly`/`activate_document` and `allow_edit=true`, or pass `allow_edit=true` on the PRO edit call. `allow_edit` adopts the active document only when its path equals `document_path`; if another document is active, activate the intended one first (a path that does not match gives `DOCUMENT_MISMATCH`). The refusal changed nothing and carries `request_key_released: true`, so the corrected call may reuse the same `request_id` or repair `plan_id`. Read-only or view-only documents are refused with `DOCUMENT_READ_ONLY`: save to a new path instead.

### NATIVE_WORKER_STALLED

**Meaning:** A COM call has been running past its budget (300 s by default; long Visualize work announces 6 h), usually because SOLIDWORKS shows a modal dialog or is busy. This call was not started (`retryable: true`, `mutation_started: false`). The running call is never interrupted. The result may list the titles of visible SOLIDWORKS dialog windows and the label and age of the stuck call.

**What to do:** Look at SOLIDWORKS and answer or close the dialog. Then poll the original operation with `pro_operation` and retry this call once the worker recovers. A refused call with a `request_id` or repair `plan_id` carries `request_key_released: true`, so the retry may reuse the same key. Do not resubmit the stalled work itself. To change the budget, set `SOLIDWORKS_MCP_PRO_STALL_SECONDS` before starting the server. If SOLIDWORKS never responds, save your work if possible and restart SOLIDWORKS and the server.

### RELATIVE_PATH

**Meaning:** A `path` for `save_part`, `save_assembly`, `export`, `screenshot`, `make_drawing`, `open_part` or `open_assembly` is still relative after `~` and `%NAME%` expansion. The server no longer resolves it against its own working directory, which is rarely the folder you expect. Nothing was changed.

**What to do:** Pass an absolute path such as `C:\Work\part.sldprt`, `~\Documents\part.sldprt` or `%USERPROFILE%\part.sldprt`. Only defined environment variables are expanded; `$` is left alone.

### OUTPUT_EXISTS

**Meaning:** The output file already exists, and save/export/screenshot/drawing calls never overwrite by default (no-clobber). Nothing was written.

**What to do:** Choose a new path, or pass `overwrite=true` when replacing that file is really intended. Per-component exports report `OUTPUT_DIRECTORY_NOT_EMPTY` for a non-empty destination folder; use an empty folder.

### OPERATION_RESULT_EXPIRED

**Meaning:** The `request_id` was already used, but the stored result of that operation was evicted from the bounded registry. Replay protection still holds: the CAD work is not run again. (Polling an evicted `operation_id` returns `OPERATION_EXPIRED` with its last known status.)

**What to do:** Inspect the document or output files to see what the earlier operation did. If you want to run the work again, use a new `request_id`. Tombstones are kept in `<workspace>/operations.jsonl`, so this also applies after a server restart.

### VISUALIZE_RENDERER_BUSY

**Meaning:** A Visualize Offline Renderer process was still running and did not stay absent long enough before the new project render. No renderer process was terminated and no new render was started.

**What to do:** Wait for the current render (from this or another tool) to finish, or close it in Visualize yourself, then retry. Poll running operations with `pro_operation` rather than submitting another render.

### NOT_CONNECTED

**Meaning:** No SOLIDWORKS application is attached. Inspection and validation tools do not connect on their own.

**What to do:** Start SOLIDWORKS yourself, then call the native `get_status` tool to attach to the running instance, and retry. `solidworks-mcp-pro --selftest` shows whether SOLIDWORKS is registered and running.

### OPERATION_CAPACITY

**Meaning:** The operation registry is full of running operations, so no new work was started (`retryable: true`). Finished operations no longer cause this; only running ones are pinned.

**What to do:** Wait for running operations to finish (poll them with `pro_operation`, list them with `pro_operations`), then start the work again.

### DRAWING_ISOMETRIC_UNAVAILABLE

**Meaning:** `make_drawing` could not find an isometric model view on the source part: there is no `*Isometric` view and no standard view (name starting with `*`) whose orientation matches the isometric orientation. This can happen with unusual templates or localized installs.

**What to do:** Insert a named view such as front, top or right instead, or restore the part's standard views in SOLIDWORKS and try again. Report the SOLIDWORKS version and language if a standard install fails.

## Other common codes

| Code | What to do |
|---|---|
| `DOCUMENT_MISMATCH` | Re-read the active document and pass the path or title you mean to change. |
| `DOCUMENT_READ_ONLY` | Reopen the document with write access, or save to a new path. |
| `NO_ACTIVE_DOCUMENT` | Open or create a document in SOLIDWORKS, then retry. |
| `ACTIVE_DOCUMENT_CHANGED` | Check which document is active and repeat the call against the intended one. |
| `OPERATION_KEY_CONFLICT` | Use a new `request_id`, or resend exactly the same arguments with the existing one. |
| `NATIVE_QUEUE_FULL` | Wait for queued native calls to finish, then retry. |
| `CAD_POSTCONDITION_FAILED` | Inspect the document, undo partial changes if needed, and adjust the request. |
