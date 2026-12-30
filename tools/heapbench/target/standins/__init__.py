# SPDX-License-Identifier: LGPL-3.0-or-later
"""Hardware stand-ins for the heapbench 32-bit target.

Frozen as the ``standins`` package. The trace scripts inject ``standins.watch``
and ``standins.machine`` into ``sys.modules`` as ``watch``/``machine`` before
importing ``wasp``, so the OS and apps run against these no-op drivers instead
of real hardware. See ``watch.py`` and ``machine.py``.
"""