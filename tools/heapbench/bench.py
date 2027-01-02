#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-3.0-or-later
"""heapbench host driver: reproduce the labelled 32-bit MicroPython baseline.

Orchestrates the whole measurement on the host (CPython, stdlib only):

1. derive the PineTime heap limit from the checked-in linker scripts;
2. generate a deterministic fixture (the real ``configure_wasp_apps.py`` plus
   every candidate app frozen as ``apps.user.*`` and uploaded as ``.mpy``, plus
   generated filler apps);
3. build the 32-bit target image (``build_target.sh``, cached by config hash);
4. run the boot, lifecycle, capacity, reboot, settings-visits, installed-
   control and probe overhead workloads in the target (each a fresh process
   == a reboot), with N repeats for variance;
5. render the 80-column views (report-memory.txt is the headline) and write raw + sanitized evidence and a
   provenance record.

Nothing here is referenced by a normal wasp-os build, the simulator, or any
freeze manifest (see ``tools/test_heapbench.py`` for the isolation check).
Requires Docker (linux/amd64) and the micropython submodule; see
``docs/install.rst`` for requirements and limits.

Usage::

    tools/heapbench/bench.py [--repeats N] [--out DIR] [--keep] [--no-build]
"""

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
BUILD = os.path.join(REPO, 'build-heapbench')
FIXTURE = os.path.join(BUILD, 'fixture')
IMAGE = 'wasp-heapbench-target:latest'
TARGET_SCRIPTS = os.path.join(HERE, 'target')

# Deterministic filler apps: enough that a set reaches its first failure with
# candidates remaining, each of a recorded byte size so a later gain can be
# resolved. Padding varies the retained heap cost deterministically.
FILLER_COUNT = 12
FILLER_PAD_BASE = 96
FILLER_PAD_STEP = 96


# The count depends on which apps are tried and in what order.
CAPACITY_NOTE = ('Fixed test set: compare runs only, not a limit for a watch. '
                 'Usable: also\nrelaunched, and again after a restart. '
                 'Ranges cover every repeat.')


sys.path.insert(0, HERE)
import capacity_order  # noqa: E402
import profiler  # noqa: E402


def _uid_gid():
    return '%d:%d' % (os.getuid(), os.getgid())


def _docker(args, check=True, **kw):
    """Run a linux/amd64 container; raise with stderr on failure if check."""
    cmd = ['docker', 'run', '--rm', '--platform', 'linux/amd64',
           '-v', '%s:/build' % BUILD,
           '--user', _uid_gid(), '-e', 'HOME=/tmp', '-e', 'TMPDIR=/tmp']
    cmd += args
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          text=True, **kw)
    if check and proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        raise SystemExit('docker command failed (%d): %s'
                         % (proc.returncode, ' '.join(args)))
    return proc


def _run_target(out_dir, script, args, apps=None):
    """Run one heapbench target script in the 32-bit image; return the proc.

    Each call is a fresh process, so a run starts from an empty heap -- the
    emulator's model of a reboot with the same fixture flash. ``check=False``:
    the caller decides whether a non-zero exit is fatal (a workload may exit
    non-zero after writing a partial trace under heap pressure).
    """
    # Apps save settings as they run (Settings does on every exit), which would
    # carry into the next run.
    # ``apps`` replaces the enabled apps.
    settings = dict(SETTINGS) if apps is None else dict(SETTINGS, apps=apps)
    _write_json(os.path.join(FIXTURE, 'settings.json'), settings)
    argv = ' '.join(_shell_quote(a) for a in args)
    inner = ('cd /build/fixture && /build/%s/micropython -X heapsize=%s %s %s'
             % (out_dir, _heap_size(), script, argv))
    return _docker([IMAGE, 'bash', '-c', inner], check=False)


def _shell_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


# --------------------------------------------------------------------------
# 1. Heap limit
# --------------------------------------------------------------------------
def _cached_heap_rev(path):
    """The repo_head= line of a heap-size.txt, or None if absent/unreadable."""
    try:
        with open(path) as fh:
            for line in fh:
                if line.startswith('repo_head='):
                    return line.split('=', 1)[1].strip()
    except OSError:
        pass
    return None


def derive_heap_size():
    """Return the PineTime heap size in bytes, deriving it if needed.

    ``derive_heap_size.sh`` writes ``build-heapbench/heap-size.txt`` from the
    checked-in linker scripts (no Arm toolchain needed). The file records the
    repo revision it was derived at, so re-derive when that is not the current
    HEAD: a cache generated at another commit must never be copied into a
    baseline measured at this one (the baseline's heap-size.txt repo_head has
    to agree with summary.json's repo_rev_full). Delete the file to force a
    re-derivation after board-config changes.
    """
    out = os.path.join(BUILD, 'heap-size.txt')
    head = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=REPO,
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    if not os.path.exists(out) or _cached_heap_rev(out) != head:
        subprocess.run(['bash', os.path.join(HERE, 'derive_heap_size.sh')],
                       check=True)
    size = None
    for line in open(out):
        if line.startswith('heap_size_bytes='):
            size = int(line.split('=', 1)[1].strip())
    if size is None:
        raise SystemExit('derive_heap_size.sh produced no heap_size_bytes')
    return size


