# SPDX-License-Identifier: LGPL-3.0-or-later
"""Hardware stand-in for the board ``watch`` module (heapbench target).

Pure MicroPython, no hardware and no drivers. Injected as
``sys.modules['watch']`` by the trace scripts *before* ``import wasp``; this is
the one watch module that is **not** frozen, so the stand-in is the only
``watch`` the OS ever sees.

Modelled on ``wasp/boards/simulator/watch.py`` but stripped to no-ops: the real
drivers (ST7789, CST816S, BMA421, HRS3300, ...) are frozen into the image but
never imported here. What remains is the attribute surface the fixture apps and
the system manager actually touch, plus one addition the simulator does not
need: the display write methods double as **low-water sampling points**. Every
``set_window``/``write_data``/``quick_*`` call records ``gc.mem_free()`` into
:data:`_low_water`, so memory dips that happen *inside* a face's
``foreground()`` (draw565 streaming rows) are captured, not just the value at
the checkpoint boundaries.

``drawable`` is the real frozen ``draw565.Draw565`` wrapped around the stub
display, so the drawing code path under measurement is the shipping one.
"""

import gc
import os as _os
import time

import draw565


# --------------------------------------------------------------------------
# os: proxy to the real module plus the uname() the unix port lacks.
# wasp.py reads watch.os.uname().machine only to detect a P8 (wasp.py:155);
# the emulator is not a P8, so machine must not contain 'P8'. Everything else
# (listdir/stat/...) proxies through to the real os module.
# --------------------------------------------------------------------------
class _Uname:
    system = 'linux'
    node = 'heapbench'
    release = 'heapbench'
    version = 'heapbench'
    machine = 'linux'


class _Os:
    def __getattr__(self, name):
        return getattr(_os, name)

    def uname(self):
        return _Uname()

    def statvfs(self, path):
        # The fixture flash is the cwd; there is no /flash mount.
        return _os.statvfs('.' if path == '/flash' else path)


os = _Os()


# --------------------------------------------------------------------------
# Low-water sampling
# --------------------------------------------------------------------------
# _low_water[0] holds the smallest gc.mem_free() seen since the last reset.
# The trace scripts reset it before a phase that draws and read it after.
# None means "no sample taken since the last reset"; a phase that never draws
# (registering apps, loading settings) reports low=null rather than a fake mark.
_low_water = [None]


def _sample():
    free = gc.mem_free()
    if _low_water[0] is None or free < _low_water[0]:
        _low_water[0] = free


def _reset_low_water():
    _low_water[0] = None


def get_low_water():
    """Smallest gc.mem_free() observed since the last :func:`_reset_low_water`,
    or None if no display write sampled the heap in that window."""
    return _low_water[0]


# --------------------------------------------------------------------------
# Permissive base: unknown attributes become harmless stubs
# --------------------------------------------------------------------------
class _Stub:
    def __getattr__(self, name):
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        if name.upper() == name:
            return name

        def _noop(*args, **kwargs):
            return None

        return _noop


# --------------------------------------------------------------------------
# Display + drawable
# --------------------------------------------------------------------------
class Display(_Stub):
    """Stub ST7789-style display.

    Provides exactly the interface ``draw565`` drives: a one-row ``linebuffer``
    (``2 * width`` bytes, like the real ``drivers/st7789.py``), a window, and
    the quick-write path. The write methods sample the heap.
    """

    def __init__(self, width=240, height=240):
        self.width = width
        self.height = height
        self.linebuffer = memoryview(bytearray(2 * width))
        self._muted = False
        self._powered = False
        # draw565 grabs display.quick_write as a callable (real driver: spi.write)
        self.quick_write = self._quick_write

    def _quick_write(self, buf):
        _sample()

    def set_window(self, x, y, width, height):
        _sample()

    def write_data(self, buf):
        _sample()

    def quick_start(self):
        _sample()

    def quick_end(self):
        _sample()

    def mute(self, mute):
        self._muted = bool(mute)

    def poweron(self):
        self._powered = True

    def reset(self):
        pass


