Installation Guide
==================

.. contents::
   :local:

Most people never need to build wasp-os: the latest build for each watch
is on `wasp-os.org/builds <https://wasp-os.org/builds/>`_. A new watch
takes two updates over the air, with no tools or disassembly: first the
:ref:`wasp-bootloader<Installing wasp-bootloader>`, then
:ref:`wasp-os itself<Installing wasp-os>`. On a PineTime that runs
InfiniTime or waits in the wasp-bootloader, wasptool does both, and from
then on it fetches and installs new builds by itself:

.. code-block:: sh

    uvx wasptool update

:ref:`Device Support` says how to install on each watch.
:ref:`Building wasp-os from source` is for when you want to change wasp-os
or pick your own apps.

.. _Device Support:

Device Support
--------------

Wasp-os can run on multiple devices and, in time, will hopefully be ported to
many more.

In terms of deciding which device to buy we can suggest two criteria to help.

The first is simply based on aesthetic appeal. A watch is something that you
take everywhere and sits somewhere between clothing and jewellery. That means
it is important to choose a device that feels good on the wrist and
looks right when you glance at it. Aesthetics matter!

The second criteria is more subtle. In most cases, there is not really many
important technical differences between the devices. They all use a Nordic
chipset and have the same display controller running a 240x240 panel. So the
second criteria is not technical, it is about community. The Pine64 PineTime is
unique among the devices supported by wasp-os because it is intended that the
watch be used to run a variety of different open source or free software
operating systems. By manufacturing a watch with the intention that it be
hacked every which way from Sunday then we get a bigger, stronger community
focused on the PineTime. There is a vibrant support forum, multiple different
OS developers (who share ideas and knowledge even when hacking on very different
code bases) combined with a `near complete set of hardware documentation
<https://wiki.pine64.org/index.php/PineTime>`_.

There's definitely a lot of fun to be had buying something off-the-shelf and
hacking it to become something the manufacturer never intended. We know this
because we've done it! However there is also enormous benefit from
participating in a community, especially if you enjoy working with or learning
from other developers. Devices that can repurposed to run wasp-os are often
only sold for short periods and may experience undocumented technical changes
between manufacturing runs that can cause compatibility problems. This makes it
hard for a large community to form around these devices.

Thus the second criteria it to think about your own needs and abilities. If
you want to enjoy the social and community aspects of working together on open
source watch development then you should look very closely at the PineTime.

Pine64 PineTime
~~~~~~~~~~~~~~~

`Pine64 PineTime <https://www.pine64.org/pinetime/>`_ is a square smart watch
based on an nRF52832 SoC and includes a 240x240 colour display with touch
screen, a step counter and a heart rate sensor.

wasp-os can be installed directly from the factory default operating
system using an over-the-air update with no tools or disassembly
required. wasptool, from a computer with Bluetooth, or Gadgetbridge for
Android can be used to install both the
:ref:`wasp-bootloader<Installing wasp-bootloader>` and the
:ref:`main OS image<Installing wasp-os>`.

.. note::

    The early adopter PineTime Developer Edition came pre-programmed
    with a proprietary test firmware rather than the current factory
    default OS. If you have an early adopter unit then it will appear
    in the device list as *Y7S*. In this case the process needed for an
    OTA update is different. Use DaFlasher for Android to install both
    the :ref:`wasp-bootloader<Bootloader DaFlasher>` and the
    :ref:`main OS image<Main OS DaFlasher>`.

The `developer edition <https://store.pine64.org/?product=pinetime-dev-kit>`_
comes without the case glued shut. This allows access to the Serial Wire
Debug (SWD) pins which can make debugging easier. On developer edition
devices it is also possible to install the wasp-bootloader using an
:ref:`SWD programmer<Bootloader SWD>`.

The wasp-os simulator
~~~~~~~~~~~~~~~~~~~~~

The simulator allows you to run wasp-os programs using the Python
interpreter included with your host operating system. The simulator
provides a 240x240 colour display together with a touch screen and a
physical button, all of which appears as a window on your host computer.

The simulator has large quantities of memory and, whilst useful for
exploring wasp-os and testing your programs are syntactically correct,
it is not a substitute for testing on real hardware. See
:ref:`Testing on the simulator` for more details on how to use the
simulator. It runs from a checkout of the source, see
:ref:`Building wasp-os from source`:

.. code-block:: sh

    uv run make sim

Colmi P8
~~~~~~~~

The `Colmi P8 <https://www.colmi.com/products/p8-smartwatch>`_ is an almost
square smart watch based on an nRF52832 SoC and includes a 240x240 colour
display with touch screen, a step counter and a heart rate sensor.

.. warning::

    The P8 has multiple hardware revisions and the newest version (the
    one that includes a magnetic charger) uses a different and,
    currently, unsupported step counter module. The new models will
    boot wasp-os successfully but the step counter application will
    be disabled and cannot function.

    The newer "Colmi P8 Plus" is based on the GR5515 instead of NRF52832
    and is currently unsupported.

