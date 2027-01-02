# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 Michiel W. Beijen

"""Enabling applications with the Software app."""

import gc
import json
import sys
import types
import weakref

import pytest

import appregistry
import icons
import wasp
from apps.system.software import SoftwareApp

SIX = ('alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot')


class ClosedEntry():
    """A launcher ring entry for an application that is not loaded.

    A stand-in for an on-demand entry: a small object that names its
    class, rather than an instance of it.
    """

    def __init__(self, name, cls):
        self.NAME = name
        self.ICON = icons.clock
        self.CLASS = cls


def ring_class(app):
    """The application a launcher ring entry stands for."""
    return getattr(app, 'CLASS', None) or type(app).__name__


def upload(root, name, body='pass'):
    """Upload an app, named and labelled as the Software app expects."""
    label = SoftwareApp._snake_case_to_pascal_case(name)
    (root / 'apps' / (name + '.py')).write_text(
        'class {}App():\n    NAME = "{}"\n'
        '    def __init__(self):\n        {}\n'.format(label, label, body))


@pytest.fixture
def flash(tmp_path, monkeypatch):
    """An empty /flash/apps, no built-in apps to list, and an empty ring."""
    (tmp_path / 'apps').mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path / 'apps'))
    monkeypatch.setattr(sys, 'print_exception', lambda *args: None,
                        raising=False)
    monkeypatch.setattr(appregistry, 'software_list', ())
    monkeypatch.setattr(wasp.system, 'launcher_ring', [])
    monkeypatch.setattr(wasp.system, '_settings', {})
    modules = set(sys.modules)
    yield tmp_path
    # The next test's upload of the same name is another file
    for name in set(sys.modules) - modules:
        del sys.modules[name]


@pytest.fixture
def live(monkeypatch):
    """Count the checkboxes that exist, and the most that ever did."""
    refs = weakref.WeakSet()

    class Checkbox(wasp.widgets.Checkbox):
        def __init__(self, *args):
            super().__init__(*args)
            refs.add(self)
            count.most = max(count.most, len(refs))

    def count():
        gc.collect()
        return len(refs)

    count.most = 0
    monkeypatch.setattr(wasp.widgets, 'Checkbox', Checkbox)
    return count


def opened():
    app = SoftwareApp()
    app.foreground()
    return app


@pytest.fixture
def software(flash):
    """The Software app, with one good and one broken uploaded app."""
    upload(flash, 'good_upload')
    upload(flash, 'bad_upload', 'raise MemoryError()')
    return opened()


def swipe(app, direction):
    app.swipe((direction, 120, 120))


def touch_row(app, row):
    app.touch((wasp.EventType.TOUCH, 120, row * 40 + 20))


def tap(app, module):
    """Swipe to a module and tap its checkbox; return the checkbox."""
    index = [entry[0] for entry in app.db].index(module)
    while app.page != index // 5:
        swipe(app, wasp.EventType.UP)
    touch_row(app, index % 5)
    return app.widgets[index % 5]


def shown(app):
    """What the checkboxes on screen say, top to bottom."""
    assert [c._im[:2] for c in app.widgets] == \
        [(0, row * 40) for row in range(len(app.widgets))]
    return [(c.label, c.state) for c in app.widgets]


def ring():
    return [type(app).__name__ for app in wasp.system.launcher_ring]


def test_enable_and_disable(software):
    assert tap(software, 'apps.good_upload').state
    assert ring() == ['GoodUploadApp']
    assert not tap(software, 'apps.good_upload').state
    assert not ring()


def test_an_app_that_cannot_load_is_unticked(software, monkeypatch):
    pulses = []
    monkeypatch.setattr(wasp.watch.vibrator, 'pulse',
                        lambda *args, **kwargs: pulses.append(1))
    assert not tap(software, 'apps.bad_upload').state
    assert pulses == [1]
    assert not ring()
    # Nor is it ticked when the page is shown again, or saved as enabled
    swipe(software, wasp.EventType.UP)
    assert ('BadUpload', False) in shown(software)
    software.background()
    assert json.loads(open('settings.json').read())['apps'] == []


def test_an_uploaded_app_that_is_now_built_in(tmp_path, monkeypatch):
    # Enabled from /flash/apps before an update that includes the app
    (tmp_path / 'settings.json').write_text(json.dumps(
        {'apps': ['apps.calculator.CalculatorApp']}))
    monkeypatch.chdir(tmp_path)
    system = wasp.Manager()
    system.register_defaults()
    system._load_settings()
    # Calculator loads on demand, so the ring holds its entry
    entries = [a.MODULE for a in system.launcher_ring if hasattr(a, 'MODULE')]
    assert 'apps.user.calculator.CalculatorApp' in entries
    assert 'TimerApp' not in [type(a).__name__ for a in system.launcher_ring]


