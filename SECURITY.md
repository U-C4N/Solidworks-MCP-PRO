# Security policy

SolidWorks MCP PRO is a local stdio MCP server. It runs with the rights of the user who starts it and drives the SOLIDWORKS session on the same machine. It opens no network port and has no tool that runs arbitrary VBA, Python or shell commands.

## Supported versions

Security fixes go into the latest release (currently 0.8.0). Older versions are not patched.

## Authorization model

An AI assistant should only change what the user asked it to change. The server enforces this in four places:

- **Edit rights (`allow_edit`).** The server does not change a document it was not given edit rights for. A native tool changes an existing document only after `open_part`, `open_assembly` or `activate_document` with `allow_edit=true`. `close_part(save=True)` and `save_part`/`save_assembly` onto the document's own file need those rights too (`DOCUMENT_NOT_AUTHORIZED`). Modeling tools and `close_part(save=True)` refuse a read-only or view-only document with `DOCUMENT_READ_ONLY`. Documents the server created itself are editable.
- **PRO bridge gating.** PRO tools that leave a lasting change in the active document (colorize; repair apply; Visualize appearances, scene and named camera; assembly pose, visibility, bend and configure) need the same rights, or `allow_edit=true` on the call. That flag adopts the active document only when its path equals `document_path`; otherwise the call fails with `DOCUMENT_MISMATCH` (`NO_ACTIVE_DOCUMENT` when no document is active). Dry runs, inspection, cloning to copies, diagnosis, repair plans, design validation, variant studies, restored camera framing and rendering are not gated.
- **No-clobber outputs.** `save_part`, `save_assembly`, `export`, `screenshot` and `make_drawing` refuse an existing output path with `OUTPUT_EXISTS` unless `overwrite=true` is passed. Per-component exports need an empty destination folder.
- **Absolute paths only (`RELATIVE_PATH`).** Output and open paths are expanded (`~`, defined `%NAME%` variables) and must then be absolute. A relative path is refused instead of resolving against the server's working directory.

Only files the server produced are readable as `solidworks-pro://artifact` resources. These checks run before CAD work but are not atomic against other programs writing to the same files at the same time.

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub private vulnerability reporting: open the repository's **Security** tab and choose **Report a vulnerability** (https://github.com/U-C4N/Solidworks-MCP-PRO/security/advisories/new). Do not open a public issue for a security problem.

Include the version (`solidworks-mcp-pro --version`), the SOLIDWORKS version, the tool call or plan that shows the problem, and what changed that should not have.
