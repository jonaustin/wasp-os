# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijnen

"""On-demand entries: load on open, release on close, recover on failure.

These tests drive the real :py:class:`wasp.Manager` on the fake hardware of
``test_lifecycle`` with fixture apps in a temporary package.  The fixture
apps record events and weak references through a tracker module that holds
no app object; this lets the tests prove the module is not imported before
opening, that each open constructs and foregrounds once, that closing
backgrounds once and releases the instance, class and module over repeated
cycles, that a module shared with another app is not evicted, and that a
failed open releases what it loaded, returns to the watch face and can be
retried.
"""

import gc
import importlib
import sys
import types

import pytest

import icons
import appregistry
import wasp
from test_lifecycle import launch_via_launcher, reboot, start_watch


class FixtureHang(Exception):
    """Stands in for the watchdog's Hang, which must not be recovered."""


def _app_source(name, cls, display, value, extra=''):
    return (
        "import sys\n"
        "import weakref\n"
        "import wasp\n"
        "import od_events\n"
        "from od_plugin.shared import bump\n"
        "\n"
        "od_events.log.append('import:{name}')\n"
        "od_events.refs.append(\n"
        "    ('module:{name}', weakref.ref(sys.modules[__name__])))\n"
        "{extra}"
        "\n"
        "class {cls}():\n"
        "    ON_DEMAND = True\n"
        "    NAME = '{display}'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        od_events.log.append('construct:{name}')\n"
        "        od_events.refs.append(\n"
        "            ('instance:{name}', weakref.ref(self)))\n"
        "        od_events.refs.append(\n"
        "            ('class:{name}', weakref.ref(type(self))))\n"
        "        self.value = {value}\n"
        "\n"
        "    def foreground(self):\n"
        "        od_events.log.append('foreground:{name}')\n"
        "        wasp.system.request_event(wasp.EventType.TOUCH)\n"
        "        wasp.system.request_tick(1000)\n"
        "\n"
        "    def background(self):\n"
        "        od_events.log.append('background:{name}')\n"
        "\n"
        "    def work(self):\n"
        "        return bump(self.value)\n"
    ).format(extra=extra, name=name, cls=cls, display=display, value=value)


_FAILURE_REQUEST = (
    "        wasp.system.request_event(wasp.EventMask.TOUCH)\n"
    "        wasp.system.request_tick(250)\n")


def _failure_source(name, cls, display, stage, value=1):
    """A fixture app that fails at the requested stage.

    The failure requests a distinct event mask and tick period before
    raising, so recovery has to clear them rather than leave them behind.
    ``od_events.make_error`` is set by each test to the exception class or
    factory to raise.
    """
    header = (
        "import sys\n"
        "import weakref\n"
        "import wasp\n"
        "import od_events\n"
        "\n"
        "od_events.log.append('import:{name}')\n"
        "od_events.refs.append(\n"
        "    ('module:{name}', weakref.ref(sys.modules[__name__])))\n"
        .format(name=name))
    if stage == 'import':
        return header + (
            "wasp.system.request_event(wasp.EventMask.TOUCH)\n"
            "wasp.system.request_tick(250)\n"
            "raise od_events.make_error()\n")
    return header + (
        "\n"
        "class {cls}():\n"
        "    ON_DEMAND = True\n"
        "    NAME = '{display}'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        od_events.log.append('construct:{name}')\n"
        "        od_events.refs.append(\n"
        "            ('instance:{name}', weakref.ref(self)))\n"
        "        od_events.refs.append(\n"
        "            ('class:{name}', weakref.ref(type(self))))\n"
        .format(cls=cls, display=display, name=name) +
        (_FAILURE_REQUEST + "        raise od_events.make_error()\n"
         if stage == 'construct' else
         "        self.value = {}\n".format(value)) +
        "\n"
        "    def foreground(self):\n"
        "        od_events.log.append('foreground:{name}')\n"
        .format(name=name) +
        (_FAILURE_REQUEST + "        raise od_events.make_error()\n"
         if stage == 'foreground' else "        pass\n") +
        "\n"
        "    def background(self):\n"
        "        od_events.log.append('background:{name}')\n"
        "\n"
        "od_events.refs.append(\n"
        "    ('class:{cls}', weakref.ref({cls})))\n".format(
            name=name, cls=cls))


