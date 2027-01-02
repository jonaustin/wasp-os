# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""Launcher lifecycle behaviour: background work, app state and recovery.

These tests drive the real :py:class:`wasp.Manager` through the transitions
a launcher release must not break: leaving an app while its alarm is
pending, sleeping and waking, rebooting, and booting past a broken upload.
Everything runs on fake hardware with a clock the test controls, so no
device is needed and nothing is written outside the pytest tmp directory.

The scenarios here are new; the existing simulator tests already cover
stopwatch start/stop, settings restore, face selection within a session,
Software toggles within a session, alarm stop/snooze and boot-time import
failures.  This module extends rather than duplicates them.

Pre-existing failures and quirks documented here (not redefined as
correct, see the wasp-os-yvm.2 handoff):

* ``register()`` deletes each imported module from ``sys.modules``, so a
  second ``register_defaults()`` in one process misses the
  ``isinstance(app, StepCounterApp)`` -> ``StepLogger`` special case.
  ``start_watch()`` and ``reboot()`` compensate explicitly.
* ``StepLogger._tick`` assigns ``steps - self._steps`` into ``array('H')``:
  after a midnight reset that drops the count, a following logger tick
  raises ``OverflowError`` in CPython.  Test 6 cancels the logger tick to
  keep the midnight reset itself observable, rather than asserting the
  underflow away.
* ``StepCounterApp._today()`` is the UTC day while the midnight alarm is
  local, so in UTC+N the ``resume()`` day argument can repeat across
  midnight.  Tests assert the observable reset and re-armed alarm instead.
* Standalone single-file runs of the older simulator tests fail on the
  uninitialized shared ``wasp.system``; this module self-initializes at
  import so it works standalone.
