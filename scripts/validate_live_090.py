"""Live acceptance of 0.9 against a SOLIDWORKS session that is already open.

--list prints the cases and imports no COM code. --confirm-live runs them: every
document is created in a new temporary folder and closed again, documents that
were open before are never edited or closed, and the system settings go back to
what they were at the start, so do not change any while this runs. A file keeps
them as well: --put-back restores them after a run that was cut off. SOLIDWORKS
is never started. The receipt is a JSON file.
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
BUSY_SECONDS = 60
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

    @staticmethod
    async def when_free(attempt):
        """The result of attempt(), repeated for a while when another PRO server uses SOLIDWORKS."""
        from solidworks_mcp_pro.storage import CadBusyError

        give_up = time.monotonic() + BUSY_SECONDS
        while True:
            try:
                return await attempt()
            except CadBusyError:
                if time.monotonic() > give_up:
                    raise
            await asyncio.sleep(0.2)

    async def reply(self, tool, arguments=None, /, **values):
        """The finished answer of a tool, also when it is a refusal."""
        from solidworks_mcp_pro.storage import CadBusyError

        async def ask():
            answer = self.payload(await self.app.call(tool, {**(arguments or {}), **values}))
            if answer.get("code") == "CAD_BUSY":  # Refused before anything was done.
                raise CadBusyError(answer.get("message"))
            return answer
        data = await self.when_free(ask)
        while data.get("operation_status") == "running":
            data = self.payload(await self.app.call("pro_operation", {
                "operation_id": data["operation_id"], "wait_seconds": 20, "result_view": "full",
                "include_images": False}))
        return data

    async def call(self, tool, arguments=None, /, *, refused=None, **values):
        """The answer of a tool; refused names the only code that is accepted instead of success."""
        data = await self.reply(tool, arguments, **values)
        if refused is not None:
            check(data.get("ok") is False and data.get("code") == refused,
                  f"{tool}: expected {refused}, got {data.get('code')}")
        elif data.get("ok") is False:
            raise RuntimeError(f"{tool}: {data.get('code')}: {data.get('message') or data.get('error')}")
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
        result = await self.when_free(lambda: self.app._locked(run))
        if "value" not in result:
            raise RuntimeError(f"native read refused: {result.get('code')}")
        return result["value"]

    async def settings(self, own=None) -> dict:
        """The native system settings as they are; with own, every other value then goes back to it."""
        def read(session):
            from solidworks_mcp_pro import settings
            system = settings._Target(session._ensure(), "system")
            found = {key: system.read(key) for key, item in settings.CATALOGUE.items()
                     if item.scope == "system" and system.number(key) is not None}
            if own is not None and found != own and not settings._put_back(system, own):
                lost = [key for key, value in own.items() if system.read(key) != value]
                raise RuntimeError("these settings of the user did not come back: " + ", ".join(lost))
            return found
        return await self.native(read)

    async def loaded(self) -> list[str]:
        """File names of this run's documents that SOLIDWORKS holds, with or without a window."""
        def names(session):
            paths = (Path(str(document.GetPathName())) for document in session._open_documents())
            return sorted(path.name.casefold() for path in paths if path.parent == self.folder)
        return await self.native(names)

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
    alone = await change(length_unit="cm")
    along = [row["key"] for row in alone.get("side_effects", [])]
    await _restore_setting(live, alone, document_path=path)
    check(await read() == before, "the unit system did not come back after a change of the length unit")
    return {"before": before, "changed_with_the_length_unit": along}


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
    import ctypes

    import win32con
    import win32gui
    import win32process
    from PIL import ImageGrab

    # Pillow grabs real pixels, so the window must not be measured in scaled ones.
    with suppress(AttributeError, OSError):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    await live.call("new_part")

    def window(session):
        from solidworks_mcp_pro.native import binding
        view = binding.wrap(session._require_model().ActiveView, "IModelView")
        return int(view.GetViewHWndx64())
    view = await live.native(window)
    left, top, right, bottom = box = win32gui.GetWindowRect(view)
    check(not win32gui.IsIconic(win32gui.GetAncestor(view, win32con.GA_ROOT)), "the SOLIDWORKS window is minimized")
    middle = win32gui.WindowFromPoint(((left + right) // 2, (top + bottom) // 2))
    check(win32process.GetWindowThreadProcessId(middle) == win32process.GetWindowThreadProcessId(view)
          or win32process.GetWindowThreadProcessId(middle)[1] == win32process.GetWindowThreadProcessId(view)[1],
          "another window covers the SOLIDWORKS model")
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
async def design_on_an_opened_part(live):
    """An opened part follows the selected face, an angle and a build; a bad change and the undo leave no trace"""
    path = await live.plate("opened.sldprt")
    edges = (await live.call("list_edges", face="+z"))["edges"]
    edge = next(row for row in edges if row["type"] == "line" and math.isclose(row["length_mm"], 40, abs_tol=1e-6))
    await live.call("add_chamfer", distance_mm=2, angle_deg=30, edges=edge["id"], from_face="+z")
    await live.call("save_part", path=str(path), overwrite=True)
    await live.call("close_part")
    await live.call("open_part", path=str(path))
    file, start = digest(path), await live.volume()

    async def volume(expected, what):
        close_to(await live.volume(), expected, f"volume after {what}")

    def plate(angle):
        return 50 * 30 * 12 - 2 * math.tan(math.radians(angle)) * 50

    seen = await live.call("pro_context", include=["document", "units", "features", "dimensions", "bounds",
                                                   "selection", "mass", "components"])
    check(not seen.get("errors") and not seen["document"]["editable"], f"context: {seen.get('errors')}")
    angle = next(row for row in seen["dimensions"] if row["unit"] == "deg")
    distance = next(row for row in seen["dimensions"] if row["feature"] == angle["feature"] and row["unit"] == "mm")
    close_to(angle["value"], 30, "angle")
    await live.native(lambda session: bool(session.select(session.resolve_face("-z"))))
    await live.call("pro_edit", {"set": {"selected.width": 50}}, refused="DOCUMENT_NOT_AUTHORIZED")
    first = await live.call("pro_edit", {"set": {"selected.width": 50, "selected.D1": 12}}, document=str(path),
                            allow_edit=True)
    await volume(plate(30), "the change of the selected feature")
    await live.call("pro_edit", {"set": {angle["name"]: 45}})
    await volume(plate(45), "the change of the angle")
    failed = await live.reply("pro_edit", {"set": {first["changed"][0]["name"]: 60, distance["name"]: 500}})
    check(failed.get("ok") is False and (failed.get("rollback") or {}).get("verified") is True,
          f"reply: {failed.get('code')}, {failed.get('rollback')}")
    await volume(plate(45), "a change that cannot be built")
    build = await live.reply("pro_build", document=str(path), allow_edit=True, preview="none", steps=[
        {"id": "hole", "tool": "add_hole", "arguments": {"diameter_mm": 6, "x_mm": 20, "y_mm": 15}},
        {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 500}}])
    check(build.get("ok") is False and [step["id"] for step in build["steps"]] == ["hole"], f"steps: {build['steps']}")
    await volume(plate(45) - math.pi * 9 * 12, "a build that keeps its finished step")
    await live.call("pro_undo", to=build["checkpoint"])
    await volume(plate(45), "taking the build back")
    await live.call("pro_undo", to=first["checkpoint"])
    await volume(start, "taking everything back")
    check(digest(path) == file, "the file changed without a save")
    return {"failed_edit": failed["code"], "failed_build": build.get("code")}


@case
async def context_of_an_assembly(live):
    """pro_context reads components, mass and a selected face; pro_edit refuses a feature inside a component"""
    from solidworks_mcp_pro.native import binding

    part = await live.plate("member.sldprt")
    await live.call("new_assembly")
    for x in (0, 60):
        await live.call("insert_component", path=str(part), x_mm=x)

    def pick(session):
        extension = binding.wrap(session._require_model().Extension, "IModelDocExtension")
        return bool(extension.SelectByID2("", "FACE", .02, .015, .01, False, 0, None, 0))
    check(await live.native(pick), "no face was selected")
    seen = await live.call("pro_context", include=["components", "mass", "bounds", "selection"])
    check(not seen.get("errors"), f"context: {seen.get('errors')}")
    names = [row["name"] for row in seen["components"]]
    check(len(names) == 2, f"components: {names}")
    close_to(seen["mass"]["volume_mm3"], 2 * PLATE_MM3, "volume")
    row = seen["selection"][0]
    check(row["type"] == "face" and row.get("component") in names, f"selection: {row}")
    await live.call("pro_edit", {"set": {"selected.D1": 5}}, refused="DIMENSION_NOT_FOUND")
    return {"selection": row}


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


@case
async def pipe_in_space(live):
    """A pipe follows a path in three directions with round bends"""
    await live.call("new_part")
    await live.call("add_swept_pipe", path_mm=[[0, 0, 0], [50, 0, 0], [50, 30, 0], [50, 30, 40]], diameter_mm=4,
                    bend_radius_mm=6)
    volume = await live.volume()
    close_to(volume, math.pi * 4 * (120 - 2 * (2 * 6 - math.pi * 6 / 2)), "volume")
    low, high = await live.bounds()
    check(abs(high[2] - 40) < 1e-3 and abs(low[0]) < 1e-3, f"bounds: {low} to {high}")
    return {"volume_mm3": volume}


@case
async def profiles_on_a_face(live):
    """A profile on a face is given in model points or in points of its sketch"""
    await live.plate()
    await live.call("add_extruded_profile_on_face", face="+x", depth_mm=5,
                    points_mm=[[40, 5, 2], [40, 25, 2], [40, 25, 8], [40, 5, 8]])
    close_to(await live.volume(), PLATE_MM3 + 600, "volume with the boss")
    check(abs((await live.bounds())[1][0] - 45) < 1e-3, "the boss does not reach 45 mm")
    await live.call("cut_profile_on_face", face="+z", points_mm=[[5, 5], [15, 5], [15, 15], [5, 15]], depth_mm=3)
    volume = await live.volume()
    close_to(volume, PLATE_MM3 + 600 - 300, "volume with the pocket")
    return {"volume_mm3": volume}


@case
async def measure_and_rename(live):
    """Faces named by feature and direction are measured, also after a rename"""
    await live.plate()
    between = await live.call("measure", a="feature:Plate:+z", b="feature:Plate:-z")
    close_to(between.get("distance_mm"), 10, "distance")
    check(between.get("parallel") is True, "the faces are not parallel")
    await live.call("rename_feature", name="Plate", new_name="Taban \u015fase")
    face = await live.call("measure", a="feature:Taban \u015fase:+x")
    close_to(face.get("area_mm2"), 300, "area")
    await live.call("set_dimension", dimension_name="D1@Taban \u015fase", value_mm=12)
    close_to(await live.volume(), 14400, "volume after the renamed dimension")
    return {"pair": sorted(between), "face": sorted(face)}


@case
async def bom_counts_and_csv(live):
    """A parts list counts equal parts and writes Turkish text to its CSV"""
    first = await live.plate("bom_first.sldprt")
    await live.call("custom_properties", action="set", properties={"Malzeme": "\u00c7elik"})
    await live.call("save_part", path=str(first), overwrite=True)
    second = await live.plate("bom_second.sldprt")
    await live.call("new_assembly")
    for path, x in ((first, 0), (first, 60), (second, 120)):
        await live.call("insert_component", path=str(path), x_mm=x)
    target = live.folder / "bom.csv"
    reply = await live.call("bom", properties=["Malzeme"], path=str(target))
    counts = {row["name"]: row["quantity"] for row in reply["rows"]}
    check(counts == {"bom_first": 2, "bom_second": 1}, f"rows: {counts}")
    check("\u00c7elik" in target.read_text(encoding="utf-8-sig"), "the CSV lacks the property")
    return {"counts": counts, "skipped": reply["skipped"]}


@case
async def internal_threads(live):
    """Internal M3 and M6 threads fit their tap drills and are cut in the size that was asked for"""
    await live.plate()
    removed = {}
    for size, outer, drill, x in (("M3x0.5", 3, 2.5, 10), ("M6x1", 6, 5, 28)):
        await live.call("add_hole", diameter_mm=drill, x_mm=x, y_mm=15)
        before = await live.volume()
        await live.call("add_thread", size=size, x_mm=x, y_mm=15, z_mm=10, length_mm=5, internal=True)
        removed[size] = round(before - await live.volume(), 3)
        # A thread takes about half of the ring between its drill and its outer diameter.
        half_ring = math.pi / 4 * (outer ** 2 - drill ** 2) * 5 / 2
        check(0.75 < removed[size] / half_ring < 1.25, f"{size} removed {removed[size]}, not about {half_ring:.1f} mm3")
    await live.call("add_thread", refused="INVALID_THREAD_SIZE", size="M6x0.9", x_mm=28, y_mm=15, z_mm=0,
                    length_mm=3, internal=True)
    return {"removed_mm3": removed}


@case
async def hole_on_split_face(live):
    """Holes find their part of a face that a groove has split"""
    await live.plate()
    await live.call("cut_profile", points_mm=[[18, -1], [22, -1], [22, 31], [18, 31]], depth_mm=4)
    grooved = await live.volume()
    close_to(grooved, PLATE_MM3 - 4 * 30 * 4, "volume with the groove")
    for x in (8, 32):
        await live.call("add_hole", diameter_mm=6, x_mm=x, y_mm=15)
    close_to(await live.volume(), grooved - 2 * math.pi * 9 * 10, "volume with the holes")
    return {"holes": 2}


@case
async def build_rolls_back(live):
    """A build that fails at its last step leaves the part as it was"""
    await live.plate()
    before = [row["name"] for row in (await live.call("list_features"))["features"]]
    reply = await live.reply("pro_build", on_error="rollback", preview="none", steps=[
        {"id": "hole", "tool": "add_hole", "arguments": {"diameter_mm": 6, "x_mm": 20, "y_mm": 15}},
        {"id": "round", "tool": "add_fillet", "arguments": {"radius_mm": 500}}])
    check(reply.get("ok") is False and (reply.get("rolled_back") or {}).get("verified") is True,
          f"reply: {reply.get('code')}, {reply.get('rolled_back')}")
    after = [row["name"] for row in (await live.call("list_features"))["features"]]
    check(after == before, f"features: {after}")
    close_to(await live.volume(), PLATE_MM3, "volume")
    check(reply["failed"]["id"] == "round", f"failed step: {reply['failed']}")
    return {"code": reply.get("code")}


@case
async def undo_refuses_foreign_change(live):
    """pro_undo refuses when the model was changed outside the server"""
    await live.call("pro_build", new="part", preview="none", steps=[
        {"id": "plate", "tool": "add_box", "arguments": PLATE}])

    def change(session):
        from solidworks_mcp_pro.native import binding
        model = session._require_model()
        binding.wrap(model.Parameter("D1@Plate"), "IDimension").SystemValue = 0.02
        return bool(model.EditRebuild3())
    await live.native(change)
    await live.call("pro_undo", refused="CHECKPOINT_DIVERGED")
    close_to(await live.volume(), 2 * PLATE_MM3, "volume after the refusal")
    return {}


@case
async def closed_by_the_user(live):
    """The next calls work after the user closed the document the server was using"""
    await live.plate("closed.sldprt")

    def close(session):
        check(all(document.Visible for document in session._open_documents()),
              "documents without a window are open, and SOLIDWORKS would close them as well")
        session._ensure().CloseDoc(str(session._require_model().GetTitle()))
        return True
    await live.native(close)
    status = await live.call("get_status")
    await live.plate()
    close_to(await live.volume(), PLATE_MM3, "volume of the next part")
    return {"target_lost": status.get("target_lost")}


@case
async def part_used_by_an_assembly(live):
    """close_part closes the window of a part that an open assembly uses"""
    path = await live.plate("used.sldprt")
    await live.call("new_assembly")
    await live.call("insert_component", path=str(path))
    await live.call("save_assembly", path=str(live.folder / "uses.sldasm"))
    # The first time the part has its own window, the second time only the assembly holds it.
    for _ in range(2):
        await live.call("open_part", path=str(path), allow_edit=True)
        close_to(await live.volume(), PLATE_MM3, "volume of the opened part")
        reply = await live.call("close_part")
        check(reply.get("still_referenced") is True, f"reply: {reply}")
    await live.call("open_assembly", path=str(live.folder / "uses.sldasm"))
    check(len((await live.call("list_components"))["components"]) == 1, "the assembly lost its part")
    await live.call("close_part")
    left = await live.loaded()
    check(not left, f"still loaded after the assembly was closed: {left}")
    path.rename(path.with_name("free.sldprt"))  # SOLIDWORKS holds the file of a loaded part.
    return {"still_referenced": True}


@case
async def changed_part_of_an_assembly(live):
    """Closing an assembly names its changed part, also when another open assembly has that part suppressed"""
    from solidworks_mcp_pro.native import binding

    path = await live.plate("changed.sldprt")
    await live.call("close_part")

    def component(session):
        assembly = binding.wrap(session._require_model(), "IAssemblyDoc")
        return binding.wrap(assembly.GetComponents(False)[0], "IComponent2")

    def thicken(session):
        part = binding.wrap(component(session).GetModelDoc2(), "IModelDoc2")
        binding.wrap(part.Parameter("D1@Plate"), "IDimension").SystemValue = 0.02
        return bool(part.EditRebuild3())
    for name, change in (("suppresses.sldasm", lambda session: component(session).SetSuppression2(0)),
                         ("holds.sldasm", thicken)):
        await live.call("new_assembly")
        await live.call("insert_component", path=str(path))
        await live.call("save_assembly", path=str(live.folder / name))
        await live.native(change)
    refusal = await live.call("close_part", save=True, refused="UNSAVED_CHANGES_PRESENT")
    check([name.casefold() for name in refusal["documents"]] == [path.name], f"refusal: {refusal}")
    reply = await live.call("close_part", discard_changes=True)
    check([name.casefold() for name in reply["discarded_documents"]] == [path.name], f"reply: {reply}")
    left = await live.loaded()
    check(left == ["suppresses.sldasm"], f"loaded: {left}")
    await live.call("open_part", path=str(path))
    close_to(await live.volume(), PLATE_MM3, "volume of the file")
    return {"documents": refusal["documents"]}


@case
async def drawing_keeps_its_part(live):
    """An open drawing keeps its part when an assembly closes, and releases it when it closes itself"""
    from solidworks_mcp_pro.native import binding

    path, sheet = await live.plate("drawn.sldprt"), live.folder / "drawn.slddrw"
    await live.call("make_drawing", path=str(sheet))
    part = await live.native(lambda session: str(session._require_model().GetTitle()))

    def open_sheet(session):
        returned = session._ensure().OpenDoc6(str(sheet), 3, 0, "", 0, 0)
        model = binding.wrap(returned[0] if isinstance(returned, tuple) else returned, "IModelDoc2")
        session.remember(model, opened=True)
        return str(model.GetTitle())
    drawing = await live.native(open_sheet)
    await live.call("activate_document", title=part)
    reply = await live.call("close_part")
    check(reply.get("still_referenced") is True, f"reply: {reply}")
    await live.call("new_assembly")
    await live.call("insert_component", path=str(path))
    await live.call("save_assembly", path=str(live.folder / "with.sldasm"))
    await live.call("close_part")
    left = await live.loaded()
    check(left == ["drawn.slddrw", "drawn.sldprt"], f"loaded after the assembly was closed: {left}")
    await live.call("activate_document", title=drawing)
    await live.call("close_part", discard_changes=True)  # SOLIDWORKS can mark a drawing as changed when it opens it.
    left = await live.loaded()
    check(not left, f"loaded after the drawing was closed: {left}")
    path.rename(path.with_name("drawn_free.sldprt"))
    return {}


@case
async def drawing_keeps_its_assembly(live):
    """An assembly shown by an open drawing stays loaded with its parts; closing the drawing names the changed part"""
    from solidworks_mcp_pro.native import binding, documents

    def title(session):
        return str(session._require_model().GetTitle())

    def thicken(session):
        model = next(doc for doc in session._open_documents() if Path(str(doc.GetPathName())) == part)
        binding.wrap(model.Parameter("D1@Plate"), "IDimension").SystemValue = 0.02
        return bool(model.EditRebuild3())

    def draw(session):
        documents._new(session, 3)
        drawing = binding.wrap(session._require_model(), "IDrawingDoc")
        view = drawing.CreateDrawViewFromModelView3(str(path), "*Isometric", .2, .15, 0.)
        check(view is not None, "the drawing got no view")
        return title(session)
    part, path = await live.plate("shown.sldprt"), live.folder / "shown.sldasm"
    titles = [await live.native(title)]
    await live.call("new_assembly")
    await live.call("insert_component", path=str(part))
    await live.call("save_assembly", path=str(path))
    titles.append(await live.native(title))
    sheet = await live.native(draw)
    for name in titles:
        await live.call("activate_document", title=name)
        reply = await live.call("close_part")
        check(reply.get("still_referenced") is True, f"reply for {name}: {reply}")
    left = await live.loaded()
    check(left == ["shown.sldasm", "shown.sldprt"], f"loaded below the drawing: {left}")
    await live.native(thicken)
    await live.call("activate_document", title=sheet)
    refusal = await live.call("close_part", refused="UNSAVED_CHANGES_PRESENT")
    # The rebuilt part can have marked the assembly as changed as well.
    check(part.name in [name.casefold() for name in refusal["documents"]], f"refusal: {refusal}")
    reply = await live.call("close_part", discard_changes=True)
    check(reply["discarded_documents"] == refusal["documents"], f"reply: {reply}")
    left = await live.loaded()
    check(not left, f"loaded after the drawing was closed: {left}")
    return {"documents": refusal["documents"]}


@case
async def box_while_shift_is_held(live):
    """A box gets its size although SOLIDWORKS draws a square while the user holds Shift"""
    from solidworks_mcp_pro.native import binding

    await live.call("new_part")
    model = await live.native(lambda session: session._require_model())
    manager = binding.module().ISketchManager
    draw = manager.CreateCornerRectangle

    def draw_square(self, *corners):
        # The same square and relation as with the key, which a script should not press.
        sides = draw(self, 0.0, 0.0, 0.0, 0.03, 0.03, 0.0)
        for index, side in enumerate(sides[:2]):
            binding.wrap(side, "ISketchSegment").Select4(index > 0, None)
        model.SketchAddConstraints("sgSAMELENGTH")
        return sides
    manager.CreateCornerRectangle = draw_square
    try:
        reply = await live.call("add_box", PLATE)
    finally:
        manager.CreateCornerRectangle = draw
    close_to(await live.volume(), PLATE_MM3, "volume")
    await live.call("set_dimension", dimension_name=reply["dimensions"]["width"], value_mm=60)
    low, high = await live.bounds()
    for axis, size in enumerate((60, 30, 10)):
        close_to(high[axis] - low[axis], size, f"size along axis {axis}")
    return {"dimensions": reply["dimensions"]}


async def _pair(live, path):
    """A saved assembly that uses one part twice; the part lies next to it and has a second configuration."""
    part = path.with_suffix(".sldprt")
    await live.call("new_part")
    await live.call("add_box", PLATE)
    await live.call("configurations", action="add", name="Other")
    await live.call("save_part", path=str(part))
    await live.call("new_assembly")
    for x in (0, 60):
        await live.call("insert_component", path=str(part), x_mm=x)
    await live.call("save_assembly", path=str(path))
    return str(path)


@case
async def opened_assembly_needs_allow_edit(live):
    """A PRO tool changes an assembly that was only opened after allow_edit names it"""
    path = await _pair(live, live.folder / "adopted.sldasm")
    await live.call("close_part")
    await live.call("open_assembly", path=path)
    rows = (await live.call("pro_assembly_configurations", document_path=path))["components"]
    first, second = (row["component"] for row in rows)
    change = {"document_path": path, "components": [{"component": first, "configuration": "Other"}]}
    await live.call("pro_assembly_configure", change, refused="DOCUMENT_NOT_AUTHORIZED")
    done = await live.call("pro_assembly_configure", change, allow_edit=True)
    check(done["applied"][0]["referenced_configuration"] == "Other", f"applied: {done['applied']}")
    for visible in (False, True):
        done = await live.call("pro_assembly_visibility", document_path=path,
                               components=[{"component": second, "visible": visible}])
        check(done["applied"][0]["visible"] is visible, f"applied: {done['applied']}")
    return {"configurations": rows[0]["configurations"]}


@case
async def cameras_material_and_scene(live):
    """A view, a named camera, a colored material and a plain background reach an assembly that was only opened"""
    path = await _pair(live, live.folder / "looks.sldasm")
    await live.call("close_part")
    await live.call("open_assembly", path=path)
    view = (await live.call("pro_visualize_camera", document_path=path, action="apply", view="front"))["after"]
    check([round(value, 6) for value in view["orientation"][:9]] == [1, 0, 0, 0, 1, 0, 0, 0, 1], f"view: {view}")
    camera = {"document_path": path, "action": "apply", "position_mm": [200, 200, 300], "target_mm": [50, 15, 5]}
    await live.call("pro_visualize_named_camera", camera, refused="DOCUMENT_NOT_AUTHORIZED")
    made = (await live.call("pro_visualize_named_camera", camera, allow_edit=True))["after"]
    for key in ("position_mm", "target_mm"):
        for actual, expected in zip(made[key], camera[key]):
            close_to(actual, expected, f"camera {key}")
    await live.call("pro_visualize_named_camera", document_path=path, action="delete")
    left = (await live.call("pro_visualize_named_camera", document_path=path))["cameras"]
    check(left == [], f"cameras: {left}")
    program = await live.native(lambda session: str(session._ensure().GetExecutablePath()))
    material = min((Path(program) / "data/graphics/Materials/plastic").rglob("*.p2m"))
    component = (await live.call("list_components"))["components"][0]["name"]
    done = await live.call("pro_visualize_appearances", document_path=path, assignments=[
        {"component": component, "material_path": str(material), "color_rgb": [200, 30, 30]}])
    check(done["applied"][0]["readback"]["primary_color"] == 200 + (30 << 8) + (30 << 16), f"applied: {done}")
    done = await live.call("pro_visualize_scene", document_path=path, background_type="plain",
                           background_top_rgb=[250, 240, 230])
    check(done["after"]["scene"]["background_top_rgb"] == [250, 240, 230], f"scene: {done['after']['scene']}")
    return {"material": material.name}


@case
async def assembly_copy(live):
    """An assembly is copied with its part; a part that SOLIDWORKS leaves out is named before anything is written"""
    path, copy = await _pair(live, live.folder / "left_out.sldasm"), live.folder / "copy"
    reply = await live.reply("pro_assembly_clone", document_path=path, output_directory=str(copy), prefix="C_")
    # SOLIDWORKS 2026 packs no part of the temporary folder.
    check(reply["ok"] or (reply["code"] == "PACK_AND_GO_SOURCE_UNAVAILABLE" and not copy.exists()
                          and "left_out.sldprt" in reply["message"].casefold()), f"reply: {reply}")
    artifacts = Path(__file__).resolve().parents[1] / "artifacts"
    artifacts.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="live-090-", dir=artifacts, ignore_cleanup_errors=True) as home:
        path, copy = await _pair(live, Path(home) / "copied.sldasm"), Path(home) / "copy"
        done = await live.call("pro_assembly_clone", document_path=path, output_directory=str(copy), prefix="C_")
        files = sorted(file.name.casefold() for file in copy.iterdir())
        errors = await live.close_owned()  # SOLIDWORKS locks the files of open documents.
    check(files == ["c_copied.sldasm", "c_copied.sldprt"], f"files: {files}")
    check(done["reference_isolation_verified"] is True and not errors, f"copy: {done}; closing: {errors}")
    return {"from_the_temporary_folder": reply.get("code", "copied")}