def _transient_source(name, cls, display, value=1):
    """A fixture app that fails while a test counter says it should."""
    return (
        "import sys\n"
        "import weakref\n"
        "import wasp\n"
        "import od_events\n"
        "\n"
        "od_events.log.append('import:{name}')\n"
        "od_events.refs.append(\n"
        "    ('module:{name}', weakref.ref(sys.modules[__name__])))\n"
        "\n"
        "class {cls}():\n"
        "    ON_DEMAND = True\n"
        "    NAME = '{display}'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        od_events.log.append('construct:{name}')\n"
        "        od_events.refs.append(\n"
        "            ('instance:{name}', weakref.ref(self)))\n"
        "        od_events.refs.append(\n"
        "            ('class:{name}', weakref.ref(type(self))))\n"
        "        if getattr(od_events, 'transient_fail', 0) > 0:\n"
        "            od_events.transient_fail -= 1\n"
        "            wasp.system.request_event(wasp.EventMask.TOUCH)\n"
        "            wasp.system.request_tick(250)\n"
        "            raise MemoryError('transient')\n"
        "        self.value = {value}\n"
        "\n"
        "    def foreground(self):\n"
        "        od_events.log.append('foreground:{name}')\n"
        "        wasp.system.request_event(wasp.EventMask.TOUCH)\n"
        "        wasp.system.request_tick(1000)\n"
        "\n"
        "    def background(self):\n"
        "        od_events.log.append('background:{name}')\n"
        "\n"
        "od_events.refs.append(\n"
        "    ('class:{cls}', weakref.ref({cls})))\n".format(
            name=name, cls=cls, display=display, value=value))


def _background_error_source(name, cls, display):
    """Foreground fails ordinarily, then background() raises a fatal error."""
    return (
        "import sys\n"
        "import weakref\n"
        "import wasp\n"
        "import od_events\n"
        "\n"
        "od_events.log.append('import:{name}')\n"
        "od_events.refs.append(\n"
        "    ('module:{name}', weakref.ref(sys.modules[__name__])))\n"
        "\n"
        "class {cls}():\n"
        "    ON_DEMAND = True\n"
        "    NAME = '{display}'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        od_events.log.append('construct:{name}')\n"
        "        od_events.refs.append(\n"
        "            ('instance:{name}', weakref.ref(self)))\n"
        "        od_events.refs.append(\n"
        "            ('class:{name}', weakref.ref(type(self))))\n"
        "        self.value = 1\n"
        "\n"
        "    def foreground(self):\n"
        "        od_events.log.append('foreground:{name}')\n"
        "        wasp.system.request_event(wasp.EventMask.TOUCH)\n"
        "        wasp.system.request_tick(250)\n"
        "        raise MemoryError('foreground')\n"
        "\n"
        "    def background(self):\n"
        "        od_events.log.append('background:{name}')\n"
        "        raise od_events.background_error()\n"
        "\n"
        "od_events.refs.append(\n"
        "    ('class:{cls}', weakref.ref({cls})))\n".format(
            name=name, cls=cls, display=display))


@pytest.fixture
def events(monkeypatch):
    """Event log, weak references and error factories shared by fixtures."""
    mod = types.ModuleType('od_events')
    mod.log = []
    mod.refs = []
    mod.import_checks = []
    mod.make_error = MemoryError
    mod.background_error = MemoryError
    mod.transient_fail = 0
    monkeypatch.setitem(sys.modules, 'od_events', mod)
    return mod


