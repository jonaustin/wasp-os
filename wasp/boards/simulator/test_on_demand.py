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
import weakref

import pytest

import icons
import appregistry
import wasp
from test_lifecycle import (advance, _by_name, _module_constant,
                            _wrapped_alert, launch_via_launcher, reboot,
                            run_out_alarms, start_watch)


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
        "    def tick(self, ticks):\n"
        "        pass\n"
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


_TORCH_SOURCE = (
    "import sys\n"
    "import weakref\n"
    "import wasp\n"
    "import od_events\n"
    "\n"
    "od_events.log.append('import:torch')\n"
    "od_events.refs.append(\n"
    "    ('module:torch', weakref.ref(sys.modules[__name__])))\n"
    "\n"
    "class TorchApp():\n"
    "    ON_DEMAND = True\n"
    "    NAME = 'Torch'\n"
    "    ICON = None\n"
    "\n"
    "    def __init__(self):\n"
    "        od_events.log.append('construct:torch')\n"
    "        od_events.refs.append(\n"
    "            ('instance:torch', weakref.ref(self)))\n"
    "        od_events.refs.append(\n"
    "            ('class:torch', weakref.ref(type(self))))\n"
    "        self._saved_brightness = None\n"
    "\n"
    "    def foreground(self):\n"
    "        od_events.log.append('foreground:torch')\n"
    "        self._saved_brightness = wasp.system.brightness\n"
    "        wasp.system.brightness = 3\n"
    "        wasp.system.request_event(\n"
    "            wasp.EventMask.TOUCH | wasp.EventMask.SWIPE_LEFTRIGHT\n"
    "            | wasp.EventMask.SWIPE_UPDOWN)\n"
    "        wasp.system.request_tick(1000)\n"
    "\n"
    "    def background(self):\n"
    "        od_events.log.append('background:torch')\n"
    "        if self._saved_brightness is not None:\n"
    "            wasp.system.brightness = self._saved_brightness\n"
    "\n"
    "    def tick(self, ticks):\n"
    "        if getattr(od_events, 'crash_in_tick', False):\n"
    "            raise od_events.make_error()\n"
    "\n"
    "    def touch(self, event):\n"
    "        if getattr(od_events, 'crash_in_touch', False):\n"
    "            raise od_events.make_error()\n"
    "\n"
    "    def swipe(self, event):\n"
    "        if getattr(od_events, 'crash_in_swipe', False):\n"
    "            raise od_events.make_error()\n"
    "\n"
    "od_events.refs.append(\n"
    "    ('class:TorchApp', weakref.ref(TorchApp)))\n")


_SLEEPY_SOURCE = (
    "import sys\n"
    "import weakref\n"
    "import wasp\n"
    "import od_events\n"
    "\n"
    "od_events.log.append('import:sleepy')\n"
    "od_events.refs.append(\n"
    "    ('module:sleepy', weakref.ref(sys.modules[__name__])))\n"
    "\n"
    "class SleepyApp():\n"
    "    ON_DEMAND = True\n"
    "    NAME = 'Sleepy'\n"
    "    ICON = None\n"
    "\n"
    "    def __init__(self):\n"
    "        od_events.log.append('construct:sleepy')\n"
    "        od_events.refs.append(\n"
    "            ('instance:sleepy', weakref.ref(self)))\n"
    "        od_events.refs.append(\n"
    "            ('class:sleepy', weakref.ref(type(self))))\n"
    "        self._saved_brightness = None\n"
    "\n"
    "    def foreground(self):\n"
    "        od_events.log.append('foreground:sleepy')\n"
    "        self._saved_brightness = wasp.system.brightness\n"
    "        wasp.system.brightness = 3\n"
    "\n"
    "    def background(self):\n"
    "        od_events.log.append('background:sleepy')\n"
    "        if self._saved_brightness is not None:\n"
    "            wasp.system.brightness = self._saved_brightness\n"
    "\n"
    "    def sleep(self):\n"
    "        od_events.log.append('sleep:sleepy')\n"
    "        return True\n"
    "\n"
    "    def wake(self):\n"
    "        od_events.log.append('wake:sleepy')\n"
    "\n"
    "od_events.refs.append(\n"
    "    ('class:SleepyApp', weakref.ref(SleepyApp)))\n")