@case
async def sheet_bending(live):
    """A flat strip bends to 45 and 90 degrees and back with the same volume"""
    await live.call("new_part")
    await live.call("add_box", width_mm=90, height_mm=1.5, depth_mm=80, name="Strip")
    path, heights = live.folder / "strip.sldprt", {}
    await live.call("save_part", path=str(path))
    for angle in (45, 90, 0):
        measured = (await live.call("pro_sheet_bend", document_path=str(path), angle_deg=angle,
                                    suppress_features=["Strip"]))["measured"]
        close_to(measured["volume_mm3"], 90 * 80 * 1.5, f"volume at {angle} degrees", 2e-3)
        heights[angle] = measured["bounding_box_mm"][4] - measured["bounding_box_mm"][1]
    check(heights[0] < 1.6 and 15 < heights[45] < heights[90], f"heights: {heights}")
    return {"heights_mm": heights}


@case
async def plan_of_steps(live):
    """A plan does nothing as a dry run, then runs once, also when its request_id comes again"""
    async def opened():
        return (await live.call("list_documents"))["count"]
    plan = {"steps": [{"tool": "new_part", "arguments": {}}, {"tool": "add_box", "arguments": PLATE},
                      {"tool": "get_mass_properties", "arguments": {}}],
            "request_id": "live-" + live.folder.name}
    before = await opened()
    check((await live.call("pro_run_plan", plan)).get("dry_run") is True, "the first call was no dry run")
    check(await opened() == before, "the dry run created a document")
    done = await live.call("pro_run_plan", plan, dry_run=False)
    close_to(await live.volume(), PLATE_MM3, "volume")
    await live.call("pro_run_plan", plan, dry_run=False)
    check(await opened() == before + 1, "the plan ran again")
    kept = await live.call("pro_result", operation_id=done["operation_id"])
    check(kept.get("ok") is True, f"kept result: {kept}")
    return {"steps": len(plan["steps"])}


