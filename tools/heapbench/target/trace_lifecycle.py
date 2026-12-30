# SPDX-License-Identifier: LGPL-3.0-or-later
"""App-lifecycle heap trace entry point for the heapbench 32-bit target.

The trace logic lives in the frozen ``lifecycle_lib`` module (full description
there).  Keeping the logic frozen and this file a thin import keeps the trace's
own bytecode off the GC heap: an uploaded ~21 KB script put ~7 KB of its own
bytecode on the heap it measures, enough to fail an uploaded app's second
cycle -- probe footprint, not OS behaviour.

Run by the 32-bit unix port (or, later, on an authorized watch via
``wasptool exec``) from the fixture flash root::

    micropython -X heapsize=<n> trace_lifecycle.py lifecycle.json 3 \
        --case terminal frozen
    micropython -X heapsize=<n> trace_lifecycle.py lifecycle.json 3 --overview
"""

import sys

import lifecycle_lib

try:
    lifecycle_lib.main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('trace_lifecycle failed: {}\n'.format(exc))
    try:
        sys.stderr.write('heapbench stand-in exception: {} {}\n'.format(
            type(exc).__name__, exc))
    except Exception:
        pass
    sys.exit(1)
