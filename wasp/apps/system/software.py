# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2020 Daniel Thompson
"""Software
~~~~~~~~~~~

A tool to enable/disable applications.

.. figure:: res/screenshots/SoftwareApp.png
    :width: 179

Most applications are disabled by default at boot in order to conserve
RAM (which is in short supply and very useful to anyone wanting to
write an application). This tools allows us to boot and conserve RAM
whilst still allowing users to activate so many awesome applications!
"""

import wasp
import icons
import os
import gc
import appregistry


class SoftwareApp():
    """Enable and disable applications."""
    NAME = 'Software'
    ICON = icons.software

    def foreground(self):
        """Activate the application."""

        apps = list(appregistry.software_list)

        # Handle user-loaded applications
        try:
            for app in os.listdir('apps'):
                name = None
                if app.endswith('.py'):
                    name = app[:-3]
                if app.endswith('.mpy'):
                    name = app[:-4]
                if name:
                    # Don't add apps that already exist (prioritize frozen apps)
                    load = True
                    for module, _ in apps:
                        if module[module.rindex('.') + 1:] == name:
                           load = False
                           break
                    if load:
                        apps.append(('apps.' + name,
                                     self._snake_case_to_pascal_case(name)))
                        # Left until later, the garbage would scatter the names
                        # over the heap, with no room between for an app
                        gc.collect()
        except OSError:
            # apps does not exist...
            pass

        # Alphabetical, five to a page. Only the page on screen has
        # checkboxes: see _bind_page()
        apps.sort(key=lambda app: app[1].lower())

        # Get the initial state for the checkboxes, one byte for each app.
        # An app that is not loaded is in the ring as an entry naming its
        # class in CLASS, not as an instance of it.
        ticks = bytearray(len(apps))
        for i, (_, label) in enumerate(apps):
            label = label.replace(' ', '')
            for app in wasp.system.launcher_ring:
                if (getattr(app, 'CLASS', None)
                        or type(app).__name__).startswith(label):
                    ticks[i] = True
                    break

        self.si = wasp.widgets.ScrollIndicator()
        self.page = 0
        self.db = apps
        self.ticks = ticks
        self._bind_page()

        self._draw()
        wasp.system.request_event(wasp.EventMask.TOUCH |
                                  wasp.EventMask.SWIPE_UPDOWN)

    def _bind_page(self):
        """Make the checkboxes for the page on screen."""
        # Let go of the old page first, so that both are never held at once
        self.widgets = None
        widgets = []
        for _, label in self.get_page():
            row = len(widgets)
            checkbox = wasp.widgets.Checkbox(0, row * 40, label)
            checkbox.state = bool(self.ticks[self.page * 5 + row])
            widgets.append(checkbox)
        self.widgets = widgets

    def background(self):
        wasp.system.save_settings(apps=[
            '{}.{}App'.format(module, label.replace(' ', ''))
            for (module, label), tick in zip(self.db, self.ticks) if tick])
        self.si = None
        self.page = None
        self.db = None
        self.ticks = None
        self.widgets = None

    def get_page(self):
        i = self.page * 5
        return self.db[i:i+5]

    def swipe(self, event):
        """Notify the application of a touchscreen swipe event."""
        if not self.db:
            return
        page = self.page
        pages = (len(self.db)-1) // 5
        if event[0] == wasp.EventType.DOWN:
            page = page - 1 if page > 0 else pages
        if event[0] == wasp.EventType.UP:
            page = page + 1 if page < pages else 0
        self.page = page

        mute = wasp.watch.display.mute
        mute(True)
        self._bind_page()
        self._draw()
        mute(False)

    def touch(self, event):
        """Notify the application of a touchscreen touch event."""
        for row, (module, label) in enumerate(self.get_page()):
            checkbox = self.widgets[row]
            if checkbox.touch(event):
                label = label.replace(' ', '')
                if checkbox.state:
                    gc.collect()
                    count = len(wasp.system.launcher_ring)
                    wasp.system.register('{}.{}App'.format(module, label),
                                         no_except=True)
                    if len(wasp.system.launcher_ring) == count:
                        # It did not load: untick it again
                        checkbox.state = False
                        checkbox.update()
                        wasp.watch.vibrator.pulse()
                else:
                    for app in wasp.system.launcher_ring:
                        if (getattr(app, 'CLASS', None)
                                or type(app).__name__).startswith(label):
                            wasp.system.launcher_ring.remove(app)
                            break
                self.ticks[self.page * 5 + row] = checkbox.state
                break

    def _draw(self):
        """Draw the display from scratch."""
        wasp.watch.drawable.fill()
        self.si.draw()
        for checkbox in self.widgets:
            checkbox.draw()

    @staticmethod
    def _snake_case_to_pascal_case(s):
        out = ''
        for word in s.split('_'):
            out = out + word[:1].upper() + word[1:]
        return out
