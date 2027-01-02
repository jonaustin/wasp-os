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
import atexit
import contextlib
import io
import json
import os
import shutil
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
import icons
import gc
# CPython's gc has no mem_free; the watch does. A fixed, plausible value.
gc.mem_free = lambda: 18842

# A hook a replacement app can reach from its __init__ (see SNAKE_PROBE).
probe = types.ModuleType('waz_probe')
probe.ref = None
probe.old_alive = None
sys.modules['waz_probe'] = probe

from wasptool import apps
from wasptool.repl import ReplError

# The simulated /flash: a fresh directory with an apps/ on the path. CPython
# has no .mpy loader, so a meta_path finder loads apps/<name>.mpy as source.
FLASH = tempfile.mkdtemp(prefix='waz-flash-')
atexit.register(shutil.rmtree, FLASH, True)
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
CHRONO_UP = ("class ChronoApp:\n"
             "    NAME = 'ChronoUpload'\n"
             "    def foreground(self):\n"
             "        pass\n")
SNAKE_BROKEN = ("class SnakeApp:\n"
                "    def __init__(self):\n"
                "        raise MemoryError('out of memory')\n")
SNAKE_PROBE = ("class SnakeApp:\n"
               "    NAME = 'SnakeProbe'\n"
               "    def __init__(self):\n"
               "        import waz_probe\n"
               "        waz_probe.old_alive = waz_probe.ref() is not None\n")
ALARM_BROKEN = ("class AlarmApp:\n"
                "    def __init__(self):\n"
                "        raise MemoryError('out of memory')\n")
PAPIER_BROKEN = ("class PapierApp:\n"
                 "    def __init__(self):\n"
                 "        raise MemoryError('out of memory')\n")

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


@record('off_frees_the_app')
def off_frees_the_app():
    import weakref
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    snake = [a for a in wasp.system.launcher_ring
             if type(a).__name__ == 'SnakeApp'][0]
    ref = weakref.ref(snake)
    del snake
    run(apps.disable_app(repl, run(apps.catalog(repl)), 'snake'))
    gc.collect()
    return {'dead_after_off': ref() is None,
            'in_ring': 'SnakeApp' in ring_classes()}


