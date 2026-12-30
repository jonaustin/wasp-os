# SPDX-License-Identifier: LGPL-3.0-or-later
"""Host-side renderer for heapbench traces (CPython, stdlib only).

Consumes the JSON-lines traces emitted by the heapbench target scripts
(``trace_boot``, ``trace_lifecycle``, ``workload``) and renders the two
80-column views the issue specifies. It never talks to Docker or the target;
it only reformats records, so it is fully unit-testable on the host.

Two views
---------
1. Stage view -- one row per boot/lifecycle checkpoint and per app attempt::

       Stage / app            Delta B    Free B   Largest B    Low B

   ``Delta B`` is the *signed retained delta* ``free_before - free_after``:
   positive (``+N``) means the stage retained memory (free shrank), negative
   (``-N``) means it released memory. ``Free B`` is ``gc.mem_free()`` after a
   collect, ``Largest B`` the largest contiguous free GC run, ``Low B`` the
   smallest ``gc.mem_free()`` observed inside the stage (display sampling).
   ``n/a`` marks a stage that is unavailable (hardware-only under the
   stand-ins) or absent from an incomplete trace; absent stages are flagged
   with ``!`` and counted, never dropped silently.

2. Capacity view -- one row per candidate set::

       Set        Enabled   Usable   First failure              Launch ms

   Computed here from the per-candidate rows, so a summary record the target
   could not allocate (exhausted heap) is never a lost measurement.

Both views are rendered to exactly ``--width`` columns (default 80).
"""

import argparse
import json
import re
import sys

# Canonical boot boundaries, in order. A trace missing one of these renders an
# n/a row flagged with '!' rather than vanishing.
BOOT_STAGES = (
    'interpreter',
    'drivers',
    'graphics_fonts',
    'manager',
    'registered_defaults',
    'restored_settings',
    'first_face_draw',
)

# Stage-view column widths (sum == 80). Units live in the headers.
NAME_W = 32
DELTA_W = 11
FREE_W = 12
LARGEST_W = 13
LOW_W = 12

# Capacity-view columns: (header, width, align). Widths plus the single-space
# separators sum to 80.
CAPACITY_COLS = (
    ('Set', 11, 'l'),
    ('Enabled', 7, 'r'),
    ('Usable', 6, 'r'),
    ('First failure', 42, 'l'),
    ('Launch ms', 10, 'r'),
)


# micropython.mem_info()'s last line; it counts GC blocks.
_MEM_INFO = re.compile(r'No\. of 1-blocks: .*max free sz: (\d+)$')
GC_BLOCK = 16  # MICROPY_BYTES_PER_GC_BLOCK on a 32-bit target


def parse_trace(text):
    """Parse JSON-lines trace text into a list of record dicts.

    Blank lines are skipped; a malformed line is kept as a ``{'_parse_error':
    ...}`` record so an incomplete or corrupt trace is visible, not silently
    dropped. The allocator reports ``Tracer.checkpoint`` prints ahead of a record
    become that record's ``largest``, in bytes.
    """
    records = []
    largest = None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(('mem: ', 'stack: ', 'GC: ')):
            continue
        report = _MEM_INFO.match(line)
        if report:
            largest = int(report.group(1)) * GC_BLOCK
            continue
        try:
            rec = json.loads(line)
            if rec.get('stage') and largest is not None:
                rec['largest'] = largest
                largest = None
            records.append(rec)
        except ValueError:
            records.append({'_parse_error': line[:120]})
    return records


def _fmt_int(value, width):
    if value is None:
        return 'n/a'.rjust(width)
    return str(int(value)).rjust(width)


def _fmt_delta(value, width):
    """Signed retained delta: +N retained, -N released, n/a unavailable."""
    if value is None:
        return 'n/a'.rjust(width)
    value = int(value)
    if value > 0:
        return ('+{}').format(value).rjust(width)
    return str(value).rjust(width)


def _is_app_row(rec):
    return 'app' in rec and 'attempt' in rec


def _row_name(rec):
    """Compact, distinguishable row label.

    A lifecycle row carries four dimensions (app, form, cycle, phase); the name
    shows app + abbreviated form + phase, with the cycle number appended for
    repeats (``terminal frz enable``, ``terminal upl launch2``). Capacity and
    reboot rows show ``app attempt``. Boot stages use the stage name.
    """
    stage = rec.get('stage', '?')
    if stage.startswith('lifecycle:'):
        parts = stage.split(':')
        if len(parts) >= 2 and parts[1] == 'face_switch':
            if len(parts) >= 3:
                face = rec.get('face', '')
                if face.endswith('App'):
                    face = face[:-3]
                return ('face_switch %s %s' % (parts[2], face)).rstrip()
            return 'face_switch'
        if len(parts) >= 4:
            label, attempt, phase = parts[1], parts[2], parts[3]
            abbr = {'frozen': 'frz', 'uploaded': 'upl'}.get(
                rec.get('form', ''), rec.get('form', '')[:3])
            cyc = '' if attempt == 'first' else attempt[-1]
            return '{} {} {}{}'.format(label, abbr, phase, cyc)
        return stage
    if _is_app_row(rec):
        return '{} {}'.format(rec.get('app', '?'), rec.get('attempt', ''))
    return stage


