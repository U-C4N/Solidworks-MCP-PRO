import math
from types import SimpleNamespace

import pytest

from solidworks_mcp_pro.native import dialogs
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession


@pytest.fixture(autouse=True)
def _isolated_pro_state_dir(monkeypatch, tmp_path_factory):
    # Preference markers and other per-user state never reach the real profile.
    # A separate factory folder keeps each test's own tmp_path untouched.
    monkeypatch.setenv("SOLIDWORKS_MCP_PRO_STATE_DIR", str(tmp_path_factory.mktemp("pro-state")))


@pytest.fixture(autouse=True)
def _no_running_solidworks(monkeypatch):
    # Whether this computer runs SOLIDWORKS must not change an offline result.
    monkeypatch.setattr(dialogs, "find_solidworks_processes", lambda: [], raising=False)


class FakeDimension:
    """One native dimension; its full name follows the name of its feature."""

    def __init__(self, short, feature, raw, *, kind=0, driven=False):
        self.short, self.feature, self.raw, self.kind = short, feature, raw, kind
        self.DrivenState = 1 if driven else 2

    def GetNameForSelection(self):
        return f"{self.short}@{self.feature.name}"

    def GetType(self):
        return self.kind

    @property
    def SystemValue(self):
        return self.raw

    @SystemValue.setter
    def SystemValue(self, value):
        self.feature.part.write("SystemValue")
        self.raw = value

    def SetSystemValue3(self, value, which, names):
        assert which == 1 and names is None
        part = self.feature.part
        part.write("SetSystemValue3")
        if self.short in part.refused_dimensions:
            return 3
        if self.short not in part.ignored_dimensions:
            self.raw = value
        return 0

    def GetDimension2(self, index):  # The display dimension is the same object here.
        return self


class FakeFeature:
    def __init__(self, part, name, kind, *, subs=(), parents=(), removes=0.):
        self.part, self.name, self.kind = part, name, kind
        self.subs, self.parents, self.dimensions = list(subs), list(parents), []
        self.removes, self.error = removes, 0

    @property
    def Name(self):
        return self.name

    @Name.setter
    def Name(self, value):
        self.part.write("Name")
        self.name = value

    def GetTypeName2(self):
        return self.kind

    def GetErrorCode2(self):
        return self.error, False

    def IsSuppressed(self):
        return False

    def GetNextFeature(self):
        rows = self.part.features
        if self not in rows:
            return None  # An absorbed sketch.
        index = rows.index(self) + 1
        return rows[index] if index < len(rows) else None

    def GetFirstSubFeature(self):
        return self.subs[0] if self.subs else None

    def GetNextSubFeature(self):
        rows = next(feature.subs for feature in self.part.features if self in feature.subs)
        index = rows.index(self) + 1
        return rows[index] if index < len(rows) else None

    def GetChildren(self):
        return [feature for feature in self.part.features if self in feature.parents]

    def GetFirstDisplayDimension(self):
        return self.dimensions[0] if self.dimensions else None

    def GetNextDisplayDimension(self, current):
        index = self.dimensions.index(current) + 1
        return self.dimensions[index] if index < len(self.dimensions) else None

    def Select2(self, append, mark):
        self.part.selected_for_delete = self
        return True


class FakeFace:
    def __init__(self, feature, radius=None):
        self.feature, self.radius = feature, radius

    def GetFeature(self):
        return self.feature

    def GetSurface(self):
        params = (0, 0, 0, 0, 0, 1, self.radius)
        return SimpleNamespace(IsPlane=lambda: self.radius is None, IsCylinder=lambda: self.radius is not None,
                               CylinderParams=params)


class FakeEdge:
    def __init__(self, *faces, length=.08):
        self.faces, self.length = faces, length

    def GetTwoAdjacentFaces2(self):
        return self.faces

    def GetCurve(self):
        return SimpleNamespace(GetLength3=lambda low, high: self.length)

    def GetCurveParams3(self):
        return SimpleNamespace(UMinValue=0., UMaxValue=1.)


