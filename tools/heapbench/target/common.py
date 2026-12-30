# SPDX-License-Identifier: LGPL-3.0-or-later
"""heapbench target helpers (frozen into the 32-bit image).

Pure MicroPython. Imported by the trace scripts (``trace_boot``,
``trace_lifecycle``, ``workload``) which are uploaded to the fixture flash and
run by the 32-bit unix port -- or, later, on an authorized watch via
``wasptool exec``.

Everything here is measurement plumbing; nothing is imported by the shipping
``wasp/`` tree, so a normal build pays no cost.

Record format (one JSON object per line on stdout, consumed by
``tools/heapbench/profiler.py``)::

    {"stage": name, "free": int, "largest": int, "low": int|null,
     "delta": int|null, "t_ms": int, "status": str, ...extras}

``delta`` is the *signed retained delta* ``free_before - free_after``:
positive means the stage retained memory (free shrank), negative means it
released memory. It is ``null`` for the first checkpoint and for stages whose
``free`` is unavailable.
"""

import gc
import json
import sys
import time


# --------------------------------------------------------------------------
# Clock
# --------------------------------------------------------------------------
def now_ms():
    """Milliseconds since an arbitrary point; only differences are meaningful."""
    return time.ticks_ms()


# --------------------------------------------------------------------------
# Probe control (overhead bound)
# --------------------------------------------------------------------------
# The largest-free-run binary search is the expensive probe. The overhead
# control run passes ``--no-largest`` so :func:`parse_flags` clears this and
# the tracer skips the search; the wall-time difference against a fully
# instrumented run bounds the instrumentation cost. Default on for real runs.
PROBE_LARGEST = True


def parse_flags():
    """Strip heapbench control flags from ``sys.argv`` (call before parsing
    positional arguments). ``--no-largest`` disables the largest-free-run
    probe for the overhead control run."""
    global PROBE_LARGEST
    if '--no-largest' in sys.argv:
        PROBE_LARGEST = False
        sys.argv.remove('--no-largest')


# --------------------------------------------------------------------------
# GC probes
# --------------------------------------------------------------------------
def free_after_collect():
    """gc.mem_free() after a full collect: the retained-heap low mark."""
    gc.collect()
    return gc.mem_free()


def largest_free_run():
    """Size of the largest *contiguous* free GC run, in bytes.

    Binary-search the largest ``bytearray`` that allocates successfully after
    ``gc.collect()``. ``gc_free`` keeps head/tail free blocks unmerged and
    ``gc_alloc`` will take any FREE run, so a successful ``bytearray(n)`` after
    a collect proves a contiguous run of at least ``n`` exists. This measures
    fragmentation the way a single large app allocation would experience it --
    not total free bytes, which can be plentiful yet unusable.

    Pure Python and deterministic; it is never referenced by a shipped build.
    Each successful probe allocation is dropped and collected before the next
    iteration so the search cannot inflate its own answer.
    """
    gc.collect()
    lo = 0
    hi = gc.mem_free()
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        try:
            buf = bytearray(mid)
        except MemoryError:
            hi = mid - 1
            continue
        # Success: a contiguous run of >= mid exists. Drop it and collect so
        # the next probe measures the same heap, not leftover fragmentation.
        best = mid
        del buf
        gc.collect()
        lo = mid + 1
    gc.collect()
    return best


def low_water():
    """Smallest gc.mem_free() seen since the last stand-in reset.

    The display stand-in samples ``gc.mem_free()`` on every write, so this
    captures dips that happen *inside* a face's ``foreground()`` rather than
    only at checkpoint boundaries. Lazy import: ``watch`` is injected into
    ``sys.modules`` by the trace script before any checkpoint runs.
    """
    import watch  # injected stand-in (sys.modules['watch'])

    return watch.get_low_water()


def reset_low_water():
    import watch

    watch._reset_low_water()


# --------------------------------------------------------------------------
# Origin evidence (frozen vs uploaded)
# --------------------------------------------------------------------------
def module_origin(mod):
    """Best-effort origin of an imported module: ``__file__`` and, for an
    uploaded ``.mpy``, its on-flash size in bytes. Frozen modules report
    ``None``/no size (their bytecode lives in the image's ROM, off the heap)."""
    path = getattr(mod, '__file__', None)
    info = {'file': path}
    if path:
        try:
            import os

            info['bytes'] = os.stat(path)[6]
        except OSError:
            info['bytes'] = None
    else:
        info['bytes'] = None
    return info