def test_the_list_is_sorted(flash, monkeypatch):
    """Built-in and uploaded apps in one list, whatever their case."""
    monkeypatch.setattr(appregistry, 'software_list',
                        (('apps.user.delta', 'delta'), ('apps.user.b', 'Bee')))
    for name in ('zulu', 'charlie', 'alpha', 'echo'):
        upload(flash, name)
    app = opened()
    assert [label for label, _ in shown(app)] == \
        ['Alpha', 'Bee', 'Charlie', 'delta', 'Echo']
    swipe(app, wasp.EventType.UP)
    assert [label for label, _ in shown(app)] == ['Zulu']


@pytest.mark.parametrize('count', [0, 1, 5, 6, 23])
def test_only_the_page_on_screen_has_checkboxes(flash, live, count):
    names = ['app{:02}'.format(i) for i in range(count)]
    for name in names:
        upload(flash, name)
    labels = [name.capitalize() for name in names]
    pages = [labels[i:i + 5] for i in range(0, count, 5)] or [[]]

    app = SoftwareApp()
    for _ in range(3):
        app.foreground()
        # Round the whole list and back to the first page
        for page in pages[1:] + pages[:1]:
            swipe(app, wasp.EventType.UP)
            assert shown(app) == [(label, False) for label in page]
            assert live() == len(page)
        app.background()
        assert live() == 0
        assert app.db is app.ticks is app.widgets is app.si is app.page \
            is None
    assert live.most == min(5, count)


def test_swipes_wrap_around(flash):
    for name in SIX:
        upload(flash, name)
    app = opened()
    swipe(app, wasp.EventType.DOWN)
    assert shown(app) == [('Foxtrot', False)]
    swipe(app, wasp.EventType.UP)
    assert [label for label, _ in shown(app)] == \
        ['Alpha', 'Bravo', 'Charlie', 'Delta', 'Echo']


def test_ticks_are_kept_across_pages(flash):
    for name in SIX:
        upload(flash, name)
    app = opened()
    tap(app, 'apps.bravo')
    tap(app, 'apps.foxtrot')
    assert ring() == ['BravoApp', 'FoxtrotApp']
    assert shown(app) == [('Foxtrot', True)]
    swipe(app, wasp.EventType.UP)
    assert [label for label, state in shown(app) if state] == ['Bravo']
    tap(app, 'apps.bravo')
    swipe(app, wasp.EventType.UP)
    assert shown(app) == [('Foxtrot', True)]
    swipe(app, wasp.EventType.UP)
    assert not any(state for _, state in shown(app))
    assert ring() == ['FoxtrotApp']


def test_a_tap_below_a_short_page_does_nothing(flash):
    for name in SIX:
        upload(flash, name)
    app = opened()
    swipe(app, wasp.EventType.UP)
    for row in range(1, 6):
        touch_row(app, row)
    assert not ring()
    swipe(app, wasp.EventType.UP)
    assert not any(state for _, state in shown(app))


def test_an_empty_list_is_harmless(flash):
    app = opened()
    swipe(app, wasp.EventType.DOWN)
    swipe(app, wasp.EventType.UP)
    touch_row(app, 0)
    assert shown(app) == []
    app.background()
    assert json.loads((flash / 'settings.json').read_text())['apps'] == []


def test_an_upload_of_a_built_in_app_is_listed_once(flash, monkeypatch):
    monkeypatch.setattr(appregistry, 'software_list',
                        (('apps.user.alarm', 'Alarm'),))
    upload(flash, 'alarm')
    app = opened()
    assert shown(app) == [('Alarm', False)]
    tap(app, 'apps.user.alarm')
    assert type(wasp.system.launcher_ring[0]).__module__ == 'apps.user.alarm'


def test_an_app_that_is_not_loaded_is_shown_ticked(flash):
    """Software ticks an app whose entry is in the ring unloaded."""
    upload(flash, 'good_upload')
    wasp.system.launcher_ring.append(ClosedEntry('GoodUpload',
                                                 'GoodUploadApp'))
    app = opened()
    assert shown(app) == [('GoodUpload', True)]


def test_unticking_an_app_that_is_not_loaded_turns_it_off(flash):
    upload(flash, 'good_upload')
    entry = ClosedEntry('GoodUpload', 'GoodUploadApp')
    wasp.system.launcher_ring.append(entry)
    app = opened()
    assert not tap(app, 'apps.good_upload').state
    assert wasp.system.launcher_ring == []
    app.background()
    assert json.loads((flash / 'settings.json').read_text())['apps'] == []


@pytest.fixture
def bravo(monkeypatch):
    """An importable apps.user.bravo, built in and off by default."""
    module = types.ModuleType('apps.user.bravo')
    module.constructed = []

    class BravoApp():
        NAME = 'Bravo'

        def __init__(self):
            module.constructed.append(1)

    module.BravoApp = BravoApp
    # Set in sys.modules only: register() releases what it imported from
    # its parent package, so there is no attribute to put back
    monkeypatch.setitem(sys.modules, 'apps.user.bravo', module)
    monkeypatch.setattr(appregistry, 'software_list',
                        (('apps.user.bravo', 'Bravo'),))
    return module


