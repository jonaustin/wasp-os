# SPDX-License-Identifier: LGPL-3.0-or-later
"""The "wasptool app" commands against the real wasp.system, in the simulator.

The snippets wasptool sends to the watch are run here, unmodified, against
a real ``wasp.Manager`` booted by the simulator, with the uploaded
``apps/<name>.mpy`` files loaded through an import hook (CPython has no
``.mpy`` loader). One subprocess runs every scenario and prints the results
as JSON; each test asserts on its slice.

Skipped unless the repository's own virtualenv is present: it is the one
with the simulator's SDL, numpy and PIL dependencies.
"""

import json
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
VENV_PY = REPO / '.venv' / 'bin' / 'python'

pytestmark = pytest.mark.skipif(
    not VENV_PY.exists(),
    reason=f'the repository virtualenv is not set up ({VENV_PY})')


# The scenario script. It is written to a file and run in a subprocess so
# that the simulator's imports and the watch system it builds stay apart
# from the pytest process.
SCRIPT = r'''
import asyncio
import contextlib
import io
import json
import os
import sys
import tempfile
import traceback
import types

# A stub bleak, so wasptool.watch imports without a Bluetooth stack.
bleak = types.ModuleType('bleak')
exc = types.ModuleType('bleak.exc')
class BleakError(Exception):
    pass
exc.BleakError = BleakError
bleak.exc = exc
sys.modules['bleak'] = bleak
sys.modules['bleak.exc'] = exc

import wasp
import gc
# CPython's gc has no mem_free; the watch does. A fixed, plausible value.
gc.mem_free = lambda: 18842

from wasptool import apps
from wasptool.repl import ReplError

# The simulated /flash: a fresh directory with an apps/ on the path. CPython
# has no .mpy loader, so a meta_path finder loads apps/<name>.mpy as source.
FLASH = tempfile.mkdtemp(prefix='waz-flash-')
APPS = os.path.join(FLASH, 'apps')
os.makedirs(APPS)
os.chdir(FLASH)
sys.path.insert(0, APPS)
sys.dont_write_bytecode = True

class _MpyLoader:
    def create_module(self, spec):
        return None
    def exec_module(self, module):
        origin = module.__spec__.origin
        with open(origin, 'rb') as f:
            source = f.read()
        exec(compile(source, origin, 'exec'), module.__dict__)

class _MpyFinder:
    def find_spec(self, fullname, path=None, target=None):
        if '.' in fullname:
            return None
        p = os.path.join(APPS, fullname + '.mpy')
        if not os.path.exists(p):
            return None
        import importlib.util
        return importlib.util.spec_from_file_location(fullname, p,
                                                      loader=_MpyLoader())

sys.meta_path.append(_MpyFinder())


class SimRepl:
    """Runs a snippet the way the raw REPL does: one exec at a time, sharing
    a namespace, returning what it prints and raising what it raises."""

    def __init__(self):
        self.ns = {}

    async def exec(self, code, timeout=10.0):
        if isinstance(code, str):
            code = code.encode()
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                exec(compile(code.decode(), '<watch>', 'exec'), self.ns)
        except BaseException:
            raise ReplError(traceback.format_exc())
        return out.getvalue()


repl = SimRepl()

def run(coro):
    return asyncio.run(coro)

def reset():
    """A clean, booted watch: no settings, no uploads, default apps."""
    try:
        os.remove('settings.json')
    except OSError:
        pass
    for f in os.listdir(APPS):
        try:
            os.remove(os.path.join(APPS, f))
        except OSError:
            pass
    system = wasp.Manager()
    wasp.system = system
    system.secondary_init()
    return system

def ring_classes(system=None):
    system = system or wasp.system
    return sorted(type(a).__name__ for a in system.launcher_ring)

def face_class(system=None):
    system = system or wasp.system
    return type(system.quick_ring[0]).__name__

def settings(system=None):
    system = system or wasp.system
    return system._settings

SNAKE_V1 = "class SnakeApp:\n    NAME = 'SnakeV1'\n"
SNAKE_V2 = "class SnakeApp:\n    NAME = 'SnakeV2'\n"
TERMINAL = ("class TerminalApp:\n"
            "    NAME = 'Terminal'\n"
            "    def foreground(self):\n"
            "        pass\n")
BROKEN = ("class BrokenApp:\n"
          "    def __init__(self):\n"
          "        raise MemoryError('out of memory')\n")
CALC_UP = "class CalculatorApp:\n    NAME = 'CalcUpload'\n"

results = {}

def record(name):
    def deco(fn):
        try:
            results[name] = {'ok': True, **fn()}
        except Exception as e:
            results[name] = {'ok': False, 'error': f'{type(e).__name__}: {e}',
                             'trace': traceback.format_exc()}
        return fn
    return deco


@record('list_combos')
def list_combos():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    run(apps.push(repl, TERMINAL.encode(), 'terminal', True))
    # calculator is built in AND uploaded, but not enabled: source both, off
    with open(os.path.join(APPS, 'calculator.mpy'), 'w') as f:
        f.write(CALC_UP)
    rows, ram = run(apps.app_list(repl))
    rendered = apps.format_list(rows, ram)
    by_name = {r[0]: r for r in rows}
    return {
        'rows': [list(r) for r in rows],
        'rendered': rendered,
        'width': max(len(l) for l in rendered.splitlines()),
        'snake': list(by_name['snake']),
        'terminal': list(by_name['terminal']),
        'calculator': list(by_name['calculator']),
        'week_clock': list(by_name['week_clock']),
        'alarm': list(by_name['alarm']),
    }


@record('push_app_and_face')
def push_app_and_face():
    reset()
    r1 = run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    r2 = run(apps.push(repl, TERMINAL.encode(), 'terminal', True))
    return {
        'app_line': r1,
        'face_line': r2,
        'app_file': os.path.exists(os.path.join(APPS, 'snake.mpy')),
        'face_file': os.path.exists(os.path.join(APPS, 'terminal.mpy')),
        'snake_in_ring': 'SnakeApp' in ring_classes(),
        'face_is_terminal': face_class() == 'TerminalApp',
        'face_setting': settings().get('face'),
        'apps_setting': settings().get('apps'),
        'wasptool_faces': settings().get('wasptool_faces'),
    }


@record('replace_loaded_copy')
def replace_loaded_copy():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    run(apps.push(repl, SNAKE_V2.encode(), 'snake', False))
    snakes = [a for a in wasp.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    return {
        'instances': len(snakes),
        'name': snakes[0].NAME if snakes else None,
        'entries': [e for e in (settings().get('apps') or [])
                    if e.endswith('SnakeApp')],
    }


@record('on_idempotent')
def on_idempotent():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    cat = run(apps.catalog(repl))
    run(apps.enable_app(repl, cat, 'snake'))   # already on
    cat = run(apps.catalog(repl))
    run(apps.enable_app(repl, cat, 'snake'))   # and again
    snakes = [a for a in wasp.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    return {
        'instances': len(snakes),
        'entries': [e for e in (settings().get('apps') or [])
                    if e.endswith('SnakeApp')],
    }


@record('first_save_keeps_others')
def first_save_keeps_others():
    reset()
    assert settings().get('apps') is None
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    entries = settings().get('apps') or []
    return {
        'entries': entries,
        'has_alarm': any(e.endswith('AlarmApp') for e in entries),
        'has_timer': any(e.endswith('TimerApp') for e in entries),
        'has_faces': any(e.endswith('FacesApp') for e in entries),
        'has_snake': any(e.endswith('SnakeApp') for e in entries),
        'no_system_apps': not any(
            e.endswith(x) for e in entries
            for x in ('SettingsApp', 'SoftwareApp', 'AboutApp',
                      'StepCounterApp')),
    }


@record('off_and_on')
def off_and_on():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    cat = run(apps.catalog(repl))
    run(apps.disable_app(repl, cat, 'snake'))
    off_ring = 'SnakeApp' in ring_classes()
    off_entries = [e for e in (settings().get('apps') or [])
                   if e.endswith('SnakeApp')]
    cat = run(apps.catalog(repl))
    run(apps.enable_app(repl, cat, 'snake'))
    return {
        'off_ring': off_ring,
        'off_entries': off_entries,
        'on_ring': 'SnakeApp' in ring_classes(),
        'on_entries': [e for e in (settings().get('apps') or [])
                       if e.endswith('SnakeApp')],
    }


@record('rm_uploaded')
def rm_uploaded():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    run(apps.remove(repl, run(apps.catalog(repl)), 'snake', False))
    return {
        'file': os.path.exists(os.path.join(APPS, 'snake.mpy')),
        'in_ring': 'SnakeApp' in ring_classes(),
        'entries': [e for e in (settings().get('apps') or [])
                    if e.endswith('SnakeApp')],
    }


@record('rm_builtin_refused')
def rm_builtin_refused():
    reset()
    try:
        run(apps.remove(repl, run(apps.catalog(repl)), 'alarm', False))
        return {'refused': False}
    except apps.AppsError as e:
        return {'refused': True, 'message': str(e)}


@record('rm_current_face')
def rm_current_face():
    reset()
    run(apps.push(repl, TERMINAL.encode(), 'terminal', True))
    assert face_class() == 'TerminalApp'
    run(apps.remove(repl, run(apps.catalog(repl)), 'terminal', True))
    after = face_class()
    face_setting = settings().get('face')
    # A restart keeps the built-in face, never the deleted upload
    restarted = wasp.Manager()
    wasp.system = restarted
    restarted.register_defaults()
    restarted._load_settings()
    return {
        'face_after': after,
        'face_setting': face_setting,
        'file': os.path.exists(os.path.join(APPS, 'terminal.mpy')),
        'wasptool_faces': settings().get('wasptool_faces'),
        'restart_face': type(restarted.quick_ring[0]).__name__,
    }


@record('failed_load')
def failed_load():
    reset()
    try:
        run(apps.push(repl, BROKEN.encode(), 'broken', False))
        raised = None
    except apps.AppsError as e:
        raised = str(e)
    return {
        'raised': raised is not None,
        'message': raised,
        'file_kept': os.path.exists(os.path.join(APPS, 'broken.mpy')),
        'in_ring': 'BrokenApp' in ring_classes(),
        'apps_setting': settings().get('apps'),
    }


@record('restart_restores')
def restart_restores():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    run(apps.push(repl, TERMINAL.encode(), 'terminal', True))
    restarted = wasp.Manager()
    wasp.system = restarted
    restarted.register_defaults()
    restarted._load_settings()
    rows, ram = run(apps.app_list(repl))
    rendered = apps.format_list(rows, ram)
    return {
        'ring': ring_classes(restarted),
        'face': type(restarted.quick_ring[0]).__name__,
        'rendered': rendered,
    }


print('@@WAZ_JSON_BEGIN@@')
print(json.dumps(results))
print('@@WAZ_JSON_END@@')
'''