DaFlasher for Android can be used to install both the
:ref:`wasp-bootloader<Bootloader DaFlasher>` and the
:ref:`main OS image<Main OS DaFlasher>`. No tools or disassembly is
required.

Senbono K9
~~~~~~~~~~

The Senbono K9 is unsupported: standard wasp-os firmware no longer builds it.
If you have one and want to look after the port, please contact us through the
`issue tracker <https://github.com/wasp-os/wasp-os/issues>`_. The
`0.5 release notes <https://github.com/wasp-os/wasp-os/blob/main/tools/site/news/wasp-os-0.5.md>`_
explain the change.

.. _Getting a build:

Getting a build
---------------

`wasp-os.org/builds <https://wasp-os.org/builds/>`_ has the latest build
for each supported watch. Its files carry the board and the version in
their names:

* ``wasp-os-<board>-<version>.zip``: wasp-os itself, see
  :ref:`Installing wasp-os`.
* ``reloader-mcuboot-<board>-<version>.zip``: installs the wasp-bootloader
  on a PineTime that runs InfiniTime.
* ``reloader-<board>-<version>.zip``: updates the wasp-bootloader on a
  watch that has it already.
* ``bootloader-daflasher-<board>-<version>.zip``: installs the
  wasp-bootloader with DaFlasher.
* ``bootloader.hex``: the wasp-bootloader and the SoftDevice, for an
  :ref:`SWD programmer<Bootloader SWD>`.

Builds from before December 2026 called these ``micropython.zip``,
``reloader-mcuboot.zip`` and so on. On a watch that runs wasp-os,
``wasptool update`` downloads the right build itself, so there is nothing
to download by hand. Older releases, back to 0.4, are on
`GitHub <https://github.com/wasp-os/wasp-os/releases>`_.

Every change to wasp-os is also built by its continuous integration (CI).
Those builds are less tested than the published ones. To try one, log in
to GitHub, open the
`latest successful run <https://github.com/wasp-os/wasp-os/actions?query=is%3Asuccess+branch%3Amain+workflow%3Abinary>`_
and download its artifacts. A fork of wasp-os on GitHub builds its own
changes the same way.

.. warning::

    If you have a sealed device (e.g. no means to debrick your watch using
    an SWD debug probe) then be aware that, because CI builds are cutting
    edge, there is a small risk of bricking. In particular it is
    strongly recommended not to install the bootloader from the CI builds
    on sealed devices. Instead use the bootloader from a published build.
    If in doubt... wait!

.. _Installing wasp-bootloader:

Installing wasp-bootloader
--------------------------

.. note::

    This step is only for a watch that still runs InfiniTime (or another
    mcuboot-based firmware). A watch that already runs wasp-os has the
    wasp-bootloader: skip to :ref:`Installing wasp-os` and send
    ``wasp-os-pinetime-<version>.zip`` only.
    ``reloader-mcuboot-pinetime-<version>.zip`` is built to run under mcuboot;
    sent through the wasp-bootloader it is written to the application area, the bootloader jumps into it, the watchdog restarts the watch, and
    the bootloader logo repeats. Holding the button while the watch
    restarts keeps the bootloader in OTA update mode, where
    ``wasp-os-pinetime-<version>.zip`` can be sent again.

.. _Bootloader wasptool:

wasptool
~~~~~~~~

From a computer with Bluetooth, wasptool installs wasp-os on a PineTime
that runs InfiniTime: the wasp-bootloader first, then wasp-os itself.

* Ensure the watch is fully charged first. Running out of power during
  this process can brick sealed devices.
* Wake the watch so that InfiniTime shows a watch face, then run:

  .. code-block:: sh

      uvx wasptool update

* wasptool downloads the reloader and wasp-os from
  `wasp-os.org/builds <https://wasp-os.org/builds/>`_ and sends the
  reloader. The watch restarts into it, and it draws a small blue pine
  cone that slowly turns white; this takes a few minutes. Once the watch
  shows the wasp-os logo, wasptool sends wasp-os itself.

To send a reloader you have yourself instead, use
``uvx wasptool ota reloader-mcuboot-pinetime-<version>.zip``. The watch
then waits in :ref:`OTA update mode<OTA update mode>` for
:ref:`wasp-os itself<Main OS wasptool>`.

.. _Bootloader Gadgetbridge:

Gadgetbridge for Android
~~~~~~~~~~~~~~~~~~~~~~~~

For Pine64 PineTime devices running Infinitime then Gadgetbridge for Android
can be used to install wasp-bootloader:

* Ensure the watch is fully charged before attempting to install the
  wasp-bootloader. Running out of power during this process can brick
  sealed devices.
* Copy ``reloader-mcuboot-pinetime-<version>.zip`` (see :ref:`Getting a build`) to
  your Android device and download
  `Gadgetbridge <https://f-droid.org/en/packages/nodomain.freeyourgadget.gadgetbridge/>`_
  for Android if you do not already have it.
