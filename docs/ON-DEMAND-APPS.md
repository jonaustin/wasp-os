# On-demand apps: why and what changes

This explains why wasp-os is moving to loading applications when they are
opened, what that improves on a PineTime, and what it will not do. The work is
tracked in the `wasp-os-yvm` epic, which holds the status and the tickets.

**Which numbers to trust:** *watch* is a reading from a real PineTime,
*emulator* is a measurement from `tools/heapbench`, and *estimate* is neither.

## The problem

The PineTime gives Python about 42 KB of RAM. Every enabled application that
has not opted in to on-demand loading is loaded when the watch starts and
stays loaded, whether or not it is ever opened.
So each application you enable leaves less room for all the others, and the
usual fixes are switching applications off or restarting.

Uploaded applications cost the most. The processor can run built-in code
directly from its internal flash, but it cannot run code from the 4 MB chip that
holds uploads, so an uploaded application's code must be copied into RAM. That
pushes people towards building applications into the firmware, which means
flashing the watch to add or change one.

## The idea

Keep only an application's name and icon in RAM while it is closed. Load it when
it is opened, release it when it is closed, and save its place if it has one.
You use one application at a time, so you should pay for one at a time.

## Before and after

Snake, as an example:

| Snake             | Built in: before | Built in: after | Uploaded: before | Uploaded: after |
|-------------------|------------------|-----------------|------------------|-----------------|
| RAM while closed  | 1.0 KB           | 0.1-0.2 KB      | 2.8 KB           | 0.1-0.2 KB      |
| RAM while open    | 1.0 KB           | about the same  | 2.8 KB           | about the same  |
| To add or update  | Flash            | Flash           | Upload           | Upload          |

The whole watch:

|                              | Before                    | After                       |
|------------------------------|---------------------------|-----------------------------|
| Enabling another application | Uses RAM all the time     | Costs a name and an icon    |
| Extra uploaded applications  | About 5                   | Tens; the target is 50 enabled |
| Adding an ordinary application | Often worth a flash     | Upload it, loaded on demand  |
| Closing an application       | Its place is lost on restart | Its place can be saved   |

In these two examples, Snake's "before" RAM comes from the emulator. The
"after" figures and extra upload counts are estimates. The 2026-12-30 *watch*
reading in [Architecture](ARCHITECTURE.md) (12,160 B free, 7,392 B largest
block) predates the trial and is not its baseline.

## Second watch trial (wasp-os-yvm.23)

**Watch, short trial only:** All 60 opens and returns worked. Sir Jolly Roger
found the delay “not even noticeable” and said “it's fine now”. He declined
the wear test. This is **not a full pass**: no 2–3 day uptime check or daily
test of alarms, timers, notifications, Bluetooth and step counting took place.

Clean commit `551c6a72c3b7cc5d01495d8f2ca795aecafee6c6` (base `6e999ad` plus
Torch) left 8.8 KB of firmware space. Memory and loaded apps compare
`bd30bfc` at 7,653 seconds uptime with the first boot at 10 seconds, before
any settings change. Other rows cover the short trial. No RAM or capacity
gain can be inferred from these different uptimes.

```text
Measure             | Before       | After           | After 2-3 days
Free after GC       | 14,384 B     | 16,416 B        | Not measured
Largest block       | 7,392 B      | 7,392 B         | Not measured
Loaded apps         | 6 + 1 entry  | 6 + 1 entry     | Not measured
Steps and logger    | Both present | Both present    | Not checked
Step count rises    | Not tested   | +72 on walk     | Not tested
Load failures       | 0 recorded   | 0 recorded      | Not checked
Slowest open        | Not timed    | 1,494 ms        | Not timed
Slowest close       | Not timed    | 895 ms          | Not timed
20 rounds           | Not run      | 60/60 returns   | Not run
Calculator state    | Not tested   | Close + restart | Not tested
Long press          | PineDFU      | PineDFU         | Not tested
Unexpected restarts | 1            | None observed   | Not checked
```

The quick ring stayed Terminal, Stopwatch, Heart and Steps. Settings and
Software were also resident; About was a launcher entry. Bluetooth scans
confirmed update mode before and after installing. Steps and its logger
returned after the long press and again after a deliberate restart.
Calculator kept an unfinished sum through closing and that restart.

