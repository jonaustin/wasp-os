# SPDX-License-Identifier: LGPL-3.0-or-later
"""App-lifecycle heap trace library for the heapbench 32-bit target.

Frozen into the target image (``build_target.sh`` TARGET_MODULES) so the
uploaded ``trace_lifecycle.py`` entry point stays tiny: the trace's
measurement code must not consume the heap it measures. An uploaded ~21 KB
script put ~7 KB of its own bytecode on the GC heap -- probe footprint, not
OS behaviour -- enough to fail an uploaded app's second cycle. This module
is imported, not run; ``trace_lifecycle.py`` calls ``main()``.

Run by the 32-bit unix port (or, later, on an authorized watch via
``wasptool exec``) from the fixture flash root. ``bench.py`` runs one fresh
process per app/form so an uploaded app's first use and repeated cycles are
measured on a clean heap, plus one overview process::

    micropython -X heapsize=<n> trace_lifecycle.py lifecycle.json 3 \
        --case terminal frozen
    micropython -X heapsize=<n> trace_lifecycle.py lifecycle.json 3 --overview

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
* callback holders: the manager's ``_alarms`` queue (``set_alarm`` actions),
  checked for a bound reference to the app, so a retained callback is a known
  reference rather than a hypothesis
* a free-heap proxy: after ``disable`` + ``gc.collect()``, does free return to
  the pre-enable level (nothing retained) or stay low (something retained)?

The overview run also checks a **shared import** (two apps importing
``fonts``; disabling one must not break the other) and records, per uploaded
case, the class ``__module__`` proving the top-level upload fallback loaded
the ``apps/<name>.mpy`` rather than a frozen module.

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


def _new_instance(system, before):
    """The ring member ``register`` added (the one not in ``before``).

    A helper rather than an inline loop: its loop variable is local to the
    call, so it cannot outlive the call and keep the instance -- and, for an
    uploaded ``.mpy``, its bytecode -- alive across cycles. A lingering
    reference would fail the next cycle's re-import with ``MemoryError``, a
    trace artifact rather than OS behaviour.
    """
    for candidate in list(system.launcher_ring) + list(system.quick_ring):
        if id(candidate) not in before:
            return candidate
    return None


def _remove_from_ring(system, inst):
    """Remove ``inst`` from either ring, as the Software app's disable does.

    Index-based so no loop variable retains ``inst``; the caller drops its own
    reference afterwards, leaving only OS references (if any) to the instance.
    """
    for ring in (system.launcher_ring, system.quick_ring):
        for idx in range(len(ring)):
            if ring[idx] is inst:
                ring.pop(idx)
                return True
    return False


def inspect(system, inst, mod_name, form, phase):
    """Record what still references ``inst``/its module after a disable.

    Returns a findings dict; the caller emits it as a note and measures
    ``free_after_collect`` after dropping its own reference, so the free-heap
    proxy reflects OS retention rather than the trace's bookkeeping. Known
    facts (ring, sys.modules, parent attribute, callback holder) are reported
    as found; the free-heap proxy is the measurable signal behind the
    "callbacks or retention keep it alive" hypothesis. Callbacks are inspected
    directly (the manager's ``_alarms`` queue), so a retained callback is a
    known reference, not a hypothesis; the hypothesis only survives for a
    holder this target does not model.
    """
    findings = {
        'kind': 'note',
        'text': 'references after {} ({})'.format(phase, form),
        'phase': phase,
        'form': form,
        'module': mod_name,
        'in_ring': _ring_has(system, inst),
        'module_in_sys_modules': mod_name in sys.modules,
    }
    # Callback holder the manager's tick processes: _alarms holds (time,
    # action) pairs queued by set_alarm. An action bound to this app keeps it
    # alive after disable -- a known reference, counted here. The stand-in
    # watch exposes no app callback slots (no-op display/sensor stubs), so
    # _alarms is the only callback holder this target models; a real watch adds
    # its own, which a target trace inspects the same way.
    alarms = getattr(system, '_alarms', None) or []
    alarms_ref = 0
    for pair in alarms:
        try:
            action = pair[1]
        except (IndexError, TypeError):
            continue
        if getattr(action, '__self__', None) is inst:
            alarms_ref += 1
    findings['alarms_total'] = len(alarms)
    findings['alarms_referencing_inst'] = alarms_ref
    if form == 'frozen':
        findings['apps_attr'] = _parent_attrs('apps', mod_name)
        findings['apps_user_attr'] = _parent_attrs('apps.user', mod_name)
    else:
        # Uploaded apps import as a top-level module; no parent package holds
        # them, so the only caches are sys.modules (checked) and _alarms above.
        findings['apps_attr'] = None
        findings['apps_user_attr'] = None
    return findings


def run_cycle(tracer, system, face, entry, form, spec, cycles):
    """Enable/launch/exit/disable ``spec`` ``cycles`` times; inspect each.

    The trace holds no reference to the instance between cycles: it finds the
    new ring member through a helper, removes it through an index-based
    helper, and drops its local reference (plus a ``gc.collect()``) before
    measuring free heap or starting the next cycle. For an uploaded app this
    matters: a lingering reference would retain the previous cycle's ``.mpy``
    bytecode and fail the next cycle's re-import with ``MemoryError`` -- a
    trace artifact, not OS behaviour. The loop breaks (rather than returns) on
    a failed cycle and the retention proxy is emitted afterwards, so partial
    evidence is not lost.
    """
    label = entry['label']
    pre_enable = common.free_after_collect()
    completed = 0
    inst = None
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
        inst = _new_instance(system, before)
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
            break
        # Module name for the sys.modules / parent-attribute check. For an
        # uploaded spec, register()'s top-level fallback imports the bare name
        # (the uploaded apps/<name>.mpy), not apps.<name>, so derive it from
        # the class that actually loaded rather than from the spec string.
        mod_name = getattr(type(inst), '__module__', None) \
            or spec[:spec.rindex('.')]
        tracer.checkpoint(
            'lifecycle:{}:{}:enable'.format(label, attempt),
            sample_low=False, status='ok', app=label, form=form,
            attempt=attempt, spec=spec, module=mod_name,
        )

        # Top-level upload fallback proof: for the uploaded form the class's
        # __module__ must be the bare top-level name register()'s ImportError
        # fallback imported (the uploaded apps/<name>.mpy), never apps.user.*
        # (frozen). A module-name check recorded as a row -- the evidence the
        # static fallback note used to stand in for.
        if form == 'uploaded':
            parts = spec.split('.')
            top = parts[1] if len(parts) >= 3 else spec
            actual = getattr(type(inst), '__module__', None)
            tracer.checkpoint(
                'lifecycle:{}:{}:origin'.format(label, attempt),
                sample_low=False, status='ok' if actual == top else 'failed',
                app=label, form=form, attempt=attempt,
                class_module=actual, expected_top=top,
                fallback_loaded=(actual == top),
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
            break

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
            break

        # disable: remove from the ring exactly as the Software app does
        removed = _remove_from_ring(system, inst)
        findings = inspect(system, inst, mod_name, form,
                           '{}:{}'.format(label, attempt))
        # Drop every trace reference to the instance, then read the post-
        # release heap from the disable checkpoint itself. The checkpoint's
        # call frame overwrites the stale VM stack slot that ``inspect``'s
        # ``inst`` parameter left behind, so the checkpoint sees the heap once
        # the trace's last reference is truly gone; a probe taken here instead
        # would still see the instance pinned by that stale slot and under-
        # report free heap (the earlier baseline showed free_after_collect
        # ~1.2 KB below the disable row's own free for the same cycle).
        inst = None
        gc.collect()
        rec = tracer.checkpoint(
            'lifecycle:{}:{}:disable'.format(label, attempt),
            sample_low=False, status='ok' if removed else 'failed',
            app=label, form=form, attempt=attempt, removed=removed,
        )
        findings['free_after_collect'] = rec['free']
        tracer.note(**findings)
        completed = n

    # Retention proxy: emitted after the last cycle and after a failed cycle
    # (the loop breaks instead of returning), so partial evidence is not lost.
    # A failed cycle may still hold the instance, so drop it before measuring.
    inst = None
    post = common.free_after_collect()
    # ``retained`` is the signed heap that did not come back (pre-enable free
    # minus post-cycle free); ``verdict`` names it. Eight arguments for eight
    # placeholders: the earlier version passed eight values into seven slots,
    # so the verdict was dropped and the free-after figure printed where the
    # retained delta belonged, misreporting retained bytes in the evidence.
    retained = pre_enable - post
    verdict = ('nothing retained' if abs(retained) < 64
               else 'heap did not return; inspect the references above')
    tracer.note(
        'retention proxy {} {}: free before enable {} after {} of {} cycles; '
        'retained {} B ({}); free after {} B'.format(
            label, form, pre_enable, completed, cycles,
            retained, verdict, post,
        ),
        app=label, form=form, retention_proxy=True,
        free_before=pre_enable, free_after=post, cycles_completed=completed,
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


def shared_import_check(tracer, system, face, entries):
    """Disabling one of two apps that share a module must not break the other.

    The lifecycle fixture's terminal face and stopwatch app both import the
    frozen ``fonts`` module. Enable both, confirm ``fonts`` is loaded, disable
    the first, then confirm ``fonts`` is still present and the second still
    launches. A shared import that was double-loaded or wrongly evicted when
    one of its users was disabled would fail this. This is the issue's "test
    shared imports"; the result is a checkpoint row, not a hypothesis.
    """
    shared = 'fonts'
    a = next((e for e in entries if e['label'] == 'terminal'), None)
    b = next((e for e in entries if e['label'] == 'stopwatch'), None)
    if not (a and b and a.get('frozen') and b.get('frozen')):
        tracer.checkpoint('lifecycle:shared_import', status='unavailable',
                          reason='need terminal+stopwatch frozen entries')
        return

    def enable(spec, tag):
        before = set(id(x) for x in system.launcher_ring) \
            | set(id(x) for x in system.quick_ring)
        try:
            system.register(spec)
        except Exception as exc:  # noqa: BLE001 - classify, never swallow
            tracer.checkpoint('lifecycle:shared:%s:enable' % tag,
                              status='failed',
                              exception=type(exc).__name__)
            return None
        for x in list(system.launcher_ring) + list(system.quick_ring):
            if id(x) not in before:
                return x
        tracer.checkpoint('lifecycle:shared:%s:enable' % tag,
                          status='failed', exception='NotInRing')
        return None

    inst_a = enable(a['frozen'], 'terminal')
    inst_b = enable(b['frozen'], 'stopwatch')
    if inst_a is None or inst_b is None:
        return
    shared_loaded = shared in sys.modules

    # Both must launch while both are enabled.
    both_launch = True
    for inst in (inst_a, inst_b):
        try:
            system.switch(inst)
            system.switch(face)
        except Exception:  # noqa: BLE001
            both_launch = False

    # Disable the first; the shared module must survive for the second.
    try:
        system.launcher_ring.remove(inst_a)
    except ValueError:
        pass
    gc.collect()
    shared_survives = shared in sys.modules

    # The second app must still launch on the shared module.
    second_launches = True
    try:
        system.switch(inst_b)
        system.switch(face)
    except Exception:  # noqa: BLE001
        second_launches = False
    try:
        system.launcher_ring.remove(inst_b)
    except ValueError:
        pass
    gc.collect()

    ok = shared_loaded and both_launch and shared_survives and second_launches
    tracer.checkpoint(
        'lifecycle:shared_import', status='ok' if ok else 'failed',
        shared_module=shared, shared_loaded=shared_loaded,
        both_launch=both_launch, shared_survives_disable=shared_survives,
        second_launches_after=second_launches)
    tracer.note(
        'shared import {}: {} loaded={} both_launch={} survives_disable={} '
        'second_launches={}'.format(
            'verified' if ok else 'FAILED', shared, shared_loaded,
            both_launch, shared_survives, second_launches))


def main():
    common.setup_path()
    common.parse_flags()
    # The largest-free-run probe is off for this trace on purpose. Its binary
    # search allocates and frees blocks that MicroPython's GC does not
    # coalesce, fragmenting the heap between cycles; an uploaded app's next-
    # cycle re-import then fails with MemoryError -- a measurement artifact
    # that would hide the very repeated cycles this trace exists to measure.
    # Fragmentation is the boot trace's and the capacity workload's subject;
    # the lifecycle rows report n/a Largest B instead.
    common.PROBE_LARGEST = False
    tracer = common.Tracer(label='lifecycle')
    tracer.note(
        'heapbench lifecycle trace: 32-bit unix MicroPython under stand-ins; '
        'enable/launch/exit/disable + repeated cycles, reference inspection.'
    )

    path = sys.argv[1] if len(sys.argv) > 1 else 'lifecycle.json'
    with open(path) as fh:
        entries = json.load(fh)
    cycles = int(sys.argv[2]) if len(sys.argv) > 2 else 3

    # Mode: --case <label> <form> runs one app/form in this fresh process;
    # --overview runs face-switch and the shared-import check. A fresh process
    # per case keeps an uploaded app's first use and repeated cycles on a clean
    # heap -- the old all-in-one run exhausted the heap and failed the later
    # enables with MemoryError, so the first-use vs repeated-cycle comparison
    # was never obtained (the issue: "use separate runs where necessary").
    rest = sys.argv[3:]
    mode, case_label, case_form = 'overview', None, None
    i = 0
    while i < len(rest):
        if rest[i] == '--case' and i + 2 < len(rest):
            mode, case_label, case_form = 'case', rest[i + 1], rest[i + 2]
            i += 3
        elif rest[i] == '--overview':
            mode = 'overview'
            i += 1
        else:
            i += 1

    wasp, system, face = common.boot_system(tracer)

    if mode == 'case':
        entry = next((e for e in entries if e['label'] == case_label), None)
        if entry is None:
            tracer.checkpoint('lifecycle:case', status='unavailable',
                              reason='no lifecycle entry for %s' % case_label)
        else:
            spec = entry.get(case_form)
            if not spec:
                tracer.checkpoint(
                    'lifecycle:{}:{}'.format(case_label, case_form),
                    status='unavailable',
                    reason='no %s form for %s' % (case_form, case_label))
            else:
                run_cycle(tracer, system, face, entry, case_form, spec,
                          cycles)
    else:
        face_switch(tracer, system, face)
        shared_import_check(tracer, system, face, entries)

    sys.stdout.flush()
