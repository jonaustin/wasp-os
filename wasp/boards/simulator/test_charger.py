# SPDX-License-Identifier: LGPL-3.0-or-later
"""Charger power, notification and screen-timeout behaviour."""

import contextlib

import wasp
from test_lifecycle import advance, start_watch


class FakeBattery:
    """A battery whose power and charging pins are independently controlled."""

    def __init__(self, powered, charging):
        self.powered = powered
        self.charging_state = charging

    def power(self):
        return self.powered

    def charging(self):
        return self.charging_state

    def voltage_mv(self):
        return 3900

    def level(self):
        return 80


@contextlib.contextmanager
def charger_watch(monkeypatch, tmp_path, powered=False, charging=False):
    """Boot a watch with controlled battery, vibrator and backlight."""
    battery = FakeBattery(powered, charging)
    pulses = []
    backlight = []

    # Start with the button released, including after another test pressed it.
    wasp.watch.button.value(1)
    monkeypatch.setattr(wasp.watch, 'battery', battery)
    monkeypatch.setattr(
        wasp.watch.vibrator, 'pulse',
        lambda *args, **kwargs: pulses.append(kwargs.get('ms', 40)))
    # The real simulator backlight injects button events when it changes.
    monkeypatch.setattr(
        wasp.watch.backlight, 'set', lambda level: backlight.append(level))

    with start_watch(monkeypatch, tmp_path) as system:
        # The step logger's alarms are unrelated to these tests.
        system._alarms[:] = []
        pulses[:] = []
        backlight[:] = []
        yield system, battery, pulses, backlight


def tick(system, seconds=0.001):
    """Advance the fake clock and run one manager tick."""
    advance(system, seconds, keep_awake=False)
    system._tick()


def tick_for(system, seconds, step=0.5):
    """Advance in clock updates, rather than hiding a hold in one jump."""
    for _ in range(round(seconds / step)):
        tick(system, step)


def test_buzz_after_power_arrives_while_awake(monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        battery.powered = True
        battery.charging_state = True
        tick(system)
        assert pulses == []

        tick_for(system, 1.5)
        assert pulses == []
        tick(system, 0.5)
        assert pulses == [system.notify_duration]

        # A held contact produces only one notification.
        tick_for(system, 3)
        assert pulses == [system.notify_duration]


def test_buzz_after_power_arrives_while_asleep(monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        tick_for(system, system.blank_after + 1, step=1)
        assert system.sleep_at is None

        battery.powered = True
        battery.charging_state = True
        tick(system)
        assert system.sleep_at is not None
        assert pulses == []

        tick_for(system, 2)
        assert pulses == [system.notify_duration]


def test_buzz_while_screen_is_off_after_power_arrives(
        monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        battery.powered = True
        battery.charging_state = True
        tick(system)

        # Turn the screen off before the hold completes.
        wasp.watch.button.value(0)
        tick(system)
        wasp.watch.button.value(1)
        tick(system)
        assert system.sleep_at is None

        tick_for(system, 1)
        assert pulses == []
        tick_for(system, 1)
        assert pulses == [system.notify_duration]
        assert system.sleep_at is None


def test_short_contact_does_not_buzz(monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        battery.powered = True
        battery.charging_state = True
        tick(system)
        tick_for(system, 1)
        assert pulses == []

        battery.powered = False
        battery.charging_state = False
        tick(system)
        assert pulses == []

        # A later complete hold starts a new two-second interval.
        battery.powered = True
        battery.charging_state = True
        tick(system)
        tick_for(system, 2)
        assert pulses == [system.notify_duration]


def test_flapping_contact_buzzes_only_after_stable_hold(
        monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        for _ in range(3):
            battery.powered = True
            battery.charging_state = True
            tick(system)
            tick(system, 0.5)
            battery.powered = False
            battery.charging_state = False
            tick(system)
            tick(system, 0.5)
        assert pulses == []

        battery.powered = True
        battery.charging_state = True
        tick(system)
        tick_for(system, 1.5)
        assert pulses == []
        tick(system, 0.5)
        assert pulses == [system.notify_duration]
        tick_for(system, 2)
        assert pulses == [system.notify_duration]


def test_startup_on_charger_does_not_buzz(monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=True) as (
                system, battery, pulses, backlight):
        tick_for(system, 3)
        assert pulses == []


def test_removal_does_not_buzz_and_rearrival_does(
        monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=True) as (
                system, battery, pulses, backlight):
        tick_for(system, 2)
        assert pulses == []

        battery.powered = False
        battery.charging_state = False
        tick(system)
        assert pulses == []

        battery.powered = True
        battery.charging_state = True
        tick(system)
        tick_for(system, 2)
        assert pulses == [system.notify_duration]


def test_silent_notification_level_does_not_buzz(monkeypatch, tmp_path):
    with charger_watch(monkeypatch, tmp_path) as (
            system, battery, pulses, backlight):
        system.notify_level = 1
        assert system.notify_duration == 0
        battery.powered = True
        battery.charging_state = True
        tick(system)
        tick_for(system, 4)
        assert pulses == []


def test_full_battery_topup_does_not_buzz_or_wake(monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=False) as (
                system, battery, pulses, backlight):
        tick_for(system, system.blank_after + 1, step=1)
        assert system.sleep_at is None

        battery.charging_state = True
        tick(system)
        assert system.sleep_at is None
        battery.charging_state = False
        tick(system)
        tick_for(system, 3)
        assert system.sleep_at is None
        assert pulses == []


def test_screen_stays_on_while_charging_and_times_out_when_full(
        monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=True) as (
                system, battery, pulses, backlight):
        app = system.app
        brightness = system.brightness
        tick_for(system, system.blank_after + 5, step=1)
        assert system.sleep_at is not None
        assert system.app is app
        assert system.brightness == brightness

        # Ending charging starts a fresh normal timeout, not an immediate
        # blank.
        battery.charging_state = False
        tick(system)
        assert system.sleep_at is not None
        tick(system, system.blank_after + 0.1)
        assert system.sleep_at is None


def test_removal_gives_a_fresh_screen_timeout(monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=True) as (
                system, battery, pulses, backlight):
        tick_for(system, system.blank_after + 5, step=1)
        assert system.sleep_at is not None

        battery.powered = False
        battery.charging_state = False
        tick(system)
        assert system.sleep_at is not None
        tick(system, system.blank_after + 0.1)
        assert system.sleep_at is None


def test_button_off_while_charging_stays_off_until_wake_or_removal(
        monkeypatch, tmp_path):
    with charger_watch(
            monkeypatch, tmp_path, powered=True, charging=True) as (
                system, battery, pulses, backlight):
        wasp.watch.button.value(0)
        tick(system)
        assert system.sleep_at is None
        wasp.watch.button.value(1)
        tick(system)

        tick_for(system, system.blank_after + 5, step=1)
        assert system.sleep_at is None
        assert backlight[-1] == 0

        system.wake()
        assert system.sleep_at is not None
        system.sleep()
        assert system.sleep_at is None

        # Leaving the charger is an explicit reason to wake a sleeping watch.
        battery.powered = False
        battery.charging_state = False
        tick(system)
        assert system.sleep_at is not None
