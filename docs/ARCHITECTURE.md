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
the watch face). If an app is configured with auto load it will load into memory at startup, unless it
opts in to on-demand loading with ``ON_DEMAND = True``, in which case only its launcher entry is created
at startup and it loads when opened; any apps that are not auto loaded can be enabled using the
software app. Add as many watch faces as you like and switch
between them using the faces app.

The checked-in `wasp.toml` is the owner's selection: Terminal is the only watch
face, and there is no Faces app, which leaves internal flash for features. The
tests, `heapbench` and the manual use `wasp/boards/simulator/wasp.toml`, which has more of
both, so "default build" in the measurements below means that larger selection.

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

`Manager.register()` imports an application, constructs it, and then drops the
module from `sys.modules` and from its parent package (`apps.user.<name>`),
where the import had also bound it. A built-in application that is switched
off, whether in the Software app, through `unregister()`, or by saved settings
that leave a default application out at boot, therefore gives back its module
as well as its instance. An enabled instance keeps its own class and module
globals alive, which is why its alarms and timers keep running, and why a
module another application imports for its own use (Week Clock imports Clock)
stays as long as that application does: such imports are not evicted, so
`apps.user.clock` remains in `sys.modules` after Week Clock loads until Clock
itself is registered. Uploaded applications import as top-level modules and
have no parent package to release.

An application that fails to load at boot is skipped, so the watch still
starts. The error goes to a console nobody sees, so `Manager.failures` keeps
it until the next restart: short text only, for the last eight failures, as an
error's own arguments could keep a failed application in RAM. Steps also
records there the first error of an accelerometer that failed and then worked
on another try. If only the step logger fails to start, Steps stays, without
its graphs.

A path listed in `appregistry.on_demand_list`, or an upload whose file ends
with a wasptool opt-in record, unless requested as a
quick-ring application or watch face, does not take this path at all:
`register()` puts an `OnDemandEntry` in the launcher ring without importing
anything. The ring holds one member per application: an entry already there,
or a loaded instance of the same class, suppresses a second one.

An application opts in to on-demand loading with the class attribute
`ON_DEMAND = True`. A build that enables one puts a small `OnDemandEntry` in
the launcher ring instead of a live instance; the entry holds the
application's NAME, ICON, CLASS name and module path, and creating it does not
import the module. Every way of enabling an application takes the same path --
startup autoload, settings restored at boot, the Software app and
`wasptool app on` all register through `Manager.register()` -- so each costs
only the entry; `unregister()` removes an entry (or an instance) by class
name. Opening the entry calls `Manager.switch()`: the old
application is backgrounded, the manager's old references are dropped, the
heap is collected, the new module is imported and constructed using the same
release as `register()`, and the instance is foregrounded. While the
application is open `self.app` is the live instance and the manager tracks
its entry, so switching to that entry again does nothing. Closing it calls
`background()` once, clears the event mask and tick, drops the instance and
entry references and collects: the instance, class and module are freed.
Only the module wasp-os itself imported is released from `sys.modules` and
its parent package; a module shared with another loaded application is not
evicted and keeps working. Sleeping releases an open on-demand application
as well: the manager switches to the watch face before the display powers
off, so `background()` runs and the instance is freed whatever the
application's `sleep()` returns; waking returns to the face. If opening an
on-demand application fails in import, construction or `foreground()`, the
manager releases what it loaded, clears the failed application's events and
ticks, returns to the watch face,
keeps the launcher entry for a later tap, and shows a short message rendered
by `PagerApp` over the face or vibrates if that message cannot be shown. If
another application was switched in while the load was in progress and that
load then fails or is superseded, that switch wins instead: the manager keeps
it in front and shows no failure message, and the failed entry stays in the
launcher ring for a retry. The display is unmuted on every path. An
application is still released when its `background()` fails;
`KeyboardInterrupt` and the watchdog's `Hang` are never
swallowed and recovery does not feed the watchdog. About, Calculator,
Flashlight and Game of Life opt in: the default build creates an entry for
About, and for the others once they are switched on.

