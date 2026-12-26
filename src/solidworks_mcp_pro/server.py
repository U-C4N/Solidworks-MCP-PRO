"""Standards-based stdio MCP server: pinned CAD tools plus PRO workflows."""
from __future__ import annotations

import argparse
import asyncio
import base64
from collections import OrderedDict
import hashlib
from importlib import metadata, resources
import json
from pathlib import Path
import platform
import sys
from typing import Callable

from jsonschema import Draft202012Validator, ValidationError
from mcp import types
from mcp.server import Server
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.server.stdio import stdio_server

from . import __version__, tool_registry
from .backend import NativeBackend
from .envelope import normalize_failure
from .native.catalogue import READ_ONLY
from .operations import OperationRegistry
from .profiles import PROFILES, published
from .storage import ArtifactStore, CadLease, default_workspace
from .tool_registry import REGISTRY
from .visualization import build_viewer, render_svg
from .workflow import WorkflowEngine
from .validation import augment_schema, normalize_args
# Importing these modules declares the PRO tools.
from . import tools_assembly, tools_core, tools_visualize, tools_workflows  # noqa: F401


# PRO tools that never wait on the execution lock; every other tool (native
# calls and the remaining PRO tools) fails fast while the STA worker is stalled.
LOCK_FREE = frozenset(spec.name for spec in REGISTRY.values() if spec.lock_free is True)
REQUEST_KEY_LIMIT = 4096
LOCK_SLICE_SECONDS = 1.0


def pro_tools() -> list[types.Tool]:
    return tool_registry.tools()


