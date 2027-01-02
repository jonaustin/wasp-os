# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for tools/heapbench, the opt-in 32-bit heap profiler.

Host-side only by default. Synthetic records exercise the profiler's parsing,
signed retained deltas, fragmentation reporting (equal free / different largest
run), incomplete-trace handling, capacity failure counting, probe-overhead
bounding and the two 80-column views, plus bench._infer_limit's pool-gap
backstop and a static scan proving a normal build never references heapbench.

The integration tests run the real 32-bit unix MicroPython under the
hardware stand-ins; they are skipped unless the target build, the generated
fixture and docker are all present (the same way test_apps_sim.py skips
without the repository virtualenv), so CI without a build stays green.
With HEAPBENCH_CI=1 they are mandatory instead: CI builds the target first
(bench.py --build-only) and a missing build fails the run rather than
silently skipping the checks.
"""
import importlib
import io
import json
import os
import shutil
import subprocess
import sys
import types
import weakref
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent
HEAPBENCH = TOOLS / 'heapbench'

sys.path.insert(0, str(HEAPBENCH))
import profiler  # noqa: E402  (path set above)
import bench     # noqa: E402


# --------------------------------------------------------------------------
# Record builders
# --------------------------------------------------------------------------
def _rec(stage, free, largest=None, low=None, delta=None, status='ok', **extra):
    """A checkpoint record like the target's tracer emits."""
    r = {'stage': stage, 'free': free, 'largest': largest, 'low': low,
         'delta': delta, 'status': status, 't_ms': 0, 'label': 'test'}
    r.update(extra)
    return r


def _app_rec(app, form, attempt, status, **extra):
    """A per-candidate capacity row (register / cold / warm / not-attempted)."""
    r = {'stage': 'app:{}:{}'.format(app, attempt), 'app': app, 'form': form,
         'attempt': attempt, 'status': status, 't_ms': 0, 'label': 'workload:t'}
    r.update(extra)
    return r


def _limit_rec(form, **extra):
    r = {'stage': 'capacity:limit', 'status': 'failed', 'form': form,
         't_ms': 0, 'label': 'workload:t'}
    r.update(extra)
    return r


# Stage-view column slices (NAME_W=32 DELTA_W=11 FREE_W=12 LARGEST_W=13 LOW_W=12)
_NAME = slice(0, 32)
_DELTA = slice(32, 43)
_FREE = slice(43, 55)
_LARGEST = slice(55, 68)
_LOW = slice(68, 80)


# --------------------------------------------------------------------------
# Signed retained deltas
# --------------------------------------------------------------------------
def test_delta_positive_is_retention_negative_is_release():
    recs = [
        _rec('interpreter', 40000, delta=None),
        # free fell 40000 -> 30000: the stage retained 10000 bytes
        _rec('graphics_fonts', 30000, delta=10000),
        # free rose 30000 -> 35000: the stage released 5000 bytes
        _rec('manager', 35000, delta=-5000),
        # unchanged
        _rec('registered_defaults', 35000, delta=0),
    ]
    text, _ = profiler.render_stage_view(recs)
    lines = {l[_NAME].strip(): l for l in text.splitlines()}
    assert lines['graphics_fonts'][_DELTA].strip() == '+10000'
    assert lines['manager'][_DELTA].strip() == '-5000'
    assert lines['registered_defaults'][_DELTA].strip() == '0'
    # The first checkpoint has no predecessor, so no delta: n/a, not 0.
    assert lines['interpreter'][_DELTA].strip() == 'n/a'


def test_fmt_delta_signs_and_units():
    assert profiler._fmt_delta(100, 11).strip() == '+100'
    assert profiler._fmt_delta(-100, 11).strip() == '-100'
    assert profiler._fmt_delta(0, 11).strip() == '0'
    assert profiler._fmt_delta(None, 11).strip() == 'n/a'


# --------------------------------------------------------------------------
# Fragmentation: equal free totals, different largest contiguous run
# --------------------------------------------------------------------------
def test_equal_free_different_largest_run_renders_differently():
    # graphics_fonts and manager both end at 8192 free bytes, but one is
    # heavily fragmented (largest run 512) and one is not (largest run 20480).
    # The report must keep them distinct: a large allocation succeeds on the
    # second and fails on the first despite the identical free total.
    recs = [
        _rec('interpreter', 40000, largest=38000, delta=None),
        _rec('graphics_fonts', 8192, largest=512, delta=31808),
        _rec('manager', 8192, largest=20480, delta=0),
    ]
    text, _ = profiler.render_stage_view(recs)
    lines = {l[_NAME].strip(): l for l in text.splitlines()}
    gf, mg = lines['graphics_fonts'], lines['manager']
    # Equal free totals ...
    assert gf[_FREE].strip() == '8192'
    assert mg[_FREE].strip() == '8192'
    # ... but the largest-free-run column differs, so the rows differ.
    assert gf[_LARGEST].strip() == '512'
    assert mg[_LARGEST].strip() == '20480'
    assert gf != mg


# --------------------------------------------------------------------------
# Incomplete traces: missing checkpoints render n/a rows, flagged, no crash
# --------------------------------------------------------------------------
def test_incomplete_trace_flags_missing_stages():
    # Only two of the seven boot stages are present.
    recs = [
        _rec('interpreter', 40000, delta=None),
        _rec('manager', 20000, delta=20000),
    ]
    text, missing = profiler.render_stage_view(recs)
    # The absent stages are reported, not silently dropped.
    for stage in ('drivers', 'graphics_fonts', 'registered_defaults',
                  'restored_settings', 'first_face_draw'):
        assert stage in missing

    # Each missing stage renders an n/a row carrying a '!' flag. The flag is
    # part of the row name, so match on the stage-name prefix.
    def row_for(stage):
        return next(l for l in text.splitlines()
                    if l[_NAME].strip().startswith(stage))
    for stage in ('drivers', 'graphics_fonts', 'first_face_draw'):
        line = row_for(stage)
        assert '!' in line[_NAME]
        assert line[_DELTA].strip() == 'n/a'
        assert line[_FREE].strip() == 'n/a'
        assert line[_LARGEST].strip() == 'n/a'
        assert line[_LOW].strip() == 'n/a'
    # A present stage still renders its real values, unflagged.
    interp = row_for('interpreter')
    assert interp[_FREE].strip() == '40000'
    assert '!' not in interp[_NAME]


def test_malformed_trace_line_is_kept_not_dropped():
    text = ('{"stage": "interpreter", "free": 40000, "delta": null}\n'
            'this is not json\n')
    recs = profiler.parse_trace(text)
    assert len(recs) == 2
    assert recs[0]['stage'] == 'interpreter'
    assert '_parse_error' in recs[1]
    # Rendering a corrupt trace does not crash.
    out, missing = profiler.render_stage_view(recs)
    assert isinstance(out, str)


# --------------------------------------------------------------------------
# Capacity failure counting
# --------------------------------------------------------------------------
def test_register_failure_counts_as_failed_not_enabled():
    recs = [
        _app_rec('alarm', 'frozen', 'register', 'failed',
                 exception='MemoryError'),
    ]
    sets = profiler.compute_capacity(recs)
    s = sets['frozen']
    assert s['enabled'] == 0      # a register failure never enabled anything
    assert s['usable'] == 0
    assert s['failed'] == 1
    assert s['first_failure']['label'] == 'alarm'
    assert s['first_failure']['exception'] == 'MemoryError'
    assert s['exhausted'] is True


def test_cold_failure_counts_enabled_and_failed():
    # A cold row exists => register succeeded => the app is *enabled*; a failed
    # cold row is also a *failed* launch. Both counters move; usable does not.
    recs = [
        _app_rec('clock', 'frozen', 'cold', 'ok', launch_ms=10),
        _app_rec('calc', 'frozen', 'cold', 'failed', exception='MemoryError'),
    ]
    sets = profiler.compute_capacity(recs)
    s = sets['frozen']
    assert s['enabled'] == 2
    assert s['usable'] == 1       # only the ok cold row launched
    assert s['failed'] == 1
    assert s['first_failure']['label'] == 'calc'


