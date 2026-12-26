"""The published tools stay compatible: 35 frozen PRO contracts and every 0.8.0 input.

Regenerate only for a deliberate contract change:
    python tests/test_published_tools.py --write golden
    python tests/test_published_tools.py --write inputs
"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile

from solidworks_mcp_pro.native import catalogue
from solidworks_mcp_pro.server import ProApplication


DATA = Path(__file__).parent / "data"
GOLDEN = DATA / "pro_tools_golden.json"
INPUTS = DATA / "inputs_080.json"


class CatalogueBackend:
    """The real native catalogue without a worker or COM."""
    instructions = "Catalogue only. No COM."

    async def list_tools(self):
        return catalogue.list_tools()

    async def call(self, name, arguments):
        raise AssertionError("The contract tests never call CAD")


def published(workspace) -> ProApplication:
    app = ProApplication(CatalogueBackend(), Path(workspace))
    asyncio.run(app.initialize())
    return app


def pro_digests(app) -> list[dict]:
    rows = []
    for tool in app.tools:
        if not tool.name.startswith("pro_"):
            continue
        data = tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        contract = {key: data.get(key) for key in ("description", "inputSchema", "annotations")}
        text = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        rows.append({"name": tool.name, "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    return rows


def tool_inputs(app) -> dict:
    result = {}
    for name, schema in app.schemas.items():
        required = set(schema.get("required", []))
        result[name] = {field: {"required": field in required,
                                **{key: spec[key] for key in ("default", "enum") if key in spec}}
                        for field, spec in schema.get("properties", {}).items()}
    return result


def input_problems(old: dict, new: dict) -> list[str]:
    problems = []
    for tool, fields in old.items():
        if tool not in new:
            problems.append(f"{tool}: no longer callable")
            continue
        current = new[tool]
        for field, before in fields.items():
            if field not in current:
                problems.append(f"{tool}.{field}: removed")
                continue
            after = current[field]
            if ("default" in before) != ("default" in after) or (
                    json.dumps(before.get("default")) != json.dumps(after.get("default"))):
                problems.append(f"{tool}.{field}: default changed")
            if after["required"] and not before["required"]:
                problems.append(f"{tool}.{field}: optional input became required")
            # No enum at all accepts every old value.
            if "enum" in after:
                lost = [value for value in before.get("enum", []) if value not in after["enum"]]
                if lost:
                    problems.append(f"{tool}.{field}: enum lost {lost}")
        problems += [f"{tool}.{field}: new input is required" for field, spec in current.items()
                     if field not in fields and spec["required"]]
    return problems


def test_pro_tools_match_the_golden_contracts(tmp_path):
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert len(golden) == 35
    names = [row["name"] for row in golden]
    current = [row for row in pro_digests(published(tmp_path)) if row["name"] in names]
    assert [row["name"] for row in current] == names
    digests = {row["name"]: row["sha256"] for row in current}
    assert [row["name"] for row in golden if digests[row["name"]] != row["sha256"]] == []


def test_every_080_input_is_still_accepted(tmp_path):
    old = json.loads(INPUTS.read_text(encoding="utf-8"))
    assert len(old) == 123
    assert input_problems(old, tool_inputs(published(tmp_path))) == []


def test_input_check_names_each_incompatible_change():
    old = {"gone": {}, "t": {"a": {"required": False, "default": 1}, "b": {"required": False, "enum": ["x", "y"]},
                             "c": {"required": True}}}
    new = {"t": {"a": {"required": True, "default": 2}, "b": {"required": False, "enum": ["x"]},
                 "d": {"required": True}}, "added": {"z": {"required": True}}}
    assert input_problems(old, new) == [
        "gone: no longer callable", "t.a: default changed", "t.a: optional input became required",
        "t.b: enum lost ['y']", "t.c: removed", "t.d: new input is required"]
    assert input_problems(old, old) == []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", choices=("golden", "inputs"), required=True)
    target = parser.parse_args(argv).write
    with tempfile.TemporaryDirectory() as workspace:
        app = published(workspace)
        path, value = (GOLDEN, pro_digests(app)) if target == "golden" else (INPUTS, tool_inputs(app))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=1, ensure_ascii=True) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
