# SPDX-License-Identifier: LGPL-3.0-or-later
"""The order in which the capacity workload enables apps.

Fixed, so that two versions of wasp-os are tried with the same apps in the same
order: sorting by size would reorder them whenever an app changed. Terminal and
Game of Life come first so that both are always exercised; the rest went from
small to large when this was written. Editing it makes earlier baselines
incomparable. A new app may be left out, and then takes no part.
"""

FROZEN = (
    'terminal', 'game_of_life', 'hello', 'read_me', 'week_clock',
    'flashlight', 'haiku', 'sports', 'faces', 'resistor_clock', 'stopwatch',
    'dual_clock', 'phone_finder', 'chrono', 'heart', 'clock',
    'fibonacci_clock', 'template', 'beacon', 'calculator', 'level', 'timer',
    'weather', 'word_clock', 'morse', 'snake', 'gallery', 'music_player',
    'play2048', 'pixel_clock', 'four_in_a_row', 'puzzle15', 'test', 'demo',
    'pomodoro', 'alarm', 'papier', 'filler00', 'filler01', 'filler02',
    'filler03', 'filler04', 'filler05', 'filler06', 'filler07', 'filler08',
    'filler09', 'filler10', 'filler11',
)

UPLOADED = (
    'terminal', 'game_of_life', 'read_me', 'hello', 'week_clock', 'haiku',
    'flashlight', 'resistor_clock', 'chrono', 'template', 'dual_clock',
    'faces', 'fibonacci_clock', 'heart', 'sports', 'clock', 'phone_finder',
    'stopwatch', 'beacon', 'level', 'morse', 'word_clock', 'calculator',
    'weather', 'timer', 'snake', 'gallery', 'pixel_clock', 'music_player',
    'four_in_a_row', 'play2048', 'puzzle15', 'demo', 'papier', 'pomodoro',
    'test', 'alarm', 'filler00', 'filler01', 'filler02', 'filler03',
    'filler04', 'filler05', 'filler06', 'filler07', 'filler08', 'filler09',
    'filler10', 'filler11',
)