@record('replace_frees_old_before_load')
def replace_frees_old_before_load():
    import weakref
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    snake = [a for a in wasp.system.launcher_ring
             if type(a).__name__ == 'SnakeApp'][0]
    probe.ref = weakref.ref(snake)
    probe.old_alive = None
    del snake
    run(apps.push(repl, SNAKE_PROBE.encode(), 'snake', False))
    snakes = [a for a in wasp.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    return {
        'instances': len(snakes),
        'name': snakes[0].NAME if snakes else None,
        'old_alive': probe.old_alive,
    }


@record('failed_second_face_keeps_its_type')
def failed_second_face_keeps_its_type():
    reset()
    run(apps.push(repl, TERMINAL.encode(), 'terminal', True))
    try:
        run(apps.push(repl, PAPIER_BROKEN.encode(), 'papier', True))
        raised = None
    except apps.AppsError as e:
        raised = str(e)
    kept = os.path.exists(os.path.join(APPS, 'papier.mpy'))
    face_now = face_class()
    in_memory = list(settings().get('wasptool_faces') or [])
    restarted = wasp.Manager()
    wasp.system = restarted
    restarted.register_defaults()
    restarted._load_settings()
    after_restart = list(restarted.get_setting('wasptool_faces') or [])
    rows, ram = run(apps.app_list(repl))
    by_name = {r[0]: list(r) for r in rows}
    return {
        'raised': raised is not None,
        'file_kept': kept,
        'face_now': face_now,
        'in_memory': in_memory,
        'after_restart': after_restart,
        'papier': by_name.get('papier'),
        'restart_face': face_class(restarted),
    }


@record('failed_replacement_unsaves')
def failed_replacement_unsaves():
    reset()
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    before = list(settings().get('apps') or [])
    try:
        run(apps.push(repl, SNAKE_BROKEN.encode(), 'snake', False))
        raised = None
    except apps.AppsError as e:
        raised = str(e)
    after = list(settings().get('apps') or [])
    kept = os.path.exists(os.path.join(APPS, 'snake.mpy'))
    in_ring = 'SnakeApp' in ring_classes()
    message = raised or ''
    restarted = wasp.Manager()
    wasp.system = restarted
    restarted.register_defaults()
    restarted._load_settings()
    return {
        'raised': raised is not None,
        'message': message,
        'before': before,
        'after': after,
        'file_kept': kept,
        'in_ring': in_ring,
        'restart_ring': ring_classes(restarted),
        'restart_apps': list(restarted.get_setting('apps') or []),
    }


@record('failed_builtin_replacement_unsaves')
def failed_builtin_replacement_unsaves():
    reset()
    had_setting = settings().get('apps')
    loaded = 'AlarmApp' in ring_classes()
    try:
        run(apps.push(repl, ALARM_BROKEN.encode(), 'alarm', False))
        raised = None
    except apps.AppsError as e:
        raised = str(e)
    after = list(settings().get('apps') or [])
    in_ring = 'AlarmApp' in ring_classes()
    restarted = wasp.Manager()
    wasp.system = restarted
    restarted.register_defaults()
    restarted._load_settings()
    return {
        'had_setting': had_setting,
        'loaded': loaded,
        'raised': raised is not None,
        'after': after,
        'in_ring': in_ring,
        'restart_ring': ring_classes(restarted),
        'restart_apps': list(restarted.get_setting('apps') or []),
    }


@record('stale_py_removed')
def stale_py_removed():
    reset()
    with open(os.path.join(APPS, 'snake.py'), 'w') as f:
        f.write("class SnakeApp:\n    NAME = 'StalePy'\n")
    run(apps.push(repl, SNAKE_V1.encode(), 'snake', False))
    snakes = [a for a in wasp.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    return {
        'py': os.path.exists(os.path.join(APPS, 'snake.py')),
        'mpy': os.path.exists(os.path.join(APPS, 'snake.mpy')),
        'name': snakes[0].NAME if snakes else None,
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


@record('switch_builtins')
def switch_builtins():
    reset()
    # Both are built into this build: an app, left off, and a watch face
    with open(os.path.join(APPS, 'calculator.mpy'), 'wb') as f:
        f.write(apps.tagged(CALC_UP.encode(), 'calculator', 'mpy',
                            'Upload', 'calc'))
    with open(os.path.join(APPS, 'chrono.py'), 'w') as f:
        f.write(CHRONO_UP)
    cat = run(apps.catalog(repl))
    run(apps.enable_app(repl, cat, 'calculator'))
    cat = run(apps.catalog(repl))
    run(apps.enable_face(repl, cat, 'chrono'))

    restarted = []

    async def no_restart(repl, bootloader=False):
        restarted.append(bootloader)

    real_reset = apps.watch.reset
    apps.watch.reset = no_restart
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cat = run(apps.catalog(repl))
            result = run(apps.switch_to_builtins(repl, cat, yes=True))
    finally:
        apps.watch.reset = real_reset

    entries = settings().get('apps') or []
    report = apps.switch_report(result, settings().get('face'), gc.mem_free())
    prompt = out.getvalue()
    return {
        'prompt': prompt,
        'prompt_width': max(len(l) for l in prompt.splitlines()),
        'report': report,
        'report_width': max(len(l) for l in report.splitlines()),
        'face_setting': settings().get('face'),
        'face_module': type(wasp.system.quick_ring[0]).__module__,
        'apps_entries': entries,
        'calculator_on': 'CalculatorApp' in run(apps.catalog(repl)).ring,
        'calculator_file': os.path.exists(
            os.path.join(APPS, 'calculator.mpy')),
        'chrono_file': os.path.exists(os.path.join(APPS, 'chrono.py')),
        'restarted': restarted,
    }


@record('tagged_upload')
def tagged_upload():
    system = reset()
    probe.loads = []
    body = (b'import icons\nimport waz_probe\nwaz_probe.loads.append(1)\n'
            b'class TapsApp:\n    ON_DEMAND = True\n    NAME = "Taps"\n'
            b'    ICON = icons.bomb\n'
            b'    def foreground(self): pass\n')
    plain = body.replace(b'    ON_DEMAND = True\n', b'')
    # The file the user pushes, outside the flash's import path
    src = os.path.join(FLASH, 'src')
    os.makedirs(src, exist_ok=True)

    def source_file(data):
        path = os.path.join(src, 'taps.py')
        with open(path, 'wb') as f:
            f.write(data)
        return path

    def entry():
        return next(a for a in wasp.system.launcher_ring if a.NAME == 'Taps')
    for source in (False, True):
        path = source_file(body)
        assert apps.declared(path) == ('Taps', 'bomb')
        run(apps.push(repl, body, 'taps', False, source=source,
                      on_demand=apps.declared(path)))
        cat = run(apps.catalog(repl))
        assert 'TapsApp' in cat.ring
        run(apps.disable_app(repl, cat, 'taps'))
        run(apps.enable_app(repl, run(apps.catalog(repl)), 'taps'))
        system = wasp.system = wasp.Manager()
        system.secondary_init()
        assert not probe.loads and entry().CLASS == 'TapsApp'
        assert entry().ICON is icons.bomb
        system.switch(entry())
        assert probe.loads == [1] and system.app.NAME == 'Taps'
        system.switch(system.quick_ring[0])
        assert 'taps' not in sys.modules
        probe.loads.clear()
    path = source_file(plain)
    assert apps.declared(path) is None
    run(apps.push(repl, plain, 'taps', False))
    assert type(entry()).__name__ == 'TapsApp' and probe.loads == [1]
    run(apps.remove(repl, run(apps.catalog(repl)), 'taps', False))
    assert not os.listdir(APPS)
    # A precompiled .mpy has no source: the flag is its fallback
    run(apps.push(repl, CALC_UP.encode(), 'calculator', False,
                  on_demand=('Upload', 'calc')))
    assert any(a.NAME == 'Upload' for a in system.launcher_ring)
    system = wasp.system = wasp.Manager()
    system.secondary_init()
    return {'path': next(a.MODULE for a in system.launcher_ring
                         if getattr(a, 'CLASS', None) == 'CalculatorApp')}


@record('on_demand_builtin')
def on_demand_builtin():
    """A built-in listed on demand: list, on, off, list, restart, no load."""
    import appregistry
    reset()
    old_software = appregistry.software_list
    old_ondemand = appregistry.on_demand_list
    constructed = []
    try:
        class BravoApp():
            ON_DEMAND = True
            NAME = 'Bravo'

            def __init__(self):
                constructed.append(1)
        mod = types.ModuleType('apps.user.bravo')
        mod.BravoApp = BravoApp
        # Set in sys.modules only: register() releases what it imports
        # from the parent package, so there is no attribute to put back
        sys.modules['apps.user.bravo'] = mod
        appregistry.software_list = old_software + (
            ('apps.user.bravo', 'Bravo'),)
        appregistry.on_demand_list = old_ondemand + (
            ('apps.user.bravo.BravoApp', 'BravoApp', 'Bravo',
             'icons.app'),)

        def bravo_members(system=None):
            return [a for a in (system or wasp.system).launcher_ring
                    if (getattr(a, 'CLASS', None)
                        or type(a).__name__) == 'BravoApp']

        rows, _ = run(apps.app_list(repl))
        off_row = [tuple(r[1:]) for r in rows if r[0] == 'bravo']

        run(apps.enable_app(repl, run(apps.catalog(repl)), 'bravo'))
        members = bravo_members()
        on_ring = (len(members) == 1
                   and type(members[0]).__name__ == 'OnDemandEntry')
        on_entries = [e for e in (settings().get('apps') or [])
                      if e.endswith('BravoApp')]
        rows, _ = run(apps.app_list(repl))
        on_row = [tuple(r[1:]) for r in rows if r[0] == 'bravo']

        run(apps.disable_app(repl, run(apps.catalog(repl)), 'bravo'))
        off_again = len(bravo_members())
        off_entries = [e for e in (settings().get('apps') or [])
                       if e.endswith('BravoApp')]

        # On again, then a restart: the entry comes back, still unloaded
        run(apps.enable_app(repl, run(apps.catalog(repl)), 'bravo'))
        restarted = wasp.Manager()
        wasp.system = restarted
        restarted.register_defaults()
        restarted._load_settings()
        members = bravo_members(restarted)
        return {
            'off_row': [list(r) for r in off_row],
            'on_ring': on_ring,
            'on_entries': on_entries,
            'on_row': [list(r) for r in on_row],
            'off_again': off_again,
            'off_entries': off_entries,
            'restart_members': len(members),
            'restart_type': (type(members[0]).__name__
                             if members else None),
            'constructed': list(constructed),
            'restart_apps_setting': restarted._settings.get('apps'),
        }
    finally:
        appregistry.software_list = old_software
        appregistry.on_demand_list = old_ondemand
        sys.modules.pop('apps.user.bravo', None)


print('@@WAZ_JSON_BEGIN@@')
print(json.dumps(results))
print('@@WAZ_JSON_END@@')
'''


@pytest.fixture(scope='module')
def sim(tmp_path_factory):
    """Generate the build files, run the scenarios, return their results."""
    # The generated files the simulator needs; they are gitignored build
    # artefacts, so regenerating them is safe. Always regenerate, so what the
    # scenarios see is the tests' selection of apps, as it is on a fresh
    # checkout and in CI, and not a registry left from an older one. Through
    # make, so that the next firmware build knows to generate its own.
    (REPO / 'wasp' / 'apps' / 'user').mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ['make', 'test-apps', 'PYTHON=' + str(VENV_PY)],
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
    # built in and on (auto-loaded), uploaded and on, a face that is built in
    # and uploaded and in use, both built in and uploaded but off, built in
    # face off. Which of these a name is depends on the tests' wasp.toml, and terminal
    # is a watch face of the default build.
    assert by_name['alarm'] == ('app', 'built in', 'on')
    assert by_name['snake'] == ('app', 'uploaded', 'on')
    assert by_name['terminal'] == ('face', 'both', 'on')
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


def test_off_frees_the_app(sim):
    r = scenario(sim, 'off_frees_the_app')
    assert r['dead_after_off']
    assert not r['in_ring']


def test_replace_frees_old_before_load(sim):
    r = scenario(sim, 'replace_frees_old_before_load')
    assert r['instances'] == 1
    assert r['name'] == 'SnakeProbe'
    assert r['old_alive'] is False


def test_failed_second_face_keeps_its_type(sim):
    r = scenario(sim, 'failed_second_face_keeps_its_type')
    assert r['raised']
    assert r['file_kept']
    assert r['face_now'] == 'TerminalApp'
    assert r['in_memory'] == ['terminal', 'papier']
    assert r['after_restart'] == ['terminal', 'papier']
    assert r['papier'] == ['papier', 'face', 'uploaded', 'off']
    assert r['restart_face'] == 'TerminalApp'


def test_failed_replacement_unsaves(sim):
    r = scenario(sim, 'failed_replacement_unsaves')
    assert r['raised']
    assert 'snake' in r['message'] and 'off' in r['message']
    assert 'apps.snake.SnakeApp' in r['before']
    assert 'apps.snake.SnakeApp' not in r['after']
    assert any(e.endswith('AlarmApp') for e in r['after'])
    assert r['file_kept']
    assert not r['in_ring']
    assert 'SnakeApp' not in r['restart_ring']
    assert 'apps.snake.SnakeApp' not in r['restart_apps']


def test_failed_builtin_replacement_unsaves(sim):
    r = scenario(sim, 'failed_builtin_replacement_unsaves')
    assert r['had_setting'] is None
    assert r['loaded']
    assert r['raised']
    assert not any(e.endswith('.AlarmApp') for e in r['after'])
    assert not r['in_ring']
    assert 'AlarmApp' not in r['restart_ring']
    assert 'TimerApp' in r['restart_ring']


def test_stale_py_removed(sim):
    r = scenario(sim, 'stale_py_removed')
    assert not r['py']
    assert r['mpy']
    assert r['name'] == 'SnakeV1'


def test_switch_moves_the_uploads_to_the_builtin_copies(sim):
    r = scenario(sim, 'switch_builtins')
    assert r['prompt'].startswith('Installed. These uploads are now built in:')
    # The uploaded face is replaced by the built-in one, and saved as such
    assert r['face_setting'] == 'apps.user.chrono.ChronoApp'
    assert r['face_module'] == 'apps.user.chrono'
    # The app was on, stays on, and now names the built-in module
    assert 'apps.user.calculator.CalculatorApp' in r['apps_entries']
    assert not any(e.startswith('apps.calculator.')
                   for e in r['apps_entries'])
    assert r['calculator_on']
    # Both uploads are gone, and the watch was restarted
    assert not r['calculator_file'] and not r['chrono_file']
    assert r['restarted'] == [False]
    assert r['prompt_width'] <= 80 and r['report_width'] <= 80


def test_tagged_upload(sim):
    result = scenario(sim, 'tagged_upload')
    assert result['path'] == 'apps.user.calculator.CalculatorApp'


def test_on_demand_builtin_never_loads(sim):
    r = scenario(sim, 'on_demand_builtin')
    # Listed off before, on after, off again after "wasptool app off"
    assert r['off_row'] == [['app', 'built in', 'off']]
    assert r['on_row'] == [['app', 'built in', 'on']]
    # Enabling left exactly one ring member: an entry, never the app
    assert r['on_ring']
    assert r['on_entries'] == ['apps.user.bravo.BravoApp']
    # Disabling removed the entry and the saved setting
    assert r['off_again'] == 0
    assert r['off_entries'] == []
    # A restart restores the entry, exactly once, still without loading:
    # BravoApp was never constructed at any point in the scenario
    assert r['restart_members'] == 1
    assert r['restart_type'] == 'OnDemandEntry'
    assert r['restart_apps_setting'] is not None
    assert 'apps.user.bravo.BravoApp' in r['restart_apps_setting']
    assert r['constructed'] == []
