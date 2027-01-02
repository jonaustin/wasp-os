# SPDX-License-Identifier: LGPL-3.0-or-later
# Copyright (C) 2020 Daniel Thompson
"""Wasp-os system manager
~~~~~~~~~~~~~~~~~~~~~~~~~

.. data:: wasp.system

    wasp.system is the system-wide singleton instance of :py:class:`.Manager`.
    Application must use this instance to access the system services provided
    by the manager.

.. data:: wasp.watch

    wasp.watch is an import of :py:mod:`watch` and is simply provided as a
    shortcut (and to reduce memory by keeping it out of other namespaces).
"""
import micropython

# Gadgetbridge opens with a Ctrl-C, which must not stop main.py halfway
micropython.kbd_intr(-1)

import gc
import json
import machine
import os
import steplogger
import sys
import time
import watch
import widgets
import appregistry
import icons

from micropython import const

from apps.system.launcher import LauncherApp
from apps.system.pager import PagerApp, CrashApp, NotificationApp
from apps.system.step_counter import StepCounterApp

class EventType():
    """Enumerated interface actions.

    MicroPython does not implement the enum module so EventType
    is simply a regular object which acts as a namespace.
    """
    DOWN = 1
    UP = 2
    LEFT = 3
    RIGHT = 4
    TOUCH = 5

    HOME = 255
    BACK = 254
    NEXT = 253

class EventMask():
    """Enumerated event masks.
    """
    TOUCH = 0x0001
    SWIPE_LEFTRIGHT = 0x0002
    SWIPE_UPDOWN = 0x0004
    BUTTON = 0x0008
    NEXT = 0x0010

class PinHandler():
    """Pin (and Signal) event generator.

    TODO: Currently this driver doesn't actually implement any
    debounce but it will!
    """

    def __init__(self, pin):
        """
        :param Pin pin: The pin to generate events from
        """
        self._pin = pin
        self._value = pin.value()

    def get_event(self):
        """Receive a pin change event.

        Check for a pending pin change event and, if an event is pending,
        return it.

        :return: boolean of the pin state if an event is received, None
                 otherwise.
        """
        new_value = self._pin.value()
        if self._value == new_value:
            return None

        self._value = new_value
        return new_value

# Liveness signal for the watchdog, if the board provides one (see
# boards/pinetime/watch.py.in): calling it on every tick proves that the
# system manager is still running.
_alive = getattr(watch, 'alive', None)

# The watchdog's Hang exception, if the board provides one.  The browser
# watch defines it on the watch module; the hardware boards get it from
# waspnrf, which their watch module has already imported.  Recovery must
# never turn a hang into a friendly message: the exception has to reach the
# manager's crash path.
_Hang = getattr(watch, 'Hang', None)
if _Hang is None:
    _Hang = getattr(sys.modules.get('waspnrf'), 'Hang', None)

# Switching off before the battery runs flat, if the board can (see
# System._check_battery)
_power_off = getattr(watch, 'power_off', None)
_POWER_OFF_MV = 3400

def _is_hang(exc):
    """Whether exc is the watchdog's Hang, which must not be recovered."""
    return _Hang is not None and isinstance(exc, _Hang)

def _key_app(d):
    """Get a sort key for apps."""
    return d.NAME

def _key_alarm(d):
    """Get a sort key for alarms."""
    return d[0]

class OnDemandEntry():
    """A launcher entry for an application loaded when opened.

    Holds only what the launcher shows (NAME and ICON) and what is needed
    to load the application when it is opened: its class name and dotted
    module path. The application is not imported until the entry is
    opened.
    """
    def __init__(self, module, cls, name, icon):
        self.MODULE = module
        self.CLASS = cls
        self.NAME = name
        self.ICON = icon

    def load(self):
        return _load_app(self.MODULE)


class _UploadEntry(OnDemandEntry):
    def load(self):
        # An old tool may have replaced this file since registration. Never
        # give an untagged replacement the previous app's unload contract.
        gc.collect()
        current = _upload_entry(self.MODULE)
        if (not current or current.NAME != self.NAME or
                current.ICON is not self.ICON or current.file != self.file):
            raise ImportError(self.MODULE)
        stem = self.file[5:self.file.rindex('.')]
        current = None
        gc.collect()
        # /flash/apps is on sys.path. Import only once, not first as a
        # package and again if the app itself raises ImportError.
        # A root file/package would shadow apps/ on the watch. Don't run
        # it, or displace an unrelated module that already owns this name.
        for candidate in (stem, stem + '.py', stem + '.mpy', 'apps/' + stem):
            try:
                os.stat(candidate)
            except OSError as e:
                if e.args[0] != 2:
                    raise
            else:
                raise ImportError(stem)
        cached = sys.modules.get(stem)
        if cached is not None:
            self._check_origin(cached)
            # Its owner can keep using the old copy across an update.
            del sys.modules[stem]
        try:
            module = __import__(stem)
            self._check_origin(module)
            return getattr(module, self.CLASS)()
        finally:
            if cached is not None:
                sys.modules[stem] = cached
            elif stem in sys.modules:
                del sys.modules[stem]

    def _check_origin(self, module):
        origin = getattr(module, '__file__', '')
        if origin != self.file and not origin.endswith('/' + self.file):
            raise ImportError(self.file)