_NESTED_SOURCE = (
    "import sys\n"
    "import weakref\n"
    "import wasp\n"
    "import od_events\n"
    "\n"
    "od_events.log.append('import:nested')\n"
    "od_events.refs.append(\n"
    "    ('module:nested', weakref.ref(sys.modules[__name__])))\n"
    "\n"
    "class NestedApp():\n"
    "    ON_DEMAND = True\n"
    "    NAME = 'Nested'\n"
    "    ICON = None\n"
    "\n"
    "    def __init__(self):\n"
    "        od_events.log.append('construct:nested')\n"
    "        od_events.refs.append(\n"
    "            ('instance:nested', weakref.ref(self)))\n"
    "        od_events.refs.append(\n"
    "            ('class:nested', weakref.ref(type(self))))\n"
    "        self._saved_brightness = None\n"
    "\n"
    "    def foreground(self):\n"
    "        od_events.log.append('foreground:nested')\n"
    "        self._saved_brightness = wasp.system.brightness\n"
    "        wasp.system.brightness = 3\n"
    "        wasp.system.request_event(\n"
    "            wasp.EventMask.TOUCH | wasp.EventMask.SWIPE_LEFTRIGHT\n"
    "            | wasp.EventMask.SWIPE_UPDOWN)\n"
    "        wasp.system.request_tick(1000)\n"
    "        if getattr(od_events, 'nested_fg', None) is not None:\n"
    "            wasp.system.switch(od_events.nested_fg)\n"
    "\n"
    "    def background(self):\n"
    "        od_events.log.append('background:nested')\n"
    "        if self._saved_brightness is not None:\n"
    "            wasp.system.brightness = self._saved_brightness\n"
    "        if getattr(od_events, 'bg_runs_work', False):\n"
    "            wasp.system._work()\n"
    "        if getattr(od_events, 'nested_bg', None) is not None:\n"
    "            wasp.system.switch(od_events.nested_bg)\n"
    "\n"
    "    def touch(self, event):\n"
    "        od_events.log.append('touch:nested')\n"
    "        if getattr(od_events, 'nested_touch', None) is not None:\n"
    "            wasp.system.switch(od_events.nested_touch)\n"
    "\n"
    "    def tick(self, ticks):\n"
    "        od_events.log.append('tick:nested')\n"
    "\n"
    "    def swipe(self, event):\n"
    "        od_events.log.append('swipe:nested')\n"
    "\n"
    "od_events.refs.append(\n"
    "    ('class:NestedApp', weakref.ref(NestedApp)))\n")


_LOADWORK_SOURCE = (
    "import sys\n"
    "import weakref\n"
    "import wasp\n"
    "import od_events\n"
    "\n"
    "od_events.log.append('import:loadwork')\n"
    "od_events.refs.append(\n"
    "    ('module:loadwork', weakref.ref(sys.modules[__name__])))\n"
    "\n"
    "class LoadWorkApp():\n"
    "    ON_DEMAND = True\n"
    "    NAME = 'LoadWork'\n"
    "    ICON = None\n"
    "\n"
    "    def __init__(self):\n"
    "        od_events.log.append('construct:loadwork')\n"
    "        od_events.refs.append(\n"
    "            ('instance:loadwork', weakref.ref(self)))\n"
    "        od_events.refs.append(\n"
    "            ('class:loadwork', weakref.ref(type(self))))\n"
    "        if getattr(od_events, 'work_on_load', False):\n"
    "            wasp.system._work()\n"
    "        if getattr(od_events, 'fail_on_load', None) is not None:\n"
    "            raise od_events.fail_on_load\n"
    "\n"
    "    def foreground(self):\n"
    "        od_events.log.append('foreground:loadwork')\n"
    "\n"
    "    def background(self):\n"
    "        od_events.log.append('background:loadwork')\n"
    "\n"
    "od_events.refs.append(\n"
    "    ('class:LoadWorkApp', weakref.ref(LoadWorkApp)))\n")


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
    (pkg / 'torch.py').write_text(_TORCH_SOURCE)
    (pkg / 'sleepy.py').write_text(_SLEEPY_SOURCE)
    (pkg / 'nested.py').write_text(_NESTED_SOURCE)
    (pkg / 'loadwork.py').write_text(_LOADWORK_SOURCE)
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