@case
async def pictures_and_meshes(live):
    """Pictures of every side, the 3D viewer, an STL file and the volume belong to the plate"""
    await live.plate()
    await live.call("pro_verify_volume", expected_mm3=PLATE_MM3)
    wrong = await live.reply("pro_verify_volume", expected_mm3=PLATE_MM3 * 1.01)
    check(wrong["ok"] is False and wrong.get("passed") is False, f"a wrong volume passed: {wrong}")
    pictures = {}
    for view in ("iso", "front", "back", "left", "right", "top", "bottom"):
        pictures[view] = digest((await live.call("pro_capture_view", view=view))["path"])
    check(len({pictures[view] for view in ("iso", "front", "right", "top")}) == 4, f"equal pictures: {pictures}")
    stl = live.folder / "pictured.stl"
    await live.call("export", path=str(stl))
    mesh = await live.call("pro_inspect_stl", path=str(stl))
    close_to(mesh["volume_mm3"], PLATE_MM3, "volume of the mesh")
    pages = [(await live.call("pro_preview_model", title="Plate"))["viewer_path"],
             (await live.call("pro_preview_stl", path=str(stl)))["viewer_path"],
             (await live.call("pro_preview_stl", path=str(stl), format="svg"))["image_path"]]
    check([Path(page).suffix for page in pages] == [".html", ".html", ".svg"]
          and all("Plate" in Path(page).read_text(encoding="utf-8") for page in pages[:1]), f"pages: {pages}")
    return {"mesh_mm3": mesh["volume_mm3"]}