def _upload_entry(path):
    """Read only the winning file's final wasptool record, never its code."""
    if not path.startswith('apps.') or path.count('.') != 2:
        return
    _, stem, cls = path.split('.')
    if (not stem or stem[0].isdigit() or cls in (
            'AlarmApp', 'TimerApp', 'PomodoroApp', 'StopwatchApp',
            'HeartApp', 'StepCounterApp')):
        return
    for c in stem:
        if c != '_' and not c.isalpha() and not c.isdigit():
            return
    for ext in ('py', 'mpy'):
        file = 'apps/' + stem + '.' + ext
        try:
            f = open(file, 'rb')
        except OSError as e:
            if e.args[0] == 2:
                continue
            raise
        with f:
            size = f.seek(0, 2)
            start = max(0, size - 128)
            f.seek(start)
            tail = f.read(128)
        return _parse_upload(path, stem, cls, file, ext, start, tail)


def _parse_upload(path, stem, cls, file, ext, start, tail):
    i = tail.rfind(b'\n#wasp1|')
    if i < 0 or not tail.endswith(b'\n') or start + i == 0:
        return
    record = tail[i + 8:-1]
    for c in record:
        if c < 32 or c > 126:
            return
    fields = record.decode().split('|')
    if len(fields) != 5:
        return
    length, kind, target, name, icon = fields
    # Only image data the launcher can blit, so not icons.__name__
    shared = getattr(icons, icon, None)
    if (length != str(start + i) or kind != ext or target != path or
            not 0 < len(name) <= 12 or name[0] == ' ' or
            not isinstance(shared, bytes)):
        return
    for c in name:
        if c != ' ' and not c.isalpha() and not c.isdigit():
            return
    expected = ''
    for word in stem.split('_'):
        expected += word[:1].upper() + word[1:]
    if cls == expected + 'App':
        # A wider label would give draw.string negative padding.
        import fonts
        while fonts.width(fonts.sans24, name) > 120:
            name = name[:-1]
        entry = _UploadEntry(path, cls, name, shared)
        entry.file = file
        return entry


def _load_app(app, release_on_error=True):
    """Import and construct an application, then release its module cache.

    The imported module is dropped from ``sys.modules`` and from its
    parent package after construction, as ``Manager.register()`` has
    always done. On failure the module cache is released only when
    ``release_on_error`` is true; the exception is always re-raised.
    """
    gc.collect()
    modname = app[:app.rindex('.')]
    # Use an explicit namespace: since Python 3.13 exec() inside a
    # function works on a snapshot of the locals, so the import
    # would not be visible to the eval() (and 'del' would fail).
    ns = {}
    release = True
    try:
        try:
            exec('import ' + modname, ns)
        except ImportError:
            if modname.count('.') != 1 or not modname.startswith('apps.'):
                raise
            # Uploaded to /flash/apps, which boot.py puts on sys.path
            modname = modname[5:]
            app = app[5:]
            exec('import ' + modname, ns)
        app = eval(app + '()', ns)
    except Exception:
        release = release_on_error
        raise
    finally:
        ns = None
        if release:
            if modname in sys.modules:
                del sys.modules[modname]
            # The import also bound the module as an attribute of its
            # parent package, which would keep the module and its class
            # alive after the instance has left the ring. Release only
            # the module this function imported: an uploaded app is a
            # top-level module with no parent, and a module whose body
            # failed was never bound. hasattr, not except AttributeError:
            # on the watch delattr of a missing module attribute raises
            # KeyError.
            if '.' in modname:
                i = modname.rindex('.')
                parent, leaf = modname[:i], modname[i + 1:]
                if parent in sys.modules and hasattr(sys.modules[parent], leaf):
                    delattr(sys.modules[parent], leaf)
    return app

# The longest saved state of an on-demand application, as JSON
_STATE_MAX = const(1024)

def _drop_state(path):
    """Delete an application's saved state, if there is any."""
    try:
        os.remove('state/' + path)
    except OSError:
        pass

def _read_state(path):
    """An application's saved state as text, empty if it cannot be read."""
    try:
        with open('state/' + path) as f:
            return f.read(_STATE_MAX + 1)
    except (OSError, ValueError):
        return ''