@pytest.fixture
def backlight(monkeypatch):
    """Record backlight levels without the simulator's button side effect.

    The real simulator backlight simulates a button press whenever the
    level changes, which would inject spurious events into _tick(); this
    records the levels an app's brightness changes write instead.
    """
    levels = []

    def set_level(level):
        levels.append(level)
    monkeypatch.setattr(wasp.watch.backlight, 'set', set_level)
    return levels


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


# ---------------------------------------------------------------------------
# wasp-os-yvm.18: an open on-demand app is released on sleep, alarms and
# crashes, and switches made from inside an app's own handlers end on the
# last app requested.
# ---------------------------------------------------------------------------


def test_sleep_releases_open_on_demand_app(boot, events, backlight):
    """Sleep releases an open on-demand app and leaves the backlight off."""
    system = boot
    face = system.quick_ring[0]
    face_mask = system.event_mask
    face_tick = system.tick_period_ms
    torch = _entry('torch', 'TorchApp', 'Torch')
    system.launcher_ring.append(torch)
    start = len(events.refs)
    events.log[:] = []
    saved_brightness = system.brightness

    system.switch(torch)
    assert type(system.app).__name__ == 'TorchApp'
    assert system.brightness == 3
    # torch subscribed to events and a tick of its own.
    assert system.event_mask != face_mask

    system.sleep()
    # The on-demand app is released like any other switch away.
    assert system.app is face
    assert system.sleep_at is None
    assert events.log.count('background:torch') == 1
    # torch's subscriptions are replaced by the face's, not added to.
    assert system.event_mask == face_mask
    assert system.tick_period_ms == face_tick
    # background() restored the brightness, but sleep puts it back off.
    assert system.brightness == saved_brightness
    assert backlight[-1] == 0
    assert any(a is torch for a in system.launcher_ring)
    assert 'od_plugin.torch' not in sys.modules
    assert _live_refs(events, start, ':torch') == []

    system.wake()
    assert system.app is face
    assert system.brightness == saved_brightness
    assert backlight[-1] == saved_brightness


def test_sleep_releases_on_demand_app_that_handles_sleep(
        boot, events, backlight):
    """An on-demand app is released on sleep even if its sleep() says no."""
    system = boot
    face = system.quick_ring[0]
    face_mask = system.event_mask
    face_tick = system.tick_period_ms
    sleepy = _entry('sleepy', 'SleepyApp', 'Sleepy')
    system.launcher_ring.append(sleepy)
    start = len(events.refs)
    events.log[:] = []
    saved_brightness = system.brightness

    system.switch(sleepy)
    assert type(system.app).__name__ == 'SleepyApp'
    assert system.brightness == 3

    system.sleep()
    # SleepyApp.sleep() returns True, but it is on-demand, so it is
    # released anyway and its sleep() is never called.
    assert system.app is face
    assert 'sleep:sleepy' not in events.log
    assert events.log.count('background:sleepy') == 1
    assert system.event_mask == face_mask
    assert system.tick_period_ms == face_tick
    assert system.brightness == saved_brightness
    assert backlight[-1] == 0
    assert _live_refs(events, start, ':sleepy') == []

    system.wake()
    assert system.app is face
    assert backlight[-1] == saved_brightness


def test_wake_after_lost_setup_redisplays_face(
        boot, events, backlight, monkeypatch):
    """wake() redraws the face when the display lost its setup asleep."""
    system = boot
    face = system.quick_ring[0]
    face_mask = system.event_mask
    face_tick = system.tick_period_ms
    torch = _entry('torch', 'TorchApp', 'Torch')
    system.launcher_ring.append(torch)
    events.log[:] = []
    saved_brightness = system.brightness

    system.switch(torch)
    system.sleep()
    assert system.app is face
    assert system.event_mask == face_mask
    assert system.tick_period_ms == face_tick
    assert backlight[-1] == 0

    monkeypatch.setattr(wasp.watch.display, 'lost_setup', lambda: True)
    redrawn = []
    original_foreground = face.foreground

    def counting_foreground():
        redrawn.append(1)
        return original_foreground()
    monkeypatch.setattr(face, 'foreground', counting_foreground)

    system.wake()
    # The face is redrawn after the lost setup and the backlight returns.
    assert system.app is face
    assert redrawn == [1]
    assert system.brightness == saved_brightness
    assert backlight[-1] == saved_brightness
    # The on-demand app is still released.
    assert _live_refs(events, 0, ':torch') == []