An upload opts in with the same `ON_DEMAND = True`, never by its name. The
watch could only see that by running the module, so `wasptool app push` reads
the source with the build's parser (`tools/configure_wasp_apps.py`); a
precompiled `.mpy` has no source and takes `--on-demand NAME ICON` instead.
Either way wasptool puts a last line `#wasp1|<payload length>|<py or
mpy>|apps.<stem>.<Class>|<NAME>|<icon>` after the code, as a comment for
source and after the `.mpy` payload, which the pinned MicroPython loader
accepts unchanged. `register()` reads only the last 128 bytes of the winning
file (`.py` over `.mpy`, as the importer chooses) and never runs code to
find it. The record counts only when every field matches the requested
path: the length is the offset of the record, the format is the file's, the
class is the one the stem implies (`game_of_life` gives `GameOfLifeApp`),
NAME is 1-12 letters, digits or spaces (trimmed until the launcher font
fits its 120-pixel cell) and the icon is one that the firmware's
`wasp/icons.py` defines, so no icon is copied to RAM. Otherwise the upload loads eagerly as before, and older
firmware ignores the record and loads eagerly too. The entry is an
`OnDemandEntry` whose module is the canonical `apps.<stem>.<Class>`, so
state, Software and `wasptool` see it like a built-in's, and the Software
app matches class names exactly rather than by prefix. Opening it checks
the record again, so a file an older tool replaced, or one that has gone,
is never run under the previous opt-in: the tap fails as any failed load
does and the entry stays. The module is then imported once as a top-level
module from `/flash/apps`; a file or package of that name in `/flash`
would shadow it and is refused, and so is a module of that name that came
from anywhere but the uploaded file: nothing is evicted. A copy of the same
file that another application imported is left to its owner; only the
entry's own import is released again at close.

An on-demand application may keep its state over closing and restarts with
`save_state()` and `restore_state()`; wasp-os owns the files. `switch()` saves
after `background()`, or when `background()` itself switches, and restores between construction and `foreground()`.
Each application has one file, `/flash/state/<module path>`, so two can never
share one: JSON holding its `STATE_VERSION` and its state. The write goes to
`state/tmp`, which is then renamed over the old file, so an interruption leaves
the last good copy, and is skipped when the file already holds the same text. A
failed save is recorded in `Manager.failures` and the application still
closes. A missing, damaged or other-version file means a fresh start. A state
that `restore_state()` or `foreground()` fails on is deleted, so that it cannot
keep the application from opening; running out of memory is not held against
it. A switch to `CrashApp` does not save, as the state may be what crashed.
Files of applications that are no longer enabled, and a leftover `state/tmp`,
are deleted at boot once the saved list of applications has been applied,
however they were switched off; without a readable list nothing is deleted.
The saved state of an upload that is still in the list is kept when its
file is missing or failed to register at boot, so a re-pushed copy finds
it again.

