# SPDX-License-Identifier: LGPL-3.0-or-later
"""Measure one app's retained load cost in one form, in a fresh process.

Run by the 32-bit unix port (or, later, on an authorized watch) from the
fixture flash root::

    micropython -X heapsize=<n> loadcost.py <label> <form> <spec> <mpy_bytes|->

Deliberately a *separate, tiny* script rather than a ``workload.py`` mode.
A script runs as source, so its own compiled bytecode sits on the heap it is
measuring: ``workload.py`` is ~21 KB of source (~7 KB of bytecode) and depresses
the post-boot baseline by that much -- first_face_draw lands near 4.3 KB free
with the largest contiguous run around 1.5 KB, versus ~11 KB free from the
minimal ``trace_boot.py``. Under that depressed, fragmented baseline a large
uploaded ``.mpy`` (Pixel Clock, 2407 B) cannot find a contiguous block and
reports a misleading MemoryError. This script's footprint is ~1 KB, so the
post-boot baseline matches ``trace_boot.py`` and the load-cost deltas are
representative of the watch's "roughly 20 KB free after boot" framing.

For each app/form it records the retained delta (``free_before - free_after``;
positive = more retained) after ``register`` (the application becomes resident:
objects alone for frozen, objects + the heap-copied bytecode for an uploaded
``.mpy``) and after the first ``foreground()`` (adds transient display
buffers), plus the module ``__file__`` as origin evidence.
"""

import gc
import sys


def _emit(tracer, rec):
    for _ in range(3):
        gc.collect()
        try:
            tracer._emit(rec)
            return
        except (MemoryError, OSError):
            continue


def _origin_file(inst):
    """The module ``__file__`` reached through ``sys.modules`` or ``__globals__``.

    ``register()`` evicts the module from ``sys.modules`` (wasp.py), so fall
    back to a method's ``__globals__``: an uploaded ``.mpy`` reports its
    on-flash path there; a frozen module has no ``__file__``.
    """
    mod_name = getattr(type(inst), '__module__', None)
    mod = sys.modules.get(mod_name) if mod_name else None
    if mod is not None:
        f = getattr(mod, '__file__', None)
        if f:
            return f, 'sys.modules'
    for attr in ('foreground', 'background', '__init__'):
        glb = getattr(getattr(type(inst), attr, None), '__globals__', None)
        if glb and glb.get('__file__'):
            return glb['__file__'], '__globals__'
    return None, None


def main():
    import common

    common.parse_flags()
    common.setup_path()
    label = sys.argv[1]
    form = sys.argv[2]
    spec = sys.argv[3]
    mpy = (None if len(sys.argv) < 5 or sys.argv[4] == '-'
           else int(sys.argv[4]))

    tracer = common.Tracer(label='loadcost:' + form)
    _wasp, system, face = common.boot_system(tracer)

    gc.collect()
    free_before = gc.mem_free()

    before = set(id(a) for a in system.launcher_ring)
    before.update(id(a) for a in system.quick_ring)
    exc_name = None
    try:
        system.register(spec)
    except Exception as exc:  # noqa: BLE001 - classify, never swallow
        exc_name = type(exc).__name__
    inst = None
    for ring in (system.launcher_ring, system.quick_ring):
        for a in ring:
            if id(a) not in before:
                inst = a
                break
        if inst is not None:
            break
    if exc_name is None and inst is None:
        exc_name = 'NotInRing'
    if exc_name is not None:
        _emit(tracer, {
            'stage': 'loadcost:' + form, 'status': 'failed', 'app': label,
            'form': form, 'spec': spec, 'mpy_bytes': mpy,
            'exception': exc_name, 't_ms': 0, 'label': tracer._label})
        return

    gc.collect()
    free_after_register = gc.mem_free()
    origin_file, origin_via = _origin_file(inst)

    launch_exc = None
    try:
        system.switch(inst)
    except Exception as exc:  # noqa: BLE001
        launch_exc = type(exc).__name__
    gc.collect()
    free_after_launch = gc.mem_free()

    _emit(tracer, {
        'stage': 'loadcost:' + form, 'status': 'ok', 'app': label,
        'form': form, 'spec': spec, 'mpy_bytes': mpy,
        'free_before': free_before,
        'free_after_register': free_after_register,
        'delta_register': free_before - free_after_register,
        'free_after_launch': free_after_launch,
        'delta_launch': free_before - free_after_launch,
        'launch_exception': launch_exc,
        'origin_file': origin_file, 'origin_via': origin_via,
        't_ms': 0, 'label': tracer._label})


try:
    main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('loadcost failed: {}\n'.format(exc))
    try:
        sys.stderr.write('heapbench stand-in exception: {} {}\n'.format(
            type(exc).__name__, exc))
    except Exception:
        pass
    sys.exit(1)
