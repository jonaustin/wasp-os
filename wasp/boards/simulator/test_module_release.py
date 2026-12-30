# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""A built-in app switched off gives back its module, not its instance only.

``Manager.register()`` imports an application's module, and the import
machinery binds that module as an attribute of its parent package as well
(``import apps.user.timer`` sets ``timer`` on ``apps.user``).  Deleting the
module from ``sys.modules`` alone left that attribute behind, so the package
kept the module and its class alive after the instance had left the ring: at
boot, when the saved settings drop a default application; through
``unregister()``; and through the Software app's switch-off.  On the 32-bit
emulator that held 592 B for Timer and 848 B for Alarm.

These tests run the real :py:class:`wasp.Manager` on the fake hardware of
``test_lifecycle`` and check the references and the behaviour: nothing of a
dropped built-in stays reachable, an enabled application keeps working once
its module is released (alarms and running timers), failed loads release what
they bound, and an application another one imports (Week Clock imports Clock)
keeps working when the other is switched off, in either load order.  Bytes
are not measured here: the simulator is CPython, and the emulator figures
come from the tracked baseline reports ``docs/ARCHITECTURE.md`` cites.
"""

import gc
import sys
import time
import weakref

import pytest

import wasp
# pytest finds fixtures by their name in this module's namespace.
from test_lifecycle import (start_watch, _by_name, _leave_fire_and_check,
                            _wrapped_alert)


@pytest.fixture
def boot(monkeypatch, tmp_path):
    """A booted watch on fake hardware, restored afterwards."""
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


# The applications the saved settings drop at boot on the emulator, and the
# module each one lives in.
_DROPPED = {'timer': 'TimerApp', 'alarm': 'AlarmApp'}
_CLOCK = 'apps.user.clock.ClockApp'
_WEEK_CLOCK = 'apps.user.week_clock.WeekClockApp'
# A face that imports only wasp, so a boot with it leaves Clock out of the
# picture until a test registers it.
_CHRONO = ('apps.user.chrono.ChronoApp', True, False, True)


def _user_pkg():
    """The ``apps.user`` package; it exists once any user app was imported."""
    pkg = sys.modules.get('apps.user')
    assert pkg is not None, 'apps.user was never imported'
    return pkg


def _released(name):
    """The module ``apps.user.<name>`` is in neither module cache."""
    assert 'apps.user.' + name not in sys.modules, \
        'apps.user.' + name + ' is still in sys.modules'
    assert not hasattr(_user_pkg(), name), \
        'apps.user still holds the ' + name + ' module as an attribute'


def _instances(system, cls):
    ring = system.launcher_ring + system.quick_ring
    return [a for a in ring if type(a).__name__ == cls]


def _runs(system, *apps):
    """Each app takes the foreground and, if it asks for ticks, ticks."""
    for app in apps:
        system.switch(app)
        assert system.app is app
        if 'tick' in dir(app):
            app.tick(1)
    system.switch(system.quick_ring[0])


@pytest.mark.parametrize('name', sorted(_DROPPED))
def test_boot_drops_release_the_module(name, monkeypatch, tmp_path):
    """A default app the saved settings leave out leaves no module behind.

    Fails on the old code on ``hasattr``: the instance is dropped from the
    ring but ``apps.user.timer`` keeps the module, its class and globals.
    """
    with start_watch(monkeypatch, tmp_path, settings={'apps': []}) as system:
        assert not _instances(system, _DROPPED[name])
        _released(name)


def test_unregister_releases_the_module(boot):
    """unregister() and the Software app's removal both leave it gone."""
    system = boot

    timer = _by_name(system.launcher_ring, 'Timer')
    system.unregister(type(timer))
    del timer
    assert not _instances(system, 'TimerApp')
    _released('timer')

    # The Software app removes the entry from the ring itself (software.py).
    alarm = _by_name(system.launcher_ring, 'Alarm')
    system.launcher_ring.remove(alarm)
    del alarm
    assert not _instances(system, 'AlarmApp')
    _released('alarm')


@pytest.fixture
def plugin_pkg(tmp_path, monkeypatch):
    """A real package under tmp_path that register() can import a module from.

    start_watch() puts only ``tmp_path/apps`` on sys.path, so this prepends
    ``tmp_path`` itself.  The package leaves ``sys.modules`` with the test.
    """
    pkg = tmp_path / 'apps_plugin'
    pkg.mkdir()
    (pkg / '__init__.py').write_text('')
    monkeypatch.syspath_prepend(str(tmp_path))
    yield pkg
    sys.modules.pop('apps_plugin', None)


@pytest.fixture
def reported(monkeypatch):
    """The exceptions handed to sys.print_exception()."""
    seen = []
    monkeypatch.setattr(sys, 'print_exception',
                        lambda e, *args: seen.append(e))
    return seen


def test_failed_constructor_releases_the_module(plugin_pkg, reported):
    """A module whose class failed to construct is released like any other.

    The import succeeded, so the module was bound to its parent package;
    only the constructor failed.  Fails on the old code on ``hasattr``.
    """
    (plugin_pkg / 'broken.py').write_text(
        'class BrokenApp():\n'
        '    NAME = "Broken"\n'
        '    def __init__(self):\n'
        "        raise MemoryError('memory allocation failed, "
        "allocating 4096 bytes')\n")
    wasp.Manager().register('apps_plugin.broken.BrokenApp', no_except=True)
    assert [type(e) for e in reported] == [MemoryError]
    assert 'apps_plugin.broken' not in sys.modules
    assert not hasattr(sys.modules['apps_plugin'], 'broken')