_HEAP_SIZE = None


def _heap_size():
    global _HEAP_SIZE
    if _HEAP_SIZE is None:
        _HEAP_SIZE = derive_heap_size()
    return _HEAP_SIZE


# --------------------------------------------------------------------------
# 2. Fixture
# --------------------------------------------------------------------------
def _pascal(stem):
    return ''.join(w[:1].upper() + w[1:] for w in stem.split('_')) + 'App'


def enumerate_candidates():
    """Every app/face in apps/ and watch_faces/, deterministically ordered.

    Returns a list of dicts: name (file stem), kind ('app'/'face'), and the
    source path relative to the repo. wasp.toml references a subset; the union
    is the candidate pool, each available frozen and uploaded.
    """
    cands = []
    seen = set()
    for sub, kind in (('apps', 'app'), ('watch_faces', 'face')):
        d = os.path.join(REPO, sub)
        for name in sorted(os.listdir(d)):
            if not name.endswith('.py') or name == '__init__.py':
                continue
            stem = name[:-3]
            if stem in seen:
                continue
            seen.add(stem)
            cands.append({'name': stem, 'kind': kind,
                          'src': '%s/%s' % (sub, name)})
    return cands


def gen_fillers():
    """Deterministic generated filler apps (labelled fixtures, not real apps).

    Returns a list of dicts: name, kind='filler', src (fixture-relative), and
    pad_bytes. Each is a minimal valid app whose retained heap cost scales with
    a recorded padding string, so the capacity limit can be resolved to a byte
    size and a later gain detected.
    """
    fillers = []
    for i in range(FILLER_COUNT):
        pad = FILLER_PAD_BASE + i * FILLER_PAD_STEP
        name = 'filler%02d' % i
        f = {'name': name, 'kind': 'filler', 'pad_bytes': pad}
        fillers.append(f)
    return fillers


def _filler_source(filler):
    pad = 'x' * filler['pad_bytes']
    return (
        '# SPDX-License-Identifier: LGPL-3.0-or-later\n'
        '# Generated heapbench filler app (deterministic fixture; not a real\n'
        '# app). Padding below is a recorded-size retained constant.\n'
        'import wasp\n'
        '\n'
        '\n'
        'class %s():\n'
        "    NAME = '%s'\n"
        "    _PAD = '%s'\n"
        '\n'
        '    def foreground(self):\n'
        '        pass\n'
        '\n'
        '    def background(self):\n'
        '        pass\n'
    ) % (_pascal(filler['name']), filler['name'].capitalize(), pad)


def gen_fixture(candidates, fillers):
    """(Re)create the fixture root from the repo + generated fillers."""
    if os.path.exists(FIXTURE):
        shutil.rmtree(FIXTURE)
    os.makedirs(FIXTURE)
    shutil.copy(os.path.join(REPO, 'wasp', 'boards', 'simulator', 'wasp.toml'),
                FIXTURE)
    for sub in ('apps', 'watch_faces'):
        shutil.copytree(os.path.join(REPO, sub), os.path.join(FIXTURE, sub))
    os.makedirs(os.path.join(FIXTURE, 'wasp', 'apps', 'user'))
    os.makedirs(os.path.join(FIXTURE, 'wasp', 'boards'))

    # Generated filler sources live in fixture/fillers/ (not on sys.path);
    # they are copied into wasp/apps/user/ to be frozen and compiled to .mpy.
    os.makedirs(os.path.join(FIXTURE, 'fillers'))
    for f in fillers:
        with open(os.path.join(FIXTURE, 'fillers', f['name'] + '.py'), 'w') as fh:
            fh.write(_filler_source(f))

    # The real generator, run with cwd = fixture root so its outputs (wasp/
    # appregistry.py, wasp/apps/user/, wasp/boards/manifest_user_apps.py) land
    # in the fixture, never in the repo tree.
    subprocess.run([sys.executable, os.path.join(REPO, 'tools',
                                                  'configure_wasp_apps.py'),
                    'wasp.toml'], cwd=FIXTURE, check=True)

    # The Haiku app will not load without its poems.
    with open(os.path.join(FIXTURE, 'haiku.txt'), 'w') as fh:
        fh.write('first line\nsecond line\nthird line\n\n')

    # version.py (the Makefile writes it; the About app reads it).
    rev = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=REPO,
                         capture_output=True, text=True).stdout.strip()
    with open(os.path.join(FIXTURE, 'wasp', 'version.py'), 'w') as fh:
        fh.write("VERSION = 'heapbench-%s'\n" % rev)

    # Freeze every candidate (not just the wasp.toml subset) as apps.user.*:
    # copy each source into wasp/apps/user/ so build_target.sh freezes it.
    user_dir = os.path.join(FIXTURE, 'wasp', 'apps', 'user')
    for c in candidates:
        dst = os.path.join(user_dir, c['name'] + '.py')
        if not os.path.exists(dst):
            shutil.copy(os.path.join(FIXTURE, c['src']), dst)
    for f in fillers:
        shutil.copy(os.path.join(FIXTURE, 'fillers', f['name'] + '.py'),
                    os.path.join(user_dir, f['name'] + '.py'))
    # The uploaded trace scripts run from the fixture cwd (micropython opens
    # them relative to cwd, like a user's app dir). The frozen modules
    # (common, standins) live in the image and are not copied here.
    for script in ('trace_boot.py', 'trace_lifecycle.py', 'workload.py',
                   'loadcost.py'):
        shutil.copy(os.path.join(TARGET_SCRIPTS, script), FIXTURE)
    return sorted(os.listdir(user_dir))


