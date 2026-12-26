"""Live acceptance of 0.9.0 against a SOLIDWORKS session that is already open.

--list prints the cases and imports no COM code. --confirm-live runs them: every
document is created in a new temporary folder and closed again, documents that
were open before are never edited or closed, and changed settings are restored.
SOLIDWORKS is never started. The receipt is a JSON file.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time


PLATE = {"width_mm": 40, "height_mm": 30, "depth_mm": 10, "name": "Plate"}
PLATE_MM3 = 12000.0
BRACKET = [
    {"id": "plate", "tool": "add_box", "arguments": {"width_mm": 80, "height_mm": 60, "depth_mm": 8, "name": "Plate"}},
    {"id": "holes", "tool": "add_hole", "arguments": {
        "diameter_mm": 6, "points_mm": [[10, 10], [70, 10], [10, 50], [70, 50]], "name": "Holes"}},
    {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 4, "edges": "z", "name": "Fillet"}},
]
BRACKET_MM3 = 80 * 60 * 8 - 4 * math.pi * 9 * 8 - (4 - math.pi) * 16 * 8
CASES = {}


def case(function):
    """Register a case under its function name; its docstring is the line of --list."""
    CASES[function.__name__] = function
    return function


def check(condition, message):
    # Not an assert statement, which python -O would remove.
    if not condition:
        raise AssertionError(message)


def close_to(actual, expected, what, tolerance=1e-4):
    check(actual is not None and math.isclose(actual, expected, rel_tol=tolerance, abs_tol=1e-6),
          f"{what}: expected {expected}, measured {actual}")


def digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Live:
    """Tool calls of one run, and the few native reads that no tool offers."""

    def __init__(self, app, backend, folder):
        self.app, self.backend, self.folder = app, backend, folder

    @property
    def session(self):
        return self.backend.runtime._session

    async def call(self, name, arguments=None, *, refused=None, **values):
        """The answer of a tool; refused names the only code that is accepted instead of success."""
        response = await self.app.call(name, {**(arguments or {}), **values})
        data = self.payload(response)
        while data.get("operation_status") == "running":
            response = await self.app.call("pro_operation", {"operation_id": data["operation_id"], "wait_seconds": 20,
                                                             "result_view": "full", "include_images": False})
            data = self.payload(response)
        if refused is not None:
            check(data.get("ok") is False and data.get("code") == refused,
                  f"{name}: expected {refused}, got {data.get('code')}")
        elif data.get("ok") is False:
            raise RuntimeError(f"{name}: {data.get('code')}: {data.get('message') or data.get('error')}")
        return data

    @staticmethod
    def payload(response) -> dict:
        # A result that carries an image has only its JSON text.
        if response.structuredContent is not None:
            return response.structuredContent
        return json.loads(next(block.text for block in response.content if block.type == "text"))

    async def native(self, function):
        """Run function(session) on the CAD worker, under the same locks as a tool."""
        async def run():
            return {"value": await self.backend._workflow_native(lambda: function(self.session))}
        result = await self.app._locked(run)
        if "value" not in result:
            raise RuntimeError(f"native read refused: {result.get('code')}")
        return result["value"]

    async def plate(self, file=None):
        """A new part with the plate, saved in the run's folder when file names it."""
        await self.call("new_part")
        await self.call("add_box", PLATE)
        if file is None:
            return None
        path = self.folder / file
        await self.call("save_part", path=str(path))
        return path

    async def volume(self) -> float:
        return (await self.call("get_mass_properties"))["mass_properties"]["volume_mm3"]

    async def bounds(self) -> tuple[list, list]:
        box = (await self.call("get_bounding_box"))["bounding_box"]
        return list(box["min"]), list(box["max"])

    async def close_owned(self) -> list[str]:
        """Close every document this run made or opened; the session records exactly those."""
        def close(session):
            errors = []
            for record in reversed(list(session._documents_rights)):
                try:
                    session.close_document(record["model"], allow_referenced_hidden=True)
                except Exception as exc:
                    errors.append(f"{type(exc).__name__}: {str(exc)[:300]}")
            return errors
        return await self.native(close)


@case
async def empty_undo_recording(live):
    """What SOLIDWORKS answers when an undo recording holds no change"""
    await live.plate()

    def record(session):
        from solidworks_mcp_pro.native import binding
        extension = binding.wrap(session._require_model().Extension, "IModelDocExtension")
        extension.StartRecordingUndoObject()
        return bool(extension.FinishRecordingUndoObject2("PRO live check", False))
    finished = await live.native(record)
    close_to(await live.volume(), PLATE_MM3, "volume")
    # An observation: pro_undo does not depend on the answer.
    return {"finish_returned": finished}