"""

import contextlib
import importlib
import json
import sys
import time

import pytest

import appregistry
import steplogger
import wasp
import widgets

# Mirror test_smoke.py: bring the shared system up once at import, so the
# module also works as a standalone run (the autouse fresh_face fixture in
# conftest needs quick_ring[0] to exist).  A no-op when test_smoke imports
# later and initializes first.
wasp.system.secondary_init()

# Local noon: away from midnight, so "today's" alarms are unambiguous.
# isdst=-1 lets mktime resolve daylight saving, so this is 12:00 wall
# time in any zone.
EPOCH = time.mktime((2024, 6, 15, 12, 0, 0, 0, 0, -1))


class FakeRTC:
    """A real-time clock that only moves when the test moves it."""

    def __init__(self, t):
        self.t = t
        self._last = None

    def update(self):
        """True once per distinct time, like the real driver."""
        if self.t == self._last:
            return False
        self._last = self.t
        return True

    def time(self):
        return self.t

    def get_localtime(self):
        return time.localtime(self.t)[:8]

    def get_time(self):
        now = self.get_localtime()
        return (now[3], now[4], now[5])

    @property
    def uptime(self):
        return self.t - EPOCH

    def get_uptime_ms(self):
        return int(self.uptime * 1000)

    def set_localtime(self, t):
        import warnings
        warnings.warn('set_localtime() is not supported on simulator')


class FakeAccelerometer:
    """A step counter whose count the test controls.

    ``resume()`` zeroes the count and records the day argument, like the
    real sensor resume; the day itself is not interpreted here.
    """

    def __init__(self):
        self.steps = 0
        self.resume_calls = []

    def reset(self):
        self.steps = 0

    def resume(self, day):
        self.resume_calls.append(day)
        self.steps = 0

    def accel_xyz(self):
        return (0, 0, 0)


@contextlib.contextmanager
def start_watch(monkeypatch, tmp_path, autoload_list=None, settings=None):
    """Boot a fresh Manager on fake hardware, isolated from other tests.

    The watch boots in ``tmp_path`` (settings and flash files land there),
    with ``tmp_path/apps`` on ``sys.path`` for uploaded apps, and the fake
    clock and accelerometer installed on ``wasp.watch``.  On exit the
    shared ``wasp.system``, ``sys.modules`` and the ``apps`` package
    attributes are restored, so nothing leaks into a later test module or
    into build-sim/flash.
    """
    saved_system = wasp.system
    saved_modules = dict(sys.modules)
    packages = _package_attrs(saved_modules)

    monkeypatch.chdir(tmp_path)
    uploads = tmp_path / 'apps'
    uploads.mkdir(exist_ok=True)
    # register()'s upload fallback imports the stripped module name
    monkeypatch.syspath_prepend(str(uploads))

    monkeypatch.setattr(wasp.watch, 'rtc', FakeRTC(EPOCH))
    monkeypatch.setattr(wasp.watch, 'accel', FakeAccelerometer())

    if autoload_list is not None:
        monkeypatch.setattr(appregistry, 'autoload_list', autoload_list)
    if settings is not None:
        with open(str(tmp_path / 'settings.json'), 'w') as f:
            json.dump(settings, f)

    system = wasp.Manager()
    wasp.system = system
    try:
        system.register_defaults()
        # register() deletes each imported module from sys.modules, so on
        # a second registration in one process the StepCounterApp
        # isinstance special case misses; compensate explicitly.
        if not hasattr(system, 'steps'):
            system.steps = steplogger.StepLogger(system)
        system.secondary_init()
        system.keep_awake()
        yield system
    finally:
        wasp.system = saved_system
        for name in list(sys.modules):
            if name not in saved_modules:
                del sys.modules[name]
        sys.modules.update(saved_modules)
        for pkg, attrs in packages:
            live = pkg.__dict__
            for name in [n for n in live if n not in attrs]:
                delattr(pkg, name)
            for name, value in attrs.items():
                if name not in live:
                    setattr(pkg, name, value)


def _package_attrs(saved_modules):
    """The attributes of the packages register() releases modules from.

    register() drops an imported module from sys.modules *and* from its
    parent package.  Restoring sys.modules alone would leave a cached module
    its parent no longer lists -- a state a watch never sees, because every
    import sets both and register() removes both, but one in which
    ``import apps.user.x`` succeeds while the ``apps.user.x`` attribute
    register() then evaluates does not.
    """
    return [(m, dict(m.__dict__)) for n, m in saved_modules.items()
            if n in ('apps', 'apps.user', 'apps.system')]


@pytest.fixture
def boot(monkeypatch, tmp_path):
    """A booted watch on fake hardware, restored afterwards."""
    # Each battery read advances the simulator's charging cycle, so an
    # earlier test can leave this watch on the charger and keep it awake.
    # Pin it before the manager reads it.
    monkeypatch.setattr(wasp.watch.battery, 'power', lambda: False)
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: False)
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


def reboot():
    """Reboot the watch: a fresh Manager over the same fake hardware.

    Sensors persist across a watch reboot, so the fake accelerometer
    keeps its state.  Returns the new system.
    """
    wasp.system = wasp.Manager()
    system = wasp.system
    system.register_defaults()
    if not hasattr(system, 'steps'):
        system.steps = steplogger.StepLogger(system)
    system.secondary_init()
    system.keep_awake()
    return system


def advance(system, seconds, keep_awake=True):
    """Move the fake clock.

    By default the watch is kept awake, so a long advance never trips the
    sleep in _tick().  Pass keep_awake=False to move the clock raw: needed
    while the watch is asleep, and whenever _tick() must be allowed to
    sleep.
    """
    wasp.watch.rtc.t += seconds
    if keep_awake:
        system.keep_awake()


def run_out_alarms(system, limit=400):
    """Tick until the alarm queue is empty or the head is not due.

    _tick() fires at most one alarm per call and only when rtc.update()
    is True, so the clock is moved between ticks.  Raises if the queue
    does not drain within limit ticks.
    """
    rtc = wasp.watch.rtc
    for _ in range(limit):
        if not system._alarms:
            return
        head_time = system._alarms[0][0]
        if head_time > rtc.t:
            return
        rtc.t = max(head_time, rtc.t + 1)
        system.keep_awake()
        system._tick()
    raise AssertionError('alarm queue did not drain in %d ticks' % limit)


def _by_name(ring, name):
    return [a for a in ring if a.NAME == name][0]


def _module_constant(module_name, name):
    # register() deletes app modules from sys.modules, so import fresh;
    # the constants are the same either way.
    return getattr(importlib.import_module(module_name), name)


def _wrapped_alert(app, calls):
    """Replace app._alert with a counting wrapper; return the wrapper.

    The wrapper must be installed before the app arms the alarm, because
    set_alarm() stores whatever self._alert resolves to at that moment.
    """
    original = app._alert

    def wrapped():
        calls.append(1)
        return original()

    app._alert = wrapped
    return wrapped


def launch_via_launcher(system, app):
    """Open an app through the launcher, the way a user does.

    The target slot is resolved from the current launcher_ring by NAME,
    not by object identity, so a ring entry swapped between launches is
    found and launched rather than raising ValueError.
    """
    system.navigate(wasp.EventType.UP)
    launcher = system.launcher
    ring = system.launcher_ring
    slot = [i for i, a in enumerate(ring) if a.NAME == app.NAME][0]
    page = slot // 4
    while launcher._page < page:
        launcher.swipe((wasp.EventType.UP, 0, 0))
    # The launcher draws a 2x2 grid: slot s at x=(s%2)*120, y=(s//2%2)*120
    x = (slot % 2) * 120
    y = (slot // 2 % 2) * 120
    launcher.touch((wasp.EventType.TOUCH, x + 60, y + 60))


def _leave_fire_and_check(system, face, calls, callback, alarm_time):
    """Leave the armed app, run the clock past the alarm and tick it off.

    Asserts the alarm fired exactly once and the fired entry was removed
    from the queue.  Shared by the positive timer/alarm tests and by the
    dropped-callback negative control.
    """
    system.switch(face)
    advance(system, alarm_time + 1 - wasp.watch.rtc.t)
    # _tick() fires at most one alarm per call and only the head, so drain
    # the queue rather than assuming our alarm is first.
    run_out_alarms(system)
    assert calls == [1], 'the alarm did not fire exactly once'
    assert not any(entry[0] == alarm_time and entry[1] is callback
                   for entry in system._alarms), \
        'the fired alarm was not removed from the queue'


def _launch_count_leave_relaunch(system, name, leave=None):
    """Launch through the launcher, count up, leave, relaunch, resume.

    Returns the relaunched instance.  Used by the stateful-upload test
    and by the lost-state negative control, whose leave hook swaps the
    ring entry for a fresh instance between leaving and relaunching.
    """
    app = _by_name(system.launcher_ring, name)
    launch_via_launcher(system, app)
    instance = system.app
    assert instance is app
    for _ in range(3):
        instance.touch((wasp.EventType.TOUCH, 120, 120))
    assert instance.count == 3
    system.navigate(wasp.EventType.HOME)
    assert system.app is system.quick_ring[0]
    if leave is not None:
        leave(system)
    launch_via_launcher(system, app)
    resumed = system.app
    assert resumed is app, 'the relaunched app is not the retained instance'
    assert resumed.count == 3, 'the retained instance lost its state'
    return resumed


def _swap_ring_entry(system):
    """Replace the ring entry with a fresh instance: state lost."""
    ring = system.launcher_ring
    index = [i for i, a in enumerate(ring) if a.NAME == 'Stateful'][0]
    ring[index] = type(ring[index])()


def _upload(tmp_path, name, text):
    """Write an uploaded app into the test's simulated /flash/apps."""
    uploads = tmp_path / 'apps'
    uploads.mkdir(exist_ok=True)
    (uploads / name).write_text(text)


