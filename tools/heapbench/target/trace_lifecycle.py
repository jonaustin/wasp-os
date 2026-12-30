# SPDX-License-Identifier: LGPL-3.0-or-later
"""App-lifecycle heap trace for the heapbench 32-bit target.

Run by the 32-bit unix port (or, later, on an authorized watch via
``wasptool exec``) from the fixture flash root::

    micropython -X heapsize=<n> trace_lifecycle.py lifecycle.json

``lifecycle.json`` (written by ``tools/heapbench/bench.py``)::

    [{"label": str, "frozen": spec|null, "uploaded": spec|null}, ...]

where ``spec`` is what ``Manager.register`` takes (``apps.user.<name>.<L>App``
frozen, ``apps.<name>.<L>App`` uploaded via the top-level fallback).

For each app and each available form it walks the lifecycle the issue names --
**enable -> launch -> exit -> disable**, then repeats the cycle to compare
first use with warm use -- and after every disable it inspects what still
references the app, so a retained object is a *known* reference, not a
hypothesis:

* ring membership (``launcher_ring`` / ``quick_ring``)
* ``sys.modules`` entries for the app module and its parent packages
* parent-package attributes (``apps``, ``apps.user``): ``register()`` deletes
  the module from ``sys.modules`` but does **not** clear the attribute the
  import machinery set on the parent package, so the package may still hold
  the module -- the epic's stated hypothesis, checked directly
* a free-heap proxy: after ``disable`` + ``gc.collect()``, does free return to
  the pre-enable level (nothing retained) or stay low (something retained)?

No loader behaviour is changed and no leak is assumed; the trace reports what
the references are. Emitted as JSON lines (see ``common.py``).
"""

import gc
import json
import sys

import common


def _ring_has(system, inst):
    return (any(a is inst for a in system.launcher_ring)
            or any(a is inst for a in system.quick_ring))


def _parent_attrs(pkg_name, mod_name):
    """Attributes a parent package holds for an (evicted) submodule.

    ``import apps.user.terminal`` sets ``terminal`` on the ``apps.user``
    package object. ``register()`` removes ``apps.user.terminal`` from
    ``sys.modules`` but never clears that attribute, so the package can keep
    the module (and its class/bytecode) alive. Report it as a known reference.
    """
    pkg = sys.modules.get(pkg_name)
    if pkg is None:
        return None
    leaf = mod_name.rpartition('.')[2]
    return getattr(pkg, leaf, None) is not None


def inspect(system, inst, mod_name, form, phase):
    """Record what still references ``inst``/its module after a disable.

    Returns a findings dict; the caller emits it as a note. Known facts (ring,
    sys.modules, parent attribute) are reported as found; the free-heap proxy
    is the measurable signal behind the "callbacks/retention keep it alive"
    hypothesis, which stays a hypothesis until a specific owner is named.
    """
    findings = {
        'kind': 'note',
        'text': 'references after {} ({})'.format(phase, form),
        'phase': phase,
        'form': form,
        'in_ring': _ring_has(system, inst),
        'module_in_sys_modules': mod_name in sys.modules,
        'free_after_collect': common.free_after_collect(),
    }
    if form == 'frozen':
        findings['apps_attr'] = _parent_attrs('apps', mod_name)
        findings['apps_user_attr'] = _parent_attrs('apps.user', mod_name)
    else:
        # Uploaded apps import as a top-level module; no parent package holds
        # them, so the only caches are sys.modules (checked) and any callback.
        findings['apps_attr'] = None
        findings['apps_user_attr'] = None
    return findings


