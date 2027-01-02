# SPDX-License-Identifier: LGPL-3.0-or-later
"""Real launcher, Software and boot on disposable flash."""
import gc
import importlib
import json
import sys
import weakref

import pytest

import wasp
from test_lifecycle import (start_watch, reboot, _by_name, _tap,
                            launch_via_launcher)

PATH = 'apps.keep_score.KeepScoreApp'
BODY = b'''import wasp
wasp.opens += 1
class KeepScoreApp:
    NAME = 'Score'
    def __init__(self):
        if wasp.no_ram:
            raise MemoryError()
        self.score = 0
    def foreground(self):
        pass
    def save_state(self):
        return self.score
    def restore_state(self, value):
        self.score = value
'''
TAG = ('\n#wasp1|%d|py|%s|Score|app\n' % (len(BODY), PATH)).encode()


@pytest.fixture
def boot(monkeypatch, tmp_path):
    with start_watch(monkeypatch, tmp_path) as system:
        yield system


@pytest.fixture
def upload(boot, tmp_path, monkeypatch):
    monkeypatch.setattr(wasp, 'opens', 0, raising=False)
    monkeypatch.setattr(wasp, 'no_ram', False, raising=False)
    monkeypatch.setattr(sys, 'dont_write_bytecode', True)
    monkeypatch.setattr(sys, 'print_exception', lambda e: None, raising=False)
    f = tmp_path / 'apps/keep_score.py'
    f.write_bytes(BODY + TAG)
    return f


def toggle(system):
    software = _by_name(system.launcher_ring, 'Software')
    system.switch(software)
    _tap(software, 'apps.keep_score')
    system.switch(system.quick_ring[0])


def test_software_and_reboot(boot, upload, tmp_path):
    (tmp_path / 'apps/keep.py').write_text('class KeepApp: NAME = "Keep"')
    toggle(boot)
    assert PATH in boot.get_setting('apps')
    system = reboot()
    assert 'apps.keep.KeepApp' not in system.get_setting('apps')
    entry = _by_name(system.launcher_ring, 'Score')
    assert entry.MODULE == PATH and wasp.opens == 0
    launch_via_launcher(system, entry)
    system.app.score = 42
    ref = weakref.ref(system.app)
    system.switch(system.quick_ring[0])
    gc.collect()
    assert ref() is None and 'keep_score' not in sys.modules
    saved = tmp_path / 'state' / PATH
    assert json.loads(saved.read_text()) == [1, 42]
    system.switch(entry)
    assert system.app.score == 42 and wasp.opens == 2
    system.switch(system.quick_ring[0])
    upload.unlink()
    reboot()
    assert saved.exists()
    upload.write_bytes(BODY + TAG)
    system = reboot()
    assert wasp.opens == 2
    system.switch(_by_name(system.launcher_ring, 'Score'))
    assert system.app.score == 42
    system.switch(system.quick_ring[0])
    toggle(system)
    assert PATH not in system.get_setting('apps')
    assert 'apps.keep.KeepApp' not in system.get_setting('apps')
    reboot()
    assert not saved.exists() and upload.exists()


@pytest.mark.parametrize('bad', [b'', TAG[:-1], TAG.replace(b'py|', b'mpy|'),
                                 TAG.replace(b'wasp1', b'wasp2'),
                                 TAG.replace(b'KeepScoreApp', b'KeepApp'),
                                 TAG.replace(b'app\n', b'unknown\n'),
                                 TAG.replace(b'app\n', b'__name__\n'),
                                 TAG.replace(b'Score|', 'é|'.encode()),
                                 TAG.replace(b'Score|', b'a' * 128 + b'|'),
                                 b'\n' + TAG])
def test_invalid_record_is_eager(boot, upload, bad):
    upload.write_bytes(BODY + bad)
    boot.register(PATH)
    assert wasp.opens == 1
    app = _by_name(boot.launcher_ring, 'Score')
    assert type(app).__name__ == 'KeepScoreApp'


def test_source_wins_even_if_only_bytecode_opts_in(boot, upload):
    upload.with_suffix('.mpy').write_bytes(BODY + TAG.replace(b'py|', b'mpy|'))
    upload.write_bytes(BODY)
    boot.register(PATH)
    assert wasp.opens == 1
    assert not isinstance(_by_name(boot.launcher_ring, 'Score'),
                          wasp.OnDemandEntry)


def test_any_shared_icon_is_accepted(boot, upload):
    upload.write_bytes(BODY + TAG.replace(b'app\n', b'bomb\n'))
    boot.register(PATH)
    assert _by_name(boot.launcher_ring, 'Score').ICON is wasp.icons.bomb
    assert wasp.opens == 0


def test_wide_name_fits_launcher(boot, upload):
    import fonts
    upload.write_bytes(BODY + TAG.replace(b'Score|', b'WWWWWWWWWWWW|'))
    boot.register(PATH)
    entry = next(a for a in boot.launcher_ring
                 if getattr(a, 'MODULE', None) == PATH)
    assert entry.NAME and fonts.width(fonts.sans24, entry.NAME) <= 120
    launch_via_launcher(boot, entry)
    assert boot.app.score == 0
    boot.switch(boot.quick_ring[0])


def test_retry_and_shared_import(boot, upload, tmp_path):
    boot.register(PATH)
    entry = _by_name(boot.launcher_ring, 'Score')
    face = boot.quick_ring[0]
    upload.unlink()
    boot.switch(entry)
    assert boot.app is face
    upload.write_bytes(BODY)  # old tool replaced it with a resident version
    boot.switch(entry)
    assert boot.app is face and wasp.opens == 0
    upload.write_bytes(BODY + TAG)
    shadow = tmp_path / 'keep_score.py'
    shadow.write_text('import wasp; wasp.opens += 1')
    boot.switch(entry)
    assert boot.app is face and wasp.opens == 0
    shadow.unlink()
    wasp.no_ram = True
    boot.switch(entry)
    assert boot.app is face and 'keep_score' not in sys.modules
    assert wasp.opens == 1
    wasp.no_ram = False
    shared = importlib.import_module('keep_score')
    boot.switch(entry)
    assert boot.app.score == 0
    boot.switch(face)
    assert sys.modules['keep_score'] is shared
    assert sys.modules['wasp'] is wasp
