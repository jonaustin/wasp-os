# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for tools/configure_wasp_apps.py's on-demand app scan.

The scan parses app sources with ast and must never import or execute
them: the fixtures below would fail at import time, and the generator
still reads their NAME and ICON constants. The default wasp.toml must
keep generating the same three lists, with only the opted-in About app
in on_demand_list.
"""
import ast
import sys
import tomllib
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent

sys.path.insert(0, str(TOOLS))
import configure_wasp_apps  # noqa: E402

# An app that would fail if anything ever executed it: the import has no
# module to find and the raise runs at module level.
FLASHLIGHT = """\
import icons  # would fail if this module were executed
raise RuntimeError('must not run')

class FlashlightApp(object):
    NAME = 'Torch'
    ICON = icons.torch
    ON_DEMAND = True
"""

CLOCK = """\
class ClockApp(object):
    NAME = 'Clock'
"""

# The tests' wasp.toml's registry as generated before the on-demand
# scan existed, plus the entries the opted-in Calculator, Life and About apps
# yield.
# The header keeps its trailing space, as the generator has always emitted it.
_HEADER = ('# This file is auto generated from the wasp.toml. '
           'Manual changes will be overwritten. \n\n')
DEFAULT_REGISTRY = """\
software_list = (
    ('apps.user.alarm', 'Alarm'),
    ('apps.user.timer', 'Timer'),
    ('apps.user.calculator', 'Calculator'),
    ('apps.user.game_of_life', 'GameOfLife'),
    ('apps.user.faces', 'Faces'),
)

faces_list = (
    ('apps.user.clock','Clock'),
    ('apps.user.week_clock','WeekClock'),
    ('apps.user.chrono','Chrono'),
    ('apps.user.pixel_clock','PixelClock'),
    ('apps.user.word_clock','WordClock'),
    ('apps.user.fibonacci_clock','FibonacciClock'),
    ('apps.user.terminal','Terminal'),
)

autoload_list = (
    ('apps.user.week_clock.WeekClockApp', True, False, True),
    ('apps.user.stopwatch.StopwatchApp', True, False, False),
    ('apps.user.heart.HeartApp', True, False, False),
    ('apps.user.alarm.AlarmApp', False, False, False),
    ('apps.user.timer.TimerApp', False, False, False),
    ('apps.user.faces.FacesApp', False, False, True),
)

on_demand_list = (
    ('apps.user.calculator.CalculatorApp', 'CalculatorApp', 'Calc', 'icons.calc'),
    ('apps.user.game_of_life.GameOfLifeApp', 'GameOfLifeApp', 'Life', 'icons.life'),
    ('apps.system.about.AboutApp', 'AboutApp', 'About', 'icons.about'),
)

"""


def _write(tmp_path, rel, source):
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source)


def _config(app_extra=None, watchface=None):
    return {
        'app': [dict({'file': 'apps/flashlight.py'}, **(app_extra or {}))],
        'watchface': [watchface or {'file': 'watch_faces/clock.py',
                                    'default': True}],
    }


def _setup(tmp_path, source=FLASHLIGHT):
    _write(tmp_path, 'apps/flashlight.py', source)
    _write(tmp_path, 'watch_faces/clock.py', CLOCK)


def _on_demand(text):
    """The on_demand_list tuples from generated registry text."""
    tree = ast.parse(text)
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == 'on_demand_list'
                        for t in node.targets)):
            return list(ast.literal_eval(node.value))
    raise AssertionError('no on_demand_list in the generated registry')


def test_opted_in_app_yields_entry_without_being_run(tmp_path):
    _setup(tmp_path)
    text = configure_wasp_apps.registry(_config(), base=tmp_path)
    assert _on_demand(text) == [
        ('apps.user.flashlight.FlashlightApp', 'FlashlightApp', 'Torch',
         'icons.torch')]


def test_missing_icon_means_icons_app(tmp_path):
    _setup(tmp_path, """\
class FlashlightApp(object):
    NAME = 'Torch'
    ON_DEMAND = True
""")
    text = configure_wasp_apps.registry(_config(), base=tmp_path)
    assert _on_demand(text) == [
        ('apps.user.flashlight.FlashlightApp', 'FlashlightApp', 'Torch',
         'icons.app')]


def test_missing_name_stops_the_build(tmp_path):
    _setup(tmp_path, """\
class FlashlightApp(object):
    ICON = icons.torch
    ON_DEMAND = True
""")
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(_config(), base=tmp_path)
    assert 'apps/flashlight.py' in str(excinfo.value)
    assert 'NAME' in str(excinfo.value)


def test_non_string_name_stops_the_build(tmp_path):
    _setup(tmp_path, """\
class FlashlightApp(object):
    NAME = 42
    ON_DEMAND = True
