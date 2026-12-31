# SPDX-License-Identifier: LGPL-3.0-or-later
"""App-lifecycle heap trace library for the heapbench 32-bit target.

Frozen into the target image (``build_target.sh`` TARGET_MODULES) so the
uploaded ``trace_lifecycle.py`` entry point stays tiny: the trace's
measurement code must not consume the heap it measures. An uploaded ~21 KB
script put ~7 KB of its own bytecode on the GC heap -- probe footprint, not
OS behaviour -- enough to fail an uploaded app's second cycle. This module
is imported, not run; ``trace_lifecycle.py`` calls ``main()``.

Run by the 32-bit unix port from the fixture flash root. ``bench.py`` runs one fresh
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
* parent-package attributes (``apps``, ``apps.user``): the import machinery
  sets the module as an attribute of its parent package, and ``register()"
  releases it from both ``sys.modules`` and the parent; the probe reports
  whether any parent attribute remains, so a retained one is a known
  reference rather than a hypothesis
* callback holders: the manager's ``_alarms`` queue (``set_alarm`` actions),
  checked for a bound reference to the app, so a retained callback is a known
  reference rather than a hypothesis
* ``extra_modules`` (optional, per lifecycle.json entry): named dependency
  modules reported as present or absent in ``sys.modules``, so a module an
  app loads for its own use is identified by name rather than inferred from
  the free-heap proxy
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
    ``sys.modules`` and clears that attribute too, so a switched-off app keeps
    neither its instance nor its module. Report what is found either way.
    """
    pkg = sys.modules.get(pkg_name)
    if pkg is None:
        return None
    leaf = mod_name.rpartition('.')[2]
    return getattr(pkg, leaf, None) is not None


class _Control:
    """Exists before it is registered, so any cost it shows is the trace's."""
    NAME = 'Control'

    def foreground(self):
        pass


def _new_instance(system, cls):
    """The launcher app of class ``cls``, which ``register`` just added.

    Found by name: a set of the members seen before would sit on the heap being
    measured. A helper, so its loop variable cannot keep the instance alive.
    """
    for app in system.launcher_ring:
        if type(app).__name__ == cls:
            return app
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