# --------------------------------------------------------------------------
# Sensors and peripherals
# --------------------------------------------------------------------------
class Accelerometer(_Stub):
    """Simulated accelerometer, like the simulator's (steps grow on demand)."""

    def __init__(self):
        self._steps = 3

    def reset(self):
        self._steps = 3

    @property
    def steps(self):
        if self._steps < 10000:
            self._steps = int(self._steps * 1.34)
        else:
            self._steps += 1
        return self._steps

    @steps.setter
    def steps(self, value):
        self.reset()

    def resume(self, day):
        pass

    def accel_xyz(self):
        return (0, 0, 0)


class Backlight(_Stub):
    def __init__(self, level=1):
        pass

    def set(self, level):
        pass


class Battery(_Stub):
    def __init__(self):
        self.voltage = 4.1
        self.step = -0.01
        self.powered = False

    def charging(self):
        self.voltage_mv()
        return self.powered

    def power(self):
        self.voltage_mv()
        return self.powered

    def voltage_mv(self):
        if self.voltage > 4:
            self.step = -0.01
            self.powered = False
        elif self.voltage < 3.4:
            self.step = 0.04
            self.powered = True
        self.voltage += self.step
        return int(self.voltage * 1000)

    def level(self):
        mv = self.voltage_mv()
        level = ((19 * mv) // 100) - 660
        if level > 100:
            return 100
        if level < 0:
            return 0
        return level


class RTC(_Stub):
    """Fixed fake clock: deterministic, so repeated runs match."""

    _FIXED = (2026, 1, 1, 0, 0, 0, 0, 0)  # year..weekday

    def __init__(self):
        self._epoch = time.ticks_ms()

    def update(self):
        return True

    def set_localtime(self, t):
        pass

    def get_localtime(self):
        return self._FIXED

    def get_time(self):
        return (self._FIXED[3], self._FIXED[4], self._FIXED[5])

    def time(self):
        return time.ticks_ms() / 1000

    @property
    def uptime(self):
        return time.ticks_diff(time.ticks_ms(), self._epoch) / 1000

    def get_uptime_ms(self):
        return time.ticks_diff(time.ticks_ms(), self._epoch)

    def datetime(self, value=None):
        return self._FIXED


class HRS(_Stub):
    """Optical heart-rate sensor stand-in; returns a flat signal."""

    def __init__(self):
        pass

    def read_reg(self, addr):
        return 0

    def write_reg(self, addr, val):
        pass

    def enable(self):
        pass

    def disable(self):
        pass

    def read_hrs(self):
        return 9000

    def read_als(self):
        return 100

    def set_drive(self, drive):
        pass

    def set_hwt(self, t):
        pass


class Vibrator(_Stub):
    def __init__(self, pin=None, active_low=False):
        pass

    def pulse(self, ms=100):
        pass

    def on(self):
        pass

    def off(self):
        pass


class Touch(_Stub):
    """Capacitive touch stand-in (CST816S-like); never reports a touch."""

    def __init__(self, i2c=None, int_pin=None, rst_pin=None):
        pass

    def irq(self, handler):
        pass

    def read(self):
        return (0, 0, 0)

    def reset(self):
        pass


# --------------------------------------------------------------------------
# Module-level singletons (the names wasp/widgets/apps reach through watch.*)
# --------------------------------------------------------------------------
display = Display()
drawable = draw565.Draw565(display)

accel = Accelerometer()
battery = Battery()
backlight = Backlight()
rtc = RTC()
hrs = HRS()
vibrator = Vibrator()
touch = Touch()


class _Button(_Stub):
    def __init__(self):
        self._value = 1

    def value(self, val=None):
        if val is None:
            return self._value
        self._value = 1 if val else 0

    def irq(self, *args, **kwargs):
        pass


button = _Button()

_bluetooth = True


def bluetooth(on=None):
    global _bluetooth
    if on is not None:
        _bluetooth = bool(on)
    return _bluetooth


def connected():
    return _bluetooth


off = False


def power_off():
    global off
    off = True


def nop(*args, **kwargs):
    pass


# wasp.schedule() assigns watch.schedule; start it pointed at nop.
schedule = nop

# Free memory cannot be measured the way the watch measures it; 0 keeps
# secondary_init() from doing its own gc.collect() (the traces do that).
free = 0


def print_exception(exc, file=None):
    # Enough to debug a failed trace without the full traceback machinery.
    print('heapbench stand-in exception:', type(exc).__name__, exc)