def test_alarm_fires_while_on_demand_app_open(boot, events):
    """An alarm fires once while an on-demand app is open; it stays open."""
    system = boot
    face = system.quick_ring[0]
    alpha = _entry(*ALPHA)
    system.launcher_ring.append(alpha)

    system.switch(alpha)
    assert type(system.app).__name__ == 'AlphaApp'

    # The step logger arms an alarm at boot; clear it for a clean queue.
    system._alarms[:] = []
    calls = []
    alarm_time = wasp.watch.rtc.t + 1
    system.set_alarm(alarm_time, lambda: calls.append(1))

    advance(system, alarm_time + 1 - wasp.watch.rtc.t)
    run_out_alarms(system)
    assert calls == [1], 'the alarm did not fire exactly once'
    # The callback did not switch apps: the on-demand app is still open.
    assert type(system.app).__name__ == 'AlphaApp'

    # Leaving releases it exactly once.
    system.switch(face)
    assert system.app is face
    assert events.log.count('background:alpha') == 1


def test_alarm_callback_switch_releases_and_loads_target(boot, events,
                                                         backlight):
    """An alarm callback that switches app releases the open app."""
    system = boot
    saved_brightness = system.brightness
    torch = _entry('torch', 'TorchApp', 'Torch')
    beta = _entry(*BETA)
    system.launcher_ring.append(torch)
    system.launcher_ring.append(beta)
    start = len(events.refs)

    system.switch(torch)
    assert type(system.app).__name__ == 'TorchApp'
    assert system.brightness == 3

    system._alarms[:] = []
    calls = []
    alarm_time = wasp.watch.rtc.t + 1

    def fire():
        calls.append(1)
        system.switch(beta)
    system.set_alarm(alarm_time, fire)

    advance(system, alarm_time + 1 - wasp.watch.rtc.t)
    run_out_alarms(system)
    assert calls == [1], 'the alarm did not fire exactly once'
    # The callback switched to beta: torch is released, beta is open.
    assert type(system.app).__name__ == 'BetaApp'
    assert events.log.count('background:torch') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':torch') == []
    assert 'od_plugin.torch' not in sys.modules


def test_timer_alarm_fires_while_on_demand_app_open(boot, events, backlight):
    """A real timer alarm firing releases the open on-demand app."""
    system = boot
    saved_brightness = system.brightness
    torch = _entry('torch', 'TorchApp', 'Torch')
    system.launcher_ring.append(torch)
    start = len(events.refs)

    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    _wrapped_alert(timer, calls)
    timer.minutes = 1
    system._alarms[:] = []
    timer._start()
    alarm_time = timer.current_alarm

    system.switch(torch)
    assert type(system.app).__name__ == 'TorchApp'

    advance(system, alarm_time + 1 - wasp.watch.rtc.t)
    run_out_alarms(system)
    assert calls == [1], 'the timer alarm did not fire exactly once'
    # The timer's alert switched to the Timer app: torch is released and
    # its brightness change is undone.
    assert system.app is timer
    assert timer.state == _module_constant('apps.user.timer', '_RINGING')
    assert events.log.count('background:torch') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':torch') == []


