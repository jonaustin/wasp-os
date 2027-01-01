# SPDX-License-Identifier: LGPL-3.0-or-later
"""An on-demand application gets back the state it was closed with.

Driven through the real Manager.switch() on a disposable flash. Keeper is a
fixture app whose behaviour each test bends through its class attributes.
"""

import builtins
import json
import os

import pytest

import appregistry
import icons
import wasp
# The fixtures are used by name
from test_lifecycle import reboot
from test_on_demand import (FixtureHang, boot, events,   # noqa: F401
                            messages, plugin_pkg)

KEEPER = '''
import od_events

class KeeperApp():
    ON_DEMAND = True
    NAME = 'Keeper'
    ICON = None
    STATE_VERSION = getattr(od_events, 'version', 1)

    def __init__(self):
        self.value = 'fresh'

    def foreground(self):
        od_events.log.append('open:' + str(self.value))
        if self.value == 'poison':
            raise od_events.make_error()

    def save_state(self):
        if getattr(od_events, 'save_error', None):
            raise od_events.save_error
        return self.value

    def restore_state(self, state):
        self.value = state
        if state == 'refused':
            raise od_events.make_error()
'''

PATH = 'od_plugin.keeper.KeeperApp'
FILE = 'state/' + PATH
CALC = 'apps.calculator.CalculatorApp'


@pytest.fixture
def system(boot, events, plugin_pkg, messages):  # noqa: F811
    (plugin_pkg / 'keeper.py').write_text(KEEPER)
    (plugin_pkg / 'other.py').write_text(KEEPER)
    return boot


def entry(path=PATH):
    return wasp.OnDemandEntry(path, path[path.rindex('.') + 1:], 'K',
                              icons.app)


def close(system):
    system.switch(system.quick_ring[0])


def use(system, value, path=PATH):
    """Open the app, leave value in it and close it."""
    system.switch(entry(path))
    system.app.value = value
    close(system)


def opened(system, path=PATH):
    """The value the app has when it is opened."""
    system.switch(entry(path))
    value = system.app.value
    close(system)
    return value


def put(text):
    os.makedirs('state', exist_ok=True)
    with open(FILE, 'w') as f:
        f.write(text)


def stored(path=FILE):
    with open(path) as f:
        return json.load(f)


@pytest.fixture
def writes(monkeypatch):
    """The names of the files opened for writing."""
    names = []
    real = builtins.open

    def spy(name, mode='r', *args, **kwargs):
        if 'w' in mode:
            names.append(name)
        return real(name, mode, *args, **kwargs)
    monkeypatch.setattr(builtins, 'open', spy)
    return names


def test_state_survives_closing(system):
    assert opened(system) == 'fresh'
    use(system, {'a': [1, 2]})
    assert opened(system) == {'a': [1, 2]}


def test_unchanged_state_is_not_written(system, writes):
    use(system, 'x')
    assert writes == ['state/tmp']
    use(system, 'x')
    opened(system)
    assert writes == ['state/tmp']
    use(system, 'y')
    assert writes == ['state/tmp'] * 2


def test_apps_with_the_same_class_name_do_not_share(system):
    other = 'od_plugin.other.KeeperApp'
    use(system, 'mine')
    use(system, 'theirs', other)
    assert opened(system) == 'mine'
    assert opened(system, other) == 'theirs'


@pytest.mark.parametrize('text', [
    '', '[1, "cut sho', '\x00' * 40, '{}', '7', '[1]', '[1, 2, 3]',
    '[1, "' + 'x' * 5000 + '"]'])
def test_a_damaged_file_means_a_fresh_start(system, events, text):  # noqa: F811
    put(text)
    assert opened(system) == 'fresh'
    assert not [e for e in events.log if e.startswith('message')]
    # and the next save repairs it
    use(system, 'x')
    assert opened(system) == 'x'


def test_a_file_that_is_not_text_means_a_fresh_start(system):
    put('')
    with open(FILE, 'wb') as f:
        f.write(b'\xff\xfe[1, 2]')
    assert opened(system) == 'fresh'


def test_another_version_is_ignored(system, events):  # noqa: F811
    use(system, 'old')
    events.version = 2
    assert opened(system) == 'fresh'
    use(system, 'new')
    assert stored() == [2, 'new']


def test_a_state_the_app_refuses_is_deleted(system, events):  # noqa: F811
    """The half restored instance is not the one that opens."""
    put('[1, "refused"]')
    events.make_error = KeyError
    system.switch(entry())
    assert system.app.value == 'fresh'
    assert not os.path.exists(FILE)


def test_a_state_that_breaks_opening_is_deleted(system, events):  # noqa: F811
    put('[1, "poison"]')
    events.make_error = KeyError
    system.switch(entry())
    assert system.app is system.quick_ring[0]
    assert opened(system) == 'fresh'


@pytest.mark.parametrize('state', ['refused', 'poison'])
def test_low_memory_while_opening_keeps_the_state(system, events,  # noqa: F811
                                                  state):
    put(json.dumps([1, state]))
    events.make_error = MemoryError
    system.switch(entry())
    assert system.app is system.quick_ring[0]
    assert stored() == [1, state]