""")
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(_config(), base=tmp_path)
    assert 'apps/flashlight.py' in str(excinfo.value)


def test_inline_icon_stops_the_build(tmp_path):
    _setup(tmp_path, """\
class FlashlightApp(object):
    NAME = 'Torch'
    ICON = b'\\x00\\x01'
    ON_DEMAND = True
""")
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(_config(), base=tmp_path)
    assert 'apps/flashlight.py' in str(excinfo.value)
    assert 'icons.py' in str(excinfo.value)


def test_non_icons_icon_stops_the_build(tmp_path):
    _setup(tmp_path, """\
import other
class FlashlightApp(object):
    NAME = 'Torch'
    ICON = other.torch
    ON_DEMAND = True
""")
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(_config(), base=tmp_path)
    assert 'apps/flashlight.py' in str(excinfo.value)
    assert 'icons.py' in str(excinfo.value)


def test_quick_ring_app_cannot_opt_in(tmp_path):
    _setup(tmp_path)
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(
            _config(app_extra={'quick_ring': True}), base=tmp_path)
    assert 'apps/flashlight.py' in str(excinfo.value)


def test_watch_face_cannot_opt_in(tmp_path):
    _setup(tmp_path)
    _write(tmp_path, 'watch_faces/opt_in.py', """\
class OptInApp(object):
    NAME = 'Opt-in'
    ON_DEMAND = True
""")
    config = _config(watchface={'file': 'watch_faces/opt_in.py',
                                'default': True})
    with pytest.raises(SystemExit) as excinfo:
        configure_wasp_apps.registry(config, base=tmp_path)
    assert 'watch_faces/opt_in.py' in str(excinfo.value)


def test_name_with_apostrophe_survives_quoting(tmp_path):
    _setup(tmp_path, """\
class FlashlightApp(object):
    NAME = "Bob's \\"torch\\""
    ICON = icons.torch
    ON_DEMAND = True
""")
    text = configure_wasp_apps.registry(_config(), base=tmp_path)
    # The generated registry must still parse, and the name must survive
    assert _on_demand(text) == [
        ('apps.user.flashlight.FlashlightApp', 'FlashlightApp',
         "Bob's \"torch\"", 'icons.torch')]


def test_the_tests_config_keeps_existing_lists_and_about_entry():
    with open(REPO / 'wasp/boards/simulator/wasp.toml', 'rb') as config_file:
        config = tomllib.load(config_file)
    text = configure_wasp_apps.registry(config, base=REPO)
    assert text == _HEADER + DEFAULT_REGISTRY


def test_real_opted_in_sources_scan_to_their_entries():
    # The repo's own sources, through the real build path: flashlight.py
    # carries the opt-in and a config may enable it, and about.py opts in
    # through the fixed system-app list without a wasp.toml entry.
    config = {
        'app': [{'file': 'apps/flashlight.py'}],
        'watchface': [{'file': 'watch_faces/clock.py', 'default': True}],
    }
    text = configure_wasp_apps.registry(config, base=REPO)
    entries = _on_demand(text)
    assert ('apps.user.flashlight.FlashlightApp', 'FlashlightApp', 'Torch',
            'icons.torch') in entries
    assert ('apps.system.about.AboutApp', 'AboutApp', 'About',
            'icons.about') in entries


OPTIN = """\
import icons  # would fail if this module were executed
raise RuntimeError('must not run')

class AboutApp(object):
    NAME = 'Optin'
    ICON = icons.app
    ON_DEMAND = True
"""


def _setup_system(tmp_path, source=OPTIN):
    _setup(tmp_path)
    # about.py is in the generator's fixed list of system apps
    _write(tmp_path, 'wasp/apps/system/about.py', source)


def test_opted_in_system_app_yields_entry_without_being_run(tmp_path):
    # A system app registered by name in register_defaults(), not from
    # wasp.toml: its source is scanned from the fixed list anyway.
    _setup_system(tmp_path)
    text = configure_wasp_apps.registry(_config(), base=tmp_path)
    assert ('apps.system.about.AboutApp', 'AboutApp', 'Optin',
            'icons.app') in _on_demand(text)


def test_system_app_that_has_not_opted_in_yields_nothing(tmp_path):
    _setup_system(tmp_path, CLOCK)
    text = configure_wasp_apps.registry(_config(), base=tmp_path)
    entries = _on_demand(text)
    assert not [e for e in entries if e[0].startswith('apps.system.')]


def test_system_app_name_violation_stops_the_build(tmp_path):
    _setup_system(tmp_path, """\
class AboutApp(object):
    ON_DEMAND = True
""")
    with pytest.raises(SystemExit):
        configure_wasp_apps.registry(_config(), base=tmp_path)