@case
async def doctor_reaches_solidworks(live):
    """The doctor gets its answers from the open SOLIDWORKS and repairs nothing on its own"""
    from solidworks_mcp_pro.doctor import LIVE

    await live.plate()
    found = {}
    for scope in ("quick", "full"):
        report = await live.reply("pro_doctor", scope=scope)
        check("attached" in report["passed"], "the doctor did not reach SOLIDWORKS")
        silent = sorted(LIVE & {row["id"] for row in report["skipped"]})
        check(not silent, f"SOLIDWORKS gave no answer for {silent}")
        check(report["fixed"] == [], f"repaired without being asked: {report['fixed']}")
        found[scope] = sorted(row["id"] for row in report["findings"])
    return {"findings": found}


@case
async def coupled_settings(live):
    """Backup copies leave backups as they were; a custom shaded quality comes back, also to a part that has grown"""
    before = (await live.call("pro_settings", action="get", keys=["backup", "backup_copies"]))["values"]
    copies = before["backup_copies"] % 10 + 1
    reply = await live.call("pro_settings", action="set", values={"backup_copies": copies}, dry_run=False)
    try:
        after = (await live.call("pro_settings", action="get", keys=["backup", "backup_copies"]))["values"]
    finally:
        await _restore_setting(live, reply)
    check(after == {"backup": before["backup"], "backup_copies": copies}, f"after the change: {after}")
    path = str(await live.plate("quality.sldprt"))

    def shaded(session):
        from solidworks_mcp_pro.native import binding
        extension = binding.wrap(session._require_model().Extension, "IModelDocExtension")
        option = binding.constant("swDetailingNoOptionSpecified")
        return (extension.GetUserPreferenceInteger(binding.constant("swImageQualityShaded"), option),
                extension.GetUserPreferenceDouble(binding.constant("swImageQualityShadedDeviation"), option))

    def customize(session):
        from solidworks_mcp_pro.native import binding
        extension = binding.wrap(session._require_model().Extension, "IModelDocExtension")
        extension.SetUserPreferenceDouble(binding.constant("swImageQualityShadedDeviation"),
                                          binding.constant("swDetailingNoOptionSpecified"), 0.00005)
    await live.native(customize)
    custom = await live.native(shaded)
    check(custom[0] == 3, f"the quality is not custom: {custom}")
    reply = await live.call("pro_settings", action="set", scope="document", document_path=path,
                            values={"shaded_quality": "coarse"}, dry_run=False)
    coarse = await live.native(shaded)
    await live.call("set_dimension", dimension_name="D1@Plate", value_mm=50)
    await _restore_setting(live, reply, document_path=path)
    restored = await live.native(shaded)
    check(coarse[0] == 1 and restored[0] == 3 and math.isclose(custom[1], restored[1], rel_tol=.05),
          f"custom {custom}, coarse {coarse}, restored {restored}")
    return {"backup": before["backup"], "deviation": [custom[1], restored[1]]}