* Wake the device so that InfiniTime is showing a watch face.
* Connect to the *InfiniTime* device using Gadgetbridge, tap on the "+" button on the
  bottom right of the screen to add a new device, *InfiniTime* should be detected.
* Tap on it and Gadgetbridge will pair and connect to your device. Use the file browser
  application and find and send ``reloader-mcuboot-pinetime-<version>.zip``
  to the device.
* When the progress meter reaches 100% Gadgetbridge will disconnect
  and the watch will reboot.
* The watch will boot the reloader application which draws a small blue
  pine cone in the centre of the screen. The pine cone acts a progress
  meter and will slowly become white. Once the update is complete the
  watch will show the wasp-os logo and an additional on-screen prompt.

.. image:: https://img.youtube.com/vi/lPasAt1LJmo/0.jpg
   :target: https://www.youtube.com/watch?v=lPasAt1LJmo
   :alt: Over-the-air update from Infinitime to wasp-os
   :width: 320
   :height: 240

`Over-the-air update from Infinitime to wasp-os <https://www.youtube.com/watch?v=lPasAt1LJmo>`_

.. note::

    If you want to restore the PineTime factory firmware then you can
    use Gadgetbridge to do this. Perform a long press reset and then
    use Gadgetbridge to send ``reloader-factory-pinetime-<version>.zip`` to the *PineDFU*
    device. GadgetBridge may list *PINE DFU* as an unsupported device.
    See the work around at the end of
    :ref:`main OS image<Main OS Gadgetbridge>`.

.. _Bootloader DaFlasher:

DaFlasher for Android
~~~~~~~~~~~~~~~~~~~~~

To install the bootloader using DaFlasher for Android:

* Ensure the watch is fully charged before attempting to install the
  wasp-bootloader. Running out of power during this process can brick
  sealed devices.
* Download and install
  `DaFlasher <https://play.google.com/store/apps/details?id=com.atcnetz.paatc.patc>`_
  and copy the DaFlasher bootloaders to your Android device. You will need
  `DaFitBootloader23Hacked.bin <https://github.com/atc1441/DaFlasherFiles/blob/master/DaFitBootloader23Hacked.bin>`_ and
  `FitBootloaderDFU2.0.1.zip <https://github.com/atc1441/DaFlasherFiles/blob/master/FitBootloaderDFU2.0.1.zip>`_.
* Copy ``bootloader-daflasher-<board>-<version>.zip`` (see :ref:`Getting a build`) to your Android device.
* Open the app and connect to the device (e.g. *Y7S* if you have a developer
  edition PineTime).
* Read the disclaimer carefully, then click **Ok**.
  PineTime).
* Click **Select file** and choose ``DaFitBootloader23Hacked.bin``, then wait
  for the payload to be transferred and for the install process to complete
  on the watch (leaving three coloured squares on the display).
* Press the Back button to return to the scanner and connect to the device.
  The device name will have changed to *ATCdfu*.
* Click **Do DFU Update**.
* Click **Select DFU file** and select ``FitBootloaderDFU2.0.1.zip``, then wait
  for the payload to transfer and the update to take place. The watch should
  be showing a single red square which is captioned *ATCnetz.de*.
* Click **Select DFU file** again and select
  ``bootloader-daflasher-<board>-<version>.zip``. Once the update is complete the watch will
  show the wasp-os logo and some additional on-screen prompt.

It is important to ensure that both ``bootloader-daflasher-<board>-<version>.zip``
and ``wasp-os-<board>-<version>.zip`` match the device you are installing
for; check the board in their names. The bootloader does not check;
``wasptool ota`` does, for packages built since December 2026, which carry
the board they are for.

An end-to-end video of the above process (and the final install of wasp-
os) is also available:

.. image:: https://img.youtube.com/vi/VJoDtMy-4pk/0.jpg
   :target: https://www.youtube.com/watch?v=VJoDtMy-4pk
   :alt: Installing MicroPython on a Colmi P8 smart watch using DaFlasher
   :width: 320
   :height: 240

`Installing MicroPython on a Colmi P8 smart watch using DaFlasher <https://www.youtube.com/watch?v=VJoDtMy-4pk>`_

.. warning::

    The first step cannot be reversed. Once ``DaFitBootloader23Hacked.bin``
    has been installed the factory firmware will be permanently removed
    from the device.

    Although it is not possible to restore the factory firmware it is
    possible to switch back to Softdevice 5.0.1 and/or Softdevice 2.0.1
    on order to run alternative firmwares such as
    `ATCwatch <https://github.com/atc1441/ATCwatch>`_. The zip updates
    in `DaFlasherFiles <https://github.com/atc1441/DaFlasherFiles>`_ cannot
    be applied directly but we can return to the DaFlasher bootloaders
    by installing
    `DS-D6-adafruit-back-to-desay-sd132v201.zip <https://github.com/fanoush/ds-d6/blob/master/micropython/DS-D6-adafruit-back-to-desay-sd132v201.zip>`_
    followed by
    `ATCdfuFromSD2toSD5.zip <https://github.com/atc1441/DaFlasherFiles/blob/master/ATCdfuFromSD2toSD5.zip>`_