class ProApplication:
    def __init__(self, backend, workspace: Path, *, tool_profile: str = "full"):
        if tool_profile not in PROFILES:
            raise ValueError("tool_profile must be " + " or ".join(PROFILES))
        self.tool_profile = tool_profile
        self.backend = backend
        self.store = ArtifactStore(workspace)
        self.registry = OperationRegistry(journal_path=self.store.root / "operations.jsonl")
        self.tools: list[types.Tool] = []
        self.schemas: dict[str, dict] = {}
        self._validators: dict[str, Draft202012Validator] = {}
        self._native_tool_count = 0
        self._pro_tool_count = 0
        self.engine = None
        # request key -> sha256 of its canonical payload, oldest first.
        self.request_payloads: OrderedDict[str, str] = OrderedDict()
        self.summary_operations: set[str] = set()
        self.detail_artifacts: dict[str, tuple[str, str]] = {}
        self.operation_stages: dict[str, dict] = {}
        self.all_tools: dict[str, types.Tool] = {}
        self.server = Server("solidworks-mcp-pro", version=__version__, instructions=(
            "SolidWorks MCP PRO uses its own independent native SOLIDWORKS engine. "
            "Read solidworks-pro://guide. All native geometry uses mm/degrees. "
            "Use pro_render_job for a diagnosed preview-and-final workflow. "
            "Use pro_connection_doctor to identify this server; pro_validate_design for explicit acceptance checks, "
            "pro_variant_study for isolated saved-part alternatives and pro_shot_pack for multi-format native renders. "
            "Poll pro_operation with wait_seconds=20; fetch one final image through pro_result. "
            "pro_repair plans first; apply only after a separate user instruction. "
            "pro_tool_help exposes exact schemas for native steps in pro_run_plan; call it without tool for the grouped catalogue. "
            "PRO edit tools change only documents this server opened; pass allow_edit=true to adopt the active "
            "document when its path equals document_path. "
            "Failures carry code, message, hint, retryable and mutation_started; on NATIVE_WORKER_STALLED wait, "
            "close any SOLIDWORKS dialog, then retry. "
            "A running operation must be polled, never retried.\n"
            + backend.instructions))

    async def initialize(self):
        native = await self.backend.list_tools()
        native_schemas = {tool.name: {**tool.inputSchema, "additionalProperties": False} for tool in native}
        for tool in native:
            # Unknown top-level kwargs are usually modelling typos, not intent.
            tool.inputSchema = augment_schema(tool.name, native_schemas[tool.name])
            tool.annotations = types.ToolAnnotations(readOnlyHint=tool.name in READ_ONLY,
                destructiveHint=tool.name not in READ_ONLY, idempotentHint=tool.name in READ_ONLY,
                openWorldHint=False)
        extensions = pro_tools()
        self._native_tool_count, self._pro_tool_count = len(native), len(extensions)
        self.all_tools = {t.name: t for t in native + extensions}
        self.tools = [t for t in self.all_tools.values() if published(t.name, self.tool_profile)]
        self.schemas = {name: t.inputSchema for name, t in self.all_tools.items()}
        for name, schema in self.schemas.items():
            # Check the immutable schemas once, then retain validators. The SDK
            # convenience validator otherwise repeats metaschema validation on
            # every wire call before our own mandatory input validation.
            Draft202012Validator.check_schema(schema)
            self._validators[name] = Draft202012Validator(schema)
        # Engine applies the same augmentation itself; supplying raw contracts
        # avoids adding identical allOf constraints to every plan step twice.
        self.engine = WorkflowEngine(native_schemas, self.backend.call,
                                     self.store.root / "audit.jsonl", execution_scope=CadLease)

        @self.server.list_tools()
        async def list_tools():
            return self.tools

        @self.server.call_tool(validate_input=False)
        async def call_tool(name, arguments):
            return await self.call(name, arguments)

        @self.server.list_resources()
        async def list_resources():
            return [types.Resource(uri="solidworks-pro://guide", name="PRO guide", mimeType="text/markdown"),
                    types.Resource(uri="solidworks://guide", name="Native CAD guide", mimeType="text/markdown")] + [
                types.Resource(uri="solidworks-pro://artifact/" + key, name=key, mimeType=mime)
                for key, (_, mime) in list(self.store.items.items())]

        @self.server.read_resource()
        async def read_resource(uri):
            address = str(uri)
            if address == "solidworks-pro://guide":
                return [ReadResourceContents(resources.files("solidworks_mcp_pro").joinpath("guide.md").read_text(encoding="utf-8"), "text/markdown")]
            if address == "solidworks://guide":
                return [ReadResourceContents(self.backend.guide(), "text/markdown")]
            prefix = "solidworks-pro://artifact/"
            if not address.startswith(prefix):
                raise ValueError("Unknown resource")
            data, mime = self.store.read(address[len(prefix):])
            return [ReadResourceContents(data.decode("utf-8-sig" if mime == "text/csv" else "utf-8")
                if mime in ("text/html", "image/svg+xml", "application/json", "text/csv") else data, mime)]

        @self.server.list_prompts()
        async def list_prompts():
            return [types.Prompt(name="design-and-render", description="Verified CAD to Visualize rendering workflow",
                                 arguments=[types.PromptArgument(name="design", required=True)])]

        @self.server.get_prompt()
        async def get_prompt(name, arguments):
            if name != "design-and-render":
                raise ValueError("Unknown prompt")
            design = (arguments or {}).get("design", "")
            return types.GetPromptResult(messages=[types.PromptMessage(role="user", content=types.TextContent(type="text", text=(
                f"Design brief: {design}\nRead both CAD guides; plan features and units, dry-run the plan, then build "
                "in a new document. Verify dimensions and expected volume, inspect a screenshot, save native CAD. "
                "Check Visualize availability. Render with pro_visualize_render; poll the operation and show "
                "the actual output image. Report any unsupported operation or missing license accurately.")))])

    def _worker_health(self) -> dict | None:
        probe = getattr(self.backend, "worker_health", None)
        if not callable(probe):
            return None
        try:
            health = probe()
        except Exception:
            return None
        return health if isinstance(health, dict) else None

    def _stalled(self) -> dict | None:
        """A NATIVE_WORKER_STALLED failure while the STA worker is stalled, else None."""
        health = self._worker_health()
        if health is None or health.get("state") != "stalled":
            return None
        return {"ok": False, "code": "NATIVE_WORKER_STALLED",
                "error": "The SOLIDWORKS worker is stalled on an earlier call; no new CAD work was started.",
                "worker": health, "retryable": True, "mutation_started": False}

    async def _locked(self, factory: Callable):
        # Wait in slices so a worker that stalls while we queue stops the wait.
        # One acquire task keeps this caller's place in the lock's FIFO queue.
        lock = self.engine.execution_lock
        stalled = self._stalled()
        if stalled is not None:
            return stalled
        acquire = asyncio.ensure_future(lock.acquire())
        acquired = False
        try:
            while True:
                done, _ = await asyncio.wait({acquire}, timeout=LOCK_SLICE_SECONDS)
                if done:
                    acquired = acquire.result()
                    break
                stalled = self._stalled()
                if stalled is not None:
                    return stalled
        finally:
            if not acquired:
                if not acquire.done():
                    # A cancelled Lock.acquire never leaves the lock held.
                    acquire.cancel()
                elif not acquire.cancelled() and acquire.exception() is None:
                    lock.release()
        try:
            with CadLease():
                return await factory()
        finally:
            lock.release()

    def _key(self, namespace: str, request_id: str, arguments: dict) -> str:
        key = namespace + ":" + request_id
        payload = json.dumps(arguments, sort_keys=True, allow_nan=False)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        previous = self.request_payloads.get(key)
        if previous is not None and previous != digest:
            if self.registry.holds_key(key):
                raise ValueError("OPERATION_KEY_CONFLICT: request_id was already used with different arguments")
            # The earlier call never claimed the key (refused before any change,
            # or never started), so the corrected arguments take it over.
            del self.request_payloads[key]
            previous = None
        if previous is None:
            self.request_payloads[key] = digest
            # Bounded FIFO; the registry journal still protects evicted keys.
            while len(self.request_payloads) > REQUEST_KEY_LIMIT:
                self.request_payloads.popitem(last=False)
        return key

    async def call(self, name: str, arguments: dict) -> types.CallToolResult:
        try:
            if name not in self.schemas:
                raise ValueError("Unknown tool: " + name)
            # This is the single input-validation boundary for both MCP wire
            # requests and in-process callers. Never bypass normalization or
            # instance validation: only schema compilation is cached.
            arguments = normalize_args(name, arguments)
            self._validators[name].validate(arguments)
            data = normalize_failure(await self._dispatch(name, arguments))
            spec = REGISTRY.get(name)
            workflow = spec is not None and spec.workflow
            operation_id = data.get("operation_id")
            if operation_id and (workflow or self.tool_profile == "compact"):
                self.summary_operations.add(operation_id)
                retained = {item["operation_id"] for item in self.registry.list_recent()}
                self.summary_operations.intersection_update(retained)
                self.detail_artifacts = {key: value for key, value in self.detail_artifacts.items() if key in retained}
                self.operation_stages = {key: value for key, value in self.operation_stages.items() if key in retained}
            summary = (self.tool_profile == "compact" or workflow
                       or (name == "pro_operation" and operation_id in self.summary_operations))
            if spec is not None and spec.raw:
                summary = False
            if "result_view" in arguments:
                summary = arguments["result_view"] == "summary"
            include_images = arguments.get("include_images", not summary)
            if workflow or (name == "pro_operation" and operation_id in self.summary_operations):
                include_images = arguments.get("include_images", False)
            if name == "pro_result":
                include_images = arguments.get("kind", "details") == "image"
            if summary:
                requested_images = data.get("image_artifacts", []) if include_images else []
                data = self._summary(data, name)
                if requested_images:
                    data["image_artifacts"] = requested_images
            return self._result(data, include_images=include_images)
        except Exception as exc:
            message = exc.message if isinstance(exc, ValidationError) else str(exc)
            failure = {"ok": False, "error": message[:1200], "error_type": type(exc).__name__,
                       "code": getattr(exc, "code", "INVALID_ARGUMENT" if isinstance(exc, ValidationError) else "TOOL_ERROR")}
            if isinstance(exc, ValidationError):
                failure["field"] = "".join("/" + str(part).replace("~", "~0").replace("/", "~1")
                                           for part in exc.absolute_path)
            return self._result(normalize_failure(failure))

    def _summary(self, data: dict, name: str) -> dict:
        from .results import summarize
        details = None
        identity = data.get("operation_id")
        workflow = name in REGISTRY and REGISTRY[name].workflow
        # Listings and dry runs leave no evidence file: repeating them is free.
        if (identity or workflow) and "running" not in (data.get("operation_status"), data.get("status")):
            published = self.detail_artifacts.get(identity)
            if published is not None and published[0].rsplit("/", 1)[1] in self.store.items:
                details = published
            else:
                try:
                    if published is not None:
                        # The bounded index dropped it; the file is still there.
                        path = Path(published[1])
                    else:
                        path = self.store.allocate("-details.json")
                        path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding="utf-8")
                    details = (self.store.register(path, "application/json"), str(path))
                    if identity:
                        self.detail_artifacts[identity] = details
                except (OSError, ValueError, TypeError) as exc:
                    data = {**data, "evidence_warnings": [*data.get("evidence_warnings", []),
                        "Detailed evidence could not be published; use pro_result with this operation_id. " + str(exc)[:500]]}
        return summarize(data, details=details)

    def _result(self, data: dict, *, include_images: bool = True) -> types.CallToolResult:
        data = dict(data)
        images = []
        warnings = []
        remaining_bytes = 10 * 1024 * 1024
        # Only artifacts registered by this process can become inline image data.
        for key in data.get("image_artifacts", []) if include_images else []:
            try:
                registered = self.store.items.get(key)
                if registered is not None and registered[0].stat().st_size > remaining_bytes:
                    warnings.append(f"{key}: exceeds the 10 MiB inline image budget; use the local output file.")
                    continue
                raw, mime = self.store.read(key)
                if mime in ("image/png", "image/jpeg"):
                    if len(raw) > remaining_bytes:
                        warnings.append(f"{key}: exceeds the 10 MiB inline image budget; use the local output file.")
                        continue
                    remaining_bytes -= len(raw)
                    images.append(types.ImageContent(type="image", data=base64.b64encode(raw).decode("ascii"), mimeType=mime))
            except (OSError, ValueError, TypeError) as exc:
                warnings.append(f"{key}: image attachment unavailable: {exc}")
        if warnings:
            data["attachment_warnings"] = list(data.get("attachment_warnings", [])) + warnings
        content = [types.TextContent(type="text", text=json.dumps(data, ensure_ascii=False, allow_nan=False,
                                                                 separators=(",", ":"))), *images]
        return types.CallToolResult(content=content, structuredContent=data,
                                    isError=data.get("ok") is False or data.get("isError") is True)

    async def _dispatch(self, name: str, args: dict) -> dict:
        spec = REGISTRY.get(name)
        # Fail fast before an operation (and its request key) is recorded, so
        # a retry after the stall clears can reuse the same request_id.
        if spec is None or not spec.skips_lock(args):
            stalled = self._stalled()
            if stalled is not None:
                return stalled
        if spec is not None:
            return await spec.handler(self, args)
        return await self.registry.run(name, lambda: self._locked(lambda: self.backend.call(name, args)))

    def _render_artifacts(self, result):
        # Bridge reports only verified images. Normalize after its file validation.
        if result.get("ok") is False:
            return result
        keys = []
        for item in result.get("images", []):
            path = Path(item["path"] if isinstance(item, dict) else item)
            # ArtifactStore assigns unique keys even for repeated render.png names.
            mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
            uri = self.store.register(path, mime)
            keys.append(uri.rsplit("/", 1)[1])
        result["image_artifacts"] = keys
        return result

    def _job_artifacts(self, result):
        """Publish already verified preview evidence even if the final failed."""
        keys = []
        for field, target in (("preview_images", "preview_artifacts"), ("images", "final_artifacts")):
            result[target] = []
            for item in result.get(field, []):
                try:
                    path = Path(item["path"])
                    uri = self.store.register(path, "image/png")
                    result[target].append(uri.rsplit("/", 1)[1])
                except (OSError, ValueError, TypeError) as exc:
                    result.setdefault("artifact_warnings", []).append(
                        f"Verified image could not be published; its local path remains in full results: {str(exc)[:500]}")
            keys.extend(result[target])
        result["image_artifacts"] = keys
        return result

    def _report_artifacts(self, result):
        """Publish only existing workflow reports inside the owned workspace."""
        for source, destination, mime in (("csv_path", "csv_uri", "text/csv"),
                                          ("manifest_path", "manifest_uri", "application/json")):
            path = result.get(source)
            if not path and source == "manifest_path" and isinstance(result.get("manifest"), dict):
                path = result["manifest"].get("path")
            if path:
                try:
                    result[destination] = self.store.register(Path(path), mime)
                except (OSError, ValueError, TypeError) as exc:
                    result.setdefault("artifact_warnings", []).append(
                        f"Report remains available by local path; publication failed: {str(exc)[:500]}")
        return result

    def _preview(self, path: Path, format: str, title: str) -> dict:
        output = self.store.allocate(".html" if format == "html" else ".svg")
        result = (build_viewer if format == "html" else render_svg)(path, output, title=title)
        uri = self.store.register(output, "text/html" if format == "html" else "image/svg+xml")
        return {"ok": True, **result, "resource_uri": uri}