def test_non_memoryerror_failure_is_not_the_capacity_limit():
    # An OSError (a stand-in gap, e.g. an app reading a missing file) is
    # recorded but is not the heap capacity limit.
    recs = [
        _app_rec('haiku', 'uploaded', 'register', 'failed', exception='OSError'),
        _app_rec('clock', 'uploaded', 'cold', 'ok', launch_ms=8),
        _app_rec('calc', 'uploaded', 'register', 'failed',
                 exception='MemoryError'),
    ]
    sets = profiler.compute_capacity(recs)
    s = sets['uploaded']
    assert s['failed'] == 2
    # first_failure is the MemoryError, not the earlier OSError.
    assert s['first_failure']['label'] == 'calc'
    assert s['first_failure']['exception'] == 'MemoryError'


def test_not_attempted_rows_are_counted():
    recs = [
        _app_rec('a', 'frozen', 'cold', 'ok', launch_ms=5),
        _app_rec('b', 'frozen', 'register', 'failed', exception='MemoryError'),
        _app_rec('c', 'frozen', 'not-attempted', 'not-attempted'),
        _app_rec('d', 'frozen', 'not-attempted', 'not-attempted'),
    ]
    sets = profiler.compute_capacity(recs)
    s = sets['frozen']
    assert s['enabled'] == 1
    assert s['not_attempted'] == 2


# --------------------------------------------------------------------------
# bench._infer_limit: the host-side pool-gap backstop
# --------------------------------------------------------------------------
def test_infer_limit_detects_a_truncated_trace():
    # The trace stops after three candidates; the pool has five. The first
    # unrecorded candidate is the inferred limit, marked inferred.
    records = [
        _app_rec('a', 'uploaded', 'cold', 'ok', launch_ms=5),
        _app_rec('b', 'uploaded', 'cold', 'ok', launch_ms=5),
        _app_rec('c', 'uploaded', 'cold', 'ok', launch_ms=5),
    ]
    fixed, inferred = bench._infer_limit(records, ['a', 'b', 'c', 'd', 'e'],
                                         'uploaded')
    assert inferred is True
    lim = fixed[-1]
    assert lim['stage'] == 'capacity:limit'
    assert lim['first_failure'] == 'd'      # first pool entry with no row
    assert lim['inferred'] is True
    assert lim['enabled'] == 3
    assert lim['usable'] == 3
    assert lim['remaining'] == 2            # d and e were never recorded
    assert len(fixed) == len(records) + 1


def test_infer_limit_leaves_a_complete_trace_alone():
    records = [
        _app_rec('a', 'frozen', 'cold', 'ok'),
        _app_rec('b', 'frozen', 'cold', 'ok'),
        _app_rec('c', 'frozen', 'cold', 'ok'),
    ]
    fixed, inferred = bench._infer_limit(records, ['a', 'b', 'c'], 'frozen')
    assert inferred is False
    assert fixed == records


def test_infer_limit_defers_to_a_target_recorded_limit():
    records = [
        _app_rec('a', 'frozen', 'cold', 'ok'),
        _limit_rec('frozen', first_failure='b', exception='MemoryError',
                   reserve_at='b', enabled=1, usable=1, remaining=1),
    ]
    fixed, inferred = bench._infer_limit(records, ['a', 'b', 'c'], 'frozen')
    assert inferred is False
    assert fixed == records


def test_infer_limit_does_not_invent_a_limit_when_target_completed():
    # A summary record means the target ran to completion; a mid-pool gap there
    # is a lost row, not the capacity limit, so nothing is inferred.
    records = [
        _app_rec('a', 'frozen', 'cold', 'ok'),
        _app_rec('c', 'frozen', 'cold', 'ok'),   # 'b' row lost
        {'kind': 'note', 'text': 'summary', 'summary': {'enabled': 2},
         't_ms': 0, 'label': 'w'},
    ]
    fixed, inferred = bench._infer_limit(records, ['a', 'b', 'c'], 'frozen')
    assert inferred is False
    assert fixed == records


# --------------------------------------------------------------------------
# Probe overhead bound
# --------------------------------------------------------------------------
def test_probe_overhead_reports_wall_and_free_delta():
    control = [
        {'stage': 'interpreter', 't_ms': 0, 'free': 40000},
        {'stage': 'graphics_fonts', 't_ms': 100, 'free': 30000},
        {'stage': 'manager', 't_ms': 300, 'free': 20000},
    ]
    instrumented = [
        {'stage': 'interpreter', 't_ms': 0, 'free': 40000},
        {'stage': 'graphics_fonts', 't_ms': 180, 'free': 30000},
        {'stage': 'manager', 't_ms': 420, 'free': 20000},
    ]
    r = profiler.probe_overhead(control, instrumented)
    assert r['stages_compared'] == 2
    # The largest-run probe costs wall time (80ms on graphics_fonts, 40ms on
    # manager) but no free bytes.
    assert r['wall_ms_instrumented_minus_control'] == 120
    assert r['free_bytes_instrumented_minus_control'] == 0


def test_probe_overhead_below_noise_is_not_inflated():
    # Identical runs: the reported overhead is exactly zero, so no difference
    # below measurement noise is ever claimed.
    recs = [
        {'stage': 'interpreter', 't_ms': 0, 'free': 40000},
        {'stage': 'manager', 't_ms': 100, 'free': 20000},
    ]
    r = profiler.probe_overhead(recs, list(recs))
    assert r['wall_ms_instrumented_minus_control'] == 0
    assert r['free_bytes_instrumented_minus_control'] == 0


# --------------------------------------------------------------------------
# Rendered views: exact 80-column layout, right-aligned counts
# --------------------------------------------------------------------------
def test_stage_view_layout_and_width():
    recs = [
        _rec('interpreter', 39456, largest=37248, delta=None),
        _rec('drivers', None, status='unavailable'),
        _rec('graphics_fonts', 29760, largest=27152, delta=9696),
        _rec('manager', 20672, largest=18880, delta=9088),
        _rec('registered_defaults', 12528, largest=11911, delta=8144),
        _rec('restored_settings', 11312, largest=9952, delta=1216),
        _rec('first_face_draw', 11280, largest=9424, low=16, delta=32),
    ]
    text, missing = profiler.render_stage_view(recs)
    lines = text.splitlines()
    assert missing == []
    # Every line fits 80 columns exactly.
    assert all(len(l) <= 80 for l in lines)
    header = lines[0]
    assert header.startswith('Stage / app')
    for col in ('Delta B', 'Free B', 'Largest B', 'Low B'):
        assert col in header
    # Byte counts are right-aligned: the graphics_fonts row's value columns sit
    # at the right edge of their widths.
    gf = next(l for l in lines if l[_NAME].strip().startswith('graphics_fonts'))
    assert gf[_LARGEST].strip() == '27152'
    assert gf[_FREE].strip() == '29760'
    assert gf[_DELTA].strip() == '+9696'


def test_capacity_view_layout_and_width():
    recs = [
        _app_rec('alarm', 'frozen', 'cold', 'ok', launch_ms=12),
        _app_rec('timer', 'frozen', 'cold', 'ok', launch_ms=15),
        _app_rec('calc', 'frozen', 'register', 'failed',
                 exception='MemoryError'),
        _app_rec('heart', 'frozen', 'not-attempted', 'not-attempted'),
        _app_rec('read_me', 'uploaded', 'cold', 'ok', launch_ms=9),
        _app_rec('hello', 'uploaded', 'cold', 'ok', launch_ms=11),
        _app_rec('flashlight', 'uploaded', 'register', 'failed',
                 exception='MemoryError'),
    ]
    text, sets = profiler.render_capacity_view(recs)
    lines = text.splitlines()
    assert all(len(l) <= 80 for l in lines)
    header = lines[0]
    assert header.startswith('Set')
    for col in ('Enabled', 'Usable', 'First failure', 'Launch ms'):
        assert col in header
    # Frozen sorts before uploaded; counts are present and right-aligned.
    body = {l[:11].strip(): l for l in lines[2:]}
    assert 'frozen' in body and 'uploaded' in body
    assert body['frozen'][12:19].strip() == '2'    # Enabled
    assert body['uploaded'][12:19].strip() == '2'  # Enabled
    # The first failure names the app and the exception, with candidates left.
    assert 'calc (MemoryError) [1 left]' in body['frozen']