class FakeSelection:
    def __init__(self):
        self.items = []  # (type, object, component)

    def GetSelectedObjectCount2(self, mark):
        return len(self.items)

    def GetSelectedObjectType3(self, index, mark):
        return self.items[index - 1][0]

    def GetSelectedObject6(self, index, mark):
        return self.items[index - 1][1]

    def GetSelectedObjectsComponent4(self, index, mark):
        return self.items[index - 1][2]

    def GetSelectedObjectMark(self, index):
        return 0

    def AddSelectionListObject(self, entity, data):
        self.items.append(next(item for item in self.known if item[1] is entity))
        return len(self.items)

    def SetSelectedObjectMark(self, index, mark, action):
        return True


class FakePart:
    """A stateful native part: features, dimensions, volume and every write made to it."""

    def __init__(self):
        self.features = [FakeFeature(self, *row) for row in (
            ("Comments", "CommentsFolder"), ("Front", "RefPlane"), ("Top", "RefPlane"), ("Right", "RefPlane"),
            ("Origin", "OriginProfileFeature"))]
        self.writes, self.equations = [], []
        self.refused_dimensions, self.ignored_dimensions, self.refused_deletions = set(), set(), set()
        self.kind, self.title, self.path, self.configuration = 1, "Parça1", "", "Default"
        self.sketches, self.stamp, self.rebuild_ok, self.break_on_rebuild = 0, 0, True, None
        self.read_only = False
        self.ActiveView = SimpleNamespace(EnableGraphicsUpdate=True, FrameWidth=1600, FrameHeight=900)
        self.views, self.pictures = [], []
        self.FeatureManager = SimpleNamespace(EnableFeatureTree=True)
        self.SelectionManager = FakeSelection()
        self.Extension = self

    def write(self, name):
        self.writes.append(name)
        self.stamp += 1

    # Building, as the native tools would do it.
    def sketch(self):
        self.sketches += 1
        return FakeFeature(self, f"Sketch{self.sketches}", "ProfileFeature")

    def add(self, name, kind, *, dimensions=(), sketch_dimensions=(), parents=(), removes=0., sketched=True):
        self.stamp += 1
        subs = [self.sketch()] if sketched else []
        feature = FakeFeature(self, name, kind, subs=subs, parents=parents, removes=removes)
        feature.dimensions = [FakeDimension(short, feature, raw) for short, raw in dimensions]
        for short, raw in sketch_dimensions:
            subs[0].dimensions.append(FakeDimension(short, subs[0], raw))
        self.features.append(feature)
        return feature

    def feature(self, name):
        return next(feature for feature in self.everything() if feature.name == name)

    def everything(self):
        return [found for feature in self.features for found in (feature, *feature.subs)]

    def names(self):
        return [feature.name for feature in self.everything() if not feature.kind.startswith(("Ref", "Origin"))
                and not feature.kind.endswith("Folder")]

    def value(self, name):
        return self.Parameter(name).raw * 1000

    @property
    def plate(self):
        return next((feature for feature in self.features if feature.kind == "Extrusion"), None)

    @property
    def size(self):
        width, height = (dimension.raw for dimension in self.plate.subs[0].dimensions)
        return width, height, self.plate.dimensions[0].raw

    @property
    def volume(self):
        if self.plate is None:
            return 0.
        width, height, depth = self.size
        cut = sum(math.pi * dimension.raw ** 2 / 4 * depth for feature in self.features if feature.kind == "Cut"
                  for dimension in feature.subs[0].dimensions)
        return width * height * depth - cut - sum(feature.removes for feature in self.features)

    # IModelDoc2 and IPartDoc
    def GetType(self):
        return self.kind

    def GetTitle(self):
        return self.title

    def GetPathName(self):
        return self.path

    def GetSaveFlag(self):
        return True

    def GetUpdateStamp(self):
        return self.stamp

    def GetActiveConfiguration(self):
        return SimpleNamespace(Name=self.configuration)

    def IsOpenedReadOnly(self):
        return self.read_only

    def IsOpenedViewOnly(self):
        return False

    def GetActiveSketch2(self):
        return None

    def IsEditingSelf(self):
        return True

    def FirstFeature(self):
        return self.features[0]

    def GetBodies2(self, kind, visible_only):
        return [self] if self.plate is not None else []

    def GetExtremePoint(self, *direction):
        return (True, *(side if sign > 0 else 0. for sign, side in zip(direction, self.size)))

    def Parameter(self, name):
        return next((dimension for feature in self.everything() for dimension in feature.dimensions
                     if dimension.GetNameForSelection() == name), None)

    def EditRebuild3(self):
        self.write("EditRebuild3")
        if self.break_on_rebuild is not None:
            feature, broken = self.break_on_rebuild
            feature.error = 10 if broken(self) else 0
        return self.rebuild_ok

    def ClearSelection2(self, every):
        self.SelectionManager.known = list(self.SelectionManager.items)
        self.SelectionManager.items = []

    def GetEquationMgr(self):
        return SimpleNamespace(GetCount=lambda: len(self.equations), Equation=lambda index: self.equations[index])

    def ShowNamedView2(self, name, view):
        self.views.append(("ShowNamedView2", name, view))

    def ViewZoomtofit2(self):
        self.views.append("ViewZoomtofit2")

    def GraphicsRedraw2(self):
        self.views.append("GraphicsRedraw2")

    def SaveBMP(self, path, width, height):
        from PIL import Image
        self.pictures.append((width, height))
        Image.new("RGB", (width, height), "navy").save(path)
        return True

    # IModelDocExtension
    def StartRecordingUndoObject(self):
        pass

    def FinishRecordingUndoObject2(self, label, hidden):
        return True

    def CreateMassProperty(self):
        return SimpleNamespace(UseSystemUnits=False, Volume=self.volume, Density=7800., Mass=self.volume * 7800.,
                               CenterOfMass=(0., 0., 0.), SurfaceArea=.01)

    def GetUserPreferenceInteger(self, number, option):
        return {263: 5, 47: 0}[number]

    def DeleteSelection2(self, options):
        self.write("DeleteSelection2")
        feature = self.selected_for_delete
        if feature.name in self.refused_deletions:
            return False
        index = self.features.index(feature)
        self.features[index:index + 1] = [] if options & 2 else feature.subs
        return True