def boot_with(flash, bravo, apps, monkeypatch):
    """A boot restoring these settings, with one Bravo entry unloaded.

    Returns (the system, the entry, the exceptions reported).
    """
    reported = []
    monkeypatch.setattr(sys, 'print_exception',
                        lambda e, *args: reported.append(e))
    (flash / 'settings.json').write_text(json.dumps({'apps': apps}))
    system = wasp.Manager()
    system.register_defaults()
    entry = ClosedEntry('Bravo', 'BravoApp')
    system.launcher_ring.append(entry)
    system._load_settings()
    return system, entry, reported


def test_a_saved_app_that_is_not_loaded_is_not_loaded_twice(flash, bravo,
                                                            monkeypatch):
    system, entry, reported = boot_with(
        flash, bravo, ['apps.user.bravo.BravoApp'], monkeypatch)
    # Kept as it is: no exception, and no second copy beside it
    assert reported == []
    assert [a for a in system.launcher_ring
            if ring_class(a) == 'BravoApp'] == [entry]


def test_an_app_left_off_loses_its_entry(flash, bravo, monkeypatch):
    # The saved settings do not have it: the built-in sweep turns it off,
    # entry and all
    system, entry, reported = boot_with(flash, bravo, [], monkeypatch)
    assert reported == []
    assert entry not in system.launcher_ring


def test_exit_saves_what_a_reboot_restores(flash, monkeypatch):
    for name in SIX:
        upload(flash, name)
    app = opened()
    tap(app, 'apps.foxtrot')
    tap(app, 'apps.bravo')
    app.background()
    assert json.loads((flash / 'settings.json').read_text())['apps'] == \
        ['apps.bravo.BravoApp', 'apps.foxtrot.FoxtrotApp']

    system = wasp.Manager()
    system.register_defaults()
    system._load_settings()
    monkeypatch.setattr(wasp.system, 'launcher_ring', system.launcher_ring)
    assert {'BravoApp', 'FoxtrotApp'} <= set(ring())
    assert 'AlphaApp' not in ring()

    app = opened()
    assert [label for label, state in shown(app) if state] == ['Bravo']
    swipe(app, wasp.EventType.UP)
    assert shown(app) == [('Foxtrot', True)]


BRAVO_ON_DEMAND = (('apps.user.bravo.BravoApp', 'BravoApp', 'Bravo',
                    'icons.clock'),)


def _bravo_members():
    return [a for a in wasp.system.launcher_ring
            if ring_class(a) == 'BravoApp']


def test_ticking_an_on_demand_app_adds_an_entry(flash, bravo, monkeypatch):
    """Enabling with the Software app costs an entry, not the app."""
    monkeypatch.setattr(appregistry, 'on_demand_list', BRAVO_ON_DEMAND)
    app = opened()

    assert tap(app, 'apps.user.bravo').state
    members = _bravo_members()
    assert len(members) == 1
    entry = members[0]
    assert type(entry).__name__ == 'OnDemandEntry'
    assert entry.MODULE == 'apps.user.bravo.BravoApp'
    assert entry.NAME == 'Bravo'
    assert entry.ICON is icons.clock
    assert bravo.constructed == []
    assert shown(app) == [('Bravo', True)]

    # Unticking removes the entry and saves without it
    assert not tap(app, 'apps.user.bravo').state
    assert _bravo_members() == []
    app.background()
    assert json.loads((flash / 'settings.json').read_text())['apps'] == []

    # Ticked again, it is saved as enabled, so a restart restores the entry
    again = opened()
    assert tap(again, 'apps.user.bravo').state
    again.background()
    assert json.loads((flash / 'settings.json').read_text())['apps'] == \
        ['apps.user.bravo.BravoApp']


def test_an_on_demand_tick_survives_page_changes(flash, bravo, monkeypatch):
    monkeypatch.setattr(appregistry, 'on_demand_list', BRAVO_ON_DEMAND)
    for name in ('alpha', 'charlie', 'delta', 'echo', 'foxtrot'):
        upload(flash, name)
    app = opened()
    assert tap(app, 'apps.user.bravo').state
    tap(app, 'apps.foxtrot')
    assert shown(app) == [('Foxtrot', True)]

    # Away and back: still ticked, and the ring keeps one entry
    swipe(app, wasp.EventType.UP)
    assert [label for label, state in shown(app) if state] == ['Bravo']
    assert len(_bravo_members()) == 1
    assert type(_bravo_members()[0]).__name__ == 'OnDemandEntry'
    assert bravo.constructed == []
