# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""Steps and its logger must both come from the default registration.

During the first watch trial (wasp-os-yvm.13) Steps was missing from the
quick ring and ``wasp.system.steps`` was absent while the watch itself
ran. Every scenario here boots a fresh Manager through
``register_defaults()`` in a process of its own, on a disposable flash,
and never repairs the logger by hand as ``test_lifecycle.start_watch()``
does. The quick ring and the logger are therefore checked separately, on
a healthy boot and on boots where a stand-in sensor fails.

A failure injected here reproduces a signature; it is not evidence that
the watch's sensor failed.
"""

import json
import os
import subprocess
import sys

import paths
import pytest

# The same search path as ``make check``, absolute so that it survives
# the simulator's change of directory.
_ROOT = paths.ROOT
PYTHONPATH = os.pathsep.join(
    os.path.abspath(os.path.join(_ROOT, p)) for p in
    ('.', 'wasp/boards/simulator', 'wasp', 'wasp/apps/system'))

# Run first by every subprocess. watch.py enters paths.FLASH when it is
# imported, so FLASH is redirected before wasp; wasp is then imported as at
# boot. Errors reported through sys.print_exception are collected instead of
# printed.
PRELUDE = '''
import json, os, sys
import paths
paths.FLASH = os.environ['STEPS_TEST_FLASH']
import wasp

reported = []
sys.print_exception = lambda e, *args: reported.append(
    '{}: {}'.format(type(e).__name__, e))

def describe(system):
    steps = getattr(system, 'steps', None)
    return {
        'quick_ring': [app.NAME for app in system.quick_ring],
        'launcher_ring': [getattr(app, 'CLASS', None) or type(app).__name__
                          for app in system.launcher_ring],
        'logger': None if steps is None else
                  '{}.{}'.format(type(steps).__module__, type(steps).__name__),
        'reported': list(reported),
        'failures': dict(system.failures),
    }

def finish(payload):
    payload['cwd'] = os.getcwd()
    print('RESULT ' + json.dumps(payload))
'''

HEALTHY = '''
system = wasp.Manager()
wasp.system = system
system.register_defaults()
finish(describe(system))
'''


def failing(method):
    """A boot where the sensor's ``method`` fails, as an I2C error would."""
    return '''
def injected(*args):
    raise OSError(5, 'injected: accel.{method} failed')
wasp.watch.accel.{method} = injected
'''.format(method=method) + HEALTHY


def recovering(method, error, failures):
    """A boot where ``method`` fails ``failures`` times, then works."""
    return '''
left = [{failures}]
real = wasp.watch.accel.{method}
def injected(*args):
    if left[0]:
        left[0] -= 1
        raise {error}
    return real(*args)
wasp.watch.accel.{method} = injected
'''.format(method=method, error=error, failures=failures) + HEALTHY


TWO_MANAGERS = '''
first = wasp.Manager()
wasp.system = first
first.register_defaults()
second = wasp.Manager()
wasp.system = second
second.register_defaults()
finish({'first': describe(first), 'second': describe(second)})
'''

# The sensor is set up, but reading the count fails as StepLogger() starts.
NO_COUNT = '''
class SensorWithoutCount:
    def reset(self):
        pass

    def resume(self, day):
        pass

    @property
    def steps(self):
        raise OSError(5, 'injected: accel.steps failed')

wasp.watch.accel = SensorWithoutCount()
system = wasp.Manager()
wasp.system = system
try:
    system.register_defaults()
    raised = None
except Exception as e:
    raised = '{}: {}'.format(type(e).__name__, e)
result = describe(system)
result['raised'] = raised
# Swipe to a graph: there is no logger to take it from
from unittest import mock
app = [a for a in system.quick_ring if a.NAME == 'Steps'][0]
app._page = 0
with mock.patch.object(wasp.watch.drawable, 'string') as string:
    app._draw()
result['graph'] = [c[0][0] for c in string.call_args_list]
finish(result)
'''


def boot(tmp_path, scenario):
    """Run ``scenario`` in a new process with its own flash; parse RESULT.

    The process starts in ``tmp_path`` and its flash is ``tmp_path/flash``;
    the test asserts the simulator actually ran there.
    """
    flash = tmp_path / 'flash'
    env = dict(os.environ, PYTHONPATH=PYTHONPATH, SDL_VIDEODRIVER='dummy',
               PYTHONDONTWRITEBYTECODE='1', STEPS_TEST_FLASH=str(flash))
    proc = subprocess.run([sys.executable, '-c', PRELUDE + scenario],
                          cwd=str(tmp_path), env=env, capture_output=True,
                          text=True, timeout=180)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    lines = [line for line in proc.stdout.splitlines()
             if line.startswith('RESULT ')]
    assert len(lines) == 1, proc.stdout + proc.stderr
    result = json.loads(lines[0][len('RESULT '):])
    assert os.path.samefile(result['cwd'], flash), proc.stdout + proc.stderr
    return result