class LivePlate:
    """A real NativeSession on the fake part, with tools named like the native ones."""

    def __init__(self):
        self.part = FakePart()
        self.app = SimpleNamespace(ActiveDoc=self.part, CommandInProgress=False, RevisionNumber=lambda: "34.0")
        self.session = NativeSession(self.app)
        self.session._model = self.part
        self.session.remember(self.part, editable=True, opened=True, created=True)

    def run(self, tool, function, **arguments):
        def native():
            return function(**arguments)
        native.__name__ = tool
        return self.session.run_guarded(native)

    def native(self, tool, **arguments):
        return self.session.run_guarded(getattr(self.session, tool), **arguments)

    def box(self, name="Plate"):
        def build():
            feature = self.part.add(name, "Extrusion", dimensions=[("D1", .008)],
                                    sketch_dimensions=[("width", .08), ("height", .06)])
            sketch = feature.subs[0].name
            return {"ok": True, "feature": name, "mass_properties": {"volume_mm3": self.part.volume * 1e9}, "dimensions": {
                "depth": f"D1@{name}", "width": f"width@{sketch}", "height": f"height@{sketch}"}}
        return self.run("add_box", build)

    def hole(self, name="Hole", *diameters):
        def build():
            feature = self.part.add(name, "Cut", parents=[self.part.plate], sketch_dimensions=[
                ("diameter" if index == 0 else f"diameter_{index + 1}", value / 1000)
                for index, value in enumerate(diameters or (6,))])
            return {"ok": True, "feature": name, "dimensions": {
                "diameter": f"diameter@{feature.subs[0].name}"}}
        return self.run("add_hole", build)

    def fillet(self, name="Fillet"):
        def build():
            self.part.add(name, "Fillet", dimensions=[("D1", .004)], parents=[self.part.plate], removes=1e-7,
                          sketched=False)
            return {"ok": True, "feature": name}
        return self.run("add_fillet", build)

    def broken(self):
        def build():
            raise CadError("CHAMFER_FAILED", "Too large.")
        return self.run("add_chamfer", build)

    def select(self, kind, entity, component=None):
        self.part.SelectionManager.items.append((kind, entity, component))


@pytest.fixture
def live_part():
    """An empty server-created part."""
    return LivePlate()


@pytest.fixture
def plate(live_part):
    """cp_1 a plate of 80 x 60 x 8 mm, cp_2 a hole of 6 mm, cp_3 a fillet."""
    live_part.box()
    live_part.hole()
    live_part.fillet()
    live_part.part.writes.clear()
    return live_part
