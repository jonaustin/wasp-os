# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2020 Johannes Wache
"""Calculator
~~~~~~~~~~~~~

This is a simple calculator app that uses the build-in eval() function to
compute the solution.

.. figure:: res/screenshots/CalculatorApp.png
    :width: 179
"""

import wasp, fonts, icons

fields = ( '789+('
           '456-)'
           '123*^'
           'C0./=' )

class CalculatorApp():
    ON_DEMAND = True
    NAME = 'Calc'
    ICON = icons.calc

    def __init__(self):
        self.output = ""

    def save_state(self):
        return self.output

    def restore_state(self, state):
        if isinstance(state, str):
            self.output = state

    def foreground(self):
        self._draw()
        self._update()
        wasp.system.request_event(wasp.EventMask.TOUCH)

    def touch(self, event):
        if (event[2] < 48):
            if (event[1] > 200): # undo button pressed
                if (self.output != ""):
                    self.output = self.output[:-1]
        else:
            x = event[1] // 47
            y = (event[2] // 48) - 1

            # Error handling for touching at the border
            if x > 4:
                x = 4
            if y > 3:
                y = 3
            button_pressed = fields[x + 5*y]
            if (button_pressed == "C"):
                self.output = ""
            elif (button_pressed == "="):
                try:
                    self.output = _fit(eval(self.output.replace('^', '**')))
                except:
                    wasp.watch.vibrator.pulse()
            else:
                self.output +=  button_pressed
        self._update()

    def _draw(self):
        draw = wasp.watch.drawable
        theme = wasp.system.theme
        line = draw.line
        fill = draw.fill

        hi = theme('bright')
        lo = theme('mid')
        mid = draw.lighten(lo, 2)
        bg = draw.darken(theme('ui'), theme('contrast'))
        bg2 = draw.darken(bg, 2)

        # Draw the background
        fill(0, 0, 0, 239, 47)
        fill(0, 236, 239, 3)
        fill(bg, 141, 48, 239-141, 236-48)
        fill(bg2, 0, 48, 141, 236-48)

        # Make grid:
        draw.set_color(lo)
        for i in range(4):
            # horizontal lines
            line(x0=0,y0=(i+1)*47,x1=239,y1=(i+1)*47)
            # vertical lines
            line(x0=(i+1)*47,y0=47,x1=(i+1)*47,y1=235)
        line(x0=0, y0=47, x1=0, y1=236)
        line(x0=239, y0=47, x1=239, y1=236)
        line(x0=0, y0=236, x1=239, y1=236)

        # Draw button labels
        draw.set_color(hi, bg2)
        for x in range(5):
            if x == 3:
                draw.set_color(mid, bg)
            for y in range(4):
                label = fields[x + 5*y]
                if (x == 0):
                    draw.string(label, x*47+14, y*47+60)
                else:
                    draw.string(label, x*47+16, y*47+60)
        draw.set_color(hi)
        draw.string("<", 215, 10)
    
    def _update(self):
        output = self.output if len(self.output) < 12 else self.output[len(self.output)-12:]
        wasp.watch.drawable.string(output, 0, 14, width=200, justify=1)


def _fit(value):
    """Show a result in the 12 characters the display has room for."""
    text = str(value)
    if len(text) <= 12 or not isinstance(value, (int, float)):
        return text[:12]
    # Fewer digits rather than dropping the end of the number
    for precision in range(11, 0, -1):
        text = ('%.' + str(precision) + 'g') % value
        if len(text) <= 12:
            break
    return text