.. _Bootloader SWD:

Using an SWD programmer
~~~~~~~~~~~~~~~~~~~~~~~

There are many different SWD programmers that can be used to install
wasp-bootloader. Use the
`PineTime SWD programming guide <https://wiki.pine64.org/index.php/Reprogramming_the_PineTime>`_
to lookup the specific instructions for your programmer.

Use the SWD programmer to install ``bootloader.hex`` to the device.
This file is an Intel HEX file containing both the bootloader and the Nordic
SoftDevice. Once the bootloader is installed the watch will boot, display a
logo and wait for a OTA update.

.. note::

    If you have a new device then it may have been delivered with flash
    protection enabled. You must disable the flash protection before trying to
    program it.

    Be careful to disconnect cleanly from the debug software since just pulling
    out the SWD cable will mean the nRF52 will still believe it is being
    debugged (which harms battery life because the device won't properly enter
    deep sleep states).

.. _Installing wasp-os:

Installing wasp-os
------------------

.. note::

    Updating from wasp-os 0.4 or an earlier build? The filesystem on the
    watch is reformatted on the first boot, because LittleFS now uses the
    flash chip's 4 KiB blocks. Copy anything you want to keep off ``/flash``
    first (``wasptool pull``), and expect the default ``main.py``
    afterwards.

    Going back the other way needs a step more: an older build hangs at
    "Mount FS" on the new filesystem instead of reformatting it. Wipe the
    filesystem from the running watch first, then flash the older build,
    which formats the empty chip on its first boot::

        wasptool ota --wipe micropython.zip

.. _Main OS wasptool:

wasptool
~~~~~~~~

On a watch that runs wasp-os, wasptool asks the watch which board it is,
downloads the latest build for it and installs it:

.. code-block:: sh

    uvx wasptool update

``uvx`` runs wasptool straight from `PyPI <https://pypi.org/project/wasptool/>`_;
``uv tool install wasptool`` installs it as a command. ``uv`` itself is
`a single download <https://docs.astral.sh/uv/getting-started/installation/>`_.

``wasptool update`` also installs wasp-os on a watch that waits in
:ref:`OTA update mode<OTA update mode>`, such as one that has just got the
wasp-bootloader; it tells the board from the name the bootloader
advertises. To install another build, such as one of your own (see
:ref:`Building wasp-os from source`), give wasptool the file. If the watch
is running wasp-os, the command puts it into OTA update mode first:

.. code-block:: sh

    uvx wasptool ota wasp-os-pinetime-<version>.zip

A full update takes a little over three minutes. If the watch is already in
OTA update mode (it advertises as *PineDFU*), the same command finds it there
and goes straight to the upload. With more than one watch around, pick one
with ``--device`` and its name or Bluetooth address (``wasptool scan`` lists
them).

wasptool exits with a non-zero status if the update fails. A failed update
leaves the watch in OTA update mode, so you can simply try again.

.. _Main OS Gadgetbridge:

Gadgetbridge for Android
~~~~~~~~~~~~~~~~~~~~~~~~

To install the main firmware using Gadgetbridge for Android:

* Copy ``wasp-os-<board>-<version>.zip`` (see :ref:`Getting a build`) to
  your Android device and download
  `Gadgetbridge <https://f-droid.org/en/packages/nodomain.freeyourgadget.gadgetbridge/>`_
  for Android if you do not already have it.
* Ensure the watch is running in :ref:`OTA update mode<OTA update mode>`.
* Connect to the device (e.g. *PineDFU* if you have a PineTime) using
  Gadgetbridge, use the file browser application and send ``wasp-os-<board>-<version>.zip`` to the 
  device.
* When the upload is complete the watch will reboot and launch the digital
  clock application.

.. note::

    GadgetBridge may list PINE DFU as an unsupported device. This prevents users from 
    sending the ``wasp-os-<board>-<version>.zip`` file to the device. Do the following to work around
    this: In GadgetBridge, go to discovery and pairing options and allow unsupported 
    devices.
      
    The Pinetime will show up as an unsupported device. Long-press it and select Add
    as a test device. A list of devices will show up. Scroll down to Pinetime and select
    it. The device will be added and you then can upload the ``wasp-os-<board>-<version>.zip`` file.

.. _Main OS DaFlasher:

DaFlasher for Android
~~~~~~~~~~~~~~~~~~~~~

To install the main firmware using DaFlasher for Android:

* Copy ``wasp-os-<board>-<version>.zip`` (see :ref:`Getting a build`) to
  your Android device and download
  `DaFlasher <https://play.google.com/store/apps/details?id=com.atcnetz.paatc.patc>`_
  if you do not already have it.
* Ensure the watch is running in :ref:`OTA update mode<OTA update mode>`.
* Open the app and connect to the device (e.g. *PineDFU* if you have a
  PineTime).
