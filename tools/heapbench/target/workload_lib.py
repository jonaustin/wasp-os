# SPDX-License-Identifier: LGPL-3.0-or-later
"""Deterministic capacity workload for the heapbench 32-bit target.

Frozen into the image, so its bytecode is not on the heap it measures;
``workload.py`` is the entry point.

Run by the 32-bit unix port (or, later, on an authorized watch) from the
fixture flash root::

    micropython -X heapsize=<n> workload.py <mode> [pool.tsv]

Modes
-----
``capacity``  Enable a pool of candidate apps in order via ``Manager.register``
              (the same runtime path the Software app uses -- one image for all
              N, not one image per N). For each candidate: register, confirm the
              instance actually landed in a ring, launch it (``switch`` ->
              ``foreground``), record cold and warm launch latency and heap, then
              return to the face. The first ``MemoryError`` is the *first
              failure*; the candidates after it are ``not-attempted``, never a
              silent skip. Emits per-candidate rows and a per-set summary.
``reboot``    Fresh process: load ``settings.json`` (the enabled set a previous
              run saved) and launch each enabled app, verifying the saved
              configuration restarts. Records the same per-app rows.
``installed`` Control: list the uploaded ``.mpy`` present on flash *without*
              registering any of them. Installed-but-not-enabled apps must not
              move the heap; this quantifies that the capacity numbers above are
              about *enabled* apps, not files on disk.

The candidate pool is a tab-separated file (``workload_pool.tsv`` by default)
written by ``tools/heapbench/bench.py`` and **streamed one line at a time** --
never loaded into a list, so the pool does not occupy the heap it measures. Each
line::

    label <TAB> kind <TAB> set <TAB> mpy_bytes <TAB> spec

with ``set`` = ``frozen``|``uploaded``, ``kind`` = ``app``|``face``|``filler``|
``builtin``, ``mpy_bytes`` = an integer or ``-`` (frozen: their bytecode lives in
the image's ROM, off the GC heap).

``spec`` is what ``Manager.register`` takes: ``apps.user.<name>.<Label>App`` for
a frozen module, ``apps.<name>.<Label>App`` for an uploaded ``.mpy`` (the
one-dot form triggers wasp.py's top-level upload fallback). ``mpy_bytes`` is the
on-flash ``.mpy`` size for uploaded candidates (null for frozen: their bytecode
lives in the image's ROM, off the GC heap).

Recording is heap-pressure-aware: when a candidate fails with ``MemoryError``
the handler collects first and retries the record, because the failure that
matters most (the capacity limit) is exactly the one an exhausted heap makes
hard to write down. A candidate whose instance never reaches a ring is a
recorded failure, never a silent skip.
"""

import gc
import os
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


def _boot(tracer):
    """Boot to a drawn face; return ``(system, face)``.

    The boot stages are measured by :func:`common.boot_system` so the boot,
    lifecycle and capacity traces report the same baseline identically.
    """
    import common

    _wasp, system, face = common.boot_system(tracer)
    return system, face


def _launch(tracer, system, face, inst, label, form, kind, spec, mpy_bytes,
            attempt):
    """Launch inst from the face, record a row, return to the face."""
    import common

    common.reset_low_water()
    t0 = common.now_ms()
    system.switch(inst)
    launch_ms = common.now_ms() - t0
    low = common.low_water()
    tracer.checkpoint(
        'app:{}:{}'.format(label, attempt),
        sample_low=False, status='ok',
        app=label, form=form, kind=kind, spec=spec,
        mpy_bytes=mpy_bytes, launch_ms=launch_ms, low=low,
        attempt=attempt,
    )
    system.switch(face)
    return launch_ms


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


