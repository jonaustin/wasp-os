# SPDX-License-Identifier: LGPL-3.0-or-later
"""The "wasptool app" commands, host side.

The watch snippets run here against a fake wasp.system and a fake
appregistry, through the same exec harness the raw REPL gives: the
snippets are real code, compiled and run one exec at a time.
"""

import ast
import asyncio
import contextlib
import gc
import io
import json
import os
import sys
import traceback
import types
import weakref

import pytest

from wasptool import apps, ble, cli
from wasptool.repl import ReplError


class SnakeApp:
    NAME = 'Snake'


class BrokenApp:
    NAME = 'Broken'

    def __init__(self):
        raise MemoryError('memory allocation failed, allocating 4096 bytes')


class TerminalApp:
    NAME = 'Terminal'


class AlarmApp:
    NAME = 'Alarm'


class CalculatorApp:
    NAME = 'Calculator'


class ClockApp:
    NAME = 'Clock'


class WeekClockApp:
    NAME = 'WeekClk'


class GameOfLifeApp:
    NAME = 'GameOfLife'


class MemoryClockApp:
    """A built-in face that does not load, as a full flash would leave it."""

    def __init__(self):
        raise MemoryError('memory allocation failed, allocating 4096 bytes')


class ClosedEntry:
    """A launcher ring entry for an app that is not loaded.

    A stand-in for an on-demand entry: a small object that names its
    class, rather than an instance of it.
    """

    def __init__(self, name, icon, cls):
        self.NAME = name
        self.ICON = icon
        self.CLASS = cls


ADDRESS = 'DD:ED:1A:F1:F1:7A'

SOFTWARE = (
    ('apps.user.alarm', 'Alarm'),
    ('apps.user.calculator', 'Calculator'),
)
FACES = (
    ('apps.user.clock', 'Clock'),
    ('apps.user.week_clock', 'Week Clock'),
)

CLASSES = {
    'apps.user.alarm.AlarmApp': AlarmApp,
    'apps.user.calculator.CalculatorApp': CalculatorApp,
    'apps.user.clock.ClockApp': ClockApp,
    'apps.user.week_clock.WeekClockApp': WeekClockApp,
    'apps.snake.SnakeApp': SnakeApp,
    'apps.broken.BrokenApp': BrokenApp,
    'apps.terminal.TerminalApp': TerminalApp,
    'apps.game_of_life.GameOfLifeApp': GameOfLifeApp,
    'apps.user.game_of_life.GameOfLifeApp': GameOfLifeApp,
    'apps.user.terminal.TerminalApp': TerminalApp,
    'apps.user.memory_clock.MemoryClockApp': MemoryClockApp,
}


class FakeSystem:
    """The bits of wasp.system the snippets use, as the firmware has them.

    Uploaded modules load from the apps/ directory the way the firmware's
    import does, so a re-pushed file changes what gets loaded.
    """

    def __init__(self, face='WeekClockApp', ring=()):
        self.launcher_ring = list(ring)
        self.quick_ring = [CLASSES['apps.user.week_clock.WeekClockApp']()]
        self.app = self.quick_ring[0]
        self._settings = {}

    def _load(self, path):
        cls = CLASSES.get(path)
        parts = path.split('.')
        if len(parts) == 3 and parts[0] == 'apps':
            stem, name = parts[1], parts[2]
            # A .py is looked for first, as the watch's import does
            for variant in (f'apps/{stem}.py', f'apps/{stem}.mpy'):
                try:
                    with open(variant) as f:
                        source = f.read()
                except OSError:
                    continue
                ns = {}
                exec(compile(source, variant, 'exec'), ns)
                if name in ns:
                    return ns[name]
        return cls

    def register(self, app, quick_ring=False, watch_face=False,
                 no_except=False):
        if isinstance(app, str):
            cls = self._load(app)
            try:
                if cls is None:
                    raise ImportError(app)
                inst = cls()
            except Exception as e:
                if not no_except:
                    raise
                # The firmware prints it with sys.print_exception
                print(f'{type(e).__name__}: {e}')
                return
        else:
            inst = app
        if watch_face:
            self.quick_ring[0] = inst
        elif quick_ring:
            self.quick_ring.append(inst)
        else:
            self.launcher_ring.append(inst)
            self.launcher_ring.sort(key=lambda a: a.NAME)

    def get_setting(self, name, default=None):
        return self._settings.get(name, default)

    def save_settings(self, **changes):
        settings = dict(self._settings)
        settings.update(changes)
        if settings == self._settings:
            return
        with open('settings.json', 'w') as f:
            json.dump(settings, f)
        self._settings = settings

    def switch(self, app):
        self.app = app


class SimRepl:
    """Runs the snippets the way the raw REPL does: one exec at a time,
    sharing a namespace, and raises what the watch would raise."""

    def __init__(self):
        self.ns = {}
        self.codes = []

    async def exec(self, code, timeout=10.0):
        if isinstance(code, str):
            code = code.encode()
        self.codes.append(code)
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                exec(compile(code.decode(), '<watch>', 'exec'), self.ns)
        except BaseException:
            err.write(traceback.format_exc())
        if err.getvalue():
            raise ReplError(err.getvalue())
        return out.getvalue()