# --------------------------------------------------------------------------
# 3. Build
# --------------------------------------------------------------------------
def build_target(config):
    """Build (or reuse) the target image for this fixture; return out dir."""
    subprocess.run(['bash', os.path.join(HERE, 'build_target.sh'),
                    '--fixture', FIXTURE, '--config', config,
                    '--repo', REPO], check=True)
    with open(os.path.join(BUILD, 'src', '.config-hash')) as fh:
        h = fh.read().strip()
    out = 'out-' + h
    if not os.path.exists(os.path.join(BUILD, out, 'micropython')):
        raise SystemExit('build_target.sh produced no binary at ' + out)
    return out


# --------------------------------------------------------------------------
# 4. Uploaded .mpy
# --------------------------------------------------------------------------
def compile_mpy(out_dir, candidates, fillers):
    """Compile every candidate + filler to apps/<name>.mpy with -march=x86.

    Mirrors the watch's freeze flag (wasp/boards/nrf52832/common.mk:27 uses
    -march=armv7m for frozen code); uploaded .mpy use the same arch so native
    code (Game of Life) loads. The fixture flash apps/ then holds only .mpy,
    as on a real watch (a .py beside a .mpy would shadow it on import).
    """
    # mpy-cross takes: mpy-cross [flags] -o out in
    script = ['cd /build/fixture',
              'MC=/build/%s/mpy-cross' % out_dir]
    for c in candidates:
        script.append('$MC -march=x86 -o apps/%s.mpy %s' % (c['name'], c['src']))
    for f in fillers:
        script.append('$MC -march=x86 -o apps/%s.mpy fillers/%s.py'
                      % (f['name'], f['name']))
    # Remove the source .py from the flash apps/ so the .mpy is what imports.
    script.append('rm -f apps/*.py')
    _docker([IMAGE, 'bash', '-c', ' &&\n'.join(script)])
    sizes = {}
    appdir = os.path.join(FIXTURE, 'apps')
    for name in os.listdir(appdir):
        if name.endswith('.mpy'):
            sizes[name[:-4]] = os.stat(os.path.join(appdir, name)).st_size
    return sizes


# --------------------------------------------------------------------------
# 5. Pools / configs
# --------------------------------------------------------------------------
def gen_pools(candidates, fillers, mpy_sizes):
    """Write the frozen and uploaded capacity pools (deterministic order).

    The pools are tab-separated lines (``label kind set mpy_bytes spec``), not
    JSON: the target workload streams them one line at a time so the pool never
    occupies the heap it is measuring. A JSON pool of 49 entries puts ~13 KB of
    dicts on a 42 KB heap before the first app is even registered -- the
    measurement tool would eat the headroom it is meant to measure.

    The order comes from ``capacity_order.py`` and does not depend on the size
    of any app, so runs of different versions stay comparable.
    """
    kinds = {c['name']: c['kind'] for c in candidates + fillers}

    def spec_for(form, name):
        pkg = 'apps.user.' if form == 'frozen' else 'apps.'
        return '%s%s.%s' % (pkg, name, _pascal(name))

    def row(name, kind, form):
        mpy = mpy_sizes.get(name) if form == 'uploaded' else None
        return (name, kind, form, mpy, spec_for(form, name))

    def pool(form, order):
        gone = [name for name in order if name not in kinds]
        if gone:
            raise SystemExit('capacity_order.py lists apps that do not exist: '
                             + ', '.join(gone))
        return [row(name, kinds[name], form) for name in order]

    frozen = pool('frozen', capacity_order.FROZEN)
    uploaded = pool('uploaded', capacity_order.UPLOADED)
    _write_pool(os.path.join(FIXTURE, 'pool_frozen.tsv'), frozen)
    _write_pool(os.path.join(FIXTURE, 'pool_uploaded.tsv'), uploaded)
    # A small pool for the repeat/overhead runs (fast, deterministic).
    _write_pool(os.path.join(FIXTURE, 'pool_small.tsv'), frozen[:6])
    return frozen, uploaded


def _write_pool(path, entries):
    with open(path, 'w') as fh:
        fh.write('# label\tkind\tset\tmpy_bytes\tspec\n')
        for label, kind, form, mpy, spec in entries:
            fh.write('%s\t%s\t%s\t%s\t%s\n'
                     % (label, kind, form,
                        '-' if mpy is None else mpy, spec))


