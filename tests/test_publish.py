"""What clients pay: lean schemas, small images, one help call and the live profile."""
import asyncio
import base64
from io import BytesIO
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import types
from PIL import Image
import pytest

from solidworks_mcp_pro import __version__, design_validation, publish
from solidworks_mcp_pro.native import catalogue
from solidworks_mcp_pro.native.runtime import INSTRUCTIONS
from solidworks_mcp_pro.profiles import COMPACT_TOOLS, LIVE_TOOLS, PROFILES
from solidworks_mcp_pro.publish import lean_tool, shrink_image
from solidworks_mcp_pro.server import ProApplication


TOOLS_080 = tuple(json.loads((Path(__file__).parent / "data" / "inputs_080.json").read_text(encoding="utf-8")))
COMPACT_080 = (
    "pro_capabilities", "pro_diagnose", "pro_repair", "pro_colorize", "pro_render_job", "pro_operation",
    "pro_operations", "pro_result", "pro_run_plan", "pro_tool_help", "pro_connection_doctor",
    "pro_validate_design", "pro_variant_study", "pro_shot_pack")
TOPICS = ["start", "rights", "errors", "modeling", "live", "rendering", "settings", "studies", "files"]


def picture(width, height, format="PNG"):
    stream = BytesIO()
    Image.linear_gradient("L").resize((width, height)).convert("RGB").save(stream, format)
    return stream.getvalue()


class Backend:
    """The real native catalogue with canned results; no worker and no COM."""
    instructions = INSTRUCTIONS

    def __init__(self):
        self.calls = []
        self.gate = None

    async def list_tools(self):
        return catalogue.list_tools()

    async def call(self, name, arguments):
        self.calls.append((name, arguments))
        if self.gate is not None:
            await self.gate.wait()
        if name == "screenshot":
            Path(arguments["path"]).write_bytes(picture(1920, 1080))
        if name == "list_faces":
            return {"ok": True, "count": 1, "faces": [{"id": "face:1", "area_mm2": 5000.0}]}
        return {"ok": True, "feature": arguments.get("name", name), "volume_mm3": 40000.0,
                "center_of_mass_mm": [1.0, 2.0, 3.0], "native_engine": "x" * 200,
                "dimensions": {"D1": f"D1@{name}"}}

    def guide(self):
        return "native"


async def make_app(tmp_path, monkeypatch, profile="full"):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "locks"))
    app = ProApplication(Backend(), tmp_path / "work", tool_profile=profile)
    await app.initialize()
    return app


@pytest.fixture
def catalog(tmp_path):
    app = ProApplication(Backend(), tmp_path)
    asyncio.run(app.initialize())
    return app


async def wire(app, name, arguments):
    request = types.CallToolRequest(params=types.CallToolRequestParams(name=name, arguments=arguments))
    return (await app.server.request_handlers[types.CallToolRequest](request)).root


async def listed(app):
    return (await app.server.request_handlers[types.ListToolsRequest](types.ListToolsRequest())).root.tools


async def read(app, uri):
    request = types.ReadResourceRequest(params=types.ReadResourceRequestParams(uri=uri))
    return (await app.server.request_handlers[types.ReadResourceRequest](request)).root.contents[0].text


def size(tools):
    return len(json.dumps([t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools],
                          ensure_ascii=False, separators=(",", ":")))


def image_of(result):
    (block,) = [block for block in result.content if isinstance(block, types.ImageContent)]
    return Image.open(BytesIO(base64.b64decode(block.data)))


def text_of(result):
    return json.loads(next(block.text for block in result.content if block.type == "text"))


# Lean schemas

def lean_schema(properties, **rest):
    tool = types.Tool(name="t", inputSchema={"type": "object", "properties": properties, **rest})
    return lean_tool(tool).inputSchema