def _other(item, value):
    """A value of a setting that is not the present one."""
    if item.kind == "toggle":
        return not value
    if item.labels:
        return next(label for label in item.labels if label != value)
    return value + 1 if value + 1 <= item.limits[1] else value - 1


@case
async def every_document_setting(live):
    """A part takes every value of every document setting, and one restore brings all of them back"""
    from solidworks_mcp_pro import settings
    from solidworks_mcp_pro.native.errors import CadError

    path = str(await live.plate("document.sldprt"))
    items = {key: item for key, item in settings.CATALOGUE.items() if item.scope == "document"}

    def try_each(session):
        target, refused, count = settings._target(session, "document"), [], 0
        own = {key: target.read(key) for key in items}
        # A unit system refuses the units of another one; Custom takes all of them.
        custom = {**own, "unit_system": items["unit_system"].labels["Custom"]}
        settings._put_back(target, custom)
        for key, item in items.items():
            values = [True, False] if item.kind == "toggle" else [*(item.labels or {}).values()] or item.limits
            for value in filter(item.writable, values):
                count += 1
                try:
                    target.write(key, value)
                except CadError as exc:
                    refused.append(exc.message)
            settings._put_back(target, custom)
        if not settings._put_back(target, own):
            refused.append("the values of the part did not come back")
        return count, refused
    count, refused = await live.native(try_each)
    check(not refused, f"refused: {refused}")

    async def read():
        return (await live.call("pro_settings", action="get", scope="document", document_path=path,
                                keys=list(items)))["values"]
    before = await read()
    wanted = {**{key: _other(item, before[key]) for key, item in items.items()}, "unit_system": "Custom"}
    reply = await live.call("pro_settings", action="set", scope="document", document_path=path, values=wanted,
                            dry_run=False)
    seen = await read()
    await _restore_setting(live, reply, document_path=path)
    check(seen == wanted, f"wanted {wanted}, read {seen}")
    after = await read()
    check(after == before, f"before {before}, after the restore {after}")
    return {"values": count, "changed": len(wanted)}