def render_stage_view(records, order=BOOT_STAGES, width=80, scope_note=None):
    """Render the stage view. Returns (text, missing_stages).

    ``order`` lists the stages to render in canonical order; any not present in
    ``records`` becomes an n/a row flagged with '!'. Records not in ``order``
    (app rows, lifecycle stages) follow, in trace order. Note records are not
    rows; a ``scope_note``, when given, renders as a one-line footnote so the
    view carries the issue's "one short scope note".
    """
    by_stage = {}
    extra = []
    for rec in records:
        if rec.get('kind') == 'note' or '_parse_error' in rec:
            continue
        stage = rec.get('stage')
        if stage is None:
            continue
        if order and stage in order:
            by_stage[stage] = rec
        else:
            extra.append(rec)

    lines = []
    header = ('Stage / app'.ljust(NAME_W)
              + 'Delta B'.rjust(DELTA_W)
              + 'Free B'.rjust(FREE_W)
              + 'Largest B'.rjust(LARGEST_W)
              + 'Low B'.rjust(LOW_W))
    lines.append(header[:width].ljust(width))
    lines.append('-' * min(width, len(header)))

    missing = []
    stages = list(order) if order else [r.get('stage') for r in extra]
    for stage in stages:
        rec = by_stage.get(stage)
        if rec is None:
            missing.append(stage)
            flag = '!'
            name = ('{} {}'.format(stage, flag))[:NAME_W]
            lines.append(name.ljust(NAME_W)
                         + 'n/a'.rjust(DELTA_W)
                         + 'n/a'.rjust(FREE_W)
                         + 'n/a'.rjust(LARGEST_W)
                         + 'n/a'.rjust(LOW_W))
            continue
        lines.append(_stage_line(rec))

    for rec in extra:
        lines.append(_stage_line(rec))

    # One short scope note (the issue requires it): what these numbers are and
    # are not, as a footnote so every row above stays a measurement.
    if scope_note:
        lines.append(('scope: ' + scope_note)[:width])

    return '\n'.join(lines), missing


# Short exception codes for the stage view's fail marker: NAME_W is tight, so
# the full exception name is kept in the raw trace, the summary and the
# capacity view, while the stage row shows a compact code.
_EXC_ABBR = {
    'MemoryError': 'Mem',
    'OSError': 'OS',
    'NotInRing': 'Ring',
    'AttributeError': 'Attr',
    'ImportError': 'Imp',
}


def _abbr_exc(exc):
    if not exc:
        return '?'
    return _EXC_ABBR.get(exc, exc[:4])


def _stage_line(rec):
    status = rec.get('status', 'ok')
    name = _row_name(rec)
    if status == 'unavailable':
        name = name + ' (unavail)'
    elif status == 'failed':
        name = name + ' (fail:{})'.format(_abbr_exc(rec.get('exception', '?')))
    elif status == 'not-attempted':
        name = name + ' (skip)'
    # Honest scope marker: the record's own note labels simulated/combined
    # stages (graphics_fonts carries note='simulated: ...'), so a row is never
    # read as a measured hardware stage it is not.
    note = rec.get('note') or ''
    if 'simulated' in note:
        name = name + ' (sim)'
    elif 'combined' in note:
        name = name + ' (comb)'
    name = name[:NAME_W]
    return (name.ljust(NAME_W)
            + _fmt_delta(rec.get('delta'), DELTA_W)
            + _fmt_int(rec.get('free'), FREE_W)
            + _fmt_int(rec.get('largest'), LARGEST_W)
            + _fmt_int(rec.get('low'), LOW_W))