async def _chamfer(live, distance, angle):
    await live.plate()
    edges = (await live.call("list_edges", face="+z"))["edges"]
    edge = next(row for row in edges if row["type"] == "line" and math.isclose(row["length_mm"], 40, abs_tol=1e-6))
    reply = await live.call("add_chamfer", distance_mm=distance, angle_deg=angle, edges=edge["id"], from_face="+z")
    faces = (await live.call("list_faces"))["faces"]
    top = max(row["area_mm2"] for row in faces if row.get("normal") and row["normal"][2] > 0.999)
    removed = 0.5 * distance * distance * math.tan(math.radians(angle)) * 40
    observed = {"volume_mm3": await live.volume(), "expected_mm3": PLATE_MM3 - removed, "top_area_mm2": top,
                "expected_top_mm2": 1200 - distance * 40, "direction_verified": reply.get("direction_verified")}
    close_to(observed["volume_mm3"], observed["expected_mm3"], "volume")
    close_to(top, observed["expected_top_mm2"], "top face area")
    return observed


@case
async def chamfer_one_edge(live):
    """A chamfer with from_face cuts only the chosen edge"""
    return await _chamfer(live, 1, 45)


@case
async def chamfer_30_degrees(live):
    """The distance of a 30 degree chamfer lies on from_face"""
    return await _chamfer(live, 2, 30)


@case
async def sweep_start(live):
    """A swept profile sits on a path that starts away from the origin"""
    await live.call("new_part")
    await live.call("add_swept_profile", profile_mm=[[-2, -2], [2, -2], [2, 2], [-2, 2]],
                    path_mm=[[10, 20, 0], [50, 20, 0]])
    low, high = await live.bounds()
    for actual, expected in zip(low + high, [10, 18, -2, 50, 22, 2]):
        check(abs(actual - expected) < 1e-3, f"bounds: {low} to {high}")
    close_to(await live.volume(), 640, "volume")
    return {"min_mm": low, "max_mm": high}


@case
async def delete_with_absorbed(live):
    """Deleting a feature names its sketch and removes both"""
    await live.plate()
    before = {row["name"] for row in (await live.call("list_features"))["features"]}
    await live.call("add_hole", diameter_mm=6, x_mm=20, y_mm=15, name="Hole")
    preview = await live.call("delete_feature", name="Hole", dry_run=True)
    check(preview.get("absorbed"), "the preview names no absorbed sketch")
    await live.call("delete_feature", name="Hole")
    after = {row["name"] for row in (await live.call("list_features"))["features"]}
    check(after == before, f"left over: {sorted(after - before)}; missing: {sorted(before - after)}")
    close_to(await live.volume(), PLATE_MM3, "volume")
    return {"absorbed": preview["absorbed"]}


@case
async def four_hole_cut(live):
    """Four holes come from one feature"""
    await live.plate()
    before = len((await live.call("list_features", user_only=True))["features"])
    await live.call("add_hole", diameter_mm=4, points_mm=[[8, 8], [32, 8], [8, 22], [32, 22]], name="Holes")
    after = (await live.call("list_features", user_only=True))["features"]
    volume = await live.volume()
    close_to(volume, PLATE_MM3 - 4 * math.pi * 4 * 10, "volume")
    return {"volume_mm3": volume, "added_rows": len(after) - before}


@case
async def cut_revolve(live):
    """A revolved cut removes the volume of the groove"""
    await live.call("new_part")
    await live.call("add_cylinder", diameter_mm=40, height_mm=30)
    before = await live.volume()
    await live.call("cut_revolve", profile_mm=[[18, 10], [22, 10], [22, 14], [18, 14]], name="Groove")
    removed = before - await live.volume()
    close_to(removed, math.pi * (20 ** 2 - 18 ** 2) * 4, "removed volume")
    return {"removed_mm3": removed}


@case
async def save_copy_keeps_path(live):
    """Saving a protected document elsewhere writes a copy and keeps its path"""
    original, copy = await live.plate("original.sldprt"), live.folder / "copy.sldprt"
    await live.call("close_part")
    before = digest(original)
    await live.call("open_part", path=str(original))
    reply = await live.call("save_part", path=str(copy))
    shown = (await live.call("pro_context", include=["document"]))["document"]["path"]
    check(reply["saved_as_copy"] is True and copy.is_file(), "no copy was written")
    check(os.path.samefile(shown, original), "the open document points to another file")
    await live.call("close_part")  # SOLIDWORKS may lock the file of an open document.
    check(digest(original) == before, "the original file changed")
    return {"saved_as_copy": True}