@pytest.mark.parametrize('hook', ['tick', 'touch', 'swipe'])
@pytest.mark.parametrize('error,app_name', [
    pytest.param(MemoryError, 'PagerApp', id='memory-pager'),
    pytest.param(ValueError, 'CrashApp', id='error-crash'),
])
def test_crash_and_pager_release_open_on_demand_app(
        boot, events, backlight, monkeypatch, hook, error, app_name):
    """A crash or low-memory switch releases the open on-demand app."""
    system = boot
    saved_brightness = system.brightness
    torch = _entry('torch', 'TorchApp', 'Torch')
    system.launcher_ring.append(torch)
    start = len(events.refs)
    events.log[:] = []

    system.switch(torch)
    assert type(system.app).__name__ == 'TorchApp'
    # Clear the boot step-logger alarm so it cannot fire mid-tick.
    system._alarms[:] = []

    events.make_error = error
    setattr(events, 'crash_in_' + hook, True)

    if hook == 'tick':
        # Drive a due tick through _work().
        advance(system, 1)
        system.tick_expiry = wasp.watch.rtc.get_uptime_ms() - 1
    else:
        # Drive a touch or swipe through a patched touch event source.
        event = [5, 120, 120] if hook == 'touch' else [1, 120, 120]
        monkeypatch.setattr(wasp.watch.touch, 'get_event', lambda: event)
        system.keep_awake()
    system._work()

    # The pager (low memory) or crash app is in front and torch is out.
    assert type(system.app).__name__ == app_name
    assert events.log.count('background:torch') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':torch') == []
    assert 'od_plugin.torch' not in sys.modules


def test_switch_from_foreground_lands_on_target(boot, events, backlight):
    """A switch made from foreground() lands on the target app."""
    system = boot
    saved_brightness = system.brightness
    nested = _entry('nested', 'NestedApp', 'Nested')
    beta = _entry(*BETA)
    system.launcher_ring.append(nested)
    system.launcher_ring.append(beta)
    start = len(events.refs)
    events.log[:] = []

    events.nested_fg = beta
    system.switch(nested)

    # The switch from foreground() won: beta is in front, NestedApp is out.
    assert type(system.app).__name__ == 'BetaApp'
    assert events.log.count('background:nested') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':nested') == []
    assert 'od_plugin.nested' not in sys.modules


def test_switch_from_touch_opens_another_on_demand_app(boot, events,
                                                       backlight, monkeypatch):
    """A switch made from touch() opens another on-demand app."""
    system = boot
    saved_brightness = system.brightness
    nested = _entry('nested', 'NestedApp', 'Nested')
    beta = _entry(*BETA)
    system.launcher_ring.append(nested)
    system.launcher_ring.append(beta)
    start = len(events.refs)
    events.log[:] = []

    system.switch(nested)
    assert type(system.app).__name__ == 'NestedApp'
    assert system.brightness == 3

    events.nested_touch = beta
    monkeypatch.setattr(wasp.watch.touch, 'get_event',
                        lambda: [5, 120, 120])
    system.keep_awake()
    system._tick()

    assert type(system.app).__name__ == 'BetaApp'
    assert events.log.count('background:nested') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':nested') == []
    assert 'od_plugin.nested' not in sys.modules


def test_switch_from_background_lands_on_target_and_releases(boot, events,
                                                             backlight):
    """A switch from background() is not clobbered by the outer switch.

    Regression test for the _leaving guard: the app that is leaving is not
    backgrounded a second time, and the outer switch leaves the nested
    target in place instead of loading its own.
    """
    system = boot
    face = system.quick_ring[0]
    saved_brightness = system.brightness
    nested = _entry('nested', 'NestedApp', 'Nested')
    beta = _entry(*BETA)
    system.launcher_ring.append(nested)
    system.launcher_ring.append(beta)
    start = len(events.refs)
    events.log[:] = []

    system.switch(nested)
    assert type(system.app).__name__ == 'NestedApp'

    events.nested_bg = face
    system.switch(beta)

    # The switch from background() won: the face is in front, not beta.
    assert system.app is face
    # NestedApp was backgrounded exactly once, not re-entered.
    assert events.log.count('background:nested') == 1
    # beta was never loaded: the outer switch left the nested target.
    assert 'od_plugin.beta' not in sys.modules
    assert events.log.count('construct:beta') == 0
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':nested') == []
    assert 'od_plugin.nested' not in sys.modules


