# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""Settings keeps controls only for the page on screen.

``SettingsApp`` used to build two sliders, five spinners, two buttons and a
scroll indicator at registration and keep them for the app's whole life, so
the boot-registered instance held six screens' worth of widgets while other
apps ran.  It now builds a page's controls on each visit and releases them on
navigation and exit (the ``apps/alarm.py`` pattern), re-reading every value
from the system and the clock, so changes made while Settings was closed
still show.

These tests run the real :py:class:`wasp.Manager` on the fake hardware of
``test_lifecycle`` and check the references and the behaviour: no controls at
boot or after exit, every page working through swipe and touch, values moved
while the app was closed, sleep, repeated visits without accumulation, and
save/reload with no writes outside ``save_settings()``.  Bytes are not
measured here: the simulator is CPython, and the emulator figures come from
the tracked baseline reports ``docs/ARCHITECTURE.md`` cites.
"""

import builtins
import gc
import time
import weakref

import pytest

import wasp
# pytest finds fixtures by their name in this module's namespace.
from test_lifecycle import start_watch, _by_name, advance, FakeRTC, EPOCH


class RecordingRTC(FakeRTC):
    """A fake clock that records set_localtime() calls and applies them."""

    def __init__(self, t):
        super().__init__(t)
        self.sets = []

    def set_localtime(self, t):
        self.sets.append(tuple(t))
        self.t = time.mktime(tuple(t) + (-1,))
        self._last = None  # let update() fire once for the new time


WIDGETS = (wasp.widgets.Slider, wasp.widgets.Spinner,
           wasp.widgets.Button, wasp.widgets.ScrollIndicator)


@pytest.fixture
def boot(monkeypatch, tmp_path):
    """A booted watch on fake hardware, restored afterwards."""
    # Keep the simulator's stateful voltage model from changing power during
    # these tests' raw clock advances.
    monkeypatch.setattr(wasp.watch.battery, 'power', lambda: False)
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: False)
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


@pytest.fixture
def boot_clock(monkeypatch, tmp_path):
    """A booted watch whose clock records and applies set_localtime()."""
    with start_watch(monkeypatch, tmp_path) as system:
        monkeypatch.setattr(wasp.watch, 'rtc', RecordingRTC(EPOCH))
        yield system


@pytest.fixture
def strings(monkeypatch):
    """The text drawn through drawable.string(), in order."""
    drawn = []
    real = wasp.watch.drawable.string

    def record(s, *args, **kwargs):
        drawn.append(s)
        return real(s, *args, **kwargs)

    monkeypatch.setattr(wasp.watch.drawable, 'string', record)
    return drawn


def _settings(system):
    """The boot-registered Settings instance."""
    return _by_name(system.launcher_ring, 'Settings')


def _held_widgets(app):
    """Widget instances the app itself holds, state or controls."""
    held = []
    for value in list(vars(app).values()) + list(app._controls or ()):
        if isinstance(value, WIDGETS):
            held.append(value)
    return held


def _refs(app):
    """Weak references to the current page's controls."""
    return [weakref.ref(c) for c in app._controls]


def _control_types(app):
    """The types of the controls the app currently holds."""
    return tuple(type(c) for c in app._controls or ())


def _open_page(system, name):
    """Switch to Settings and swipe up to the named page."""
    app = _settings(system)
    system.switch(app)
    while app._current_setting != name:
        app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == name
    return app


def test_no_controls_at_boot(boot):
    """Neither the boot-registered instance nor a fresh one holds widgets."""
    app = _settings(boot)
    assert app._controls is None
    assert _held_widgets(app) == []

    fresh = type(app)()
    assert fresh._controls is None
    assert _held_widgets(fresh) == []


def test_no_controls_after_exit(boot):
    """Leaving the app releases the page controls, keeping the state."""
    app = _settings(boot)
    system = boot
    system.switch(app)
    assert app._controls is not None
    refs = _refs(app)
    index = app._sett_index
    setting = app._current_setting

    system.switch(system.quick_ring[0])
    gc.collect()
    assert [r() for r in refs] == [None] * len(refs)
    assert app._controls is None
    assert _held_widgets(app) == []
    assert app._sett_index == index
    assert app._current_setting == setting


def test_repeated_visits_release_controls(boot):
    """Five visits: each page's controls die, nothing accumulates."""
    app = _settings(boot)
    system = boot
    attrs = sorted(vars(app))
    for _ in range(5):
        system.switch(app)
        seen = []
        for _page in range(len(app._settings)):
            seen += _refs(app)
            app.swipe((wasp.EventType.UP, 120, 120))
        system.switch(system.quick_ring[0])
        gc.collect()
        assert all(r() is None for r in seen), \
            'a visit left its controls reachable'
        assert _held_widgets(app) == []
        assert sorted(vars(app)) == attrs