@case
async def close_refuses_unsaved(live):
    """close_part refuses to drop changes in a document it did not create"""
    path = await live.plate("unsaved.sldprt")
    await live.call("close_part")
    before = digest(path)
    await live.call("open_part", path=str(path), allow_edit=True)
    rows = (await live.call("pro_context", include=["dimensions"]))["dimensions"]
    depth = next(row["name"] for row in rows if row["driving"] and math.isclose(row["value"], 10, abs_tol=1e-6))
    await live.call("pro_edit", {"set": {depth: 12}})
    refusal = await live.call("close_part", refused="UNSAVED_CHANGES_PRESENT")
    check(refusal["mutation_started"] is False, "the refusal does not say that nothing changed")
    close_to(await live.volume(), 14400, "volume after the refusal")
    await live.call("close_part", discard_changes=True)
    check(digest(path) == before, "the file changed")
    return {"code": refusal["code"]}


@case
async def custom_property(live):
    """A property with Turkish letters is written, read and deleted"""
    await live.plate()
    text = "G\u00f6vde \u015fas\u0131 \u0130\u011f"
    await live.call("custom_properties", action="set", properties={"PRO_Test": text})
    rows = (await live.call("custom_properties"))["properties"]
    check(any(row["name"] == "PRO_Test" and row["value"] == text for row in rows), f"read back: {rows}")
    await live.call("custom_properties", action="delete", names=["PRO_Test"])
    rows = (await live.call("custom_properties"))["properties"]
    check(all(row["name"] != "PRO_Test" for row in rows), "the property is still there")
    return {"value": text}


@case
async def configuration(live):
    """A dimension differs between two configurations"""
    await live.plate()
    first = (await live.call("configurations"))["active"]
    rows = (await live.call("pro_context", include=["dimensions"]))["dimensions"]
    depth = next(row["name"] for row in rows if row["driving"] and math.isclose(row["value"], 10, abs_tol=1e-6))
    await live.call("configurations", action="add", name="Long")
    check((await live.call("configurations"))["active"] == first, "add activated the new configuration")
    await live.call("configurations", action="set_dimension", dimension_name=depth, value_mm=20, scope="named",
                    configurations=["Long"])
    close_to(await live.volume(), PLATE_MM3, "volume of the first configuration")
    await live.call("configurations", action="activate", name="Long")
    close_to(await live.volume(), 2 * PLATE_MM3, "volume of Long")
    await live.call("configurations", action="delete", name="Long", refused="CONFIGURATION_ACTIVE")
    await live.call("configurations", action="activate", name=first)
    await live.call("configurations", action="delete", name="Long")
    return {"count": (await live.call("configurations"))["count"]}


async def _restore_setting(live, reply, **options):
    """Undo one pro_settings change; force because nothing else may stay behind."""
    if reply.get("backup_id"):
        await live.call("pro_settings", action="restore", backup_id=reply["backup_id"], dry_run=False, force=True,
                        **options)


@case
async def unit_system_and_length_unit(live):
    """Units of a new document change and come back"""
    path = str(await live.plate("units.sldprt"))
    keys = ["unit_system", "length_unit"]

    async def read():
        return (await live.call("pro_settings", action="get", scope="document", document_path=path,
                                keys=keys))["values"]

    async def change(**values):
        return await live.call("pro_settings", action="set", scope="document", document_path=path, values=values,
                               dry_run=False)
    before = await read()
    system = await change(unit_system="IPS")
    try:
        inches = await read()
        check(inches == {"unit_system": "IPS", "length_unit": "in"}, f"after IPS: {inches}")
    finally:
        await _restore_setting(live, system, document_path=path)
    check(await read() == before, "the units did not come back")
    custom = await change(unit_system="Custom", length_unit="cm")
    try:
        mixed = await read()
        check(mixed == {"unit_system": "Custom", "length_unit": "cm"}, f"after Custom: {mixed}")
    finally:
        await _restore_setting(live, custom, document_path=path)
    check(await read() == before, "the units did not come back")
    return {"before": before}


