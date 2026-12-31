# SPDX-License-Identifier: LGPL-3.0-or-later
"""On-demand loading stop-point probe for heapbench 32-bit target.

Frozen into the image (build_target.sh TARGET_MODULES) so the probe's own
bytecode is not on the measured heap. Invoked via:

    micropython -c "import probe_on_demand"

or through a thin uploaded entry point. The probe:
1. Boots the system under stand-ins
2. Enables Flashlight explicitly (yields OnDemandEntry
   after split, resident before)
3. Asserts on-demand state (OnDemandEntry vs
   resident instance)
4. Runs 20+ rounds of opening/closing
   About, Flashlight, Settings, Software, Stopwatch
5. Records free heap, largest free block, peak heap, opening time each round
6. Includes 2-3 failed opens (after split only) via sys.modules injection
7. Measures bytes per idle entry (OnDemandEntry vs resident app cost)
8. Inspects remaining references after the run

Emits JSON lines (see common.py) for the host driver to parse.
"""

import gc
import sys

import common


def _find_app(system, cls_name, in_quick_ring=False):
    """Find an app in the launcher ring by class name.

    For on-demand entries (after split), this looks for entries whose
    CLASS attribute matches cls_name. For resident instances (before split
    or non-on-demand apps), this looks for instances whose type name matches.

    If in_quick_ring is True, search the quick ring instead of
    the launcher ring.
    """
    ring = system.quick_ring if in_quick_ring else system.launcher_ring
    for app in ring:
        # Check if it's an OnDemandEntry with matching CLASS
        if getattr(app, 'CLASS', None) == cls_name:
            return app
        # Check if it's a resident instance with matching type name
        if type(app).__name__ == cls_name:
            return app
    return None


def _find_on_demand_entry(system, module_path):
    """Find an OnDemandEntry by its MODULE attribute (after split only)."""
    for app in system.launcher_ring:
        if getattr(app, 'MODULE', None) == module_path:
            return app
    return None


def _is_on_demand_entry(app):
    """Check if an app is an OnDemandEntry (after split)."""
    return type(app).__name__ == 'OnDemandEntry'


def _open_and_close(tracer, system, face, app, label, round_num):
    """Open an app, verify it's foregrounded, record metrics, close it.
    Returns (opened, t_ms, low)."""
    t0 = common.now_ms()
    common.reset_low_water()
    try:
        system.switch(app)
        t_ms = common.now_ms() - t0
        low = common.low_water()

        # Verify the app is actually foregrounded
        if system.app is None:
            tracer.checkpoint(
                'probe:round{}:open:{}'.format(round_num, label),
                status='failed', app=label,
                reason='switch returned but system.app is None',
                open_time_ms=t_ms,
            )
            return False, t_ms, low

        # For on-demand entries, check that the entry is tracked
        if (_is_on_demand_entry(app)
                and hasattr(system, '_entry')
                and system._entry is None):
            tracer.checkpoint(
                'probe:round{}:open:{}'.format(round_num, label),
                status='failed', app=label,
                reason='switch returned but _entry is None '
                       'for on-demand app',
                open_time_ms=t_ms,
            )
            return False, t_ms, low

        tracer.checkpoint(
            'probe:round{}:open:{}'.format(round_num, label),
            sample_low=True, status='ok', app=label,
            free_after_open=gc.mem_free(),
            low_water=low,
            open_time_ms=t_ms,
        )
        system.switch(face)
        return True, t_ms, low
    except Exception as e:
        t_ms = common.now_ms() - t0
        tracer.checkpoint(
            'probe:round{}:open:{}'.format(round_num, label),
            status='failed', app=label,
            exception=type(e).__name__,
            open_time_ms=t_ms,
        )
        system.switch(face)
        return False, t_ms, None


def _page_settings(system, inst):
    """Swipe through all Settings pages."""
    import wasp
    for _page in range(len(inst._settings)):
        inst.swipe((wasp.EventType.UP, 120, 120))


def _inject_failing_module(module_path):
    """Inject a module that raises on import (for failed-open testing)."""

    class _FailingModule:
        def __getattr__(self, name):
            raise ImportError(
                'injected failure for {}'.format(module_path))

    sys.modules[module_path] = _FailingModule()


def _remove_failing_module(module_path):
    """Remove an injected failing module."""
    if module_path in sys.modules:
        del sys.modules[module_path]