def test_lean_drops_only_what_the_server_checks_anyway():
    schema = {
        "text": {"type": "string", "minLength": 1, "maxLength": 4096},
        "short": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^a"},
        "maybe": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": None, "description": "Kept."},
        "either": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "ruled": {"type": "array", "items": {}, "description": "Points.",
                  "allOf": [{"type": "array", "items": {"type": "number"}, "minItems": 2}]},
        "both": {"anyOf": [{"type": "number"}, {"type": "null"}], "default": None,
                 "allOf": [{"anyOf": [{"type": "number", "exclusiveMinimum": 0}, {"type": "null"}]}]},
        "additionalProperties": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "choice": {"type": "string", "enum": ["a", "b"], "default": "a"},
    }
    lean = lean_schema(schema, required=["text"], additionalProperties=False)
    assert lean == {"type": "object", "required": ["text"], "properties": {
        "text": {"type": "string"},
        "short": {"type": "string", "minLength": 1, "maxLength": 128, "pattern": "^a"},
        "maybe": {"type": "number", "description": "Kept."},
        "either": {"anyOf": [{"type": "number"}, {"type": "null"}]},
        "ruled": {"type": "array", "items": {"type": "number"}, "minItems": 2, "description": "Points."},
        "both": {"type": "number", "exclusiveMinimum": 0},
        "additionalProperties": {"type": "object", "properties": {}},
        "choice": {"type": "string", "enum": ["a", "b"], "default": "a"},
    }}
    assert "required" not in lean_schema({}, required=[])


def test_lean_never_narrows_a_negated_or_exclusive_branch():
    closed = {"type": "object", "properties": {"a": {"type": "number"}}, "additionalProperties": False}
    opened = {"type": "object", "properties": {"b": {"type": "number"}}, "required": ["b"]}
    lean = lean_schema({"one": {"oneOf": [closed, opened]}, "no": {"not": closed}})
    assert Draft202012Validator(lean).is_valid({"one": {"b": 1}, "no": {"b": 1}})


def test_lean_annotations_keep_their_meaning_and_the_original():
    hints = types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)
    tool = types.Tool(name="t", inputSchema={"type": "object", "additionalProperties": False}, annotations=hints)
    lean = lean_tool(tool)
    assert lean.annotations.model_dump(exclude_none=True) == {"openWorldHint": False}
    assert tool.inputSchema["additionalProperties"] is False and tool.annotations.destructiveHint is True
    everything = types.ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True)
    assert lean_tool(tool.model_copy(update={"annotations": everything})).annotations is None


def test_assertions_are_flat_for_clients_only(catalog):
    lean = lean_tool(catalog.all_tools["pro_validate_design"]).inputSchema["properties"]["assertions"]
    assert len(json.dumps(lean, ensure_ascii=False, separators=(",", ":"))) <= 900
    assert "oneOf" in design_validation.assertion_schema()["items"]
    assert catalog.schemas["pro_validate_design"]["properties"]["assertions"] == design_validation.assertion_schema()
    checks = [{"id": "a", "kind": "dimension", "name": "D1@S@P", "unit": "deg", "expected": 1, "abs_tolerance": 0},
              {"id": "b", "kind": "mass", "unit": "kg", "min": 0, "abs_tolerance": 0},
              {"id": "c", "kind": "volume", "unit": "mm3", "max": 9, "abs_tolerance": 0, "rel_tolerance": 1},
              {"id": "d", "kind": "bbox_size", "axis": "z", "unit": "mm", "min": 1, "max": 2, "abs_tolerance": 0},
              {"id": "e", "kind": "distance", "component_a": "A-1", "component_b": "B-1", "unit": "mm",
               "expected": 2, "abs_tolerance": 0.1}]
    for schema in (design_validation.assertion_schema(), lean):
        Draft202012Validator(schema).validate(checks)


def test_catalogue_sizes_of_080(catalog):
    assert len(TOOLS_080) == 123
    lean = {name: lean_tool(tool) for name, tool in catalog.all_tools.items()}
    assert size([lean[name] for name in TOOLS_080]) <= 120_000
    assert size([lean[name] for name in COMPACT_080]) <= 14_000


