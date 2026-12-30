# SPDX-License-Identifier: LGPL-3.0-or-later
"""The terminal watch face formats the reference's available, unavailable
and disabled states correctly, and fits the 240x240 display."""

import pytest
import wasp
from watch_faces.terminal import TerminalApp

NOW = (2026, 12, 28, 10, 12, 7, 0, 362, 0)


@pytest.fixture
def shown(monkeypatch):
    """Freeze the watch state and record every string the face draws."""
    monkeypatch.setattr(wasp.watch.rtc, 'get_localtime', lambda: NOW)
    monkeypatch.setattr(type(wasp.watch.accel), 'steps',
                        property(lambda self: 40))
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: False)
    monkeypatch.setattr(wasp.watch.battery, 'level', lambda: 19)
    monkeypatch.setattr(wasp.watch, 'bluetooth', lambda on=None: True)
    monkeypatch.setattr(wasp.watch, 'connected', lambda: True)
    monkeypatch.setattr(wasp.system, 'weatherinfo', {})
    monkeypatch.setattr(wasp.system, 'units', 'Metric')
    monkeypatch.setattr(wasp.system, 'notifications', {})

    recorded = []
    draw = wasp.watch.drawable
    string = draw.string

    def record(s, x, y, width=None, *args, **kwargs):
        recorded.append((s, y, draw.bounding_box(s)[0]))
        string(s, x, y, width, *args, **kwargs)
    monkeypatch.setattr(draw, 'string', record)
    return recorded


def rows(recorded):
    """Map each drawn label to the value drawn beside it, if any."""
    out = {}
    i = 0
    while i < len(recorded):
        s, y, _ = recorded[i]
        if (s.startswith('[') and i + 1 < len(recorded)
                and recorded[i + 1][1] == y):
            out[s] = recorded[i + 1][0]
            i += 2
        else:
            out[s] = None
            i += 1
    return out


def test_rows_and_fit(shown):
    app = TerminalApp()
    app.foreground()

    r = rows(shown)
    assert r['[TIME]'] == '10:12'
    assert r['[DATE]'] == '2026-12-28'
    assert r['[BATT]'] == '19%'
    assert r['[STEP]'] == '40 steps'
    assert r['[L_HR]'] == '---'
    assert r['[WTHR]'] == '---'
    assert r['[STAT]'] == 'Connected'
    assert '[1]+ Notify' not in r
    assert 'user@watch:~ $ now' in r
    assert 'user@watch:~ $' in r

    for _, y, width in shown:
        assert width <= 240
        assert y + 18 <= 240


def test_widest_rows_fit(shown, monkeypatch):
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: True)
    monkeypatch.setattr(wasp.watch.battery, 'level', lambda: 100)
    monkeypatch.setattr(type(wasp.watch.accel), 'steps',
                        property(lambda self: 123456))
    monkeypatch.setattr(wasp.system, 'units', 'Imperial')
    wasp.system.weatherinfo = {'temp': 320}

    app = TerminalApp()
    app.foreground()

    r = rows(shown)
    assert r['[BATT]'] == '100% Charging'
    assert r['[STEP]'] == '123456 steps'
    assert r['[WTHR]'] == '116F'
    for _, y, width in shown:
        assert width <= 240
        assert y + 18 <= 240


def test_charging(shown, monkeypatch):
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: True)
    app = TerminalApp()
    app.foreground()
    assert rows(shown)['[BATT]'] == '19% Charging'


def test_notifications(shown):
    app = TerminalApp()
    app.foreground()
    assert '[1]+ Notify' not in rows(shown)
    assert ('user@watch:~ $ now', 4, None) in [
        (s, y, None) for s, y, _ in shown]

    shown.clear()
    wasp.system.notifications = {'1': {'title': 'Build'}}
    app.tick(1)
    assert '[1]+ Notify' in rows(shown)
    # The row shifts everything down by one
    assert ('user@watch:~ $ now', 25, None) in [
        (s, y, None) for s, y, _ in shown]

    shown.clear()
    wasp.system.notifications = {}
    app.tick(1)
    assert '[1]+ Notify' not in rows(shown)


def test_heart_rate_placeholder(shown):
    app = TerminalApp()
    app.foreground()
    wasp.system.weatherinfo = {'temp': 295}
    app.tick(1)
    assert rows(shown)['[L_HR]'] == '---'


def test_weather(shown):
    app = TerminalApp()
    app.foreground()
    assert rows(shown)['[WTHR]'] == '---'

    wasp.system.weatherinfo = {'temp': 295}
    app.tick(1)
    assert rows(shown)['[WTHR]'] == '22C'

    wasp.system.units = 'Imperial'
    app.tick(1)
    assert rows(shown)['[WTHR]'] == '71F'


@pytest.mark.parametrize('bluetooth,connected,expected', [
    (False, True, 'Disabled'),
    (True, True, 'Connected'),
    (True, False, 'Disconnected'),
])
def test_stat(shown, monkeypatch, bluetooth, connected, expected):
    monkeypatch.setattr(wasp.watch, 'bluetooth', lambda on=None: bluetooth)
    monkeypatch.setattr(wasp.watch, 'connected', lambda: connected)
    app = TerminalApp()
    app.foreground()
    assert rows(shown)['[STAT]'] == expected


def test_lifecycle(shown, monkeypatch):
    app = TerminalApp()
    app.preview()
    app.foreground()
    assert app.sleep() is True
    app.wake()
    app.tick(1)

    # A changed value is redrawn on the next tick
    monkeypatch.setattr(type(wasp.watch.accel), 'steps',
                        property(lambda self: 77))
    app.tick(1)
    assert rows(shown)['[STEP]'] == '77 steps'


def test_seconds_change_no_redraw(monkeypatch):
    """A tick where only seconds changed draws nothing.

    A tick where the minute changed redraws the time row.
    """
    now = list(NOW)
    monkeypatch.setattr(wasp.watch.rtc, 'get_localtime', lambda: tuple(now))
    monkeypatch.setattr(type(wasp.watch.accel), 'steps',
                        property(lambda self: 40))
    monkeypatch.setattr(wasp.watch.battery, 'charging', lambda: False)
    monkeypatch.setattr(wasp.watch.battery, 'level', lambda: 19)
    monkeypatch.setattr(wasp.watch, 'bluetooth', lambda on=None: True)
    monkeypatch.setattr(wasp.watch, 'connected', lambda: True)
    monkeypatch.setattr(wasp.system, 'weatherinfo', {})
    monkeypatch.setattr(wasp.system, 'units', 'Metric')
    monkeypatch.setattr(wasp.system, 'notifications', {})

    recorded = []
    draw = wasp.watch.drawable
    string = draw.string

    def record(s, x, y, width=None, *args, **kwargs):
        recorded.append((s, y, draw.bounding_box(s)[0]))
        string(s, x, y, width, *args, **kwargs)
    monkeypatch.setattr(draw, 'string', record)

    app = TerminalApp()
    app.foreground()
    # The face drew the initial rows
    assert '[TIME]' in rows(recorded)
    assert rows(recorded)['[TIME]'] == '10:12'

    # A tick where only seconds changed: no new output
    recorded.clear()
    now[5] = 8  # seconds 7→8
    app.tick(1)
    assert len(recorded) == 0  # nothing drew

    # A tick where the minute changed: the time row is redrawn
    recorded.clear()
    now[4] = 13  # minute 12→13
    app.tick(1)
    r = rows(recorded)
    assert '[TIME]' in r
    assert r['[TIME]'] == '10:13'