def test_switch_during_load_wins_and_superseded_instance_released(
        boot, events):
    """A switch completed during a load wins; the superseded load is dropped.

    The on-demand instance is constructed but never foregrounded: the
    nested switch's target stays in front and the half-loaded instance is
    released instead of clobbering it.
    """
    system = boot
    face = system.quick_ring[0]
    loadwork = _entry('loadwork', 'LoadWorkApp', 'LoadWork')
    system.launcher_ring.append(loadwork)
    start = len(events.refs)
    events.log[:] = []

    # Clear the boot step-logger alarm; arm one due alarm that switches to
    # the face, and advance so rtc.update() is True and the alarm is due.
    system._alarms[:] = []
    calls = []

    def fire():
        calls.append(1)
        system.switch(face)
    alarm_time = wasp.watch.rtc.t + 1
    system.set_alarm(alarm_time, fire)
    advance(system, 2)

    events.work_on_load = True
    events.fail_on_load = None
    system.switch(loadwork)

    # The nested switch (face) won; the LoadWorkApp was never foregrounded.
    assert system.app is face
    assert calls == [1], 'the alarm did not fire exactly once'
    assert 'construct:loadwork' in events.log
    assert 'foreground:loadwork' not in events.log
    assert _live_refs(events, start, ':loadwork') == []
    assert 'od_plugin.loadwork' not in sys.modules


def test_load_failure_after_nested_switch_keeps_target(boot, events,
                                                       backlight):
    """A load that fails after a nested switch keeps the nested target.

    Without the failure-side guard, the recovery path would clear the
    nested target and show the "Could not open app." message instead.
    """
    system = boot
    face = system.quick_ring[0]
    loadwork = _entry('loadwork', 'LoadWorkApp', 'LoadWork')
    beta = _entry(*BETA)
    system.launcher_ring.append(loadwork)
    system.launcher_ring.append(beta)
    start = len(events.refs)
    events.log[:] = []

    system._alarms[:] = []
    calls = []

    def fire():
        calls.append(1)
        system.switch(beta)
    alarm_time = wasp.watch.rtc.t + 1
    system.set_alarm(alarm_time, fire)
    advance(system, 2)

    events.work_on_load = True
    events.fail_on_load = MemoryError
    system.switch(loadwork)

    # The nested switch (beta) won; the failed load did not recover over it.
    assert type(system.app).__name__ == 'BetaApp'
    assert calls == [1], 'the alarm did not fire exactly once'
    assert 'message:Could not open app.' not in events.log
    assert 'od_plugin.loadwork' not in sys.modules
    assert _live_refs(events, start, ':loadwork') == []

    # Leaving beta releases it exactly once.
    system.switch(face)
    assert system.app is face
    assert events.log.count('background:beta') == 1
    assert _live_refs(events, start, ':beta') == []
    assert 'od_plugin.beta' not in sys.modules


def test_scheduled_work_during_background_keeps_target_no_crash(
        boot, events, backlight, monkeypatch):
    """Scheduled work during background() dispatches to the real app.

    The _leaving guard keeps self.app the real application while
    background() runs, so _work() -> _tick() dispatches a due tick and a
    pending touch to it instead of crashing on a placeholder.
    """
    system = boot
    saved_brightness = system.brightness
    nested = _entry('nested', 'NestedApp', 'Nested')
    beta = _entry(*BETA)
    system.launcher_ring.append(nested)
    system.launcher_ring.append(beta)
    start = len(events.refs)
    events.log[:] = []

    system.switch(nested)
    assert type(system.app).__name__ == 'NestedApp'
    system._alarms[:] = []

    events.bg_runs_work = True
    advance(system, 1)
    system.tick_expiry = wasp.watch.rtc.get_uptime_ms() - 1
    monkeypatch.setattr(wasp.watch.touch, 'get_event',
                        lambda: [5, 120, 120])
    system.switch(beta)

    # The requested target stays in front: no CrashApp, no AttributeError.
    assert type(system.app).__name__ == 'BetaApp'
    # The due tick and pending touch dispatched to NestedApp during its
    # background(), exactly once each.
    assert events.log.count('tick:nested') == 1
    assert events.log.count('touch:nested') == 1
    assert events.log.count('background:nested') == 1
    assert system.brightness == saved_brightness
    assert _live_refs(events, start, ':nested') == []
    assert 'od_plugin.nested' not in sys.modules


