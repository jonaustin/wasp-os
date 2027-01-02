# SPDX-License-Identifier: LGPL-3.0-or-later
"""Game of Life loads on demand and carries on where it was closed.

Driven through the real Manager.switch() on a disposable flash, and compared
with an independent implementation of the game and of its colours.
"""

import array
import base64
import gc
import json
import os
import sys

import pytest

import icons
import wasp
# The fixtures are used by name
from test_lifecycle import reboot
from test_on_demand import (_dead, _refs, boot, events,   # noqa: F401
                            messages, plugin_pkg)

MODULE = 'apps.user.game_of_life'
PATH = MODULE + '.GameOfLifeApp'
FILE = 'state/' + PATH

# The acorn that starts the game, as (x, y)
SEED = {(21, 31), (19, 32), (16, 33), (17, 33), (18, 33), (21, 33), (22, 33)}


def generation(n, cells=SEED):
    """The cells alive n generations later; those on the border never are."""
    for _ in range(n):
        counts = {}
        for x, y in cells:
            for i in (x - 1, x, x + 1):
                for j in (y - 1, y, y + 1):
                    if (i, j) != (x, y):
                        counts[i, j] = counts.get((i, j), 0) + 1
        cells = {c for c, n in counts.items()
                 if (n == 3 or (n == 2 and c in cells))
                 and 1 <= c[0] <= 62 and 1 <= c[1] <= 62}
    return cells


def colour(redraws):
    """The colour state after this many redraws of a new game."""
    v = 1
    for _ in range(redraws):
        v = (v ^ v << 1) & 0xffff
        v ^= (v >> 3) & 0x1ff
        v = (v ^ v << 7) & 0xfff
    return v


def rgb565(v):
    rgb = v ^ v << 4
    while not rgb & 0xc710:
        rgb += 0x2104
    return rgb & 0xffff


