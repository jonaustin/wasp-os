# SPDX-License-Identifier: LGPL-3.0-or-later
"""Deterministic capacity workload for the heapbench 32-bit target.

Frozen into the image, so its bytecode is not on the heap it measures;
``workload.py`` is the entry point::

    micropython -X heapsize=<n> workload.py <mode> [args]

``capacity <form> <pool>``  Enable the pool's apps in order through
    ``Manager.register``, as the Software app does. Each must reach a ring,
    launch, return to the face and launch again. An app that is already
    enabled is reported and not counted. The first ``MemoryError`` ends the
    set; later candidates are ``not-attempted``.
``restore <form>``  In a fresh process, let wasp-os restore ``settings.json``
    and launch every launcher app twice. The host compares what came back with
    the set that ``capacity`` got working.
``reboot``     The same, once each, for the ordinary saved configuration.
``installed``  Only boot. The host runs it with and without the uploads on
    flash.
``settings <cycles>``  Boot (Settings is registered at boot), then open
    Settings, swipe through every page and exit to the face, ``cycles``
    times. The post-GC free before and after each visit shows what repeated
    visits retain and whether anything accumulates across them.

A pool line is ``label <TAB> kind <TAB> set <TAB> mpy_bytes <TAB> spec`` and is
streamed, so the pool does not occupy the heap it measures. ``spec`` is what
``Manager.register`` takes; ``mpy_bytes`` is ``-`` for frozen apps.

The ``uploaded`` form runs as firmware without the launcher apps built in,
because wasp-os restores a built-in app in place of an upload of the same name.
"""

import gc
import sys


# Recording reserve, in bytes. When gc.mem_free() falls below this the workload
# stops enabling further candidates and writes one compact limit record.
# MicroPython's GC does not defragment, so once the heap is churning near
# exhaustion even a small json.dumps can fail; stopping while there is still
# room keeps the heap in its last good state so the capacity limit -- the
# number that matters most -- stays recordable. The reserve is small against
# the ~42 KB heap (well under one app), so the limit is reported within one
# candidate of the true OOM point, and any candidate that genuinely OOMs before
# the reserve is still recorded as the first failure.
RESERVE = 1500


def _ring_ids(system):
    ids = set()
    for app in system.launcher_ring:
        ids.add(id(app))
    for app in system.quick_ring:
        ids.add(id(app))
    return ids


def _new_instance(system, before):
    """The ring member that was not present before a register() call."""
    for app in system.launcher_ring:
        if id(app) not in before:
            return app
    for app in system.quick_ring:
        if id(app) not in before:
            return app
    return None


def _origin(inst):
    """Origin evidence for an instance.

    ``type(inst).__module__`` is the authoritative module the class was
    defined in: a top-level name (``week_clock``) means the uploaded
    ``apps/<name>.mpy`` top-level fallback loaded it; a dotted
    ``apps.user.<name>`` means the frozen module did. ``register()`` evicts
    the module from ``sys.modules`` (wasp.py), so the module object is often
    gone; we then reach a namespace through a method's ``__globals__``. That
    walk only accepts a method whose globals belong to the class's own module
    -- an inherited method's globals point at the *parent* class's module,
    which is not this instance's origin (an uploaded subclass inheriting a
    frozen parent would otherwise report the parent's file). ``file=None``
    with ``set=uploaded`` is itself evidence the fallback loaded the
    ``.mpy``: the only top-level ``<name>`` on ``sys.path`` is
    ``apps/<name>.mpy``.
    """
    mod_name = getattr(type(inst), '__module__', None)
    info = {'class_module': mod_name, 'file': None, 'via': None}
    mod = sys.modules.get(mod_name) if mod_name else None
    if mod is not None:
        info['file'] = getattr(mod, '__file__', None)
        if info['file'] is not None:
            info['via'] = 'sys.modules'
    if info['file'] is None:
        for attr in ('foreground', 'background', '__init__'):
            fn = getattr(type(inst), attr, None)
            glb = getattr(fn, '__globals__', None)
            if not glb:
                continue
            # Only a method defined in the class's own module is valid
            # origin evidence; skip an inherited method whose globals belong
            # to another module (e.g. a frozen parent of an uploaded subclass).
            if mod_name and glb.get('__name__') != mod_name:
                continue
            try:
                f = glb['__file__']
            except KeyError:
                continue
            if f:
                info['file'] = f
                info['via'] = '__globals__'
                break
    return info


def _enabled(system, cls):
    for ring in (system.launcher_ring, system.quick_ring):
        for app in ring:
            if type(app).__name__ == cls:
                return True
    return False


def _boot(tracer, form='frozen'):
    """Boot to a drawn face; return the manager."""
    import common

    if form == 'uploaded':
        import appregistry

        appregistry.software_list = ()
        appregistry.autoload_list = tuple(
            app for app in appregistry.autoload_list if app[1])
    return common.boot_system(tracer)[1]


