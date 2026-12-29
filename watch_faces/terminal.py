# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2026 wasp-os contributors

"""Terminal watch face
~~~~~~~~~~~~~~~~~~~~~~

A watch face styled as a terminal session, modelled on the InfiniTime
terminal watch face.

.. figure:: res/screenshots/TerminalApp.png
    :width: 179

Between two shell prompts it shows the time and date, the battery level
(with a charging indicator), the step count and the Bluetooth connection
state as labelled rows. Heart rate is always shown as ``---``: wasp-os
does not measure it continuously, and this face never starts the sensor.
Weather appears when the phone has already sent it; the face never fetches
weather itself, and shows ``---`` until then.
"""

import wasp
import fonts

# Terminal-inspired colours (RGB565), like the InfiniTime reference
GREEN = 0x166a    # time
BLUE = 0x03ff     # date
YELLOW = 0xfee0   # weather
ORANGE = 0xfc00   # steps

PROMPT1 = 'user@watch:~ $ now'
PROMPT2 = 'user@watch:~ $'

TOP = 4           # y of the first row
ROW = 21          # row pitch: ten rows fit 240 pixels
VALUE_X = 84      # x of the value, after a seven character label


class TerminalApp():
    """Terminal-style watch face."""
    NAME = 'Terminal'

    def foreground(self):
        """Activate the application."""
        self._draw(True)
        wasp.system.request_tick(1000)

    def preview(self):
        """Provide a preview for the watch face selection."""
        self._draw(True)

    def sleep(self):
        """Prepare to enter the low power mode.

        :returns: True, which tells the system manager to stay on this
                  face while the watch is asleep.
        """
        return True

    def wake(self):
        """Return from low power mode and refresh the display."""
        self._draw()

    def tick(self, ticks):
        """Periodic callback to update the display."""
        self._draw()

    def _weather(self):
        """The temperature the phone reported, or None."""
        temp = wasp.system.weatherinfo.get('temp')
        if temp is None:
            return None
        temp -= 273.15
        if wasp.system.units == 'Imperial':
            return '{}°F'.format(round(temp * 1.8 + 32))
        return '{}°C'.format(round(temp))

    def _lines(self):
        """The rows to show, as (label, label colour, value, value colour)."""
        hi = wasp.system.theme('bright')
        lo = wasp.system.theme('mid')

        now = wasp.watch.rtc.get_localtime()
        battery = wasp.watch.battery
        charging = ' Charging' if battery.charging() else ''

        weather = self._weather()
        if weather is None:
            weather = '---'

        if not wasp.system.bluetooth:
            stat = ('Disabled', lo)
        elif wasp.watch.connected():
            stat = ('Connected', wasp.system.theme('ble'))
        else:
            stat = ('Disconnected', lo)

        lines = []
        if wasp.system.notifications:
            lines.append(('[1]+ Notify', hi, '', hi))
        lines.append((PROMPT1, lo, '', lo))
        lines.append(('[TIME]', hi,
                      '{:02d}:{:02d}:{:02d}'.format(now[3], now[4], now[5]),
                      GREEN))
        lines.append(('[DATE]', hi,
                      '{:04d}-{:02d}-{:02d}'.format(now[0], now[1], now[2]),
                      BLUE))
        lines.append(('[BATT]', hi,
                      '{}%{}'.format(battery.level(), charging), hi))
        lines.append(('[STEP]', hi,
                      '{} steps'.format(wasp.watch.accel.steps), ORANGE))
        lines.append(('[L_HR]', hi, '---', lo))
        lines.append(('[WTHR]', hi, weather, YELLOW))
        lines.append(('[STAT]', hi, stat[0], stat[1]))
        lines.append((PROMPT2, lo, '', lo))
        return tuple(lines)

    def _draw(self, redraw=False):
        """Draw or lazily update the display."""
        draw = wasp.watch.drawable
        lines = self._lines()
        old = getattr(self, '_rows', None)

        if redraw or len(lines) != (len(old) if old else 0):
            # Full redraw: the notification row shifts every row
            draw.fill()
            draw.set_font(fonts.mono18)
            for i, line in enumerate(lines):
                self._row(draw, line, i)
        else:
            for i, (line, prev) in enumerate(zip(lines, old)):
                if line != prev:
                    draw.fill(0, 0, TOP + i * ROW, 240, fonts.mono18.height())
                    self._row(draw, line, i)
        self._rows = lines

    def _row(self, draw, line, index):
        """Draw one (label, value) row at its position."""
        (label, lcol, value, vcol) = line
        y = TOP + index * ROW
        draw.set_color(lcol)
        draw.string(label, 0, y)
        if value:
            draw.set_color(vcol)
            draw.string(value, VALUE_X, y)