* Click **Do DFU Update**.
* Click **Select DFU file** and select ``wasp-os-<board>-<version>.zip``.
* When the upload is complete the watch will reboot and launch the digital
  clock application.

.. _Building wasp-os from source:

Building wasp-os from source
----------------------------

You need this only to change wasp-os or to pick your own apps; to run it,
start from :ref:`Getting a build`.

Install prerequisites
~~~~~~~~~~~~~~~~~~~~~

The Python tooling used to build wasp-os and run the simulator is managed
with `uv <https://docs.astral.sh/uv/>`_, which also fetches a suitable Python
(3.14 or later) if your system does not have one. After `installing uv
<https://docs.astral.sh/uv/getting-started/installation/>`_, run this from
the top of the wasp-os tree:

.. code-block:: sh

    uv sync

This creates a ``.venv`` with everything needed to build firmware and run the
simulator and its tests. Run ``make`` through uv so that it uses that
environment, for example ``uv run make -j`nproc` BOARD=pinetime all`` or
``uv run make check``.

Talking to a watch over Bluetooth (OTA updates, the console, setting the
time) uses ``wasptool``, which is a separate package with its own
environment, published on `PyPI <https://pypi.org/project/wasptool/>`_.
Install it as a command with:

.. code-block:: sh

    uv tool install wasptool

See ``tools/wasptool/README.md`` for everything it can do. To try changes
to wasptool itself, install it from the tree instead:
``uv tool install ./tools/wasptool``.

To regenerate the documentation add the ``docs`` group and install graphviz:

.. code-block:: sh

    sudo apt install graphviz
    uv sync --group docs

Building the firmware also needs the usual build tools, a toolchain for
the Arm Cortex-M4 and the `picolibc <https://keithp.com/picolibc/>`_ C
library. Your distribution's packages are fine; the CI uses Ubuntu 24.04's
gcc-arm-none-eabi 13.2 and picolibc 1.8.6. On Debian or Ubuntu:

.. code-block:: sh

    sudo apt install wget git build-essential unzip \
      gcc-arm-none-eabi picolibc-arm-none-eabi

.. note::

    There are known problems with toolchains older than gcc-7.3 when
    link time optimization is enabled during the MicroPython build
    (LTO is enabled by default).

Install prerequisites via Nix
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. note::

    This setup method uses the gcc-arm-embedded package from nixpkgs, version
    14 where nixpkgs has it, which is the toolchain the firmware is tested
    with; gcc 13 is known to work as well. If you encounter any problems
    please try the manual installation above and report the issue in the
    issue tracker.

To build wasp-os with `Nix <https://nixos.org/nix>`_, ensure it is installed
then open a terminal and run the following command in the wasp-os repository:

.. code-block:: sh

    nix-shell tools/nix/shell.nix

Or if you are using the experimental flake commands:

.. code-block:: sh

    nix develop ./tools/nix

You will be dropped in a shell where all required dependencies are available.
All ``make`` commands should be usable from this shell.

Build
~~~~~

Fetch the submodules once:

.. code-block:: sh

   make submodules

Then build everything for the PineTime, or with ``BOARD=p8`` for the
Colmi P8 (see :ref:`Device Support`):

.. code-block:: sh

    uv run make -j `nproc` BOARD=pinetime all

The output is stored in ``build-pinetime/`` (or ``build-p8/``). The
packages are named after the board and the version, so packages for
different watches can't be mixed up once copied elsewhere:

* ``wasp-os-pinetime-<version>.zip``: the main OS image, installed over the
  air (see :ref:`wasptool<Main OS wasptool>`). Builds before December 2026
  called it ``micropython.zip``.
* ``bootloader.hex`` and ``bootloader-daflasher-pinetime-<version>.zip``: the
  wasp-bootloader
* ``reloader*-pinetime-<version>.zip``: the reloader, used to install or
  update the bootloader over the air

To build only the main OS image use ``uv run make -j `nproc` BOARD=pinetime
micropython``, and to build the optional apps in ``apps/`` (which can be copied
to the watch at run time) use ``uv run make apps``.

.. _Building with Docker:

Build and install with Docker
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Building needs the Arm toolchain and picolibc above on the machine doing the
building. With Docker instead, ``tools/firmware.sh`` builds the same PineTime
main OS image in a container and installs it on the watch, from the
``wasp.toml`` in your checkout as it stands, uncommitted edits included:

.. code-block:: sh

    tools/firmware.sh               # build, show the summary, ask, install
    tools/firmware.sh --build-only  # build and show the summary
    tools/firmware.sh --yes         # build and install without asking

It needs nothing but Docker and ``wasptool``, and runs from any directory;
the submodules must be fetched first, as above. It asks for confirmation only
when stdin is a terminal; without one it installs nothing unless ``--yes`` is
given. The first run creates the build image, which takes a few minutes; later
runs reuse it. The bootloader and reloader are not built.