def _launch(tracer, system, inst, label, form, kind, spec, mpy_bytes, attempt):
    """Launch inst, return to the face, and only then record a row.

    The heap is read while the app is open. The face is looked up each time: an
    app such as Faces replaces it, and holding the old one would keep it alive.
    """
    import common

    common.reset_low_water()
    t0 = common.now_ms()
    system.switch(inst)
    launch_ms = common.now_ms() - t0
    low = common.low_water()
    free = tracer.measure()
    system.switch(system.quick_ring[0])
    tracer.checkpoint(
        'app:{}:{}'.format(label, attempt),
        sample_low=False, status='ok', free=free,
        app=label, form=form, kind=kind, spec=spec,
        mpy_bytes=mpy_bytes, launch_ms=launch_ms, low=low,
        attempt=attempt,
    )


def _safe_emit(tracer, rec):
    """Emit one record under heap pressure.

    Collects before each try and retries; if the record still will not fit it
    is dropped rather than crashing the run. The profiler recomputes the
    capacity summary from the per-candidate rows that did land, so losing a
    late summary record never loses the measurement.
    """
    for _ in range(3):
        gc.collect()
        try:
            tracer._emit(rec)
            return True
        except (MemoryError, OSError):
            continue
    return False


def _record_failure(tracer, summ, label, form, kind, spec, mpy_bytes,
                    exc_name, stage='register'):
    """Record a failed candidate under heap pressure.

    ``stage`` names the step that failed (``register``, ``cold`` or ``warm``)
    so the row is not mislabelled: a launch failure after a successful register
    is a launch failure, never silently a register failure. Collects first (the
    failed import's partial allocations are then free), then tries the
    checkpoint; retries if the record allocation itself failed. A skipped row
    never turns a failure into a success.
    """
    summ['failed'] += 1
    if exc_name == 'MemoryError' and summ.get('first_failure') is None:
        try:
            summ['first_failure'] = {'label': label, 'exception': exc_name,
                                     'spec': spec, 'stage': stage}
        except MemoryError:
            summ['first_failure'] = {'label': label, 'exception': exc_name}
    rec = {
        'stage': 'app:{}:{}'.format(label, stage), 'status': 'failed',
        'app': label, 'form': form, 'kind': kind, 'spec': spec,
        'mpy_bytes': mpy_bytes, 'exception': exc_name, 'attempt': stage,
    }
    for _ in range(2):
        gc.collect()
        try:
            tracer._emit(rec)
            return
        except (MemoryError, OSError):
            continue


def _emit_limit(tracer, summaries, pool_size, total, reserve_at):
    """Emit one compact, authoritative limit record for the current set(s).

    Carries the first failure tracked *in memory* (set by :func:`_record_failure`
    on the first ``MemoryError``) plus the enabled/usable/failed counts, so the
    capacity limit is recorded even when a per-candidate failure row itself
    could not be written under heap pressure. ``remaining`` is how many
    candidates were still un-attempted when the reserve stopped the run -- the
    evidence that the failure happened inside the pool, not at its end.
    """
    for form, summ in summaries.items():
        ff = summ.get('first_failure')
        rec = {
            'stage': 'capacity:limit', 'status': 'failed', 'form': form,
            'first_failure': ff['label'] if ff else None,
            'first_failure_stage': ff.get('stage') if ff else None,
            'exception': ff['exception'] if ff else 'HeapReserve',
            'reserve_at': reserve_at,
            'enabled': summ['enabled'], 'usable': summ['usable'],
            'failed': summ['failed'],
            'remaining': (pool_size - total) if pool_size else None,
            'exhausted': True, 't_ms': 0, 'label': tracer._label,
        }
        _safe_emit(tracer, rec)


def _leave(system):
    """Return to the face, even from an app whose background() raises."""
    for _ in range(2):  # switch() gives up on the app after the first error
        try:
            system.switch(system.quick_ring[0])
            return
        except Exception:  # noqa: BLE001
            pass


def _try_app(tracer, system, summ, row):
    """Enable one candidate and launch it twice; return the failure, if any.

    The relaunch row is what marks an app as working, so everything else that
    can fail comes before it.
    """
    label, kind, form, mpy_bytes, spec = row
    stage = 'register'
    inst = None
    try:
        before = _ring_ids(system)
        system.register(spec)
        inst = _new_instance(system, before)
        before = None
        if inst is None:
            raise RuntimeError
        # The Software app saves the enabled list, and the manager keeps it.
        system._settings.setdefault('apps', []).append(spec)
        summ['enabled'] += 1
        origin = _origin(inst)
        tracer.note('origin', app=label, form=form, mpy_bytes=mpy_bytes,
                    **origin)
        origin = None
        for stage in ('cold', 'warm'):
            _launch(tracer, system, inst, label, form, kind, spec, mpy_bytes,
                    stage)
        summ['usable'] += 1
        return None
    except Exception as exc:  # noqa: BLE001 - classify, never swallow
        exc_name = type(exc).__name__
    if exc_name == 'RuntimeError' and inst is None:
        exc_name = 'NotInRing'
    _leave(system)
    if inst in system.launcher_ring:
        system.launcher_ring.remove(inst)
    if spec in system._settings.get('apps', ()):
        system._settings['apps'].remove(spec)
    inst = None
    _record_failure(tracer, summ, label, form, kind, spec, mpy_bytes,
                    exc_name, stage=stage)
    return exc_name