def _tap(app, module):
    """Tap the checkbox of a module in the Software app."""
    index = [entry[0] for entry in app.db].index(module)
    app.page = index // 5
    app._bind_page()
    checkbox = app.widgets[index % 5]
    app.touch((wasp.EventType.TOUCH, 120, checkbox._im[1] + 20))
    return checkbox


def test_timer_fires_once_after_leaving(boot):
    """A running timer alarm fires exactly once after the app is left."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    callback = _wrapped_alert(timer, calls)
    timer.minutes = 1
    timer._start()
    alarm_time = timer.current_alarm

    face = system.quick_ring[0]
    _leave_fire_and_check(system, face, calls, callback, alarm_time)

    assert system.app is timer
    assert timer.state == _module_constant('apps.user.timer', '_RINGING')

    # No second firing: not on a tick at the same time (update() False),
    # and not a second later.
    system._tick()
    advance(system, 1)
    system._tick()
    assert calls == [1]


def test_alarm_fires_once_after_leaving(boot):
    """A companion-set one-shot alarm fires exactly once after leaving."""
    system = boot
    alarm_app = _by_name(system.launcher_ring, 'Alarm')
    calls = []
    callback = _wrapped_alert(alarm_app, calls)

    # The companion API (wasptool) sets a one-shot active alarm for the
    # next minute; open the app first so its background() arms it exactly
    # once.  The armed time is read back rather than computed:
    # _set_pending_alarms() runs its own mktime with isdst=0, which is an
    # hour off the wall clock in a DST zone.
    now = time.localtime(wasp.watch.rtc.t)
    system.switch(alarm_app)
    alarm_app.set_alarms([(now[3], now[4] + 1, 0x80)])
    face = system.quick_ring[0]
    # Leaving the app is what arms the alarm, in background().
    system.switch(face)
    alarm_time = alarm_app.pending_alarms[0]
    assert alarm_time > wasp.watch.rtc.t

    _leave_fire_and_check(system, face, calls, callback, alarm_time)

    assert system.app is alarm_app
    assert alarm_app.page == _module_constant('apps.user.alarm',
                                              '_RINGING_PAGE')


def test_negative_control_dropped_callback(boot):
    """A release that dropped the queued callback would be caught.

    The same helper as the positive timer test runs against a timer whose
    alarm callback was removed from the queue, simulating a release that
    dropped it: the helper's exactly-once assertion must fail.
    """
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    callback = _wrapped_alert(timer, calls)
    timer.minutes = 1
    timer._start()
    alarm_time = timer.current_alarm

    # Simulate the dropped callback.
    system._alarms.remove((alarm_time, callback))

    face = system.quick_ring[0]
    with pytest.raises(AssertionError):
        _leave_fire_and_check(system, face, calls, callback, alarm_time)


def test_stopwatch_progress_survives_switch(boot):
    """Stopwatch progress keeps growing from the retained instance."""
    system = boot
    stopwatch = _by_name(system.quick_ring, 'Stopclock')
    face = system.quick_ring[0]

    system.switch(stopwatch)
    # The fake clock starts at uptime 0, where Stopwatch.start() would
    # store _started_at = 0 and read as "not started"; move the clock off
    # zero first (a real watch is never at uptime 0 when used).
    advance(system, 1)
    stopwatch.press(None, True)
    advance(system, 5)
    system._tick()
    assert stopwatch._timer.count >= 500

    # Leave and come back: a recreated instance would _reset() to 0.
    system.switch(face)
    system.switch(stopwatch)
    advance(system, 3)
    system._tick()
    assert stopwatch._timer.count >= 800
    assert _by_name(system.quick_ring, 'Stopclock') is stopwatch


def test_step_logger_captures_while_hidden(boot):
    """Step samples are logged while the app is never opened."""
    system = boot
    logger = system.steps
    accel = wasp.watch.accel
    face = system.quick_ring[0]
    assert system.app is face  # the step app is never foregrounded

    # _tick() samples at t = self._t before incrementing, so the first
    # recorded sample sits at the construction grid index, not +1.
    i_first = (logger._t % steplogger.DUMP_PERIOD) // steplogger.TICK_PERIOD
    assert 0 <= i_first < steplogger.DUMP_LENGTH

    accel.steps = 100
    dumped = False
    t_dump = None
    for _ in range(steplogger.DUMP_LENGTH):
        advance(system, steplogger.TICK_PERIOD)
        system._tick()
        t_dump = logger._t - steplogger.TICK_PERIOD
        if t_dump % steplogger.DUMP_PERIOD // steplogger.TICK_PERIOD \
                == steplogger.DUMP_LENGTH - 1:
            dumped = True
            break
    assert dumped, 'no dump within %d ticks' % steplogger.DUMP_LENGTH

    # The dump layout is timezone-dependent; compute it at runtime the
    # same way StepLogger does.
    walltime = time.localtime(t_dump)
    midnight = int(time.mktime((walltime[0], walltime[1], walltime[2],
                                0, 0, 0, 0, 0, 0)))
    dump_num = (t_dump - midnight) // steplogger.DUMP_PERIOD
    offset = dump_num * steplogger.DUMP_LENGTH * 2
    fname = 'logs/{}/{}-{}.steps'.format(walltime[0],
                                         '{:02d}'.format(walltime[1]),
                                         '{:02d}'.format(walltime[2]))
    with open(fname, 'rb') as f:
        data = f.read()

    assert len(data) == offset + steplogger.DUMP_LENGTH * 2
    samples = [data[i] | (data[i + 1] << 8) for i in range(0, len(data), 2)]
    assert all(s == 0 for s in samples[:offset // 2]), \
        'the zero padding before the dump slice is not zero'
    recorded = samples[offset // 2:]
    assert recorded[i_first] == 100, 'the first sample is missing'
    assert sum(recorded) == 100, 'the logged total is not the steps added'
    for j in range(steplogger.DUMP_LENGTH):
        if j != i_first:
            assert recorded[j] == 0, 'unexpected sample at %d' % j


def test_step_counter_resets_at_midnight_while_hidden(boot):
    """The daily step reset fires at midnight while the app is hidden."""
    system = boot
    logger = system.steps
    accel = wasp.watch.accel
    step_app = _by_name(system.quick_ring, 'Steps')

    # The logger's next tick would sample the negative delta after the
    # reset (pre-existing unsigned underflow, documented in the module
    # docstring); take it out of the picture so the reset itself is what
    # this test observes.
    assert system.cancel_alarm(None, logger._tick)

    accel.steps = 777
    wake = step_app._wake
    # Advance past the app's own midnight alarm (local, from its mktime).
    advance(system, wake - wasp.watch.rtc.t + 60)
    system._tick()

    assert accel.steps == 0, 'the sensor was not reset at midnight'
    assert len(accel.resume_calls) == 2, \
        'resume() was not called again for the new day'
    assert step_app._wake == wake + 24 * 60 * 60, 'the alarm was not re-armed'
    assert any(t == step_app._wake and cb == step_app._reset
               for t, cb in system._alarms), \
        'the midnight alarm is not back in the queue'


def test_stateful_upload_resumes_from_retained_instance(tmp_path,
                                                        monkeypatch):
    """A stateful uploaded app resumes on the same instance after HOME."""
    _upload(tmp_path, 'stateful_upload.py',
            'class StatefulUploadApp():\n'
            '    NAME = "Stateful"\n'
            '    def __init__(self):\n'
            '        self.count = 0\n'
            '    def foreground(self):\n'
            '        pass\n'
            '    def touch(self, event):\n'
            '        self.count += 1\n'
            '    def background(self):\n'
            '        pass\n')
    with start_watch(monkeypatch, tmp_path) as system:
        system.register('apps.stateful_upload.StatefulUploadApp')
        resumed = _launch_count_leave_relaunch(system, 'Stateful')
        assert resumed.count == 3


def test_negative_control_lost_state(tmp_path, monkeypatch):
    """A release that lost the retained instance would be caught.

    The same helper as the resident-instance test runs against a ring
    entry swapped for a fresh instance between leaving and relaunching:
    the relaunched app is not the retained one, and the helper's
    resumed-state assertion must fail.
    """
    _upload(tmp_path, 'stateful_upload.py',
            'class StatefulUploadApp():\n'
            '    NAME = "Stateful"\n'
            '    def __init__(self):\n'
            '        self.count = 0\n'
            '    def foreground(self):\n'
            '        pass\n'
            '    def touch(self, event):\n'
            '        self.count += 1\n'
            '    def background(self):\n'
            '        pass\n')
    with start_watch(monkeypatch, tmp_path) as system:
        system.register('apps.stateful_upload.StatefulUploadApp')
        with pytest.raises(AssertionError):
            _launch_count_leave_relaunch(system, 'Stateful',
                                         leave=_swap_ring_entry)


def test_uploaded_state_persists_across_reboot(tmp_path, monkeypatch):
    """A restart-safe uploaded app resumes its count from flash."""
    _upload(tmp_path, 'persist_upload.py',
            'class PersistUploadApp():\n'
            '    NAME = "Persist"\n'
            '    def __init__(self):\n'
            '        self.count = 0\n'
            '        try:\n'
            "            with open('count.txt') as f:\n"
            '                self.count = int(f.read())\n'
            '        except OSError:\n'
            '            pass\n'
            '    def foreground(self):\n'
            '        pass\n'
            '    def touch(self, event):\n'
            '        self.count += 1\n'
            "        with open('count.txt', 'w') as f:\n"
            '            f.write(str(self.count))\n'
            '    def background(self):\n'
            '        pass\n')
    with start_watch(monkeypatch, tmp_path, settings={
            'apps': ['apps.persist_upload.PersistUploadApp']}):
        app = _by_name(wasp.system.launcher_ring, 'Persist')
        wasp.system.switch(app)
        app.touch((wasp.EventType.TOUCH, 120, 120))
        app.touch((wasp.EventType.TOUCH, 120, 120))
        assert app.count == 2
        assert (tmp_path / 'count.txt').read_text() == '2'

        rebooted = reboot()
        fresh = _by_name(rebooted.launcher_ring, 'Persist')
        assert fresh is not app, 'the reboot did not build a fresh instance'
        assert fresh.count == 2, 'the uploaded state did not persist'


def test_software_toggle_survives_reboot(tmp_path, monkeypatch):
    """An app enabled in Software is found after a reboot, and gone."""
    _upload(tmp_path, 'good_upload.py',
            'class GoodUploadApp():\n    NAME = "Good"\n')
    with start_watch(monkeypatch, tmp_path) as system:
        software = _by_name(system.launcher_ring, 'Software')
        system.switch(software)
        _tap(software, 'apps.good_upload')
        assert _by_name(system.launcher_ring, 'Good').NAME == 'Good'

        # Software writes settings.json in background(), not on tap.
        system.switch(system.quick_ring[0])
        rebooted = reboot()

        # Found the way wasptool and the companion do: by class name in
        # the launcher ring, and via the settings entry's module stem.
        names = [type(a).__name__ for a in rebooted.launcher_ring]
        assert 'GoodUploadApp' in names
        settings = json.loads((tmp_path / 'settings.json').read_text())
        assert 'apps.good_upload.GoodUploadApp' in settings['apps']
        module = importlib.import_module('good_upload')
        assert module.GoodUploadApp.__name__ == 'GoodUploadApp'

        # Untap it, leave, and reboot again: gone for good.
        software2 = _by_name(rebooted.launcher_ring, 'Software')
        rebooted.switch(software2)
        _tap(software2, 'apps.good_upload')
        assert 'GoodUploadApp' not in \
            [type(a).__name__ for a in rebooted.launcher_ring]
        rebooted.switch(rebooted.quick_ring[0])
        again = reboot()
        assert 'GoodUploadApp' not in \
            [type(a).__name__ for a in again.launcher_ring]


def test_saved_face_survives_reboot(tmp_path, monkeypatch):
    """The face chosen in Faces is the face after a reboot."""
    with start_watch(monkeypatch, tmp_path) as system:
        assert type(system.quick_ring[0]).__name__ == 'WeekClockApp'
        faces_app = _by_name(system.launcher_ring, 'Faces')
        system.switch(faces_app)
        faces_app.swipe((wasp.EventType.UP, 0, 0))
        chosen_module, chosen_label = faces_app.choices[faces_app.choice]
        chosen_name = chosen_label + 'App'
        assert chosen_name != 'WeekClockApp'
        assert type(system.quick_ring[0]).__name__ == chosen_name

        # Faces saves the choice when it goes to the background.
        system.navigate(wasp.EventType.HOME)
        settings = json.loads((tmp_path / 'settings.json').read_text())
        assert settings['face'] == '{}.{}'.format(chosen_module, chosen_name)

        rebooted = reboot()
        face = rebooted.quick_ring[0]
        # wasptool's face_class() assumption: the class name is label+App.
        assert type(face).__name__ == chosen_name
        assert type(face).__module__ == chosen_module
        assert rebooted.app is face
        face.tick(1)  # renders under the fake clock
        assert rebooted.app is face


def test_boot_survives_broken_autoload(tmp_path, monkeypatch):
    """A constructor MemoryError and a missing module do not stop boot."""
    _upload(tmp_path, 'broken_upload.py',
            'class BrokenApp():\n'
            '    NAME = "Broken"\n'
            '    def __init__(self):\n'
            "        raise MemoryError('memory allocation failed, "
            "allocating 4096 bytes')\n")
    seen = []
    monkeypatch.setattr(sys, 'print_exception', lambda e, *a: seen.append(e))
    autoload = list(appregistry.autoload_list) + [
        ('apps.broken_upload.BrokenApp', False, False, True),
        ('apps.gone_upload.GoneUploadApp', False, False, True),
    ]
    with start_watch(monkeypatch, tmp_path, autoload_list=autoload) as system:
        assert len(seen) == 2
        assert any(isinstance(e, MemoryError) for e in seen)
        assert any(isinstance(e, ImportError) for e in seen)

        # The home face is up and renders.
        face = system.quick_ring[0]
        assert type(face).__name__ == 'WeekClockApp'
        assert system.app is face

        # The Software app still opens.
        software = _by_name(system.launcher_ring, 'Software')
        system.switch(software)
        assert software.db


def test_boot_survives_missing_upload_in_settings(tmp_path, monkeypatch):
    """An upload listed in settings that is gone does not stop boot."""
    seen = []
    monkeypatch.setattr(sys, 'print_exception', lambda e, *a: seen.append(e))
    with start_watch(monkeypatch, tmp_path,
                     settings={'apps': ['apps.gone_upload.GoneUploadApp']}):
        system = wasp.system
        assert len(seen) == 1
        assert isinstance(seen[0], ImportError)
        assert 'GoneUploadApp' not in \
            [type(a).__name__ for a in system.launcher_ring]

        face = system.quick_ring[0]
        assert system.app is face
        software = _by_name(system.launcher_ring, 'Software')
        system.switch(software)
        assert software.db


def test_navigation_calls_background_and_keeps_rings(tmp_path, monkeypatch):
    """Leaving an app calls background() once; rings stay visible."""
    _upload(tmp_path, 'record_upload.py',
            'class RecordUploadApp():\n'
            '    NAME = "Record"\n'
            '    def __init__(self):\n'
            '        self.background_calls = 0\n'
            '    def foreground(self):\n'
            '        pass\n'
            '    def background(self):\n'
            '        self.background_calls += 1\n')
    with start_watch(monkeypatch, tmp_path) as system:
        system.register('apps.record_upload.RecordUploadApp')
        record = _by_name(system.launcher_ring, 'Record')
        quick_before = [a.NAME for a in system.quick_ring]
        launcher_before = [a.NAME for a in system.launcher_ring]
        assert launcher_before == sorted(launcher_before)
        face = system.quick_ring[0]

        # The launcher has no background(); leaving it is safe.
        assert 'background' not in dir(system.launcher)
        system.navigate(wasp.EventType.UP)
        assert system.app is system.launcher
        system.navigate(wasp.EventType.DOWN)
        assert system.app is face

        # background() runs exactly when the stub is left, not on entry.
        launch_via_launcher(system, record)
        assert system.app is record
        assert record.background_calls == 0
        system.navigate(wasp.EventType.DOWN)
        assert system.app is face
        assert record.background_calls == 1
        launch_via_launcher(system, record)
        assert record.background_calls == 1
        system.navigate(wasp.EventType.HOME)
        assert record.background_calls == 2

        # LEFT/RIGHT wrap around the quick ring.
        system.navigate(wasp.EventType.RIGHT)
        assert system.app is system.quick_ring[-1]
        assert system.app is not face
        system.navigate(wasp.EventType.LEFT)
        assert system.app is face

        # Ring membership and order unchanged: residency stays visible
        # to the tools that discover apps through the rings.
        assert [a.NAME for a in system.quick_ring] == quick_before
        assert [a.NAME for a in system.launcher_ring] == launcher_before


def test_alarm_wakes_asleep_watch(boot):
    """A pending alarm wakes a sleeping watch exactly once."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    _wrapped_alert(timer, calls)
    timer.minutes = 1
    timer._start()
    alarm_time = timer.current_alarm
    face = system.quick_ring[0]

    # Enter sleep with a raw move: keep_awake() would push sleep_at back
    # into the future and _tick() would not sleep.
    advance(system, 20, keep_awake=False)
    system._tick()
    assert system.sleep_at is None

    # Jump past the alarm while still asleep.
    wasp.watch.rtc.t = alarm_time + 1
    assert system.sleep_at is None

    # Spy on the wake path before running it for real.
    wake_calls = []
    original_wake = system.wake

    def counting_wake():
        wake_calls.append(1)
        return original_wake()

    face_wakes = []
    original_face_wake = face.wake

    def counting_face_wake():
        face_wakes.append(1)
        return original_face_wake()

    system.wake = counting_wake
    face.wake = counting_face_wake

    system._tick()
    assert wake_calls == [1], 'the watch did not wake exactly once'
    assert face_wakes == [1], 'the face was not woken'
    assert system.app is timer
    assert timer.state == _module_constant('apps.user.timer', '_RINGING')
    assert calls == [1], 'the alarm did not fire exactly once'
    assert system.sleep_at is not None

    # Restore the spies, sleep again and wake by hand: the rings and the
    # face survive the sleep.
    system.wake = original_wake
    face.wake = original_face_wake
    quick_before = [a.NAME for a in system.quick_ring]
    launcher_before = [a.NAME for a in system.launcher_ring]

    # A ringing timer keeps the watch awake from its own tick, so stop it
    # first (as a user would), then sleep again.
    timer.touch((wasp.EventType.TOUCH, 120, 120))
    advance(system, 20, keep_awake=False)
    system._tick()
    assert system.sleep_at is None
    system.wake()
    assert [a.NAME for a in system.quick_ring] == quick_before
    assert [a.NAME for a in system.launcher_ring] == launcher_before
    assert system.quick_ring[0] is face
    assert system.app is face
    # Switching to the face renders.
    system.app = None
    system.switch(face)
    assert system.app is face