def test_capacity_view_shows_the_range_over_repeats():
    def run(missing):
        return [_app_rec(app, 'frozen', step, 'ok', launch_ms=ms)
                for app, ms in (('a', 10), ('b', 12))
                for step in ('cold', 'warm')] + [
                    {'stage': 'capacity:restored', 'form': 'frozen',
                     'usable': 2 - len(missing), 'missing': missing}]
    runs = bench._capacity_runs([run([]), run(['a']), run([])])
    assert runs['usable'] == [1, 2]
    text, _ = profiler.render_capacity_view(run([]), ranges={'frozen': [
        bench._range(runs[k]) for k in ('enabled', 'usable',
                                        'median_launch_ms')]})
    row = text.splitlines()[2]
    assert row.split() == ['frozen', '2', '1-2', 'none', '12']
    assert len(row) == 80


def test_capacity_view_reserve_limit_renders():
    recs = [
        _app_rec('a', 'uploaded', 'cold', 'ok', launch_ms=9),
        _limit_rec('uploaded', first_failure=None, exception='HeapReserve',
                   reserve_at='b', enabled=1, usable=1, remaining=3),
    ]
    text, sets = profiler.render_capacity_view(recs)
    assert 'reserve@b' in text
    assert sets['uploaded']['exhausted'] is True


def test_capacity_view_empty_trace_does_not_crash():
    text, sets = profiler.render_capacity_view([])
    assert 'no capacity rows' in text
    assert sets == {}


# --------------------------------------------------------------------------
# Memory view (the headline report)
# --------------------------------------------------------------------------
def test_render_memory_view():
    def cost(app, form, on, opened, **extra):
        return dict({'app': app, 'form': form, 'status': 'ok',
                     'delta_register': on, 'delta_launch': opened}, **extra)
    text = bench._render_memory(
        [_rec('first_face_draw', 11280, largest=9424)],
        [cost('terminal', 'frozen', 624, 1088),
         cost('terminal', 'uploaded', 1648, 2240),
         cost('calc', 'frozen', 464, 480),
         cost('calc', 'uploaded', 1904, 0, launch_exception='MemoryError'),
         cost('big', 'frozen', 900, 0, launch_exception='AttributeError'),
         {'app': 'big', 'form': 'uploaded', 'status': 'failed',
          'exception': 'MemoryError'}])
    lines = text.splitlines()
    assert lines[0] == ('Room for more apps after startup: 11280 B free, '
                        'largest block 9424 B')
    # Cheapest first; a failure is named, never shown as a byte count.
    assert [line.split() for line in lines[5:8]] == [
        ['calc', '464', '480', '1904', 'no', 'fit'],
        ['terminal', '624', '1088', '1648', '2240'],
        ['big', '900', 'error', 'no', 'fit', 'n/a']]
    assert len({len(line) for line in lines[3:8]}) == 1
    assert all(len(line) <= 80 for line in lines)


def test_render_memory_view_without_boot_row():
    assert 'n/a B free' in bench._render_memory([], [])


# --------------------------------------------------------------------------
# Normal-build isolation: nothing in the shipping tree references heapbench
# --------------------------------------------------------------------------
def test_normal_build_never_references_heapbench():
    shipping = []
    for sub in ('wasp', 'apps', 'watch_faces'):
        root = REPO / sub
        if root.exists():
            shipping.extend(sorted(root.rglob('*.py')))
    shipping.append(REPO / 'Makefile')
    shipping.append(REPO / 'wasp.toml')
    # Freeze manifests live under wasp/boards/ and are already covered by the
    # wasp/ rglob above; this keeps the intent explicit.
    offenders = []
    for p in shipping:
        if not p.exists() or not p.is_file():
            continue
        try:
            text = p.read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        if 'heapbench' in text:
            offenders.append(str(p.relative_to(REPO)))
    assert not offenders, (
        'heapbench must stay opt-in; referenced in shipping tree: %s'
        % ', '.join(offenders))


def test_heapbench_lives_only_under_tools():
    # The profiler is a tools/ concern: no heapbench module ships in the OS.
    for sub in ('wasp', 'apps', 'watch_faces'):
        root = REPO / sub
        if root.exists():
            assert not list(root.rglob('*heapbench*')), sub


# --------------------------------------------------------------------------
# Stage-view scope labels, the scope-note footnote, and failed-launch rows
# (review: the stage view must not drop the simulated/combined labels, the
# scope note, or a failed launch).
# --------------------------------------------------------------------------
def test_stage_view_renders_scope_note_footnote():
    recs = [_rec('interpreter', 39456, largest=37248)]
    text, _ = profiler.render_stage_view(
        recs, scope_note='32-bit unix under stand-ins; drivers n/a')
    lines = text.splitlines()
    assert all(len(l) <= 80 for l in lines)
    foots = [l for l in lines if l.startswith('scope: ')]
    assert len(foots) == 1
    assert 'stand-ins' in foots[0]
    # Without a scope note there is no footnote line.
    text2, _ = profiler.render_stage_view(recs)
    assert not any(l.startswith('scope: ') for l in text2.splitlines())


def test_stage_view_marks_simulated_combined_and_unavailable():
    recs = [
        _rec('drivers', None, status='unavailable'),
        _rec('graphics_fonts', 29760, largest=27152,
             note='simulated: stand-in display + frozen draw565'),
    ]
    text, _ = profiler.render_stage_view(recs)
    lines = text.splitlines()
    gf = next(l for l in lines
              if l[_NAME].strip().startswith('graphics_fonts'))
    # A simulated stage is labelled, never read as a measured hardware stage.
    assert '(sim)' in gf[_NAME]
    dr = next(l for l in lines if l[_NAME].strip().startswith('drivers'))
    assert '(unavail)' in dr[_NAME]
    # A combined stage is labelled too.
    text2, _ = profiler.render_stage_view(
        [_rec('manager', 20672, note='combined: driver + graphics init')])
    mg = next(l for l in text2.splitlines()
              if l[_NAME].strip().startswith('manager'))
    assert '(comb)' in mg[_NAME]


def test_stage_view_renders_failed_launch_rows():
    # A failed reboot/launch is a row with its exception, not a dropped note.
    recs = [
        _rec('interpreter', 39456, largest=37248),
        {'stage': 'app:about:reboot', 'status': 'failed', 'app': 'about',
         'form': 'frozen', 'exception': 'AttributeError',
         'attempt': 'reboot', 't_ms': 0, 'label': 'workload:r'},
        {'stage': 'app:software:reboot', 'status': 'failed', 'app': 'software',
         'form': 'frozen', 'exception': 'MemoryError',
         'attempt': 'reboot', 't_ms': 0, 'label': 'workload:r'},
    ]
    text, _ = profiler.render_stage_view(recs)
    lines = text.splitlines()
    assert all(len(l) <= 80 for l in lines)
    about = next(l for l in lines if l[_NAME].strip().startswith('about'))
    software = next(l for l in lines
                    if l[_NAME].strip().startswith('software'))
    assert '(fail:' in about[_NAME]
    assert '(fail:' in software[_NAME]


# --------------------------------------------------------------------------
# Target-side probes. The 32-bit scripts run under MicroPython (not CPython),
# so CI asserts the probe logic is present by its distinctive identifiers;
# each fails if the probe is removed. The integration test below runs them
# for real when a build exists.
# --------------------------------------------------------------------------
def _target_src(name):
    return (HEAPBENCH / 'target' / name).read_text(encoding='utf-8')


def _bench_src():
    return (HEAPBENCH / 'bench.py').read_text(encoding='utf-8')


