#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-3.0-or-later
"""On-demand stop-point probe host driver for heapbench.

Orchestrates the measurement on the host (CPython, stdlib only):

1. derive the PineTime heap limit from the checked-in linker scripts;
2. generate a deterministic fixture (the real ``configure_wasp_apps.py`` plus
   every candidate app frozen as ``apps.user.*`` and uploaded as ``.mpy``);
3. copy ``wasp/apps/system/`` into the fixture so About appears in
   ``on_demand_list``;
4. copy the variant ``wasp.toml`` (with Flashlight) and re-run
   ``configure_wasp_apps.py`` so Flashlight is also in ``on_demand_list``;
5. build the 32-bit target image (``build_target.sh``, cached by config hash);
6. run the probe in the target (a fresh process == a reboot);
7. parse the output and report the measurements.

Nothing here is referenced by a normal wasp-os build, the simulator, or any
freeze manifest. Requires Docker (linux/amd64) and the micropython submodule;
see ``docs/install.rst`` for requirements and limits.

Usage::

    tools/heapbench/probe_on_demand_host.py [--revision REV] [--out DIR]

``--revision``: the git revision to probe (default: HEAD). Use the "before"
revision (a14c2f7's parent) for the baseline comparison.
"""

import argparse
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

# The "before" revision: a14c2f7's parent, before the on-demand system.
BEFORE_REVISION = '69d3029'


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


def _shell_quote(s):
    return "'" + s.replace("'", "'\\''") + "'"


def _heap_size():
    """Return the PineTime heap size in bytes."""
    out = os.path.join(BUILD, 'heap-size.txt')
    if not os.path.exists(out):
        subprocess.run(['bash', os.path.join(HERE, 'derive_heap_size.sh')],
                       check=True)
    for line in open(out):
        if line.startswith('heap_size_bytes='):
            return int(line.split('=', 1)[1].strip())
    raise SystemExit('derive_heap_size.sh produced no heap_size_bytes')


def _run_probe(out_dir, revision):
    """Run the probe in the 32-bit image; return (stdout, returncode)."""
    settings = {
        'face': 'apps.user.week_clock.WeekClockApp',
        'apps': ['apps.user.calculator.CalculatorApp'],
        'brightness': 5, 'notify_level': 2, 'units': 'metric',
        'bluetooth': True,
    }
    with open(os.path.join(FIXTURE, 'settings.json'), 'w') as fh:
        json.dump(settings, fh, indent=2)
        fh.write('\n')
    argv = 'import probe_on_demand; probe_on_demand.main()'
    inner = ('cd /build/fixture && /build/%s/micropython -X heapsize=%s '
             '-c %s' % (out_dir, _heap_size(), _shell_quote(argv)))
    proc = _docker([IMAGE, 'bash', '-c', inner], check=False)
    return proc.stdout, proc.returncode