@case
async def setting_set_and_restore(live):
    """A system setting is previewed, changed, read back and restored"""
    key = "save_reminder_interval"

    async def read():
        return (await live.call("pro_settings", action="get", keys=[key]))["values"][key]
    before = await read()
    wanted = 17 if before != 17 else 18
    await live.call("pro_settings", action="set", values={key: wanted})
    check(await read() == before, "a preview changed the setting")
    reply = await live.call("pro_settings", action="set", values={key: wanted}, dry_run=False)
    try:
        check(await read() == wanted, "the new value was not kept")
    finally:
        await _restore_setting(live, reply)
    check(await read() == before, f"the setting did not come back; restore backup {reply.get('backup_id')}")
    return {"before": before, "tried": wanted}


@case
async def stl_per_component_names(live):
    """Which file names a per-component STL export writes"""
    path = await live.plate("stl_part.sldprt")
    await live.call("new_assembly")
    for x in (0, 60):
        await live.call("insert_component", path=str(path), x_mm=x)
    await live.call("save_assembly", path=str(live.folder / "stl_assembly.sldasm"))
    folder = live.folder / "stl"
    folder.mkdir()
    reply = await live.call("export", path=str(folder / "parts.stl"), per_component=True)
    names = sorted(file.name for file in folder.iterdir())
    check(len(names) == 2 and len(reply["files"]) == 2, f"files: {names}")
    return {"names": names}


@case
async def view_repaint_between_steps(live):
    """The window shows the steps of pro_build one after another (keep it visible)"""
    import win32gui
    from PIL import ImageGrab

    await live.call("new_part")

    def window(session):
        from solidworks_mcp_pro.native import binding
        view = binding.wrap(session._require_model().ActiveView, "IModelView")
        return int(view.GetViewHWndx64())
    box = win32gui.GetWindowRect(await live.native(window))
    running, pictures = True, []

    def watch():
        # Only digests are kept, because other windows may cover the model.
        while running:
            seen = hashlib.sha256(ImageGrab.grab(bbox=box, all_screens=True).tobytes()).hexdigest()
            if seen not in pictures:
                pictures.append(seen)
            time.sleep(0.02)
    watching = asyncio.create_task(asyncio.to_thread(watch))
    try:
        await live.call("pro_build", steps=BRACKET, preview="none")
        await asyncio.sleep(0.3)
    finally:
        running = False
        await watching
    check(len(pictures) >= 3, f"only {len(pictures)} different pictures")
    return {"different_pictures": len(pictures)}


@case
async def small_preview_not_cropped(live):
    """The small picture of pro_build shows the whole model"""
    from PIL import Image

    reply = await live.call("pro_build", new="part", steps=[
        {"tool": "add_box", "arguments": {"width_mm": 200, "height_mm": 20, "depth_mm": 10}},
        {"tool": "set_appearance", "arguments": {"rgb": [255, 0, 0]}}])
    with Image.open(reply["preview"]) as picture:
        image = picture.convert("RGB")
    width, height = image.size
    red = [(x, y) for y in range(height) for x in range(width)
           if (lambda r, g, b: r > 60 and r > 1.8 * max(g, b))(*image.getpixel((x, y)))]
    check(len(red) > width * height * 0.01, "the red model is not in the picture")
    check(all(0 < x < width - 1 and 0 < y < height - 1 for x, y in red), "the model touches the edge of the picture")
    return {"size_px": [width, height], "model_share": round(len(red) / (width * height), 3)}


@case
async def context_selection(live):
    """pro_context names the face that is selected and its dimensions"""
    await live.plate()
    await live.native(lambda session: bool(session.select(session.resolve_face("+z"))))
    reply = await live.call("pro_context", include=["selection"])
    check(len(reply["selection"]) == 1, f"selection: {reply['selection']}")
    row = reply["selection"][0]
    check(row.get("type") == "face" and row.get("feature") == "Plate" and row.get("dimensions"), f"selection: {row}")
    return row


@case
async def edit_and_undo(live):
    """pro_edit changes the depth, and pro_undo takes the edit and the build back"""
    build = await live.call("pro_build", new="part", preview="none", steps=[
        {"id": "plate", "tool": "add_box", "arguments": PLATE}])
    edit = await live.call("pro_edit", {"set": {"Plate.depth": 15}})
    close_to(await live.volume(), 18000, "volume after the edit")
    undone = await live.call("pro_undo")
    check(undone["to"] == edit["checkpoint"], "another checkpoint was undone")
    close_to(await live.volume(), PLATE_MM3, "volume after the undo")
    await live.call("pro_undo", to=build["checkpoint"])
    rows = (await live.call("list_features", user_only=True))["features"]
    check(all(row["name"] != "Plate" for row in rows), "the plate is still there")
    return {"edit": edit["checkpoint"], "build": build["checkpoint"]}


