# SPDX-License-Identifier: LGPL-3.0-or-later
"""Software app heap trace entry point for the heapbench 32-bit target.

Opens, pages through and leaves the Software app three times. The logic lives
in the frozen ``software_lib`` module, to keep it off the heap it measures.
Not part of ``bench.py``: copy it to the fixture flash root and run it with
the 32-bit unix port, giving the number of built-in apps to list. With an entry
number as well it ticks that app instead, to see if there is room to load it::

    micropython -X heapsize=<n> trace_software.py [24 [<entry>]]
"""

import sys

import software_lib

try:
    software_lib.main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('trace_software failed: {} {}\n'.format(
        type(exc).__name__, exc))
    sys.exit(1)
