# wasptool

Talk to a [wasp-os](https://github.com/wasp-os/wasp-os) smart watch over
Bluetooth: update its firmware, set its clock, send it notifications, copy
files to and from it, or open a MicroPython prompt on it.

## Install

wasptool is on [PyPI](https://pypi.org/project/wasptool/). With
[uv](https://docs.astral.sh/uv/) you can run it without installing:

```sh
uvx wasptool update
```

or install it as a command:

```sh
uv tool install wasptool
```

`pipx install wasptool` works too. To convert images for the Gallery app
with `wasptool gallery add`, install `wasptool[images]`, which adds Pillow.

## Use

```sh
wasptool scan                       # the watches in range, and what to do with them
wasptool info                       # version, battery, memory, ...
wasptool update                     # update to the latest build, after asking;
                                    # or install it over InfiniTime or in the bootloader
wasptool update --check             # only show what's new
wasptool rtc set                    # set the watch to this computer's time
wasptool notify "Build" "Passed"    # show a notification
wasptool alarm                      # the alarms
wasptool alarm set 7:30 --days weekdays   # add one, or change the one at 7:30
wasptool alarm unset 7:30           # remove it ("all" removes them all)
wasptool face                       # the watch faces, * marks the one in use
wasptool face PixelClock            # use another one
wasptool ota wasp-os-pinetime-*.zip # update the firmware from a file
wasptool ota reloader-mcuboot-*.zip # install the wasp-os bootloader on a watch running InfiniTime
wasptool gallery add photo.jpg      # put an image in the Gallery app, cropped to fill the screen
wasptool gallery                    # the images ("remove NAME" takes one out)
wasptool app                        # the apps and watch faces, built in or uploaded
wasptool app push myapp.py          # compile, upload and turn on an app or a face
wasptool app push taps.py --on-demand Taps app  # the same, loaded only while open
wasptool app switch                 # use built-in versions of matching uploads and delete the uploads
wasptool push apps/snake.py         # copy a file to the watch
wasptool pull alarms.txt            # and back
wasptool eval "print(wasp.watch.battery.voltage_mv())"
wasptool exec script.py
wasptool console                    # a MicroPython prompt (Ctrl-X exits)
wasptool reset [--bootloader]
```

`wasptool --help` and `wasptool COMMAND --help` list the rest.

With more than one watch around, pick one with `--device NAME` or
`--device ADDRESS`. If connecting fails now and again, which some radios
shared with Wi-Fi do, raise `--retries` (3 by default).

`update` installs the latest build from https://wasp-os.org/builds/ after
checking its sha256. With no watch running wasp-os in range, it installs
wasp-os on one waiting in its bootloader, or on a PineTime running
InfiniTime, which gets wasp-bootloader first. Use `--url` to point it at another `releases.json`.

### Apps and watch faces

`wasptool app` lists every app and watch face on the watch, built in or
uploaded, and whether each is on. `wasptool app push` compiles a `.py` with
`mpy-cross` (or sends a `.mpy` as it is), uploads it to the watch's apps
directory and turns it on, replacing any loaded copy; a file under a
`watch_faces` directory is taken to be a watch face, and `--face` and `--app`
override that. `wasptool app on` and `off` turn an app on and off, like the
Software app does, and the choice survives a restart; `wasptool app rm` turns
an uploaded app or face off and deletes the file, and refuses for one that is
only built in. `wasptool app switch` is the other way round: for every upload
the firmware now running has built in, it moves the saved watch face and the
`apps` setting to the built-in copies, deletes the uploads, restarts the watch
and shows what it is using. It asks first unless `--yes` is given. `tools/firmware.sh`
runs it after an install. An app the firmware keeps unloaded while it is closed
is listed, turned on and turned off correctly only by this version of wasptool
or later.

An application that is only useful while it is open can be loaded when
opened and released when closed, so the watch keeps only its name and icon
for it in between:

```sh
wasptool app push taps.py --on-demand Taps app
apps/taps.mpy is on
wasptool app list
NAME            TYPE   SOURCE      STATE
alarm           app    built in    off
calculator      app    built in    off
clock           face   built in    off
taps            app    uploaded    on
week_clock      face   built in    on

RAM free: 18.4 KB
```

`NAME` is the launcher label (1-12 letters, digits or spaces) and `ICON` one
of the shared icons `app`, `about`, `software`, `settings`, `torch` or
`calc`. The option is your assertion that a fresh instance is safe: the
application must set everything up in `foreground()` and keep its place
with `save_state()` and `restore_state()` (see the application guide).
Watch faces, and Alarm, Timer, Pomodoro, Stopwatch, Heart and Steps, are
refused. The opt-in is a short record on the last line of
`apps/taps.mpy`, so nothing else can be left behind: a later push without
`--on-demand`, from this or an older wasptool, replaces the file and the
application stays loaded again; firmware without on-demand uploads ignores
the record and loads the application as before. `--source` sends the `.py`
as it is instead of compiling it; MicroPython then compiles it in RAM at
every opening, so prefer the default `.mpy`. An interrupted push leaves the
previous file in place.

The compiler is looked for at `--mpy-cross`, then in this repository's
`micropython/mpy-cross/build`, then on your `PATH`. An uploaded app that is
also built in reverts to the built-in copy after a restart; a watch face does
not, which is what `app switch` is for.

### Going back to an old build

Builds from before November 2026 hang at "Mount FS" on the filesystem
newer builds use. To go back to one, back up what you want to keep with
`pull`, then use `wasptool ota --wipe old.zip`: it blanks the filesystem
first, and the old build formats it on its first boot.

### Colmi P8 on its stock firmware

A Colmi P8 or P8b on the stock Da Fit firmware takes its first update over Da
Fit's own protocol: `wasptool dafit DaFitBootloader23Hacked.bin` sends
atc1441's bootloader, after which `ota` sends FitBootloaderDFU2.0.1.zip,
then bootloader-daflasher-p8-<version>.zip, then the wasp-os firmware. The two helper
files are in atc1441's DaFlasherFiles repository.

## How it works

The watch's console is the Nordic UART Service; wasptool runs Python on it
through MicroPython's raw REPL. Firmware updates use Nordic's legacy DFU
protocol, which both the wasp-os bootloader and InfiniTime's speak. `ota`
refuses a package meant for the other OS, and one for another board
unless told `--force`.