def inspect(system, inst, mod_name, form, phase, extra_modules=()):
    """Record what still references ``inst``/its module after a disable.

    Returns a findings dict, which the caller emits and drops before it
    measures the heap; the ``disable`` checkpoint that follows carries the
    post-release free bytes. Known
    facts (ring, sys.modules, parent attribute, callback holder) are reported
    as found; the free-heap proxy is the measurable signal behind the
    "callbacks or retention keep it alive" hypothesis. Callbacks are inspected
    directly (the manager's ``_alarms`` queue), so a retained callback is a
    known reference, not a hypothesis; the hypothesis only survives for a
    holder this target does not model. ``extra_modules`` names dependency
    modules to report in ``sys.modules`` alongside the app's own.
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
    if extra_modules:
        findings['extra_modules'] = {
            name: name in sys.modules for name in extra_modules}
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


def proxy_text(label, form, before, after, completed, cycles):
    """One-line retention verdict; ``retained`` is signed (before - after)."""
    retained = before - after
    if abs(retained) < 64:
        verdict = 'nothing retained'
    elif retained > 0:
        verdict = 'heap did not return; inspect the references above'
    else:
        verdict = 'more free than before'
    return (
        'retention proxy {} {}: free before enable {} B, after {} of {} '
        'cycles {} B; retained {} B ({})'.format(
            label, form, before, completed, cycles, after, retained, verdict))


def run_cycle(tracer, system, face, entry, form, spec, cycles):
    """Enable/launch/exit/disable ``spec`` ``cycles`` times; inspect each.

    A cycle with a control object comes first, so that whatever the trace itself
    leaves behind is there before ``pre_enable`` is read. ``form='control'``
    measures such an object, which shows what is still charged to an app.
    """
    label = entry['label']
    cls = '_Control' if form == 'control' else spec[spec.rindex('.') + 1:]
    top = spec[spec.index('.') + 1:spec.rindex('.')]
    app = _Control() if form == 'control' else spec
    extra = entry.get('extra_modules') or ()
    _cycle(tracer, system, face, 'warmup', 'control', _Control(), '_Control',
           None, 'first')
    pre_enable = common.free_after_collect()
    completed = 0
    for n in range(1, cycles + 1):
        if not _cycle(tracer, system, face, label, form, app, cls, top,
                      'first' if n == 1 else 'cycle{}'.format(n), extra):
            break
        completed = n
    # Emitted after a failed cycle too, so partial evidence is not lost.
    post = common.free_after_collect()
    tracer.note(
        proxy_text(label, form, pre_enable, post, completed, cycles),
        app=label, form=form, retention_proxy=True,
        free_before=pre_enable, free_after=post, cycles_completed=completed,
    )


def _cycle(tracer, system, face, label, form, app, cls, top, attempt,
           extra_modules=()):
    """One enable/launch/exit/disable; return whether it completed.

    A function of its own, so that its locals are gone when it returns.
    """
    stage = 'lifecycle:{}:{}:'.format(label, attempt)
    exc_name = None
    try:
        system.register(app)
    except Exception as exc:  # noqa: BLE001 - recorded as a failed row
        exc_name = type(exc).__name__
    inst = _new_instance(system, cls)
    if exc_name is not None or inst is None:
        tracer.checkpoint(stage + 'enable', status='failed', app=label,
                          form=form, attempt=attempt,
                          exception=exc_name or 'NotInRing')
        return False
    # The module that actually loaded: register()'s fallback imports an upload
    # by its bare name, not as apps.<name>.
    mod_name = getattr(type(inst), '__module__', None)
    tracer.checkpoint(stage + 'enable', status='ok', app=label, form=form,
                      attempt=attempt, module=mod_name)
    if form == 'uploaded':
        # Proof that the .mpy was loaded rather than a frozen module.
        tracer.checkpoint(stage + 'origin',
                          status='ok' if mod_name == top else 'failed',
                          app=label, form=form, attempt=attempt,
                          class_module=mod_name, expected_top=top,
                          fallback_loaded=(mod_name == top))

    step = 'launch'
    try:
        common.reset_low_water()
        system.switch(inst)
        tracer.checkpoint(stage + step, sample_low=True, status='ok',
                          app=label, form=form, attempt=attempt)
        step = 'exit'
        system.switch(face)
        tracer.checkpoint(stage + step, status='ok', app=label, form=form,
                          attempt=attempt)
    except Exception as exc:  # noqa: BLE001 - recorded as a failed row
        tracer.checkpoint(stage + step, status='failed', app=label, form=form,
                          attempt=attempt, exception=type(exc).__name__)
        if step == 'launch':
            system.switch(face)
        return False

    # disable: remove from the ring exactly as the Software app does
    removed = _remove_from_ring(system, inst)
    # Emitted at once and never bound to a name, so the findings dict is not on
    # the heap the disable checkpoint measures.
    tracer.note(**inspect(system, inst, mod_name, form,
                          '{}:{}'.format(label, attempt), extra_modules))
    # Read free only through the checkpoint: a probe in this frame can still
    # see the instance through a stale VM stack slot left by the calls above.
    inst = None
    tracer.checkpoint(stage + 'disable', status='ok' if removed else 'failed',
                      app=label, form=form, attempt=attempt, removed=removed)
    return True


def face_switch(tracer, system, spec, faces):
    """Change the watch face to ``spec`` and back, as the Faces app does.

    ``faces`` is ``appregistry.faces_list``. The quick ring is no guide: past
    its first entry it holds ordinary apps. The old face is dropped when it is
    replaced, so each row is the difference between the two faces.
    """
    known = ['{}.{}App'.format(module, label) for module, label in faces]
    current = type(system.quick_ring[0]).__name__
    home = [f for f in known if f.endswith('.' + current)]
    if spec not in known or not home or spec == home[0]:
        tracer.checkpoint('lifecycle:face_switch', status='unavailable',
                          reason='{} to {} is not a change of watch face'
                          .format(current, spec))
        return
    home = home[0]
    known = None
    for step, target in (('to', spec), ('back', home)):
        try:
            common.reset_low_water()
            system.register(target, watch_face=True)
            system.switch(system.quick_ring[0])
            tracer.checkpoint('lifecycle:face_switch:' + step, sample_low=True,
                              status='ok', face_switch=step,
                              face=type(system.app).__name__)
        except Exception as exc:  # noqa: BLE001 - record, never crash
            tracer.checkpoint('lifecycle:face_switch:' + step, status='failed',
                              face=target, exception=type(exc).__name__)
            return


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
        entries = None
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
        import appregistry

        face = None  # or the replaced face would stay on the heap
        face_switch(tracer, system,
                    next(e['frozen'] for e in entries
                         if e['label'] == 'terminal'),
                    appregistry.faces_list)
        shared_import_check(tracer, system, system.quick_ring[0], entries)

    sys.stdout.flush()