@case
async def every_system_setting(live):
    """All system settings without a high risk change together, read back and return"""
    from solidworks_mcp_pro.settings import CATALOGUE

    keys = [key for key, item in CATALOGUE.items() if item.scope == "system" and item.risk != "high"]

    async def read():
        return (await live.call("pro_settings", action="get", keys=keys))["values"]

    own, before, wanted, skipped = await live.settings(), await read(), {}, []
    for key in keys:
        item, value = CATALOGUE[key], before[key]
        if not item.path:
            wanted[key] = _other(item, value)
        elif not value:
            skipped.append(key)  # SOLIDWORKS might not take an empty folder back.
        elif item.path.startswith("folder"):
            wanted[key] = str(live.folder)
        else:
            copy = live.folder / f"template{item.path}"
            copy.write_bytes(Path(value).read_bytes())
            wanted[key] = str(copy)
    # One change and one restore for all of them; a refused one is taken out and reported.
    reply, refused = None, {}
    while wanted and reply is None:
        answer = await live.reply("pro_settings", action="set", values=wanted, dry_run=False)
        if answer.get("ok") is False:
            check(answer.get("key") in wanted, f"set: {answer.get('code')}: {answer.get('message')}")
            refused[answer["key"]] = str(answer.get("message"))[:200]
            del wanted[answer["key"]]
        else:
            reply = answer
    seen = await read()
    await _restore_setting(live, reply or {})
    after = await live.settings()
    lasting = {key: [value, after[key]] for key, value in own.items() if after[key] != value}
    check(not lasting, f"did not come back: {lasting}")
    check(not refused, f"not kept: {refused}")
    same = [key for key in wanted if seen[key] == before[key]]
    check(not same, f"did not change: {same}")
    return {"changed": len(wanted), "skipped": skipped}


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