def _gen_fixture_for_revision(revision):
    """Generate the fixture for the given revision.

    For the current revision, use bench.gen_fixture(). For an older revision,
    we need to check out that revision first, overlay the probe files,
    generate. The caller is responsible for calling _restore_revision()
    after the build and probe run.

    Returns (user_apps, original_ref) where original_ref is None if no
    checkout was needed, or the ref to restore.
    """
    # Save the probe file contents BEFORE checking out (they won't exist
    # on old revisions)
    probe_src = os.path.join(HERE, 'target', 'probe_on_demand.py')
    variant_toml_src = os.path.join(
        HERE, 'fixture_wasp_toml_with_flashlight.toml')
    with open(probe_src, 'rb') as fh:
        probe_content = fh.read()
    with open(variant_toml_src, 'rb') as fh:
        variant_toml_content = fh.read()

    # Check if we need to checkout a different revision
    current_rev = subprocess.run(
        ['git', 'rev-parse', 'HEAD'], cwd=REPO,
        capture_output=True, text=True, check=True).stdout.strip()
    target_rev = subprocess.run(
        ['git', 'rev-parse', revision], cwd=REPO,
        capture_output=True, text=True, check=True).stdout.strip()

    original_ref = None
    if current_rev != target_rev:
        # Save the current ref so we can restore it later
        ref_result = subprocess.run(
            ['git', 'symbolic-ref', '--short', 'HEAD'], cwd=REPO,
            capture_output=True, text=True, check=False)
        if ref_result.returncode == 0:
            original_ref = ref_result.stdout.strip()
        else:
            # Detached HEAD: save the commit
            original_ref = current_rev
        print('Checking out revision %s...' % revision, file=sys.stderr)
        subprocess.run(['git', 'checkout', revision], cwd=REPO, check=True)

        # Overlay the probe files onto the checked-out revision
        # (the old revision doesn't have them)
        probe_dst = os.path.join(REPO, 'tools', 'heapbench', 'target',
                                 'probe_on_demand.py')
        os.makedirs(os.path.dirname(probe_dst), exist_ok=True)
        with open(probe_dst, 'wb') as fh:
            fh.write(probe_content)
        print('overlaid probe_on_demand.py', file=sys.stderr)

        variant_dst = os.path.join(REPO, 'tools', 'heapbench',
                                   'fixture_wasp_toml_with_flashlight.toml')
        with open(variant_dst, 'wb') as fh:
            fh.write(variant_toml_content)
        print('overlaid fixture_wasp_toml_with_flashlight.toml',
              file=sys.stderr)

        # Overlay the build_target.sh edit (add probe to TARGET_MODULES)
        build_dst = os.path.join(REPO, 'tools', 'heapbench', 'build_target.sh')
        with open(build_dst) as fh:
            content = fh.read()
        if 'probe_on_demand.py' not in content:
            # Add probe_on_demand.py to TARGET_MODULES (space-separated,
            # no quotes in the original)
            content = content.replace(
                'workload_lib.py',
                'workload_lib.py probe_on_demand.py')
            with open(build_dst, 'w') as fh:
                fh.write(content)
            print('overlaid build_target.sh (added probe to TARGET_MODULES)',
                  file=sys.stderr)

    # Now generate the fixture using bench.py's gen_fixture
    sys.path.insert(0, HERE)
    import bench
    candidates = bench.enumerate_candidates()
    fillers = bench.gen_fillers()
    user_apps = bench.gen_fixture(candidates, fillers)
    print('frozen user apps: %d' % len(user_apps), file=sys.stderr)

    # Copy wasp/apps/system/ into the fixture so About is scanned
    system_src = os.path.join(REPO, 'wasp', 'apps', 'system')
    system_dst = os.path.join(FIXTURE, 'wasp', 'apps', 'system')
    if os.path.exists(system_dst):
        shutil.rmtree(system_dst)
    shutil.copytree(system_src, system_dst)
    print('copied wasp/apps/system/ into fixture', file=sys.stderr)

    # Copy the variant wasp.toml (with Flashlight) and re-run
    # configure_wasp_apps.py so Flashlight is in on_demand_list
    variant_toml = os.path.join(
        HERE, 'fixture_wasp_toml_with_flashlight.toml')
    shutil.copy(variant_toml, os.path.join(FIXTURE, 'wasp.toml'))
    print('copied variant wasp.toml into fixture', file=sys.stderr)

    subprocess.run(
        [sys.executable,
         os.path.join(REPO, 'tools', 'configure_wasp_apps.py'),
         'wasp.toml'],
        cwd=FIXTURE, check=True)
    print('re-ran configure_wasp_apps.py', file=sys.stderr)

    return user_apps, original_ref


def _restore_revision(original_ref):
    """Restore the original git ref and remove overlaid files."""
    if not original_ref:
        return
    # Remove overlaid files
    for f in [os.path.join(REPO, 'tools', 'heapbench', 'target',
                           'probe_on_demand.py'),
              os.path.join(REPO, 'tools', 'heapbench',
                           'fixture_wasp_toml_with_flashlight.toml')]:
        if os.path.exists(f):
            os.remove(f)
    # Restore build_target.sh if it was modified
    build_dst = os.path.join(REPO, 'tools', 'heapbench', 'build_target.sh')
    if os.path.exists(build_dst):
        subprocess.run(['git', 'checkout', '--', build_dst],
                       cwd=REPO, check=False)
    print('Restoring %s...' % original_ref, file=sys.stderr)
    subprocess.run(['git', 'checkout', original_ref],
                   cwd=REPO, check=False)


def _build_target(config):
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


def _parse_probe_output(output):
    """Parse the probe's JSON output into structured records."""
    records = []
    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
            records.append(rec)
        except json.JSONDecodeError:
            # Not JSON, might be a note or error message
            pass
    return records