# --- Enabling and restoring without loading ---------------------------------

OD_ALPHA = ('od_plugin.alpha.AlphaApp', 'AlphaApp', 'Alpha', 'icons.app')
OD_BETA = ('od_plugin.beta.BetaApp', 'BetaApp', 'Beta', 'icons.app')


@pytest.fixture
def od_boot(monkeypatch, tmp_path, events, plugin_pkg):
    """A booted watch whose registry lists only the fixture apps.

    The list is installed before the boot, so the default registry's
    About entry never enters the ring and the whole-ring assertions of
    the tests below see only these fixtures.
    """
    monkeypatch.setattr(appregistry, 'on_demand_list', (OD_ALPHA, OD_BETA))
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


def _od_entries(system):
    return [a for a in system.launcher_ring
            if type(a).__name__ == 'OnDemandEntry']


def test_register_listed_app_adds_entry_without_loading(events, od_boot):
    system = od_boot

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


def test_register_listed_app_keeps_one_ring_member(events, od_boot):
    system = od_boot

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


def test_register_listed_app_sorted_by_name(od_boot):
    system = od_boot
    system.register('od_plugin.beta.BetaApp')
    system.register('od_plugin.alpha.AlphaApp')
    assert [a.NAME for a in _od_entries(system)] == ['Alpha', 'Beta']


def test_quick_ring_and_watch_face_still_load(events, od_boot):
    system = od_boot

    system.register('od_plugin.alpha.AlphaApp', quick_ring=True)
    assert type(system.quick_ring[-1]).__name__ == 'AlphaApp'
    assert 'import:alpha' in events.log
    assert not _od_entries(system)

    events.log[:] = []
    system.register('od_plugin.beta.BetaApp', watch_face=True)
    assert type(system.quick_ring[0]).__name__ == 'BetaApp'
    assert 'import:beta' in events.log
    assert not _od_entries(system)


def test_unlisted_app_loads_as_before(events, od_boot, monkeypatch):
    system = od_boot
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


def test_unregister_removes_entry(od_boot):
    system = od_boot
    system.register('od_plugin.alpha.AlphaApp')
    assert len(_od_entries(system)) == 1

    module = importlib.import_module('od_plugin.alpha')
    system.unregister(module.AlphaApp)
    assert not _od_entries(system)


# --- The real applications that have opted in ------------------------------
#
# The fixtures above prove the mechanism; these tests run the real
# apps/flashlight.py and wasp/apps/system/about.py through it. conftest
# imports every app module at collection, so each test first removes the
# collection-time module (and the attribute the import bound on its
# parent package) and restores it afterwards: the entry assertions then
# measure what the manager did, and the class an open constructs is a
# fresh one, not the collected class pytest holds a reference to. Note
# the module is released from sys.modules once constructed, as every
# load is, so it is absent while the application is open too.

FLASHLIGHT_TUPLE = ('apps.flashlight.FlashlightApp', 'FlashlightApp',
                    'Torch', 'icons.torch')


@pytest.fixture
def unloaded_flashlight():
    """Drop the collection-time flashlight module, restored afterwards.

    Yields the collected FlashlightApp class, or None when the module was
    never imported: an open must construct a fresh class, proving the
    module was imported when the entry opened.
    """
    import apps
    mod = sys.modules.pop('apps.flashlight', None)
    collected = mod.FlashlightApp if mod is not None else None
    if mod is not None:
        del apps.flashlight
    try:
        yield collected
    finally:
        if mod is not None:
            sys.modules['apps.flashlight'] = mod
            apps.flashlight = mod


@pytest.fixture
def unloaded_about():
    """Drop the collection-time about module, restored afterwards.

    Yields the collected AboutApp class, or None, as above.
    """
    import apps.system
    mod = sys.modules.pop('apps.system.about', None)
    collected = mod.AboutApp if mod is not None else None
    if mod is not None:
        del apps.system.about
    try:
        yield collected
    finally:
        if mod is not None:
            sys.modules['apps.system.about'] = mod
            apps.system.about = mod


def _count_backgrounds(app):
    """Count background() calls on one instance, still running the real one."""
    calls = []
    original = app.background

    def counting():
        calls.append(1)
        original()

    app.background = counting
    return calls


