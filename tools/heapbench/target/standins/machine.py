# SPDX-License-Identifier: LGPL-3.0-or-later
"""Hardware stand-in for the ``machine`` module (heapbench target).

Pure MicroPython, no hardware. Injected as ``sys.modules['machine']`` by the
trace scripts *before* ``import wasp``, so every ``import machine`` in the OS
and the apps resolves here instead of the unix port's built-in ``machine`` C
module (which has no ``Pin``/``SPI``/``I2C``).

Modelled on ``wasp/boards/simulator/machine.py`` but stripped to no-ops: the
point is to absorb whatever the fixture apps touch, not to emulate the watch.
Instances are permissive: any unknown method becomes a no-op, any unknown
upper-case attribute returns its own name (so ``Pin.OUT``-style constants and
driver probes do not raise).

This module is deliberately free of ``import machine`` and of side effects at
import time beyond defining the names below.
"""

import time


class _Permissive:
    """Base that turns any unknown attribute access into a harmless stub."""

    def __getattr__(self, name):
        if name.startswith('__') and name.endswith('__'):
            raise AttributeError(name)
        if name.upper() == name:
            # Constant-like (Pin.IN, machine.I2C, ...): return the name.
            return name

        def _noop(*args, **kwargs):
            return None

        return _noop


class Pin(_Permissive):
    IN = 'IN'
    OUT = 'OUT'
    OPEN_DRAIN = 'OPEN_DRAIN'
    ALT = 'ALT'
    IRQ_RISING = 'IRQ_RISING'
    IRQ_FALLING = 'IRQ_FALLING'
    IRQ_RISING_FALLING = 'IRQ_RISING_FALLING'
    PULL_UP = 'PULL_UP'
    PULL_DOWN = 'PULL_DOWN'
    WakeReason = _Permissive()

    def __init__(self, id, mode=None, pull=None, value=1, quiet=False,
                 drive=0, trigger=None):
        self._id = id
        self._mode = mode
        self._value = 1 if value else 0
        self._handler = None
        self._trigger = trigger

    def value(self, val=None):
        if val is None:
            return self._value
        self._value = 1 if val else 0
        return None

    def on(self):
        self._value = 1

    def off(self):
        self._value = 0

    def high(self):
        self._value = 1

    def low(self):
        self._value = 0

    def irq(self, handler=None, trigger=None, pull=None):
        self._handler = handler
        self._trigger = trigger

    def trigger(self, handler=None, trigger=None):
        self.irq(handler, trigger)

    def read(self):
        return self._value

    def __call__(self, val=None):
        return self.value(val)


class SPI(_Permissive):
    def __init__(self, id, baudrate=1000000, polarity=0, phase=0, bits=8,
                 firstbit=0, sck=None, mosi=None, miso=None):
        self.id = id

    def init(self, baudrate=1000000, polarity=0, phase=0, bits=8,
             firstbit=0, sck=None, mosi=None, miso=None):
        pass

    def write(self, buf):
        return None

    def read(self, nbytes, write=0x00):
        return bytearray(nbytes)

    def write_readinto(self, out, in_):
        return None

    def deinit(self):
        pass


class I2C(_Permissive):
    def __init__(self, id, freq=400000, sda=None, scl=None):
        self.id = id

    def init(self, freq=400000, sda=None, scl=None):
        pass

    def scan(self):
        return []

    def readfrom_mem_into(self, addr, memaddr, buf, addrsize=8):
        return None

    def readfrom_mem(self, addr, memaddr, nbytes, addrsize=8):
        return bytearray(nbytes)

    def writeto_mem(self, addr, memaddr, buf, addrsize=8):
        return None

    def writeto(self, addr, buf, start=0, stop=0):
        return None

    def readfrom(self, addr, nbytes, stop=0):
        return bytearray(nbytes)

    def deinit(self):
        pass


class Timer(_Permissive):
    """One-shot / periodic timer stand-in; never fires on its own."""

    TIME_OUT = 'TIME_OUT'
    PERIODIC = 'PERIODIC'
    ONE_SHOT = 'ONE_SHOT'

    def __init__(self, id, mode=None, period=0, callback=None):
        self.id = id
        self.period = period
        self._callback = callback

    def init(self, mode=None, period=0, callback=None):
        self.period = period
        self._callback = callback

    def deinit(self):
        self._callback = None

    def callback(self, fn=None):
        if fn is not None:
            self._callback = fn

    def start(self, period=None, callback=None):
        pass

    def time(self):
        return 0


class ADC(_Permissive):
    def __init__(self, id, **kwargs):
        self.id = id

    def read(self):
        return 0

    def read_u16(self, buf):
        return None

    def read_timing(self):
        return (0, 0)


class PWM(_Permissive):
    def __init__(self, id, freq=500, duty_u16=0, **kwargs):
        self.id = id

    def duty_u16(self, value=None):
        return 0

    def duty_ns(self, value=None):
        return 0

    def freq(self, value=None):
        return 500

    def deinit(self):
        pass


class RTC(_Permissive):
    def datetime(self, value=None):
        return (2026, 1, 1, 0, 0, 0, 0, 0)

    def irq(self, *args, **kwargs):
        return None


def freq():
    return 64000000


def sleep(secs):
    time.sleep(secs)


def sleep_ms(ms):
    time.sleep(ms / 1000)


def sleep_us(us):
    time.sleep(us / 1000000)


def idle():
    return None


def lightsleep(ms=0):
    # The real nRF lightsleep waits for an event; here we just yield a moment
    # so a trace that runs the main loop does not spin forever without pauses.
    time.sleep_ms(1)


def deepsleep(ms=0):
    time.sleep_ms(1)


def reset():
    # A real reset would restart the watch. The heapbench workload models a
    # reboot as a fresh process, so this is a no-op marker.
    return None


def disable_irq():
    return 0


def enable_irq(state):
    return None


def unique_id():
    return b'\x00' * 8


def info(*args):
    return None