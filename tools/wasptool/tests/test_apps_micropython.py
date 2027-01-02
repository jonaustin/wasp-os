# SPDX-License-Identifier: LGPL-3.0-or-later
"""Disposable flash on a built heapbench target, not a connected watch.

Set UPLOAD_TARGET to the absolute out-... directory from bench.py --build-only.
Set UPLOAD_LEGACY=1 when measuring a target without upload support.
"""
import json
import os
from pathlib import Path
import statistics
import subprocess
import textwrap

import pytest

from wasptool import apps

TARGET = os.getenv('UPLOAD_TARGET')
pytestmark = pytest.mark.skipif(not TARGET, reason='needs UPLOAD_TARGET')

TRACE = '''import common, gc, sys, time
common.setup_path()
t = common.Tracer()
wasp, s, face = common.boot_system(t)
entry = next(a for a in s.launcher_ring if a.NAME == 'Taps')
assert isinstance(entry, wasp.OnDemandEntry) == bool(int(sys.argv[1]))
for i in range(20):
    common.reset_low_water()
    gc.collect()
    start = time.ticks_us()
    s.switch(entry)
    elapsed = time.ticks_diff(time.ticks_us(), start)
    assert s.app.count == i + int(sys.argv[2])
    assert 'taps' not in sys.modules
    t.checkpoint('opened', sample_low=True, us=elapsed)
    s.app.touch(None)
    s.switch(face)
    assert s.app is face
    t.checkpoint('closed')
'''


@pytest.mark.parametrize('ext', ['mpy', 'py'])
@pytest.mark.parametrize('tag', [False, True])
def test_cycles(tmp_path, ext, tag, monkeypatch):
    tools = Path(__file__).resolve().parents[2]
    monkeypatch.syspath_prepend(str(tools / 'heapbench'))
    import profiler

    def run(*args):
        result = subprocess.run([
            'docker', 'run', '--rm', '--platform', 'linux/amd64',
            '-v', f'{TARGET}:/target:ro', '-v', f'{tmp_path}:/flash',
            '-w', '/flash', 'wasp-heapbench-target', *args], text=True,
            stdout=subprocess.PIPE, timeout=180)
        assert result.returncode == 0, result.stdout[-800:]
        return result.stdout

    (tmp_path / 'apps').mkdir()
    (tmp_path / 'settings.json').write_text(json.dumps({
        'apps': ['apps.user.calculator.CalculatorApp', 'apps.taps.TapsApp']}))
    (tmp_path / 'trace.py').write_text(TRACE)
    guide = (tools.parent / 'docs/appguide.rst').read_text()
    example = guide.split('Save as ``taps.py``::\n\n')[1]
    example = example.split('\n\nOn firmware')[0]
    (tmp_path / 'taps.py').write_text(textwrap.dedent(example) + '\n')
    opt_in = apps.declared(tmp_path / 'taps.py')
    assert opt_in == ('Taps', 'app')
    run('/target/mpy-cross', '-march=x86', 'taps.py')
    payload = (tmp_path / ('taps.' + ext)).read_bytes()
    # The compiler inputs must not shadow apps/ on sys.path.
    (tmp_path / 'taps.py').unlink()
    (tmp_path / 'taps.mpy').unlink()
    if tag:
        payload = apps.tagged(payload, 'taps', ext, *opt_in)
    (tmp_path / 'apps' / ('taps.' + ext)).write_bytes(payload)
    lazy = tag and not os.getenv('UPLOAD_LEGACY')
    for boot in range(2):
        trace = run('/target/micropython', '-X', 'heapsize=42528', 'trace.py',
                    str(int(lazy)), str(20 * boot if lazy else 0))
        rows = profiler.parse_trace(trace)
        opened = [r for r in rows if r['stage'] == 'opened']
        closed = [r for r in rows if r['stage'] == 'closed']
        assert len(opened) == len(closed) == 20
        idle = next(r for r in rows if r['stage'] == 'first_face_draw')
        print(ext, tag, boot, 'idle', idle['free'], 'min display free',
              min(r['low'] for r in opened), 'median us',
              statistics.median(r['us'] for r in opened), 'free/largest',
              [(min(r[k] for r in closed), max(r[k] for r in closed))
               for k in ('free', 'largest')])
        for key in ('free', 'largest'):
            assert closed[-1][key] >= closed[4][key] - 32