def _restore_state(app, path):
    """Give a new on-demand application the state it was closed with.

    A file that is missing, damaged or from another STATE_VERSION is
    ignored. Returns False if the application choked on its state: that is
    deleted, and the instance, which may have taken half of it, is no good.
    Running out of memory says nothing about the state, so that is raised.
    """
    if not hasattr(app, 'restore_state'):
        return True
    try:
        version, state = json.loads(_read_state(path))
    except (ValueError, TypeError):
        return True
    try:
        if version == getattr(app, 'STATE_VERSION', 1):
            app.restore_state(state)
    except Exception as e:
        if isinstance(e, MemoryError) or _is_hang(e):
            raise
        _drop_state(path)
        return False
    return True

def _save_state(app, path):
    """Keep the state of an on-demand application that is closing.

    Written to a temporary file first, so that an interruption leaves the
    last good copy, and only if it changed. A failure is recorded, and must
    not stop the application closing.
    """
    if not hasattr(app, 'save_state'):
        return
    try:
        text = json.dumps([getattr(app, 'STATE_VERSION', 1),
                           app.save_state()])
        if len(text) > _STATE_MAX:
            raise ValueError('state too big')
        if _read_state(path) == text:
            return
        try:
            os.mkdir('state')
        except OSError:
            pass
        with open('state/tmp', 'w') as f:
            f.write(text)
        os.rename('state/tmp', 'state/' + path)
    except Exception as e:
        if _is_hang(e):
            raise
        system.note_failure(path, e)

