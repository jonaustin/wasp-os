# SPDX-License-Identifier: LGPL-3.0-or-later
"""Boot-stage heap trace for the heapbench 32-bit target.

Run by the 32-bit unix port (or, later, on an authorized watch via
``wasptool exec``) from the fixture flash root::

    micropython -X heapsize=<n> trace_boot.py

Emits one JSON record per line on stdout (see ``common.py``). The boundaries
mirror a real boot, in order:

    interpreter -> drivers -> graphics/fonts -> manager -> registered
    defaults -> restored settings -> first face draw

``drivers`` and the hardware part of ``graphics``/``fonts`` cannot be measured
under the stand-ins (the real drivers are frozen but never imported; the
stand-in display has no controller), so they are emitted as ``unavailable`` or
clearly-labelled ``simulated`` records -- never invented.

The script is also the documented path to an equivalent trace on hardware: the
same records come out, with ``drivers``/``graphics`` measured instead of
unavailable, once a physical watch is authorized.
"""

import sys


def main():
    import common

    common.setup_path()
    common.parse_flags()
    tracer = common.Tracer(label='boot')
    tracer.note(
        'heapbench boot trace: 32-bit unix MicroPython under stand-ins; '
        'hardware driver/graphics stages are unavailable or simulated, not '
        'measured.'
    )

    # interpreter -> drivers (unavailable) -> graphics/fonts (simulated) ->
    # manager -> registered defaults -> restored settings -> first face draw.
    # The same helper the lifecycle and capacity traces use, so the boot
    # baseline is measured identically everywhere. Hardware-only stages are
    # emitted as unavailable/simulated records, never invented.
    common.boot_system(tracer, with_drivers_stage=True)
    sys.stdout.flush()


try:
    main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('trace_boot failed: {}\n'.format(exc))
    try:
        sys.stderr.write('heapbench stand-in exception: {} {}\n'.format(
            type(exc).__name__, exc))
    except Exception:
        pass
    sys.exit(1)