def run_capacity(tracer, pool_file):
    """Stream a tab-separated pool one line at a time; measure each candidate.

    The pool is *not* loaded into a list: on a 42 KB heap a JSON pool of 49
    entries would occupy ~13 KB before the first app is registered, so the
    measurement tool would eat the headroom it is meant to measure. Each line
    is parsed, used and released; only the small per-set summaries persist.
    Line format: ``label <TAB> kind <TAB> set <TAB> mpy_bytes <TAB> spec``.
    """
    tracer.checkpoint('baseline_after_boot', sample_low=False)
    system, face = _boot(tracer)

    try:
        fh = open(pool_file)
    except OSError as exc:
        sys.stderr.write('workload: cannot read pool {}: {}\n'.format(
            pool_file, exc))
        sys.exit(2)

    # Count the pool up front, while the heap is healthy, so the limit record
    # can report how many candidates were left when the reserve stopped the run.
    pool_size = 0
    try:
        _cnt = open(pool_file)
        for _l in _cnt:
            _ls = _l.strip()
            if _ls and not _ls.startswith('#'):
                pool_size += 1
        _cnt.close()
    except OSError:
        pool_size = 0

    summaries = {}
    failed_sets = {}
    attempted = 0
    total = 0
    while True:
        line = fh.readline()
        if not line:
            break
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = line.split('\t')
        if len(parts) < 5:
            continue
        total += 1
        label = parts[0]
        kind = parts[1]
        form = parts[2]
        mpy_bytes = None if parts[3] == '-' else int(parts[3])
        spec = parts[4]
        # Recording reserve: stop while there is still room to write the limit
        # record (see RESERVE). This check runs before any per-candidate
        # allocation, so it fires while the heap is still in its last good
        # state; the limit record carries the true first failure tracked in
        # memory, so it survives even if a per-candidate failure row could not
        # be written.
        if gc.mem_free() < RESERVE:
            gc.collect()
            if gc.mem_free() < RESERVE:
                _emit_limit(tracer, summaries, pool_size, total, label)
                break
        summ = summaries.setdefault(form, {
            'set': form, 'enabled': 0, 'usable': 0, 'failed': 0,
            'relaunch_failed': 0, 'launch_ms': [], 'first_failure': None,
        })
        if form in failed_sets:
            _safe_emit(tracer, {
                'stage': 'app:{}:not-attempted'.format(label),
                'status': 'not-attempted', 'app': label, 'form': form,
                'kind': kind, 'spec': spec, 'mpy_bytes': mpy_bytes,
                't_ms': 0, 'label': tracer._label,
            })
            continue
        attempted += 1
        # --- enable: register() must actually land the instance in a ring ---
        inst = None
        exc_name = None
        try:
            before = _ring_ids(system)
            system.register(spec)
            inst = _new_instance(system, before)
            if inst is None:
                exc_name = 'NotInRing'
        except Exception as exc:  # noqa: BLE001 - classify, never swallow
            exc_name = type(exc).__name__
        if exc_name is not None:
            _record_failure(tracer, summ, label, form, kind, spec, mpy_bytes,
                            exc_name, stage='register')
            if exc_name == 'MemoryError':
                failed_sets[form] = True
            continue
        summ['enabled'] += 1
        # Origin evidence right after enable, so a later launch failure still
        # records whether the .mpy (or frozen module) was really loaded. This
        # is evidence, not the measurement: under heap pressure a skipped note
        # is better than a crashed run.
        origin = _origin(inst)
        try:
            tracer.note(
                'origin {} form={} class_module={} file={} via={} mpy_bytes={}'
                .format(label, form, origin.get('class_module'),
                        origin.get('file'), origin.get('via'), mpy_bytes),
                app=label,
            )
        except (MemoryError, OSError):
            pass
        # --- launch (cold): the capacity unit; a failure here is the limit ---
        try:
            cold_ms = _launch(tracer, system, face, inst, label, form, kind,
                              spec, mpy_bytes, 'cold')
            summ['launch_ms'].append(cold_ms)
            summ['usable'] += 1
        except Exception as exc:  # noqa: BLE001
            _record_failure(tracer, summ, label, form, kind, spec, mpy_bytes,
                            type(exc).__name__, stage='cold')
            if type(exc).__name__ == 'MemoryError':
                failed_sets[form] = True
            continue
        # --- relaunch (warm): stability signal, not the capacity limit. Near
        # the limit a second run can fail on heap the first run freed; that is
        # recorded, but it does not move first_failure or mark the set
        # exhausted (the app enabled and launched once).
        try:
            _launch(tracer, system, face, inst, label, form, kind, spec,
                    mpy_bytes, 'warm')
        except Exception as exc:  # noqa: BLE001
            summ['relaunch_failed'] += 1
            try:
                tracer.note(
                    'relaunch failed for {} {} ({}): enabled and launched '
                    'once, heap too tight to run a second time'.format(
                        label, form, type(exc).__name__),
                    app=label, form=form, relaunch_failed=True,
                )
            except (MemoryError, OSError):
                pass
    fh.close()

    # Best-effort summary; the profiler is the source of truth and recomputes
    # this from the rows, so a dropped summary here is not a lost measurement.
    for form, summ in summaries.items():
        ms = sorted(summ.pop('launch_ms'))
        summ['launch_ms'] = ({
            'n': len(ms), 'min': ms[0], 'median': ms[len(ms) // 2],
            'max': ms[-1],
        } if ms else None)
        summ['candidates'] = total
        summ['attempted'] = attempted
        summ['exhausted'] = form in failed_sets
        _safe_emit(tracer, {
            'kind': 'note', 'text': 'summary', 'summary': summ,
            't_ms': 0, 'label': tracer._label,
        })
    return summaries


def run_reboot(tracer):
    system, face = _boot(tracer)
    launched = 0
    failed = []
    for inst in list(system.launcher_ring):
        name = getattr(type(inst), 'NAME', 'app')
        spec = getattr(type(inst), '__module__', '?')
        try:
            _launch(tracer, system, face, inst, name, 'frozen', 'app',
                    spec, None, 'reboot')
            launched += 1
        except Exception as exc:  # noqa: BLE001 - classify, never swallow
            exc_name = type(exc).__name__
            failed.append(name)
            # Leave the half-started app, so its background() cannot fail the
            # next one. switch() gives up on it after the first error.
            for _ in range(2):
                try:
                    system.switch(face)
                    break
                except Exception:  # noqa: BLE001
                    pass
            # A failed reboot launch is a checkpoint row, not just a note: the
            # stage view must show it, because a silently skipped or failed
            # launch is not a success. Emit under heap pressure so a tight heap
            # cannot drop the row either.
            _safe_emit(tracer, {
                'stage': 'app:{}:reboot'.format(name), 'status': 'failed',
                'app': name, 'form': 'frozen', 'kind': 'app', 'spec': spec,
                'mpy_bytes': None, 'exception': exc_name,
                'attempt': 'reboot', 't_ms': 0, 'label': tracer._label,
            })
    tracer.note('reboot verified {} launcher apps, {} failed: {}'.format(
        launched, len(failed), ','.join(failed) if failed else 'none'),
        reboot_launched=launched, reboot_failed=failed)


def run_installed(tracer):
    _boot(tracer)[0]
    # The control's measurement is this checkpoint: the heap with the uploaded
    # .mpy present on flash but nothing registered, which must equal the boot
    # baseline. Enumerating the files is context only, and this mode runs from
    # workload.py's tight, possibly fragmented heap -- so enumeration is
    # best-effort: a MemoryError there degrades the count, never the run.
    tracer.checkpoint('baseline_after_boot', sample_low=False)
    mpys = []
    total = 0
    enum_ok = True
    try:
        files = sorted(os.listdir('apps'))
        mpys = [f for f in files if f.endswith('.mpy')]
        for f in mpys:
            try:
                total += os.stat('apps/' + f)[6]
            except (OSError, MemoryError):
                pass
    except (OSError, MemoryError):
        enum_ok = False
    tracer.note(
        'installed control: {} .mpy on flash ({} bytes) NOT registered; heap '
        'must equal the boot baseline{}'.format(
            len(mpys), total,
            '' if enum_ok else ' (enumeration incomplete under heap pressure)'),
        installed_mpys=len(mpys), installed_bytes=total,
        enumeration_incomplete=not enum_ok,
    )


def main():
    import common

    common.parse_flags()
    common.setup_path()

    mode = sys.argv[1] if len(sys.argv) > 1 else 'capacity'
    pool_file = sys.argv[2] if len(sys.argv) > 2 else 'workload_pool.tsv'
    tracer = common.Tracer(label='workload:' + mode)
    tracer.note('heapbench capacity workload: 32-bit unix MicroPython under '
                'stand-ins; mode={}'.format(mode))

    if mode == 'capacity':
        run_capacity(tracer, pool_file)
    elif mode == 'reboot':
        run_reboot(tracer)
    elif mode == 'installed':
        run_installed(tracer)
    else:
        sys.stderr.write('workload: unknown mode {}\n'.format(mode))
        sys.exit(2)
    sys.stdout.flush()