def test_lifecycle_probes_callbacks_shared_import_and_origin():
    # The trace logic lives in the frozen lifecycle_lib module; the uploaded
    # trace_lifecycle.py is a thin entry point (test_lifecycle_entry_point_is_thin).
    src = _target_src('lifecycle_lib.py')
    # Callbacks: the manager's _alarms queue is inspected for a bound
    # reference, so a retained callback is a known reference, not a guess.
    assert 'alarms_referencing_inst' in src
    assert '__self__' in src
    # Shared import: two apps sharing a module; disabling one must not break
    # the other (the shared module survives, the second still launches).
    assert 'def shared_import_check' in src
    assert 'shared_survives' in src
    assert 'second_launches' in src
    # Uploaded origin: the class __module__ proves the top-level fallback
    # loaded the .mpy, replacing the old static fallback note.
    assert 'fallback_loaded' in src
    assert 'fallback check: register' not in src


def test_lifecycle_and_bench_run_fresh_process_per_case():
    src = _target_src('lifecycle_lib.py')
    assert '--case' in src and '--overview' in src
    bench = _bench_src()
    assert '--case' in bench and '--overview' in bench
    # Each (app, form) gets its own run, so an uploaded app's first use vs
    # repeated cycles are measured on a clean heap.
    assert 'lifecycle_%s_%s.json' in bench


class _LifecycleHost:
    """Run the real run_cycle under CPython, where refcounts make an
    instance's release observable the moment its last reference goes."""

    def __init__(self, monkeypatch, fail_on=None):
        monkeypatch.syspath_prepend(str(HEAPBENCH / 'target'))
        monkeypatch.setitem(sys.modules, 'micropython',
                            types.ModuleType('micropython'))
        self.lib = importlib.import_module('lifecycle_lib')
        monkeypatch.setattr(self.lib.common, 'free_after_collect', lambda: 1000)
        monkeypatch.setattr(self.lib.common, 'reset_low_water', lambda: None)
        self.launcher_ring, self.quick_ring = [], []
        self.fail_on = fail_on
        self.refs = []
        self.alive_at_disable = []
        self.stages = []
        self.notes = []

    # Manager
    def register(self, spec):
        if not isinstance(spec, str):  # the warm-up's control object
            self.launcher_ring.append(spec)
            return
        if len(self.refs) + 1 == self.fail_on:
            raise MemoryError

        class XApp:
            pass
        app = XApp()
        self.refs.append(weakref.ref(app))
        self.launcher_ring.append(app)

    def switch(self, app):
        pass

    # Tracer
    def checkpoint(self, name, **extra):
        self.stages.append((name, extra['status']))
        if name.endswith(':disable') and 'warmup' not in name:
            self.alive_at_disable.append(self.refs[-1]() is not None)

    def note(self, text, **extra):
        self.notes.append(dict(extra, text=text))

    def run(self):
        self.lib.run_cycle(self, self, object(), {'label': 'x'}, 'uploaded',
                           'apps.x.XApp', 3)
        return self


def test_lifecycle_releases_instance_before_disable_checkpoint(monkeypatch):
    host = _LifecycleHost(monkeypatch).run()
    assert host.alive_at_disable == [False] * 3


def test_lifecycle_release_check_detects_a_held_instance(monkeypatch):
    # Control for the test above: a trace that keeps the instance is caught.
    host = _LifecycleHost(monkeypatch)
    find, held = host.lib._new_instance, []

    def pin(system, cls):
        held.append(find(system, cls))
        return held[-1]
    monkeypatch.setattr(host.lib, '_new_instance', pin)
    assert host.run().alive_at_disable == [True] * 3


def test_lifecycle_failed_cycle_still_reports_the_proxy(monkeypatch):
    host = _LifecycleHost(monkeypatch, fail_on=2).run()
    assert host.stages[-1] == ('lifecycle:x:cycle2:enable', 'failed')
    assert host.notes[-1]['retention_proxy']
    assert host.notes[-1]['cycles_completed'] == 1


@pytest.mark.parametrize('after, tail', [
    (3248, 'after 3 of 3 cycles 3248 B; retained 960 B '
           '(heap did not return; inspect the references above)'),
    (4208, 'after 3 of 3 cycles 4208 B; retained 0 B (nothing retained)'),
    (4408, 'after 3 of 3 cycles 4408 B; retained -200 B '
           '(more free than before)'),
])
def test_retention_proxy_text(monkeypatch, after, tail):
    lib = _LifecycleHost(monkeypatch).lib
    assert lib.proxy_text('terminal', 'frozen', 4208, after, 3, 3) == (
        'retention proxy terminal frozen: free before enable 4208 B, ' + tail)


def test_lifecycle_extra_modules_named_when_requested(monkeypatch):
    # On-demand loading's acceptance needs the residual module cost named:
    # extra_modules (optional per lifecycle.json entry) reports the named
    # dependency modules in sys.modules, present or absent.
    host = _LifecycleHost(monkeypatch)
    monkeypatch.setitem(sys.modules, 'ppg', types.ModuleType('ppg'))
    host.lib.run_cycle(host, host, object(),
                       {'label': 'x', 'extra_modules': ['ppg', 'absent']},
                       'uploaded', 'apps.x.XApp', 1)
    named = [n for n in host.notes if 'extra_modules' in n]
    assert named
    assert named[0]['extra_modules'] == {'ppg': True, 'absent': False}


def test_lifecycle_extra_modules_absent_when_not_named(monkeypatch):
    # Existing traces are unchanged: without extra_modules the findings
    # carry no such key.
    host = _LifecycleHost(monkeypatch).run()
    assert not any('extra_modules' in n for n in host.notes)


def test_loadcost_times_the_first_launch(monkeypatch):
    # First-launch latency for an app the capacity set skips as
    # already-enabled: loadcost times the existing system.switch() call and
    # records it as launch_ms, so an app that imports a dependency at use
    # time moves that cost from delta_register into launch_ms.
    monkeypatch.syspath_prepend(str(HEAPBENCH / 'target'))
    fake_time = types.ModuleType('time')
    now = [0]
    fake_time.ticks_us = lambda: now[0]
    fake_time.ticks_diff = lambda a, b: a - b
    monkeypatch.setitem(sys.modules, 'time', fake_time)
    lib = importlib.reload(importlib.import_module('loadcost'))
    # CPython has no gc.mem_free(); the free bytes are not what this test
    # checks, the switch timing is.
    monkeypatch.setattr(lib, '_free', lambda: 1000)

    class System:
        def __init__(self, fail=False):
            self.launcher_ring = []
            self.fail = fail

        def register(self, spec):
            if self.fail:
                raise MemoryError

            class HeartApp:
                pass
            self.launcher_ring.append(HeartApp())

        def switch(self, app):
            now[0] += 2500

    result = lib._measure(System(), 'apps.user.heart.HeartApp', 'HeartApp')
    (free_before, free_after_register, free_after_launch, inst, exc_name,
     launch_exc, launch_ms) = result
    assert exc_name is None and launch_exc is None
    assert launch_ms == 2  # 2500 us of switch time

    failed = lib._measure(System(fail=True), 'apps.user.heart.HeartApp',
                          'HeartApp')
    assert failed[4] == 'MemoryError' and failed[6] is None

    class SystemEntry:
        """A ring that holds an on-demand entry, not the app itself."""

        def __init__(self):
            self.launcher_ring = []

        def register(self, spec):
            entry = type('OnDemandEntry', (), {})()
            entry.NAME = 'Heart'
            entry.CLASS = 'HeartApp'
            entry.MODULE = spec
            self.launcher_ring.append(entry)

        def switch(self, app):
            now[0] += 2500

    # The member is found by CLASS-or-type name, as every launcher-ring
    # reader identifies it, so an entry is measured like an instance.
    result = lib._measure(SystemEntry(), 'apps.user.heart.HeartApp',
                          'HeartApp')
    (free_before, free_after_register, free_after_launch, inst, exc_name,
     launch_exc, launch_ms) = result
    assert exc_name is None and launch_exc is None
    assert type(inst).__name__ == 'OnDemandEntry'
    assert launch_ms == 2