# --------------------------------------------------------------------------
# Checkpoint tracer
# --------------------------------------------------------------------------
class Tracer:
    """Emits checkpoint records as JSON lines.

    Writes only JSON to ``stream`` (default stdout); diagnostics must go to
    stderr so the raw trace stays parseable.
    """

    def __init__(self, stream=None, label=''):
        self._stream = stream if stream is not None else sys.stdout
        self._label = label
        self._prev_free = None

    def _emit(self, rec):
        # Streamed: a fragmented heap may not have room for the whole string.
        json.dump(rec, self._stream)
        self._stream.write('\n')

    def checkpoint(self, name, free=None, largest=None, sample_low=False,
                   status='ok', **extra):
        """Record one checkpoint.

        ``free``/``largest`` are measured now if not supplied. ``sample_low``
        pulls the stand-in low-water mark (call :func:`reset_low_water` before
        the phase whose dip you want). ``status`` is ``ok`` or ``unavailable``
        (hardware-only stage); an unavailable record carries ``free=None``.
        """
        if status == 'unavailable':
            rec = {
                'stage': name,
                'free': None,
                'largest': None,
                'low': None,
                'delta': None,
                't_ms': now_ms(),
                'status': 'unavailable',
                'label': self._label,
            }
            rec.update(extra)
            self._emit(rec)
            return rec

        if free is None:
            free = free_after_collect()
        if largest is None and PROBE_LARGEST:
            largest = largest_free_run()

        delta = None
        if self._prev_free is not None:
            delta = self._prev_free - free
        self._prev_free = free

        rec = {
            'stage': name,
            'free': free,
            'largest': largest,
            'low': low_water() if sample_low else None,
            'delta': delta,
            't_ms': now_ms(),
            'status': status,
            'label': self._label,
        }
        rec.update(extra)
        self._emit(rec)
        return rec

    def note(self, text, **extra):
        """A non-checkpoint annotation (scope note, hypothesis, finding)."""
        rec = {'kind': 'note', 'text': text, 't_ms': now_ms(), 'label': self._label}
        rec.update(extra)
        self._emit(rec)


# --------------------------------------------------------------------------
# Shared boot sequence
# --------------------------------------------------------------------------
def setup_path():
    """Mirror wasp/boards/pinetime boot.py module resolution.

    Frozen modules come first (so the OS's ``apps.*`` packages resolve to the
    image, never to an uploaded top-level directory); the fixture flash's
    ``apps/`` directory is appended last so uploaded ``.mpy`` files are
    reachable as top-level modules through ``Manager.register``'s fallback.
    The cwd entries are removed so a ``wasp/`` directory in the fixture cannot
    shadow the frozen ``wasp`` module.
    """
    for _p in ('', '.'):
        while _p in sys.path:
            sys.path.remove(_p)
    try:
        sys.path.remove('.frozen')
    except ValueError:
        pass
    sys.path.insert(0, '.frozen')
    sys.path.append('apps')


def boot_system(tracer, with_drivers_stage=False):
    """Boot to a drawn face under the stand-ins; return ``(wasp, system, face)``.

    Emits the same boot checkpoints as ``trace_boot`` (minus the hardware-only
    ``drivers`` stage unless ``with_drivers_stage``), so the boot baseline is
    measured identically across the boot, lifecycle and capacity traces. The
    stand-ins are injected through ``sys.modules`` before ``import wasp``; the
    frozen drivers are never imported, so no hardware stage is invented here.
    """
    tracer.checkpoint('interpreter', sample_low=False)

    if with_drivers_stage:
        tracer.checkpoint(
            'drivers',
            status='unavailable',
            reason='stand-in replaces drivers; frozen drivers never imported '
                   'under emulation',
        )

    from standins import watch as _watch
    from standins import machine as _machine
    sys.modules['watch'] = _watch
    sys.modules['machine'] = _machine
    sys.modules['os'] = _watch.os  # About reads uname() and /flash

    tracer.checkpoint(
        'graphics_fonts',
        sample_low=False,
        note='simulated: stand-in display + frozen draw565 + sensor stubs; '
             'no hardware display-controller init',
    )

    import wasp
    tracer.checkpoint('manager', sample_low=False)

    system = wasp.system
    reset_low_water()
    system.register_defaults()
    tracer.checkpoint('registered_defaults', sample_low=True)

    reset_low_water()
    system._load_settings()
    tracer.checkpoint('restored_settings', sample_low=True)

    wasp.watch.display.poweron()
    wasp.watch.display.mute(True)
    reset_low_water()
    system.switch(system.quick_ring[0])
    tracer.checkpoint('first_face_draw', sample_low=True)

    return wasp, system, system.quick_ring[0]