def test_each_page_holds_only_its_controls(boot):
    """Swiping through builds exactly the visible page's widgets."""
    app = _open_page(boot, 'Brightness')
    assert len(app._controls) == 2
    assert isinstance(app._controls[0], wasp.widgets.Slider)
    assert isinstance(app._controls[-1], wasp.widgets.ScrollIndicator)

    app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == 'Notification Level'
    assert len(app._controls) == 2
    assert isinstance(app._controls[0], wasp.widgets.Slider)

    app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == 'Time'
    assert len(app._controls) == 3
    assert all(isinstance(c, wasp.widgets.Spinner) for c in app._controls[:2])

    app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == 'Date'
    assert len(app._controls) == 4
    assert all(isinstance(c, wasp.widgets.Spinner) for c in app._controls[:3])

    app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == 'Units'
    assert len(app._controls) == 2
    assert isinstance(app._controls[0], wasp.widgets.Button)

    app.swipe((wasp.EventType.UP, 120, 120))
    assert app._current_setting == 'Bluetooth'
    assert len(app._controls) == 2
    assert isinstance(app._controls[0], wasp.widgets.Button)


def test_brightness_page(boot):
    """The slider sets brightness; a swipe along the row steps it."""
    app = _open_page(boot, 'Brightness')
    boot.brightness = 2
    app.swipe((wasp.EventType.UP, 120, 120))
    app = _open_page(boot, 'Brightness')
    assert app._controls[0].value == boot.brightness - 1

    # Far left of the track: the lowest step.
    app.touch((wasp.EventType.TOUCH, 10, 110))
    assert boot.brightness == 1
    assert app._controls[0].value == 0

    # A swipe along the slider row steps in its direction (see
    # test_settings_slider_drag); one elsewhere navigates away.
    app.swipe((wasp.EventType.RIGHT, 110, 110))
    assert boot.brightness == 2
    assert app._controls[0].value == 1
    app.swipe((wasp.EventType.LEFT, 110, 110))
    assert boot.brightness == 1
    assert app._controls[0].value == 0
    assert app.swipe((wasp.EventType.LEFT, 110, 200)) is True


def test_notification_page(boot):
    """The second slider sets the notification level the same way."""
    app = _open_page(boot, 'Notification Level')
    boot.notify_level = 3
    app.swipe((wasp.EventType.UP, 120, 120))
    app = _open_page(boot, 'Notification Level')
    assert app._controls[0].value == boot.notify_level - 1

    app.touch((wasp.EventType.TOUCH, 10, 110))
    assert boot.notify_level == 1
    app.swipe((wasp.EventType.RIGHT, 110, 110))
    assert boot.notify_level == 2
    assert app._controls[0].value == 1


def test_events_before_a_page_is_drawn_stay_usable(boot):
    """Touch or swipe with no controls redraws the page instead of raising."""
    app = type(_settings(boot))()
    assert app._controls is None
    boot.brightness = 2

    # A swipe before foreground() draws the page; it does not navigate.
    app.swipe((wasp.EventType.RIGHT, 110, 110))
    assert app._current_setting == 'Brightness'
    assert app._sett_index == 0
    assert boot.brightness == 2
    assert _control_types(app) == (wasp.widgets.Slider,
                                   wasp.widgets.ScrollIndicator)

    # The same after background() released the controls: the first touch
    # redraws the page, the next one acts on it.
    app.background()
    assert app._controls is None
    app.touch((wasp.EventType.TOUCH, 10, 110))
    assert boot.brightness == 2
    assert _control_types(app) == (wasp.widgets.Slider,
                                   wasp.widgets.ScrollIndicator)
    app.touch((wasp.EventType.TOUCH, 10, 110))
    assert boot.brightness == 1


def test_time_page(boot_clock):
    """The spinners read the clock and write back through set_localtime()."""
    app = _open_page(boot_clock, 'Time')
    now = wasp.watch.rtc.get_localtime()
    hh, mm = app._controls[0], app._controls[1]
    assert (hh.value, mm.value) == (now[3], now[4])

    # Upper half of the hour spinner's hit box increments it, wrapping.
    # (Spinner's fifth argument is the field width; the step is 1.)
    app.touch((wasp.EventType.TOUCH, 80, 90))
    expected = now[3] + 1
    assert hh.value == (expected if expected <= 23 else expected - 24)
    assert wasp.watch.rtc.sets, 'set_localtime() was not called'
    recorded = wasp.watch.rtc.sets[-1]
    assert recorded[3] == hh.value
    assert recorded[4] == mm.value


def test_date_page(boot_clock):
    """The three spinners read the date and write back through the clock."""
    app = _open_page(boot_clock, 'Date')
    now = wasp.watch.rtc.get_localtime()
    dd, mm, yy = app._controls[0], app._controls[1], app._controls[2]
    assert (dd.value, mm.value, yy.value) == (now[2], now[1], now[0] - 2000)

    app.touch((wasp.EventType.TOUCH, 40, 90))   # day, upper half
    assert dd.value == now[2] + 1
    app.touch((wasp.EventType.TOUCH, 120, 150))  # month, lower half
    assert mm.value == (now[1] - 1 if now[1] > 1 else 12)
    app.touch((wasp.EventType.TOUCH, 190, 90))  # year, upper half
    assert yy.value == now[0] - 2000 + 1

    recorded = wasp.watch.rtc.sets[-1]
    assert recorded[0] == yy.value + 2000
    assert recorded[1] == mm.value
    assert recorded[2] == dd.value