Enabling Torch (Flashlight), Calculator, Alarm and Timer brought the total
to eight resident apps and three entries. Each round opened each entry and
returned to Terminal. Median/slowest switch times in ms (open, then return;
no tapping or launcher navigation): About 1,477/1,494 and 705/707; Torch
296.5/305 and 706/708; Calculator 475/481 and 745/895.

The largest block fell from 7,328 B before the rounds to 4,752 B by the
first return and stayed there for all 60 readings and the later manual
check. Round-end free heap after GC was 13,184 B in rounds 1 and 4 and
13,200 B in every other round. The separate snapshot after manual use
showed 12,720 B free. After the restart and walk it was 13,840 B with a
5,808 B largest block. The rounds show no continuing decline, not stability
over days.

The earlier build (`bd30bfc`) had restarted unexpectedly once before the
trial. Its diagnostics point to an uncaught exception; the trigger is
unknown. The short run does not show that this is fixed. At the planning
checkpoint, consider on-demand uploads (`wasp-os-yvm.9`) next, then Game of
Life and capacity testing. Keep everyday reliability open for the epic.

## Why the first watch trial stopped (wasp-os-yvm.13)

**Watch:** Steps and its logger disappeared and stayed missing after firmware
rollback until settings were restored and the watch restarted. Local build
edits and a missing boot error left the cause unknown. Steps now tries the
accelerometer up to three times. If an app disappears, read
`wasptool eval "print(wasp.system.failures)"` before restarting or changing
settings; a restart clears the evidence.

**Emulator only:** Reducing the heap made other apps fail before Steps.
A simulated accelerometer reset failure reproduced the missing app and
logger, but neither experiment establishes what happened on the watch.

## What stays loaded

Alarm, Timer, Pomodoro, Stopwatch, Heart and the current watch face. They have
to act while closed, or are always a swipe away. They are best built into the
firmware, where they use far less RAM. Every other application stays loaded too
unless it opts in, so nothing changes for an application nobody has checked.

## How it works

- **Opening:** close the old application, clean up RAM, load the new one.
- **Opting in:** a built-in application declares it; an upload is pushed with
  `wasptool app push --on-demand`. Nothing is inferred from a file name, so an
  application nobody has checked stays loaded.
- **Closing:** let the application tidy up, save its state if it changed, then
  release everything it used.
- **Saving:** wasp-os owns the files. An application only says what to save and
  how to put it back, so none has to invent its own storage.
- **When something fails:** go back to the watch face and allow another try. A
  damaged or missing save means the application starts fresh. If you switch to
  another application while one is still loading and that load then fails, you
  stay on the application you switched to and the failed one stays in the
  launcher for another try.

## What it costs

- **A possible short pause** when opening or closing an application.
- **Failure can move** from startup to the moment an application is opened.
- **RAM can break into smaller pieces.** MicroPython cannot move objects to close
  gaps, so a small leftover can stop a large application loading even when enough
  RAM is free in total. The largest free piece therefore matters as much as the
  total, and must level off over repeated use.
- **Internal flash is nearly full,** and the shared code has to fit in it.

## What must never happen

The watch must always stay recoverable over Bluetooth with `wasptool`. This work
never replaces the bootloader, never writes to its part of flash, and never
weakens the watchdog, the long button press or safe mode.

## Ruled out

- **Moving objects to defragment RAM:** it would mean rewriting the core of
  MicroPython.
- **Running uploads directly from the 4 MB chip:** the hardware cannot do it.
- **Only trimming each application:** worth doing where it is cheap, but it does
  not change the basic problem. Releasing Timer's controls saved 32 B
  (*emulator*).
- **Hundreds of applications, for now:** the launcher list and settings would
  have to be read from flash a page at a time.

## How we will know it worked

The emulator can rule a change out, but it cannot prove success. The epic closes
only on readings and everyday use on a real watch: more applications enabled and
usable than before, free RAM and its largest piece holding steady over days, and
alarms, timers, notifications and Bluetooth still dependable.
