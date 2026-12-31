# On-demand apps: why and what changes

This explains why wasp-os is moving to loading applications when they are
opened, what that improves on a PineTime, and what it will not do. The work is
tracked in the `wasp-os-yvm` epic, which holds the status and the tickets. Until
that work lands, "after" below describes the goal, not how the watch behaves.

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
| Adding an ordinary application | Often worth a flash     | Upload it                   |
| Closing an application       | Its place is lost on restart | Its place can be saved   |

"Before" RAM for Snake is from the emulator. Everything under "after", and the
count of extra uploads, is an estimate until it is measured.

The real starting point is a *watch* reading from 2026-12-30: 12,160 B free, of
which the largest single piece was 7,392 B. The details, and how to repeat it,
are in [Architecture](ARCHITECTURE.md).

## What stays loaded

Alarm, Timer, Pomodoro, Stopwatch, Heart and the current watch face. They have
to act while closed, or are always a swipe away. They are best built into the
firmware, where they use far less RAM. Every other application stays loaded too
unless it opts in, so nothing changes for an application nobody has checked.

## How it works

- **Opening:** close the old application, clean up RAM, load the new one.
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