It builds a copy of the checkout, so your own files are never touched, and
leaves the package in ``build-pinetime/`` with the full compiler output in
``build-pinetime/build.log``. Before installing it shows the apps and faces
``wasp.toml`` selects and how much flash is free; if the firmware does not
fit, it says by how much and nothing is installed. A failed install leaves the
watch in :ref:`OTA update mode<OTA update mode>` and prints the
``wasptool ota`` command to try again; :ref:`Troubleshooting` covers the rest
(see also :ref:`wasptool<Main OS wasptool>`).

After a successful install the watch is asked about uploads the new firmware
now has built in. An app or watch face uploaded before it was built into
``wasp.toml`` is still in ``/flash/apps`` and the saved settings still name
it: a watch face keeps running the old copy, while an app that is turned on
already runs the built-in copy after the restart. The script waits for the
watch to restart and asks:

.. code-block:: text

    Installed. These uploads are now built in:
      terminal       in use as your watch face
      game_of_life   off

    Switch to the built-in versions and delete the uploads? [Y/n]

Answering yes saves the built-in copies of the watch face in use and of the
turned-on apps, deletes those uploads and nothing else, restarts the watch and
shows what it is using, with the RAM they give back:

.. code-block:: text

    Watch face   terminal (built in)
    Deleted      terminal, game_of_life
    RAM free     12 KB

Nothing changes if you answer no, if there is no terminal to ask on, or if
nothing on the watch is now built in; ``--yes`` answers the question, and
``--build-only`` never contacts the watch at all. This step is
``wasptool app switch``, run by whichever ``wasptool`` has the ``app``
commands: the one on your ``PATH``, or this checkout's copy through ``uv``,
whose environment goes under ``build-pinetime/``. If the watch cannot be
reached, the script says the firmware is installed but this step was not done,
and prints the command that runs only it.

.. _heapbench:

Build and measure heap use with heapbench
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``tools/heapbench`` is an opt-in profiler and capacity benchmark. It measures
how much of the watch's 42.5 KB heap each boot stage and application retains,
on a 32-bit MicroPython built to the watch's heap size, and how many apps fit
before the heap runs out. It is for measuring before and after memory work; it
adds nothing to a normal build, the simulator or the firmware, and it never
contacts a watch.

It needs Docker, as :ref:`Building with Docker` does, plus -- on Apple
silicon -- Rosetta, because the 32-bit target is a ``linux/amd64`` container.
Run ``make submodules`` first: the build needs the MicroPython submodule
checked out and stops without it -- the build initialises only
``lib/micropython-lib`` on its own. The first run then builds the 32-bit
target, which takes a few minutes; later runs reuse the cache under
``build-heapbench/``. Then measure the tree as it stands:

.. code-block:: sh

    uv run --locked python3 tools/heapbench/bench.py

This derives the heap limit from the checked-in PineTime linker scripts,
builds the 32-bit target, boots the OS under hardware stand-ins, and runs the
boot, app-lifecycle, capacity, repeated-Settings-visits and load-cost
measurements. It prints three
80-column reports -- the bytes free after startup and what each app takes of
them, heap use per boot stage, and a fixed capacity test -- and writes those,
the raw traces, a summary and provenance (revisions, configuration, emitter
and freeze flags) to an output directory, ``tools/heapbench/baseline/<rev>`` by
default; build artifacts and
intermediates are cached under ``build-heapbench/``. Pass ``--no-build`` to
reuse an existing target, or ``--out DIR`` to write elsewhere. ``--build-only``
prepares the fixture, the 32-bit target and the ``.mpy`` files without
measuring and writes nothing to the baseline directory; that is what CI builds
before running the integration tests in ``tools/test_heapbench.py``. The steps also
run alone: ``tools/heapbench/derive_heap_size.sh`` derives the heap limit from
the checked-in linker scripts -- no Arm toolchain or firmware build needed,
cross-checked against a built ``firmware.elf`` with ``--elf`` when present --
and ``tools/heapbench/build_target.sh`` builds the 32-bit target for one app
configuration. ``tools/heapbench/target/trace_software.py`` measures the
Software app over a long list; the start of that file tells how to run it. The
host-side checks run without Docker:

.. code-block:: sh

    uv run --locked pytest tools/test_heapbench.py

**Reading the numbers.** A *delta* is the bytes the heap retains across a step:
free bytes before it minus free bytes after it, positive when the step keeps
more. *Free* is what ``gc.collect()`` leaves; *largest* is the biggest single
run of free blocks in the allocator, which is what a large allocation needs, so a
run can fail with plenty of total free bytes; *low* is the lowest free seen
during the step; the mark resets per step, so it is not cumulative.

Compare changes by the memory report: bytes free after startup, the largest
block, and each app's cost. The capacity count depends on which apps are tried
and in what order, so it only shows whether the same test set fits better than
before; it is not how many apps a watch holds. An app counts as *usable* there
only if it launched twice and did so again after a restart. In some builds,
which apps still launch in the nearly full heap varies from run to run, for a
reason not yet found, so the count is a range over the repeats: two builds differ
only if their ranges do not overlap. The *first failure*
is the first app whose load or launch raised ``MemoryError``.