@pytest.fixture(scope='module')
def sim(tmp_path_factory):
    """Generate the build files, run the scenarios, return their results."""
    # The generated files the simulator needs; they are gitignored build
    # artefacts, so regenerating them is safe.
    if not (REPO / 'wasp' / 'appregistry.py').exists():
        (REPO / 'wasp' / 'apps' / 'user').mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [str(VENV_PY), 'tools/configure_wasp_apps.py', 'wasp.toml'],
            cwd=REPO, check=True, capture_output=True)
    if not (REPO / 'wasp' / 'version.py').exists():
        (REPO / 'wasp' / 'version.py').write_text("VERSION = '0.0-sim'\n")

    script = tmp_path_factory.mktemp('sim') / 'scenarios.py'
    script.write_text(SCRIPT)

    env = os.environ.copy()
    env['SDL_VIDEODRIVER'] = 'dummy'
    env['PYTHONPATH'] = os.pathsep.join([
        str(REPO / 'wasp' / 'boards' / 'simulator'),
        str(REPO / 'wasp'),
        str(REPO / 'wasp' / 'apps' / 'system'),
        str(REPO / 'tools' / 'wasptool' / 'src'),
    ])
    proc = subprocess.run([str(VENV_PY), str(script)], cwd=REPO, env=env,
                          capture_output=True, text=True, timeout=300)
    out = proc.stdout
    begin, end = '@@WAZ_JSON_BEGIN@@\n', '@@WAZ_JSON_END@@'
    if begin not in out or end not in out:
        raise RuntimeError(
            f'the scenario script did not finish (exit {proc.returncode}):\n'
            f'{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}')
    payload = out.split(begin, 1)[1].split(end, 1)[0]
    return json.loads(payload)