def test_failed_module_body_leaves_nothing_to_release(plugin_pkg, reported):
    """A module whose body failed was never bound: register() must not try.

    Both MicroPython (an NLR callback in builtinimport.c) and CPython remove
    a module from sys.modules when its body raises, and never set it on the
    parent package.  On the watch ``delattr`` of a missing module attribute
    raises KeyError, not AttributeError, which the CPython simulator cannot
    show: this is why register() guards the deletion with hasattr().
    """
    (plugin_pkg / 'crash.py').write_text(
        'raise ImportError("broken inside")\n')
    wasp.Manager().register('apps_plugin.crash.NoApp', no_except=True)
    # One exception, the module's own; nothing from the cleanup.
    assert [type(e) for e in reported] == [ImportError]
    assert 'apps_plugin.crash' not in sys.modules
    assert not hasattr(sys.modules['apps_plugin'], 'crash')


def test_reenable_returns_to_a_clean_state(boot):
    """Each disable frees the whole module; the next enable builds a new one.

    Fails on the old code: ``apps.user.timer`` kept every dropped module, so
    its class was never collected.
    """
    system = boot
    classes = []
    for _ in range(3):
        timer = _by_name(system.launcher_ring, 'Timer')
        # Only a weak reference to the class, so the test is not what keeps
        # it alive.
        classes.append(weakref.ref(type(timer)))
        system.unregister(type(timer))
        del timer
        gc.collect()
        assert classes[-1]() is None, 'the dropped Timer class is still alive'
        _released('timer')

        system.register('apps.user.timer.TimerApp')
        again = _by_name(system.launcher_ring, 'Timer')
        assert again.NAME == 'Timer'
        assert type(again).__module__ == 'apps.user.timer'
        _runs(system, again)
        # The instance keeps its class alive; do not let this local be what
        # holds the next cycle's.
        del again

    assert [c() for c in classes] == [None, None, None]


@pytest.mark.parametrize('order', ['clock-first', 'week_clock-first'])
def test_shared_import_both_orders(order, monkeypatch, tmp_path):
    """Week Clock subclasses Clock's class; each survives the other going off.

    Week Clock does ``from apps.user.clock import ClockApp``, so Clock's
    module is loaded by Week Clock whether or not Clock itself is ever
    registered, and register() only ever releases the module *it* imported.
    Fails on the old code on ``hasattr`` for whichever of the two it
    registered first is checked last.

    Not asserted, and a known remaining reference for wasp-os-yvm.8: when a
    fresh boot registers Clock *before* Week Clock, Week Clock's own import
    re-loads ``apps.user.clock`` and leaves it in ``sys.modules`` and on
    ``apps.user`` until Clock is registered.  Also not asserted here: that
    ``ClockApp`` is collected.  The shared ``wasp.system`` booted the default
    Week Clock face at import and conftest imported ``watch_faces.week_clock``,
    so the session holds that class for the whole run regardless.
    """
    with start_watch(monkeypatch, tmp_path, autoload_list=[_CHRONO]) as system:
        names = (['clock', 'week_clock'] if order == 'clock-first'
                 else ['week_clock', 'clock'])
        specs = {'clock': _CLOCK, 'week_clock': _WEEK_CLOCK}
        for name in names:
            system.register(specs[name])

        # register()'s own import is released in either order.
        _released('week_clock')
        if order == 'week_clock-first':
            # Clock's module was loaded by Week Clock first; register() for
            # Clock found it cached and releases it.  Its instance's class
            # keeps the module globals alive.
            _released('clock')

        clock = _by_name(system.launcher_ring, 'Clock')
        week = _by_name(system.launcher_ring, 'WeekClk')
        _runs(system, clock, week)

        # Clock off: Week Clock, built on Clock's class, still runs.
        system.unregister(type(clock))
        del clock
        gc.collect()
        _runs(system, week)
        _released('week_clock')

        # Clock on again, Week Clock off: Clock still runs.
        system.register(_CLOCK)
        clock = _by_name(system.launcher_ring, 'Clock')
        system.unregister(type(week))
        del week
        gc.collect()
        _runs(system, clock)
        _released('week_clock')


def _arm(name, system):
    """Start a countdown / set an alarm: (app, calls, callback, time)."""
    calls = []
    if name == 'timer':
        app = _by_name(system.launcher_ring, 'Timer')
        callback = _wrapped_alert(app, calls)
        app.minutes.value = 1
        app._start()
        return app, calls, callback, app.current_alarm

    app = _by_name(system.launcher_ring, 'Alarm')
    callback = _wrapped_alert(app, calls)
    # As the companion does: the next minute.  background() arms it once.
    now = time.localtime(wasp.watch.rtc.t)
    system.switch(app)
    app.set_alarms([(now[3], now[4] + 1, 0x80)])
    system.switch(system.quick_ring[0])
    return app, calls, callback, app.pending_alarms[0]


@pytest.mark.parametrize('name', sorted(_DROPPED))
def test_enabled_app_keeps_running_after_release(name, boot):
    """An enabled app works once its module reference is released.

    The instance keeps its class and the module globals alive, so the alarm
    still fires and brings the app to the front.  The release assertion fails
    on the old code; the firing is what must keep working with the fix.
    """
    system = boot
    _released(name)

    app, calls, callback, alarm_time = _arm(name, system)
    assert alarm_time > wasp.watch.rtc.t
    _leave_fire_and_check(system, system.quick_ring[0], calls, callback,
                          alarm_time)
    assert system.app is app