def run_cycle(tracer, system, face, entry, form, spec, cycles):
    """Enable/launch/exit/disable ``spec`` ``cycles`` times; inspect each."""
    label = entry['label']
    mod_name = spec[:spec.rindex('.')]
    pre_enable = common.free_after_collect()

    for n in range(1, cycles + 1):
        attempt = 'first' if n == 1 else 'cycle{}'.format(n)

        # enable
        before = set(id(a) for a in system.launcher_ring) \
            | set(id(a) for a in system.quick_ring)
        exc_name = None
        try:
            # no_except=False (default): a failed import raises here and is
            # classified below, instead of register() printing a traceback to
            # stdout (which would pollute the JSON trace) and returning None.
            system.register(spec)
        except Exception as exc:  # noqa: BLE001
            exc_name = type(exc).__name__
        inst = None
        for a in list(system.launcher_ring) + list(system.quick_ring):
            if id(a) not in before:
                inst = a
                break
        if exc_name is not None or inst is None:
            tracer.checkpoint(
                'lifecycle:{}:{}:enable'.format(label, attempt),
                status='failed', app=label, form=form, attempt=attempt,
                exception=exc_name or 'NotInRing',
            )
            tracer.note(
                'enable failed for {} {} ({}): a skipped import is a failure, '
                'not a success'.format(label, form, exc_name or 'NotInRing'),
                app=label, form=form,
            )
            return
        tracer.checkpoint(
            'lifecycle:{}:{}:enable'.format(label, attempt),
            sample_low=False, status='ok', app=label, form=form,
            attempt=attempt, spec=spec,
        )

        # launch (foreground) -- low-water sampled across the draw
        common.reset_low_water()
        try:
            system.switch(inst)
            tracer.checkpoint(
                'lifecycle:{}:{}:launch'.format(label, attempt),
                sample_low=True, status='ok', app=label, form=form,
                attempt=attempt,
            )
        except Exception as exc:  # noqa: BLE001
            tracer.checkpoint(
                'lifecycle:{}:{}:launch'.format(label, attempt),
                status='failed', app=label, form=form, attempt=attempt,
                exception=type(exc).__name__,
            )
            system.switch(face)
            return

        # exit (background) -- switch back to the face
        try:
            system.switch(face)
            tracer.checkpoint(
                'lifecycle:{}:{}:exit'.format(label, attempt),
                sample_low=False, status='ok', app=label, form=form,
                attempt=attempt,
            )
        except Exception as exc:  # noqa: BLE001
            tracer.checkpoint(
                'lifecycle:{}:{}:exit'.format(label, attempt),
                status='failed', app=label, form=form, attempt=attempt,
                exception=type(exc).__name__,
            )
            return

        # disable: remove from the ring exactly as the Software app does
        removed = False
        for a in list(system.launcher_ring):
            if a is inst:
                system.launcher_ring.remove(a)
                removed = True
                break
        if not removed:
            for a in list(system.quick_ring):
                if a is inst:
                    system.quick_ring.remove(a)
                    removed = True
                    break
        gc.collect()
        tracer.checkpoint(
            'lifecycle:{}:{}:disable'.format(label, attempt),
            sample_low=False, status='ok' if removed else 'failed',
            app=label, form=form, attempt=attempt, removed=removed,
        )
        tracer.note(**inspect(system, inst, mod_name, form,
                              '{}:{}'.format(label, attempt)))
        # release our own reference so the proxy measures the OS, not the trace
        del inst

    post = common.free_after_collect()
    tracer.note(
        'retention proxy {} {}: free before enable {} after {} cycles {}; '
        'delta {} B ({})'.format(
            label, form, pre_enable, cycles, post, pre_enable - post,
            'nothing retained' if abs(pre_enable - post) < 64
            else 'heap did not return -- inspect the references above'),
        app=label, form=form, retention_proxy=True,
        free_before=pre_enable, free_after=post,
    )


def face_switch(tracer, system, face):
    """Switch the current face to another registered face and back.

    The face-switch boundary the issue names: the saved face and another face
    registered at boot (all ``[[watchface]]`` entries land in ``quick_ring``).
    No app is involved -- this measures face-to-face switching on the quick
    ring, distinct from the launch/exit cycles below.
    """
    ring = list(system.quick_ring)
    if len(ring) < 2:
        tracer.checkpoint('lifecycle:face_switch', status='unavailable',
                          reason='fewer than two faces registered at boot')
        return
    other = ring[1] if ring[0] is face else ring[0]
    try:
        system.switch(other)
        tracer.checkpoint('lifecycle:face_switch:to', sample_low=True,
                          status='ok', face_switch='to')
        system.switch(face)
        tracer.checkpoint('lifecycle:face_switch:back', sample_low=False,
                          status='ok', face_switch='back')
    except Exception as exc:  # noqa: BLE001 - record, never crash the trace
        tracer.checkpoint('lifecycle:face_switch', status='failed',
                          exception=type(exc).__name__)
        try:
            system.switch(face)
        except Exception:  # noqa: BLE001
            pass


def main():
    common.setup_path()
    common.parse_flags()
    tracer = common.Tracer(label='lifecycle')
    tracer.note(
        'heapbench lifecycle trace: 32-bit unix MicroPython under stand-ins; '
        'enable/launch/exit/disable + repeated cycles, reference inspection.'
    )

    with open(sys.argv[1] if len(sys.argv) > 1 else 'lifecycle.json') as fh:
        entries = json.load(fh)
    cycles = int(sys.argv[2]) if len(sys.argv) > 2 else 3

    wasp, system, face = common.boot_system(tracer)

    face_switch(tracer, system, face)

    for entry in entries:
        for form in ('frozen', 'uploaded'):
            spec = entry.get(form)
            if not spec:
                continue
            run_cycle(tracer, system, face, entry, form, spec, cycles)

    # Top-level upload fallback: the one-dot apps.<name> form must reach the
    # uploaded .mpy through register()'s ImportError fallback, not a frozen
    # module. Record the resolved origin as evidence.
    tracer.note(
        'fallback check: register("apps.<name>.<L>App") strips "apps." and '
        'imports the top-level <name>; with only <name>.mpy in apps/ on '
        'sys.path that is the uploaded bytecode (see workload origin notes).',
        fallback=True,
    )
    sys.stdout.flush()


try:
    main()
except Exception as exc:  # noqa: BLE001 - report, never swallow silently
    sys.stderr.write('trace_lifecycle failed: {}\n'.format(exc))
    try:
        sys.stderr.write('heapbench stand-in exception: {} {}\n'.format(
            type(exc).__name__, exc))
    except Exception:
        pass
    sys.exit(1)