An app's own cost repeats exactly for one build, but has moved by 128 bytes between
builds that did not change the app; treat a difference that small as noise.

``summary.json`` holds the controls: what the measuring scripts themselves appear
to cost or retain, the difference in free bytes after startup with and without the uploads on
flash, and the result and launch times of every repeat.

These are emulator measurements, with limits to keep in mind:

* The 32-bit unix port's ``standard`` variant is not the watch's config: it
  uses double-precision floats and extra builtins, and it can memory-map
  read-only flash (``MICROPY_VFS_ROM``) where the watch cannot.
* The host C stack is the container's, not the watch's 8 KB, so stack-driven
  failures are not reproduced.
* ``Launch ms`` is measured under Docker and Rosetta; treat it as relative, for
  before/after comparison, not as the watch's speed.
* Native (``@micropython.native``/``viper``) code is laid out differently off
  the watch, so such an app's uploaded cost there may differ from the watch's.
* The frozen load path is real, but reading frozen bytes from internal flash
  has no cost in the emulator.

``tools/heapbench/target/trace_target.py`` takes the enable, launch, exit and
disable measurements on a real watch, with its own drivers. It needs explicit
authorization for the device and is never part of a default run; it has only been
run against a mock watch. Compile it and ``common.py`` with ``mpy-cross
-march=armv7m``, ``wasptool push`` both ``.mpy`` files, then with the app to
measure switched off:

.. code-block:: sh

    wasptool eval "import trace_target; trace_target.run('apps.user.terminal.TerminalApp')"

wasp-os is already running by then, so the boot stages and the low-water mark are
reported as ``n/a``. ``tools/heapbench/profiler.py --no-capacity FILE`` renders the
saved output.

To run the simulator and its test suite (no Arm toolchain needed):

.. code-block:: sh

    uv run make sim
    uv run make check

For the full suite, including the NOR-flash tests, build MicroPython's unix
port first:

.. code-block:: sh

    git submodule update --init micropython
    make -C micropython/ports/unix submodules
    make -C micropython/ports/unix -j4
    uv run make check

Without the unix-port binary, the two NOR-flash tests are skipped; the other
simulator tests still run.

To check one part of the suite without the rest, restrict it to a single file
or a single test:

.. code-block:: sh

    uv run make check PYTEST_RESTRICT=wasp/boards/simulator/test_unit.py
    uv run make check PYTEST_RESTRICT='wasp/boards/simulator/test_unit.py::test_lighten'

There is also a `simulator that runs in a web browser
<https://wasp-os.org/simulator/>`_, on MicroPython's WebAssembly port. ``uv run make browser`` builds it into ``build-browser``;
serve that directory, for example with ``python3 -m http.server -d
build-browser``, and open it. The watch's display, touch panel and motor use
the real drivers there, and since it is MicroPython rather than CPython it
behaves more like the watch, but viper and native code run as bytecode.
The page's controls keep the display on (without them, the watch blanks it
after 15 seconds when it is not charging), take steps, set the battery
voltage and the charger, and hang the system manager in Python code, which
the watchdog interrupts with the crash screen, or in C, after which it
restarts the watch and the About app shows the hang, as on the PineTime.
A lit screen uses some of the charging power, so charging takes longer.
What the watch keeps in
``/flash``, such as its settings, is kept in the browser's storage until
it is wiped from the page.

To rebuild the documentation:

.. code-block:: sh

    uv run --group docs make docs

The docs will be browsable in ``docs/build/html`` as per Sphinx standards.

The MicroPython build and custom-build design are described in
:doc:`Architecture <ARCHITECTURE>`.

.. _Troubleshooting:

Troubleshooting
---------------

My watch won't start
~~~~~~~~~~~~~~~~~~~~

A watch that will not start is almost always recoverable. wasp-os and the
wasp-bootloader are stored separately, so even a failed wasp-os install can
usually be repaired over Bluetooth: the bootloader survives and keeps waiting
for a new package. Find your symptom below.

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - You see
     - Do this
   * - Stuck on the start logo
     - Press and hold the button for about a second, then let go
   * - Logo again, or an install that stopped halfway
     - Send the package again: ``wasptool ota <zip>``
   * - Frozen, or restarting over and over
     - Hold the button about five seconds until the logo appears, let go,
       then send a working package
   * - No working package
     - ``wasptool update`` installs the latest published build
   * - ``FAILED`` on the screen, or it starts but misbehaves
     - Start in :ref:`Safe mode`
   * - Dark, no reaction to the button
     - Put it on the charger; see :ref:`Switched off`

The bootloader ignores the button for its first few seconds after it starts, so
if a press does nothing, wait a moment and try again.

* What can brick a sealed watch is replacing the bootloader itself (the
  ``bootloader-*`` and ``reloader-*`` packages), above all on a low battery.
  Installing a ``wasp-os-*`` package does not replace the bootloader.
