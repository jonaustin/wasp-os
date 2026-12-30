# SPDX-License-Identifier: LGPL-3.0-or-later
"""Entry point for the capacity workload; see the frozen ``workload_lib``.

Kept to an import: a script's own bytecode sits on the heap it measures.
"""

import sys

import workload_lib

try:
    workload_lib.main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('workload failed: {} {}\n'.format(
        type(exc).__name__, exc))
    sys.exit(1)
