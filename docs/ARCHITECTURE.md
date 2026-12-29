# Architecture

## Invariants

- NOR-flash block-device methods must not raise exceptions out of LittleFS; they must return `-EIO` instead.
- Every NOR-flash block read, write and erase must call the configured watchdog `alive()` callback so a busy filesystem is not mistaken for a hung main loop.
- A missing `/flash/main.py` must be recreated during boot; safe mode must still allow the REPL without executing it.
- The system manager must call `watch.alive()` on ticks, and watchdog feeding must stop while the hardware button is held so a long press enters recovery.

### Application robustness

1. Unlike a normal watchdog we can be fairly relaxed about where in the
   code we pet the dog. For example petting the dog from a timer interrupt
   is fine, provided #4 below is honoured.

2. The routine to pet the dog is predicated on the hardware button not
   being pressed.

3. The routine to pet the dog is also predicated on the hardware button
   still being correctly configured.

4. Once the system is up, the routine to pet the dog also watches that
   the main loop is still running.

To avoid mistakes the application should contain no subroutines that
unconditionally pet the dog; they should all implement #2 to #4 from
the above list.

## About the MicroPython build

wasp-os builds against upstream [MicroPython](https://micropython.org/)
using its nrf port. Everything wasp-os needs on top of that lives in this
repository rather than in a MicroPython fork:

* `wasp/boards/pinetime/micropython/` is an out-of-tree board definition,
  passed to the nrf port as `BOARD_DIR`: the board configuration, pin map and
  linker scripts.
* `wasp/modules/waspnrf/` is a small C module with the glue the board needs:
  starting the low frequency clock safely after the bootloader, the watchdog
  feeding, entering the bootloader for OTA updates and the Bluetooth console
  status.
* `wasp/modules/bma42x-upy` is the step counter driver, built as a user C
  module.

The `micropython` submodule points at a branch that is upstream MicroPython
plus nrf port fixes that have been submitted upstream but not merged yet;
once they are, it can point at upstream directly.

## Custom builds

Wasp-os can be configured to include a custom selection of apps and watch faces using the wasp.toml file.
There are many more apps available than can fit on a device. Choose your favorites and roll your own flavor of wasp.
Apps that are configured as quick_ring will be automatically added to the wasp quick ring (swipe left and right from
the watch face). If an app is configured with auto load it will load into memory at startup and any apps that
are not auto loaded can be enabled using the software app. Add as many watch faces as you like and switch
between them using the faces app.

## Memory, storage, and module loading

wasp-os uses several different kinds of storage, and understanding them helps
explain why an application can fit in one form but not another:

* **RAM** is used by the running MicroPython interpreter, application objects,
  display buffers and the compiler. RAM is limited, and the simulator does not
  reproduce the memory limits of a physical watch.
* **External flash** is a separate chip that holds `/flash`, the persistent
  filesystem on the watch. Uploaded Python source and `.mpy` modules,
  `main.py`, settings and application data such as logs remain there across
  reboots. In the simulator, `build-sim/flash` stands in for this filesystem.
* **The firmware image and frozen modules** occupy internal flash. Frozen
  modules are precompiled and can execute directly from internal flash, which
  leaves more RAM available than loading an application from `/flash`.

The loading method therefore affects both persistence and RAM use:

1. `wasptool exec` runs source code without permanently installing it and
   is useful for a quick test when enough RAM is available.
2. Uploading a `.py` file stores source in `/flash`. MicroPython compiles
   it when it is imported, so this needs compiler RAM as well as space for the
   running module.
3. Uploading a precompiled `.mpy` file avoids compiling the source on the
   watch, but the module still has the RAM overhead of an application loaded
   from the filesystem. Modules uploaded to `apps/` are added to the software
   list automatically, see {ref}`Auto loading applications in flash`.
4. Freezing an application into the firmware provides the lowest RAM overhead
   and is the best option for applications that are too large to compile or
   run comfortably from `/flash`.

Removing applications from `wasp.toml` frees internal flash, but no RAM, so it
makes no more room for uploaded ones. A frozen application costs RAM only once
it is loaded. To leave the most RAM for uploads, keep applications frozen but
drop their `quick_ring` and `auto_load` settings, and enable them in the
Software app when needed.

As a guide, these are the heap costs of loading an application, measured on a
32-bit Arm build of MicroPython with the heap size of the watch (42.5 KB, of
which roughly 20 KB is free after boot):

| Application | Frozen | Uploaded `.mpy` |
|-------------|--------|-----------------|
| Terminal    | 0.3 KB | 2.2 KB          |
| Calculator  | 0.2 KB | 1.6 KB          |
| Pixel Clock | 0.4 KB | 3.3 KB          |

The watch itself has somewhat less free, because its hardware drivers were not
part of the measurement.

See the {ref}`uploading, precompilation and freezing sections in the application guide <Uploading in source code form>`.