class _FaceHost:
    """Just enough of the manager and tracer for face_switch()."""

    def __init__(self):
        self.quick_ring = [self.make('WeekClockApp'), self.make('StopwatchApp')]
        self.app = self.quick_ring[0]
        self.rows = []

    @staticmethod
    def make(cls):
        return type(cls, (), {})()

    def register(self, spec, watch_face):
        assert watch_face
        self.quick_ring[0] = self.make(spec.rpartition('.')[2])

    def switch(self, app):
        self.app = app

    def checkpoint(self, name, **extra):
        self.rows.append((name, extra['status'], extra.get('face')))


_FACES = (('apps.user.week_clock', 'WeekClock'), ('apps.user.terminal', 'Terminal'))


def test_face_switch_changes_between_two_faces(monkeypatch):
    lib = _LifecycleHost(monkeypatch).lib
    resets = []
    monkeypatch.setattr(lib.common, 'reset_low_water', lambda: resets.append(1))
    host = _FaceHost()
    lib.face_switch(host, host, 'apps.user.terminal.TerminalApp', _FACES)
    assert host.rows == [
        ('lifecycle:face_switch:to', 'ok', 'TerminalApp'),
        ('lifecycle:face_switch:back', 'ok', 'WeekClockApp')]
    assert len(resets) == 2


@pytest.mark.parametrize('spec', [
    'apps.user.stopwatch.StopwatchApp',     # an app on the quick ring
    'apps.user.week_clock.WeekClockApp',    # the face already showing
])
def test_face_switch_rejects_anything_but_another_face(monkeypatch, spec):
    lib = _LifecycleHost(monkeypatch).lib
    host = _FaceHost()
    lib.face_switch(host, host, spec, _FACES)
    assert host.rows == [('lifecycle:face_switch', 'unavailable', None)]


def test_capacity_order_ignores_app_sizes(monkeypatch, tmp_path):
    monkeypatch.setattr(bench, 'FIXTURE', str(tmp_path))
    apps, fillers = bench.enumerate_candidates(), bench.gen_fillers()
    names = [c['name'] for c in apps + fillers]
    small = bench.gen_pools(apps, fillers, {n: i for i, n in enumerate(names)})
    # Resized, listed the other way round, and with an app nobody has placed.
    new = {'name': 'aaa_new', 'kind': 'app', 'src': 'apps/aaa_new.py'}
    large = bench.gen_pools([new] + apps[::-1], fillers[::-1],
                            {n: -i for i, n in enumerate(names)})
    for before, after in zip(small, large):
        assert [row[0] for row in before] == [row[0] for row in after]
        assert [row[0] for row in before[:2]] == ['terminal', 'game_of_life']
        assert len({row[0] for row in before}) == len(before)
    with pytest.raises(SystemExit, match='terminal'):
        bench.gen_pools([c for c in apps if c['name'] != 'terminal'], fillers, {})


def test_lifecycle_entry_point_is_thin():
    # The uploaded entry point must stay thin: all trace logic lives in the
    # frozen lifecycle_lib module so the probe's own bytecode stays off the
    # heap it measures.  Inlining it back would reintroduce the ~7 KB footprint
    # that fragmented the heap and failed uploaded cycles before the fix.
    entry = _target_src('trace_lifecycle.py')
    assert 'import lifecycle_lib' in entry
    assert 'lifecycle_lib.main()' in entry
    assert 'def run_cycle' not in entry
    assert 'def main' not in entry


def test_workload_entry_point_is_thin():
    # Its bytecode would count against the apps it is trying to fit.
    assert 'workload_lib.main()' in _target_src('workload.py')
    assert 'def ' not in _target_src('workload.py')


class _WorkloadHost:
    """Run the real capacity workload under CPython against a small manager."""

    def __init__(self, monkeypatch, apps, fail_return=None):
        _LifecycleHost(monkeypatch)
        lib = self.lib = importlib.import_module('workload_lib')
        common = importlib.import_module('common')
        for name, value in (('free_after_collect', lambda: 9000),
                            ('report_free_run', lambda: None),
                            ('reset_low_water', lambda: None),
                            ('low_water', lambda: 0),
                            ('now_ms', lambda: 0),
                            ('boot_system', lambda tracer: (None, self, self.quick_ring[0]))):
            monkeypatch.setattr(common, name, value)
        monkeypatch.setattr(lib, 'gc', types.SimpleNamespace(
            collect=lambda: None, mem_free=lambda: 9000))
        self.apps, self.fail_return = apps, fail_return
        self.homes = 0
        self._settings = {}
        self.launcher_ring = []
        self.quick_ring = [type('FirstFace', (), {})()]
        self.first_face = weakref.ref(self.quick_ring[0])
        self.app = None
        self.out = io.StringIO()
        self.tracer = common.Tracer(self.out)

    def register(self, spec):
        cls = spec.rpartition('.')[2]
        self.launcher_ring.append(type(cls, (), {'NAME': cls})())

    def switch(self, app):
        self.app = app
        if app is self.quick_ring[0]:
            self.homes += 1
            if self.homes == self.fail_return:
                raise MemoryError
        elif type(app).__name__ == 'FacesApp':
            self.quick_ring[0] = type('NewFace', (), {})()

    def capacity(self, tmp_path):
        pool = tmp_path / 'pool.tsv'
        pool.write_text(''.join(
            '%s\tapp\tfrozen\t-\tapps.user.%s.%s\n'
            % (a, a, bench._pascal(a)) for a in self.apps))
        self.lib.run_capacity(self.tracer, 'frozen', str(pool))
        return profiler.parse_trace(self.out.getvalue())


@pytest.mark.parametrize('fail_return, stage', [(1, 'cold'), (2, 'warm')])
def test_failed_return_home_is_not_a_launch(monkeypatch, tmp_path,
                                            fail_return, stage):
    host = _WorkloadHost(monkeypatch, ['a', 'b'], fail_return)
    recs = host.capacity(tmp_path)
    assert [r['status'] for r in recs if r.get('attempt') == stage] == [
        'failed']
    assert bench.working_apps(recs) == []
    s = profiler.compute_capacity(recs)['frozen']
    assert (s['enabled'], s['usable'], s['failed']) == (1, 0, 1)
    assert s['first_failure']['label'] == 'a'
    assert s['not_attempted'] == 1
    assert host._settings['apps'] == []


def test_app_that_cannot_be_saved_as_enabled_is_not_usable(
        monkeypatch, tmp_path):
    class Full(list):
        def append(self, spec):
            if 'BApp' in spec:
                raise MemoryError
            super().append(spec)
    host = _WorkloadHost(monkeypatch, ['a', 'b', 'c'])
    host._settings['apps'] = Full()
    target = host.capacity(tmp_path)
    assert host._settings['apps'] == ['apps.user.a.AApp']
    assert [type(app).__name__ for app in host.launcher_ring] == ['AApp']

    # The host must neither restore it nor count it.
    asked = []

    def run_trace(out, script, args, dest, apps):
        asked.append(apps)
        rows = target if args[0] == 'capacity' else [
            _app_rec('Any', 'frozen', step, 'ok', kind=spec.split('.')[-1],
                     spec=spec.rpartition('.')[0])
            for spec in apps for step in ('restored', 'relaunched')]
        return '\n'.join(map(json.dumps, rows))
    monkeypatch.setattr(bench, 'run_trace', run_trace)
    recs = bench.run_capacity('out', 'raw', 'frozen', [
        (a, 'app', 'frozen', None, 'apps.user.%s.%s' % (a, bench._pascal(a)))
        for a in 'abc'], 0)
    assert asked == [[], ['apps.user.a.AApp']]
    s = profiler.compute_capacity(recs)['frozen']
    assert (s['enabled'], s['usable'], s['failed']) == (1, 1, 1)
    assert s['first_failure']['label'] == 'b'


@pytest.mark.parametrize('fail_return, ok', [
    (None, ['restored', 'relaunched']), (1, []), (2, ['restored'])])