@case
async def bracket_build_time(live):
    """Duration and answer size of the bracket in one pro_build call"""
    started = time.perf_counter()
    reply = await live.call("pro_build", new="part", steps=BRACKET)
    seconds = time.perf_counter() - started
    close_to(reply["result"]["volume_mm3"], BRACKET_MM3, "volume")
    size = len(json.dumps(reply, ensure_ascii=False, separators=(",", ":")))
    check(size <= 1200, f"the answer has {size} characters")
    return {"seconds": round(seconds, 2), "answer_characters": size,
            "step_ms": {row["id"]: row["ms"] for row in reply["steps"]}}


def _is_running() -> bool:
    """Whether SOLIDWORKS can be reached; GetActiveObject never starts it."""
    if os.name != "nt":
        return False
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    try:
        win32com.client.GetActiveObject("SldWorks.Application")
        return True
    except pythoncom.com_error:
        return False
    finally:
        pythoncom.CoUninitialize()


def _write(receipt, path, folder):
    text = json.dumps(receipt, ensure_ascii=False, indent=2)
    # The receipt may be shared, so it names no folder of this computer.
    for private, public in ((folder, "<folder>"), (Path.home(), "<home>")):
        text = text.replace(json.dumps(str(private))[1:-1], public)
    path.write_text(text + "\n", encoding="utf-8")


async def run(names, folder, output) -> dict:
    from solidworks_mcp_pro import __version__
    from solidworks_mcp_pro.backend import NativeBackend
    from solidworks_mcp_pro.server import ProApplication

    backend = NativeBackend()
    app = ProApplication(backend, folder / "workspace")
    receipt = {"kind": "live_acceptance_090", "version": __version__,
               "started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": False, "cases": []}
    live, active = Live(app, backend, folder), None
    try:
        await app.initialize()
        status = await live.call("get_status")
        check(status["connected"], "SOLIDWORKS is not connected")
        receipt["solidworks_revision"] = status["revision"]

        def active_title(session):
            from solidworks_mcp_pro.native import binding
            model = binding.wrap(session._ensure().ActiveDoc, "IModelDoc2")
            return None if model is None else str(model.GetTitle())
        active = await live.native(active_title)
        for name in names:
            row, started = {"name": name, "ok": False}, time.perf_counter()
            try:
                row.update(observed=await CASES[name](live), ok=True)
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {str(exc)[:1000]}"
            row["ms"] = round((time.perf_counter() - started) * 1000)
            try:
                left = await live.close_owned()
            except Exception as exc:
                left = [f"{type(exc).__name__}: {str(exc)[:300]}"]
            if left:
                row.update(ok=False, cleanup_errors=left)
            receipt["cases"].append(row)
            _write(receipt, output, folder)
            print(("PASS" if row["ok"] else "FAIL") + f" {name}", flush=True)
            if left:
                receipt["stopped"] = "A document of this run could not be closed."
                break
        receipt["ok"] = len(receipt["cases"]) == len(names) and all(row["ok"] for row in receipt["cases"])
    except Exception as exc:
        receipt["error"] = f"{type(exc).__name__}: {str(exc)[:1000]}"
    finally:
        if active is not None:
            with suppress(Exception):
                await live.native(lambda session: bool(session._ensure().ActivateDoc3(active, False, 1, 0)))
        await app.registry.drain()
        backend.close()
        _write(receipt, output, folder)
    return receipt


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="print the cases; needs no SOLIDWORKS")
    parser.add_argument("--confirm-live", action="store_true", help="run in the SOLIDWORKS session that is open now")
    parser.add_argument("--case", action="append", choices=list(CASES), help="run only this case; can be repeated")
    parser.add_argument("--output", type=Path, help="receipt file; default: receipt.json in the temporary folder")
    parser.add_argument("paths", nargs="*", help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.list:
        for name, function in CASES.items():
            print(f"{name}  {function.__doc__}")
        return 0
    if not options.confirm_live:
        parser.error("--confirm-live is required; without it nothing is done in SOLIDWORKS")
    if options.paths:
        parser.error("unrecognized arguments: " + " ".join(options.paths))
    if options.output is not None and options.output.exists():
        parser.error("--output must be a new file")
    if not _is_running():
        print("No reachable SOLIDWORKS. Start it, close its dialogs and run this again.", file=sys.stderr)
        return 3
    folder = Path(tempfile.mkdtemp(prefix="swpro-live-090-")).resolve()
    output = (options.output or folder / "receipt.json").resolve()
    receipt = asyncio.run(run(options.case or list(CASES), folder, output))
    print(f"Receipt: {output}")
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