def example(schema, everything):
    """A value the schema accepts, for the constructs the published schemas use."""
    if "allOf" in schema:
        merged = {key: value for key, value in schema.items() if key != "allOf"}
        for part in schema["allOf"]:
            if "if" not in part and "not" not in part:
                merged = {**merged, **part}
        return example(merged, everything)
    for key in ("const", "default"):
        if schema.get(key) is not None:
            return schema[key]
    if "enum" in schema:
        return schema["enum"][0]
    if schema.get("type") == "object" and "properties" in schema:
        names = set(schema.get("required", []))
        for branch in schema.get("oneOf", [])[:1]:
            names |= set(branch.get("required", []))
        if everything:
            names |= set(schema["properties"])
        return {name: example(schema["properties"][name], everything) for name in schema["properties"] if name in names}
    for union in ("anyOf", "oneOf"):
        if union in schema:
            return example(schema[union][0], everything)
    kind = schema.get("type")
    if kind == "array":
        return [example(schema.get("items", {}), everything) for _ in range(max(1, schema.get("minItems", 1)))]
    if kind in ("number", "integer"):
        return schema.get("maximum", schema.get("minimum", schema.get("exclusiveMinimum", 0) + 1))
    return {"boolean": True, "string": "a", "null": None, "object": {}}.get(kind, 1)


def nearest_valid(name, schema):
    """An example accepted by the full schema: every field if possible, else the required ones."""
    full = Draft202012Validator(schema)
    special = {
        "pro_repair": {"document_path": "a"}, "pro_validate_design": {"document_path": "a", "assertions": [
            {"id": "a", "kind": "mass", "unit": "kg", "min": 0, "abs_tolerance": 0}]},
        "pro_variant_study": {"document_path": "a", "request_id": "a",
                              "parameters": [{"dimension": "D1@S@P", "unit": "mm", "values": [1, 2]}]},
        "pro_shot_pack": {"document_path": "a", "request_id": "a", "shots": [{"name": "a", "view": "front"}]},
    }
    for value in (example(schema, True), example(schema, False), special.get(name, {})):
        if isinstance(value, dict):
            if "request_id" in value:
                value["request_id"] = "a"
            if full.is_valid(value):
                return value
    raise AssertionError(f"no valid example for {name}")


def test_every_lean_schema_is_valid_and_accepts_what_the_full_one_accepts(catalog):
    for name, tool in catalog.all_tools.items():
        lean = lean_tool(tool).inputSchema
        Draft202012Validator.check_schema(lean)
        assert '"additionalProperties": false' not in json.dumps(lean), name
        Draft202012Validator(lean).validate(nearest_valid(name, catalog.schemas[name]))
        assert set(lean.get("required", [])) == set(catalog.schemas[name].get("required", [])), name
        assert set(lean["properties"]) == set(catalog.schemas[name]["properties"]), name