def test_failed_return_home_after_a_restart(monkeypatch, fail_return, ok):
    host = _WorkloadHost(monkeypatch, [], fail_return)
    host.register('apps.user.a.AApp')
    host.lib.run_restored(host.tracer, 'frozen', ('restored', 'relaunched'))
    recs = profiler.parse_trace(host.out.getvalue())
    assert [r['attempt'] for r in recs if r['status'] == 'ok'] == ok
    assert sum(r['status'] == 'failed' for r in recs) == (len(ok) < 2)


def test_an_on_demand_entry_is_launched_after_a_restart(monkeypatch):
    """An entry names its class and module itself; its type does not."""
    host = _WorkloadHost(monkeypatch, [])
    host.register('apps.user.a.AApp')
    entry = host.launcher_ring[0]
    entry.NAME, entry.CLASS, entry.MODULE = 'B', 'BApp', 'apps.user.b.BApp'
    host.lib.run_restored(host.tracer, 'frozen', ('restored', 'relaunched'))
    recs = profiler.parse_trace(host.out.getvalue())
    assert [(r['app'], r['kind'], r['spec'], r['status'])
            for r in recs if r.get('attempt')] == [
        ('B', 'BApp', 'apps.user.b', 'ok')] * 2


def test_workload_drops_a_face_that_an_app_replaces(monkeypatch, tmp_path):
    host = _WorkloadHost(monkeypatch, ['faces', 'b'])
    recs = host.capacity(tmp_path)
    assert bench.working_apps(recs) == ['faces', 'b']
    assert host.first_face() is None
    assert host.app is host.quick_ring[0]
    assert type(host.app).__name__ == 'NewFace'


def test_workload_origin_rejects_inherited_module_globals():
    src = _target_src('workload_lib.py')
    # _origin only accepts a method whose globals belong to the class's own
    # module, so an inherited method cannot misreport the origin file.
    assert "glb.get('__name__') != mod_name" in src


def test_settings_workload_visits_every_page_each_cycle(monkeypatch):
    """The settings workload opens, pages through and exits, per cycle."""
    host = _WorkloadHost(monkeypatch, [])
    monkeypatch.setitem(sys.modules, 'wasp',
                        types.SimpleNamespace(
                            EventType=types.SimpleNamespace(UP=2)))
    swipes = []

    class SettingsApp:
        _settings = ['Brightness', 'Notification Level', 'Time']

        def swipe(self, event):
            swipes.append(event)

    host.launcher_ring.append(SettingsApp())
    host.lib.run_settings_visits(host.tracer, 2)
    recs = profiler.parse_trace(host.out.getvalue())
    stages = [r['stage'] for r in recs
              if str(r.get('stage', '')).startswith('settings:')]
    assert stages == ['settings:visit1:before', 'settings:visit1:after',
                      'settings:visit2:before', 'settings:visit2:after']
    # One swipe per page per visit, and each swipe is an UP event.
    assert swipes == [(2, 120, 120)] * 6
    # The free recorded around each visit comes from the GC probe (the host
    # pins it at 9000).
    assert [r['free'] for r in recs
            if str(r.get('stage', '')).startswith('settings:')] == [9000] * 4


def test_settings_workload_needs_settings_in_the_ring(monkeypatch):
    """Without a SettingsApp the workload fails loudly, not silently."""
    host = _WorkloadHost(monkeypatch, [])
    with pytest.raises(RuntimeError, match='SettingsApp'):
        host.lib.run_settings_visits(host.tracer, 1)


def test_settings_visits_summary_reports_each_checkpoint():
    """The summary keeps the before/after free and largest per visit."""
    recs = [
        {'stage': 'settings:visit1:before', 'free': 9000, 'largest': 1024},
        {'stage': 'settings:visit1:after', 'free': 8992, 'largest': 1008},
        {'stage': 'settings:visit2:before', 'free': 8992, 'largest': 1008},
        {'stage': 'settings:visit2:after', 'free': 8992, 'largest': 1008},
    ]
    out = bench._settings_visits(recs)
    assert out == {
        'cycles': 2,
        'free_before_first': 9000,
        'free_after_each': [8992, 8992],
        'largest_after_each': [1008, 1008],
        'retained': 8,
    }


def test_warm_failure_and_failed_restore_are_not_usable():
    recs = [
        _app_rec('a', 'frozen', 'cold', 'ok', launch_ms=5),
        _app_rec('a', 'frozen', 'warm', 'ok', launch_ms=5),
        _app_rec('dup', 'frozen', 'already-enabled', 'already-enabled'),
        _app_rec('b', 'frozen', 'cold', 'ok', launch_ms=5),
        _app_rec('b', 'frozen', 'warm', 'failed', exception='MemoryError'),
    ]
    s = profiler.compute_capacity(recs)['frozen']
    assert (s['enabled'], s['usable'], s['failed']) == (2, 1, 1)
    assert s['first_failure']['label'] == 'b'
    assert bench.working_apps(recs) == ['a']
    s = profiler.compute_capacity(recs + [{
        'stage': 'capacity:restored', 'form': 'frozen', 'usable': 0,
        'missing': ['a']}])['frozen']
    assert (s['usable'], s['not_restored']) == (0, ['a'])


@pytest.mark.parametrize('restored, missing', [
    # Lost at boot, failed to relaunch, or came back as the other form.
    ([], ['a_b']),
    ([('restored', 'ok', 'apps.user.a_b'),
      ('relaunched', 'failed', 'apps.user.a_b')], ['a_b']),
    ([('restored', 'ok', 'a_b'), ('relaunched', 'ok', 'a_b')], ['a_b']),
    ([('restored', 'ok', 'apps.user.a_b'),
      ('relaunched', 'ok', 'apps.user.a_b')], []),
])
def test_capacity_requires_the_set_to_survive_a_restart(
        monkeypatch, restored, missing):
    seen = []

    def run_trace(out, script, args, dest, apps):
        seen.append((args[0], apps))
        rows = [_app_rec('a_b', 'frozen', step, 'ok', launch_ms=5)
                for step in ('cold', 'warm')] + [
                    {'kind': 'note', 'summary': {'enabled': 1}}]
        if args[0] == 'restore':
            rows = [_app_rec('Any', 'frozen', step, status, kind='ABApp',
                             spec=module) for step, status, module in restored]
        return '\n'.join(map(json.dumps, rows))
    monkeypatch.setattr(bench, 'run_trace', run_trace)
    recs = bench.run_capacity(
        'out', 'raw', 'frozen',
        [('a_b', 'app', 'frozen', None, 'apps.user.a_b.ABApp')], 0)
    assert seen == [('capacity', []), ('restore', ['apps.user.a_b.ABApp'])]
    assert recs[-1]['missing'] == missing
    assert recs[-1]['usable'] == 1 - len(missing)


def test_parse_trace_reads_the_allocator_report():
    recs = profiler.parse_trace(
        'mem: total=1, current=1, peak=1\nstack: 5 out of 80000\n'
        'GC: total: 40960, used: 1504, free: 39456, max new split: 0\n'
        ' No. of 1-blocks: 3, 2-blocks: 4, max blk sz: 8, max free sz: 100\n'
        '{"kind": "note"}\n{"stage": "a", "free": 39456}\n'
        '{"stage": "b", "free": 1}\n')
    assert [r.get('largest') for r in recs] == [None, 1600, None]


def test_baseline_preserves_fixture_config_and_pins_tool_version():
    bench = _bench_src()
    # The tracked baseline keeps the saved-face settings + candidate order and
    # pins the exact tool bytes + commit (review: baseline provenance).
    assert "'settings.json'" in bench
    assert "'pool_frozen.tsv'" in bench
    assert "'pool_uploaded.tsv'" in bench
    assert 'fixture-config-sha256' in bench
    assert 'tools_sha256' in bench
    assert 'repo_rev_full' in bench