def gen_lifecycle(candidates):
    """Pick two real apps (one face, one app) for the lifecycle trace."""
    face = next((c for c in candidates if c['kind'] == 'face'
                 and c['name'] == 'terminal'), candidates[0])
    app = next((c for c in candidates if c['kind'] == 'app'
                and c['name'] == 'stopwatch'), candidates[-1])
    entries = []
    for c in (face, app):
        entries.append({
            'label': c['name'],
            'frozen': 'apps.user.%s.%s' % (c['name'], _pascal(c['name'])),
            'uploaded': 'apps.%s.%s' % (c['name'], _pascal(c['name'])),
        })
    entries.append({'label': 'control', 'control': 'apps.control._Control'})
    _write_json(os.path.join(FIXTURE, 'lifecycle.json'), entries)
    return entries


SETTINGS = {}


def gen_settings(candidates):
    """The saved configuration: the default face and one enabled app.

    Stopwatch and Heart are on the quick ring already; naming them here would
    load each a second time.
    """
    names = [c['name'] for c in candidates if c['name'] == 'calculator']
    settings = {
        'face': 'apps.user.week_clock.WeekClockApp',
        'apps': ['apps.user.%s.%s' % (n, _pascal(n)) for n in names],
        'brightness': 5, 'notify_level': 2, 'units': 'metric',
        'bluetooth': True,
    }
    return settings


def _write_json(path, obj):
    with open(path, 'w') as fh:
        json.dump(obj, fh, indent=2)
        fh.write('\n')


# --------------------------------------------------------------------------
# 6. Run + render
# --------------------------------------------------------------------------
def run_trace(out_dir, script, args, dest, apps=None):
    proc = _run_target(out_dir, script, args, apps=apps)
    with open(dest, 'w') as fh:
        fh.write(proc.stdout)
    if proc.returncode != 0:
        sys.stderr.write('warning: %s exited %d; partial trace in %s\n'
                         % (script, proc.returncode, dest))
        if proc.stderr:
            sys.stderr.write(proc.stderr)
    return proc.stdout