def cells_of(board):
    data = bytes(board)
    assert len(data) == 512
    return {(x, y) for y in range(64) for x in range(64)
            if data[y * 8 + x // 8] >> (x % 8) & 1}


def encode(cells):
    data = bytearray(512)
    for x, y in cells:
        data[y * 8 + x // 8] |= 1 << (x % 8)
    return base64.b64encode(data).decode()


@pytest.fixture
def screen(monkeypatch):
    """The cells lit on the display, and the colour last used for one."""
    class Screen:
        cells = set()
        colour = None
        window = None
    display, drawable = wasp.watch.display, wasp.watch.drawable
    set_window, write_data = display.set_window, display.write_data
    fill = drawable.fill

    def spy_window(x, y, width, height):
        # It sends the corners through write_data() itself
        Screen.window = None
        set_window(x, y, width, height)
        Screen.window = (x, y, width, height)

    def spy_data(buf):
        if Screen.window and Screen.window[2:] == (4, 4):
            x, y = Screen.window[:2]
            assert len(buf) == 32
            cell = (x // 4 + 2, y // 4 + 2)
            # Any pixel but the corners, which are always dark
            pixel = buf[2] << 8 | buf[3]
            if pixel:
                Screen.cells.add(cell)
                Screen.colour = pixel
            else:
                Screen.cells.discard(cell)
        write_data(buf)

    def spy_fill(*args, **kwargs):
        if not args and not kwargs:
            Screen.cells.clear()
        fill(*args, **kwargs)
    monkeypatch.setattr(display, 'set_window', spy_window)
    monkeypatch.setattr(display, 'write_data', spy_data)
    monkeypatch.setattr(drawable, 'fill', spy_fill)
    return Screen


@pytest.fixture
def system(boot, screen, messages):  # noqa: F811
    # An earlier test may have imported the app for itself
    sys.modules.pop(MODULE, None)
    boot.register(PATH)
    return boot


def entry(system):
    found, = [a for a in system.launcher_ring
              if getattr(a, 'MODULE', None) == PATH]
    return found


def launch(system):
    system.switch(entry(system))
    assert type(system.app).__name__ == 'GameOfLifeApp', system.failures
    return system.app


def close(system):
    system.switch(system.quick_ring[0])
    assert not system.failures


def tick(app, n):
    for _ in range(n):
        app.tick(1)


def check(system, screen, cells, redraws):
    """The board, the display and the colour are those of the reference."""
    app = system.app
    assert cells_of(app._board) == cells
    assert screen.cells == {(x, y) for x, y in cells
                            if 2 <= x <= 61 and 2 <= y <= 61}
    assert app._color == colour(redraws)
    assert screen.colour == rgb565(colour(redraws))


def put(text):
    os.makedirs('state', exist_ok=True)
    with open(FILE, 'w') as f:
        f.write(text)


def test_the_entry_is_all_there_is_until_it_opens(system):
    found = entry(system)
    assert type(found) is wasp.OnDemandEntry
    assert (found.NAME, found.ICON) == ('Life', icons.life)
    assert MODULE not in sys.modules


def test_a_new_game_follows_the_reference(system, screen):
    app = launch(system)
    assert system.tick_period_ms == 625
    assert system.event_mask == wasp.EventMask.TOUCH
    done = 0
    for ticks in (0, 1, 2, 5, 8):
        tick(app, ticks - done)
        done = ticks
        check(system, screen, generation(ticks), 1 + ticks)


def test_cells_at_the_edge_follow_the_reference(system, screen):
    """A block of cells along two edges and in a corner, as a saved game."""
    cells = {(x, y) for x in range(1, 9) for y in (1, 2, 62)}
    cells |= {(x, y) for x in (1, 61, 62) for y in range(55, 63)}
    put(json.dumps([1, [encode(cells), 1]]))
    app = launch(system)
    for n in range(6):
        check(system, screen, generation(n, cells), 1 + n)
        tick(app, 1)


def test_reopening_carries_on(system, screen):
    """Each visit first shows the generation the last one ended with."""
    generations = redraws = 0
    for ticks in (1, 2, 0, 0, 3, 4, 1, 1):
        app = launch(system)
        redraws += 1    # opening draws the board, in the next colour
        check(system, screen, generation(generations), redraws)
        for _ in range(ticks):
            tick(app, 1)
            generations += 1
            redraws += 1
            check(system, screen, generation(generations), redraws)
        close(system)


@pytest.mark.parametrize('ticks', [3, 4])
def test_a_restart_carries_on(system, screen, ticks):
    tick(launch(system), ticks)
    close(system)
    with open('settings.json', 'w') as f:
        json.dump({'apps': [PATH]}, f)
    system = reboot()
    app = launch(system)
    check(system, screen, generation(ticks), ticks + 2)
    tick(app, 1)
    check(system, screen, generation(ticks + 1), ticks + 3)


OTHER = encode(generation(9))


# The states after the first three are saved as version 1
DAMAGED = {
    'missing': None,
    'cut off': '[1, ["' + OTHER[:300],
    'another version': '[2, ["' + OTHER + '", 5]]',
}
DAMAGED.update((name, json.dumps([1, state])) for name, state in {
    'null': None, 'number': 7, 'text': 'ab', 'empty': [],
    'no colour': [OTHER], 'too many': [OTHER, 5, 5], 'dict': {'a': 1, 'b': 2},
    'board null': [None, 5], 'board number': [5, 5], 'board empty': ['', 5],
    'board not base64': ['?', 5], 'board not ascii': ['\xe9', 5],
    'board short': [OTHER[:-4], 5], 'board padding': [OTHER[:-2], 5],
    'board long': [OTHER[:680] + 'AAAAAAAA', 5],
    'colour 0': [OTHER, 0], 'colour 4096': [OTHER, 4096],
    'colour negative': [OTHER, -1], 'colour float': [OTHER, 5.0],
    'colour text': [OTHER, '5'], 'colour null': [OTHER, None],
    'colour bool': [OTHER, True],
}.items())


@pytest.mark.parametrize('text', DAMAGED.values(), ids=DAMAGED.keys())
def test_a_damaged_save_means_a_new_game(system, screen, text):
    if text is not None:
        put(text)
    app = launch(system)
    check(system, screen, SEED, 1)
    tick(app, 1)
    check(system, screen, generation(1), 2)
    # and closing repairs it
    close(system)
    launch(system)
    check(system, screen, generation(1), 3)


def test_touch_starts_again(system, screen):
    app = launch(system)
    tick(app, 3)
    app.touch((5, 120, 120))
    check(system, screen, SEED, 5)
    tick(app, 2)
    check(system, screen, generation(2), 7)
    close(system)

    app = launch(system)
    check(system, screen, generation(2), 8)
    app.touch((5, 120, 120))
    check(system, screen, SEED, 9)
    # The new start is what is kept
    close(system)
    tick(launch(system), 1)
    check(system, screen, generation(1), 11)


@pytest.mark.parametrize('saved', [False, True])
@pytest.mark.parametrize('failing', [1, 2])
def test_no_room_for_a_board(system, screen, monkeypatch, saved, failing):
    ticks = 0
    if saved:
        ticks = 3
        tick(launch(system), ticks)
        close(system)
        with open(FILE) as f:
            before = f.read()
    calls = []
    real = array.array

    def fail(*args):
        # Drawing the watch face makes arrays too, but not of this size
        if len(args) == 2 and isinstance(args[1], bytes) \
                and len(args[1]) == 512:
            calls.append(args)
            if len(calls) == failing:
                raise MemoryError()
        return real(*args)
    with monkeypatch.context() as m:
        m.setattr(array, 'array', fail)
        system.switch(entry(system))
    assert len(calls) == failing
    assert system.app is system.quick_ring[0]
    assert os.path.exists(FILE) == saved
    if saved:
        with open(FILE) as f:
            assert f.read() == before

    launch(system)
    check(system, screen, generation(ticks), ticks + 1 + saved)


def test_ticks_reuse_the_two_boards(system, monkeypatch):
    app = launch(system)
    boards = {id(app._board), id(app._next_board)}
    assert len(boards) == 2
    monkeypatch.setattr(array, 'array', None)
    for _ in range(4):
        app.tick(1)
        assert {id(app._board), id(app._next_board)} == boards
        assert len(bytes(app._board)) == len(bytes(app._next_board)) == 512
    app.touch((5, 120, 120))
    assert {id(app._board), id(app._next_board)} == boards


def test_closing_releases_everything(system):
    found = entry(system)
    for _ in range(3):
        app = launch(system)
        refs = _refs(app)
        tick(app, 1)
        del app
        close(system)
        gc.collect()
        assert _dead(refs)
        assert MODULE not in sys.modules
        assert not hasattr(sys.modules['apps.user'], 'game_of_life')
        assert entry(system) is found