def test_baseline_heap_size_rev_matches_summary():
    """A baseline's heap-size.txt must record the same revision as
    summary.json's repo_rev_full.  A cached heap-size.txt derived at another
    commit must never be copied into a baseline measured at this one: that left
    the tracked baseline's provenance pointing at a stale revision.  bench's
    derive_heap_size now re-derives when the cached repo_head is not the
    current HEAD; this asserts the tracked baselines are internally
    consistent."""
    baseline_dir = HEAPBENCH / 'baseline'
    baselines = sorted(p for p in baseline_dir.iterdir()
                       if p.is_dir() and (p / 'summary.json').exists()) \
        if baseline_dir.is_dir() else []
    if not baselines:
        pytest.skip('no tracked baseline to check')
    for b in baselines:
        summary = json.loads((b / 'summary.json').read_text())
        rev_full = summary['repo_rev_full']
        hs_path = b / 'heap-size.txt'
        assert hs_path.exists(), '%s: missing heap-size.txt' % b.name
        repo_head = None
        for line in hs_path.read_text().splitlines():
            if line.startswith('repo_head='):
                repo_head = line.split('=', 1)[1].strip()
        assert repo_head, '%s: heap-size.txt has no repo_head=' % b.name
        assert repo_head == rev_full, (
            '%s: heap-size.txt repo_head=%s != summary repo_rev_full=%s '
            '(a stale cached heap-size.txt was copied in)'
            % (b.name, repo_head, rev_full))


def _assert_lifecycle_evidence(records):
    """Three complete cycles whose disable rows show the app was released."""
    rows = {r['stage']: r for r in records
            if str(r.get('stage', '')).startswith('lifecycle:')
            and not r['stage'].startswith('lifecycle:warmup:')}
    for step in ('enable', 'launch', 'exit', 'disable'):
        got = [r for name, r in rows.items() if name.endswith(':' + step)]
        assert [r['status'] for r in got] == ['ok'] * 3, (step, got)
        assert all(r['largest'] for r in got), 'no Largest B for ' + step
    for name, row in rows.items():
        # Every disable gives back at least half its enable, the first frozen
        # one included: register() releases the module from its parent package
        # too, so a switched-off app keeps neither its instance nor its module.
        if name.endswith(':disable'):
            enable = rows[name.replace(':disable', ':enable')]
            assert -row['delta'] >= enable['delta'] / 2, (
                '%s released %d B of the %d B its enable took: something '
                'still holds the instance'
                % (name, -row['delta'], enable['delta']))
    proxy, = [r for r in records if r.get('retention_proxy')]
    assert proxy['cycles_completed'] == 3
    assert 'retained %d B (' % (proxy['free_before'] - proxy['free_after']) \
        in proxy['text']


def test_baseline_measurements_hold_together():
    for base in (HEAPBENCH / 'baseline').iterdir():
        costs = profiler.parse_trace((base / 'load-costs.jsonl').read_text())
        assert {(c['app'], c['form']) for c in costs} == {
            (name, form)
            for name in json.loads((base / 'mpy-sizes.json').read_text())
            if not name.startswith('filler')
            for form in ('frozen', 'uploaded')} | {('control', 'control')}
        assert all(c['status'] == 'ok' and not c['launch_exception']
                   for c in costs)
        summary = json.loads((base / 'summary.json').read_text())
        # Nothing the scripts keep is charged to the app.
        control = summary['load_cost_control']
        assert (control['delta_register'], control['delta_launch']) == (0, 0)
        control = summary['lifecycle_control']
        assert control['cycles_completed'] == 3
        # The trace itself leaves at most one GC block behind.
        assert 0 <= control['free_before'] - control['free_after'] <= 16
        assert summary['capacity_inferred'] == []
        for form, order in (('frozen', bench.capacity_order.FROZEN),
                            ('uploaded', bench.capacity_order.UPLOADED)):
            pool = (base / ('pool_%s.tsv' % form)).read_text().splitlines()[1:]
            assert tuple(row.split('\t')[0] for row in pool) == order
        faces = [r for r in profiler.parse_trace(
            (base / 'raw' / 'lifecycle_overview.json').read_text())
            if 'face_switch' in r.get('stage', '')]
        assert [(r['status'], r['face']) for r in faces] == [
            ('ok', 'TerminalApp'), ('ok', 'WeekClockApp')]
        assert summary['reboot']['failed'] == []
        repeat = summary['repeat_variance']
        assert (repeat['free_min'], repeat['free_max']) == (
            summary['after_startup']['free'],) * 2
        for form, runs in summary['capacity_runs'].items():
            # Startup and the fill repeat exactly; what still launches in the
            # nearly full heap after a restart does not, hence a range.
            assert len(runs['runs']) >= 10
            assert runs['enabled'][0] == runs['enabled'][1]
            assert len({r['first_failure']['label'] for r in runs['runs']}) == 1
            usable = [r['usable'] for r in runs['runs']]
            assert runs['usable'] == [min(usable), max(usable)]
            recs = profiler.parse_trace(
                (base / 'raw' / ('capacity_%s_0.json' % form)).read_text())
            worked = bench.working_apps(recs)
            assert {'terminal', 'game_of_life'} <= set(worked)
            enabled = [r['spec'].rpartition('.')[2] for r in recs
                       if r.get('attempt') == 'cold']
            assert len(enabled) == len(set(enabled))
            assert not {'StopwatchApp', 'HeartApp', 'WeekClockApp'} & set(
                enabled), 'counted an app that startup had already enabled'
        # A run of free GC blocks is a whole number of blocks.
        for trace in (base / 'raw').glob('*.json'):
            for r in profiler.parse_trace(trace.read_text()):
                if r.get('largest') is not None:
                    assert r['largest'] % profiler.GC_BLOCK == 0
                    # A failed restore record carries no free reading of its
                    # own; the allocator report before it still names the
                    # largest run, so compare only when the record has one.
                    if r.get('free') is not None:
                        assert r['largest'] <= r['free']


def test_baseline_lifecycle_cycles_complete_and_release():
    traces = [p for p in (HEAPBENCH / 'baseline').glob('*/raw/lifecycle_*.json')
              if p.stem not in ('lifecycle_overview', 'lifecycle_control')]
    assert traces, 'no tracked lifecycle baseline'
    for path in traces:
        _assert_lifecycle_evidence(profiler.parse_trace(path.read_text()))


# --------------------------------------------------------------------------
# Integration: the real 32-bit binary launches apps under the stand-ins.
# Skipped unless the target build, fixture and docker are all present.
# --------------------------------------------------------------------------
def _current_out_dir():
    cfg = REPO / 'build-heapbench' / 'src' / '.config-hash'
    if cfg.exists():
        h = cfg.read_text().strip()
        if h:
            return REPO / 'build-heapbench' / ('out-' + h)
    outs = sorted((REPO / 'build-heapbench').glob('out-*'))
    return outs[-1] if outs else None


_OUT = _current_out_dir()
_BIN = _OUT / 'micropython' if _OUT else None
_FIXTURE = REPO / 'build-heapbench' / 'fixture'
_INTEGRATION_READY = (
    _BIN is not None and _BIN.exists()
    and _FIXTURE.exists()
    and shutil.which('docker') is not None
)

# CI sets HEAPBENCH_CI=1 after building the target: there the integration
# tests must run, so a missing build fails the run instead of skipping.
_REQUIRE = os.environ.get('HEAPBENCH_CI') == '1'


def _require_integration():
    if _REQUIRE and not _INTEGRATION_READY:
        pytest.fail('HEAPBENCH_CI is set but the 32-bit target build, '
                    'fixture or docker is missing; run '
                    'tools/heapbench/bench.py --build-only first')

