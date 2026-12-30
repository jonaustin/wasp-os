# SPDX-License-Identifier: LGPL-3.0-or-later
"""Trace one app on a running watch, with its real drivers.

Needs an explicit authorization for the device. ``common.py`` and this file are
uploaded as ``.mpy``, then from the REPL::

    import trace_target
    trace_target.run('apps.user.terminal.TerminalApp')

wasp-os is already running, so its boot stages cannot be measured here: they
are reported as unavailable. So is the low-water mark, which needs the
emulator's display. Nothing is replaced or saved, and the app is dropped again.
The two uploads take some heap themselves; only the deltas are comparable.
"""

import wasp

import common


def _names(system):
    return [type(a).__name__ for a in system.launcher_ring + system.quick_ring]


def run(spec, cycles=3):
    system = wasp.system
    tracer = common.Tracer(label='target')
    for stage in ('interpreter', 'drivers', 'graphics_fonts', 'manager',
                  'registered_defaults', 'restored_settings',
                  'first_face_draw'):
        tracer.checkpoint(stage, status='unavailable',
                          reason='wasp-os was already running')
    cls = spec[spec.rindex('.') + 1:]
    if cls in _names(system):
        raise ValueError(cls + ' is already on: switch it off first')
    system.switch(system.quick_ring[0])
    tracer.checkpoint('running')
    form = 'frozen' if spec.startswith('apps.user.') else 'uploaded'
    for n in range(1, cycles + 1):
        stage = 'lifecycle:{}:{}:'.format(
            spec.split('.')[-2], 'first' if n == 1 else 'cycle%d' % n)
        step = 'enable'
        try:
            system.register(spec)
            tracer.checkpoint(stage + step, form=form)
            step = 'launch'
            common.reset_low_water()
            _show(system, cls)
            tracer.checkpoint(stage + step, form=form, sample_low=True)
            step = 'exit'
            system.switch(system.quick_ring[0])
            tracer.checkpoint(stage + step, form=form)
        except Exception as exc:  # noqa: BLE001 - recorded as a row
            tracer.checkpoint(stage + step, form=form, status='failed',
                              exception=type(exc).__name__)
            cycles = n
        for _ in range(2):  # a failing background() is given up on once
            try:
                system.switch(system.quick_ring[0])
                break
            except Exception:  # noqa: BLE001
                pass
        _drop(system, cls)
        tracer.checkpoint(stage + 'disable', form=form)
        if n == cycles:
            break


def _show(system, cls):
    for app in system.launcher_ring:
        if type(app).__name__ == cls:
            return system.switch(app)
    raise ValueError(cls)


def _drop(system, cls):
    for i in range(len(system.launcher_ring)):
        if type(system.launcher_ring[i]).__name__ == cls:
            system.launcher_ring.pop(i)
            return