def test_healthy_boot_registers_steps_and_a_logger(tmp_path):
    result = boot(tmp_path, HEALTHY)

    assert 'Steps' in result['quick_ring']
    assert result['logger'] == 'steplogger.StepLogger'
    assert result['reported'] == []
    assert result['failures'] == {}


@pytest.mark.parametrize('failures', [1, 2])
@pytest.mark.parametrize('method, error', [
    ('reset', "ValueError('config stream error')"),
    ('reset', "ValueError('comms failure')"),
    ('resume', "OSError(5)"),
])
def test_a_passing_sensor_failure_keeps_steps(tmp_path, method, error,
                                              failures):
    result = boot(tmp_path, recovering(method, error, failures))

    assert 'Steps' in result['quick_ring']
    assert result['logger'] == 'steplogger.StepLogger'
    assert result['reported'] == []
    # It recovered, but the error can still be read afterwards
    assert list(result['failures']) == ['Steps']
    assert result['failures']['Steps'].split()[0] == error.split('(')[0]


@pytest.mark.parametrize('method', ['reset', 'resume'])
def test_a_sensor_failure_drops_steps_and_the_logger(tmp_path, method):
    result = boot(tmp_path, failing(method))

    # Both are missing: the constructor fails, so register() skips the
    # app, and the logger is only made for a constructed StepCounterApp.
    assert 'Steps' not in result['quick_ring']
    assert result['logger'] is None
    # The error is reported, which on the watch means the boot console,
    # and the rest of the apps still register: a usable watch.
    assert [r.split(':')[0] for r in result['reported']] == ['OSError']
    assert 'injected: accel.' + method in result['reported'][0]
    # and kept, as nobody sees the console of a watch that is booting
    kept = result['failures']['apps.system.step_counter.StepCounterApp']
    assert kept == 'OSError 5 injected: accel.{} failed'.format(method)
    assert 'SettingsApp' in result['launcher_ring']
    assert 'SoftwareApp' in result['launcher_ring']


def test_a_second_manager_in_one_process_keeps_steps_but_no_logger(tmp_path):
    """The simulator artifact test_lifecycle compensates for, not a reboot.

    register() drops the app's module after construction, so the second
    registration builds a new StepCounterApp class and the isinstance
    check that makes the logger misses. Steps stays in the ring, which is
    not the both-missing signature.
    """
    result = boot(tmp_path, TWO_MANAGERS)

    assert 'Steps' in result['first']['quick_ring']
    assert result['first']['logger'] == 'steplogger.StepLogger'
    assert 'Steps' in result['second']['quick_ring']
    assert result['second']['logger'] is None
    assert result['second']['reported'] == []


def test_a_logger_start_failure_keeps_steps_and_the_boot(tmp_path):
    result = boot(tmp_path, NO_COUNT)

    assert result['raised'] is None
    assert 'Steps' in result['quick_ring']
    assert result['logger'] is None
    assert result['failures'] == {
        'StepLogger': 'OSError 5 injected: accel.steps failed'}
    assert len(result['reported']) == 1
    # Everything after the step counter was registered too
    assert 'SettingsApp' in result['launcher_ring']
    assert 'AboutApp' in result['launcher_ring']
    assert 'No data' in result['graph']


RECORDS = '''
import gc, types, weakref

refs = []
class Broken:
    def __init__(self):
        refs.append(weakref.ref(self))
        raise ValueError(self, 'x' * 5000)

class BadArgs(Exception):
    @property
    def args(self):
        raise RuntimeError('args failed')

class Awkward:
    def __init__(self):
        raise BadArgs()

system = wasp.Manager()
wasp.system = system
def fail(name, cls):
    module = types.ModuleType(name)
    module.App = cls
    sys.modules[name] = module
    system.register(name + '.App', no_except=True)

sys.print_exception = lambda e, *args: None
for i in range(12):
    fail('bad{}'.format(i), Broken)
fail('bad5', Broken)
fail('awkward', Awkward)
gc.collect()
finish({'failures': system.failures,
        'alive': sum(r() is not None for r in refs), 'made': len(refs)})
'''


def test_kept_errors_are_few_short_and_hold_no_application(tmp_path):
    """Nor does an error that cannot be read stop the registration."""
    result = boot(tmp_path, RECORDS)

    assert result['made'] == 13
    assert result['alive'] == 0
    # The last eight, with a repeated failure listed once, as the latest
    assert [f[0] for f in result['failures']] == [
        'bad{}.App'.format(i) for i in (4, 6, 7, 8, 9, 10, 11, 5)]
    for _, text in result['failures']:
        assert text.startswith('ValueError Broken xxx')
        assert len(text) <= 80
