# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2020-21 Daniel Thompson

"""Settings application
~~~~~~~~~~~~~~~~~~~~~~~

Allows a very small set of user preferences (including the date and
time) to be set on the device itself. Switching Bluetooth off stops the
watch advertising and drops any connection, so nobody can find it or
reach its console until it is switched on again.

.. figure:: res/screenshots/SettingsApp.png
    :width: 179

.. note::

    The settings tool is not expected to comprehensively present every
    user configurable preference. Some are better presented via a
    companion app and some particular exotic ones are perhaps best
    managed with a user-provided ``main.py``.
"""


import wasp
import fonts
import icons

class SettingsApp():
    """Settings application."""
    NAME = 'Settings'
    ICON = icons.settings
    _units = ['Metric', 'Imperial']

    def __init__(self):
        # Only lightweight state here: the page controls are built for the
        # page on screen and released on navigation and exit (see
        # _build_controls() and background()), so an idle Settings keeps no
        # widgets. Values are re-read from the system on every visit.
        self._settings = ['Brightness', 'Notification Level', 'Time', 'Date', 'Units', 'Bluetooth']
        self._sett_index = 0
        self._current_setting = self._settings[0]
        self._controls = None

    def foreground(self):
        self._draw()
        wasp.system.request_event(wasp.EventMask.TOUCH)
        wasp.system.request_event(wasp.EventMask.SWIPE_UPDOWN)
        wasp.system.request_event(wasp.EventMask.SWIPE_LEFTRIGHT)

    def background(self):
        wasp.system.save_settings()
        # Keep only the navigation state; the page controls are rebuilt
        # from the current values on the next visit.
        self._controls = None

    def _build_controls(self):
        """Build the widgets for the page on screen, releasing any others.

        The previous page's controls go with the holder being cleared, so
        at most one page's widgets exist at a time. Values are re-read
        from the system and the clock on every build, so changes made
        while this app was in the background show up on the next visit.
        """
        self._controls = None
        page = self._current_setting
        indicator = wasp.widgets.ScrollIndicator()
        if page == 'Brightness':
            slider = wasp.widgets.Slider(3, 10, 90)
            slider.value = wasp.system.brightness - 1
            self._controls = (slider, indicator)
        elif page == 'Notification Level':
            slider = wasp.widgets.Slider(3, 10, 90)
            slider.value = wasp.system.notify_level - 1
            self._controls = (slider, indicator)
        elif page == 'Time':
            now = wasp.watch.rtc.get_localtime()
            hh = wasp.widgets.Spinner(50, 60, 0, 23, 2)
            mm = wasp.widgets.Spinner(130, 60, 0, 59, 2)
            hh.value = now[3]
            mm.value = now[4]
            self._controls = (hh, mm, indicator)
        elif page == 'Date':
            now = wasp.watch.rtc.get_localtime()
            dd = wasp.widgets.Spinner(20, 60, 1, 31, 1)
            mm = wasp.widgets.Spinner(90, 60, 1, 12, 1)
            yy = wasp.widgets.Spinner(160, 60, 20, 60, 2)
            dd.value = now[2]
            mm.value = now[1]
            yy.value = now[0] - 2000
            self._controls = (dd, mm, yy, indicator)
        elif page in ('Units', 'Bluetooth'):
            button = wasp.widgets.Button(32, 90, 176, 48, "Change")
            self._controls = (button, indicator)

    def touch(self, event):
        controls = self._controls
        if controls is None:
            # An event that arrived before the page was drawn (for example
            # just after backgrounding): redraw rather than raise.
            self._draw()
            return
        if self._current_setting == 'Brightness':
            controls[0].touch(event)
            wasp.system.brightness = controls[0].value + 1
        elif self._current_setting == 'Notification Level':
            controls[0].touch(event)
            wasp.system.notify_level = controls[0].value + 1
        elif self._current_setting == 'Time':
            if controls[0].touch(event) or controls[1].touch(event):
                now = list(wasp.watch.rtc.get_localtime())
                now[3] = controls[0].value
                now[4] = controls[1].value
                wasp.watch.rtc.set_localtime(now)
        elif self._current_setting == 'Date':
            if controls[0].touch(event) or controls[1].touch(event) \
                    or controls[2].touch(event):
                now = list(wasp.watch.rtc.get_localtime())
                now[0] = controls[2].value + 2000
                now[1] = controls[1].value
                now[2] = controls[0].value
                wasp.watch.rtc.set_localtime(now)
        elif self._current_setting == 'Units':
            if controls[0].touch(event):
                units = self._units
                wasp.system.units = units[(units.index(wasp.system.units) + 1) % len(units)]
        elif self._current_setting == 'Bluetooth':
            if controls[0].touch(event):
                wasp.system.bluetooth = not wasp.system.bluetooth
                self._draw()
                return
        self._update()

    def swipe(self, event):
        """Handle swipes.

        Up and down move between settings. A left or right swipe along a
        slider moves it one step in that direction: the touch controller
        reports a drag as a swipe. Any other left or right swipe navigates
        away as usual.
        """
        if self._controls is None:
            # An event that arrived before the page was drawn (for example
            # just after backgrounding): redraw rather than raise.
            self._draw()
            return
        if event[0] == wasp.EventType.UP:
            self._sett_index += 1
            self._draw()
        elif event[0] == wasp.EventType.DOWN:
            self._sett_index -= 1
            self._draw()
        elif self._current_setting in ('Brightness', 'Notification Level') \
                and 60 <= event[2] < 160:
            # Along the slider row. The swipe is reported near where it
            # started, so step in its direction rather than jump to it.
            step = 1 if event[0] == wasp.EventType.RIGHT else -1
            if self._current_setting == 'Brightness':
                wasp.system.brightness = min(max(wasp.system.brightness + step, 1), 3)
                self._controls[0].value = wasp.system.brightness - 1
            else:
                wasp.system.notify_level = min(max(wasp.system.notify_level + step, 1), 3)
                self._controls[0].value = wasp.system.notify_level - 1
            self._update()
        else:
            return True

    def _draw(self):
        """Redraw the display from scratch."""
        draw = wasp.watch.drawable
        mute = wasp.watch.display.mute
        self._current_setting = self._settings[self._sett_index % len(self._settings)]
        self._build_controls()
        mute(True)
        draw.fill()
        draw.set_color(wasp.system.theme('bright'))
        draw.set_font(fonts.sans24)
        draw.string(self._current_setting, 0, 6, width=240)
        if self._current_setting == 'Brightness':
            self._controls[0].draw()
        elif self._current_setting == 'Notification Level':
            self._controls[0].draw()
        elif self._current_setting == 'Time':
            draw.set_font(fonts.sans28)
            draw.string(':', 110, 120-14, width=20)
            self._controls[0].draw()
            self._controls[1].draw()
        elif self._current_setting == 'Date':
            self._controls[0].draw()
            self._controls[1].draw()
            self._controls[2].draw()
            draw.set_font(fonts.sans24)
            draw.string('DD    MM    YY',0,180, width=240)
        elif self._current_setting in ('Units', 'Bluetooth'):
            self._controls[0].draw()
        self._controls[-1].draw()
        self._update()
        mute(False)

    def _update(self):
        draw = wasp.watch.drawable
        draw.set_color(wasp.system.theme('bright'))
        if self._current_setting == 'Brightness':
            if wasp.system.brightness == 3:
                say = "High"
            elif wasp.system.brightness == 2:
                say = "Mid"
            else:
                say = "Low"
            self._controls[0].update()
            draw.string(say, 0, 150, width=240)
        elif self._current_setting == 'Notification Level':
            if wasp.system.notify_level == 3:
                say = "High"
            elif wasp.system.notify_level == 2:
                say = "Mid"
            else:
                say = "Silent"
            self._controls[0].update()
            draw.string(say, 0, 150, width=240)
        elif self._current_setting == 'Units':
            draw.string(wasp.system.units, 0, 150, width=240)
        elif self._current_setting == 'Bluetooth':
            on = wasp.system.bluetooth
            draw.string('On' if on else 'Off', 0, 150, width=240)
            draw.set_font(fonts.sans18)
            draw.string('Phones can connect' if on else
                        'Hidden: no connections', 0, 190, width=240)
            draw.set_font(fonts.sans24)
