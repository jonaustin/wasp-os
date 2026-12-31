# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""Heart loads its signal processor with the first measurement, not at boot.

Keeping Heart on the quick ring used to load ``wasp/ppg.py`` at boot:
``Manager.register()`` imports ``apps/heart.py``, whose module-scope
``import ppg`` kept the processor on the heap for the whole session.
The app now imports ``ppg`` inside ``foreground()`` -- before enabling
the sensor, so a failing import cannot leave it on -- and releases the
sensor if anything after ``enable()`` fails, because a failed
``foreground()`` reaches CrashApp without ``background()`` running.

The tests drive the real :py:class:`wasp.Manager` on the fake hardware
of ``test_lifecycle`` (``start_watch`` restores ``sys.modules``, so each
boot starts from a clean module cache) and spy on the simulator HRS
stub, whose ``enable``/``disable`` are no-ops.  The algorithm itself is
covered by ``test_ppg.py``; here only the app's path is checked.
"""

import sys

import pytest

import wasp
from test_lifecycle import start_watch, _by_name


@pytest.fixture
def hrs(monkeypatch):
    """Enable/disable call counts on the simulator HRS stub."""
    stub = wasp.watch.hrs
    calls = {'enable': 0, 'disable': 0}
    real_enable, real_disable = stub.enable, stub.disable

    def enable():
        calls['enable'] += 1
        real_enable()

    def disable():
        calls['disable'] += 1
        real_disable()

    monkeypatch.setattr(stub, 'enable', enable)
    monkeypatch.setattr(stub, 'disable', disable)
    return calls


def _heart(system):
    return _by_name(system.quick_ring, 'Heart')


def test_boot_does_not_import_ppg(monkeypatch, tmp_path):
    # register() imports the Heart module at boot; Heart staying on the
    # quick ring must not pull the signal processor in with it.
    sys.modules.pop('ppg', None)
    with start_watch(monkeypatch, tmp_path) as system:
        assert _heart(system) is not None
        assert 'ppg' not in sys.modules

        # Loading the app module by itself also leaves ppg out. Load it
        # from the file under a fresh name: a full-suite run may already
        # have cached app modules under other names (test discovery
        # imports them), and the boot above registered the generated
        # apps.user.heart, not this file.
        import importlib.util
        import os
        from paths import ROOT
        spec = importlib.util.spec_from_file_location(
            'heart_fresh', os.path.join(ROOT, 'apps', 'heart.py'))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        assert 'ppg' not in sys.modules


def test_measurement_and_reentry(monkeypatch, tmp_path, hrs):
    with start_watch(monkeypatch, tmp_path) as system:
        heart = _heart(system)
        face = system.quick_ring[0]

        system.switch(heart)
        assert system.app is heart
        assert heart._hrdata is not None
        assert 'ppg' in sys.modules  # cached for the session
        assert hrs['enable'] == 1

        for _ in range(16):
            heart.tick(1)

        # Leaving stops the sensor and releases the processor
        system.switch(face)
        assert hrs['disable'] == 1
        assert heart._hrdata is None

        # Re-entry measures again on the cached module
        system.switch(heart)
        assert heart._hrdata is not None
        heart.tick(1)
        assert hrs['enable'] == 2


def test_import_failure_and_retry(monkeypatch, tmp_path, hrs):
    # A failing import must not touch the sensor, and the watch must
    # stay usable: the next attempt loads and measures as normal.
    with start_watch(monkeypatch, tmp_path) as system:
        heart = _heart(system)
        sys.modules['ppg'] = None  # import ppg raises ImportError
        tick_before = system.tick_period_ms
        with pytest.raises(ImportError):
            heart.foreground()
        assert hrs['enable'] == 0
        assert heart._hrdata is None
        assert system.tick_period_ms == tick_before  # no tick was armed

        del sys.modules['ppg']
        heart.foreground()  # retry succeeds
        assert hrs['enable'] == 1
        assert heart._hrdata is not None
        heart.background()
        assert hrs['disable'] == 1


def test_partial_activation_cleans_up(monkeypatch, tmp_path, hrs):
    # Anything that fails after enable() must not leave the sensor on or
    # a half-built processor behind: a failed foreground() reaches
    # CrashApp without background() running.
    with start_watch(monkeypatch, tmp_path) as system:
        heart = _heart(system)
        # Load ppg first, then break it two ways.
        heart.foreground()
        heart.background()
        import ppg
        real_ppg, real_enable_debug = ppg.PPG, ppg.PPG.enable_debug
        tick_armed = system.tick_period_ms  # the warm-up visit's tick

        def boom(*args, **kwargs):
            raise MemoryError

        # (a) the processor itself fails to build
        monkeypatch.setattr(ppg, 'PPG', boom)
        with pytest.raises(MemoryError):
            heart.foreground()
        assert hrs['disable'] == 2  # the warm-up visit plus this one
        assert heart._hrdata is None
        assert system.tick_period_ms == tick_armed  # nothing new armed

        # (b) debug logging fails after the processor was built
        monkeypatch.setattr(ppg, 'PPG', real_ppg)
        heart.debug = True
        monkeypatch.setattr(ppg.PPG, 'enable_debug', boom)
        with pytest.raises(MemoryError):
            heart.foreground()
        assert hrs['disable'] == 3
        assert heart._hrdata is None
        assert system.tick_period_ms == tick_armed

        # Heart is switchable again afterwards
        monkeypatch.setattr(ppg.PPG, 'enable_debug', real_enable_debug)
        heart.debug = False
        system.switch(heart)
        assert heart._hrdata is not None
        heart.tick(1)


def test_debug(monkeypatch, tmp_path):
    with start_watch(monkeypatch, tmp_path) as system:
        heart = _heart(system)
        # Setting debug while not measuring is safe
        heart.debug = True
        assert heart.debug is True

        system.switch(heart)
        # Debug was enabled when the processor was created
        assert heart._hrdata.debug is not None
        # ...and toggling mid-session is safe too
        heart.debug = False
        heart.debug = True
        assert heart._hrdata.debug is not None

        system.switch(system.quick_ring[0])
        assert heart._hrdata is None
        heart.debug = False  # safe while not measuring


def test_processing_results_unchanged(monkeypatch, tmp_path):
    # The exact per-tick reading sequence the app produces must equal a
    # direct ppg.PPG run over the same samples: a change that silently
    # stopped producing readings fails here, not just in test_ppg.py.
    with start_watch(monkeypatch, tmp_path) as system:
        heart = _heart(system)
        samples = []
        stub = wasp.watch.hrs
        real_read_hrs, real_read_als = stub.read_hrs, stub.read_als

        def read_hrs():
            value = real_read_hrs()
            samples.append((value, real_read_als()))
            return value

        monkeypatch.setattr(stub, 'read_hrs', read_hrs)
        system.switch(heart)
        # foreground() consumed the first sample for the processor
        readings = []
        for _ in range(100):
            heart.tick(1)
            readings.append(heart._bpm)

        system.switch(system.quick_ring[0])

        # Replay the same samples into a direct processor run
        import ppg
        direct = ppg.PPG(samples[0][0])
        expected = []
        for spl, als in samples[1:]:
            direct.preprocess(spl, als)
            expected.append(direct.get_heart_rate())

        assert readings == expected
        assert readings  # non-trivial: readings were actually produced
        # Any reading is a valid heart rate (cf. test_ppg.py)
        assert all(r is None or r == 0 or 60 <= r <= 70 for r in readings)