@pytest.mark.parametrize('step', ['open', 'rename'])
@pytest.mark.parametrize('error', [OSError(28), MemoryError()])
def test_a_failed_save_keeps_the_last_good_copy(system, monkeypatch, step,
                                                error):
    use(system, 'good')
    real = builtins.open

    def fail(name, mode='r', *args):
        if step == 'rename' or 'w' in mode:
            raise error
        return real(name, mode, *args)
    with monkeypatch.context() as m:
        m.setattr(builtins if step == 'open' else os, step, fail)
        use(system, 'lost')
    assert system.app is system.quick_ring[0]
    assert [f[0] for f in system.failures] == [PATH]
    assert opened(system) == 'good'


def test_a_full_disk_halfway_keeps_the_last_good_copy(system, monkeypatch):
    use(system, 'good')
    real = builtins.open

    class Full:
        def __init__(self, f):
            self.f = f

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.f.close()

        def write(self, text):
            self.f.write(text[:4])
            raise OSError(28)

    with monkeypatch.context() as m:
        m.setattr(builtins, 'open', lambda name, mode='r', *args:
                  Full(real(name, mode)) if 'w' in mode
                  else real(name, mode, *args))
        use(system, 'lost')
    assert stored() == [1, 'good']
    assert opened(system) == 'good'


def test_a_file_that_cannot_be_read(system, monkeypatch):
    use(system, 'good')
    real = builtins.open

    def fail(name, mode='r', *args):
        if name == FILE:
            raise OSError(5)
        return real(name, mode, *args)
    with monkeypatch.context() as m:
        m.setattr(builtins, 'open', fail)
        system.switch(entry())
        assert system.app.value == 'fresh'
        close(system)
    assert system.app is system.quick_ring[0]


def test_power_lost_before_and_after_the_rename(system):
    use(system, 'good')
    # Before: a half written temporary file is ignored, and overwritten
    with open('state/tmp', 'w') as f:
        f.write('[1, "ne')
    assert opened(system) == 'good'
    use(system, 'new')
    # After: the new copy is complete and the temporary file is gone
    assert os.listdir('state') == [PATH]
    assert opened(system) == 'new'


def test_a_state_over_the_limit_is_not_saved(system):
    use(system, 'good')
    use(system, 'x' * wasp._STATE_MAX)
    assert system.failures[0][1].endswith('state too long')
    assert opened(system) == 'good'
    fits = 'x' * (wasp._STATE_MAX - len('[1, ""]'))
    use(system, fits)
    assert opened(system) == fits


def test_an_app_that_cannot_save_still_closes(system, events):  # noqa: F811
    events.save_error = KeyError('bug')
    use(system, 'x')
    assert system.app is system.quick_ring[0]
    assert not os.path.exists(FILE)


@pytest.mark.parametrize('error', [FixtureHang(), KeyboardInterrupt()])
def test_a_hang_while_saving_is_not_swallowed(system, events,  # noqa: F811
                                              monkeypatch, error):
    monkeypatch.setattr(wasp, '_Hang', FixtureHang)
    system.switch(entry())
    events.save_error = error
    with pytest.raises(type(error)):
        close(system)
    # The crash switch must not save again
    close(system)
    assert system.app is system.quick_ring[0]


def test_a_crash_does_not_save(system):
    use(system, 'good')
    system.switch(entry())
    system.app.value = 'suspect'
    system.switch(wasp.CrashApp(ValueError('bug')))
    close(system)
    assert opened(system) == 'good'


def test_calculator_keeps_its_expression_over_a_restart(system):
    def enable(s):
        s.launcher_ring.append(entry(CALC))
        return s.launcher_ring[-1]

    system.switch(enable(system))
    for x, y in ((10, 60), (60, 60)):   # 7, 8
        system.app.touch((5, x, y))
    close(system)
    assert stored('state/' + CALC) == [1, '78']

    system = reboot()
    system.switch(enable(system))
    assert type(system.app).__name__ == 'CalculatorApp'
    assert system.app.output == '78'

    close(system)
    with open('state/' + CALC, 'w') as f:
        f.write('[1, 42]')
    system.switch(system.launcher_ring[-1])
    assert system.app.output == ''


def test_a_restart_forgets_the_apps_that_are_gone(system, monkeypatch):
    monkeypatch.setattr(appregistry, 'on_demand_list', (
        (PATH, 'KeeperApp', 'Keeper', 'icons.app'),))
    use(system, 'mine')
    use(system, 'theirs', 'od_plugin.other.KeeperApp')
    with open('state/tmp', 'w') as f:
        f.write('[1')

    def restart(settings):
        with open('settings.json', 'w') as f:
            f.write(settings)
        system.launcher_ring.clear()
        system._load_settings()
        return sorted(os.listdir('state'))

    everything = sorted([PATH, 'od_plugin.other.KeeperApp', 'tmp'])
    # Without a list of enabled apps nothing is known to be gone
    assert restart('damaged') == everything
    assert restart('{}') == everything
    assert restart(json.dumps({'apps': [PATH]})) == [PATH]
    assert restart(json.dumps({'apps': []})) == []
