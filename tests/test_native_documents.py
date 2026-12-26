"""Document ownership, file evidence and restoration against offline native doubles."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from solidworks_mcp_pro import camera_bridge
from solidworks_mcp_pro.native import binding, documents as d, preference_guard, session as native_session
from solidworks_mcp_pro.native.errors import CadError
from solidworks_mcp_pro.native.session import NativeSession


NATIVE_ENUMS = {'swSTLQuality_Coarse': 1, 'swSTLQuality_Fine': 2,
                'swSTLQuality_Custom': 3, 'swMM': 0}


class Document:
    def __init__(self, app, title, kind=1, path=''):
        self.app, self.title, self.kind, self.path = app, title, kind, str(path)
        self.closed, self.dirty, self.Visible = False, True, False
        self.identity = object()
        self.save_result = 0
        self.save_calls = []
        self.views_ok = True
        self.read_only, self.view_only = False, False
        self.view_names = ['*Front', '*Top', '*Right', '*Isometric']
        self.orientations, self.view_ids, self.named_view_calls = {}, {}, []
        self.orientation = (1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.)

    def IsOpenedReadOnly(self):
        self._live()
        return self.read_only

    def IsOpenedViewOnly(self):
        self._live()
        return self.view_only

    def GetModelViewNames(self):
        self._live()
        return tuple(self.view_names)

    def ShowNamedView2(self, name, view_id):
        self._live()
        self.named_view_calls.append((name, view_id))
        self.orientation = self.orientations[name] if name else self.view_ids[view_id]

    @property
    def ActiveView(self):
        return SimpleNamespace(Orientation3=SimpleNamespace(ArrayData=tuple(self.orientation)))

    @property
    def _oleobj_(self):
        if self.closed:
            raise RuntimeError('The native proxy is disconnected after CloseDoc.')
        return self.identity

    def _live(self):
        if self.closed:
            raise RuntimeError('A closed document was accessed.')

    def GetTitle(self):
        self._live()
        return self.title

    def GetPathName(self):
        self._live()
        return self.path

    def GetType(self):
        self._live()
        return self.kind

    def GetSaveFlag(self):
        self._live()
        return self.dirty

    def SaveAs3(self, path, version, options):
        self._live()
        self.save_calls.append((path, version, options))
        if type(self.save_result) is int and self.save_result == 0 or self.save_result is True:
            Path(path).write_bytes(b'offline native-file fixture')
            if Path(path).suffix.lower() in {'.sldprt', '.sldasm', '.slddrw'} and not options & 2:
                self.path, self.dirty = path, False
        return self.save_result

    def Create1stAngleViews2(self, path):
        return self.views_ok

    def CreateDrawViewFromModelView3(self, path, view, x, y, z):
        self.app.events.append(('model_view', path, view))
        return object()

    def InsertModelAnnotations3(self, *args):
        return [object(), object()]


class Application:
    def __init__(self):
        self.ActiveDoc = None
        self.Visible = False
        self.CommandInProgress = False
        self.documents, self.events, self.templates = [], [], {}
        self.preferences = {'swSTLQuality': 1, 'swSTLDeviation': .001, 'swSTLAngleTolerance': .5}
        self.preference_writes = []
        self.activate_result = None
        self.open_result = None
        self.close_hidden_documents = False

    def GetDocuments(self):
        return list(self.documents)

    def GetUserPreferenceStringValue(self, key):
        return self.templates.get(key, '')

    def NewDocument(self, template, paper, width, height):
        assert self.CommandInProgress is True, 'Native document creation must run inside its command scope.'
        kind = {'.prtdot': 1, '.asmdot': 2, '.drwdot': 3}[Path(template).suffix]
        model = Document(self, f'Created{len(self.documents)+1}', kind)
        self.documents.append(model)
        self.ActiveDoc = model
        self.events.append(('new', template, paper, width, height))
        return model

    def ActivateDoc3(self, title, use_preferences, rebuild, error):
        self.events.append(('activate', title))
        model = (self.activate_result if self.activate_result is not None else
                 next((v for v in self.documents if v.title == title), None))
        self.ActiveDoc = model
        return model, 0

    def CloseDoc(self, title):
        model = next(v for v in self.documents if v.title == title)
        self.events.append(('close', title))
        self.documents.remove(model)
        model.closed = True
        self.ActiveDoc = self.documents[-1] if self.documents else None
        if self.close_hidden_documents:
            hidden = [value for value in self.documents if not value.Visible]
            for value in hidden:
                self.documents.remove(value)
                value.closed = True
            self.ActiveDoc = self.documents[-1] if self.documents else None

    def OpenDoc6(self, path, kind, options, configuration, errors, warnings):
        self.events.append(('open', path, kind, options))
        if self.open_result is not None:
            return self.open_result
        model = Document(self, Path(path).name, kind, path)
        self.documents.append(model)
        self.ActiveDoc = model
        return model, 0, 0

    def _get_preference(self, key):
        return self.preferences.get(key, 0)

    def _set_preference(self, key, value):
        self.preference_writes.append((key, value))
        self.preferences[key] = value
        return True

    GetUserPreferenceToggle = _get_preference
    GetUserPreferenceIntegerValue = _get_preference
    GetUserPreferenceDoubleValue = _get_preference
    SetUserPreferenceToggle = _set_preference
    SetUserPreferenceIntegerValue = _set_preference
    SetUserPreferenceDoubleValue = _set_preference


class CoupledFrame:
    def __init__(self, app):
        self.app = app
        self._keep_invisible = False
        self.writes = []
        self.show_when_released = False

    @property
    def KeepInvisible(self):
        return self._keep_invisible

    @KeepInvisible.setter
    def KeepInvisible(self, value):
        self.writes.append(bool(value))
        self._keep_invisible = bool(value)
        if not value and self.show_when_released:
            self.app.foreground_transitions.append('released frame')
            self.app._visible = True


class CoupledApplication(Application):
    """Enforce the native difference between visibility and user control."""
    def __init__(self):
        self._visible, self._user_control = False, True
        self.visible_writes, self.background_writes, self.foreground_transitions = [], [], []
        self.background_hiding_allowed = True
        self.visible_hiding_allowed = True
        self.frame = CoupledFrame(self)
        super().__init__()
        self.visible_writes.clear()
        self.close_hidden_documents = True

    def Frame(self):
        return self.frame

    @property
    def Visible(self):
        return self._visible

    @Visible.setter
    def Visible(self, value):
        self.visible_writes.append(bool(value))
        # The native Visible=False setter cannot hide a user-controlled app.
        if value or not self._user_control and self.visible_hiding_allowed:
            self._visible = bool(value)

    @property
    def UserControl(self):
        return self._user_control

    @UserControl.setter
    def UserControl(self, value):
        self._user_control = bool(value)
        if value:
            self._visible = True

    @property
    def UserControlBackground(self):
        return self._user_control

    @UserControlBackground.setter
    def UserControlBackground(self, value):
        self.background_writes.append(bool(value))
        self._user_control = bool(value)
        if value and self.background_hiding_allowed:
            self._visible = False

    def document_became_visible(self, document):
        if not self.frame.KeepInvisible:
            self.foreground_transitions.append(document.title)
            self._visible = True


class CoupledDocument(Document):
    @property
    def Visible(self):
        return self._document_visible

    @Visible.setter
    def Visible(self, value):
        self._document_visible = bool(value)
        if value:
            self.app.document_became_visible(self)


class DelayedBackgroundApplication(CoupledApplication):
    def __init__(self, clock):
        self.clock, self.background_due = clock, None
        super().__init__()

    @property
    def Visible(self):
        if self.background_due is not None and self.clock.now >= self.background_due:
            self._visible = False
        return self._visible

    @Visible.setter
    def Visible(self, value):
        CoupledApplication.Visible.fset(self, value)

    @property
    def UserControlBackground(self):
        return self._user_control

    @UserControlBackground.setter
    def UserControlBackground(self, value):
        self.background_writes.append(bool(value))
        self._user_control = bool(value)
        if value:
            self.background_due = self.clock.now + .06


class BackgroundModeWithoutHidingApplication(CoupledApplication):
    def __init__(self):
        self.background_selected = False
        super().__init__()

    @property
    def Visible(self):
        return self._visible

    @Visible.setter
    def Visible(self, value):
        self.visible_writes.append(bool(value))
        if value or not self._user_control or self.background_selected:
            self._visible = bool(value)

    @property
    def UserControlBackground(self):
        return self._user_control

    @UserControlBackground.setter
    def UserControlBackground(self, value):
        self.background_writes.append(bool(value))
        self._user_control = bool(value)
        self.background_selected = bool(value)


class StrictControlVisibilityApplication(CoupledApplication):
    """A selected control mode is not enough: only released control permits hiding."""
    def __init__(self):
        self.control_events = []
        self.reject_visibility_while_uncontrolled = False
        self.reject_control_restoration = False
        super().__init__()
        self.background_hiding_allowed = False
        self.control_events.clear()

    @property
    def Visible(self):
        return self._visible

    @Visible.setter
    def Visible(self, value):
        self.control_events.append(('visible', bool(value), self._user_control))
        if not value and not self._user_control and self.reject_visibility_while_uncontrolled:
            raise RuntimeError('native visibility setter failed')
        CoupledApplication.Visible.fset(self, value)

    @property
    def UserControlBackground(self):
        return self._user_control

    @UserControlBackground.setter
    def UserControlBackground(self, value):
        self.control_events.append(('background', bool(value), self._user_control))
        if value and not self._user_control and self.reject_control_restoration:
            self.background_writes.append(True)
            raise RuntimeError('native control restoration failed')
        CoupledApplication.UserControlBackground.fset(self, value)


@pytest.fixture
def cad(tmp_path, monkeypatch):
    monkeypatch.setattr(binding, 'wrap', lambda value, interface: value)
    monkeypatch.setattr(binding, 'constant', lambda name: NATIVE_ENUMS.get(name, name))
    app = Application()
    source = tmp_path / 'source.sldprt'
    source.write_bytes(b'saved part fixture')
    model = Document(app, 'Source', path=source)
    app.documents.append(model)
    app.ActiveDoc = model
    session = NativeSession(app)
    session._model = model
    session.remember(model, editable=True, opened=True, created=True)
    original_forget = session.forget
    def forget(document):
        app.events.append(('forget', document.GetTitle()))
        original_forget(document)
    session.forget = forget
    return session, app, model


@pytest.fixture
def coupled_cad(cad):
    # Reuse only the SDK-isolation fixture; this is a fresh real NativeSession.
    app = CoupledApplication()
    target = CoupledDocument(app, 'Target')
    foreign = CoupledDocument(app, 'HiddenForeign')
    app.documents = [target, foreign]
    app.ActiveDoc = target
    session = NativeSession(app)
    session._model = target
    session.remember(target, editable=True, opened=True, created=True)
    return session, app, target, foreign


@pytest.fixture
def ui_clock(monkeypatch):
    clock = SimpleNamespace(now=0., sleeps=[])
    def sleep(duration):
        clock.sleeps.append(duration)
        clock.now += duration
    monkeypatch.setattr(native_session, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    return clock


def background_session(app):
    target = CoupledDocument(app, 'Target')
    foreign = CoupledDocument(app, 'HiddenForeign')
    app.documents = [target, foreign]
    app.ActiveDoc = target
    app.Frame = None
    session = NativeSession(app)
    session._model = target
    session.remember(target, editable=True, opened=True, created=True)
    return session, target, foreign


def install_template(app, tmp_path, kind):
    key, suffix = {1: ('swDefaultTemplatePart', '.prtdot'),
                   2: ('swDefaultTemplateAssembly', '.asmdot'),
                   3: ('swDefaultTemplateDrawing', '.drwdot')}[kind]
    path = tmp_path / ('default'+suffix)
    path.write_bytes(b'native template fixture')
    app.templates[key] = str(path)


def couple_stl_preferences(app, *, quality=3, units=2):
    """Native presets replace both tolerances; manual tolerances select Custom."""
    presets = {1: (.004, .6), 2: (.00012, .08)}
    deviation, angle = presets.get(quality, (.000371, .173))
    app.preferences.update(swSTLBinaryFormat=False, swSTLDontTranslateToPositive=False,
        swExportStlUnits=units, swSTLComponentsIntoOneFile=False, swSTLCheckForInterference=True,
        swSTLPreview=True, swSTLShowInfoOnSave=False, swSTLDeviation=deviation,
        swSTLAngleTolerance=angle, swSTLQuality=quality)
    events = []
    read, write = app._get_preference, app._set_preference
    def getter(key):
        events.append(('read', key))
        return read(key)
    def setter(key, value):
        events.append(('write', key, value))
        result = write(key, value)
        if key == 'swExportStlUnits':
            # Unit changes can also select another native quality preset.
            app.preferences.update(swSTLQuality=1, swSTLDeviation=presets[1][0],
                                   swSTLAngleTolerance=presets[1][1])
        elif key == 'swSTLQuality' and value in presets:
            app.preferences['swSTLDeviation'], app.preferences['swSTLAngleTolerance'] = presets[value]
        elif key in {'swSTLDeviation', 'swSTLAngleTolerance'}:
            app.preferences['swSTLQuality'] = 3
        return result
    app.GetUserPreferenceToggle = getter
    app.GetUserPreferenceIntegerValue = getter
    app.GetUserPreferenceDoubleValue = getter
    app.SetUserPreferenceToggle = setter
    app.SetUserPreferenceIntegerValue = setter
    app.SetUserPreferenceDoubleValue = setter
    return events, presets


STL_NUMBERS = {'swSTLBinaryFormat': 69, 'swSTLDontTranslateToPositive': 70, 'swExportStlUnits': 211,
               'swSTLComponentsIntoOneFile': 72, 'swSTLCheckForInterference': 73, 'swSTLPreview': 74,
               'swSTLShowInfoOnSave': 75, 'swSTLDeviation': 76, 'swSTLAngleTolerance': 77, 'swSTLQuality': 78}


def test_a_crash_during_an_stl_export_is_repaired_on_the_next_attach(cad, tmp_path, monkeypatch):
    session, app, model = cad
    session._ensure()
    monkeypatch.setattr(binding, 'constant', lambda name: {**NATIVE_ENUMS, **STL_NUMBERS}.get(name, name))
    toggles = {69, 70, 72, 73, 74, 75}
    app.preferences = {number: False if number in toggles else 1 for number in STL_NUMBERS.values()}
    app.preferences.update({76: .001, 77: .5})
    original, write = dict(app.preferences), app._set_preference
    setters = ('SetUserPreferenceToggle', 'SetUserPreferenceIntegerValue', 'SetUserPreferenceDoubleValue')
    writes = []

    def crash(key, value):
        writes.append(key)
        if len(writes) > 1:
            raise RuntimeError('SOLIDWORKS is gone')
        assert len(preference_guard.pending()) == 10
        return write(key, value)
    for name in setters:
        setattr(app, name, crash)
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'mesh.stl'))
    assert caught.value.code == 'EXPORT_SETTINGS_RESTORE_FAILED'
    assert app.preferences != original and len(preference_guard.pending()) == 10
    for name in setters:
        setattr(app, name, write)
    NativeSession(app)._ensure()
    assert app.preferences == original and preference_guard.pending() == []


def test_screenshot_sets_plane_display_through_the_document_extension(cad, tmp_path, monkeypatch):
    from PIL import Image
    session, app, model = cad
    flags, calls = {'swDisplayPlanes': True, 'swDisplayAxes': False}, []

    def setter(key, option, value):
        calls.append((key, option, value))
        flags[key] = value
        return True
    model.Extension = SimpleNamespace(
        GetUserPreferenceToggle=lambda key, option: flags[key] if option == 'swDetailingNoOptionSpecified' else None,
        SetUserPreferenceToggle=setter)
    monkeypatch.setattr(camera_bridge, '_state', lambda document: {})
    monkeypatch.setattr(camera_bridge, '_restore', lambda *args: {'verified': True})
    monkeypatch.setattr(Document, 'ActiveView', SimpleNamespace(FrameWidth=80, FrameHeight=70))
    model.ShowNamedView2 = lambda name, view: None
    model.ViewZoomtofit2 = model.GraphicsRedraw2 = lambda: None

    def save(path, width, height):
        assert flags == {'swDisplayPlanes': False, 'swDisplayAxes': False}
        Image.new('RGB', (width, height), 'navy').save(path)
        return True
    model.SaveBMP = save
    assert d.screenshot(session, str(tmp_path / 'view.png'))['size_px'] == [80, 70]
    assert flags == {'swDisplayPlanes': True, 'swDisplayAxes': False}
    assert {option for _, option, _ in calls} == {'swDetailingNoOptionSpecified'}


def test_a_small_view_keeps_the_proportions_of_the_window_and_leaves_no_bitmap(live_part, tmp_path):
    part = live_part.part
    part.ActiveView.FrameWidth, part.ActiveView.FrameHeight = 1000, 750
    result = d.small_view(part, str(tmp_path / 'small.png'))
    assert result['size_px'] == [512, 384] and part.views == []
    part.SaveBMP = lambda *args: False
    with pytest.raises(CadError, match='refused'):
        d.small_view(part, str(tmp_path / 'other.png'))
    part.ActiveView.FrameWidth = 0
    with pytest.raises(CadError, match='no visible window'):
        d.small_view(part, str(tmp_path / 'other.png'))
    assert [path.name for path in tmp_path.iterdir()] == ['small.png']


@pytest.mark.parametrize('path', ['', None, '\x00', '\\\\server\\part.sldprt'])
def test_invalid_or_network_file_path_is_rejected_without_creation(path):
    with pytest.raises(CadError) as caught:
        d._file(path)
    assert caught.value.code == 'INVALID_PATH'


def test_output_path_is_absolute_with_default_suffix_and_created_parent(tmp_path):
    target = d._file(str(tmp_path / 'nested' / 'part'), '.sldprt')
    assert target.is_absolute() and target.suffix == '.sldprt'
    assert target.parent.is_dir() and not target.exists()


def test_evidence_rejects_missing_and_empty_output(tmp_path):
    path = tmp_path / 'empty.step'
    with pytest.raises(CadError, match='not written'):
        d._evidence(path)
    path.touch()
    with pytest.raises(CadError, match='not written'):
        d._evidence(path)


def test_default_template_is_required_before_native_creation(cad):
    session, app, original = cad
    with pytest.raises(CadError) as caught:
        d.new_part(session)
    assert caught.value.code == 'DEFAULT_TEMPLATE_MISSING'
    assert not app.events and session._model is original


@pytest.mark.parametrize('kind,function', [(1, d.new_part), (2, d.new_assembly)])
def test_new_document_uses_configured_native_template_and_grants_ownership(cad, tmp_path, kind, function):
    session, app, original = cad
    install_template(app, tmp_path, kind)
    result = function(session)
    assert result['type'] == kind and result['saved'] is False
    assert session._model is app.ActiveDoc and session._model is not original
    assert session.rights(app.ActiveDoc)['opened'] and session.rights(app.ActiveDoc)['editable']


@pytest.mark.parametrize('before', [False, True])
@pytest.mark.parametrize('kind,function', [(1, d.new_part), (2, d.new_assembly)])
def test_new_document_batches_factory_and_ownership_then_restores_command_state(cad, tmp_path, before, kind, function):
    session, app, original = cad
    app.CommandInProgress = before
    install_template(app, tmp_path, kind)
    remember = session.remember
    def verify_ownership(*args, **kwargs):
        assert app.CommandInProgress is True
        remember(*args, **kwargs)
    session.remember = verify_ownership
    result = function(session)
    assert result['created'] and app.CommandInProgress is before


@pytest.mark.parametrize('before', [False, True])
@pytest.mark.parametrize('failure', ['native_error', 'missing_document', 'wrong_active_document'])
def test_new_document_restores_command_state_when_creation_or_verification_fails(cad, tmp_path, before, failure):
    session, app, original = cad
    app.CommandInProgress = before
    install_template(app, tmp_path, 1)
    create = app.NewDocument
    def fail(*args):
        assert app.CommandInProgress is True
        if failure == 'native_error':
            raise RuntimeError('native factory failed')
        if failure == 'missing_document':
            return None
        created = create(*args)
        app.ActiveDoc = original
        return created
    app.NewDocument = fail
    with pytest.raises(RuntimeError):
        d.new_part(session)
    assert app.CommandInProgress is before
    assert session._model is original


def test_activation_requires_unique_exact_title_and_explicit_edit_adoption(cad):
    session, app, model = cad
    foreign = Document(app, 'Foreign')
    app.documents.append(foreign)
    result = d.activate_document(session, 'Foreign')
    assert result['document']['editable'] is False
    assert session._model is foreign
    d.activate_document(session, 'Foreign', allow_edit=True)
    assert session.rights(foreign)['editable'] is True
    app.documents.append(Document(app, 'Foreign'))
    with pytest.raises(CadError) as caught:
        d.activate_document(session, 'Foreign')
    assert caught.value.code == 'DOCUMENT_NOT_UNIQUE'


def test_native_open_defaults_to_observation_and_retains_file_identity(cad, tmp_path):
    session, app, original = cad
    source = tmp_path / 'opened.sldprt'
    source.write_bytes(b'part fixture')
    result = d.open_part(session, str(source))
    assert result['source_path'] == str(source.resolve())
    assert result['document']['opened_by_session'] is True
    assert result['document']['editable'] is False
    assert session._model is app.ActiveDoc and session._model is not original


@pytest.mark.parametrize('opener, name, kind', [(d.open_part, 'used.sldprt', 1), (d.open_assembly, 'uses.sldasm', 2)])
def test_opening_a_loaded_document_makes_it_the_active_one(cad, tmp_path, opener, name, kind):
    session, app, original = cad
    source = tmp_path / name
    source.write_bytes(b'fixture')
    loaded = Document(app, name, kind, str(source.resolve()))
    loaded.Visible = True
    app.documents.insert(0, loaded)
    # SOLIDWORKS returns a document that is already loaded and leaves the other one active.
    app.open_result = (loaded, 0, 0)
    assert app.ActiveDoc is original
    result = opener(session, str(source))
    assert app.ActiveDoc is loaded and session._model is loaded
    assert ('activate', name) in app.events and result['document']['opened_by_session'] is False
    app.events.clear()
    opener(session, str(source))
    assert not [event for event in app.events if event[0] == 'activate']


def test_open_fails_when_the_loaded_document_cannot_become_active(cad, tmp_path):
    session, app, original = cad
    source = tmp_path / 'used.sldprt'
    source.write_bytes(b'fixture')
    loaded = Document(app, 'used.sldprt', 1, str(source.resolve()))
    app.documents.insert(0, loaded)
    app.open_result, app.activate_result = (loaded, 0, 0), original
    with pytest.raises(CadError) as caught:
        d.open_part(session, str(source), allow_edit=True)
    assert caught.value.code == 'DOCUMENT_ACTIVATION_FAILED'
    assert session._model is original and session.rights(loaded)['editable'] is False


def test_wrong_native_file_type_is_rejected_before_open(cad, tmp_path):
    session, app, original = cad
    path = tmp_path / 'assembly.sldasm'
    path.write_bytes(b'assembly fixture')
    with pytest.raises(CadError) as caught:
        d.open_part(session, str(path))
    assert caught.value.code == 'DOCUMENT_TYPE_MISMATCH'
    assert not app.events and session._model is original


def test_large_file_opt_in_is_checked_before_calling_native_open(cad, tmp_path):
    session, app, original = cad
    path = tmp_path / 'large.sldprt'
    with path.open('wb') as stream:
        stream.truncate(30*1024*1024+1)
    with pytest.raises(CadError) as caught:
        d.open_part(session, str(path))
    assert caught.value.code == 'LARGE_FILE_OPT_IN_REQUIRED'
    assert not app.events


@pytest.mark.parametrize('returned', [False, 2, None])
def test_save_failure_cannot_be_hidden_by_a_preexisting_file(cad, tmp_path, returned):
    session, app, model = cad
    target = tmp_path / 'existing.sldprt'
    target.write_bytes(b'previous bytes')
    model.save_result = returned
    with pytest.raises(CadError) as caught:
        d.save_part(session, str(target))
    assert caught.value.code in {'NATIVE_SAVE_FAILED', 'NATIVE_SAVE_RESULT_INVALID'}
    assert target.read_bytes() == b'previous bytes'


def test_native_save_proves_file_hash_identity_and_clean_state(cad, tmp_path):
    session, app, model = cad
    result = d.save_part(session, str(tmp_path / 'saved'))
    assert result['saved'] and result['bytes'] > 0 and len(result['sha256']) == 64
    assert Path(model.path).resolve() == Path(result['path'])
    assert not model.dirty


def test_save_part_never_invokes_export_for_an_incompatible_extension(cad, tmp_path):
    session, app, model = cad
    with pytest.raises(CadError) as caught:
        d.save_part(session, str(tmp_path / 'part.step'))
    assert caught.value.code == 'DOCUMENT_TYPE_MISMATCH'
    assert not model.save_calls


def test_close_forgets_ownership_before_native_proxy_is_invalidated(cad):
    session, app, model = cad
    result = d.close_part(session)
    assert result['closed'] == 'Source' and result['saved'] is False
    assert app.events == [('forget', 'Source'), ('close', 'Source')]
    assert model.closed and session._model is None and not session._documents_rights


def test_close_rejects_a_document_not_opened_or_adopted_by_the_session(cad):
    session, app, model = cad
    session._documents_rights.clear()
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_NOT_AUTHORIZED'
    assert not model.closed and not app.events


def test_unsaved_close_with_save_needs_an_explicit_path(cad):
    session, app, model = cad
    model.path = ''
    with pytest.raises(CadError) as caught:
        d.close_part(session, save=True)
    assert caught.value.code == 'SAVE_PATH_REQUIRED'
    assert not model.closed and not model.save_calls


def test_export_restores_global_tessellation_settings_when_save_fails(cad, tmp_path):
    session, app, model = cad
    app.preferences.update(swSTLBinaryFormat=False, swSTLQuality=1, swSTLDeviation=.2)
    before = dict(app.preferences)
    model.save_result = 1
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'mesh.stl'), deviation_mm=.02, angle_deg=15)
    assert caught.value.code == 'NATIVE_SAVE_FAILED'
    assert all(app.preferences[key] == value for key, value in before.items())
    assert app.preferences['swSTLAngleTolerance'] == .5
    assert model.path.endswith('source.sldprt')


def test_export_reports_unrestorable_native_settings_even_if_file_was_written(cad, tmp_path):
    session, app, model = cad
    original_set = app.SetUserPreferenceToggle
    def setter(key, value):
        if key == 'swSTLBinaryFormat' and value == 0 and app.preferences.get(key) is True:
            return False
        return original_set(key, value)
    app.SetUserPreferenceToggle = setter
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'mesh.stl'))
    assert caught.value.code == 'EXPORT_SETTINGS_RESTORE_FAILED'
    assert caught.value.details['outcome_may_be_indeterminate'] is True


@pytest.mark.parametrize('args', [{'file_format': 'step'}, {'file_format': 'unrecognized'},
                                 {'file_format': 'iges', 'per_component': True}])
def test_export_format_conflicts_are_rejected_before_native_save(cad, tmp_path, args):
    session, app, model = cad
    with pytest.raises(CadError):
        d.export(session, str(tmp_path / 'mesh.stl'), **args)
    assert not model.save_calls and not app.preference_writes


def test_per_component_step_is_rejected_before_native_export(cad, tmp_path):
    session, app, model = cad
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'assembly.step'), per_component=True)
    assert caught.value.code == 'COMPONENT_EXPORT_FORMAT_UNSUPPORTED'
    assert not model.save_calls


def test_custom_angle_alone_activates_native_custom_tessellation(cad, tmp_path):
    session, app, model = cad
    result = d.export(session, str(tmp_path / 'mesh.stl'), angle_deg=15)
    assert result['source_path_unchanged'] is True
    assert ('swSTLQuality', 3) in app.preference_writes
    assert app.preferences['swSTLQuality'] == 1


def test_stl_snapshots_all_original_preferences_before_any_coupled_write(cad, tmp_path):
    session, app, model = cad
    events, presets = couple_stl_preferences(app)
    original = dict(app.preferences)
    save = model.SaveAs3
    def inspect_export(path, *args):
        assert app.preferences['swSTLQuality'] == 2
        assert (app.preferences['swSTLDeviation'], app.preferences['swSTLAngleTolerance']) == presets[2]
        return save(path, *args)
    model.SaveAs3 = inspect_export
    d.export(session, str(tmp_path / 'fine.stl'))
    first_write = next(index for index, event in enumerate(events) if event[0] == 'write')
    assert {event[1] for event in events[:first_write]} == set(original)
    assert app.preferences == original


def test_stl_custom_export_restores_original_tolerances_then_preset_quality(cad, tmp_path):
    session, app, model = cad
    events, presets = couple_stl_preferences(app, quality=2)
    original = dict(app.preferences)
    d.export(session, str(tmp_path / 'custom.stl'), deviation_mm=.02, angle_deg=15)
    assert app.preferences == original
    writes = [event for event in events if event[0] == 'write']
    assert writes[-1] == ('write', 'swSTLQuality', 2)


def test_stl_export_restores_coupled_custom_state_even_when_native_save_fails(cad, tmp_path):
    session, app, model = cad
    couple_stl_preferences(app)
    original = dict(app.preferences)
    model.save_result = 2
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'failed.stl'), quality='coarse')
    assert caught.value.code == 'NATIVE_SAVE_FAILED'
    assert app.preferences == original


def test_custom_angle_preserves_unspecified_deviation_despite_quality_side_effects(cad, tmp_path):
    session, app, model = cad
    couple_stl_preferences(app, quality=2)
    original = dict(app.preferences)
    save = model.SaveAs3
    def inspect_export(path, *args):
        assert app.preferences['swSTLQuality'] == 3
        assert app.preferences['swSTLDeviation'] == original['swSTLDeviation']
        assert app.preferences['swSTLAngleTolerance'] == pytest.approx(.2617993877991494)
        return save(path, *args)
    model.SaveAs3 = inspect_export
    d.export(session, str(tmp_path / 'angle.stl'), angle_deg=15)
    assert app.preferences == original


def test_stl_snapshot_failure_causes_no_preference_write_or_native_export(cad, tmp_path):
    session, app, model = cad
    read = app.GetUserPreferenceDoubleValue
    def fail(key):
        if key == 'swSTLAngleTolerance':
            raise RuntimeError('native tolerance unavailable')
        return read(key)
    app.GetUserPreferenceDoubleValue = fail
    with pytest.raises(RuntimeError, match='native tolerance unavailable'):
        d.export(session, str(tmp_path / 'mesh.stl'))
    assert not app.preference_writes and not model.save_calls


def test_stl_final_verification_catches_a_later_setter_corrupting_prior_tolerance(cad, tmp_path):
    session, app, model = cad
    couple_stl_preferences(app, quality=2)
    setter = app.SetUserPreferenceIntegerValue
    def corrupt(key, value):
        result = setter(key, value)
        if key == 'swSTLQuality' and value == 2:
            app.preferences['swSTLAngleTolerance'] = .99
        return result
    app.SetUserPreferenceIntegerValue = corrupt
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'mesh.stl'), deviation_mm=.02, angle_deg=15)
    assert caught.value.code == 'EXPORT_SETTINGS_RESTORE_FAILED'
    assert 'swSTLAngleTolerance' in caught.value.message
    assert caught.value.details['outcome_may_be_indeterminate'] is True


def test_native_export_cannot_report_success_if_it_changed_source_identity(cad, tmp_path):
    session, app, model = cad
    save = model.SaveAs3
    def rename(path, *args):
        result = save(path, *args)
        model.path = path
        return result
    model.SaveAs3 = rename
    with pytest.raises(CadError) as caught:
        d.export(session, str(tmp_path / 'mesh.step'))
    assert caught.value.code == 'EXPORT_SOURCE_IDENTITY_CHANGED'
    assert caught.value.details['outcome_may_be_indeterminate'] is True


def test_drawing_failure_closes_only_its_created_document_then_restores_source(cad, tmp_path):
    session, app, source = cad
    install_template(app, tmp_path, 3)
    create = app.NewDocument
    def new(*args):
        drawing = create(*args)
        drawing.views_ok = False
        return drawing
    app.NewDocument = new
    with pytest.raises(CadError) as caught:
        d.make_drawing(session, str(tmp_path / 'drawing.pdf'))
    assert caught.value.code == 'DRAWING_VIEWS_FAILED'
    assert app.ActiveDoc is source and session._model is source
    assert app.documents == [source] and session.rights(source)['editable']
    assert app.events[-3:] == [('forget', 'Created2'), ('close', 'Created2'), ('activate', 'Source')]


def test_drawing_restoration_failure_exposes_safe_actual_document_identity(cad, tmp_path):
    session, app, source = cad
    install_template(app, tmp_path, 3)
    foreign = Document(app, 'WrongSource', path=tmp_path / 'other.sldprt')
    app.activate_result = foreign
    with pytest.raises(CadError) as caught:
        d.make_drawing(session, str(tmp_path / 'drawing.pdf'))
    result = caught.value.result()
    assert result['code'] == 'DOCUMENT_RESTORATION_FAILED'
    assert result['checks']['returned_matches_source'] is False
    assert result['identity']['returned']['title'] == 'WrongSource'
    assert result['identity']['source']['title'] == 'Source'
    assert result['identity']['requested_path'] == source.path


def test_disconnected_document_diagnostics_do_not_mask_the_error():
    closed = SimpleNamespace(GetTitle=lambda: (_ for _ in ()).throw(RuntimeError('disconnected')),
                             GetPathName=lambda: 'readable-path', GetType=lambda: 1)
    evidence = d._identity_evidence(closed)
    assert 'disconnected' in evidence['title_error'] and evidence['path'] == 'readable-path'


def test_drawing_close_preserves_every_preexisting_hidden_document(cad, tmp_path):
    session, app, source = cad
    install_template(app, tmp_path, 3)
    app.close_hidden_documents = True
    foreign = Document(app, 'HiddenForeign', path=tmp_path / 'foreign.sldprt')
    app.documents.append(foreign)
    assert source.Visible is False and foreign.Visible is False
    d.make_drawing(session, str(tmp_path / 'drawing.pdf'))
    assert app.ActiveDoc is source and session._model is source
    assert not source.closed and not foreign.closed
    assert set(app.documents) == {source, foreign}
    assert source.Visible is False and foreign.Visible is False
    assert app.Visible is False


def test_close_preserves_other_hidden_documents_and_original_app_visibility(cad, tmp_path):
    session, app, target = cad
    app.close_hidden_documents = True
    foreign = Document(app, 'HiddenForeign', path=tmp_path / 'foreign.sldprt')
    app.documents.append(foreign)
    assert app.ActiveDoc is target
    d.close_part(session)
    assert target.closed and not foreign.closed
    assert app.documents == [foreign]
    assert foreign.Visible is False and app.Visible is False


def test_close_does_not_proceed_if_a_foreign_hidden_document_cannot_be_protected(cad):
    session, app, target = cad
    class UnshowableDocument(Document):
        @property
        def Visible(self):
            return False
        @Visible.setter
        def Visible(self, value):
            pass
    foreign = UnshowableDocument(app, 'HiddenForeign')
    app.documents.append(foreign)
    app.close_hidden_documents = True
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_UNVERIFIED'
    assert not target.closed and not foreign.closed
    assert not any(event[0] in {'close', 'forget'} for event in app.events)
    assert session.rights(target)['editable']


def test_close_preserves_visibility_when_native_close_raises(cad):
    session, app, target = cad
    foreign = Document(app, 'HiddenForeign')
    app.documents.append(foreign)
    def fail(title):
        assert foreign.Visible is True
        raise RuntimeError('native close rejected')
    app.CloseDoc = fail
    with pytest.raises(RuntimeError, match='native close rejected'):
        d.close_part(session)
    assert foreign.Visible is False and app.Visible is False
    assert not target.closed and not foreign.closed
    assert session.rights(target)['editable'] and session.rights(target)['opened']
    assert session._model is target


def test_hidden_user_controlled_close_uses_background_control_if_frame_is_unavailable(coupled_cad):
    session, app, target, foreign = coupled_cad
    # Demonstrate the native setter constraint so an uncoupled fake cannot make
    # a redundant Visible=False call look like a correct restoration.
    app._visible = True
    app.Visible = False
    assert app.Visible is True
    app.UserControlBackground = True
    assert app.UserControl is True and app.Visible is False
    app.visible_writes.clear()
    app.background_writes.clear()
    app.Frame = None
    d.close_part(session)
    assert target.closed and not foreign.closed and foreign.Visible is False
    assert app.Visible is False and app.UserControl is True
    assert app.background_writes == [True] and not app.visible_writes


def test_frame_protection_prevents_temporary_foreground_transition(coupled_cad):
    session, app, target, foreign = coupled_cad
    d.close_part(session)
    assert target.closed and not foreign.closed and foreign.Visible is False
    assert app.frame.writes == [True, False]
    assert app.frame.KeepInvisible is False
    assert app.foreground_transitions == []
    assert not app.background_writes and not app.visible_writes
    assert app.Visible is False and app.UserControl is True


def test_releasing_frame_restores_hidden_mode_through_background_control(coupled_cad):
    session, app, target, foreign = coupled_cad
    app.frame.show_when_released = True
    d.close_part(session)
    assert app.foreground_transitions == ['released frame']
    assert app.background_writes == [True]
    assert app.Visible is False and app.UserControl is True
    assert app.frame.KeepInvisible is False and foreign.Visible is False


def test_existing_invisible_frame_flag_is_preserved_without_redundant_setters(coupled_cad):
    session, app, target, foreign = coupled_cad
    app.frame._keep_invisible = True
    d.close_part(session)
    assert app.frame.KeepInvisible is True and not app.frame.writes
    assert not app.foreground_transitions and not app.background_writes


def test_failed_close_keeps_rights_and_coupled_background_state(coupled_cad):
    session, app, target, foreign = coupled_cad
    def refuse(title):
        assert app.frame.KeepInvisible and foreign.Visible
        raise RuntimeError('native refused the close')
    app.CloseDoc = refuse
    with pytest.raises(RuntimeError, match='native refused'):
        d.close_part(session)
    assert not target.closed and not foreign.closed
    assert session._model is target
    assert session.rights(target)['editable'] and session.rights(target)['opened']
    assert app.Visible is False and app.UserControl is True
    assert app.frame.KeepInvisible is False and foreign.Visible is False


def test_failed_background_restoration_is_reported_as_indeterminate(coupled_cad, ui_clock):
    session, app, target, foreign = coupled_cad
    app.Frame = None
    app.background_hiding_allowed = False
    app.visible_hiding_allowed = False
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_RESTORATION_FAILED'
    assert caught.value.details['outcome_may_be_indeterminate'] is True
    assert app.Visible is True and app.UserControl is True
    assert app.visible_writes == [False, False]
    assert app.background_writes == [True, False, True]
    assert ui_clock.now == pytest.approx(.25)


def test_background_restoration_waits_for_bounded_native_ui_settlement(cad, ui_clock):
    app = DelayedBackgroundApplication(ui_clock)
    session, target, foreign = background_session(app)
    d.close_part(session)
    assert target.closed and not foreign.closed
    assert app.Visible is False and app.UserControl is True
    assert app.background_writes == [True] and not app.visible_writes
    assert .06 <= ui_clock.now <= .25


def test_selected_background_mode_uses_explicit_visibility_fallback_without_dropping_control(cad, ui_clock):
    app = BackgroundModeWithoutHidingApplication()
    session, target, foreign = background_session(app)
    d.close_part(session)
    assert target.closed and not foreign.closed
    assert app.background_writes == [True] and app.visible_writes == [False]
    assert app.Visible is False and app.UserControl is True
    assert foreign.Visible is False and ui_clock.now == pytest.approx(.25)


def test_strict_native_hiding_releases_then_restores_control_without_waiting_or_closing(cad, ui_clock, monkeypatch):
    app = StrictControlVisibilityApplication()
    session, target, foreign = background_session(app)
    native_close = app.CloseDoc
    def close(title):
        assert app.UserControl is True
        return native_close(title)
    app.CloseDoc = close
    native_sleep = native_session.time.sleep
    def sleep(duration):
        assert app.UserControl is True, 'No wait is permitted while control is temporarily released.'
        native_sleep(duration)
    monkeypatch.setattr(native_session.time, 'sleep', sleep)
    d.close_part(session)
    assert target.closed and not foreign.closed
    assert app.control_events[-3:] == [('background', False, True), ('visible', False, False),
                                      ('background', True, False)]
    assert app.Visible is False and app.UserControl is True
    assert foreign.Visible is False and ui_clock.now == pytest.approx(.25)


def test_temporary_release_always_restores_control_if_visibility_setter_raises(cad, ui_clock):
    app = StrictControlVisibilityApplication()
    app.reject_visibility_while_uncontrolled = True
    session, target, foreign = background_session(app)
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_RESTORATION_FAILED'
    assert 'native visibility setter failed' in caught.value.message
    assert app.background_writes == [True, False, True]
    assert app.UserControl is True and not foreign.closed
    assert caught.value.details['outcome_may_be_indeterminate'] is True


def test_failed_control_restoration_is_verified_even_after_setter_exception(cad, ui_clock):
    app = StrictControlVisibilityApplication()
    app.reject_control_restoration = True
    session, target, foreign = background_session(app)
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_RESTORATION_FAILED'
    assert 'native control restoration failed' in caught.value.message
    assert 'user-control expected True, actual False' in caught.value.message
    assert app.Visible is False and app.UserControl is False
    assert not foreign.closed and caught.value.details['outcome_may_be_indeterminate'] is True


def test_final_document_visibility_is_checked_after_background_restoration(coupled_cad, monkeypatch):
    session, app, target, foreign = coupled_cad
    app.Frame = None
    original = CoupledApplication.UserControlBackground.fset
    def reveal_foreign(self, value):
        original(self, value)
        foreign._document_visible = True
    monkeypatch.setattr(CoupledApplication, 'UserControlBackground',
                        property(lambda self: self._user_control, reveal_foreign))
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_RESTORATION_FAILED'
    assert 'final document visibility' in caught.value.message


def test_final_frame_flag_is_checked_after_background_restoration(coupled_cad, monkeypatch):
    session, app, target, foreign = coupled_cad
    app.frame.show_when_released = True
    original = CoupledApplication.UserControlBackground.fset
    def restore_and_alter(self, value):
        original(self, value)
        self.frame._keep_invisible = True
    monkeypatch.setattr(CoupledApplication, 'UserControlBackground',
                        property(lambda self: self._user_control, restore_and_alter))
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'DOCUMENT_VISIBILITY_RESTORATION_FAILED'
    assert 'final frame visibility' in caught.value.message


ISO = (.7071, 0., -.7071, -.4082, .8165, -.4082, .5774, .5774, .5774, 0., 0., 0., 1., 0., 0., 0.)
FRONT = (1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0., 1., 0., 0., 0.)


def set_rights(session, model, *, editable, opened):
    session._documents_rights[:] = [{"model": model, "editable": editable, "opened": opened}]


def test_close_with_save_requires_edit_rights_not_just_ownership(cad):
    session, app, model = cad
    set_rights(session, model, editable=False, opened=True)
    with pytest.raises(CadError) as caught:
        d.close_part(session, save=True)
    assert caught.value.code == 'DOCUMENT_NOT_AUTHORIZED'
    assert model.save_calls == [] and not model.closed
    result = d.close_part(session, discard_changes=True)
    assert model.closed and result['saved'] is False


@pytest.mark.parametrize('flag', ['read_only', 'view_only'])
def test_close_with_save_refuses_a_read_only_or_view_only_document(cad, flag):
    session, app, model = cad
    set_rights(session, model, editable=True, opened=True)
    setattr(model, flag, True)
    with pytest.raises(CadError) as caught:
        d.close_part(session, save=True)
    assert caught.value.code == 'DOCUMENT_READ_ONLY'
    assert model.save_calls == [] and not model.closed


def test_close_with_save_and_edit_rights_saves_once_to_its_own_path(cad):
    session, app, model = cad
    set_rights(session, model, editable=True, opened=True)
    path = model.path
    result = d.close_part(session, save=True)
    assert [call[0] for call in model.save_calls] == [str(Path(path).resolve())]
    assert model.closed and result['saved'] is True


def test_save_part_over_its_own_file_requires_edit_rights(cad, tmp_path):
    session, app, model = cad
    own = model.path
    set_rights(session, model, editable=False, opened=True)
    with pytest.raises(CadError) as caught:
        d.save_part(session, own)
    assert caught.value.code == 'DOCUMENT_NOT_AUTHORIZED'
    assert model.save_calls == []
    copy = d.save_part(session, str(tmp_path / 'copy.sldprt'))
    assert copy['saved'] is True and copy['saved_as_copy'] is True
    assert [call[2] for call in model.save_calls] == [3]
    assert model.path == own and copy['document_path'] == own and model.dirty


def test_save_part_over_its_own_file_with_edit_rights_saves(cad):
    session, app, model = cad
    set_rights(session, model, editable=True, opened=True)
    result = d.save_part(session, model.path)
    assert result['saved'] is True and len(model.save_calls) == 1


def test_save_assembly_over_its_own_file_requires_edit_rights(cad, tmp_path):
    session, app, part = cad
    path = tmp_path / 'top.sldasm'
    path.write_bytes(b'saved assembly fixture')
    assembly = Document(app, 'Top', kind=2, path=path)
    app.documents.append(assembly)
    app.ActiveDoc = assembly
    session._model = assembly
    set_rights(session, assembly, editable=False, opened=True)
    with pytest.raises(CadError) as caught:
        d.save_assembly(session, str(path))
    assert caught.value.code == 'DOCUMENT_NOT_AUTHORIZED'
    assert assembly.save_calls == []


def test_standard_view_like_matches_only_starred_views_by_orientation():
    views = {'Front': ISO, '*Front': FRONT, '*Isométrique': ISO}
    seen = []
    def orientation_of(name):
        seen.append(name)
        return views[name]
    target = tuple(value + .0005 for value in ISO)
    assert d._standard_view_like(['Front', '*Front', '*Isométrique'], orientation_of, target) == '*Isométrique'
    assert 'Front' not in seen


def test_standard_view_like_without_a_match_is_a_typed_error():
    with pytest.raises(CadError) as caught:
        d._standard_view_like(['Front', '*Front'], lambda name: FRONT, ISO)
    assert caught.value.code == 'DRAWING_ISOMETRIC_UNAVAILABLE'


def test_drawing_uses_english_isometric_without_changing_the_source_view(cad, tmp_path):
    session, app, source = cad
    install_template(app, tmp_path, 3)
    result = d.make_drawing(session, str(tmp_path / 'drawing.pdf'))
    assert [event[2] for event in app.events if event[0] == 'model_view'] == ['*Isometric']
    assert source.named_view_calls == []
    assert result['isometric_view'] == '*Isometric' and result['source_view_changed'] is False


def test_drawing_finds_a_localized_isometric_by_orientation(cad, tmp_path):
    session, app, source = cad
    install_template(app, tmp_path, 3)
    source.view_names = ['*Front', '*Isométrique']
    source.view_ids = {7: ISO}
    source.orientations = {'*Front': FRONT, '*Isométrique': ISO}
    result = d.make_drawing(session, str(tmp_path / 'drawing.pdf'))
    assert source.named_view_calls[0] == ('', 7)
    assert set(source.named_view_calls[1:]) <= {('*Front', -1), ('*Isométrique', -1)}
    assert ('*Isométrique', -1) in source.named_view_calls
    assert [event[2] for event in app.events if event[0] == 'model_view'] == ['*Isométrique']
    assert result['isometric_view'] == '*Isométrique' and result['source_view_changed'] is True


class ComError(RuntimeError):
    def __init__(self, hresult):
        super().__init__(f'com_error({hresult})')
        self.hresult = hresult


@pytest.mark.parametrize('rights', [{'editable': False, 'opened': True}, {'editable': True, 'opened': False},
                                    {'editable': True, 'opened': True}])
def test_close_refuses_to_drop_unsaved_changes_of_a_document_it_did_not_create(cad, rights):
    session, app, model = cad
    set_rights(session, model, **rights)
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'UNSAVED_CHANGES_PRESENT'
    assert caught.value.details['mutation_started'] is False
    assert 'Source' in caught.value.message and 'save=true or discard_changes=true' in caught.value.message
    assert not model.closed and session._model is model and app.events == []
    result = d.close_part(session, discard_changes=True)
    assert model.closed and result['discarded_unsaved_changes'] is True


def test_close_of_a_clean_document_reports_that_nothing_was_discarded(cad):
    session, app, model = cad
    set_rights(session, model, editable=False, opened=True)
    model.dirty = False
    result = d.close_part(session)
    assert result['discarded_unsaved_changes'] is False and result['still_referenced'] is False


def test_close_after_saving_discards_nothing(cad):
    session, app, model = cad
    set_rights(session, model, editable=True, opened=True)
    result = d.close_part(session, save=True)
    assert result['saved'] is True and result['discarded_unsaved_changes'] is False


@pytest.mark.parametrize('arguments', [{'save': True, 'discard_changes': True}, {'discard_changes': 1}])
def test_close_rejects_contradictory_or_untyped_arguments(cad, arguments):
    session, app, model = cad
    with pytest.raises(CadError) as caught:
        d.close_part(session, **arguments)
    assert caught.value.code == 'INVALID_ARGUMENT' and not model.closed and not model.save_calls


@pytest.mark.parametrize('kind,function', [(1, d.new_part), (2, d.new_assembly)])
def test_a_document_the_server_created_closes_without_asking(cad, tmp_path, kind, function):
    session, app, original = cad
    install_template(app, tmp_path, kind)
    function(session)
    created = session._model
    assert session.rights(created)['created'] is True
    result = d.close_part(session)
    assert created.closed and result['discarded_unsaved_changes'] is True


def test_rights_without_a_created_key_report_false_and_created_is_kept(cad):
    session, app, model = cad
    set_rights(session, model, editable=True, opened=True)
    assert session.rights(model)['created'] is False
    session.remember(model, created=True)
    session.remember(model)
    assert session.rights(model)['created'] is True
    assert session.rights(Document(app, 'Other')) == {'editable': False, 'opened': False, 'created': False}


def install_import(session, app, monkeypatch, mass):
    app.GetImportFileData = lambda path: None
    def load(path, arguments, data, errors):
        model = Document(app, f'Import{len(app.documents)}')
        app.documents.append(model)
        app.ActiveDoc = model
        return model, 0
    app.LoadFile4 = load
    monkeypatch.setattr(session, 'get_mass_properties', mass, raising=False)


def test_surface_only_import_succeeds_with_a_measurement_warning(cad, tmp_path, monkeypatch):
    session, app, original = cad
    def no_solids():
        raise CadError('NO_SOLID_GEOMETRY', 'no positive solid volume')
    install_import(session, app, monkeypatch, no_solids)
    path = tmp_path / 'surfaces.step'
    path.write_bytes(b'surface fixture')
    result = d.open_part(session, str(path))
    assert result['ok'] is True and 'no positive solid volume' in result['measurement_warning']
    assert result['title'] == 'Import1' and session._model is app.ActiveDoc
    assert session.rights(session._model)['created'] is True
    assert d.close_part(session)['discarded_unsaved_changes'] is True


def test_import_still_reports_an_unrelated_measurement_failure(cad, tmp_path, monkeypatch):
    session, app, original = cad
    def broken():
        raise CadError('NATIVE_BINDING_UNAVAILABLE', 'no metadata')
    install_import(session, app, monkeypatch, broken)
    path = tmp_path / 'part.step'
    path.write_bytes(b'fixture')
    with pytest.raises(CadError, match='NATIVE_BINDING_UNAVAILABLE'):
        d.open_part(session, str(path))


def test_save_as_with_edit_rights_moves_the_document_to_the_new_file(cad, tmp_path):
    session, app, model = cad
    result = d.save_part(session, str(tmp_path / 'next.sldprt'))
    assert [call[1:] for call in model.save_calls] == [(0, 1)]
    assert result['saved_as_copy'] is False and result['document_path'] == model.path == result['path']


def test_save_assembly_without_edit_rights_writes_a_copy(cad, tmp_path):
    session, app, part = cad
    path = tmp_path / 'top.sldasm'
    path.write_bytes(b'saved assembly fixture')
    assembly = Document(app, 'Top', kind=2, path=path)
    app.documents.append(assembly)
    app.ActiveDoc = session._model = assembly
    result = d.save_assembly(session, str(tmp_path / 'copy.sldasm'))
    assert result['saved_as_copy'] is True and result['document_path'] == assembly.path == str(path)
    assert [call[2] for call in assembly.save_calls] == [3]


def test_copy_that_moved_the_user_document_is_not_a_success(cad, tmp_path):
    session, app, model = cad
    set_rights(session, model, editable=False, opened=False)
    save = model.SaveAs3
    model.SaveAs3 = lambda path, version, options: save(path, version, 1)
    with pytest.raises(CadError) as caught:
        d.save_part(session, str(tmp_path / 'copy.sldprt'))
    assert caught.value.code == 'NATIVE_SAVE_UNVERIFIED'
    assert caught.value.details['outcome_may_be_indeterminate'] is True


class HiddenComponent(Document):
    """Counts native window writes, as each one may open a window."""
    def __init__(self, *args, **kwargs):
        self.visible_writes = []
        super().__init__(*args, **kwargs)
        self.visible_writes.clear()

    @property
    def Visible(self):
        self._live()
        return self._shown

    @Visible.setter
    def Visible(self, value):
        self.visible_writes.append(bool(value))
        self._shown = bool(value)


def test_close_of_a_component_leaves_the_assembly_and_its_hidden_parts_alone(cad, tmp_path):
    session, app, source = cad
    assembly = Document(app, 'Top', kind=2, path=tmp_path / 'top.sldasm')
    assembly.Visible = True
    parts = [HiddenComponent(app, f'Part{i}', path=tmp_path / f'part{i}.sldprt') for i in range(5)]
    foreign = HiddenComponent(app, 'Foreign', path=tmp_path / 'foreign.sldprt')
    # SOLIDWORKS may spell a component's path in another case, which only Windows ignores.
    spell = str.upper if os.name == 'nt' else str
    assembly.GetComponents = lambda top_only: tuple(
        SimpleNamespace(GetPathName=lambda path=part.path: spell(path), GetModelDoc2=lambda part=part: part)
        for part in parts)
    app.documents = [assembly, *parts, foreign]
    target = app.ActiveDoc = session._model = parts[0]
    target.dirty = False
    set_rights(session, target, editable=True, opened=False)
    def close(title):
        app.events.append(('close', title))
        target._shown = False
        app.ActiveDoc = assembly
    app.CloseDoc = close
    result = d.close_part(session)
    assert result['ok'] is True and result['still_referenced'] is True
    assert result['discarded_unsaved_changes'] is False
    assert all(part.visible_writes == [] for part in parts)
    assert foreign.visible_writes == [True, False]


def use(assembly, *documents, loaded=True):
    # A suppressed or lightweight component has a path and no model.
    assembly.GetComponents = lambda top_only: tuple(
        SimpleNamespace(GetPathName=lambda path=document.path: path,
                        GetModelDoc2=lambda document=document: document if loaded else None) for document in documents)


def show(drawing, *documents):
    # The first view of a sheet is the sheet itself.
    views = [SimpleNamespace(ReferencedDocument=document) for document in (None, *documents)]
    drawing.GetViews = lambda: (tuple(views),)


def held(app):
    """Paths of the documents that the open assemblies and drawings of a fake SOLIDWORKS keep loaded."""
    paths, pending = set(), [document for document in app.documents if document.Visible]
    while pending:
        document = pending.pop()
        models = ([component.GetModelDoc2() for component in document.GetComponents(False)] if document.kind == 2 else
                  [view.ReferencedDocument for sheet in document.GetViews() for view in sheet] if document.kind == 3 else [])
        for model in models:
            if model is not None and model.path not in paths:
                paths.add(model.path)
                pending.append(model)
    return paths


@pytest.fixture
def two_assemblies(cad, tmp_path):
    """Top uses Part0 and Sub with Part1 and Part2; Other, open as well, uses Part2; Foreign belongs to neither."""
    session, app, source = cad
    parts = [HiddenComponent(app, f'Part{i}', path=tmp_path / f'part{i}.sldprt') for i in range(3)]
    sub = HiddenComponent(app, 'Sub', kind=2, path=tmp_path / 'sub.sldasm')
    foreign = HiddenComponent(app, 'Foreign', path=tmp_path / 'foreign.sldprt')
    top, other = (Document(app, name, kind=2, path=tmp_path / f'{name}.sldasm') for name in ('Top', 'Other'))
    use(top, *parts, sub)
    use(sub, *parts[1:])
    use(other, parts[2])
    for document in (top, other):
        document.Visible, document.dirty = True, False
    for document in (*parts, sub, foreign):
        document.dirty = False
    app.documents = [top, other, *parts, sub, foreign]

    def close(title):
        # Like SOLIDWORKS: hidden documents that no open assembly or drawing holds close along.
        app.events.append(('close', title))
        target = next(document for document in app.documents if document.title == title)
        if isinstance(target, HiddenComponent):
            target._shown = False
        else:
            target.Visible = False
        used = held(app)
        for document in [document for document in app.documents if not document.Visible and document.path not in used]:
            app.documents.remove(document)
            document.closed = True
        app.ActiveDoc = app.documents[0] if app.documents else None
    app.CloseDoc = close
    app.ActiveDoc = session._model = top
    session._documents_rights.clear()
    session.remember(top, opened=True)
    session.remember(parts[0], editable=True, opened=True)
    return session, app, SimpleNamespace(top=top, other=other, parts=parts, sub=sub, foreign=foreign)


def test_closing_an_assembly_releases_the_hidden_parts_that_only_it_uses(two_assemblies):
    session, app, docs = two_assemblies
    result = d.close_part(session)
    assert result['ok'] is True and result['still_referenced'] is False
    assert app.documents == [docs.other, docs.parts[2], docs.foreign]
    # Showing a part opens a window, so only the document that needs protection is shown.
    assert all(document.visible_writes == [] for document in (*docs.parts, docs.sub))
    assert docs.foreign.visible_writes == [True, False]
    assert session._documents_rights == []


@pytest.mark.parametrize('created, save', [(False, False), (True, False), (False, True)])
def test_closing_an_assembly_asks_before_it_drops_changes_of_its_parts(two_assemblies, monkeypatch, created, save):
    session, app, docs = two_assemblies
    session.remember(docs.top, editable=True)
    if created:  # The user may have edited a part that the server made.
        session.remember(docs.parts[1], editable=True, created=True)
    monkeypatch.setattr(d, '_save_native', lambda *args, **options: app.events.append('save'))
    docs.parts[1].dirty = docs.parts[2].dirty = True  # Other keeps Part2, so nothing is lost there.
    before = list(app.documents)
    with pytest.raises(CadError) as caught:
        d.close_part(session, save=save)
    assert caught.value.code == 'UNSAVED_CHANGES_PRESENT' and caught.value.details['documents'] == ['Part1']
    assert caught.value.details['mutation_started'] is False
    assert app.documents == before and not app.events and docs.foreign.visible_writes == []
    result = d.close_part(session, discard_changes=True)
    assert result['discarded_unsaved_changes'] is True and result['discarded_documents'] == ['Part1']
    assert docs.top.closed and docs.parts[1].closed and not docs.parts[2].closed


@pytest.mark.parametrize('created', [False, True])
def test_a_changed_document_names_its_changed_parts_before_anything_is_dropped(two_assemblies, created):
    session, app, docs = two_assemblies
    session.remember(docs.top, editable=True, created=created)
    docs.top.dirty = docs.parts[1].dirty = True
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.code == 'UNSAVED_CHANGES_PRESENT' and caught.value.details['documents'] == ['Part1']
    assert 'Part1' in caught.value.message and ("'Top' has unsaved" in caught.value.message) is not created
    assert not app.events and not docs.top.closed


@pytest.mark.parametrize('owner', ['Top', 'Sub'])
def test_changes_of_a_virtual_part_belong_to_its_assembly(two_assemblies, tmp_path, monkeypatch, owner):
    session, app, docs = two_assemblies
    session.remember(docs.top, editable=True)
    monkeypatch.setattr(d, '_save_native', lambda model, *args, **options: app.events.append(f'save {model.title}'))
    # SOLIDWORKS keeps such a part in a temporary folder, stores it in the assembly file and marks both as changed.
    virtual = HiddenComponent(app, f'Pin^{owner}', path=tmp_path / 'VC~~' / owner / f'Pin^{owner}.SLDPRT')
    assembly = docs.top if owner == 'Top' else docs.sub
    use(docs.top, *docs.parts, docs.sub, virtual)
    app.documents.append(virtual)
    assembly.dirty = True
    assert virtual.dirty
    if owner == 'Top':
        assert 'discarded_documents' not in d.close_part(session, save=True) and 'save Top' in app.events
        assert virtual.closed
    else:
        with pytest.raises(CadError) as caught:
            d.close_part(session, save=True)
        assert caught.value.details['documents'] == ['Sub'] and not app.events


def test_an_assembly_shown_by_an_open_drawing_keeps_its_parts(two_assemblies, tmp_path):
    session, app, docs = two_assemblies
    drawing = Document(app, 'Sheet', kind=3, path=tmp_path / 'sheet.slddrw')
    drawing.Visible, drawing.dirty = True, False
    show(drawing, docs.top)
    app.documents.append(drawing)
    docs.parts[1].dirty = True
    result = d.close_part(session)
    assert result['still_referenced'] is True and result['discarded_unsaved_changes'] is False
    assert 'discarded_documents' not in result
    assert not any(document.closed for document in (docs.top, *docs.parts, docs.sub))
    assert all(document.visible_writes == [] for document in (*docs.parts, docs.sub))
    assert session.rights(docs.parts[0])['editable'] is True


def test_a_component_without_its_model_keeps_no_part_loaded(two_assemblies):
    session, app, docs = two_assemblies
    use(docs.other, docs.parts[2], loaded=False)
    docs.parts[2].dirty = True
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.details['documents'] == ['Part2']
    assert d.close_part(session, discard_changes=True)['discarded_documents'] == ['Part2']
    assert app.documents == [docs.other, docs.foreign]


def test_an_open_drawing_keeps_the_documents_it_shows(two_assemblies, tmp_path):
    session, app, docs = two_assemblies
    drawing = Document(app, 'Sheet', kind=3, path=tmp_path / 'sheet.slddrw')
    drawing.Visible, drawing.dirty = True, False
    show(drawing, docs.parts[0], docs.sub)
    app.documents.append(drawing)
    for part in docs.parts:
        part.dirty = True
    result = d.close_part(session)
    assert result['ok'] is True and result['discarded_unsaved_changes'] is False and 'discarded_documents' not in result
    assert not any(document.closed for document in (*docs.parts, docs.sub))
    assert all(document.visible_writes == [] for document in (*docs.parts, docs.sub))
    assert session.rights(docs.parts[0])['editable'] is True
    app.ActiveDoc = session._model = drawing
    session.remember(drawing, opened=True)
    with pytest.raises(CadError) as caught:
        d.close_part(session)
    assert caught.value.details['documents'] == ['Part0', 'Part1']
    assert d.close_part(session, discard_changes=True)['discarded_documents'] == ['Part0', 'Part1']
    assert app.documents == [docs.other, docs.parts[2], docs.foreign]


def test_a_part_shown_by_an_open_drawing_closes_its_window_only(two_assemblies, tmp_path):
    session, app, docs = two_assemblies
    drawing = Document(app, 'Sheet', kind=3, path=tmp_path / 'sheet.slddrw')
    part = Document(app, 'Alone', path=tmp_path / 'alone.sldprt')
    drawing.Visible = part.Visible = True
    drawing.dirty = part.dirty = False
    show(drawing, part)
    app.documents += [drawing, part]
    app.ActiveDoc = session._model = part
    session.remember(part, opened=True)
    assert d.close_part(session)['still_referenced'] is True and not part.closed


def test_a_failed_close_leaves_the_assembly_with_its_rights(two_assemblies, monkeypatch):
    session, app, docs = two_assemblies
    forget = session.forget

    def fail(document):
        if document is docs.parts[0]:
            raise RuntimeError('native identity failure')
        forget(document)
    monkeypatch.setattr(session, 'forget', fail)
    with pytest.raises(RuntimeError, match='identity'):
        d.close_part(session)
    assert ('close', 'Top') not in app.events and session.rights(docs.top)['opened'] is True
    assert session.rights(docs.parts[0])['editable'] is True


def test_a_part_that_only_an_assembly_held_is_opened_by_the_session(two_assemblies):
    session, app, docs = two_assemblies
    part = docs.parts[1]
    Path(part.path).write_bytes(b'fixture')
    app.open_result = (part, 0, 0)

    def activate(title, *rest):
        part._shown, app.ActiveDoc = True, part
        return part, 0
    app.ActivateDoc3 = activate
    result = d.open_part(session, str(part.path))
    # Its window is new, so the session may close it again.
    assert result['document']['opened_by_session'] is True and session._model is part

    def close(title):
        part._shown, app.ActiveDoc = False, docs.top
    app.CloseDoc = close
    assert d.close_part(session)['still_referenced'] is True


@pytest.mark.parametrize('writes_target', [False, True])
def test_component_export_lists_new_and_rewritten_files_only(cad, tmp_path, writes_target):
    session, app, model = cad
    folder = tmp_path / 'out'
    folder.mkdir()
    untouched = folder / 'old.stl'
    untouched.write_bytes(b'older export')
    runs = []
    def export_components(path, version, options):
        runs.append(path)
        names = ['Top - Pin-1.stl', 'Top - Plate-1.stl', *(['Top.stl'] if writes_target else [])]
        for name in names:
            (folder / name).write_bytes(b'x' * (10 + len(runs)))
        return 0
    model.SaveAs3 = export_components
    expected = {'Top - Pin-1.stl', 'Top - Plate-1.stl', *(['Top.stl'] if writes_target else [])}
    for _ in range(2):
        result = d.export(session, str(folder / 'Top.stl'), per_component=True)
        assert {Path(item['path']).name for item in result['files']} == expected
    model.SaveAs3 = lambda *args: 0
    with pytest.raises(CadError) as caught:
        d.export(session, str(folder / 'Top.stl'), per_component=True)
    assert caught.value.code == 'NATIVE_FILE_OUTPUT_MISSING'


def status_app(app):
    app.RevisionNumber = lambda: '34.0'
    app.GetProcessID = lambda: 4711


@pytest.mark.parametrize('proxy', ['raises', 'readable', 'plain_error'])
def test_status_reports_and_forgets_a_target_the_user_closed(cad, tmp_path, proxy):
    session, app, model = cad
    status_app(app)
    other = Document(app, 'Other', path=tmp_path / 'other.sldprt')
    app.documents = [other]
    app.ActiveDoc = other
    if proxy == 'raises':
        def gone():
            raise ComError(-2147417848)
        model.GetTitle = gone
    elif proxy == 'plain_error':
        model.closed = True
    result = d.get_status(session)
    assert result['ok'] is True and result['target_lost'] is True and result['current_part'] is None
    assert result['active_document']['title'] == 'Other'
    assert session._model is None and session._documents_rights == []
    again = d.get_status(session)
    assert 'target_lost' not in again and again['current_part'] is None


def test_status_does_not_forget_a_target_while_solidworks_is_busy(cad):
    session, app, model = cad
    status_app(app)
    def busy(*args):
        raise ComError(-2147418111)
    model.GetTitle = app.GetDocuments = busy
    with pytest.raises(ComError):
        d.get_status(session)
    assert session._model is model


def test_status_names_the_process_and_recorded_runtime_errors(cad, monkeypatch):
    from solidworks_mcp_pro.native import message_filter
    session, app, model = cad
    status_app(app)
    monkeypatch.setattr(message_filter, 'last_install_error', None)
    clean = d.get_status(session)
    assert clean['process_id'] == 4711 and clean['current_part'] == 'Source' and 'warnings' not in clean
    session.preference_restore_error = 'toggle refused'
    monkeypatch.setattr(message_filter, 'last_install_error', 'OSError: filter')
    warnings = d.get_status(session)['warnings']
    assert len(warnings) == 2 and 'toggle refused' in warnings[0] and 'OSError: filter' in warnings[1]


def rebuildable(app, model, *, broken, rebuilt=True):
    feature = SimpleNamespace(Name='Base', GetTypeName2=lambda: 'Boss', GetNextFeature=lambda: None,
                              GetFirstSubFeature=lambda: None, GetErrorCode2=lambda: (5 if broken else 0, False))
    model.FirstFeature = lambda: feature
    model.GetActiveSketch2 = lambda: None
    model.IsEditingSelf = lambda: True
    model.ForceRebuild3 = lambda top_only: rebuilt
    model.undone = []
    model.EditUndo2 = model.undone.append
    app.RevisionNumber = lambda: '34.0'


def test_rebuild_reports_broken_features_without_undoing_anything(cad):
    from solidworks_mcp_pro.validation import validate_result
    session, app, model = cad
    rebuildable(app, model, broken=True)
    session._topology_cache = {'stale': object()}
    result = session.invoke('rebuild', {})
    broken = [{'name': 'Base', 'native_code': 5}]
    assert result['ok'] is True and result['rebuild_ok'] is True and result['broken_features'] == broken
    assert model.undone == [] and session._topology_cache == {}
    judged = validate_result(result)
    assert judged['ok'] is False and judged['error_code'] == 'CAD_POSTCONDITION_FAILED'
    assert judged['broken_features'] == broken


def test_rebuild_still_needs_edit_rights(cad):
    session, app, model = cad
    rebuildable(app, model, broken=False)
    set_rights(session, model, editable=False, opened=True)
    model.ForceRebuild3 = lambda top_only: pytest.fail('must not rebuild')
    assert session.invoke('rebuild', {})['code'] == 'DOCUMENT_NOT_AUTHORIZED'


class PropertyManager:
    def __init__(self, values):
        self.values = dict(values)
        self.calls, self.stuck, self.undeletable = [], set(), set()

    def GetNames(self):
        return tuple(self.values) or None

    def GetType2(self, name):
        return 30

    def Get6(self, name, cached, *out):
        self.calls.append(('get', name, cached))
        if name not in self.values:
            return 1, '', '', False, False
        return 0, self.values[name], self.values[name].replace('"SW-Mass"', '1.5'), True, False

    def Add3(self, name, kind, value, overwrite):
        self.calls.append(('add', name, kind, value, overwrite))
        self.values[name] = 'other' if name in self.stuck and value != 'old' else value
        return 0

    def Delete2(self, name):
        self.calls.append(('delete', name))
        if name in self.undeletable:
            return 2
        del self.values[name]
        return 0


@pytest.fixture
def properties(cad):
    session, app, model = cad
    managers = {'': PropertyManager({'PartNo': 'old', 'Weight': '"SW-Mass"'}), 'Small': PropertyManager({})}
    rebuildable(app, model, broken=False)
    model.Extension = SimpleNamespace(CustomPropertyManager=managers.__getitem__)
    model.GetConfigurationNames = lambda: ('Default', 'Small')
    model.GetActiveConfiguration = lambda: SimpleNamespace(Name='Default')
    return session, model, managers


def test_properties_are_read_without_edit_rights(properties):
    session, model, managers = properties
    set_rights(session, model, editable=False, opened=True)
    result = session.invoke('custom_properties', {})
    assert result['ok'] and result['configuration'] == '' and result['count'] == 2
    assert result['properties'][1] == {'name': 'Weight', 'value': '"SW-Mass"', 'resolved': '1.5'}
    for arguments in ({'action': 'set', 'properties': {'A': 'b'}}, {'action': 'delete', 'names': ['PartNo']}):
        assert session.invoke('custom_properties', arguments)['code'] == 'DOCUMENT_NOT_AUTHORIZED'
    assert not any(call[0] != 'get' for call in managers[''].calls)


def test_properties_are_set_as_text_and_read_back(properties):
    session, model, managers = properties
    result = session.invoke('custom_properties', {
        'action': 'set', 'properties': {'Malzeme': 'Çelik', 'Adet': 4, 'Oran': 2.5, 'Onay': True, 'partno': 'P-1'}})
    assert result['ok'], result
    assert managers[''].values == {'PartNo': 'P-1', 'Weight': '"SW-Mass"', 'Malzeme': 'Çelik', 'Adet': '4',
                                   'Oran': '2.5', 'Onay': 'Yes'}
    assert ('add', 'Malzeme', 30, 'Çelik', 2) in managers[''].calls
    assert result['changed'][0] == {'name': 'Malzeme', 'value': 'Çelik', 'previous': None}
    assert result['changed'][4] == {'name': 'PartNo', 'value': 'P-1', 'previous': 'old'}
    named = session.invoke('custom_properties', {'action': 'set', 'configuration': 'Small', 'properties': {'A': 'b'}})
    assert named['ok'] and managers['Small'].values == {'A': 'b'} and ('get', 'A', True) in managers['Small'].calls


def test_a_property_that_is_not_retained_restores_the_whole_call(properties):
    session, model, managers = properties
    managers[''].stuck.add('Rev')
    result = session.invoke('custom_properties', {
        'action': 'set', 'properties': {'PartNo': 'new', 'Malzeme': 'Çelik', 'Rev': 'B'}})
    assert result['code'] == 'PROPERTY_NOT_RETAINED' and result['rollback'] == {'attempted': True, 'verified': True}
    assert managers[''].values == {'PartNo': 'old', 'Weight': '"SW-Mass"'}


def test_properties_are_deleted_all_or_none(properties):
    session, model, managers = properties
    missing = session.invoke('custom_properties', {'action': 'delete', 'names': ['PartNo', 'Nope']})
    assert missing['code'] == 'PROPERTY_NOT_FOUND' and missing['missing'] == ['Nope']
    managers[''].undeletable.add('Weight')
    kept = session.invoke('custom_properties', {'action': 'delete', 'names': ['PartNo', 'Weight']})
    assert kept['code'] == 'PROPERTY_DELETE_FAILED' and kept['rollback']['verified']
    assert managers[''].values == {'PartNo': 'old', 'Weight': '"SW-Mass"'}
    assert session.invoke('custom_properties', {'action': 'delete', 'names': ['partno']})['deleted'] == [
        {'name': 'PartNo', 'previous': 'old'}]


def test_unknown_configuration_is_named(properties):
    session, model, managers = properties
    result = session.invoke('custom_properties', {'configuration': 'Huge'})
    assert result['code'] == 'CONFIGURATION_NOT_FOUND' and result['available'] == ['Default', 'Small']


@pytest.mark.parametrize('arguments', [
    {'action': 'list'}, {'action': 'set'}, {'action': 'set', 'properties': {}}, {'action': 'set', 'properties': {'a': None}},
    {'action': 'set', 'properties': {'a': '1', 'A': '2'}}, {'action': 'set', 'properties': {' ': '1'}},
    {'action': 'set', 'properties': {'a': float('nan')}}, {'action': 'set', 'properties': {'a': '1'}, 'names': ['a']},
    {'action': 'delete'}, {'action': 'delete', 'names': []}, {'action': 'get', 'properties': {'a': '1'}},
    {'action': 'set', 'properties': {str(i): '' for i in range(65)}}, {'configuration': None}])
def test_property_arguments_are_checked_before_com(arguments):
    with pytest.raises(CadError) as caught:
        d.custom_properties(None, **arguments)
    assert caught.value.code == 'INVALID_ARGUMENT'