@pytest.fixture
def plugin_pkg(tmp_path, monkeypatch):
    """A package with fixture apps and a shared helper module."""
    pkg = tmp_path / 'od_plugin'
    pkg.mkdir()
    (pkg / '__init__.py').write_text('')
    (pkg / 'shared.py').write_text(
        'VALUE = 7\n'
        'def bump(x):\n'
        '    return x + VALUE\n')
    (pkg / 'alpha.py').write_text(
        _app_source('alpha', 'AlphaApp', 'Alpha', 1))
    beta_extra = (
        "alive = [n for n, r in od_events.refs\n"
        "         if n.endswith(':alpha') and r() is not None]\n"
        "od_events.import_checks.append(('beta', alive))\n")
    (pkg / 'beta.py').write_text(
        _app_source('beta', 'BetaApp', 'Beta', 2, beta_extra))
    (pkg / 'resident.py').write_text(
        _app_source('resident', 'ResidentApp', 'Resident', 1))
    (pkg / 'fail_import.py').write_text(
        _failure_source('fail_import', 'FailImportApp', 'FailImport',
                        'import'))
    (pkg / 'fail_construct.py').write_text(
        _failure_source('fail_construct', 'FailConstructApp', 'FailConstruct',
                        'construct'))
    (pkg / 'fail_foreground.py').write_text(
        _failure_source('fail_foreground', 'FailForegroundApp',
                        'FailForeground', 'foreground'))
    (pkg / 'transient.py').write_text(
        _transient_source('transient', 'TransientApp', 'Transient'))
    (pkg / 'fail_background.py').write_text(
        _background_error_source('fail_background', 'FailBackgroundApp',
                                 'FailBackground'))
    (pkg / 'cached.py').write_text(
        "class CachedApp():\n"
        "    ON_DEMAND = True\n"
        "    NAME = 'Cached'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        raise MemoryError('cached failure')\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield pkg
    for name in list(sys.modules):
        if name == 'od_plugin' or name.startswith('od_plugin.'):
            del sys.modules[name]


@pytest.fixture
def boot(monkeypatch, tmp_path, events, plugin_pkg):
    """A booted watch on fake hardware, restored afterwards."""
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


@pytest.fixture
def messages(monkeypatch, events):
    """Record pager messages instead of drawing them."""
    def show_message(msg):
        events.log.append('message:{}'.format(msg))
    monkeypatch.setattr(wasp.PagerApp, 'show_message',
                        staticmethod(show_message))


@pytest.fixture
def vibrations(monkeypatch, events):
    """Record vibrator pulses instead of driving the hardware."""
    def pulse(*args, **kwargs):
        events.log.append('vibrate')
    monkeypatch.setattr(wasp.watch.vibrator, 'pulse', pulse)


@pytest.fixture
def mutes(monkeypatch):
    """Record the display mute calls, still driving the real display."""
    log = []
    original = wasp.watch.display.mute

    def mute(value):
        log.append(value)
        return original(value)
    monkeypatch.setattr(wasp.watch.display, 'mute', mute)
    return log


@pytest.fixture
def no_watchdog(monkeypatch, events):
    """Record any watchdog feeding; recovery must not call it."""
    def alive():
        events.log.append('alive')
    monkeypatch.setattr(wasp, '_alive', alive)


def _entry(module, cls, name):
    return wasp.OnDemandEntry(
        'od_plugin.{}.{}'.format(module, cls), cls, name, icons.app)


ALPHA = ('alpha', 'AlphaApp', 'Alpha')
BETA = ('beta', 'BetaApp', 'Beta')
TRANSIENT = ('transient', 'TransientApp', 'Transient')
FAIL_IMPORT = ('fail_import', 'FailImportApp', 'FailImport')
FAIL_CONSTRUCT = ('fail_construct', 'FailConstructApp', 'FailConstruct')
FAIL_FOREGROUND = ('fail_foreground', 'FailForegroundApp', 'FailForeground')
FAIL_BACKGROUND = ('fail_background', 'FailBackgroundApp', 'FailBackground')

FAILURE_FIXTURES = (
    pytest.param(FAIL_IMPORT, 'import', id='import'),
    pytest.param(FAIL_CONSTRUCT, 'construct', id='constructor'),
    pytest.param(FAIL_FOREGROUND, 'foreground', id='foreground'),
)


class QuietApp():
    """A resident app that subscribes to neither events nor ticks."""
    NAME = 'Quiet'

    def foreground(self):
        pass

    def background(self):
        pass


def _live_refs(events, start, suffix):
    gc.collect()
    return [name for name, ref in events.refs[start:]
            if name.endswith(suffix) and ref() is not None]


def _face_control(system):
    """The watch face's own event and tick state."""
    face = system.quick_ring[0]
    system.switch(face)
    return face, system.event_mask, system.tick_period_ms


def test_entry_loads_only_when_opened_and_via_launcher(boot, events):
    system = boot
    face = system.quick_ring[0]
    entry = _entry(*ALPHA)
    system.launcher_ring.append(entry)

    assert 'od_plugin.alpha' not in sys.modules
    assert events.log == []
    assert events.refs == []

    launch_via_launcher(system, entry)
    assert system.app is not entry
    assert type(system.app).__name__ == 'AlphaApp'
    assert type(system.app).ON_DEMAND is True
    assert events.log == [
        'import:alpha', 'construct:alpha', 'foreground:alpha']

    instance = system.app
    system.switch(entry)
    assert system.app is instance
    assert events.log == [
        'import:alpha', 'construct:alpha', 'foreground:alpha']

    system.switch(face)
    assert system.app is face
    assert events.log.count('background:alpha') == 1


def test_open_close_releases_instance_class_and_module(boot, events):
    system = boot
    quiet = QuietApp()
    entry = _entry(*ALPHA)
    system.launcher_ring.append(entry)

    for _ in range(6):
        events.log[:] = []
        start = len(events.refs)

        system.switch(entry)
        assert system.app is not entry
        assert type(system.app).__name__ == 'AlphaApp'
        assert events.log == [
            'import:alpha', 'construct:alpha', 'foreground:alpha']
        assert system.event_mask & wasp.EventMask.TOUCH
        assert system.tick_period_ms == 1000

        system.switch(entry)
        assert events.log == [
            'import:alpha', 'construct:alpha', 'foreground:alpha']

        system.switch(quiet)
        assert system.app is quiet
        assert events.log[-1] == 'background:alpha'
        assert events.log.count('background:alpha') == 1
        assert system.event_mask == 0
        assert system.tick_period_ms == 0
        assert system.tick_expiry is None
        assert any(a is entry for a in system.launcher_ring)
        assert entry.NAME == 'Alpha'
        assert entry.CLASS == 'AlphaApp'
        assert entry.MODULE == 'od_plugin.alpha.AlphaApp'
        assert entry.ICON is icons.app
        assert 'od_plugin.alpha' not in sys.modules
        assert not hasattr(sys.modules['od_plugin'], 'alpha')

        gc.collect()
        alive = [name for name, ref in events.refs[start:]
                 if ref() is not None]
        assert alive == [], alive


def test_old_app_is_released_before_new_app_imports(boot, events,
                                                    monkeypatch):
    system = boot
    alpha = _entry(*ALPHA)
    beta = _entry(*BETA)
    system.launcher_ring.extend([alpha, beta])

    system.switch(alpha)
    alpha_refs = events.refs[:]
    events.log[:] = []

    real_collect = gc.collect

    def collecting():
        events.log.append('collect')
        return real_collect()
    monkeypatch.setattr(wasp.gc, 'collect', collecting)

    system.switch(beta)
    assert events.log[:3] == [
        'background:alpha', 'collect', 'import:beta']
    assert events.import_checks[-1] == ('beta', [])
    assert events.log.count('background:alpha') == 1
    assert events.log.count('construct:beta') == 1
    assert events.log.count('foreground:beta') == 1
    assert type(system.app).__name__ == 'BetaApp'
    assert all(ref() is None for _, ref in alpha_refs)


def test_shared_module_is_not_evicted(boot, events):
    system = boot
    face = system.quick_ring[0]
    system.register('od_plugin.resident.ResidentApp')
    resident = [a for a in system.launcher_ring
                if type(a).__name__ == 'ResidentApp'][0]
    assert resident.work() == 8

    alpha = _entry(*ALPHA)
    beta = _entry(*BETA)
    system.launcher_ring.extend([alpha, beta])
    shared = sys.modules['od_plugin.shared']

    for entry, cls, expected in (
            (alpha, 'AlphaApp', 8), (beta, 'BetaApp', 9)):
        for _ in range(2):
            system.switch(entry)
            assert type(system.app).__name__ == cls
            assert system.app.work() == expected
            system.switch(face)
            assert 'od_plugin.shared' in sys.modules
            assert sys.modules['od_plugin.shared'] is shared
            assert getattr(sys.modules['od_plugin'], 'shared') is shared
            assert resident.work() == 8
            assert any(a is resident for a in system.launcher_ring)


@pytest.mark.parametrize('failure,stage', FAILURE_FIXTURES)
@pytest.mark.parametrize('error', [MemoryError, ImportError],
                         ids=['MemoryError', 'ImportError'])
def test_open_failure_recovers_to_face(boot, events, messages, vibrations,
                                       mutes, no_watchdog, failure, stage,
                                       error):
    system = boot
    (module, cls, name) = failure
    events.make_error = error
    entry = _entry(module, cls, name)
    system.launcher_ring.append(entry)
    face, expected_mask, expected_tick = _face_control(system)
    start = len(events.refs)
    events.log[:] = []

    system.switch(entry)

    # The watch face is back, with its own tick, not the failed app's.
    assert system.app is face
    assert system.event_mask == expected_mask
    assert system.tick_period_ms == expected_tick == 1000
    assert system.tick_expiry is not None
    assert not system.event_mask & wasp.EventMask.TOUCH
    assert system.tick_period_ms != 250

    # The failed app is released, but its launcher entry remains for retry.
    assert any(a is entry for a in system.launcher_ring)
    assert '{}.{}'.format(module, cls) not in sys.modules
    if '.' in module:
        pass
    assert not hasattr(sys.modules['od_plugin'], module)
    assert _live_refs(events, start, ':{}'.format(module)) == []
    assert 'message:Could not open app.' in events.log
    assert 'vibrate' not in events.log
    assert mutes and mutes[-1] is False
    assert 'alive' not in events.log

    if stage == 'foreground':
        assert events.log.count('background:{}'.format(module)) == 1
    else:
        # foreground() never started, so background() is not called.
        assert 'background:{}'.format(module) not in events.log


def test_failed_import_then_constructor_then_success(
        boot, events, messages, vibrations):
    system = boot
    face = system.quick_ring[0]
    entry = _entry(*TRANSIENT)
    system.launcher_ring.append(entry)
    _face_control(system)

    events.transient_fail = 3
    for _ in range(3):
        start = len(events.refs)
        events.log[:] = []
        system.switch(entry)
        assert system.app is face
        assert any(a is entry for a in system.launcher_ring)
        assert _live_refs(events, start, ':transient') == []
        assert 'message:Could not open app.' in events.log
        assert 'vibrate' not in events.log

    events.transient_fail = 0
    system.switch(entry)
    assert type(system.app).__name__ == 'TransientApp'
    system.switch(face)
    assert system.app is face
    assert _live_refs(events, 0, ':transient') == []


def test_old_app_background_failure_releases_and_recovers(
        boot, events, messages, vibrations, mutes):
    system = boot
    face = system.quick_ring[0]
    alpha = _entry(*ALPHA)
    beta = _entry(*BETA)
    system.launcher_ring.extend([alpha, beta])
    system.switch(alpha)
    events.log[:] = []

    def background():
        events.log.append('background:alpha')
        raise MemoryError('background')
    system.app.background = background
    events.make_error = MemoryError

    system.switch(beta)

    assert system.app is face
    assert 'import:beta' not in events.log
    assert 'background:beta' not in events.log
    assert 'message:Could not open app.' in events.log
    assert _live_refs(events, 0, ':alpha') == []
    assert mutes[-1] is False


@pytest.mark.parametrize('fatal', [FixtureHang, KeyboardInterrupt],
                         ids=['Hang', 'KeyboardInterrupt'])
def test_old_app_background_fatal_propagates_after_clearing(
        boot, events, messages, vibrations, mutes, no_watchdog, monkeypatch,
        fatal):
    system = boot
    alpha = _entry(*ALPHA)
    beta = _entry(*BETA)
    system.launcher_ring.extend([alpha, beta])
    system.switch(alpha)
    events.log[:] = []

    def background():
        events.log.append('background:alpha')
        raise fatal('background')
    system.app.background = background
    events.make_error = fatal
    if fatal is FixtureHang:
        monkeypatch.setattr(wasp, '_Hang', FixtureHang)

    with pytest.raises(fatal):
        system.switch(beta)

    # The old app is cleared before the crash path can re-enter background().
    assert system.app is True
    assert system._entry is None
    assert 'import:beta' not in events.log
    assert 'message:Could not open app.' not in events.log
    assert 'vibrate' not in events.log
    assert _live_refs(events, 0, ':alpha') == []
    assert 'alive' not in events.log


@pytest.mark.parametrize('failure,stage', FAILURE_FIXTURES)
@pytest.mark.parametrize('fatal', [FixtureHang, KeyboardInterrupt],
                         ids=['Hang', 'KeyboardInterrupt'])
def test_open_fatal_is_not_recovered(boot, events, messages, vibrations,
                                     mutes, no_watchdog, monkeypatch,
                                     failure, stage, fatal):
    system = boot
    (module, cls, name) = failure
    entry = _entry(module, cls, name)
    system.launcher_ring.append(entry)
    events.make_error = fatal
    if fatal is FixtureHang:
        monkeypatch.setattr(wasp, '_Hang', FixtureHang)
    start = len(events.refs)
    events.log[:] = []

    with pytest.raises(fatal):
        system.switch(entry)

    assert 'message:Could not open app.' not in events.log
    assert 'vibrate' not in events.log
    assert 'alive' not in events.log
    assert system.app is None
    assert system._entry is None
    if stage == 'foreground':
        assert mutes and mutes[-1] is False
    assert _live_refs(events, start, ':{}'.format(module)) == []


@pytest.mark.parametrize('fatal', [FixtureHang, KeyboardInterrupt],
                         ids=['Hang', 'KeyboardInterrupt'])
def test_background_fatal_after_foreground_failure_propagates(
        boot, events, messages, vibrations, mutes, no_watchdog, monkeypatch,
        fatal):
    system = boot
    entry = _entry(*FAIL_BACKGROUND)
    system.launcher_ring.append(entry)
    events.make_error = MemoryError
    events.background_error = fatal
    if fatal is FixtureHang:
        monkeypatch.setattr(wasp, '_Hang', FixtureHang)
    start = len(events.refs)
    events.log[:] = []

    with pytest.raises(fatal):
        system.switch(entry)

    assert system.app is None
    assert system._entry is None
    assert events.log.count('background:fail_background') == 1
    assert 'message:Could not open app.' not in events.log
    assert 'vibrate' not in events.log
    assert mutes[-1] is False
    assert _live_refs(events, start, ':fail_background') == []


def test_message_failure_after_mute_vibrates_and_unmutes(
        boot, events, vibrations, mutes, monkeypatch):
    system = boot
    face = system.quick_ring[0]
    # Keep the face's own drawing out of the way: the injected failure must
    # happen inside the real PagerApp drawing after it mutes the display.
    monkeypatch.setattr(face, 'foreground', lambda: None)

    def fail_string(*args, **kwargs):
        raise MemoryError('no room for the message')
    monkeypatch.setattr(wasp.watch.drawable, 'string', fail_string)

    entry = _entry(*FAIL_FOREGROUND)
    system.launcher_ring.append(entry)
    events.make_error = MemoryError
    events.log[:] = []

    system.switch(entry)

    assert system.app is face
    assert mutes[-1] is False
    assert 'vibrate' in events.log
    assert 'message:' not in ''.join(events.log)


def test_face_foreground_failure_unmutes_and_vibrates(
        boot, events, messages, vibrations, mutes):
    system = boot
    face = system.quick_ring[0]

    def fail_foreground():
        raise MemoryError('face cannot start')
    face.foreground = fail_foreground

    entry = _entry(*FAIL_FOREGROUND)
    system.launcher_ring.append(entry)
    events.make_error = MemoryError
    events.log[:] = []

    system.switch(entry)

    assert system.app is face
    assert mutes[-1] is False
    assert 'vibrate' in events.log
    # The face failed, so recovery does not get as far as the message.
    assert 'message:' not in ''.join(events.log)


def test_register_failure_keeps_cached_module(boot, plugin_pkg):
    system = boot
    module = importlib.import_module('od_plugin.cached')
    assert sys.modules['od_plugin.cached'] is module
    assert getattr(sys.modules['od_plugin'], 'cached') is module

    with pytest.raises(MemoryError):
        system.register('od_plugin.cached.CachedApp')

    assert sys.modules['od_plugin.cached'] is module
    assert getattr(sys.modules['od_plugin'], 'cached') is module
    assert importlib.import_module('od_plugin.cached') is module


def test_resident_and_direct_instances_are_not_released(boot, events):
    system = boot
    face = system.quick_ring[0]
    system.register('od_plugin.resident.ResidentApp')
    resident = [a for a in system.launcher_ring
                if type(a).__name__ == 'ResidentApp'][0]

    events.log[:] = []
    system.switch(resident)
    assert system.app is resident
    assert events.log == ['foreground:resident']
    system.switch(face)
    assert events.log == ['foreground:resident', 'background:resident']
    assert any(a is resident for a in system.launcher_ring)
    system.switch(resident)
    assert system.app is resident
    assert events.log.count('construct:resident') == 0
    system.switch(face)

    direct = type(resident)()
    assert direct.ON_DEMAND is True
    events.log[:] = []
    system.switch(direct)
    assert system.app is direct
    assert events.log == ['foreground:resident']
    system.switch(face)
    assert events.log.count('background:resident') == 1
    system.switch(direct)
    assert system.app is direct
    assert events.log.count('construct:resident') == 0
    assert not any(a is direct for a in system.launcher_ring)


# --- Enabling and restoring without loading ---------------------------------

OD_ALPHA = ('od_plugin.alpha.AlphaApp', 'AlphaApp', 'Alpha', 'icons.app')
OD_BETA = ('od_plugin.beta.BetaApp', 'BetaApp', 'Beta', 'icons.app')


@pytest.fixture
def od_registry(monkeypatch):
    """A registry listing the alpha and beta fixtures as on-demand."""
    monkeypatch.setattr(appregistry, 'on_demand_list', (OD_ALPHA, OD_BETA))


def _od_entries(system):
    return [a for a in system.launcher_ring
            if type(a).__name__ == 'OnDemandEntry']


def test_register_listed_app_adds_entry_without_loading(boot, events,
                                                        od_registry):
    system = boot

    system.register('od_plugin.alpha.AlphaApp')

    assert 'od_plugin.alpha' not in sys.modules
    assert not [e for e in events.log
                if e.startswith(('import:', 'construct:'))]
    entries = _od_entries(system)
    assert len(entries) == 1
    entry = entries[0]
    assert entry.MODULE == 'od_plugin.alpha.AlphaApp'
    assert entry.CLASS == 'AlphaApp'
    assert entry.NAME == 'Alpha'
    # The registry holds the icon as a string; the entry holds the object
    # the launcher blits, resolved from the frozen icons module.
    assert entry.ICON is icons.app


def test_register_listed_app_keeps_one_ring_member(boot, events,
                                                   od_registry):
    system = boot

    system.register('od_plugin.alpha.AlphaApp')
    system.register('od_plugin.alpha.AlphaApp')
    assert len(_od_entries(system)) == 1

    # A loaded instance of the same class suppresses the entry too
    system.register('od_plugin.beta.BetaApp', quick_ring=True)
    beta = system.quick_ring[-1]
    assert type(beta).__name__ == 'BetaApp'
    system.launcher_ring.append(beta)
    system.register('od_plugin.beta.BetaApp')
    betas = [a for a in system.launcher_ring
             if (getattr(a, 'CLASS', None)
                 or type(a).__name__) == 'BetaApp']
    assert betas == [beta]
    assert not [a for a in _od_entries(system) if a.CLASS == 'BetaApp']


def test_register_listed_app_sorted_by_name(boot, od_registry):
    system = boot
    system.register('od_plugin.beta.BetaApp')
    system.register('od_plugin.alpha.AlphaApp')
    assert [a.NAME for a in _od_entries(system)] == ['Alpha', 'Beta']


def test_quick_ring_and_watch_face_still_load(boot, events, od_registry):
    system = boot

    system.register('od_plugin.alpha.AlphaApp', quick_ring=True)
    assert type(system.quick_ring[-1]).__name__ == 'AlphaApp'
    assert 'import:alpha' in events.log
    assert not _od_entries(system)

    events.log[:] = []
    system.register('od_plugin.beta.BetaApp', watch_face=True)
    assert type(system.quick_ring[0]).__name__ == 'BetaApp'
    assert 'import:beta' in events.log
    assert not _od_entries(system)


def test_unlisted_app_loads_as_before(boot, events, monkeypatch):
    system = boot
    # An opted-in source outside the registry list is still loaded
    monkeypatch.setattr(appregistry, 'on_demand_list', (OD_BETA,))

    system.register('od_plugin.alpha.AlphaApp')
    assert [a for a in system.launcher_ring
            if type(a).__name__ == 'AlphaApp']
    assert 'import:alpha' in events.log
    assert not _od_entries(system)


def test_startup_registers_listed_app_without_loading(tmp_path, monkeypatch,
                                                      events, plugin_pkg):
    monkeypatch.setattr(appregistry, 'on_demand_list', (OD_ALPHA, OD_BETA))
    autoload = (('od_plugin.alpha.AlphaApp', False, False, True),)

    with start_watch(monkeypatch, tmp_path,
                     autoload_list=autoload) as system:
        assert 'od_plugin.alpha' not in sys.modules
        assert not [e for e in events.log
                    if e.startswith(('import:', 'construct:'))]
        entries = _od_entries(system)
        assert len(entries) == 1
        assert entries[0].NAME == 'Alpha'
        assert entries[0].CLASS == 'AlphaApp'


def test_restore_registers_listed_app_without_loading(tmp_path, monkeypatch,
                                                      events, plugin_pkg):
    monkeypatch.setattr(appregistry, 'on_demand_list', (OD_ALPHA, OD_BETA))

    with start_watch(monkeypatch, tmp_path, settings={
            'apps': ['od_plugin.alpha.AlphaApp']}) as system:
        assert 'od_plugin.alpha' not in sys.modules
        assert not [e for e in events.log
                    if e.startswith(('import:', 'construct:'))]
        entries = _od_entries(system)
        assert len(entries) == 1
        assert entries[0].NAME == 'Alpha'
        assert entries[0].CLASS == 'AlphaApp'

        # A restart restores the entry again, still without loading
        rebooted = reboot()
        assert 'od_plugin.alpha' not in sys.modules
        entries = _od_entries(rebooted)
        assert len(entries) == 1
        assert entries[0].NAME == 'Alpha'
        assert not [e for e in events.log
                    if e.startswith(('import:', 'construct:'))]


def test_unregister_removes_entry(boot, od_registry):
    system = boot
    system.register('od_plugin.alpha.AlphaApp')
    assert len(_od_entries(system)) == 1

    module = importlib.import_module('od_plugin.alpha')
    system.unregister(module.AlphaApp)
    assert not _od_entries(system)