def _refs(app):
    gc.collect()
    return weakref.ref(app), weakref.ref(type(app))


def _dead(refs):
    gc.collect()
    return all(ref() is None for ref in refs)


def test_real_flashlight_opens_closes_reopens_and_sleeps(
        unloaded_flashlight, boot, backlight, monkeypatch):
    """The real Torch: an entry until opened, brightness back on close."""
    collected = unloaded_flashlight
    system = boot
    face = system.quick_ring[0]
    saved_brightness = system.brightness

    # A test configuration enabling the real app: wasp.toml stays as it is.
    monkeypatch.setattr(appregistry, 'on_demand_list', (FLASHLIGHT_TUPLE,))
    system.register('apps.flashlight.FlashlightApp')

    assert 'apps.flashlight' not in sys.modules
    entries = [a for a in system.launcher_ring
               if getattr(a, 'CLASS', None) == 'FlashlightApp']
    assert len(entries) == 1
    entry = entries[0]
    assert entry.NAME == 'Torch'
    assert entry.ICON is icons.torch

    # Open through the launcher: imported, constructed, foregrounded. The
    # fresh class proves the import happened at the open, and the module
    # is already released again, as every load releases it.
    launch_via_launcher(system, entry)
    app = system.app
    assert type(app).__name__ == 'FlashlightApp'
    assert type(app) is not collected
    assert 'apps.flashlight' not in sys.modules
    assert system.brightness == 3
    calls = _count_backgrounds(app)
    refs = _refs(app)

    # Close: backgrounded once, brightness restored, everything released,
    # the entry kept. The local reference goes first: it would keep the
    # instance alive on its own.
    del app
    system.switch(face)
    assert calls == [1]
    assert system.app is face
    assert system.brightness == saved_brightness
    assert _dead(refs)
    assert 'apps.flashlight' not in sys.modules
    assert entry in system.launcher_ring

    # Reopen: a fresh instance -- the first is dead, asserted above.
    launch_via_launcher(system, entry)
    app2 = system.app
    assert type(app2).__name__ == 'FlashlightApp'
    assert app2._ntouch == 1
    assert system.brightness == 3
    refs2 = _refs(app2)

    # Sleep releases it too, with the brightness restored.
    system.sleep()
    del app2
    assert system.app is face
    assert system.brightness == saved_brightness
    assert _dead(refs2)
    assert 'apps.flashlight' not in sys.modules
    assert entry in system.launcher_ring


def test_real_about_is_an_entry_until_opened(unloaded_about, boot):
    """The real About: an entry in the default registry, pages intact."""
    collected = unloaded_about
    system = boot
    face = system.quick_ring[0]

    entries = [a for a in system.launcher_ring
               if getattr(a, 'CLASS', None) == 'AboutApp']
    assert len(entries) == 1
    entry = entries[0]
    assert entry.NAME == 'About'
    assert entry.ICON is icons.about
    assert 'apps.system.about' not in sys.modules

    # Open through the launcher; a fresh class proves the import happened.
    launch_via_launcher(system, entry)
    app = system.app
    assert type(app).__name__ == 'AboutApp'
    assert type(app) is not collected
    assert 'apps.system.about' not in sys.modules
    assert app._page == 0
    assert app._pages >= 2
    # Swiping cycles the pages with wrap-around, both ways.
    for _ in range(app._pages):
        app.swipe((wasp.EventType.UP, 120, 120))
    assert app._page == 0
    app.swipe((wasp.EventType.DOWN, 120, 120))
    assert app._page == app._pages - 1
    calls = _count_backgrounds(app)
    refs = _refs(app)

    # Close: backgrounded once, released, the entry kept. The local
    # reference goes first: it would keep the instance alive on its own.
    del app
    system.switch(face)
    assert calls == [1]
    assert system.app is face
    assert _dead(refs)
    assert 'apps.system.about' not in sys.modules
    assert entry in system.launcher_ring

    # Reopen works.
    launch_via_launcher(system, entry)
    assert type(system.app).__name__ == 'AboutApp'
    assert system.app._page == 0