Measured when this was added, with Calculator switched on and moved to
on-demand loading (emulator, 32-bit MicroPython with the watch's heap):

| Metric | Before (3a881c2) | After |
|--------|------------------|-------|
| Free after boot and settings | 16256 B | 16448 B |
| Free with the manager loaded | 20304 B | 20160 B |
| Peak (at most) while saving 4 / 1000 characters, none retained | none | 256 / 1168 B |
| Closing Calculator (median) | 34.0 ms | 34.9 ms |
| Internal flash free, default PineTime build | 2976 B | 2048 B |

Closing time is that of the emulator's file system: the watch's flash chip is
slower. Free heap and its largest block were level over 30 rounds of changing,
saving and closing.

Game of Life saves its visible board (512 bytes, as base64) and its colour: a
699-byte file, written at nearly every close because each redraw moves the
colour on. Measured when it moved to on-demand loading (emulator, same target,
Week Clock face with Calculator and Life switched on, 30 rounds of opening, 1-3
generations and closing):

| Metric | Before (1a7b132) | After |
|--------|------------------|-------|
| Retained by Life while closed | 1728 B | 48 B |
| Retained by Life while open | 1728 B | 1904 B |
| Free after every return | 12240 B | 13824 B |
| Largest block after a return | 9024 B | 10688 B in most rounds, 5456 B at worst |
| Lowest free while drawing, garbage collected | 11824 B | 11696 B |
| Allocated by loading / restoring, at most | none | 1264 / 2720 B |
| Allocated by saving, at most, none retained | none | 3280 B |
| Opening (median / slowest) | 21.4 / 25.5 ms | 26.4 / 30.4 ms |
| Closing (median / slowest) | 30.9 / 33.9 ms | 35.2 / 53.1 ms |
| Internal flash free, default PineTime build | 7.5 KB | 7.1 KB |

The largest block dips after some rounds and comes back at the next: over 120
rounds free heap stayed constant and the dips did not deepen. Not measured on a
watch, whose flash makes restoring and saving slower.

Everything else -- existing applications, watch faces, the quick ring,
direct instances and custom `main.py` -- behaves as before.

An uploaded application measured the same way (emulator, 32-bit MicroPython
with the watch's 42.5 KB heap, the application guide's Taps example with the
Calculator entry and the Week Clock face, 20 openings and returns over two
boots; the new firmware costs 192 B more than the previous one with the
same eager upload):

| Metric | Eager `.mpy` | On-demand `.mpy` | On-demand `.py` |
|--------|--------------|------------------|------------------|
| Free after boot and settings | 14960 B | 15440 B | 15440 B |
| Free after a return (all rounds) | 14896 B | 15376 B | 15376 B |
| Largest block after a return | 11296 B | 11280 B | 11472 B |
| Lowest free seen while open (display writes) | 12544 B | 11696 B | 11296 B |
| Opening (median, first boot) | 12.6 ms | 14.0 ms | 14.7 ms |

The retained saving is the application's own loaded cost less its entry:
480 B for this small example, larger for a bigger one. Opening costs about
1.5 ms more in the emulator (the watch's flash is slower), and a `.py` upload
is compiled in RAM at every opening: about 0.5 ms more again and a temporary
dip 400 B deeper, which is why `.mpy` is the default. Free heap and the
largest block were identical over the 20 rounds and after the restart, and
the count carried on across both. Nothing here was measured on a watch.

As a guide, the table gives the heap cost of loading an application -- the
bytes the GC heap retains across the load, with no other user application
loaded -- measured with the ``heapbench``
profiler ({ref}`heapbench <heapbench>`) on a 32-bit MicroPython with the
watch's 42.5 KB heap and the same OS frozen into the image. In the tracked
`c32c903` baseline a driver-less boot leaves 20544 B free after the manager
loads and 15392 B after the checked-in ``wasp.toml``'s auto-loaded apps,
saved settings and first watch face.

| Application | Frozen | Uploaded `.mpy` | `.mpy` size |
|-------------|--------|-----------------|-------------|
| Terminal    | 640 B  | 1696 B          | 1716 B      |
| Calculator (before it loaded on demand) | 496 B | 1952 B | 1746 B |
| Pixel Clock | 784 B  | 2656 B          | 2407 B      |

A frozen application's bytecode lives in the image, not on the heap
(``do_execute_proto_fun``, ``micropython/py/builtinimport.c``), so its cost is
the objects it constructs. An uploaded ``.mpy``'s bytecode is copied onto the
heap (``m_new``, ``micropython/py/persistentcode.c``), so each uploaded row
exceeds its frozen row by most of the ``.mpy`` size; the watch, having no
read-only-mapped flash, always takes that path.

A closed on-demand application costs only its entry. Measured the same way on
the same 32-bit emulator target -- deterministic across fresh-process runs,
with the script's own control row at 0 B -- an idle `OnDemandEntry` retains
48 B, against 496 B for the same application fully loaded (an uploaded row of
the kind in the table; a frozen application totals 464 B across its first
open: the 48 B entry plus 416 B at `switch()`). The entry's NAME, CLASS and
module strings and its icon are frozen constants, like the bytecode, so
enabling, restoring and restarting an on-demand application imports nothing
and retains only the entry. Emulator figures, like the table's.

On-demand loading stop-point measurements (emulator, 32-bit MicroPython with
the watch's 42.5 KB heap, 20 rounds of opening/closing Flashlight and About
mixed with Settings, Software and Stopwatch):

| Metric | Before (69d3029) | After (bb3e2a3) | Notes |
|--------|------------------|-----------------|-------|
| Idle heap (free after boot) | 15344 B | 16320 B | +976 B; boot checkpoint ``restored_settings`` |
| Bytes per idle entry | 384 B (resident app) | 48 B (OnDemandEntry) | Measured with the same method on both revisions |
| Residual free heap after switch | 12912 B | 2144 B | Round 1, before collection; low_water is 0 for About (stand-in samples on display writes only) |
| Shared-code RAM | 20704 B (manager checkpoint) | 20368 B (manager checkpoint) | 336 B difference; on-demand infrastructure cost |
| Opening time (median) | 76 ms (switch-only) | 76 ms (includes module load) | Range 74-87 ms before, 74-92 ms after; before is not like-for-like load latency |
| Internal flash free | 4.9 KB | 3.4 KB | Default PineTime build; 1.5 KB used by on-demand infrastructure |
| Free heap stability | 0 B spread over 20 rounds | 0 B spread over 20 rounds | Both level off; before settles at 14544 B, after at 15696 B |
| Largest free block stability | 8608 B steady at round ends | 10096 B steady at round ends | No fragmentation; both level off |

Remaining references after 20 rounds: the launcher ring holds the
OnDemandEntry instances for About and Flashlight, the loaded instances for
Settings, Software and Calculator, and the watch face is in the manager state.
The post-run ring is ``[OnDemandEntry, CalculatorApp, SettingsApp,
SoftwareApp, OnDemandEntry]``. No app modules remain in ``sys.modules``.
The manager holds the current face. All references are expected and retained.

Each row is *retained* bytes, not peak: free bytes before the load minus free
bytes after it settles, so transient allocations are not counted. The stage
view reports each checkpoint's *largest contiguous free GC run* (``Largest B``),
because a large allocation can fail on a fragmented heap even when total free
looks sufficient. The capacity view's count depends on its fixed set and order
of applications: use it to compare two builds, not as a limit for a watch.
These are emulator values, not the watch's: its drivers, 8 KB C stack and
native-code layout (frozen with ``-march=armv7m``,
``wasp/boards/nrf52832/common.mk``; native function data tracked,
``MICROPY_PERSISTENT_CODE_TRACK_FUN_DATA``) are not reproduced. The heapbench
scope note lists what is and is not measured; the baseline behind these rows is
in ``tools/heapbench/baseline/``.

Readings from a real PineTime are the reference for the memory work; emulator
figures only compare builds. The first reading is the "before" for the
on-demand application work:

| Real watch, 2026-12-30         | Reading |
|--------------------------------|---------|
| Firmware                       | a835b03 with local edits, before any of the on-demand work's memory changes |
| Free heap after `gc.collect()` | 12160 B |
| Largest free block             | 7392 B (462 GC blocks of 16 B) |
| GC heap total                  | 41536 B |
| Uptime                         | about 11 hours |
| Loaded                         | Terminal (face, built in), Stopwatch, Heart, Steps, About, Settings, Software |

It is not yet a like-for-like check of the emulator, which has not been run
with this firmware, set of applications and uptime. To repeat the reading, which
writes nothing to the watch:

```sh
wasptool info
wasptool eval "import gc,micropython,wasp; gc.collect(); print(gc.mem_free(), [type(a).__name__ for a in wasp.system.quick_ring+wasp.system.launcher_ring]); micropython.mem_info()"
```

`max free sz` in the output is the largest free block, in 16-byte GC blocks.

See the {ref}`uploading, precompilation and freezing sections in the application guide <Uploading in source code form>`.
