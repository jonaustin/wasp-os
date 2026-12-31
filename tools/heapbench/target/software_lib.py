# SPDX-License-Identifier: LGPL-3.0-or-later
"""Heap trace of the Software app over a long list (see trace_software.py).

Frozen, so that its own bytecode is not on the heap it measures. Without an
entry to tick, no app is enabled or disabled, so no import happens between the
checkpoints.
"""

import sys

import common

# A constant, so that it costs no heap, like the frozen appregistry it replaces
CATALOGUE = (
    ('apps.user.alarm', 'Alarm'),
    ('apps.user.beacon', 'Beacon'),
    ('apps.user.calculator', 'Calculator'),
    ('apps.user.chrono', 'Chrono'),
    ('apps.user.clock', 'Clock'),
    ('apps.user.dual_clock', 'DualClock'),
    ('apps.user.faces', 'Faces'),
    ('apps.user.fibonacci_clock', 'FibonacciClock'),
    ('apps.user.flashlight', 'Flashlight'),
    ('apps.user.four_in_a_row', 'FourInARow'),
    ('apps.user.gallery', 'Gallery'),
    ('apps.user.game_of_life', 'GameOfLife'),
    ('apps.user.haiku', 'Haiku'),
    ('apps.user.level', 'Level'),
    ('apps.user.morse', 'Morse'),
    ('apps.user.music_player', 'MusicPlayer'),
    ('apps.user.phone_finder', 'PhoneFinder'),
    ('apps.user.play2048', 'Play2048'),
    ('apps.user.pomodoro', 'Pomodoro'),
    ('apps.user.puzzle15', 'Puzzle15'),
    ('apps.user.snake', 'Snake'),
    ('apps.user.sports', 'Sports'),
    ('apps.user.terminal', 'Terminal'),
    ('apps.user.timer', 'Timer'),
)


def tick(tracer, wasp, system, app, n):
    """Open Software, tick (or untick) entry ``n`` and tell what became of it."""
    system.switch(app)
    if n >= len(app.db):
        tracer.note('no such entry', entries=len(app.db))
        return
    for _ in range(n // 5):
        app.swipe((wasp.EventType.UP, 120, 120))
    before = len(system.launcher_ring)
    app.touch((wasp.EventType.TOUCH, 120, n % 5 * 40 + 20))
    change = len(system.launcher_ring) - before
    tracer.checkpoint('software:tick', status='ok' if change else 'failed',
                      module=app.db[n][0], change=change)


def main():
    common.setup_path()
    common.parse_flags()
    tracer = common.Tracer(label='software')
    count = int(sys.argv[1]) if len(sys.argv) > 1 else len(CATALOGUE)

    wasp, system, face = common.boot_system(tracer)
    import appregistry
    appregistry.software_list = CATALOGUE[:count]
    for app in system.launcher_ring:
        if type(app).__name__ == 'SoftwareApp':
            break
    else:
        raise RuntimeError('Software is not in the launcher ring')
    up = (wasp.EventType.UP, 120, 120)

    if len(sys.argv) > 2:
        tick(tracer, wasp, system, app, int(sys.argv[2]))
        return

    tracer.checkpoint('software:before')
    for n in range(1, 4):
        stage = 'software:{}:'.format(n)
        common.reset_low_water()
        system.switch(app)
        # free: the room there is to load an app that is ticked now
        tracer.checkpoint(stage + 'open', sample_low=True)
        entries = len(app.db)
        common.reset_low_water()
        for _ in range((entries + 4) // 5):
            app.swipe(up)
        tracer.checkpoint(stage + 'paged', sample_low=True)
        common.reset_low_water()
        system.switch(face)
        tracer.checkpoint(stage + 'exit', sample_low=True)
        # The fixture's uploads are listed as well as the catalogue
        tracer.note('listed apps', entries=entries)
    sys.stdout.flush()