def _analyze_results(records):
    """Analyze the probe results and return a summary."""
    fixture_check = None
    entry_cost = None
    round_records = []
    post_run = None
    failed_opens = []
    non_ok_records = []

    for rec in records:
        stage = rec.get('stage', '')
        status = rec.get('status')
        if status and status != 'ok':
            non_ok_records.append(rec)
        if stage == 'probe:fixture_check':
            fixture_check = rec
        elif stage == 'probe:entry_cost':
            entry_cost = rec
        elif stage.startswith('probe:round') and stage.endswith(':end'):
            round_records.append(rec)
        elif ':failed_open' in stage:
            failed_opens.append(rec)
        elif stage == 'probe:post_run_check':
            post_run = rec

    return {
        'fixture_check': fixture_check,
        'entry_cost': entry_cost,
        'rounds': round_records,
        'post_run': post_run,
        'failed_opens': failed_opens,
        'non_ok_records': non_ok_records,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(
        description='Run the on-demand stop-point probe.')
    ap.add_argument('--revision', default='HEAD',
                    help='git revision to probe (default: HEAD)')
    ap.add_argument('--out', default=None,
                    help='output directory (default: tools/heapbench/probe/'
                         '<rev>)')
    args = ap.parse_args(argv)

    rev = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=REPO,
                         capture_output=True, text=True,
                         check=True).stdout.strip()
    out_dir = args.out or os.path.join(HERE, 'probe', rev)
    os.makedirs(out_dir, exist_ok=True)

    print('== on-demand stop-point probe ==', file=sys.stderr)
    print('revision: %s' % rev, file=sys.stderr)

    print('-- fixture --', file=sys.stderr)
    user_apps, original_ref = _gen_fixture_for_revision(args.revision)

    try:
        print('-- build --', file=sys.stderr)
        out = _build_target('probe')
        print('target: %s' % out, file=sys.stderr)

        print('-- probe --', file=sys.stderr)
        output, returncode = _run_probe(out, args.revision)

        # Save raw output
        raw_path = os.path.join(out_dir, 'probe_raw.json')
        with open(raw_path, 'w') as fh:
            fh.write(output)
        print('raw output: %s' % raw_path, file=sys.stderr)

        # Parse and analyze
        records = _parse_probe_output(output)
        summary = _analyze_results(records)

        # Save summary
        summary_path = os.path.join(out_dir, 'probe_summary.json')
        with open(summary_path, 'w') as fh:
            json.dump(summary, fh, indent=2)
        print('summary: %s' % summary_path, file=sys.stderr)

        # Fail on any non-ok record or nonzero probe exit
        if returncode != 0:
            print('FAIL: probe exited with code %d' % returncode,
                  file=sys.stderr)
            return 1
        if summary['non_ok_records']:
            print('FAIL: %d non-ok probe records:'
                  % len(summary['non_ok_records']), file=sys.stderr)
            for rec in summary['non_ok_records']:
                print('  %s: %s' % (rec.get('stage'), rec.get('status')),
                      file=sys.stderr)
            return 1
    finally:
        _restore_revision(original_ref)

    # Print key results
    print('\n== Results ==', file=sys.stderr)
    if summary['fixture_check']:
        fc = summary['fixture_check']
        print('Fixture check: %s' % fc.get('status'), file=sys.stderr)
        print('  About is OnDemandEntry: %s' % fc.get('about_is_entry'),
              file=sys.stderr)
        print('  Flashlight is OnDemandEntry: %s'
              % fc.get('flashlight_is_entry'), file=sys.stderr)
        print('  About module imported: %s' % fc.get('about_mod_imported'),
              file=sys.stderr)
        print('  Flashlight module imported: %s'
              % fc.get('flashlight_mod_imported'), file=sys.stderr)

    if summary['entry_cost']:
        ec = summary['entry_cost']
        print('Entry cost: %s' % ec.get('status'), file=sys.stderr)
        if ec.get('entry_type') == 'OnDemandEntry':
            print('  OnDemandEntry cost: %s B' % ec.get('entry_cost'),
                  file=sys.stderr)
        else:
            print('  Resident app cost: %s B'
                  % ec.get('resident_app_cost'), file=sys.stderr)

    print('Rounds completed: %d' % len(summary['rounds']), file=sys.stderr)

    if summary['rounds']:
        # Check stability
        frees = [r.get('free_after_round') for r in summary['rounds']
                 if r.get('free_after_round') is not None]
        if frees:
            print('Free heap range: %d - %d B' % (min(frees), max(frees)),
                  file=sys.stderr)
            print('Free heap spread: %d B' % (max(frees) - min(frees)),
                  file=sys.stderr)

    if summary['post_run']:
        pr = summary['post_run']
        print('Post-run free: %s B' % pr.get('free_final'), file=sys.stderr)
        print('Ring apps: %s' % pr.get('ring_apps'), file=sys.stderr)
        print('Manager app: %s' % pr.get('manager_app'), file=sys.stderr)

    # Restore original revision if we checked out a different one
    if args.revision != 'HEAD':
        # We're already at the right revision, no need to restore
        pass

    print('\nProbe complete. Results in %s' % out_dir, file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