def main(argv=None):
    ap = argparse.ArgumentParser(description='Reproduce the heapbench baseline.')
    ap.add_argument('--repeats', type=int, default=10,
                    help='repeat runs for variance (default 10)')
    ap.add_argument('--config', default='baseline',
                    help='build config label (folded into the cache key)')
    ap.add_argument('--out', default=None,
                    help='baseline output dir (default tools/heapbench/baseline/<rev>)')
    ap.add_argument('--no-build', action='store_true',
                    help='reuse an existing target build; do not rebuild')
    ap.add_argument('--keep', action='store_true',
                    help='keep the fixture/build intermediates')
    ap.add_argument('--build-only', action='store_true',
                    help='prepare the fixture, target and .mpy files without '
                         'measuring; writes nothing to the baseline directory '
                         '(what CI builds before the integration tests)')
    args = ap.parse_args(argv)

    rev = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=REPO,
                         capture_output=True, text=True).stdout.strip()
    out_dir = args.out or os.path.join(HERE, 'baseline', rev)
    if not args.build_only:
        os.makedirs(out_dir, exist_ok=True)

    print('== heapbench baseline ==', file=sys.stderr)
    heap = _heap_size()
    print('heap limit: %d bytes' % heap, file=sys.stderr)

    candidates = enumerate_candidates()
    fillers = gen_fillers()
    print('candidates: %d real + %d filler' % (len(candidates), len(fillers)),
          file=sys.stderr)

    print('-- fixture --', file=sys.stderr)
    user_apps = gen_fixture(candidates, fillers)
    print('frozen user apps: %d' % len(user_apps), file=sys.stderr)

    print('-- build --', file=sys.stderr)
    if args.no_build:
        with open(os.path.join(BUILD, 'src', '.config-hash')) as fh:
            out = 'out-' + fh.read().strip()
    else:
        out = build_target(args.config)
    print('target: %s' % out, file=sys.stderr)

    print('-- upload .mpy --', file=sys.stderr)
    mpy_sizes = compile_mpy(out, candidates, fillers)
    print('compiled %d .mpy' % len(mpy_sizes), file=sys.stderr)

    frozen, uploaded = gen_pools(candidates, fillers, mpy_sizes)
    lifecycle_entries = gen_lifecycle(candidates)
    SETTINGS.update(gen_settings(candidates))

    if args.build_only:
        # Everything the integration tests consume is in place: the fixture
        # (lifecycle.json, pools, settings.json), the compiled .mpy files and
        # the target build. The baseline directory is untouched: a full run
        # writes its evidence there, and an empty entry would break the
        # baseline checks in tools/test_heapbench.py.
        _write_json(os.path.join(FIXTURE, 'settings.json'), SETTINGS)
        print('build-only: fixture and target ready (%s)' % out,
              file=sys.stderr)
        return 0

    raw = os.path.join(out_dir, 'raw')
    os.makedirs(raw, exist_ok=True)

    print('-- traces --', file=sys.stderr)
    run_trace(out, 'trace_boot.py', [], os.path.join(raw, 'boot.json'))
    # Lifecycle: one fresh process per (app, form) so an uploaded app's
    # first use and repeated cycles are measured on a clean heap -- the old
    # all-in-one run exhausted the heap and MemoryError'd the later enables
    # -- plus one overview process for face-switch and shared-import check.
    run_trace(out, 'trace_lifecycle.py',
              ['lifecycle.json', '3', '--overview'],
              os.path.join(raw, 'lifecycle_overview.json'))
    # What the lifecycle trace itself appears to retain.
    run_trace(out, 'trace_lifecycle.py',
              ['lifecycle.json', '3', '--case', 'control', 'control'],
              os.path.join(raw, 'lifecycle_control.json'))
    for entry in lifecycle_entries:
        for form in ('frozen', 'uploaded'):
            if not entry.get(form):
                continue
            run_trace(out, 'trace_lifecycle.py',
                      ['lifecycle.json', '3', '--case', entry['label'], form],
                      os.path.join(raw, 'lifecycle_%s_%s.json'
                                   % (entry['label'], form)))
    pools = {'frozen': frozen, 'uploaded': uploaded}
    capacity = {form: [run_capacity(out, raw, form, pool, i)
                       for i in range(args.repeats)]
                for form, pool in pools.items()}
    run_trace(out, 'workload.py', ['reboot'],
              os.path.join(raw, 'reboot.json'))
    run_trace(out, 'workload.py', ['settings', '5'],
              os.path.join(raw, 'settings_visits.json'))
    run_trace(out, 'workload.py', ['installed'],
              os.path.join(raw, 'installed_with_uploads.json'))
    flash, aside = os.path.join(FIXTURE, 'apps'), os.path.join(FIXTURE, 'aside')
    os.rename(flash, aside)
    try:
        os.mkdir(flash)
        run_trace(out, 'workload.py', ['installed'],
                  os.path.join(raw, 'installed_without_uploads.json'))
        os.rmdir(flash)
    finally:
        os.rename(aside, flash)

    # What each real app costs, each app/form in a fresh process. Only the
    # result row is kept: the boot rows before it repeat boot.json.
    # The control is the script measuring an object that already exists.
    loadcost_recs = []
    cases = [('control', 'control')] + [
        (name, form) for name in sorted(c['name'] for c in candidates)
        for form in ('frozen', 'uploaded')]
    for name, form in cases:
        pkg = 'apps.user.' if form == 'frozen' else 'apps.'
        spec = '%s%s.%s' % (pkg, name, _pascal(name))
        mpy = mpy_sizes.get(name) if form == 'uploaded' else None
        proc = _run_target(out, 'loadcost.py',
                           [name, form, spec,
                            '-' if mpy is None else str(mpy)])
        rows = [json.loads(line) for line in proc.stdout.splitlines()
                if line.startswith('{"') and '"loadcost:%s"' % form in line]
        rows = [r for r in rows if r.get('app') == name]
        loadcost_recs.append(rows[-1] if rows else {
            'stage': 'loadcost:' + form, 'status': 'failed', 'app': name,
            'form': form, 'exception': 'NoResult'})

    # Probe-overhead control: same small pool, no allocator report.
    run_trace(out, 'workload.py', ['capacity', 'frozen', 'pool_small.tsv'],
              os.path.join(raw, 'overhead_instrumented.json'))
    run_trace(out, 'workload.py',
              ['capacity', 'frozen', 'pool_small.tsv', '--no-largest'],
              os.path.join(raw, 'overhead_control.json'))

    # Repeats for variance (boot trace is cheap and deterministic).
    repeats = []
    for i in range(args.repeats):
        text = run_trace(out, 'trace_boot.py', [],
                         os.path.join(raw, 'boot_repeat_%d.json' % i))
        repeats.append(text)

    print('-- render --', file=sys.stderr)
    _render(out_dir, raw, out, heap, rev, candidates, fillers, mpy_sizes,
            repeats, args.repeats, capacity, loadcost_recs)

    if not args.keep:
        # The fixture and build intermediates are reproducible; keep them only
        # if asked. The tracked baseline under out_dir is self-contained.
        pass
    print('baseline written to %s' % out_dir, file=sys.stderr)
    return 0


def run_capacity(out, raw, form, pool, i):
    """Fill the heap, then restart with the apps that worked; return records.

    An app counts as usable only if the fresh process restored it, in the same
    form, and launched it twice.
    """
    def run(args, name, apps):
        return profiler.parse_trace(run_trace(
            out, 'workload.py', args,
            os.path.join(raw, '%s_%s_%d.json' % (name, form, i)), apps=apps))
    recs, inferred = _infer_limit(
        run(['capacity', form, 'pool_%s.tsv' % form], 'capacity', []),
        [row[0] for row in pool], form)
    worked = working_apps(recs)
    specs = {row[0]: row[4] for row in pool}
    restored = run(['restore', form], 'restore', [specs[a] for a in worked])
    ok = {step: {(r['kind'], r['spec'].startswith('apps.user.'))
                 for r in restored
                 if r.get('attempt') == step and r['status'] == 'ok'}
          for step in ('restored', 'relaunched')}
    missing = [a for a in worked
               if (_pascal(a), form == 'frozen')
               not in ok['restored'] & ok['relaunched']]
    return recs + [{'stage': 'capacity:restored', 'form': form,
                    'usable': len(worked) - len(missing), 'missing': missing,
                    'inferred': inferred}]