def compute_capacity(records):
    """Per-set capacity summary computed from the per-candidate rows.

    Returns an ordered dict ``{set: {...}}``. The workload emits, per attempt:

    * ``attempt=register, status=failed`` -- the import/instantiation failed;
    * ``attempt=cold`` (``ok`` or ``failed``) -- present only when register
      succeeded, so a cold row marks the app *enabled*; ``ok`` marks it
      *usable* (it launched once);
    * ``attempt=warm`` -- the relaunch; an app that fails it is not usable;
    * ``status=already-enabled`` -- on before the test, so not counted;
    * ``stage=capacity:restored`` -- how many of the usable apps came back and
      launched twice after a restart, which replaces ``usable``;
    * ``status=not-attempted`` -- the set was already exhausted.

    The first ``MemoryError`` (register or cold) is the set's first failure;
    other exceptions (AttributeError/OSError/...) are stand-in gaps, recorded
    but not counted as the capacity limit. ``not-attempted`` rows after a
    MemoryError show the failure happened inside the pool with candidates left.
    """
    sets = {}
    for rec in records:
        if rec.get('kind') == 'note' or '_parse_error' in rec:
            continue
        form = rec.get('form')
        stage = rec.get('stage', '')
        if not form or not stage.startswith('app:'):
            continue
        s = sets.setdefault(form, {
            'set': form, 'enabled': 0, 'usable': 0, 'failed': 0,
            'not_attempted': 0, 'first_failure': None, 'launch_ms': [],
            'exhausted': False,
        })
        status = rec.get('status')
        attempt = rec.get('attempt')
        if status == 'not-attempted':
            s['not_attempted'] += 1
            continue
        if status == 'already-enabled':
            continue
        if attempt == 'register':
            # A failed register row: the app never entered a ring.
            s['failed'] += 1
            _note_failure(s, rec)
            continue
        if attempt == 'cold':
            # A cold row exists => register succeeded => enabled.
            s['enabled'] += 1
            if status == 'ok':
                s['usable'] += 1
                ms = rec.get('launch_ms')
                if ms is not None:
                    s['launch_ms'].append(int(ms))
            else:
                s['failed'] += 1
                _note_failure(s, rec)
            continue
        if attempt == 'warm' and status != 'ok':
            s['usable'] -= 1
            s['failed'] += 1
            _note_failure(s, rec)

    # Limit record (the workload's recording reserve): authoritative when a
    # per-candidate failure row could not be written under heap pressure. It
    # carries the true first failure the workload tracked in memory, the
    # authoritative enabled/usable counts, and how many candidates were left
    # when the reserve stopped the run -- so the capacity limit survives even
    # if the rows near it were lost to a fragmented heap.
    for rec in records:
        if rec.get('stage') != 'capacity:limit' or rec.get('kind') == 'note':
            continue
        form = rec.get('form')
        if not form:
            continue
        s = sets.setdefault(form, {
            'set': form, 'enabled': 0, 'usable': 0, 'failed': 0,
            'not_attempted': 0, 'first_failure': None, 'launch_ms': [],
            'exhausted': False,
        })
        s['exhausted'] = True
        s['limit'] = {
            'first_failure': rec.get('first_failure'),
            'exception': rec.get('exception'),
            'reserve_at': rec.get('reserve_at'),
        }
        rem = rec.get('remaining')
        if rem is not None:
            s['not_attempted'] = max(s['not_attempted'], int(rem))
        # The in-memory first failure is authoritative even if no per-candidate
        # failure row made it to the trace.
        ff_label = rec.get('first_failure')
        if ff_label and s['first_failure'] is None:
            s['first_failure'] = {
                'label': ff_label,
                'exception': rec.get('exception') or 'MemoryError',
                'stage': rec.get('first_failure_stage'),
            }
        # Prefer the workload's authoritative counts: success rows near the
        # limit can be lost to heap pressure, so the trace may undercount what
        # the workload actually enabled and launched.
        if rec.get('enabled') is not None:
            s['enabled'] = int(rec['enabled'])
        if rec.get('usable') is not None:
            s['usable'] = int(rec['usable'])

    for rec in records:
        if rec.get('stage') == 'capacity:restored' and rec['form'] in sets:
            sets[rec['form']]['usable'] = rec['usable']
            sets[rec['form']]['not_restored'] = rec['missing']

    for s in sets.values():
        ms = sorted(s.pop('launch_ms'))
        s['launch_ms'] = ({
            'n': len(ms), 'min': ms[0], 'median': ms[len(ms) // 2],
            'max': ms[-1],
        } if ms else None)
    return sets


def _note_failure(s, rec):
    """Record a failed candidate against the set, tracking the first limit."""
    exc = rec.get('exception')
    if exc == 'MemoryError' and s['first_failure'] is None:
        s['first_failure'] = {
            'label': rec.get('app'), 'exception': exc,
            'stage': rec.get('attempt'),
        }
        s['exhausted'] = True


def render_capacity_view(records, width=80, ranges=None):
    """Render the capacity view. Returns (text, sets).

    Columns are joined with a single space so adjacent counts never run
    together; widths plus separators sum to ``width`` (80). ``ranges`` maps a
    set to its (enabled, usable, launch ms) text over several runs.
    """
    sets = compute_capacity(records)

    def fmt(cells):
        out = []
        for (_, w, align), val in zip(CAPACITY_COLS, cells):
            s = str(val)
            out.append(s.ljust(w) if align == 'l' else s.rjust(w))
        line = ' '.join(out)
        return line[:width].ljust(width)

    total_w = (sum(w for _, w, _ in CAPACITY_COLS)
               + len(CAPACITY_COLS) - 1)
    lines = [fmt([hdr for hdr, _, _ in CAPACITY_COLS])]
    lines.append('-' * min(width, total_w))
    if not sets:
        lines.append('(no capacity rows in trace)'[:width].ljust(width))
        return '\n'.join(lines), sets

    # Frozen set first, then uploaded, then any others (stable).
    def sort_key(item):
        order = {'frozen': 0, 'uploaded': 1}
        return (order.get(item[0], 2), item[0])
    fail_w = dict((h, w) for h, w, _ in CAPACITY_COLS)['First failure']
    for form, s in sorted(sets.items(), key=sort_key):
        fail = s['first_failure']
        if fail is None:
            lim = s.get('limit')
            if lim and lim.get('reserve_at'):
                # Heap got tight without a candidate failing: the reserve
                # stopped the run at this candidate. Not an OOM, but the limit.
                fail_text = 'reserve@{} ({})'.format(
                    lim['reserve_at'], lim.get('exception') or 'HeapReserve')
            else:
                fail_text = 'none'
        else:
            fail_text = '{} ({})'.format(fail['label'], fail['exception'])
            if s['not_attempted']:
                fail_text += ' [{} left]'.format(s['not_attempted'])
        fail_text = fail_text[:fail_w]
        ms = s['launch_ms']
        enabled, usable, ms_text = (ranges or {}).get(form) or (
            s['enabled'], s['usable'], ms['median'] if ms else 'n/a')
        lines.append(fmt([s['set'], enabled, usable,
                          fail_text, ms_text]))
    return '\n'.join(lines), sets


def probe_overhead(control, instrumented):
    """Bound the instrumentation cost from a control vs instrumented trace.

    ``control`` and ``instrumented`` are parsed record lists from the same run
    with the allocator report disabled vs enabled. Returns the wall-time
    difference (ms) over the shared checkpoints and the free-byte difference,
    both reported so a difference below measurement noise is not claimed.
    """
    def wall_by_stage(records):
        out = {}
        prev = None
        for rec in records:
            if rec.get('kind') == 'note' or 't_ms' not in rec:
                continue
            stage = rec.get('stage')
            if stage is None:
                continue
            if prev is not None:
                out[stage] = rec['t_ms'] - prev
            prev = rec['t_ms']
        return out

    cw = wall_by_stage(control)
    iw = wall_by_stage(instrumented)
    shared = [s for s in cw if s in iw]
    wall_delta = sum(iw[s] - cw[s] for s in shared)

    def free_by_stage(records):
        return {r.get('stage'): r.get('free') for r in records
                if r.get('stage') and r.get('free') is not None}

    cf = free_by_stage(control)
    inf = free_by_stage(instrumented)
    free_delta = sum(inf[s] - cf[s] for s in cf if s in inf)
    return {
        'stages_compared': len(shared),
        'wall_ms_instrumented_minus_control': wall_delta,
        'free_bytes_instrumented_minus_control': free_delta,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description='Render heapbench traces.')
    ap.add_argument('trace', help='stage/lifecycle trace (JSON lines)')
    ap.add_argument('--capacity', help='capacity workload trace (JSON lines)')
    ap.add_argument('--width', type=int, default=80)
    ap.add_argument('--no-stage', action='store_true')
    ap.add_argument('--no-capacity', action='store_true')
    args = ap.parse_args(argv)

    with open(args.trace) as fh:
        stage_records = parse_trace(fh.read())

    if not args.no_stage:
        text, missing = render_stage_view(
            stage_records, width=args.width)
        print(text)
        if missing:
            print()
            print('! {} stage(s) absent from trace (incomplete): {}'.format(
                len(missing), ', '.join(missing)))
        print()

    cap_file = args.capacity or args.trace
    with open(cap_file) as fh:
        cap_records = parse_trace(fh.read())
    if not args.no_capacity:
        text, _sets = render_capacity_view(cap_records, width=args.width)
        print(text)

    return 0


if __name__ == '__main__':
    sys.exit(main())