def main():
    common.setup_path()
    common.parse_flags()
    tracer = common.Tracer(label='probe_on_demand')
    tracer.note(
        'on-demand stop-point probe: 20+ rounds of opening/closing '
        'Flashlight, About, Settings, Software, Stopwatch under stand-ins.'
    )

    # Boot the system
    wasp, system, face = common.boot_system(tracer)

    # Enable Flashlight explicitly (yields OnDemandEntry after split,
    # resident instance before)
    try:
        system.register('apps.user.flashlight.FlashlightApp')
        tracer.checkpoint('probe:register_flashlight', status='ok')
    except Exception as e:
        tracer.checkpoint('probe:register_flashlight', status='failed',
                          exception=type(e).__name__)
        sys.stdout.flush()
        return

    # --- Fixture check ---
    # After split: About and Flashlight should be OnDemandEntry instances
    # Before split: they should be resident instances
    about_app = _find_app(system, 'AboutApp')
    flashlight_app = _find_app(system, 'FlashlightApp')

    if about_app is None:
        tracer.checkpoint('probe:fixture_check', status='failed',
                          reason='AboutApp not in launcher_ring')
        sys.stdout.flush()
        return

    if flashlight_app is None:
        tracer.checkpoint('probe:fixture_check', status='failed',
                          reason='FlashlightApp not in launcher_ring')
        sys.stdout.flush()
        return

    about_is_entry = _is_on_demand_entry(about_app)
    flashlight_is_entry = _is_on_demand_entry(flashlight_app)

    # Check modules not imported (after split only)
    about_mod_imported = 'apps.system.about' in sys.modules
    flashlight_mod_imported = 'apps.user.flashlight' in sys.modules

    tracer.checkpoint(
        'probe:fixture_check', status='ok',
        about_is_entry=about_is_entry,
        flashlight_is_entry=flashlight_is_entry,
        about_mod_imported=about_mod_imported,
        flashlight_mod_imported=flashlight_mod_imported,
    )

    # --- Bytes per idle entry measurement ---
    # After split: measure OnDemandEntry creation cost
    # Before split: measure resident app retained cost
    gc.collect()
    free_before = gc.mem_free()

    if about_is_entry:
        # After split: create a second OnDemandEntry to measure its cost
        # (About is already an entry, so we measure the cost of creating
        # another one for a different app)
        import icons
        try:
            # Create an entry for a non-on-demand app to measure cost
            # This is a control measurement
            from wasp import OnDemandEntry
            _entry = OnDemandEntry(
                'apps.user.calculator.CalculatorApp',
                'CalculatorApp', 'Calculator', icons.app,
            )
            gc.collect()
            free_after = gc.mem_free()
            tracer.checkpoint(
                'probe:entry_cost', status='ok',
                free_before=free_before,
                free_after=free_after,
                entry_cost=free_before - free_after,
                entry_type='OnDemandEntry',
            )
            del _entry
            gc.collect()
        except Exception as e:
            tracer.checkpoint('probe:entry_cost', status='failed',
                              exception=type(e).__name__)
    else:
        # Before split: measure the retained post-GC cost of one enabled,
        # closed resident app (the "idle entry" on this revision). Register
        # a fresh resident app via the standard string path, measure, then
        # unregister it by class (before-revision unregister takes a class).
        try:
            from apps.user.calculator import CalculatorApp
            system.register('apps.user.calculator.CalculatorApp')
            gc.collect()
            free_after_register = gc.mem_free()
            resident_app_cost = free_before - free_after_register
            # Clean up: unregister by class (before-revision signature)
            system.unregister(CalculatorApp)
            # Drop the local binding so the class/module can be freed
            del CalculatorApp
            gc.collect()
            free_after_unregister = gc.mem_free()
            tracer.checkpoint(
                'probe:entry_cost', status='ok',
                free_before=free_before,
                free_after_register=free_after_register,
                free_after_unregister=free_after_unregister,
                resident_app_cost=resident_app_cost,
                released_cost=free_after_register - free_after_unregister,
                entry_type='resident_app',
            )
        except Exception as e:
            tracer.checkpoint('probe:entry_cost', status='failed',
                              exception=type(e).__name__)

    # --- Find the apps for the rounds ---
    about_app = _find_app(system, 'AboutApp')
    flashlight_app = _find_app(system, 'FlashlightApp')
    settings_app = _find_app(system, 'SettingsApp')
    software_app = _find_app(system, 'SoftwareApp')
    stopwatch_app = _find_app(system, 'StopwatchApp', in_quick_ring=True)

    if not all([about_app, flashlight_app, settings_app,
                software_app, stopwatch_app]):
        missing = [name for name, app in [
            ('About', about_app), ('Flashlight', flashlight_app),
            ('Settings', settings_app), ('Software', software_app),
            ('Stopwatch', stopwatch_app)] if app is None]
        tracer.checkpoint('probe:find_apps', status='failed',
                          missing=missing)
        sys.stdout.flush()
        return

    tracer.checkpoint('probe:find_apps', status='ok')

    # --- Run 20+ rounds ---
    rounds = 20
    # Rounds with failed opens (after split only)
    failed_open_rounds = {5, 12, 18}

    for round_num in range(1, rounds + 1):
        round_opened = 0
        round_failed = 0

        # Open About
        opened, t_ms, low = _open_and_close(
            tracer, system, face, about_app, 'About', round_num)
        if opened:
            round_opened += 1

        # Open Flashlight
        opened, t_ms, low = _open_and_close(
            tracer, system, face, flashlight_app, 'Flashlight', round_num)
        if opened:
            round_opened += 1

        # Open Settings (page through)
        t0 = common.now_ms()
        common.reset_low_water()
        try:
            system.switch(settings_app)
            _page_settings(system, settings_app)
            t_ms = common.now_ms() - t0
            low = common.low_water()
            tracer.checkpoint(
                'probe:round{}:open:Settings'.format(round_num),
                sample_low=True, status='ok', app='Settings',
                free_after_open=gc.mem_free(),
                low_water=low,
                open_time_ms=t_ms,
            )
            system.switch(face)
            round_opened += 1
        except Exception as e:
            t_ms = common.now_ms() - t0
            tracer.checkpoint(
                'probe:round{}:open:Settings'.format(round_num),
                status='failed', app='Settings',
                exception=type(e).__name__,
                open_time_ms=t_ms,
            )
            system.switch(face)
            round_failed += 1

        # Open Software
        opened, t_ms, low = _open_and_close(
            tracer, system, face, software_app, 'Software', round_num)
        if opened:
            round_opened += 1

        # Open Stopwatch (stays loaded)
        opened, t_ms, low = _open_and_close(
            tracer, system, face, stopwatch_app, 'Stopwatch', round_num)
        if opened:
            round_opened += 1

        # Return to face
        system.switch(face)
        gc.collect()

        # Record round metrics
        free_now = gc.mem_free()
        tracer.checkpoint(
            'probe:round{}:end'.format(round_num),
            status='ok',
            opened=round_opened,
            failed=round_failed,
            free_after_round=free_now,
        )

        # --- Failed opens (after split only) ---
        if about_is_entry and round_num in failed_open_rounds:
            # Inject a failing module for Flashlight
            _inject_failing_module('apps.user.flashlight')
            # switch() swallows on-demand load failures and recovers to face
            system.switch(flashlight_app)
            # Verify recovery state: face should be foregrounded,
            # not Flashlight
            recovered_to_face = (system.app is face)
            entry_retained = (
                system.launcher_ring.count(flashlight_app) == 1
            )
            _remove_failing_module('apps.user.flashlight')
            tracer.checkpoint(
                'probe:round{}:failed_open'.format(round_num),
                status='ok' if (recovered_to_face and entry_retained)
                       else 'failed',
                recovered_to_face=recovered_to_face,
                entry_retained=entry_retained,
            )
            if recovered_to_face and entry_retained:
                round_failed += 1

            # Retry should work now
            opened, t_ms, low = _open_and_close(
                tracer, system, face, flashlight_app,
                'Flashlight_retry', round_num)
            if opened:
                round_opened += 1

    # --- Post-run reference check ---
    gc.collect()
    free_final = gc.mem_free()

    # Check for remaining references
    # Scan sys.modules for app modules
    app_modules = ['apps.system.about', 'apps.user.flashlight',
                   'apps.system.settings', 'apps.system.software']
    remaining_modules = {m: m in sys.modules for m in app_modules}

    # Check launcher ring
    ring_apps = [type(app).__name__ for app in system.launcher_ring]

    # Check manager state (guard _entry: not present before the split)
    manager_app = type(system.app).__name__ if system.app else None
    manager_entry = (type(system._entry).__name__
                     if hasattr(system, '_entry') and system._entry
                     else None)

    tracer.checkpoint(
        'probe:post_run_check', status='ok',
        free_final=free_final,
        remaining_modules=remaining_modules,
        ring_apps=ring_apps,
        manager_app=manager_app,
        manager_entry=manager_entry,
    )

    tracer.note(
        'probe complete: {} rounds, final free {} B'.format(rounds, free_final)
    )

    sys.stdout.flush()


if __name__ == '__main__':
    main()