def scenario(sim, name):
    assert sim[name]['ok'], f'{name} failed: {sim[name].get("error")}\n' \
        f'{sim[name].get("trace", "")}'
    return sim[name]


def test_list_combos(sim):
    r = scenario(sim, 'list_combos')
    by_name = {row[0]: tuple(row[1:]) for row in r['rows']}
    # built in and on (auto-loaded), uploaded and on, uploaded face and on,
    # both built in and uploaded but off, built in face off
    assert by_name['alarm'] == ('app', 'built in', 'on')
    assert by_name['snake'] == ('app', 'uploaded', 'on')
    assert by_name['terminal'] == ('face', 'uploaded', 'on')
    assert by_name['calculator'] == ('app', 'both', 'off')
    assert by_name['week_clock'] == ('face', 'built in', 'off')
    assert r['width'] <= 80


def test_list_layout(sim):
    r = scenario(sim, 'list_combos')
    lines = r['rendered'].splitlines()
    assert lines[0].split() == ['NAME', 'TYPE', 'SOURCE', 'STATE']
    assert '' in lines
    assert lines[-1].startswith('RAM free:')
    assert all(len(line) <= 80 for line in lines)
    # one row per item, sorted by name
    names = [line.split()[0] for line in lines[1:]
             if line and not line.startswith('RAM')]
    assert names == sorted(names)