async def run(names, folder, output, put_back=None) -> dict:
    """Run the named cases; put_back holds settings to restore instead of those at the start."""
    from solidworks_mcp_pro import __version__, settings
    from solidworks_mcp_pro.backend import NativeBackend
    from solidworks_mcp_pro.server import ProApplication

    backend = NativeBackend()
    app = ProApplication(backend, folder / "workspace")
    receipt = {"kind": "live_acceptance_090", "version": __version__,
               "started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": False, "cases": []}
    live, active, own = Live(app, backend, folder), None, None
    # The folder of the user keeps a limited number of backups, which are not to be pushed out.
    backup_folder, settings.backup_folder = settings.backup_folder, lambda: folder / "settings-backups"
    saved = folder / "settings-before.json"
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
        found = await live.settings() if put_back is None else put_back
        saved.write_text(json.dumps(found), encoding="utf-8")
        own = found
        if names:
            print(f'If this run is cut off, --put-back "{saved}" restores your SOLIDWORKS settings.', file=sys.stderr)
        for name in names:
            row, started = {"name": name, "ok": False}, time.perf_counter()
            receipt["cases"].append(row)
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
                receipt["stopped"] = "A document of this run could not be closed."
            try:
                changed = [key for key, value in (await live.settings(own)).items() if value != own[key]]
            except Exception as exc:
                row.update(ok=False, settings_error=f"{type(exc).__name__}: {str(exc)[:300]}")
                receipt["stopped"] = "The settings of the user could not be put back."
            else:
                if changed:
                    row.update(ok=False, settings_put_back=changed)
            _write(receipt, output, folder)
            print(("PASS" if row["ok"] else "FAIL") + f" {name}", flush=True)
            if "stopped" in receipt:
                break
        receipt["ok"] = len(receipt["cases"]) == len(names) and all(row["ok"] for row in receipt["cases"])
    except Exception as exc:
        receipt["error"] = f"{type(exc).__name__}: {str(exc)[:1000]}"
    finally:
        if own is not None:
            try:
                await live.settings(own)
                receipt["settings_are_back"] = True
            except Exception as exc:
                receipt.update(ok=False, settings_are_back=False)
                print(f'{type(exc).__name__}: {exc}. Run this script with --put-back "{saved}".', file=sys.stderr)
        settings.backup_folder = backup_folder
        if active is not None:
            with suppress(Exception):
                await live.native(lambda session: bool(session._ensure().ActivateDoc3(active, False, 1, 0)))
        await app.registry.drain()
        backend.close()
        _write(receipt, output, folder)
    return receipt


