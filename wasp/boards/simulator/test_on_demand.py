# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijnen

"""On-demand launcher entries: load on open, release on close.

These tests drive the real :py:class:`wasp.Manager` on the fake hardware of
``test_lifecycle`` with fixture apps in a temporary package.  The fixture
apps record events and weak references through a tracker module that holds
no app object; this lets the tests prove the module is not imported before
opening, that each open constructs and foregrounds once, that closing
backgrounds once and releases the instance, class and module over repeated
cycles, and that a module shared with another app is not evicted.
"""

import gc
import importlib
import sys
import types

import pytest

import icons
import wasp
from test_lifecycle import launch_via_launcher, start_watch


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


@pytest.fixture
def events(monkeypatch):
    """Event log and weak references shared by the fixture apps."""
    mod = types.ModuleType('od_events')
    mod.log = []
    mod.refs = []
    mod.import_checks = []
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
        "import sys\n"
        "import weakref\n"
        "import od_events\n"
        "od_events.log.append('import:fail_import')\n"
        "od_events.refs.append(\n"
        "    ('module:fail_import', weakref.ref(sys.modules[__name__])))\n"
        "raise ImportError('broken module body')\n")
    (pkg / 'fail_init.py').write_text(
        "import sys\n"
        "import weakref\n"
        "import od_events\n"
        "od_events.log.append('import:fail_init')\n"
        "od_events.refs.append(\n"
        "    ('module:fail_init', weakref.ref(sys.modules[__name__])))\n"
        "\n"
        "class FailInitApp():\n"
        "    ON_DEMAND = True\n"
        "    NAME = 'FailInit'\n"
        "    ICON = None\n"
        "\n"
        "    def __init__(self):\n"
        "        raise MemoryError('no room')\n"
        "\n"
        "    def foreground(self):\n"
        "        pass\n"
        "\n"
        "    def background(self):\n"
        "        pass\n"
        "\n"
        "od_events.refs.append(\n"
        "    ('class:fail_init', weakref.ref(FailInitApp)))\n")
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


def _entry(module, cls, name):
    return wasp.OnDemandEntry(
        'od_plugin.{}.{}'.format(module, cls), cls, name, icons.app)


ALPHA = ('alpha', 'AlphaApp', 'Alpha')
BETA = ('beta', 'BetaApp', 'Beta')
FAIL_IMPORT = ('fail_import', 'FailImportApp', 'FailImport')
FAIL_INIT = ('fail_init', 'FailInitApp', 'FailInit')


class QuietApp():
    """A resident app that subscribes to neither events nor ticks."""
    NAME = 'Quiet'

    def foreground(self):
        pass

    def background(self):
        pass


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


def test_failed_import_releases_and_raises(boot, events):
    system = boot
    face = system.quick_ring[0]
    entry = _entry(*FAIL_IMPORT)
    system.launcher_ring.append(entry)
    start = len(events.refs)

    try:
        system.switch(entry)
    except ImportError:
        pass
    else:
        pytest.fail('failed import did not raise')

    assert system.app is None
    assert 'od_plugin.fail_import' not in sys.modules
    assert not hasattr(sys.modules['od_plugin'], 'fail_import')
    gc.collect()
    alive = [name for name, ref in events.refs[start:]
             if ref() is not None]
    assert alive == [], alive
    system.switch(face)
    assert system.app is face


def test_failed_constructor_releases_and_raises(boot, events):
    system = boot
    face = system.quick_ring[0]
    entry = _entry(*FAIL_INIT)
    good = _entry(*ALPHA)
    system.launcher_ring.extend([entry, good])
    start = len(events.refs)

    try:
        system.switch(entry)
    except MemoryError:
        pass
    else:
        pytest.fail('failed constructor did not raise')

    assert system.app is None
    assert 'od_plugin.fail_init' not in sys.modules
    assert not hasattr(sys.modules['od_plugin'], 'fail_init')
    gc.collect()
    alive = [name for name, ref in events.refs[start:]
             if ref() is not None]
    assert alive == [], alive

    system.switch(good)
    assert type(system.app).__name__ == 'AlphaApp'
    system.switch(face)
    assert system.app is face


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