def test_units_page(boot):
    """The Change button cycles the units."""
    app = _open_page(boot, 'Units')
    boot.units = 'Metric'
    app.touch((wasp.EventType.TOUCH, 120, 114))
    assert boot.units == 'Imperial'
    app.touch((wasp.EventType.TOUCH, 120, 114))
    assert boot.units == 'Metric'


def test_bluetooth_page(boot):
    """The Change button switches Bluetooth off and on again."""
    boot.bluetooth = True
    app = _open_page(boot, 'Bluetooth')
    app.touch((wasp.EventType.TOUCH, 120, 114))
    assert boot.bluetooth is False
    app.touch((wasp.EventType.TOUCH, 120, 114))
    assert boot.bluetooth is True


def test_changes_while_closed(boot_clock, strings):
    """Values moved while Settings was closed show on the next visit."""
    app = _settings(boot_clock)
    boot_clock.switch(app)
    boot_clock.switch(boot_clock.quick_ring[0])  # background() saves

    boot_clock.brightness = 3
    boot_clock.notify_level = 1
    boot_clock.units = 'Imperial'
    boot_clock.bluetooth = False
    wasp.watch.rtc.t = time.mktime((2030, 1, 2, 6, 7, 8, 0, 0, -1))
    wasp.watch.rtc._last = None

    app = _open_page(boot_clock, 'Brightness')
    assert app._controls[0].value == 2
    assert strings.count('High') >= 1

    app = _open_page(boot_clock, 'Notification Level')
    assert app._controls[0].value == 0
    assert strings.count('Silent') >= 1

    app = _open_page(boot_clock, 'Time')
    assert (app._controls[0].value, app._controls[1].value) == (6, 7)

    app = _open_page(boot_clock, 'Date')
    assert (app._controls[0].value, app._controls[1].value,
            app._controls[2].value) == (2, 1, 30)

    app = _open_page(boot_clock, 'Units')
    assert strings.count('Imperial') >= 1

    app = _open_page(boot_clock, 'Bluetooth')
    assert strings.count('Off') >= 1


def test_sleep_releases_controls(boot):
    """Sleep switches to the face and releases the controls; re-entry works."""
    app = _settings(boot)
    system = boot
    system.switch(app)
    refs = _refs(app)

    # A raw move: keep_awake() would push sleep_at back into the future.
    advance(system, 20, keep_awake=False)
    system._tick()
    assert system.sleep_at is None
    assert system.app is system.quick_ring[0]
    gc.collect()
    assert all(r() is None for r in refs)
    assert app._controls is None

    system.wake()
    assert app._controls is None
    app = _open_page(system, 'Brightness')
    assert app._controls is not None
    system.brightness = 3
    app.swipe((wasp.EventType.UP, 120, 120))
    app = _open_page(system, 'Brightness')
    assert app._controls[0].value == 2
    app.touch((wasp.EventType.TOUCH, 10, 110))
    assert system.brightness == 1


def test_save_and_reload(monkeypatch, tmp_path):
    """A visit saves on exit and nothing writes settings.json outside it."""
    writes = []
    real_open = builtins.open

    def counting_open(file, mode='r', *args, **kwargs):
        if any(c in mode for c in 'wax+'):
            writes.append(str(file))
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(builtins, 'open', counting_open)
    with start_watch(monkeypatch, tmp_path) as system:
        app = _settings(system)
        system.brightness = 3
        system.bluetooth = True
        system.switch(app)
        app.touch((wasp.EventType.TOUCH, 10, 110))  # brightness -> 1
        app.swipe((wasp.EventType.UP, 120, 120))
        app.swipe((wasp.EventType.UP, 120, 120))
        app.swipe((wasp.EventType.UP, 120, 120))
        app.swipe((wasp.EventType.UP, 120, 120))
        app.touch((wasp.EventType.TOUCH, 120, 114))  # units -> Imperial
        app.swipe((wasp.EventType.UP, 120, 120))
        app.touch((wasp.EventType.TOUCH, 120, 114))  # Bluetooth -> Off
        assert writes == [], 'a visit wrote outside save_settings()'

        system.switch(system.quick_ring[0])  # background() saves
        assert writes == ['settings.json']
        assert system.brightness == 1
        assert system.units == 'Imperial'
        assert system.bluetooth is False

    with start_watch(monkeypatch, tmp_path) as system:
        assert system.brightness == 1
        assert system.units == 'Imperial'
        assert system.bluetooth is False