# Boot under the stand-ins, then enable + launch the two apps that exercise
# the paths most likely to be stand-in gaps: the Terminal watch face and the
# native (viper) Game of Life, whose board is saved and restored. A failure here is a heap failure, not a missing
# stand-in, which is what lets the capacity numbers be read as heap limits.
_INTEGRATION_PROBE = r'''
import sys
sys.path.insert(0, '.')
import common
common.setup_path()
common.PROBE_LARGEST = False
tr = common.Tracer(stream=sys.stderr)
watch, m, face = common.boot_system(tr)
def enable(spec):
    before = set(id(a) for a in m.launcher_ring)
    before.update(id(a) for a in m.quick_ring)
    m.register(spec)
    new = [a for a in m.launcher_ring if id(a) not in before]
    assert new, 'register did not land ' + spec
    return new[0]

def launch(app, cls):
    # A failed on-demand open returns to the face instead of raising
    m.switch(app)
    assert type(m.app).__name__ == cls, (cls, m.failures)

launch(enable('apps.user.terminal.TerminalApp'), 'TerminalApp')
m.switch(face)

# Life loads on demand: it comes back with the generation it was closed with
life = enable('apps.user.game_of_life.GameOfLifeApp')
assert type(life).__name__ == 'OnDemandEntry'
seed = last = None
for ticks in (0, 3, 2):
    launch(life, 'GameOfLifeApp')
    shown = bytes(m.app._board)
    assert len(shown) == 512 and (last is None or shown == last)
    seed = seed or shown
    for i in range(ticks):
        m.app.tick(1)
    last = bytes(m.app._board)
    assert (last != seed) == (ticks > 0), 'the board did not move on'
    m.switch(face)
assert not m.failures, m.failures
import os
os.remove('state/' + life.MODULE)
sys.stdout.write('INTEGRATION_OK\n')
'''


def _heap_limit():
    hs = REPO / 'build-heapbench' / 'heap-size.txt'
    if hs.exists():
        for line in hs.read_text().splitlines():
            if line.startswith('_heap_size='):
                return int(line.split('=', 1)[1].split()[0])
    return 42528


@pytest.mark.skipif(not _INTEGRATION_READY and not _REQUIRE,
                    reason='heapbench 32-bit target build, fixture or docker '
                           'not present; run tools/heapbench/bench.py first')
def test_integration_32bit_launches_terminal_and_life():
    _require_integration()
    probe = _FIXTURE / 'integration_probe.py'
    probe.write_text(_INTEGRATION_PROBE)
    mount = str(REPO / 'build-heapbench')
    try:
        result = subprocess.run(
            ['docker', 'run', '--rm', '--platform', 'linux/amd64',
             '-v', mount + ':/build',
             '--user', '%d:%d' % (os.getuid(), os.getgid()),
             '-e', 'HOME=/tmp', 'wasp-heapbench-target:latest',
             'bash', '-c',
             'cd /build/fixture && /build/%s/micropython -X heapsize=%d '
             '/build/fixture/integration_probe.py'
             % (_OUT.name, _heap_limit())],
            capture_output=True, text=True, timeout=300)
    finally:
        probe.unlink(missing_ok=True)
    assert result.returncode == 0, result.stderr
    assert 'INTEGRATION_OK' in result.stdout


def _run_lifecycle(source, app, form):
    return _run_probe(source, 'lifecycle.json 3 --case %s %s' % (app, form))


def _run_probe(source, args=''):
    script = _FIXTURE / 'lifecycle_probe.py'
    script.write_text(source)
    try:
        result = subprocess.run(
            ['docker', 'run', '--rm', '--platform', 'linux/amd64',
             '-v', str(REPO / 'build-heapbench') + ':/build',
             '--user', '%d:%d' % (os.getuid(), os.getgid()),
             '-e', 'HOME=/tmp', 'wasp-heapbench-target:latest',
             'bash', '-c',
             'cd /build/fixture && /build/%s/micropython -X heapsize=%d '
             'lifecycle_probe.py %s' % (_OUT.name, _heap_limit(), args)],
            capture_output=True, text=True, timeout=300)
    finally:
        script.unlink(missing_ok=True)
    assert result.returncode == 0, result.stderr
    return profiler.parse_trace(result.stdout)


@pytest.mark.skipif(not _INTEGRATION_READY and not _REQUIRE,
                    reason='heapbench 32-bit target build, fixture or docker '
                           'not present; run tools/heapbench/bench.py first')
@pytest.mark.parametrize('form', ['frozen', 'uploaded'])
@pytest.mark.parametrize('app', ['stopwatch', 'terminal'])
def test_integration_lifecycle_releases_app(app, form):
    _require_integration()
    source = (HEAPBENCH / 'target' / 'trace_lifecycle.py').read_text()
    _assert_lifecycle_evidence(_run_lifecycle(source, app, form))


# Holds every instance the trace finds, as earlier versions did by accident.
_PINNING_TRACE = '''
import lifecycle_lib
find, held = lifecycle_lib._new_instance, []
def pin(system, cls):
    held.append(find(system, cls))
    return held[-1]
lifecycle_lib._new_instance = pin
lifecycle_lib.main()
'''


@pytest.mark.skipif(not _INTEGRATION_READY and not _REQUIRE,
                    reason='heapbench 32-bit target build, fixture or docker '
                           'not present; run tools/heapbench/bench.py first')
@pytest.mark.parametrize('form', ['frozen', 'uploaded'])
def test_integration_release_check_detects_a_pinned_app(form):
    _require_integration()
    # Every cycle still fits with the app pinned, so completing the cycles
    # proves nothing by itself; the release check has to be what fails.
    records = _run_lifecycle(_PINNING_TRACE, 'stopwatch', form)
    with pytest.raises(AssertionError, match='still holds the instance'):
        _assert_lifecycle_evidence(records)


# Fills the heap and frees 16 buffers, first as neighbours and then, after
# refilling it, as every other one.
_FRAGMENT = '''
import gc, sys
import common
tracer = common.Tracer()
full = [None] * 100
def fill():
    gc.collect()
    for i in range(100):
        if full[i] is None:
            try:
                full[i] = bytearray(496)
            except MemoryError:
                break
def free(step):
    i = 20  # no range(): the heap is full
    while i < 20 + 16 * step:
        full[i] = None
        i += step
for name, step in (('adjacent', 1), ('scattered', 2)):
    fill()
    free(step)
    tracer.checkpoint(name)
'''


@pytest.mark.skipif(not _INTEGRATION_READY and not _REQUIRE,
                    reason='heapbench 32-bit target build, fixture or docker '
                           'not present; run tools/heapbench/bench.py first')
def test_integration_largest_run_tells_equal_free_heaps_apart():
    _require_integration()
    adjacent, scattered = _run_probe(_FRAGMENT)
    assert abs(adjacent['free'] - scattered['free']) <= 64
    assert adjacent['largest'] >= 16 * 496
    assert 496 <= scattered['largest'] < 2 * 496


# A watch as trace_target meets it: wasp-os running, no emulator hooks, and no
# way to load the stand-ins.
_ON_WATCH = '''
import sys
import common
common.setup_path()
common.inject_standins()
import watch, wasp
del watch.get_low_water, watch._reset_low_water
common.inject_standins = None
for name in list(sys.modules):
    if name.startswith('standins'):
        del sys.modules[name]
wasp.system.register_defaults()
wasp.system._load_settings()
wasp.system.switch(wasp.system.quick_ring[0])
before = list(wasp.system.launcher_ring)
sys.path.insert(0, '')
import trace_target
trace_target.run('apps.user.terminal.TerminalApp')
assert wasp.system.launcher_ring == before
assert wasp.system.app is wasp.system.quick_ring[0]
assert sys.modules['watch'] is watch
'''


@pytest.mark.skipif(not _INTEGRATION_READY and not _REQUIRE,
                    reason='heapbench 32-bit target build, fixture or docker '
                           'not present; run tools/heapbench/bench.py first')
def test_integration_trace_target_runs_without_standins():
    _require_integration()
    module = _FIXTURE / 'trace_target.py'
    shutil.copy(HEAPBENCH / 'target' / 'trace_target.py', module)
    try:
        records = _run_probe(_ON_WATCH)
    finally:
        module.unlink()
    boot, rows = records[:7], records[7:]
    assert [r['stage'] for r in boot] == list(profiler.BOOT_STAGES)
    assert {r['status'] for r in boot} == {'unavailable'}
    assert [r['stage'].rpartition(':')[2] for r in rows] == (
        ['running'] + ['enable', 'launch', 'exit', 'disable'] * 3)
    for r in rows:
        assert r['status'] == 'ok' and r['free'] and r['largest']
        assert r['low'] is None