* Before installing, charge the watch fully, and keep the last package that
  worked.

.. _OTA update mode:

OTA update mode
~~~~~~~~~~~~~~~

There are three boot modes of the device: OTA update mode, safe mode and
normal operation. Understanding these modes is useful to help troubleshoot
installation and boot problems.

Bootloader mode is entered automatically if the boot image is invalid or if
the watchdog fires when running in another operating mode. OTA update mode can
also be entered manually by holding a physical button on the device for five
seconds until the boot logo re-appears. When running in OTA update mode
pressing the physical button will attempt to launch the application.

.. note::

    To remain in OTA update mode it is important to release the button as
    soon as the boot logo appears otherwise you may accidentally request
    the bootloader restart the application!

When the bootloader starts it will display a boot logo for two seconds and will
then either boot the application or enter OTA update mode. OTA update mode
is easily recognised by the Bluetooth logo in the bottom right hand corner of
the display.

.. image:: res/Bootloader.png
   :alt: Bootloader splash screen overlaid on the simulator watch art
   :width: 179

When the device is in OTA update mode then it will enumerate with a name
ending in ``DFU`` (Device Firmware Update). This device can be used to
update the application image.

.. _Safe mode:

Safe mode
~~~~~~~~~

Safe mode is a special boot mode of the application that does not execute
``main.py`` automatically (and hence the watch does not fully boot).
This ensures the Python REPL is accessible for debugging. Safe mode also
causes the watch to show its boot activity on the screen which can be
useful for fixing hardware problems.

Safe mode is entered if the physical button is held down when the boot
logo disappears and the application first starts. The simplest way to
enter safe mode is to hold down the physical button until ``Init button``
appears on the screen, then release it.

A device running in safe mode will display the message ``Safe mode``
on the display. To exit safe mode, return to OTA update mode by
holding down the physical button for five seconds and from there
a short press of the button will return the device to Normal operation.

Normal operation
~~~~~~~~~~~~~~~~

Underneath the covers normal operation is near identical to safe mode. There
are only two differences:

 * the boot messages will not appear unless a fault is detected (in which
   case ``FAILED`` will appear on the display)
 * it will execute whatever it finds in ``/flash/main.py``

During every boot, wasp-os recreates a default ``/flash/main.py`` whenever it is
missing. Safe mode still allows the Python REPL without executing it.

Most problems with normal mode operation occur either because ``main.py`` is
out-of-date or corrupt, or because too many applications are being started
by default, resulting in the system running out of RAM.

Out of memory problems are best addressed by reducing the number of applications you
have set to automatically load (auto_load in wasp.toml). If you are developing your
own application, it is best that you load the minimal set of applications to have
the maximum possible amount of available RAM and minimum fragmentation. For example,
only autoloading the software app will get you the maximum amount of RAM.

.. note::

   If the system reports FAILED at boot, in either safe mode or normal
   operation, then the best troubleshooting approach is to review
   the `issue tracker <https://github.com/wasp-os/wasp-os/issues>`_.
   Initially look through the open issues and see if your problem is similar,
   if so there may be useful advice in the comments on the ticket. Otherwise
   if you cannot find anything similar then please raise a new issue.

.. _Switched off:

Switched off
~~~~~~~~~~~~

A watch with a dark screen that does not react to the button, and does not
show up over Bluetooth either, has most likely switched itself off because
its battery was nearly empty. It says ``Battery empty`` for a few seconds
before it does, and nothing but the charger wakes it. Put it on the charger
and it restarts, with the clock and the step count as they were.

wasp-os switches off below 3.4 V rather than run on. A sensor that browns
out can get stuck in a state that only draining the battery completely
clears, which left watches dead for days, on the charger or not.

main.py
~~~~~~~

By default main.py includes the following commands and, in normal operation,
these will be executed to boot the watch:

.. literalinclude:: main.py

One of the most powerful troubleshooting techniques (and one that is usually
effective in debugging "black screen" issues) is to switch to safe mode and
run the contents of ``main.py`` by hand using a bluetooth console (typically
either ``wasptool console`` or an Android tool such as Serial Bluetooth
Terminal). Either the watch will start running when started by hand or it will
issue diagnostics via the console which can be captured and shared via the
`issue tracker <https://github.com/wasp-os/wasp-os/issues>`_.

If the watch can be successfully started by hand then it is likely the copy
of ``main.py`` on your watch is broken, missing or out of date. You can explore
the watch's filesystem using the shell module:

.. code-block:: python

   from shell import *
   cd('/flash')
   ls
   cat('main.py')

If your copy of ``main.py`` needs to be updated you can use wasptool
to upload a new version:

.. code-block:: sh

   wasptool push wasp/main.py main.py

.. note::

   If you are not able to run wasptool on your system but have another means
   to access to the python REPL you can also use :py:meth:`shell.upload` to
   manually upload a new version of main.py.