def _settings_in(file, parser) -> dict:
    from solidworks_mcp_pro.settings import CATALOGUE

    try:
        values = json.loads(file.read_text(encoding="utf-8"))
        usable = bool(values) and all(CATALOGUE[key].scope == "system" and CATALOGUE[key].valid(value)
                                      for key, value in values.items())
    except (OSError, ValueError, KeyError, AttributeError):
        usable = False
    if not usable:
        parser.error("--put-back needs the settings-before.json of an earlier run")
    return values


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="print the cases; needs no SOLIDWORKS")
    parser.add_argument("--confirm-live", action="store_true", help="run in the SOLIDWORKS session that is open now")
    parser.add_argument("--case", action="append", choices=list(CASES), help="run only this case; can be repeated")
    parser.add_argument("--put-back", type=Path, metavar="FILE",
                        help="run no case; only restore the SOLIDWORKS settings that a run saved in FILE")
    parser.add_argument("--output", type=Path, help="receipt file; default: receipt.json in the temporary folder")
    parser.add_argument("paths", nargs="*", help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    if options.list:
        for name, function in CASES.items():
            print(f"{name}  {function.__doc__}")
        return 0
    if not options.confirm_live and not options.put_back:
        parser.error("--confirm-live is required; without it nothing is done in SOLIDWORKS")
    if options.paths:
        parser.error("unrecognized arguments: " + " ".join(options.paths))
    if options.output is not None and options.output.exists():
        parser.error("--output must be a new file")
    if not _is_running():
        print("No reachable SOLIDWORKS. Start it, close its dialogs and run this again.", file=sys.stderr)
        return 3
    put_back = _settings_in(options.put_back, parser) if options.put_back else None
    folder = Path(tempfile.mkdtemp(prefix="swpro-live-090-")).resolve()
    output = (options.output or folder / "receipt.json").resolve()
    names = [] if put_back is not None else options.case or list(CASES)
    receipt = asyncio.run(run(names, folder, output, put_back))
    print(f"Receipt: {output}")
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
