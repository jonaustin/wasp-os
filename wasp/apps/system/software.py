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
        except OSError:
            # apps does not exist...
            pass

        # Alphabetical, five to a page. Only the page on screen has
        # checkboxes: see _bind_page()
        apps.sort(key=lambda app: app[1].lower())
        db = []
        for module, label in apps:
            # Get the initial state for the checkboxes
            state = False
            stripped = label.replace(' ', '')
            for app in wasp.system.launcher_ring:
                if type(app).__name__.startswith(stripped):
                    state = True
                    break
            db.append([module, label, state])

        self.si = wasp.widgets.ScrollIndicator()
        self.page = 0
        self.db = db
        self._bind_page()

        self._draw()
        wasp.system.request_event(wasp.EventMask.TOUCH |
                                  wasp.EventMask.SWIPE_UPDOWN)

    def _bind_page(self):
        """Make the checkboxes for the page on screen."""
        # Let go of the old page first, so that both are never held at once
        self.widgets = None
        widgets = []
        for _, label, state in self.get_page():
            checkbox = wasp.widgets.Checkbox(0, len(widgets) * 40, label)
            checkbox.state = state
            widgets.append(checkbox)
        self.widgets = widgets

    def background(self):
        wasp.system.save_settings(apps=[
            '{}.{}App'.format(module, label.replace(' ', ''))
            for module, label, state in self.db if state])
        self.si = None
        self.page = None
        self.db = None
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
        for entry, checkbox in zip(self.get_page(), self.widgets):
            if checkbox.touch(event):
                module, label, _ = entry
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
                        if type(app).__name__.startswith(label):
                            wasp.system.launcher_ring.remove(app)
                            break
                entry[2] = checkbox.state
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