def working_apps(recs):
    """Labels, in order, that launched, returned and launched again."""
    return [r['app'] for r in recs
            if r.get('attempt') == 'warm' and r.get('status') == 'ok']


def _infer_limit(records, pool_labels, form):
    """Host-side backstop for a capacity trace truncated by heap pressure.

    The workload streams candidates in pool order, and the pool order is
    deterministic and known here. Under heap pressure the target may be unable
    to *write* the records near the limit (MicroPython's GC does not
    defragment, so even a small ``json.dumps`` can fail), leaving a trace that
    stops early with a clean exit and no limit or summary record. The first
    pool entry with no recorded row is then where the target stopped being able
    to record: the capacity limit, *inferred* from the pool gap rather than
    invented. The added record is marked ``inferred``; the raw trace on disk is
    untouched (it is the target's actual output), so only the rendered view and
    the summary carry the inference. Returns ``(records, inferred_bool)``.
    """
    # The target recorded its own limit (the recording reserve fired)?
    for rec in records:
        if rec.get('stage') == 'capacity:limit':
            return records, False
    # The target completed (a summary record landed)? Then it is not truncated;
    # a mid-pool gap there is a lost row, not the limit -- do not invent one.
    if any(rec.get('summary') for rec in records if rec.get('kind') == 'note'):
        return records, False
    recorded = set(rec['app'] for rec in records
                   if rec.get('stage', '').startswith('app:') and rec.get('app'))
    first_unrecorded = None
    for label in pool_labels:
        if label not in recorded:
            first_unrecorded = label
            break
    if first_unrecorded is None:
        return records, False  # full coverage; nothing to infer
    enabled = sum(1 for rec in records
                  if rec.get('stage', '').endswith(':cold'))
    usable = sum(1 for rec in records
                 if rec.get('stage', '').endswith(':cold')
                 and rec.get('status') == 'ok')
    failed = sum(1 for rec in records
                 if rec.get('stage', '').startswith('app:')
                 and rec.get('status') == 'failed')
    remaining = len(pool_labels) - pool_labels.index(first_unrecorded)
    inferred = {
        'stage': 'capacity:limit', 'status': 'failed', 'form': form,
        'first_failure': first_unrecorded, 'first_failure_stage': None,
        'exception': 'unrecorded', 'reserve_at': first_unrecorded,
        'enabled': enabled, 'usable': usable, 'failed': failed,
        'remaining': remaining, 'exhausted': True,
        'inferred': True, 't_ms': 0, 'label': 'workload:capacity',
    }
    return records + [inferred], True


def _render_memory(boot, recs):
    """The headline view: room after startup, then what each app takes of it.

    ``On`` is what an app keeps while enabled; ``Open`` is what it holds while
    on screen, including ``On``. Both in bytes, per form.
    """
    start = [r for r in boot if r.get('stage') == 'first_face_draw']
    free, largest = ((start[-1].get('free'), start[-1].get('largest'))
                     if start else (None, None))

    def num(value):
        return 'n/a' if value is None else str(value)

    lines = ['Room for more apps after startup: %s B free, largest block %s B'
             % (num(free), num(largest)), '',
             ' ' * 22 + '%20s%22s' % ('Built in', 'Uploaded'),
             'App'.ljust(22) + '%10s%10s%12s%10s'
             % ('On B', 'Open B', 'On B', 'Open B')]
    lines.append('-' * len(lines[-1]))
    by = {(r['app'], r['form']): r for r in recs if r['form'] != 'control'}

    def cells(rec):
        if rec is None:
            return 'n/a', 'n/a'
        if rec['status'] != 'ok':
            word = 'no fit' if rec.get('exception') == 'MemoryError' else 'error'
            return word, 'n/a'
        exc = rec.get('launch_exception')
        opened = (num(rec['delta_launch']) if not exc
                  else 'no fit' if exc == 'MemoryError' else 'error')
        return num(rec['delta_register']), opened

    def cost(name):
        rec = by.get((name, 'frozen'), {})
        return (rec.get('delta_register', 1 << 30), name)
    for name in sorted({app for app, _ in by}, key=cost):
        lines.append(name.ljust(22) + '%10s%10s%12s%10s' % (
            cells(by.get((name, 'frozen'))) + cells(by.get((name, 'uploaded')))))
    lines.append('Each app alone. On: kept while enabled. Open: held on screen, with On.')
    return '\n'.join(lines)