@pytest.fixture
def watch(monkeypatch, tmp_path):
    """A fake watch: wasp, appregistry and gc stubbed, a temp /flash."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'apps').mkdir()
    system = FakeSystem()
    wasp = types.ModuleType('wasp')
    wasp.system = system
    appregistry = types.ModuleType('appregistry')
    appregistry.software_list = SOFTWARE
    appregistry.faces_list = FACES
    monkeypatch.setitem(sys.modules, 'wasp', wasp)
    monkeypatch.setitem(sys.modules, 'appregistry', appregistry)
    monkeypatch.setattr('gc.mem_free', lambda: 18842, raising=False)
    monkeypatch.setattr(apps, 'RELEASE', 'print("1.24.0")\n')

    repl = SimRepl()
    sessions = []

    @contextlib.asynccontextmanager
    async def session(args, resume=True):
        sessions.append(args)
        yield repl

    monkeypatch.setattr(cli, 'session', session)

    def run(*argv):
        with pytest.raises(SystemExit) as e:
            cli.main(list(argv))
        return e.value.code

    return types.SimpleNamespace(run=run, repl=repl, system=system,
                                 sessions=sessions, tmp=tmp_path,
                                 registry=appregistry)


@pytest.fixture
def switching(watch, monkeypatch):
    """"wasptool app switch" against the fake watch: its restart and its
    second connection are recorded, and the watch can be made unreachable
    after it.
    """
    restarted = []
    connects = []
    state = types.SimpleNamespace(back=True)

    async def reset(repl, bootloader=False):
        restarted.append(bootloader)
    monkeypatch.setattr(apps.watch, 'reset', reset)

    @contextlib.asynccontextmanager
    async def console(args, wait=None):
        connects.append(args)
        if len(connects) > 1 and not state.back:
            raise ble.NotFound('the watch has not come back')
        # As the real one does: the watch this run switched
        args.device = args.device or ADDRESS
        yield watch.repl

    monkeypatch.setattr(cli, '_switch_console', console)

    def builtin(name, label, faces=True):
        """Add a name to the firmware the watch reports as running."""
        if faces:
            watch.registry.faces_list = list(watch.registry.faces_list) \
                + [(f'apps.user.{name}', label)]
        else:
            watch.registry.software_list = list(watch.registry.software_list) \
                + [(f'apps.user.{name}', label)]

    return types.SimpleNamespace(watch=watch, run=watch.run,
                                 restarted=restarted, connects=connects,
                                 state=state, builtin=builtin,
                                 tmp=watch.tmp)


def fake_mpy_cross(tmp_path, version='1.24.0'):
    """An mpy-cross stand-in: reports a version, compiles by copying."""
    script = tmp_path / 'mpy-cross'
    script.write_text(
        '#!/bin/sh\n'
        f'if [ "$1" = "--version" ]; then echo "mpy-cross v{version}"; '
        'exit 0; fi\n'
        'out=""; src=""\n'
        'while [ $# -gt 0 ]; do\n'
        '    case "$1" in\n'
        '        -o) out="$2"; shift 2 ;;\n'
        '        *) src="$1"; shift ;;\n'
        '    esac\n'
        'done\n'
        'cp "$src" "$out"\n')
    script.chmod(0o755)
    return str(script)


def test_class_names():
    assert apps.class_name('snake') == 'SnakeApp'
    assert apps.class_name('game_of_life') == 'GameOfLifeApp'
    assert apps.class_name('week_clock') == 'WeekClockApp'
    assert apps.class_name('clock_24') == 'Clock24App'


def test_type_of():
    assert apps.type_of('watch_faces/terminal.py', False, False)
    assert not apps.type_of('apps/snake.py', False, False)
    assert not apps.type_of('snake.mpy', False, False)
    assert apps.type_of('apps/terminal.py', True, False)
    assert not apps.type_of('watch_faces/snake.py', False, True)


def test_find_mpy_cross_order(monkeypatch, tmp_path):
    monkeypatch.setattr(apps, 'REPO_ROOT', tmp_path)
    monkeypatch.setattr('shutil.which', lambda name: '/usr/bin/mpy-cross')
    assert apps.find_mpy_cross() == '/usr/bin/mpy-cross'
    (tmp_path / 'micropython' / 'mpy-cross' / 'build').mkdir(parents=True)
    built = tmp_path / 'micropython' / 'mpy-cross' / 'build' / 'mpy-cross'
    built.write_text('#!/bin/sh\n')
    assert apps.find_mpy_cross() == str(built)
    option = fake_mpy_cross(tmp_path)
    assert apps.find_mpy_cross(option) == option
    with pytest.raises(apps.AppsError):
        apps.find_mpy_cross(str(tmp_path / 'nope'))


def test_version_check():
    apps.check_version('mpy-cross v1.24.0', '1.24.0')
    apps.check_version('mpy-cross v1.24.1', '1.24.0')
    apps.check_version('', '1.24.0')
    apps.check_version('mpy-cross v1.24.0', '')
    with pytest.raises(apps.AppsError) as e:
        apps.check_version('mpy-cross v1.20.0', '1.24.0')
    assert '1.20.0' in str(e.value) and '1.24.0' in str(e.value)


def test_read_and_compile_needs_a_compiler(monkeypatch, tmp_path):
    monkeypatch.setattr(apps, 'REPO_ROOT', tmp_path)
    monkeypatch.setattr('shutil.which', lambda name: None)
    src = tmp_path / 'myapp.py'
    src.write_text('class MyAppApp():\n    NAME = "My"\n')
    with pytest.raises(apps.AppsError) as e:
        apps.read_and_compile(src)
    assert 'mpy-cross' in str(e.value)
    # A .mpy needs no compiler
    mpy = tmp_path / 'myapp.mpy'
    mpy.write_bytes(b'\x00')
    assert apps.read_and_compile(mpy) == ('myapp', b'\x00', None)
    bad = tmp_path / 'myapp.txt'
    bad.write_text('x')
    with pytest.raises(apps.AppsError):
        apps.read_and_compile(bad)


def test_missing_compiler_message(watch, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(apps, 'REPO_ROOT', tmp_path)
    monkeypatch.setattr('shutil.which', lambda name: None)
    src = tmp_path / 'myapp.py'
    src.write_text('class MyAppApp():\n    NAME = "My"\n')
    assert watch.run('app', 'push', str(src)) == 1
    err = capsys.readouterr().err
    assert 'mpy-cross' in err and 'build' in err
    # Nothing uploaded, and no connection attempted
    assert not watch.sessions
    assert not list((tmp_path / 'apps').iterdir())


def test_version_mismatch_aborts_before_uploading(watch, tmp_path, capsys):
    mpy = fake_mpy_cross(tmp_path, '1.20.0')
    src = tmp_path / 'myapp.py'
    src.write_text('class MyAppApp():\n    NAME = "My"\n')
    # The fake watch runs 1.24.0 (apps.RELEASE is stubbed in the fixture)
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 1
    err = capsys.readouterr().err
    assert '1.20.0' in err and '1.24.0' in err
    assert not list((tmp_path / 'apps').iterdir())


def test_list_layout_and_widths():
    rows = [('calculator', 'app', 'built in', 'off'),
            ('snake', 'app', 'uploaded', 'on'),
            ('terminal', 'face', 'uploaded', 'on'),
            ('week_clock', 'face', 'built in', 'off')]
    out = apps.format_list(rows, 18842)
    assert out == (
        'NAME            TYPE   SOURCE      STATE\n'
        'calculator      app    built in    off\n'
        'snake           app    uploaded    on\n'
        'terminal        face   uploaded    on\n'
        'week_clock      face   built in    off\n'
        '\n'
        'RAM free: 18.4 KB')
    assert all(len(line) <= 80 for line in out.splitlines())
    # A long name widens the column, never wraps
    out = apps.format_list([('a_very_long_uploaded_app_name', 'app',
                             'uploaded', 'off')], 20480)
    assert all(len(line) <= 80 for line in out.splitlines())


def test_list_shows_built_in_uploaded_both_and_states(watch, capsys):
    (watch.tmp / 'apps' / 'snake.mpy').write_bytes(b'x')
    (watch.tmp / 'apps' / 'calculator.mpy').write_bytes(b'x')
    (watch.tmp / 'apps' / 'terminal.mpy').write_bytes(b'x')
    watch.system.register('apps.user.alarm.AlarmApp')
    watch.system.quick_ring[0] = CLASSES['apps.terminal.TerminalApp']()
    watch.system.app = watch.system.quick_ring[0]
    watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    watch.system._settings['wasptool_faces'] = ['terminal']
    # The plain "app" is the list command
    assert watch.run('app') == 0
    out = capsys.readouterr().out
    assert 'alarm           app    built in    on\n' in out
    assert 'calculator      app    both        off\n' in out
    assert 'snake           app    uploaded    off\n' in out
    assert 'terminal        face   uploaded    on\n' in out
    assert 'week_clock      face   built in    off\n' in out


def test_list_output(watch, capsys):
    (watch.tmp / 'apps' / 'snake.mpy').write_bytes(b'x')
    (watch.tmp / 'apps' / 'calculator.mpy').write_bytes(b'x')
    (watch.tmp / 'apps' / 'terminal.mpy').write_bytes(b'x')
    watch.system.register('apps.user.alarm.AlarmApp')
    watch.system.quick_ring[0] = CLASSES['apps.terminal.TerminalApp']()
    watch.system.app = watch.system.quick_ring[0]
    watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    watch.system._settings['wasptool_faces'] = ['terminal']
    assert watch.run('app', 'list') == 0
    out = capsys.readouterr().out
    assert out == (
        'NAME            TYPE   SOURCE      STATE\n'
        'alarm           app    built in    on\n'
        'calculator      app    both        off\n'
        'clock           face   built in    off\n'
        'snake           app    uploaded    off\n'
        'terminal        face   uploaded    on\n'
        'week_clock      face   built in    off\n'
        '\n'
        'RAM free: 18.4 KB\n')


def test_push_removes_a_stale_py(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    # An old .py left on the watch would be imported before the upload
    (tmp_path / 'apps' / 'snake.py').write_text(
        "class SnakeApp:\n    NAME = 'OldPy'\n")
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'SnakeV1'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    snakes = [a for a in watch.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    assert snakes[0].NAME == 'SnakeV1'
    assert not (tmp_path / 'apps' / 'snake.py').exists()
    assert (tmp_path / 'apps' / 'snake.mpy').exists()


def test_snippets_work_without_get_setting(watch, tmp_path, monkeypatch):
    # Firmware 0.5 has _settings but not Manager.get_setting().
    monkeypatch.delattr(FakeSystem, 'get_setting')
    (watch.tmp / 'apps' / 'terminal.mpy').write_bytes(b'x')
    assert watch.run('app', 'list') == 0

    mpy = fake_mpy_cross(tmp_path)
    face = tmp_path / 'terminal.py'
    face.write_bytes(b"class TerminalApp:\n    NAME = 'Terminal'\n")
    assert watch.run('app', 'push', str(face), '--face',
                     '--mpy-cross', mpy) == 0

    # Pushing the same upload as an app exercises _forget_face too.
    app = tmp_path / 'terminal.py'
    assert watch.run('app', 'push', str(app), '--app',
                     '--mpy-cross', mpy) == 0
    assert watch.system._settings['face'] == 'apps.terminal.TerminalApp'
    assert watch.system._settings['wasptool_faces'] == []
    assert watch.system._settings['apps'] == ['apps.terminal.TerminalApp']


def test_push_app(watch, tmp_path, capsys):
    src = tmp_path / 'snake.py'
    source = b"class SnakeApp:\n    NAME = 'Snake'\n"
    src.write_bytes(source)
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    out = capsys.readouterr().out
    assert out == 'apps/snake.mpy is on\n'
    assert (tmp_path / 'apps' / 'snake.mpy').read_bytes() == source
    assert watch.system.get_setting('apps') == ['apps.snake.SnakeApp']
    assert [a.NAME for a in watch.system.launcher_ring] == ['Snake']


TAPS = (b'import icons\n\nclass TapsApp():\n'
        b'    ON_DEMAND = True\n    NAME = "Taps"\n    ICON = icons.torch\n')


def test_a_declared_upload_is_tagged_on_old_firmware(
        watch, tmp_path, capsys, monkeypatch):
    # The fake watch runs the source to find the class; the record itself
    # is read from the parsed tree, never from a running module.
    monkeypatch.setitem(sys.modules, 'icons',
                        types.SimpleNamespace(torch=(1,), app=(1,)))
    src = tmp_path / 'taps.py'
    src.write_bytes(TAPS)
    args = ('app', 'push', str(src))
    assert watch.run(*args, '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    assert capsys.readouterr().out == 'apps/taps.mpy is on\n'
    assert watch.system.launcher_ring[0].NAME == 'Taps'
    assert (tmp_path / 'apps/taps.mpy').read_bytes() == apps.tagged(
        TAPS, 'taps', 'mpy', 'Taps', 'torch')
    assert watch.run(*args, '--source') == 0
    assert capsys.readouterr().out == 'apps/taps.py is on\n'
    assert not (tmp_path / 'apps/taps.mpy').exists()
    assert (tmp_path / 'apps/taps.py').read_bytes().endswith(
        b'|py|apps.taps.TapsApp|Taps|torch\n')
    # The flag is only for a .mpy, which has no source to read
    assert watch.run(*args, '--on-demand', 'Taps', 'torch') == 1
    assert 'ON_DEMAND = True' in capsys.readouterr().err
    assert watch.run('app', 'off', 'taps') == 0
    assert watch.run('app', 'on', 'taps') == 0
    assert watch.run('app', 'rm', 'taps') == 0
    assert not list((tmp_path / 'apps').iterdir())


def test_the_flag_still_tags_a_precompiled_mpy(watch, tmp_path, capsys):
    src = tmp_path / 'taps.mpy'
    src.write_bytes(b'class TapsApp():\n    NAME = "Taps"\n')
    assert watch.run('app', 'push', str(src), '--on-demand', 'Taps',
                     'bomb') == 0
    assert capsys.readouterr().out == 'apps/taps.mpy is on\n'
    assert (tmp_path / 'apps/taps.mpy').read_bytes().endswith(
        b'|Taps|bomb\n')


def test_without_opt_in_the_upload_stays_resident(watch, tmp_path, capsys):
    src = tmp_path / 'taps.py'
    src.write_bytes(b'class TapsApp():\n    NAME = "Taps"\n'
                    b'    ON_DEMAND = False\n')
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    assert capsys.readouterr().out == 'apps/taps.mpy is on\n'
    assert b'#wasp1|' not in (tmp_path / 'apps/taps.mpy').read_bytes()


@pytest.mark.parametrize('body,why', [
    (b'class TapsApp():\n    ON_DEMAND = True\n    NAME = n + 1\n', 'NAME'),
    (b'class TapsApp():\n    ON_DEMAND = True\n    NAME = "Taps"\n'
     b'    ICON = myicons.app\n', 'ICON'),
    (b'class TapsApp():\n    ON_DEMAND = True\n    NAME = "Taps"\n'
     b'    ICON = icons.nosuch\n', 'nosuch'),
    (b'class TapsApp():\n    ON_DEMAND = True\n    NAME = "Taps"\n'
     b'    ICON = (1, 2)\n', 'icons.<name>'),
    (b'class HelloApp():\n    ON_DEMAND = True\n    NAME = "Taps"\n',
     'must be called TapsApp'),
    (b'class TapsApp():\n    ON_DEMAND = True\n    NAME = "Taps"\n'
     b'    ICON = icons.app\n    def x(:\n', 'invalid syntax'),
])
def test_a_bad_declaration_is_refused_before_uploading(watch, tmp_path, capsys,
                                                       body, why):
    src = tmp_path / 'taps.py'
    src.write_bytes(body)
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 1
    assert why in capsys.readouterr().err
    assert not list((tmp_path / 'apps').iterdir())
    assert not watch.sessions


def test_a_long_name_is_refused(watch, tmp_path, capsys):
    src = tmp_path / 'taps.py'
    src.write_bytes(b'class TapsApp():\n    ON_DEMAND = True\n'
                    b'    NAME = "A very long name"\n')
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 1
    assert 'NAME' in capsys.readouterr().err
    assert not watch.sessions


def test_outside_the_repository_nothing_is_guessed(
        watch, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(apps, 'REPO_ROOT', tmp_path / 'elsewhere')
    src = tmp_path / 'taps.py'
    src.write_bytes(TAPS)
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 1
    assert 'repository' in capsys.readouterr().err
    src.write_bytes(b'class TapsApp():\n    NAME = "Taps"\n')
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    assert b'#wasp1|' not in (tmp_path / 'apps/taps.mpy').read_bytes()


@pytest.mark.parametrize('stem,extra', [('timer', []), ('paper', ['--face']),
                                        ('clock', []), ('heart', [])])
def test_resident_uploads_rejected(watch, tmp_path, stem, extra):
    src = tmp_path / (stem + '.mpy')
    src.write_bytes(b'untouched')
    assert watch.run('app', 'push', str(src), '--on-demand', 'Test', 'app',
                     *extra) == 1
    assert not list((tmp_path / 'apps').iterdir())
    assert not watch.system._settings


@pytest.mark.parametrize('failure', ['short', 'rename', 'collision'])
def test_incomplete_push(watch, tmp_path, monkeypatch, failure):
    src = tmp_path / 'taps.mpy'
    src.write_bytes(b'new code')
    dest = tmp_path / 'apps/taps.mpy'
    dest.write_bytes(b'last good')
    watch.system.save_settings(apps=['apps.taps.TapsApp'], units='metric')
    settings = (tmp_path / 'settings.json').read_bytes()
    unrelated = tmp_path / 'apps/.push-other'
    unrelated.write_bytes(b'mine')
    if failure == 'short':
        async def short(repl, data, path, progress):
            with open(path, 'wb') as f:
                f.write(data[:-1])
        monkeypatch.setattr(apps.watch, 'push', short)
    elif failure == 'rename':
        def fail(*args):
            raise OSError(28, 'full')
        monkeypatch.setattr(apps.os, 'rename', fail)
    else:
        monkeypatch.setattr(apps.secrets, 'token_hex', lambda n: 'other')
    assert watch.run('app', 'push', str(src), '--on-demand', 'Taps',
                     'app') == 1
    assert (tmp_path / 'settings.json').read_bytes() == settings
    assert dest.read_bytes() == b'last good'
    assert unrelated.read_bytes() == b'mine'
    assert set(dest.parent.iterdir()) == {unrelated, dest}


def test_push_face(watch, tmp_path):
    src = tmp_path / 'watch_faces' / 'terminal.py'
    src.parent.mkdir()
    src.write_bytes(b"class TerminalApp:\n    NAME = 'Terminal'\n")
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    face = watch.system.quick_ring[0]
    assert type(face).__name__ == 'TerminalApp' and face.NAME == 'Terminal'
    assert watch.system.get_setting('face') == 'apps.terminal.TerminalApp'
    assert watch.system.get_setting('wasptool_faces') == ['terminal']


def test_second_face_record_is_saved(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    first = tmp_path / 'watch_faces' / 'terminal.py'
    first.parent.mkdir()
    first.write_bytes(b"class TerminalApp:\n    NAME = 'Terminal'\n")
    assert watch.run('app', 'push', str(first), '--mpy-cross', mpy) == 0
    # The second face fails to load: the file and its type are kept
    second = tmp_path / 'watch_faces' / 'papier.py'
    second.write_bytes(b"class PapierApp:\n    def __init__(self):\n"
                       b"        raise MemoryError()\n")
    assert watch.run('app', 'push', str(second), '--mpy-cross', mpy) == 1
    assert (tmp_path / 'apps' / 'papier.mpy').exists()
    saved = json.loads((tmp_path / 'settings.json').read_text())
    assert saved['wasptool_faces'] == ['terminal', 'papier']
    assert saved.get('face') == 'apps.terminal.TerminalApp'
    assert type(watch.system.quick_ring[0]).__name__ == 'TerminalApp'


def test_push_app_forgets_a_face_record(watch, tmp_path):
    watch.system._settings['wasptool_faces'] = ['snake']
    src = tmp_path / 'snake.py'
    src.write_bytes(b'class SnakeApp:\n    NAME = "Snake"\n')
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(tmp_path)) == 0
    assert watch.system.get_setting('wasptool_faces') == []


def test_push_replaces_a_loaded_copy(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'v1'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    src.write_bytes(b"class SnakeApp:\n    NAME = 'v2'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    snakes = [a for a in watch.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    assert len(snakes) == 1 and snakes[0].NAME == 'v2'
    assert watch.system.get_setting('apps') == ['apps.snake.SnakeApp']


def test_on_is_idempotent(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b'class SnakeApp:\n    NAME = "Snake"\n')
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    assert watch.run('app', 'on', 'snake') == 0
    assert watch.run('app', 'on', 'snake') == 0
    snakes = [a for a in watch.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    assert len(snakes) == 1
    assert watch.system.get_setting('apps') == ['apps.snake.SnakeApp']


def test_first_save_keeps_the_other_enabled_apps(watch):
    watch.system.register('apps.user.alarm.AlarmApp')
    src = watch.tmp / 'snake.py'
    src.write_bytes(b'class SnakeApp:\n    NAME = "Snake"\n')
    assert watch.run('app', 'push', str(src),
                     '--mpy-cross', fake_mpy_cross(watch.tmp)) == 0
    entries = watch.system.get_setting('apps')
    assert 'apps.snake.SnakeApp' in entries
    assert 'apps.user.alarm.AlarmApp' in entries
    # System apps are not in the setting, as in the Software app's save
    assert not any(e.endswith(('StepCounterApp', 'SettingsApp', 'SoftwareApp',
                               'AboutApp')) for e in entries)


def test_off_and_on(watch, tmp_path, capsys):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b'class SnakeApp:\n    NAME = "Snake"\n')
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    capsys.readouterr()
    assert watch.run('app', 'off', 'snake') == 0
    assert capsys.readouterr().out == 'snake is off\n'
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'SnakeApp']
    assert watch.system.get_setting('apps') == []
    # An app that is not loaded and not in the setting: off keeps it that way
    assert watch.run('app', 'off', 'snake') == 0
    assert watch.run('app', 'on', 'snake') == 0
    assert len([a for a in watch.system.launcher_ring
                if type(a).__name__ == 'SnakeApp']) == 1


def push_snake(watch, tmp_path):
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'Snake'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross',
                     fake_mpy_cross(tmp_path)) == 0


def close_snake(watch):
    """The loaded snake, in the ring as an entry that is not loaded."""
    entry = ClosedEntry('Snake', 0, 'SnakeApp')
    watch.system.launcher_ring = [entry]
    return entry


def test_list_shows_an_app_that_is_not_loaded_as_on(watch, tmp_path, capsys):
    push_snake(watch, tmp_path)
    close_snake(watch)
    assert watch.run('app', 'list') == 0
    assert 'snake           app    uploaded    on\n' \
        in capsys.readouterr().out


def test_off_turns_off_an_app_that_is_not_loaded(watch, tmp_path):
    push_snake(watch, tmp_path)
    entry = close_snake(watch)
    assert watch.run('app', 'off', 'snake') == 0
    assert entry not in watch.system.launcher_ring
    assert watch.system.get_setting('apps') == []


def test_on_replaces_an_entry_that_is_not_loaded(watch, tmp_path):
    push_snake(watch, tmp_path)
    entry = close_snake(watch)
    assert watch.run('app', 'on', 'snake') == 0
    ring = watch.system.launcher_ring
    # The entry is gone, and the app is loaded once rather than twice
    assert entry not in ring
    assert len(ring) == 1 and type(ring[0]).__name__ == 'SnakeApp'
    assert watch.system.get_setting('apps') == ['apps.snake.SnakeApp']
    # The ring the watch reports names the app, once
    reported = ast.literal_eval(asyncio.run(watch.repl.exec(apps.STATE)))[0]
    assert reported == ['SnakeApp']


def test_off_frees_the_loaded_app(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'Snake'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    snake = [a for a in watch.system.launcher_ring
             if type(a).__name__ == 'SnakeApp'][0]
    ref = weakref.ref(snake)
    del snake
    assert watch.run('app', 'off', 'snake') == 0
    gc.collect()
    assert ref() is None


def test_replace_frees_the_old_copy_first(watch, tmp_path, monkeypatch):
    mpy = fake_mpy_cross(tmp_path)
    probe = types.ModuleType('waz_probe')
    monkeypatch.setitem(sys.modules, 'waz_probe', probe)
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'SnakeV1'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    snake = [a for a in watch.system.launcher_ring
             if type(a).__name__ == 'SnakeApp'][0]
    probe.ref = weakref.ref(snake)
    probe.old_alive = None
    del snake
    src.write_bytes(
        b"class SnakeApp:\n"
        b"    NAME = 'SnakeV2'\n"
        b"    def __init__(self):\n"
        b"        import waz_probe\n"
        b"        waz_probe.old_alive = waz_probe.ref() is not None\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    snakes = [a for a in watch.system.launcher_ring
              if type(a).__name__ == 'SnakeApp']
    assert len(snakes) == 1 and snakes[0].NAME == 'SnakeV2'
    assert probe.old_alive is False


def test_off_keeps_an_autoloaded_builtin_off(watch):
    # The alarm app is auto-loaded at boot: the first save must write the
    # setting without it, or the restart brings it back
    watch.system.register('apps.user.alarm.AlarmApp')
    assert watch.run('app', 'off', 'alarm') == 0
    entries = watch.system.get_setting('apps')
    assert entries == []
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'AlarmApp']


def test_rm_uploaded(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b'class SnakeApp:\n    NAME = "Snake"\n')
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    assert watch.run('app', 'rm', 'snake') == 0
    assert not (tmp_path / 'apps' / 'snake.mpy').exists()
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'SnakeApp']
    assert watch.system.get_setting('apps') == []


def test_rm_removes_both_variants(watch, tmp_path):
    (watch.tmp / 'apps' / 'snake.mpy').write_bytes(b'x')
    (watch.tmp / 'apps' / 'snake.py').write_bytes(b'x')
    assert watch.run('app', 'rm', 'snake') == 0
    assert not (watch.tmp / 'apps' / 'snake.mpy').exists()
    assert not (watch.tmp / 'apps' / 'snake.py').exists()


def test_rm_refuses_a_builtin_only_app(watch, capsys):
    assert watch.run('app', 'rm', 'alarm') == 1
    err = capsys.readouterr().err
    assert 'built in' in err and 'off' in err


def test_off_refuses_a_face(watch, capsys):
    (watch.tmp / 'apps' / 'terminal.mpy').write_bytes(b'x')
    watch.system.quick_ring[0] = CLASSES['apps.terminal.TerminalApp']()
    watch.system.app = watch.system.quick_ring[0]
    watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    watch.system._settings['wasptool_faces'] = ['terminal']
    assert watch.run('app', 'off', 'terminal') == 1
    err = capsys.readouterr().err
    assert 'watch face' in err and 'app on' in err


def test_unknown_name_lists_the_names(watch, capsys):
    assert watch.run('app', 'on', 'nosuch') == 1
    err = capsys.readouterr().err
    assert 'nosuch' in err and 'alarm' in err and 'week_clock' in err


def test_failed_load_leaves_it_off_and_unsaved(watch, tmp_path, capsys):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'broken.py'
    src.write_bytes(b'class BrokenApp():\n    def __init__(self):\n'
                    b'        raise MemoryError()\n')
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 1
    err = capsys.readouterr().err
    assert 'broken' in err and 'MemoryError' in err
    # The file is kept, the app is off and unsaved
    assert (tmp_path / 'apps' / 'broken.mpy').exists()
    assert watch.system.get_setting('apps') is None
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'BrokenApp']


def test_failed_replacement_unsaves_the_app(watch, tmp_path, capsys):
    mpy = fake_mpy_cross(tmp_path)
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'SnakeV1'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    src.write_bytes(b"class SnakeApp:\n"
                    b"    def __init__(self):\n"
                    b"        raise MemoryError()\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 1
    err = capsys.readouterr().err
    assert 'snake' in err and 'MemoryError' in err
    assert 'keeps what it had' not in err
    entries = watch.system.get_setting('apps')
    assert 'apps.snake.SnakeApp' not in entries
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'SnakeApp']
    assert (tmp_path / 'apps' / 'snake.mpy').exists()


def test_failed_replacement_keeps_the_other_apps(watch, tmp_path):
    mpy = fake_mpy_cross(tmp_path)
    watch.system.register('apps.user.alarm.AlarmApp')
    src = tmp_path / 'snake.py'
    src.write_bytes(b"class SnakeApp:\n    NAME = 'SnakeV1'\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 0
    src.write_bytes(b"class SnakeApp:\n"
                    b"    def __init__(self):\n"
                    b"        raise MemoryError()\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 1
    entries = watch.system.get_setting('apps')
    assert entries == ['apps.user.alarm.AlarmApp']
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'SnakeApp']
    assert [a for a in watch.system.launcher_ring
            if type(a).__name__ == 'AlarmApp']


def test_failed_load_of_a_loaded_builtin_unsaves_it(watch, tmp_path):
    # No apps setting yet, alarm loaded at boot: a failed push must save
    # the setting without it, or the restart brings it back
    mpy = fake_mpy_cross(tmp_path)
    watch.system.register('apps.user.alarm.AlarmApp')
    src = tmp_path / 'alarm.py'
    src.write_bytes(b"class AlarmApp:\n"
                    b"    def __init__(self):\n"
                    b"        raise MemoryError()\n")
    assert watch.run('app', 'push', str(src), '--mpy-cross', mpy) == 1
    assert watch.system.get_setting('apps') == []
    assert not [a for a in watch.system.launcher_ring
                if type(a).__name__ == 'AlarmApp']


def test_face_state_with_digits_in_the_name():
    # clock_24 gives Clock24App: the state is matched by class name
    cat = apps.Catalog(
        [('apps.user.alarm', 'Alarm')],
        [('apps.user.clock', 'Clock')],
        ['clock_24'],
        ['AlarmApp'],
        'Clock24App',
        'apps.clock_24.Clock24App',
        None,
        ['clock_24'])
    rows = {r[0]: r for r in cat.rows()}
    assert rows['clock_24'] == ('clock_24', 'face', 'uploaded', 'on')
    assert cat.is_face('clock_24')


def test_uploaded_reads_one_entry_per_exec(monkeypatch):
    entries = [('a.py', 0x4000, 0), ('b.mpy', 0x4000, 0), ('c.txt', 0x4000, 0)]
    pulled = []

    def fake_ilistdir(path):
        assert path == 'apps'

        def gen():
            for entry in entries:
                pulled.append(entry)
                yield entry
        return gen()

    def no_listdir(name):
        raise AssertionError('os.listdir must not be used on the watch')

    monkeypatch.setattr(os, 'ilistdir', fake_ilistdir, raising=False)
    monkeypatch.setattr(os, 'listdir', no_listdir)
    repl = SimRepl()
    assert asyncio.run(apps._uploaded(repl)) == {'a', 'b'}
    assert len(pulled) == 3
    # One entry per exec: the loop snippet stays small
    loop_execs = [c for c in repl.codes if c == apps.DIR_NEXT.encode()]
    assert len(loop_execs) == 4  # three entries plus the StopIteration
    assert len(apps.DIR_NEXT.encode()) < 300


def test_uploaded_falls_back_to_listdir(monkeypatch):
    monkeypatch.delattr(os, 'ilistdir', raising=False)
    monkeypatch.setattr(os, 'listdir', lambda path: ['x.py', 'y.mpy', 'z'])
    repl = SimRepl()
    assert asyncio.run(apps._uploaded(repl)) == {'x', 'y'}


def test_uploaded_without_an_apps_dir(monkeypatch):
    def no_dir(path):
        raise OSError('no such directory')
    monkeypatch.setattr(os, 'ilistdir', no_dir, raising=False)
    repl = SimRepl()
    assert asyncio.run(apps._uploaded(repl)) == set()


# The switch step: uploads the firmware now has built in, moved to the
# built-in copies and deleted.

def uploaded_face(tmp, name='terminal'):
    (tmp / 'apps' / f'{name}.mpy').write_bytes(b'x')


def test_switch_prompt_layout():
    cat = apps.Catalog(SOFTWARE, FACES, ['terminal', 'game_of_life'],
                       [], 'TerminalApp', 'apps.terminal.TerminalApp',
                       None, ['terminal'])
    assert apps.switch_prompt(cat, [('game_of_life', False),
                                    ('terminal', True)]) == (
        'Installed. These uploads are now built in:\n'
        '  game_of_life   off\n'
        '  terminal       in use as your watch face')


def test_switch_prompt_fits_80_columns():
    names = ['a_very_long_uploaded_face_name', 'another_long_uploaded_face']
    cat = apps.Catalog(SOFTWARE, FACES, names,
                       [], 'TerminalApp', None, None, [])
    out = apps.switch_prompt(cat, [(n, True) for n in names])
    assert all(len(line) <= 80 for line in out.splitlines())


def test_switch_moves_the_face_and_deletes_the_uploads(switching, capsys):
    switching.builtin('terminal', 'Terminal')
    switching.builtin('game_of_life', 'Game Of Life', faces=False)
    tmp = switching.tmp
    uploaded_face(tmp)
    (tmp / 'apps' / 'game_of_life.mpy').write_bytes(b'x')
    switching.watch.system.quick_ring[0] = \
        CLASSES['apps.terminal.TerminalApp']()
    switching.watch.system.app = switching.watch.system.quick_ring[0]
    switching.watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    switching.watch.system._settings['wasptool_faces'] = ['terminal']

    assert switching.run('app', 'switch', '--yes') == 0
    out = capsys.readouterr().out
    # --yes answers the question, so it is not asked
    assert out == (
        'Installed. These uploads are now built in:\n'
        '  game_of_life   off\n'
        '  terminal       in use as your watch face\n'
        'Watch face   terminal (built in)\n'
        'Deleted      game_of_life, terminal\n'
        'RAM free     18 KB\n'
    )
    assert all(len(line) <= 80 for line in out.splitlines())
    # The built-in copy is the face now, saved before anything was deleted
    assert switching.watch.system.get_setting(
        'face') == 'apps.user.terminal.TerminalApp'
    assert type(switching.watch.system.quick_ring[0]).__name__ == 'TerminalApp'
    # Game of Life was off and is still off, and the uploads are gone
    assert switching.watch.system.get_setting('apps') is None
    assert not (tmp / 'apps' / 'terminal.mpy').exists()
    assert not (tmp / 'apps' / 'game_of_life.mpy').exists()
    assert switching.restarted == [False]
    # The result was read from the watch that was switched
    assert [c.device for c in switching.connects] == [ADDRESS, ADDRESS]


def test_switch_report_and_the_watch_not_back(switching, capsys):
    switching.builtin('terminal', 'Terminal')
    uploaded_face(switching.tmp)
    switching.watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    switching.state.back = False
    assert switching.run('app', 'switch', '--yes') == 0
    out = capsys.readouterr().out
    assert 'Watch face   terminal (built in)\n' in out
    assert 'Deleted      terminal\n' in out
    assert 'RAM free     n/a\n' in out
    assert 'The watch has not been reached again.' in out
    assert all(len(line) <= 80 for line in out.splitlines())


def test_switch_report_layout():
    result = apps.Switched(['game_of_life', 'terminal'], 'terminal')
    out = apps.switch_report(result, 'apps.user.terminal.TerminalApp', 12288)
    assert out == ('Watch face   terminal (built in)\n'
                   'Deleted      game_of_life, terminal\n'
                   'RAM free     12 KB')
    assert all(len(line) <= 80 for line in out.splitlines())


def test_switch_asks_and_answers(switching, monkeypatch, capsys):
    switching.builtin('terminal', 'Terminal')
    uploaded_face(switching.tmp)
    switching.watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    asked = []

    def answer(question):
        asked.append(question)
        return 'n'
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('builtins.input', answer)
    assert switching.run('app', 'switch') == 0
    out = capsys.readouterr().out
    assert asked == ['Switch to the built-in versions and delete the '
                     'uploads? [Y/n] ']
    assert 'The watch keeps using the uploads.' in out
    # Nothing changed: the upload is still the face and the file is there
    assert switching.watch.system.get_setting(
        'face') == 'apps.terminal.TerminalApp'
    assert (switching.tmp / 'apps' / 'terminal.mpy').exists()
    assert not switching.restarted

    # Yes, this time: the switch is done
    monkeypatch.setattr('builtins.input', lambda q: 'y')
    assert switching.run('app', 'switch') == 0
    assert switching.watch.system.get_setting(
        'face') == 'apps.user.terminal.TerminalApp'
    assert not (switching.tmp / 'apps' / 'terminal.mpy').exists()


def test_switch_takes_ctrl_d_for_no(switching, monkeypatch, capsys):
    switching.builtin('terminal', 'Terminal')
    uploaded_face(switching.tmp)

    def interrupted(question):
        raise EOFError
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('builtins.input', interrupted)
    assert switching.run('app', 'switch') == 0
    assert 'The watch keeps using the uploads.' in capsys.readouterr().out
    assert (switching.tmp / 'apps' / 'terminal.mpy').exists()
    assert not switching.restarted


def test_switch_with_no_terminal_changes_nothing(switching, monkeypatch,
                                                 capsys):
    switching.builtin('terminal', 'Terminal')
    uploaded_face(switching.tmp)
    switching.watch.system._settings['face'] = 'apps.terminal.TerminalApp'
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    assert switching.run('app', 'switch') == 0
    out = capsys.readouterr().out
    assert 'no terminal to ask on' in out
    assert '--yes' in out
    assert switching.watch.system.get_setting(
        'face') == 'apps.terminal.TerminalApp'
    assert (switching.tmp / 'apps' / 'terminal.mpy').exists()
    assert not switching.restarted


def test_switch_with_no_matching_uploads_asks_nothing(switching, capsys):
    (switching.tmp / 'apps' / 'snake.mpy').write_bytes(b'x')
    assert switching.run('app', 'switch', '--yes') == 0
    assert capsys.readouterr().out == ''
    assert (switching.tmp / 'apps' / 'snake.mpy').exists()
    assert not switching.restarted
    assert len(switching.connects) == 1


def test_switch_keeps_an_upload_that_is_not_built_in(switching):
    switching.builtin('terminal', 'Terminal')
    uploaded_face(switching.tmp)
    (switching.tmp / 'apps' / 'snake.mpy').write_bytes(b'x')
    switching.watch.system.save_settings(apps=['apps.snake.SnakeApp'])
    assert switching.run('app', 'switch', '--yes') == 0
    assert (switching.tmp / 'apps' / 'snake.mpy').exists()
    assert switching.watch.system.get_setting(
        'apps') == ['apps.snake.SnakeApp']


def test_switch_keeps_an_app_that_was_on(switching):
    switching.builtin('game_of_life', 'Game Of Life', faces=False)
    tmp = switching.tmp
    (tmp / 'apps' / 'game_of_life.mpy').write_text(
        "class GameOfLifeApp:\n    NAME = 'GameOfLife'\n")
    switching.watch.system.register('apps.game_of_life.GameOfLifeApp')
    switching.watch.system.save_settings(
        apps=['apps.game_of_life.GameOfLifeApp'])
    assert switching.run('app', 'switch', '--yes') == 0
    # On before and after, now naming the built-in module
    assert switching.watch.system.get_setting(
        'apps') == ['apps.user.game_of_life.GameOfLifeApp']
    assert len([a for a in switching.watch.system.launcher_ring
                if type(a).__name__ == 'GameOfLifeApp']) == 1
    assert not (tmp / 'apps' / 'game_of_life.mpy').exists()


def test_switch_keeps_the_uploads_when_the_builtin_face_does_not_load(
        switching, capsys):
    switching.builtin('memory_clock', 'Memory Clock')
    switching.builtin('game_of_life', 'Game Of Life', faces=False)
    tmp = switching.tmp
    (tmp / 'apps' / 'memory_clock.mpy').write_bytes(b'x')
    (tmp / 'apps' / 'game_of_life.mpy').write_bytes(b'x')
    face = 'apps.memory_clock.MemoryClockApp'
    switching.watch.system._settings['face'] = face
    ring0 = CLASSES['apps.terminal.TerminalApp']()
    switching.watch.system.quick_ring[0] = ring0
    switching.watch.system.app = switching.watch.system.quick_ring[0]

    assert switching.run('app', 'switch', '--yes') == 1
    err = capsys.readouterr().err
    assert 'memory_clock' in err and 'MemoryError' in err
    # No upload goes: the watch is still on the face it had
    assert (tmp / 'apps' / 'memory_clock.mpy').exists()
    assert (tmp / 'apps' / 'game_of_life.mpy').exists()
    assert switching.watch.system.get_setting('face') \
        == 'apps.memory_clock.MemoryClockApp'
    assert switching.watch.system.get_setting('apps') is None
    assert not switching.restarted
