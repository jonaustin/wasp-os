# SPDX-License-Identifier: LGPL-3.0-or-later
"""Measure one app's retained load cost in one form, in a fresh process.

Run by the 32-bit unix port from the fixture flash root::

    micropython -X heapsize=<n> loadcost.py <label> <form> <spec> <mpy_bytes|->

Each app is measured with no other user app loaded: startup would otherwise
leave on the heap the modules that other apps import for their own use (Week
Clock imports Clock), which ``register()`` does not evict, and reloading one
of those hides part of its cost. The figure therefore includes any module the
app imports that wasp-os itself has not.

Records the retained delta (``free_before - free_after``; positive = more
retained) after ``register`` and after the first ``foreground()``, the wall
time of that first ``foreground()`` as ``launch_ms``, plus the module
``__file__`` as origin evidence.  The timing point matters for an app that
loads a dependency on first use: its ``register`` delta drops and the load
appears in ``launch_ms`` instead, so the two records together separate the
cold-boot cost from the first-launch cost.
"""
import gc
import sys
import time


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


class _Control:
    """Exists before it is registered, so any cost it shows is the script's."""
    NAME = 'Control'

    def foreground(self):
        pass


def _measure(system, app, cls):
    """Register and launch ``app``; return the free bytes around each step.

    The new ring member is found by class name, which allocates nothing: a set
    of the members seen before would sit on the heap being measured.
    """
    inst = launched = launch_exc = None
    start = _free()
    try:
        system.register(app)
    except Exception as exc:  # noqa: BLE001 - classify, never swallow
        return start, None, None, None, type(exc).__name__, None, None
    registered = _free()
    for inst in system.launcher_ring:
        if (getattr(inst, 'CLASS', None)
                or type(inst).__name__) == cls:
            break
    else:
        return start, registered, None, None, 'NotInRing', None, None
    t0 = time.ticks_us()
    try:
        system.switch(inst)
    except Exception as exc:  # noqa: BLE001
        launch_exc = type(exc).__name__
    # The first switch is what an on-demand load pays: a module the app
    # imports at use time shows here, not in the register delta.
    launch_ms = time.ticks_diff(time.ticks_us(), t0) // 1000
    launched = _free()
    return start, registered, launched, inst, None, launch_exc, launch_ms


def _free():
    gc.collect()
    return gc.mem_free()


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
    common.inject_standins()
    import appregistry
    appregistry.autoload_list = ()
    import wasp
    system = wasp.system
    system.register_defaults()

    # Dry run: temporaries this script leaves on the VM stack settle, and the
    # app under test is then measured from a steady heap.
    warm = _Control()
    _measure(system, warm, '_Control')
    system.launcher_ring.remove(warm)
    app, cls = spec, spec[spec.rindex('.') + 1:]
    if form == 'control':
        app, cls = _Control(), '_Control'
    (free_before, free_after_register, free_after_launch, inst, exc_name,
     launch_exc, launch_ms) = _measure(system, app, cls)
    if exc_name is not None:
        _emit(tracer, {
            'stage': 'loadcost:' + form, 'status': 'failed', 'app': label,
            'form': form, 'spec': spec, 'mpy_bytes': mpy,
            'exception': exc_name, 'launch_ms': None, 't_ms': 0,
            'label': tracer._label})
        return

    origin_file, origin_via = _origin_file(inst)

    _emit(tracer, {
        'stage': 'loadcost:' + form, 'status': 'ok', 'app': label,
        'form': form, 'spec': spec, 'mpy_bytes': mpy,
        'free_before': free_before,
        'free_after_register': free_after_register,
        'delta_register': free_before - free_after_register,
        'free_after_launch': free_after_launch,
        'delta_launch': free_before - free_after_launch,
        'launch_exception': launch_exc, 'launch_ms': launch_ms,
        'origin_file': origin_file, 'origin_via': origin_via,
        't_ms': 0, 'label': tracer._label})


if __name__ == '__main__':  # imported by the host tests; run as a script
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