def _render(out_dir, raw, out, heap, rev, candidates, fillers, mpy_sizes,
            repeats, n_repeats, capacity, loadcost_recs):
    def load(name):
        with open(os.path.join(raw, name)) as fh:
            return profiler.parse_trace(fh.read())

    boot = load('boot.json')
    # The lifecycle trace runs one fresh process per app/form plus an overview;
    # concatenate every lifecycle raw file into one record list.
    lifecycle = []
    for fname in sorted(os.listdir(raw)):
        if fname.startswith('lifecycle') and fname.endswith('.json'):
            lifecycle += load(fname)
    reboot = load('reboot.json')
    settings_recs = load('settings_visits.json')

    # Stage view: the canonical boot stages (boot.json), then the lifecycle
    # cycles and the reboot launches. The lifecycle/reboot runs re-boot in
    # their own processes, so their BOOT_STAGES records are dropped here to
    # keep the canonical boot row set (they remain in the raw traces).
    def extra(records):
        return [r for r in records
                if r.get('stage') and r.get('stage') not in profiler.BOOT_STAGES
                and r.get('form') != 'control']

    # One short scope note (the issue requires it) rendered as a footnote
    # of the stage view; the detailed scope travels in summary.json +
    # docs/install.rst.
    scope_note = ('32-bit unix under stand-ins; drivers n/a, '
                  'graphics simulated')
    stage_text, missing = profiler.render_stage_view(
        boot + extra(lifecycle) + extra(reboot) + extra(settings_recs),
        scope_note=scope_note)
    _write(os.path.join(out_dir, 'report-stage.txt'), stage_text + '\n')

    # Headline view: bytes free after startup and bytes each app takes.
    memory_text = _render_memory(boot, loadcost_recs or [])
    _write(os.path.join(out_dir, 'report-memory.txt'), memory_text + '\n')
    with open(os.path.join(out_dir, 'load-costs.jsonl'), 'w') as fh:
        for rec in loadcost_recs or []:
            fh.write(json.dumps(rec) + '\n')

    # Capacity view: the first run of each set, with the spread of all runs.
    runs = {form: _capacity_runs(rows) for form, rows in capacity.items()}
    cap_text, sets = profiler.render_capacity_view(
        capacity['frozen'][0] + capacity['uploaded'][0],
        ranges={form: [_range(r[key]) for key in (
            'enabled', 'usable', 'median_launch_ms')]
                for form, r in runs.items()})
    _write(os.path.join(out_dir, 'report-capacity.txt'),
           cap_text + '\n' + CAPACITY_NOTE + '\n')
    print('\n\n'.join((memory_text, stage_text, cap_text, CAPACITY_NOTE)))

    # Probe overhead bound.
    overhead = profiler.probe_overhead(load('overhead_control.json'),
                                       load('overhead_instrumented.json'))

    # Repeat variance: post-boot free + largest across runs.
    var = _variance(repeats)

    # Reboot launches: success and failure counts, so a failed reboot launch is
    # visible here and not only in the raw trace (a silent skip is not a pass).
    reboot_rows = [r for r in reboot
                   if str(r.get('stage', '')).startswith('app:')
                   and str(r.get('stage', '')).endswith(':reboot')]
    reboot_ok = sum(1 for r in reboot_rows if r.get('status') == 'ok')
    reboot_failed = [r.get('app') for r in reboot_rows
                     if r.get('status') == 'failed']

    repo_rev_full = subprocess.run(
        ['git', 'rev-parse', 'HEAD'], cwd=REPO,
        capture_output=True, text=True).stdout.strip()

    start = [r for r in boot if r.get('stage') == 'first_face_draw']
    summary = {
        'generated_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'repo_rev': rev,
        'repo_rev_full': repo_rev_full,
        'tools_sha256': _tools_sha256(),
        'heap_size_bytes': heap,
        'appregistry_sha256': _file_sha256(
            os.path.join(FIXTURE, 'wasp', 'appregistry.py')),
        'candidates': {'real': len(candidates), 'filler': len(fillers)},
        'after_startup': ({'free': start[-1]['free'],
                           'largest': start[-1]['largest']}
                          if start else None),
        'capacity': sets,
        'capacity_runs': runs,
        'capacity_inferred': [form for form, rows in capacity.items()
                              if any(run[-1]['inferred'] for run in rows)],
        'installed_only': _installed_only(load),
        'lifecycle_control': next(r for r in load('lifecycle_control.json')
                                  if r.get('retention_proxy')),
        'load_cost_control': next(r for r in loadcost_recs
                                  if r['form'] == 'control'),
        'reboot': {'launched': reboot_ok, 'failed': reboot_failed},
        'settings_visits': _settings_visits(settings_recs),
        'probe_overhead': overhead,
        'repeat_variance': var,
        'n_repeats': n_repeats,
        'missing_boot_stages': missing,
        'scope': ('32-bit unix MicroPython under hardware stand-ins; driver/'
                  'graphics stages unavailable or simulated, not measured. '
                  'Launch ms is Rosetta/Docker-relative.'),
    }
    _write_json(os.path.join(out_dir, 'summary.json'), summary)

    # Provenance: revs, config hash, generated registry hash, emitter, freeze
    # flags, frozen module names (from the build's provenance.json).
    prov_src = os.path.join(BUILD, out, 'provenance.json')
    if os.path.exists(prov_src):
        shutil.copy(prov_src, os.path.join(out_dir, 'provenance.json'))
    hs = os.path.join(BUILD, 'heap-size.txt')
    if os.path.exists(hs):
        shutil.copy(hs, os.path.join(out_dir, 'heap-size.txt'))
    # mpy sizes beside deltas (origin evidence) -- a small table.
    _write_json(os.path.join(out_dir, 'mpy-sizes.json'), mpy_sizes)
    # Fixture configuration + app order (the issue: "Record exact revisions,
    # configuration, fixture app order, face/source and omitted hardware").
    # Copy the saved-face settings and both capacity pools into the tracked
    # baseline so the face/source and the exact candidate order are preserved,
    # not only under gitignored build-heapbench/fixture.
    _write_json(os.path.join(FIXTURE, 'settings.json'), SETTINGS)
    fixture_cfg = {}
    for name in ('settings.json', 'pool_frozen.tsv', 'pool_uploaded.tsv'):
        src = os.path.join(FIXTURE, name)
        if os.path.exists(src):
            shutil.copy(src, os.path.join(out_dir, name))
            fixture_cfg[name] = _file_sha256(src)
    _write_json(os.path.join(out_dir, 'fixture-config-sha256.json'),
                fixture_cfg)