async def test_wire_is_lean_and_calls_are_checked_against_the_full_schema(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    tools = {tool.name: tool for tool in await listed(app)}
    assert "additionalProperties" not in tools["add_box"].inputSchema
    assert app.schemas["add_box"]["additionalProperties"] is False
    assert next(t for t in app.tools if t.name == "add_box").inputSchema is app.schemas["add_box"]
    refused = await wire(app, "add_box", {"width_mm": 1, "height_mm": 1, "depth_mm": 1, "widht": 2})
    assert refused.isError and refused.structuredContent["code"] == "INVALID_ARGUMENT"
    assert app.backend.calls == []


# Images

@pytest.mark.parametrize("format", ["PNG", "JPEG"])
def test_shrink_keeps_ratio_and_format(format):
    raw = picture(1920, 1080, format)
    small, width, height = shrink_image(raw, 1024)
    assert (width, height) == (1024, 576) and len(small) < len(raw)
    with Image.open(BytesIO(small)) as image:
        assert image.size == (1024, 576) and image.format == format
    assert shrink_image(raw, 1920) == (raw, 1920, 1080)
    assert shrink_image(picture(100, 3000), 300)[1:] == (10, 300)


def test_shrink_handles_palette_and_transparent_pictures():
    for mode in ("P", "1", "LA", "RGBA"):
        stream = BytesIO()
        Image.new("RGBA", (600, 300), (10, 20, 30, 128)).convert(mode).save(stream, "PNG")
        assert shrink_image(stream.getvalue(), 300)[1:] == (300, 150)


@pytest.mark.parametrize("profile", PROFILES)
async def test_capture_is_small_in_the_reply_and_whole_on_disk(tmp_path, monkeypatch, profile):
    app = await make_app(tmp_path, monkeypatch, profile)
    result = await app.call("pro_capture_view", {})
    assert image_of(result).size == (1024, 576)
    data = result.structuredContent
    assert data["image"] == {"width": 1024, "height": 576, "source_width": 1920, "source_height": 1080}
    with Image.open(data["path"]) as kept:
        assert kept.size == (1920, 1080)
    assert image_of(await app.call("pro_capture_view", {"max_px": 256})).size == (256, 144)
    assert (await app.call("pro_capture_view", {"max_px": 255})).isError
    # A stored capture is fetched again at the size this call asks for.
    fetch = {"operation_id": data["operation_id"], "kind": "image"}
    assert image_of(await app.call("pro_result", fetch)).size == (1568, 882)
    assert image_of(await app.call("pro_result", {**fetch, "max_px": 2576})).size == (1920, 1080)
    polled = await app.call("pro_operation", {"operation_id": data["operation_id"], "include_images": True})
    assert image_of(polled).size == (1024, 576)


async def test_wire_result_with_an_image_has_no_structured_content(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    result = await wire(app, "pro_capture_view", {})
    assert result.structuredContent is None and not result.isError
    assert text_of(result)["image"]["source_width"] == 1920
    assert (await wire(app, "pro_operations", {})).structuredContent["ok"]


async def test_inline_images_share_one_budget_after_shrinking(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    keys = []
    for index in range(3):
        path = app.store.root / f"{index}.png"
        path.write_bytes(picture(300, 200))
        keys.append(app.store.register(path, "image/png").rsplit("/", 1)[1])
    raw = len(picture(300, 200))
    monkeypatch.setattr("solidworks_mcp_pro.server.INLINE_IMAGE_BYTES", 2 * raw)
    result = app._result({"ok": True, "image_artifacts": keys})
    assert sum(block.type == "image" for block in result.content) == 2
    assert keys[2] in result.structuredContent["attachment_warnings"][0]


# One help call

async def help_call(app, **arguments):
    return (await app.call("pro_tool_help", arguments)).structuredContent


async def test_help_returns_several_lean_schemas(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, "compact")
    names = ["new_part", "add_box", "add_hole", "save_part", "pro_run_plan"]
    data = await help_call(app, tools=names)
    assert [tool["name"] for tool in data["tools"]] == names
    assert data["tools"][1]["inputSchema"] == lean_tool(app.all_tools["add_box"]).inputSchema
    single = await help_call(app, tool="add_box")
    assert single["tool"] == data["tools"][1] and single["native_plan_step"] is True
    assert (await app.call("pro_tool_help", {"tools": ["add_box"] * 9})).isError
    assert (await help_call(app, tool="add_box", query="hole"))["code"] == "INVALID_ARGUMENT"
    assert (await help_call(app))["groups"] == catalogue.tool_groups()


async def test_help_suggests_close_names(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    for arguments in ({"tool": "add_hol"}, {"tools": ["add_hol"]}):
        data = await help_call(app, **arguments)
        assert data["ok"] is False and data["code"] == "UNKNOWN_TOOL"
        assert data["did_you_mean"][0] == "add_hole" and len(data["did_you_mean"]) <= 3
        assert data["mutation_started"] is False
    mixed = await help_call(app, tools=["add_box", "add_hol"])
    assert mixed["ok"] and [tool["name"] for tool in mixed["tools"]] == ["add_box"]
    assert mixed["unknown"][0]["tool"] == "add_hol" and mixed["unknown"][0]["code"] == "UNKNOWN_TOOL"
    assert (await help_call(app, tool="zzzzqqqq"))["did_you_mean"] == []


async def test_help_finds_tools_by_word(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    for query in ("hole", "Holes", "add hole"):
        rows = (await help_call(app, query=query))["tools"]
        assert rows[0]["tool"] == "add_hole" and len(rows) <= 8
        assert set(rows[0]) == {"tool", "kind", "summary"} and rows[0]["kind"] == "native"
    assert (await help_call(app, query="render"))["tools"][0]["kind"] == "pro"
    assert (await help_call(app, query="qqqq"))["tools"] == []


async def test_guide_is_an_index_and_topics(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    index = await read(app, "solidworks-pro://guide")
    assert len(index) <= 3500 and "<!--" not in index
    assert "PRO" in index and "allow_edit" in index and __version__ in index
    whole = await read(app, "solidworks-pro://guide/all")
    assert list(publish.guide_topics()) == TOPICS
    for topic in TOPICS:
        assert topic in index
        section = await read(app, "solidworks-pro://guide/" + topic)
        assert section and section in whole and "<!--" not in section
        assert (await help_call(app, topic=topic))["text"] == section
    unknown = await help_call(app, topic="welding")
    assert unknown["code"] == "UNKNOWN_TOPIC" and unknown["topics"] == TOPICS
    with pytest.raises(ValueError, match="start"):
        await read(app, "solidworks-pro://guide/welding")
    resources = (await app.server.request_handlers[types.ListResourcesRequest](types.ListResourcesRequest())).root
    uris = [str(resource.uri) for resource in resources.resources]
    assert "solidworks-pro://guide" in uris and "solidworks-pro://guide/all" in uris


# Plan replies

PLATE = [{"tool": "new_part", "arguments": {}},
         {"tool": "add_box", "arguments": {"width_mm": 100, "height_mm": 50, "depth_mm": 8, "name": "Plate"}},
         {"tool": "add_hole", "arguments": {"diameter_mm": 6, "x_mm": 10, "y_mm": 10, "name": "Hole1"}},
         {"tool": "add_hole", "arguments": {"diameter_mm": 6, "x_mm": 90, "y_mm": 40, "name": "Hole2"}},
         {"tool": "add_fillet", "arguments": {"radius_mm": 2}}]


async def test_plan_summary_is_short_and_a_retry_may_change_the_view(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch)
    plan = {"steps": PLATE, "request_id": "plate", "dry_run": False}
    result = await app.call("pro_run_plan", {**plan, "result_view": "summary"})
    assert not result.isError, result.structuredContent
    data = result.structuredContent
    assert [row["tool"] for row in data["step_results"]] == [step["tool"] for step in PLATE]
    assert data["step_results"][1]["feature"] == "Plate" and "steps" not in data
    # The length of the machine's own workspace path is not the reply's fault.
    assert len(result.content[0].text.replace(json.dumps(str(app.store.root))[1:-1], "C:/w")) <= 1000
    full = await app.call("pro_run_plan", plan)
    assert full.structuredContent["replayed"] and full.structuredContent["steps"][1]["result"]["native_engine"]
    assert len(app.backend.calls) == len(PLATE)
    assert "default" not in app.schemas["pro_run_plan"]["properties"]["result_view"]


# Profiles

LIVE_090 = {"pro_context", "pro_build", "pro_edit", "pro_undo", "pro_capture_view", "pro_doctor", "pro_settings",
            "pro_tool_help", "pro_call", "pro_operation", "pro_result"}
COMPACT_090 = {*COMPACT_080, "pro_doctor", "pro_settings", "pro_context", "pro_edit", "pro_undo", "pro_build",
               "pro_capture_view"} - {"pro_connection_doctor"}


@pytest.mark.parametrize("profile, names, limit", [("compact", COMPACT_090, 20000), ("live", LIVE_090, 9000)])
async def test_published_list_equals_its_literal(tmp_path, monkeypatch, profile, names, limit):
    app = await make_app(tmp_path, monkeypatch, profile)
    assert {tool.name for tool in await listed(app)} == names
    assert (await app.call("pro_connection_doctor", {})).structuredContent["tools"]["comparison"] == "match"
    assert names == (COMPACT_TOOLS if profile == "compact" else LIVE_TOOLS)
    assert size(await listed(app)) <= limit


def test_pro_call_is_published_only_in_live(catalog):
    assert "pro_call" in LIVE_TOOLS and "pro_call" not in COMPACT_TOOLS
    assert "pro_call" in catalog.schemas and "pro_call" not in {tool.name for tool in catalog.tools}
    assert catalog.all_tools["pro_call"].annotations.destructiveHint is True


@pytest.mark.parametrize("profile", PROFILES)
def test_instructions_are_short(tmp_path, profile):
    text = ProApplication(Backend(), tmp_path, tool_profile=profile).server.instructions
    assert len(text) <= 2000 and "allow_edit" in text and "pro_tool_help" in text
    if profile == "live":
        for name in ("pro_context", "pro_build", "pro_edit", "pro_undo", "pro_call"):
            assert name in text


@pytest.mark.parametrize("profile", PROFILES)
async def test_pro_call_runs_a_native_tool_whole(tmp_path, monkeypatch, profile):
    app = await make_app(tmp_path, monkeypatch, profile)
    result = await wire(app, "pro_call", {"tool": "list_faces"})
    data = result.structuredContent
    assert not result.isError and data["faces"] == [{"id": "face:1", "area_mm2": 5000.0}]
    assert "details_uri" not in data
    polled = (await app.call("pro_operation", {"operation_id": data["operation_id"]})).structuredContent
    assert polled["faces"] == data["faces"]


def test_the_live_guide_shows_the_bracket_and_the_loop(catalog):
    text = publish.guide_topics()["live"]
    arguments = json.loads(text.split("```json")[1].split("```")[0])
    catalog._validators["pro_build"].validate(arguments)
    assert [step["tool"] for step in arguments["steps"]] == ["add_box", "add_hole", "add_fillet"]
    assert text.index("pro_context reads") < text.index("pro_edit changes") < text.index("pro_undo takes")


async def test_pro_call_checks_the_target_like_a_direct_call(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, "live")
    bad = {"width_mm": -1, "height_mm": 1, "depth_mm": 1}
    direct = (await app.call("add_box", bad)).structuredContent
    called = await app.call("pro_call", {"tool": "add_box", "arguments": bad})
    assert called.isError and called.structuredContent == direct and direct["field"] == "/width_mm"
    extra = await app.call("pro_call", {"tool": "new_part", "arguments": {"nope": 1}})
    assert extra.structuredContent["code"] == "INVALID_ARGUMENT"
    itself = await app.call("pro_call", {"tool": "pro_call", "arguments": {"tool": "new_part"}})
    assert itself.isError and itself.structuredContent["code"] == "PRO_CALL_NESTED"
    unknown = (await app.call("pro_call", {"tool": "add_hol"})).structuredContent
    assert unknown["code"] == "UNKNOWN_TOOL" and unknown["did_you_mean"][0] == "add_hole"
    assert app.backend.calls == []


async def test_pro_call_passes_images_and_running_operations_through(tmp_path, monkeypatch):
    app = await make_app(tmp_path, monkeypatch, "live")
    result = await wire(app, "pro_call", {"tool": "pro_capture_view", "arguments": {"max_px": 512}})
    assert image_of(result).size == (512, 288) and result.structuredContent is None
    plan = await app.call("pro_call", {"tool": "pro_run_plan", "arguments": {
        "steps": PLATE, "request_id": "p", "dry_run": False}})
    assert plan.structuredContent["step_results"] and "steps" not in plan.structuredContent