def _timer_spinners(timer):
    """The widgets.Spinner objects reachable from the timer instance.

    Scans the instance dict, flattening tuples, rather than one private
    attribute name: boot, hidden and running must hold no controls under
    any name.
    """
    found = []
    for value in vars(timer).values():
        if isinstance(value, widgets.Spinner):
            found.append(value)
        elif isinstance(value, tuple):
            found.extend(v for v in value if isinstance(v, widgets.Spinner))
    return found


def test_timer_controls_exist_only_while_editing(boot):
    """The timer holds no spinner widgets except on the edit screen."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    face = system.quick_ring[0]
    stopped = _module_constant('apps.user.timer', '_STOPPED')
    running = _module_constant('apps.user.timer', '_RUNNING')

    # At boot the retained instance holds no controls; the default
    # duration survives as plain numbers.
    assert _timer_spinners(timer) == []
    assert (timer.minutes, timer.seconds) == (10, 0)

    # The edit screen builds the controls, seeded from the numbers.
    system.switch(timer)
    spinners = _timer_spinners(timer)
    assert len(spinners) == 2
    assert [s.value for s in spinners] == [10, 0]

    # Leaving releases them; the numbers keep the duration.
    system.switch(face)
    assert _timer_spinners(timer) == []
    assert (timer.minutes, timer.seconds) == (10, 0)

    # A started countdown runs without controls.  The duration is set
    # while hidden: with no controls present, the numbers are the source.
    timer.minutes = 3
    timer._start()
    assert timer.state == running
    assert _timer_spinners(timer) == []

    # Stopping (as a user does, from the running screen) restores the
    # edit screen, rebuilt from the numbers; so does leaving and returning.
    system.switch(timer)
    timer.touch((wasp.EventType.TOUCH, 120, 120))
    assert timer.state == stopped
    assert [s.value for s in _timer_spinners(timer)] == [3, 0]
    system.switch(face)
    assert _timer_spinners(timer) == []
    system.switch(timer)
    assert [s.value for s in _timer_spinners(timer)] == [3, 0]


def test_timer_stopped_values_survive_navigation(boot):
    """Edited and set-while-hidden durations survive navigation."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    face = system.quick_ring[0]

    # An edit made on the edit screen survives leaving and re-entering.
    system.switch(timer)
    # Up arrow of the minutes spinner (x 50..110, upper half y 60..120);
    # the spinner is constructed with incr=1 (the 2 is the digit count).
    timer.touch((wasp.EventType.TOUCH, 80, 90))
    assert timer._spinners[0].value == 11
    system.switch(face)
    assert timer.minutes == 11, 'the edit was not synced back on release'
    system.switch(timer)
    assert timer._spinners[0].value == 11, 'the edit was not restored'

    # A value set while stopped and hidden is shown on re-entry too.
    system.switch(face)
    timer.minutes = 7
    system.switch(timer)
    assert timer._spinners[0].value == 7