def _capacity_runs(rows):
    """Limit, failures and launch time of each repeat, and their spread."""
    runs, launches = [], {}
    for recs in rows:
        res = next(iter(profiler.compute_capacity(recs).values()))
        runs.append({key: res.get(key) for key in (
            'enabled', 'usable', 'not_restored', 'first_failure', 'launch_ms')})
        for r in recs:
            if r.get('attempt') in ('cold', 'warm') and r['status'] == 'ok':
                launches.setdefault('%s %s' % (r['app'], r['attempt']),
                                    []).append(r['launch_ms'])
    out = {'runs': runs, 'launch_ms_by_app': launches}
    for key, values in (
            ('enabled', [r['enabled'] for r in runs]),
            ('usable', [r['usable'] for r in runs]),
            ('median_launch_ms', [r['launch_ms']['median'] for r in runs
                                  if r['launch_ms']] or [None])):
        out[key] = [min(values), max(values)]
    return out


def _range(low_high):
    low, high = low_high
    return str(low) if low == high else '%s-%s' % (low, high)


def _installed_only(load):
    """Free bytes after the same boot with and without uploads on flash."""
    out = {}
    for case in ('with', 'without'):
        rec = next(r for r in load('installed_%s_uploads.json' % case)
                   if r.get('stage') == 'first_face_draw')
        out[case + '_uploads'] = {k: rec[k] for k in ('free', 'largest')}
    out['cost_bytes'] = (out['without_uploads']['free']
                         - out['with_uploads']['free'])
    return out


def _settings_visits(records):
    """Per-visit post-GC free for the repeated Settings-visits workload.

    ``free_after_each`` is the post-GC free after each visit exits; a stable
    or rising series across visits is the "no progressive growth" figure.
    ``retained`` is the signed net retention of the whole workload (free
    before the first visit minus free after the last).
    """
    before = [r for r in records
              if str(r.get('stage', '')).endswith(':before')]
    after = [r for r in records
             if str(r.get('stage', '')).endswith(':after')]
    return {
        'cycles': len(after),
        'free_before_first': before[0].get('free') if before else None,
        'free_after_each': [r.get('free') for r in after],
        'largest_after_each': [r.get('largest') for r in after],
        'retained': ((before[0].get('free') - after[-1].get('free'))
                     if before and after else None),
    }


def _variance(repeat_texts):
    """Post-boot free + largest across repeat runs (min/max/spread)."""
    frees, larges = [], []
    for text in repeat_texts:
        for rec in profiler.parse_trace(text):
            if rec.get('stage') == 'first_face_draw' and rec.get('free') is not None:
                frees.append(rec['free'])
                larges.append(rec.get('largest'))
    if not frees:
        return None
    return {
        'n': len(frees),
        'free_min': min(frees), 'free_max': max(frees),
        'free_spread': max(frees) - min(frees),
        'largest_min': min(larges), 'largest_max': max(larges),
    }


def _write(path, text):
    with open(path, 'w') as fh:
        fh.write(text)


def _file_sha256(path):
    import hashlib
    try:
        with open(path, 'rb') as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def _tools_sha256():
    """Combined hash pinning the exact heapbench tool version measured.

    The baseline's repo_rev names the commit this ran on; this hash names the
    tool bytes themselves, so the measurement stays reproducible even when the
    commit predates a tool edit (or the branch is later rebased).
    """
    import hashlib
    h = hashlib.sha256()
    files = []
    for root, dirs, names in os.walk(HERE):
        dirs[:] = [d for d in dirs if d != 'baseline']
        for n in names:
            if n.endswith('.py'):
                files.append(os.path.join(root, n))
    for path in sorted(files):
        rel = os.path.relpath(path, HERE)
        try:
            with open(path, 'rb') as fh:
                data = fh.read()
        except OSError:
            continue
        h.update(rel.encode())
        h.update(hashlib.sha256(data).digest())
    return h.hexdigest()


if __name__ == '__main__':
    sys.exit(main())