def test_push_app_and_face(sim):
    r = scenario(sim, 'push_app_and_face')
    assert r['app_line'] == 'apps/snake.mpy is on'
    assert r['face_line'] == 'apps/terminal.mpy is now the watch face'
    assert r['app_file'] and r['face_file']
    assert r['snake_in_ring']
    assert r['face_is_terminal']
    assert r['face_setting'] == 'apps.terminal.TerminalApp'
    assert 'apps.snake.SnakeApp' in r['apps_setting']
    assert 'terminal' in r['wasptool_faces']


def test_replace_loaded_copy(sim):
    r = scenario(sim, 'replace_loaded_copy')
    assert r['instances'] == 1
    assert r['name'] == 'SnakeV2'
    assert r['entries'] == ['apps.snake.SnakeApp']


def test_on_idempotent(sim):
    r = scenario(sim, 'on_idempotent')
    assert r['instances'] == 1
    assert r['entries'] == ['apps.snake.SnakeApp']


def test_first_save_keeps_others(sim):
    r = scenario(sim, 'first_save_keeps_others')
    assert r['has_alarm'] and r['has_timer'] and r['has_faces']
    assert r['has_snake']
    assert r['no_system_apps']


def test_off_and_on(sim):
    r = scenario(sim, 'off_and_on')
    assert not r['off_ring']
    assert r['off_entries'] == []
    assert r['on_ring']
    assert r['on_entries'] == ['apps.snake.SnakeApp']


def test_rm_uploaded(sim):
    r = scenario(sim, 'rm_uploaded')
    assert not r['file']
    assert not r['in_ring']
    assert r['entries'] == []


def test_rm_builtin_refused(sim):
    r = scenario(sim, 'rm_builtin_refused')
    assert r['refused']
    assert 'built in' in r['message']


def test_rm_current_face(sim):
    r = scenario(sim, 'rm_current_face')
    assert r['face_after'] == 'ClockApp'
    assert r['face_setting'] == 'apps.user.clock.ClockApp'
    assert not r['file']
    assert 'terminal' not in (r['wasptool_faces'] or [])
    assert r['restart_face'] == 'ClockApp'


def test_failed_load(sim):
    r = scenario(sim, 'failed_load')
    assert r['raised']
    assert r['file_kept']
    assert not r['in_ring']
    assert r['apps_setting'] is None


def test_restart_restores(sim):
    r = scenario(sim, 'restart_restores')
    assert 'SnakeApp' in r['ring']
    assert r['face'] == 'TerminalApp'
    assert 'snake' in r['rendered']
    assert 'terminal' in r['rendered']