def run_capacity(tracer, form, pool_file):
    system = _boot(tracer, form)
    pool_size = 0
    with open(pool_file) as fh:
        for line in fh:
            if line.strip() and not line.startswith('#'):
                pool_size += 1

    summ = {'set': form, 'enabled': 0, 'usable': 0, 'failed': 0,
            'first_failure': None}
    full = False
    total = 0
    with open(pool_file) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            label, kind, _form, mpy, spec = line.split('\t')
            total += 1
            skip = None
            if full:
                skip = 'not-attempted'
            elif _enabled(system, spec[spec.rindex('.') + 1:]):
                skip = 'already-enabled'
            if skip:
                _safe_emit(tracer, {
                    'stage': 'app:{}:{}'.format(label, skip), 'status': skip,
                    'app': label, 'form': form, 'spec': spec, 't_ms': 0})
                continue
            gc.collect()
            if gc.mem_free() < RESERVE:
                _emit_limit(tracer, {form: summ}, pool_size, total - 1, label)
                return
            row = (label, kind, form, None if mpy == '-' else int(mpy), spec)
            if _try_app(tracer, system, summ, row) == 'MemoryError':
                full = True
    _safe_emit(tracer, {'kind': 'note', 'text': 'summary', 'summary': summ,
                        't_ms': 0})


def run_settings_visits(tracer, cycles):
    """Open Settings repeatedly, paging through it, and exit to the face.

    Settings is registered at boot and held by the launcher ring, so this
    measures what repeated visits cost after garbage collection and whether
    anything accumulates across them. Each visit opens the app, swipes
    through every page and exits; the post-GC free before and after each
    visit is a checkpoint pair, and the delta between the first ``before``
    and the last ``after`` is the net retention of the whole workload.
    """
    system = _boot(tracer)
    inst = None
    for app in system.launcher_ring:
        if type(app).__name__ == 'SettingsApp':
            inst = app
    if inst is None:
        raise RuntimeError('SettingsApp is not in the launcher ring')

    import wasp

    for n in range(1, cycles + 1):
        tracer.checkpoint('settings:visit{}:before'.format(n))
        system.switch(inst)
        for _page in range(len(inst._settings)):
            inst.swipe((wasp.EventType.UP, 120, 120))
        _leave(system)
        tracer.checkpoint('settings:visit{}:after'.format(n))


def run_restored(tracer, form, attempts):
    """Launch every launcher app the saved settings brought back."""
    system = _boot(tracer, form)
    for idx in range(len(system.launcher_ring)):
        inst = system.launcher_ring[idx]
        # An app that loads on demand is an entry that names its class
        name = inst.NAME
        cls = getattr(inst, 'CLASS', None) or type(inst).__name__
        spec = getattr(inst, 'MODULE', None)
        spec = (spec[:spec.rindex('.')] if spec
                else type(inst).__module__)
        for attempt in attempts:
            rec = None
            try:
                _launch(tracer, system, inst, name, form, cls, spec, None,
                        attempt)
            except Exception as exc:  # noqa: BLE001 - recorded as a row
                rec = {'stage': 'app:{}:{}'.format(name, attempt),
                       'status': 'failed', 'app': name, 'form': form,
                       'kind': cls, 'spec': spec,
                       'exception': type(exc).__name__, 'attempt': attempt,
                       't_ms': 0}
            if rec:
                _leave(system)
                _safe_emit(tracer, rec)
                break


def main():
    import common

    common.parse_flags()
    common.setup_path()

    mode = sys.argv[1]
    form = sys.argv[2] if len(sys.argv) > 2 else 'frozen'
    tracer = common.Tracer(label='workload:' + mode)
    if mode == 'capacity':
        run_capacity(tracer, form, sys.argv[3])
    elif mode == 'restore':
        run_restored(tracer, form, ('restored', 'relaunched'))
    elif mode == 'reboot':
        run_restored(tracer, form, ('reboot',))
    elif mode == 'installed':
        _boot(tracer)
    elif mode == 'settings':
        run_settings_visits(tracer, int(sys.argv[2]) if len(sys.argv) > 2
                            else 5)
    else:
        raise ValueError(mode)