class Manager():
    """Wasp-os system manager

    The manager is responsible for handling top-level UI events and
    dispatching them to the foreground application. It also provides
    services to the application.

    The manager is expected to have a single system-wide instance
    which can be accessed via :py:data:`wasp.system` .
    """

    def __init__(self):
        self.app = None
        self._entry = None

        self.bar = widgets.StatusBar()

        self.quick_ring = []
        self.launcher = LauncherApp()
        self.launcher_ring = []
        self.notifier = NotificationApp()
        self.notifications = {}
        self.musicstate = {}
        self.musicinfo = {}
        self.weatherinfo = {}
        self.units = "Metric"

        self._theme = (
                b'\x7b\xef'     # ble
                b'\x7b\xef'     # scroll-indicator
                b'\x7b\xef'     # battery
                b'\xe7\x3c'     # status-clock
                b'\x7b\xef'     # notify-icon
                b'\xff\xff'     # bright
                b'\xbd\xb6'     # mid
                b'\x39\xff'     # ui
                b'\xff\x00'     # spot1
                b'\xdd\xd0'     # spot2
                b'\x00\x0f'     # contrast
        )

        self.blank_after = 15

        self._alarms = []
        self.failures = []
        self._settings = {}
        self._brightness = 2
        self._notifylevel = 2
        if 'P8' in watch.os.uname().machine:
            self._nfylevels = [0, 225, 450]
        else:
            self._nfylevels = [0, 40, 80]
        self._nfylev_ms = self._nfylevels[self._notifylevel - 1]
        self._button = PinHandler(watch.button)
        self._powered = watch.battery.power()
        self._buzzed = self._powered
        self._power_at = None
        self._charging = watch.battery.charging()
        self._battery_at = 60
        self._battery_low = False
        self._scheduled = False
        self._scheduling = False
        self._leaving = None

    def secondary_init(self):
        global free

        if not self.app:
            # Register default apps if main hasn't put anything on the quick ring
            if not self.quick_ring:
                self.register_defaults()
            self._load_settings()

            # A long filesystem operation in a tick is not a hang (see
            # drivers/nor_flash.py)
            flash = getattr(watch, 'flash', None)
            if _alive and hasattr(flash, 'alive'):
                flash.alive = _alive

            # System start up...
            watch.display.poweron()
            watch.display.mute(True)
            watch.backlight.set(self._brightness)
            self.sleep_at = watch.rtc.uptime + 90
            if watch.free:
                gc.collect()
                free = gc.mem_free()

            self.switch(self.quick_ring[0])

    def register_defaults(self):
        """Register the default applications.

        An application that cannot be loaded, usually because the heap has
        no room left for it, is reported on the console and skipped: it must
        not stop the watch from booting. Once the watch is up, the Software
        app can be used to switch applications off.
        """

        for app in appregistry.autoload_list:
            try:
                self.register(app[0], app[1], app[2], app[3])
            except Exception as e:
                sys.print_exception(e)

        self.register('apps.system.step_counter.StepCounterApp', True, no_except=True)
        self.register('apps.system.settings.SettingsApp', no_except=True)
        self.register('apps.system.software.SoftwareApp', no_except=True)
        self.register('apps.system.about.AboutApp', no_except=True)

    def note_failure(self, name, e):
        """Keep an error that is otherwise only printed on the console.

        The watch has no console at boot, so this is how to find out later
        why an application is missing: ``failures`` lists what failed with
        the text of its latest error, for the last eight things that did.

        Only short text is kept: the error's own arguments could hold on to
        the application that failed, and the heap has no room for that.
        Nothing raised here gets out, as that would stop the boot.

        :param str name: The application's path, or its name
        :param Exception e: The error
        """
        try:
            text = type(e).__name__
            for arg in e.args[:3]:
                if isinstance(arg, str):
                    text += ' ' + arg[:60]
                elif isinstance(arg, int):
                    text += ' ' + str(arg)
                else:
                    text += ' ' + type(arg).__name__
            kept = [f for f in self.failures if f[0] != name][-7:]
            kept.append((name, text[:80]))
            self.failures = kept
        except Exception:
            pass

    def register(self, app, quick_ring=False, watch_face=False, no_except=False):
        """Register an application with the system.

        :param object app: The application to register
        :param object quick_ring: Place the application on the quick ring
        :param object watch_face: Make the new application the default watch face
        :param object no_except: Report, rather than raise, an exception
                                 while importing or instantiating the
                                 application

        The application's module is dropped from ``sys.modules`` and from
        its parent package once the instance is built, so an application
        that is switched off later gives back its module as well as its
        instance.

        A registered on-demand path or a tagged upload, unless requested
        as a quick-ring application or watch face, goes into the ring as
        an :py:class:`OnDemandEntry` instead of being imported: its
        module and class are loaded only when the entry is opened.
        """
        if isinstance(app, str):
            path = app
            try:
                if not quick_ring and not watch_face:
                    if self._register_on_demand(app):
                        return
                app = _load_app(app, release_on_error=no_except)
            except Exception as e:
                # Usually a MemoryError: give back whatever the import
                # managed to allocate, so that the next application has
                # a chance
                app = None
                gc.collect()
                self.note_failure(path, e)
                if not no_except:
                    raise
                sys.print_exception(e)
            if not app:
                return

        # "Special case" for watches that have working step counters!
        # More usefully it allows other apps to detect the presence/absence
        # of a working step counter by looking at wasp.system.steps .
        if isinstance(app, StepCounterApp):
            try:
                self.steps = steplogger.StepLogger(self)
            except Exception as e:
                # Steps still counts without its log
                self.note_failure('StepLogger', e)
                if not no_except:
                    raise
                sys.print_exception(e)

        if watch_face:
            self.quick_ring[0] = app
        elif quick_ring:
            self.quick_ring.append(app)
        else:
            self.launcher_ring.append(app)
            self.launcher_ring.sort(key = _key_app)

    def save_settings(self, **changes):
        """Keep settings over a restart of the watch, such as an update.

        The brightness, notification level, units and Bluetooth are
        always saved.
        Applications pass any other settings as keywords. The settings
        file is only written when something changed.
        """
        settings = dict(self._settings)
        settings.update(changes)
        settings['brightness'] = self._brightness
        settings['notify_level'] = self._notifylevel
        settings['units'] = self.units
        settings['bluetooth'] = self.bluetooth
        if settings == self._settings:
            return
        try:
            with open('settings.json', 'w') as f:
                json.dump(settings, f)
        except OSError:
            return
        self._settings = settings

    def get_setting(self, name, default=None):
        """Return a setting kept by save_settings(), or default."""
        return self._settings.get(name, default)

    def _load_settings(self):
        """Restore the settings kept by save_settings()."""
        try:
            with open('settings.json') as f:
                settings = json.load(f)
        except Exception:
            return
        self._settings = settings
        self._brightness = settings.get('brightness', self._brightness)
        self.notify_level = settings.get('notify_level', self._notifylevel)
        self.units = settings.get('units', self.units)
        self.bluetooth = settings.get('bluetooth', True)

        face = settings.get('face')
        if face and self.quick_ring:
            self.register(face, watch_face=True, no_except=True)

        # The applications enabled with the Software app
        apps = settings.get('apps')
        if apps is not None:
            # An uploaded app may be built in since: go by the class name
            builtin = {label.replace(' ', '') + 'App': module
                       for module, label in appregistry.software_list}
            # An entry for an app that is not loaded is not an instance of
            # its class: it names the class in CLASS instead
            names = [getattr(app, 'CLASS', None) or type(app).__name__
                     for app in self.launcher_ring]
            enabled = [app[app.rindex('.') + 1:] for app in apps]
            for app, name in zip(apps, enabled):
                if name not in names:
                    if name in builtin:
                        app = '{}.{}'.format(builtin[name], name)
                    self.register(app, no_except=True)
            for name in builtin:
                if name not in enabled:
                    for app in self.launcher_ring:
                        if (getattr(app, 'CLASS', None)
                                or type(app).__name__) == name:
                            self.launcher_ring.remove(app)
                            break

            # Delete the saved states of applications that are gone, now
            # that the enabled ones are known, and what an interrupted save
            # left
            try:
                gone = os.listdir('state')
                for app in self.launcher_ring:
                    if getattr(app, 'MODULE', None) in gone:
                        gone.remove(app.MODULE)
                for name in gone:
                    # An upload may be temporarily missing or have failed
                    # to register. Its saved selection still owns the state.
                    if (name in apps and name.startswith('apps.')
                            and name.count('.') == 2):
                        continue
                    _drop_state(name)
            except (OSError, MemoryError):
                pass

    def _register_on_demand(self, path):
        """Add a ring entry for an on-demand application, if path is one.

        Prefer the frozen registry. Only an explicit upload record can
        opt in another path. False means load eagerly as before.
        """
        for module, cls, name, icon in appregistry.on_demand_list:
            if module == path:
                entry = OnDemandEntry(module, cls, name,
                                      getattr(icons, icon[6:]))
                break
        else:
            entry = _upload_entry(path)
            if not entry:
                return False
        for app in self.launcher_ring:
            if (getattr(app, 'CLASS', None)
                    or type(app).__name__) == entry.CLASS:
                return True
        self.launcher_ring.append(entry)
        self.launcher_ring.sort(key=_key_app)
        return True

    def unregister(self, cls):
        """Remove the application of this class from the launcher ring.

        Matches a loaded instance of the class and an on-demand entry for
        it: an entry holds only its class name in CLASS.
        """
        for app in self.launcher_ring:
            if (isinstance(app, cls)
                    or getattr(app, 'CLASS', None) == cls.__name__):
                self.launcher_ring.remove(app)
                break

    @property
    def brightness(self):
        """Cached copy of the brightness current written to the hardware."""
        return self._brightness

    @brightness.setter
    def brightness(self, value):
        self._brightness = value
        watch.backlight.set(self._brightness)

    @property
    def bluetooth(self):
        """Whether phones and computers can find and connect to the watch.

        Switching it off stops advertising and hangs up. The radio stays
        on: firmware without it cannot write to flash.
        """
        return watch.bluetooth()

    @bluetooth.setter
    def bluetooth(self, value):
        watch.bluetooth(value)

    @property
    def notify_level(self):
        """Cached copy of the current notify level"""
        return self._notifylevel

    @notify_level.setter
    def notify_level(self, value):
        self._notifylevel = value
        self._nfylev_ms = self._nfylevels[self._notifylevel - 1]

    @property
    def notify_duration(self):
        """Cached copy of the current vibrator pulse duration in milliseconds"""
        return self._nfylev_ms

    def _clear_on_demand(self):
        """Drop the manager's state for the on-demand app being opened."""
        self.event_mask = 0
        self.tick_period_ms = 0
        self.tick_expiry = None
        self.app = None
        self._entry = None

    def _recover_on_demand(self):
        """Return to the watch face after an on-demand open failed.

        The caller has dropped its own references to the failed application;
        the manager's are dropped here, and the heap collected.  The watch
        face is foregrounded again, then a short message is drawn over it
        with the pager's existing text rendering.  If that message cannot be
        shown, the watch vibrates instead.  The display is unmuted on every
        path, and the watchdog is not fed here.
        """
        self._clear_on_demand()
        gc.collect()
        try:
            self.switch(self.quick_ring[0])
            PagerApp.show_message('Could not open app.')
        except Exception as e:
            if _is_hang(e):
                raise
            watch.vibrator.pulse()
        finally:
            watch.display.mute(False)

    def switch(self, app):
        """Switch to the requested application.

        ``app`` may be a live application instance, or an
        :py:class:`OnDemandEntry` that is loaded when opened and released
        when switched away from.  A failed on-demand open recovers to the
        watch face and leaves the entry in place for another try; an
        ordinary exception from the old application's ``background()`` also
        releases that application.  ``KeyboardInterrupt`` and the watchdog's
        ``Hang`` are never recovered.
        """
        if self.app is app:
            return
        if self._entry is not None and self._entry is app:
            return

        old = self.app
        old_entry = self._entry
        if old:
            if 'background' in dir(old) and old is not self._leaving:
                # wasp-os-yvm.18: a switch made from inside background()
                # must not background this app again, and must not be
                # clobbered when background() returns.  Mark this app as
                # the one leaving; self.app stays this application so
                # scheduled work still dispatches to a real application.
                self._leaving = old
                try:
                    old.background()
                except BaseException as e:
                    self._leaving = None
                    if (isinstance(app, OnDemandEntry)
                            and isinstance(e, Exception) and not _is_hang(e)):
                        # Release the old application before recovering;
                        # the new entry is not loaded.
                        old = None
                        old_entry = None
                        self._recover_on_demand()
                        return
                    # Not recovered here, and KeyboardInterrupt and the
                    # watchdog's Hang nowhere.  Clear out the old app to
                    # ensure we don't recurse when we switch to the CrashApp.
                    # It's a bit freaky but True has an empty directory and
                    # is better than None because it won't re-run the system
                    # start up code.
                    self.app = True
                    self._entry = None
                    old = None
                    old_entry = None
                    raise
                self._leaving = None
                if self.app is not old:
                    # A nested switch from inside background() completed a
                    # full switch and released this app; leave its target.
                    return
            # A crash may come from the state itself: keep the last good one
            if old_entry is not None and not isinstance(app, CrashApp):
                # As above: after a Hang in here the crash switch must not
                # come back to this application
                self.app = True
                self._entry = None
                _save_state(old, old_entry.MODULE)

        # Clear out any configuration from the old application
        self.event_mask = 0
        self.tick_period_ms = 0
        self.tick_expiry = None

        # Drop the manager's references to the old app before collecting it
        was_on_demand = old_entry is not None
        self.app = None
        self._entry = None
        old = None
        old_entry = None

        if isinstance(app, OnDemandEntry):
            try:
                instance = app.load()
                if not _restore_state(instance, app.MODULE):
                    instance = None
                    instance = app.load()
            except Exception as e:
                # It may have been built before the heap ran out
                instance = None
                if _is_hang(e):
                    gc.collect()
                    raise
                # wasp-os-yvm.18: a nested switch during the load won; keep
                # its target.  _load_app() has released the module cache and
                # the half-built instance is garbage.
                if self.app is not None:
                    gc.collect()
                    return
                self._recover_on_demand()
                return
            # wasp-os-yvm.18: a switch completed during the load won; release
            # the superseded instance without foregrounding it.
            if self.app is not None:
                instance = None
                gc.collect()
                return
            self.app = instance
            self._entry = app
        else:
            if was_on_demand:
                gc.collect()
            self.app = app

        if isinstance(app, OnDemandEntry):
            watch.display.mute(True)
            watch.drawable.reset()
            try:
                self.app.foreground()
            except BaseException as e:
                if isinstance(e, Exception) and not _is_hang(e):
                    # foreground() started, so it may have changed state:
                    # give background() one chance to undo what it can.  An
                    # ordinary background() failure still releases the failed
                    # app.  Hang and KeyboardInterrupt propagate.
                    # Its saved state may be why: start afresh next time.
                    if not isinstance(e, MemoryError):
                        _drop_state(app.MODULE)
                    try:
                        if 'background' in dir(self.app):
                            self.app.background()
                    except BaseException as be:
                        if not isinstance(be, Exception) or _is_hang(be):
                            self._clear_on_demand()
                            instance = None
                            raise
                    instance = None
                    self._recover_on_demand()
                    return
                self._clear_on_demand()
                instance = None
                raise
            finally:
                watch.display.mute(False)
        else:
            watch.display.mute(True)
            watch.drawable.reset()
            self.app.foreground()
            watch.display.mute(False)

    def navigate(self, direction=None):
        """Navigate to a new application.

        Left/right navigation is used to switch between applications in the
        quick application ring. Applications on the ring are not permitted
        to subscribe to :py:data`EventMask.SWIPE_LEFTRIGHT` events.

        Swipe up is used to bring up the launcher. Clock applications are not
        permitted to subscribe to :py:data`EventMask.SWIPE_UPDOWN` events since
        they should expect to be the default application (and is important that
        we can trigger the launcher from the default application).

        :param int direction: The direction of the navigation
        """
        app_list = self.quick_ring

        if direction == EventType.LEFT:
            if self.app in app_list:
                i = app_list.index(self.app) + 1
                if i >= len(app_list):
                    i = 0
            else:
                i = 0
            self.switch(app_list[i])
        elif direction == EventType.RIGHT:
            if self.app in app_list:
                i = app_list.index(self.app) - 1
                if i < 0:
                    i = len(app_list)-1
            else:
                i = 0
            self.switch(app_list[i])
        elif direction == EventType.UP:
            self.switch(self.launcher)
        elif direction == EventType.DOWN:
            if self.app != app_list[0]:
                self.switch(app_list[0])
            else:
                if len(self.notifications):
                    self.switch(self.notifier)
                else:
                    # Nothing to notify... we must handle that here
                    # otherwise the display will flicker.
                    watch.vibrator.pulse()

        elif direction == EventType.HOME or direction == EventType.BACK:
            if self.app != app_list[0]:
                self.switch(app_list[0])
            else:
                self.sleep()

    def notify(self, id, msg):
        self.notifications[id] = msg

    def unnotify(self, id):
        if id in self.notifications:
            del self.notifications[id]

    def toggle_music(self, state):
        self.musicstate = state

    def set_music_info(self, info):
        self.musicinfo = info

    def set_weather_info(self, info):
        self.weatherinfo = info

    def set_alarm(self, time, action):
        """Queue an alarm.

        :param int time: Time to trigger the alarm (use time.mktime)
        :param function action: Action to perform when the alarm expires.
        """
        self._alarms.append((time, action))
        self._alarms.sort(key=_key_alarm)

    def cancel_alarm(self, time, action):
        """Unqueue an alarm."""
        alarms = self._alarms
        try:
            if not time:
                time_to_remove = [al[0] for al in alarms if al[1] == action]
                [alarms.remove((t, action)) for t in time_to_remove]
            else:
                alarms.remove((time, action))
        except:
            return False
        return True

    def request_event(self, event_mask):
        """Subscribe to events.

        :param int event_mask: The set of events to subscribe to.
        """
        self.event_mask |= event_mask

    def request_tick(self, period_ms=None):
        """Request (and subscribe to) a periodic tick event.

        Note: With the current simplistic timer implementation sub-second
        tick intervals are not possible.
        """
        if period_ms:
            self.tick_period_ms = period_ms
            self.tick_expiry = watch.rtc.get_uptime_ms() + period_ms
        else:
            self.tick_period_ms = 0
            self.tick_expiry = None

    def keep_awake(self):
        """Reset the keep awake timer."""
        self.sleep_at = watch.rtc.uptime + self.blank_after

    def sleep(self):
        """Enter the deepest sleep state possible.
        """
        watch.backlight.set(0)
        # An on-demand app is released by the switch below, so its sleep()
        # is never called (wasp-os-yvm.18); resident apps keep their current
        # behaviour.
        if self._entry is not None or 'sleep' not in dir(self.app) \
                or not self.app.sleep():
            self.switch(self.quick_ring[0])
            self.app.sleep()
        # background() of a brightness-changing app restored the backlight;
        # put it back off before the display powers down.
        watch.backlight.set(0)
        watch.display.poweroff()
        watch.touch.sleep()
        self._charging = watch.battery.charging()
        self.sleep_at = None

    def wake(self):
        """Return to a running state.
        """
        if not self.sleep_at:
            watch.display.poweron()
            if watch.display.lost_setup():
                # Seen on the P8: a blank screen behind a lit backlight
                watch.display.init_display()
                watch.drawable.reset()
                self.app.foreground()
            if 'wake' in dir(self.app):
                self.app.wake()
            watch.backlight.set(self._brightness)
            watch.touch.wake()

        self.keep_awake()

    def _check_battery(self):
        """Switch the watch off before its battery runs flat.

        A sensor that browns out can get stuck in a state that only
        draining the battery completely clears, so below 3.4 V the watch
        switches off, until it is put on its charger. The battery is
        checked once a minute, and must be low twice in a row.
        """
        self._battery_at = watch.rtc.uptime + 60
        battery = watch.battery
        if battery.power() or battery.voltage_mv() >= _POWER_OFF_MV:
            self._battery_low = False
            return
        if not self._battery_low:
            self._battery_low = True
            return

        if self.sleep_at:
            draw = watch.drawable
            draw.fill()
            draw.set_color(self.theme('bright'))
            draw.string('Battery empty', 0, 96, width=240)
            draw.string('Charge to start', 0, 128, width=240)
            time.sleep_ms(3000)
        _power_off()

    def _handle_button(self, state):
        """Process a button-press (or unpress) event.
        """
        self.keep_awake()

        if bool(self.event_mask & EventMask.BUTTON):
            # Currently we only support one button
            if not self.app.press(EventType.HOME, state):
                # If app reported None or False then we are done
                return

        if state:
            self.navigate(EventType.HOME)

    def _handle_touch(self, event):
        """Process a touch event.
        """
        self.keep_awake()
        event_mask = self.event_mask

        # Handle context sensitive events such as NEXT
        if event[0] == EventType.NEXT:
            if bool(event_mask & EventMask.NEXT) and not self.app.swipe(event):
                # The app has already handled this one (mark as no event)
                event[0] = 0
            elif self.app == self.quick_ring[0] and len(self.notifications):
                event[0] = EventType.DOWN
            elif self.app == self.notifier:
                event[0] = EventType.UP
            else:
                event[0] = EventType.RIGHT

        if event[0] < 5:
            updown = event[0] == 1 or event[0] == 2
            if (bool(event_mask & EventMask.SWIPE_UPDOWN) and updown) or \
               (bool(event_mask & EventMask.SWIPE_LEFTRIGHT) and not updown):
                if self.app.swipe(event):
                    self.navigate(event[0])
            else:
                self.navigate(event[0])
        elif event[0] == 5 and self.event_mask & EventMask.TOUCH:
            self.app.touch(event)

        watch.touch.reset_touch_data()

    @micropython.native
    def _tick(self):
        """Handle the system tick.

        This function may be called frequently and includes short
        circuit logic to quickly exit if we haven't reached a tick
        expiry point.
        """
        if _alive:
            _alive()

        rtc = watch.rtc
        update = rtc.update()
        if update and _power_off and rtc.uptime >= self._battery_at:
            self._check_battery()

        alarms = self._alarms
        if update and alarms:
            now = rtc.time()
            head = alarms[0]

            if head[0] <= now:
                alarms.remove(head)
                head[1]()

        power_changed = False
        if update:
            power = watch.battery.power()
            charging = watch.battery.charging()
            power_changed = power != self._powered
            if power_changed:
                self._powered = power
                self._buzzed = False
                if power:
                    self._power_at = rtc.get_uptime_ms()
                else:
                    self._power_at = None
            if power and not self._buzzed:
                if rtc.get_uptime_ms() - self._power_at >= 2000:
                    duration = self.notify_duration
                    if duration:
                        watch.vibrator.pulse(ms=duration)
                    self._buzzed = True
            if self.sleep_at and (charging or self._charging):
                self.keep_awake()
            self._charging = charging

        if self.sleep_at:
            if update and self.tick_expiry:
                now = rtc.get_uptime_ms()

                if self.tick_expiry <= now:
                    ticks = 0
                    while self.tick_expiry <= now:
                        self.tick_expiry += self.tick_period_ms
                        ticks += 1
                    self.app.tick(ticks)

            state = self._button.get_event()
            if None != state:
                self._handle_button(state)

            event = watch.touch.get_event()
            if event:
                self._handle_touch(event)

            if self.sleep_at and watch.rtc.uptime > self.sleep_at and \
                    not self._charging:
                self.sleep()

            gc.collect()
        else:
            if 1 == self._button.get_event() or power_changed:
                self.wake()

    def run(self, no_except=True):
        """Run the system manager synchronously.

        This allows all watch management activities to handle in the
        normal execution context meaning any exceptions and other problems
        can be observed interactively via the console. This is used by the
        simulator or for debugging is not normally called. The watch instead
        calls self.schedule() directly at startup from main.py.
        """
        if self._scheduling:
            print('Watch already running in the background')
            return

        self.secondary_init()
        micropython.kbd_intr(3)

        # Reminder: wasptool uses this string to confirm the device has
        # been set running again.
        print('Watch is running, use Ctrl-C to stop')

        if not no_except:
            # This is a simplified (uncommented) version of the loop
            # below
            while True:
                self._tick()
                machine.lightsleep()

        while True:
            try:
                self._tick()

                # Currently there is no code to control how fast the system
                # ticks. In other words this code will break if we improve the
                # power management... we are currently relying on not being
                # able to stay in the low-power state for very long.
                #
                # lightsleep() is a plain wait-for-event on the nRF port. Do
                # not use deepsleep() here: since upstream MicroPython v1.20
                # that resets the chip on nRF.
                #
                # Inside the try: an exception thrown in from an interrupt,
                # such as the watchdog's Hang, surfaces right after the sleep.
                machine.lightsleep()
            except KeyboardInterrupt:
                raise
            except MemoryError:
                self.switch(PagerApp("Your watch is low on memory.\n\nYou may want to reboot."))
            except Exception as e:
                # Only print the exception if the watch provides a way to do so!
                if 'print_exception' in dir(watch):
                    watch.print_exception(e)
                self.switch(CrashApp(e))

    def _work(self):
        self._scheduled = False
        try:
            self._tick()
        except MemoryError:
            self.switch(PagerApp("Your watch is low on memory.\n\nYou may want to reboot."))
        except Exception as e:
            # Only print the exception if the watch provides a way to do so!
            if 'print_exception' in dir(watch):
                watch.print_exception(e)
            self.switch(CrashApp(e))

    def _schedule(self):
        """Asynchronously schedule a system management cycle."""
        if not self._scheduled:
            self._scheduled = True
            micropython.schedule(Manager._work, self)

    def schedule(self, enable=True):
        """Run the system manager synchronously."""
        self.secondary_init()

        if enable:
            watch.schedule = self._schedule
        else:
            watch.schedule = watch.nop

        self._scheduling = enable

    def set_theme(self, new_theme) -> bool:
        """Sets the system theme.

        Accepts anything that supports indexing,
        and has a len() equivalent to the default theme."""
        if len(self._theme) != len(new_theme):
            return False
        self._theme = new_theme
        return True

    def theme(self, theme_part: str) -> int:
        """Returns the relevant part of theme. For more see ../tools/themer.py"""
        theme_parts = ("ble",
                       "scroll-indicator",
                       "battery",
                       "status-clock",
                       "notify-icon",
                       "bright",
                       "mid",
                       "ui",
                       "spot1",
                       "spot2",
                       "contrast")
        if theme_part not in theme_parts:
            raise IndexError('Theme part {} does not exist'.format(theme_part))
        idx = theme_parts.index(theme_part) * 2
        return (self._theme[idx] << 8) | self._theme[idx+1]

system = Manager()