def test_timer_cancel_restart_rings_once(boot):
    """Cancel then restart leaves exactly one alarm, firing once."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    callback = _wrapped_alert(timer, calls)
    stopped = _module_constant('apps.user.timer', '_STOPPED')

    timer.minutes = 1
    timer._start()
    # Cancel as a user does: touching the screen while running stops it
    # and cancels the queued alarm.
    timer.touch((wasp.EventType.TOUCH, 120, 120))
    assert timer.state == stopped
    assert not any(e[1] is callback for e in system._alarms), \
        'the cancelled alarm is still queued'

    # Restart: exactly one pending alarm for the timer, at the new
    # deadline; it fires exactly once.
    timer._start()
    pending = [e for e in system._alarms if e[1] is callback]
    assert len(pending) == 1, 'restart did not leave exactly one alarm'
    assert pending[0][0] == timer.current_alarm

    face = system.quick_ring[0]
    _leave_fire_and_check(system, face, calls, callback, timer.current_alarm)


def test_timer_repeated_transitions_stable(boot):
    """Edit/start/leave/ring/stop cycles repeat without drift.

    One cycle sleeps and wakes on the pending alarm; each cycle asserts
    a single firing, the state transitions, no controls while hidden or
    running, and the retained duration.
    """
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    _wrapped_alert(timer, calls)
    face = system.quick_ring[0]
    stopped = _module_constant('apps.user.timer', '_STOPPED')
    running = _module_constant('apps.user.timer', '_RUNNING')
    ringing = _module_constant('apps.user.timer', '_RINGING')

    minutes = 10
    for cycle in range(3):
        # Edit on the edit screen, then start through the play button.
        system.switch(timer)
        timer.touch((wasp.EventType.TOUCH, 80, 90))    # minutes +1
        minutes += 1
        timer.touch((wasp.EventType.TOUCH, 120, 210))  # play button
        assert timer.state == running
        assert _timer_spinners(timer) == []
        assert (timer.minutes, timer.seconds) == (minutes, 0)
        alarm_time = timer.current_alarm

        # Leave; the countdown runs in the background.
        system.switch(face)
        assert _timer_spinners(timer) == []

        if cycle == 1:
            # This cycle sleeps and wakes on the pending alarm, raw so
            # the watch really sleeps (as in test_alarm_wakes_asleep_watch).
            advance(system, 20, keep_awake=False)
            system._tick()
            assert system.sleep_at is None, 'the watch did not sleep'
            wasp.watch.rtc.t = alarm_time + 1
            # The step logger's recurring tick alarm can sit ahead in the
            # queue and _tick() fires only the head, so drain as elsewhere;
            # the timer's own alarm wakes the watch from its callback.
            run_out_alarms(system)
        else:
            advance(system, alarm_time + 1 - wasp.watch.rtc.t)
            run_out_alarms(system)

        assert calls == [1] * (cycle + 1), \
            'cycle %d did not fire exactly once' % cycle
        assert system.app is timer
        assert timer.state == ringing
        assert system.sleep_at is not None

        # Stop the ring as a user does (which redraws the edit screen),
        # then leave again: the controls go with the exit.
        timer.touch((wasp.EventType.TOUCH, 120, 120))
        assert timer.state == stopped
        system.navigate(wasp.EventType.HOME)
        assert system.app is face
        assert _timer_spinners(timer) == []
        assert (timer.minutes, timer.seconds) == (minutes, 0)


def test_timer_leave_while_ringing_resets_and_rebuilds(boot):
    """Leaving the ringing screen without stopping resets and rebuilds."""
    system = boot
    timer = _by_name(system.launcher_ring, 'Timer')
    calls = []
    callback = _wrapped_alert(timer, calls)
    face = system.quick_ring[0]
    stopped = _module_constant('apps.user.timer', '_STOPPED')
    ringing = _module_constant('apps.user.timer', '_RINGING')

    timer.minutes = 2
    timer._start()
    alarm_time = timer.current_alarm
    system.switch(face)
    advance(system, alarm_time + 1 - wasp.watch.rtc.t)
    run_out_alarms(system)
    assert calls == [1]
    assert system.app is timer
    assert timer.state == ringing

    # Navigate away from the ringing screen without touching stop, as
    # the launcher does when the user switches apps.
    system.navigate(wasp.EventType.HOME)
    assert system.app is face
    assert timer.state == stopped, 'background() did not reset the ring'
    assert _timer_spinners(timer) == []

    # Re-entering the edit screen rebuilds the controls from the retained
    # numbers: the started duration, not the pre-start default.
    system.switch(timer)
    assert [s.value for s in _timer_spinners(timer)] == [2, 0]

    # The fired alarm is gone; nothing new is pending and it never
    # re-fires.
    assert not any(e[1] is callback for e in system._alarms)
    system._tick()
    advance(system, 1)
    system._tick()
    assert calls == [1]