async def _drain_for_shutdown(app: ProApplication) -> None:
    """Wait for running work, but not for a worker that is stuck in SOLIDWORKS."""
    while not await app.registry.drain(timeout=2):
        if app._stalled() is None:
            continue
        left = ", ".join(f"{item['name']} ({item['operation_id']})"
                         for item in app.registry.list_recent() if item["status"] == "running")
        print(f"solidworks-mcp-pro: the SOLIDWORKS worker is stalled; left unfinished: {left}",
              file=sys.stderr, flush=True)
        return


async def serve(workspace: Path, *, tool_profile: str = "full"):
    backend = NativeBackend()
    app = ProApplication(backend, workspace, tool_profile=tool_profile)
    try:
        await app.initialize()
        async with stdio_server() as (read, write):
            await app.server.run(read, write, app.server.create_initialization_options())
    finally:
        await _drain_for_shutdown(app)
        backend.close()


def doctor() -> dict:
    versions = {}
    for package in ("solidworks-mcp-pro", "solidworks-mcp", "mcp", "pywin32", "comtypes", "Pillow"):
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    return {"python": platform.python_version(), "platform": platform.platform(), "packages": versions,
        "workspace": str(default_workspace()), "note": "Dependency check only; use get_status and pro_visualize_status for live availability."}


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description="SolidWorks MCP PRO — Codex/Claude stdio server")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--doctor", action="store_true", help="print dependency report and exit without CAD")
    parser.add_argument("--selftest", action="store_true",
                        help="check this installation and exit 0/1; never launches SOLIDWORKS")
    parser.add_argument("--offline", action="store_true",
                        help="with --selftest: do not attach to a running SOLIDWORKS")
    parser.add_argument("--connection-doctor", action="store_true", help="print local identity/profile report without CAD; use pro_connection_doctor for the live catalogue")
    parser.add_argument("--workspace", type=Path, default=default_workspace())
    parser.add_argument("--tool-profile", choices=PROFILES, default="full",
                        help="compact exposes workflows and on-demand tool help; full preserves all tools")
    args = parser.parse_args(argv)
    if args.offline and not args.selftest:
        parser.error("--offline is only valid with --selftest")
    if args.selftest:
        from . import selftest
        raise SystemExit(selftest.selftest_main(["--offline"] if args.offline else []))
    if args.doctor:
        print(json.dumps(doctor(), indent=2))
    elif args.connection_doctor:
        from .connection_doctor import main as connection_doctor_main
        raise SystemExit(connection_doctor_main(["--tool-profile", args.tool_profile]))
    else:
        asyncio.run(serve(args.workspace, tool_profile=args.tool_profile))


if __name__ == "__main__":
    main()
