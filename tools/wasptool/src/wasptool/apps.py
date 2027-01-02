# SPDX-License-Identifier: LGPL-3.0-or-later
"""The "wasptool app" commands: apps and watch faces on the watch.

The host side compiles and finds files; everything the watch does runs
as small snippets through the raw REPL, compiled in the watch's RAM.
The apps/ directory is read one entry at a time: a one-line os.listdir
has raised MemoryError on a watch.
"""

import ast
import importlib.util
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path

from wasptool import watch


class AppsError(Exception):
    """The command cannot be done as asked."""


def class_name(stem):
    """The class a file named <stem>.py must define, as the firmware does
    (game_of_life -> GameOfLifeApp)."""
    return ''.join(w[:1].upper() + w[1:] for w in stem.split('_')) + 'App'


def _check_name(name):
    if not re.fullmatch(r'[A-Za-z0-9_]+', name):
        raise AppsError(f'{name!r} is not a name: use letters, digits and _')


# The mpy-cross to compile with: an explicit option, then the one built
# in this repository, then the PATH.
REPO_ROOT = Path(__file__).resolve().parents[4]

MPY_CROSS_HELP = (
    'no mpy-cross found: build the one for this repository with '
    '"make -C micropython/mpy-cross", or put an mpy-cross that matches '
    'the watch on your PATH')


def find_mpy_cross(option=None):
    """The mpy-cross to compile with, or None if there is none."""
    if option:
        path = Path(option)
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise AppsError(f'mpy-cross: {option} is not an executable file')
    candidate = REPO_ROOT / 'micropython' / 'mpy-cross' / 'build' / 'mpy-cross'
    if candidate.is_file():
        return str(candidate)
    return shutil.which('mpy-cross')


def _version_tuple(text):
    parts = re.findall(r'\d+', text or '')
    if len(parts) < 2:
        return None
    return tuple(int(p) for p in parts[:3])


def check_version(mpy_version, watch_release):
    """Refuse to send what a mismatched mpy-cross built: the watch would
    not be able to load it."""
    host, watch_v = _version_tuple(mpy_version), _version_tuple(watch_release)
    if host and watch_v and host[:2] != watch_v[:2]:
        raise AppsError(
            f'the file was built with mpy-cross {mpy_version.strip()} but '
            f'the watch runs MicroPython {watch_release.strip()}: .mpy files '
            'must be built by an mpy-cross that matches the watch. Build '
            'the micropython submodule the watch runs, and try again')


def mpy_cross_version(mpy_cross):
    """What mpy_cross reports as its version, for check_version()."""
    proc = subprocess.run([mpy_cross, '--version'],
                          capture_output=True, text=True)
    return (proc.stdout or '') + (proc.stderr or '')


def compile_py(src, mpy_cross):
    """Compile src (.py) with mpy_cross, and return the bytes."""
    with tempfile.NamedTemporaryFile(suffix='.mpy', delete=False) as tmp:
        out = tmp.name
    try:
        proc = subprocess.run(
            [mpy_cross, '-march=armv7m', '-o', out, str(src)],
            capture_output=True, text=True)
        if proc.returncode:
            raise AppsError(f'mpy-cross failed on {src}: '
                            f'{(proc.stderr or proc.stdout).strip()}')
        with open(out, 'rb') as f:
            return f.read()
    finally:
        os.unlink(out)


def read_and_compile(path, option=None, source=False):
    """(name, bytes to upload, the mpy-cross version if it compiled).

    A .py is compiled with mpy-cross; a .mpy goes as it is, with no
    version to check (its load failure path hints at a mismatch).
    """
    path = Path(path)
    name = path.stem
    _check_name(name)
    if source:
        if path.suffix != '.py':
            raise AppsError('--source needs a .py file')
        return name, path.read_bytes(), None
    if path.suffix == '.py':
        mpy_cross = find_mpy_cross(option)
        if mpy_cross is None:
            raise AppsError(MPY_CROSS_HELP)
        return name, compile_py(path, mpy_cross), mpy_cross_version(mpy_cross)
    if path.suffix == '.mpy':
        with open(path, 'rb') as f:
            return name, f.read(), None
    raise AppsError(f'{path}: not a .py or .mpy file')


def type_of(path, face, app):
    """Whether a file to push is a watch face or an app.

    Files in watch_faces/ are watch faces; --face and --app override.
    """
    if face:
        return True
    if app:
        return False
    return Path(path).parent.name == 'watch_faces'


# The snippets, kept small: the watch compiles what it is sent in RAM.

SOFTWARE_LIST = (
    'import appregistry\n'
    'print(repr(appregistry.software_list))\n'
)

FACES_LIST = (
    'import appregistry\n'
    'print(repr(appregistry.faces_list))\n'
)

STATE = (
    'import wasp\n'
    '_s = wasp.system\n'
    # An app that is not loaded is in the ring as an entry naming its
    # class in CLASS, not as an instance of it
    'print(repr([[(getattr(a,"CLASS",None) or type(a).__name__)\n'
    '             for a in _s.launcher_ring],\n'
    '           type(_s.quick_ring[0]).__name__,\n'
    "           _s._settings.get('face'),\n"
    "           _s._settings.get('apps'),\n"
    "           _s._settings.get('wasptool_faces')]))\n"
)

RELEASE = 'import os\nprint(os.uname().release)\n'

RAM = 'import gc\ngc.collect()\nprint(gc.mem_free())\n'

# What the watch uses after a switch and a restart: the saved face and how
# much RAM the deleted uploads have given back.
SWITCH_STATE = (
    'import wasp\nimport gc\ngc.collect()\n'
    "print(repr([wasp.system._settings.get('face'), gc.mem_free()]))\n"
)

DIR_SETUP = (
    'import os\n'
    '_up = []\n'
    'try:\n'
    "    _d = os.ilistdir('apps')\n"
    'except AttributeError:\n'
    "    try:\n"
    "        _ls = os.listdir('apps')\n"
    '    except OSError:\n'
    "        _ls = []\n"
    "    _d = iter([(n,) for n in _ls])\n"
    'except OSError:\n'
    "    _d = iter(())\n"
)

DIR_NEXT = (
    'try:\n'
    '    _n = next(_d)[0]\n'
    '    if type(_n) is bytes:\n'
    '        _n = _n.decode()\n'
    '    if _n.endswith(".py"):\n'
    '        _up.append(_n[:-3])\n'
    '    elif _n.endswith(".mpy"):\n'
    '        _up.append(_n[:-4])\n'
    '    del _n\n'
    'except StopIteration:\n'
    '    print(repr(sorted(set(_up))))\n'
    '    del _d, _up\n'
)


async def _uploaded(repl):
    """The names uploaded to apps/, one directory entry per exec."""
    await repl.exec(DIR_SETUP)
    while True:
        out = (await repl.exec(DIR_NEXT)).strip()
        if out.startswith('['):
            return set(ast.literal_eval(out))


class Catalog:
    """What the watch says about its apps and faces, for list/on/off/rm."""

    def __init__(self, software, faces, uploaded, ring, face_class,
                 face_path, apps_setting, wasptool_faces):
        self.software = {m[m.rindex('.') + 1:]: m for m, _ in software}
        self.faces_list = list(faces)
        self.faces = {m[m.rindex('.') + 1:]: (m, l) for m, l in faces}
        self.built_classes = {l.replace(' ', '') + 'App': m
                              for m, l in software}
        self.uploaded = set(uploaded)
        self.ring = set(ring)
        self.face_class = face_class
        self.face_path = face_path
        self.apps_setting = apps_setting
        self.wasptool_faces = set(wasptool_faces or [])

    @property
    def face_setting_stem(self):
        """The file stem of the face the settings name, or None."""
        if self.face_path:
            module = self.face_path[:self.face_path.rindex('.')]
            return module[module.rindex('.') + 1:]
        return None

    def is_face(self, name):
        """Whether an uploaded name is a watch face, not an app.

        The firmware records nothing about uploads; wasptool keeps the
        names pushed as faces in the wasptool_faces setting, and the
        current face setting names one too.
        """
        return (name in self.faces
                or (name in self.uploaded
                    and (name in self.wasptool_faces
                         or class_name(name) == self.face_class
                         or name == self.face_setting_stem)))

    def builtin_module(self, name):
        """The module the firmware now running has for a name.

        Not path(): an upload of the same name is loaded in its place, which
        is what moving to the built-in copy is meant to get away from.
        """
        if name in self.software:
            return self.software[name]
        if name in self.faces:
            return self.faces[name][0]
        raise AppsError(f'{name} is not built in')

    def path(self, name, builtin=False):
        """The module to register a name from: the upload, if there is one,
        or the built-in copy when builtin is set."""
        if builtin:
            return self.builtin_module(name)
        if name in self.uploaded:
            return f'apps.{name}'
        if name in self.software:
            return self.software[name]
        return self.faces[name][0]

    def entries(self, drop=None):
        """The apps setting to save: what is on, minus drop (a class name).

        The setting is absent until it is first saved; then it starts
        from what the launcher ring holds, so the first save keeps the
        other enabled apps, as the Software app's own save does.
        """
        if self.apps_setting is not None:
            entries = list(self.apps_setting)
        else:
            entries = []
            for cls in sorted(self.ring):
                if cls in self.built_classes:
                    entries.append(f'{self.built_classes[cls]}.{cls}')
                    continue
                name = next((n for n in self.uploaded
                             if class_name(n) == cls), None)
                if name is not None:
                    entries.append(f'apps.{name}.{cls}')
        if drop:
            entries = [e for e in entries if not e.endswith('.' + drop)]
        return entries

    def rows(self):
        """One (name, type, source, state) row per app and face, sorted."""
        out = []
        names = sorted(set(self.software) | set(self.faces) | self.uploaded)
        for name in names:
            face = self.is_face(name)
            builtin = name in self.software or name in self.faces
            uploaded = name in self.uploaded
            source = ('both' if builtin and uploaded
                      else 'uploaded' if uploaded else 'built in')
            if face:
                kind = 'face'
                state = ('on' if class_name(name) == self.face_class
                         else 'off')
            else:
                kind = 'app'
                state = 'on' if class_name(name) in self.ring else 'off'
            out.append((name, kind, source, state))
        return out


def format_list(rows, ram):
    """The app list, at most 80 columns wide."""
    nw = max(16, max((len(r[0]) for r in rows), default=4))
    tw = max(7, max((len(r[1]) for r in rows), default=4))
    sw = max(12, max((len(r[2]) for r in rows), default=6))
    lines = [f'{"NAME":<{nw}}{"TYPE":<{tw}}{"SOURCE":<{sw}}STATE']
    for name, kind, source, state in rows:
        lines.append(f'{name:<{nw}}{kind:<{tw}}{source:<{sw}}{state}')
    lines.append('')
    lines.append(f'RAM free: {ram / 1024:.1f} KB')
    return '\n'.join(lines)


def resolve(cat, name):
    """(is_face, is_uploaded) for a name, or an error listing the names."""
    _check_name(name)
    known = set(cat.software) | set(cat.faces) | cat.uploaded
    if name not in known:
        raise AppsError(f'There is no app or watch face {name!r}: choose '
                        'from ' + ', '.join(sorted(known)))
    return cat.is_face(name), name in cat.uploaded


async def catalog(repl):
    """Everything the watch says about its apps and faces."""
    software = ast.literal_eval(await repl.exec(SOFTWARE_LIST))
    faces = ast.literal_eval(await repl.exec(FACES_LIST))
    uploaded = await _uploaded(repl)
    ring, face_class, face_path, apps_setting, wasptool_faces = \
        ast.literal_eval(await repl.exec(STATE))
    return Catalog(software, faces, uploaded, ring, face_class,
                   face_path, apps_setting, wasptool_faces)


async def app_list(repl):
    """(rows, free RAM in bytes)."""
    cat = await catalog(repl)
    ram = int(ast.literal_eval(await repl.exec(RAM)))
    return cat.rows(), ram


def _verdict(out):
    """(did it work, what the watch said) from a snippet's output.

    The verdict is the last line: register() prints the failure first.
    """
    lines = out.strip().splitlines()
    return bool(lines) and lines[-1].strip() == 'True', '\n'.join(lines[:-1])


def _load_failed(name, report, is_face):
    why = report.strip()
    why = why.splitlines()[-1] if why else ''
    if is_face:
        kept = 'the watch keeps the face it had and the uploaded file'
    else:
        kept = 'it is left off and not saved; any uploaded file is kept'
    return (f'{name} did not load: {kept}. It may need more memory than is '
            'free, or it was built for a different MicroPython version'
            + (f'. The watch said: {why}' if why else ''))


def _drop_snippet(cls):
    """Drop a loaded class from the launcher ring and let go of it.

    The raw REPL keeps its namespace between commands: a loop variable
    still holding the dropped instance would keep it, and its code, in
    RAM when the old copy has to go.
    """
    return (
        'import wasp\n'
        '_r = wasp.system.launcher_ring\n'
        f'_a = [x for x in _r if (getattr(x,"CLASS",None) or '
        f'type(x).__name__) == "{cls}"]\n'
        'while _a:\n'
        '    _r.remove(_a.pop())\n'
        'del _a, _r\n'
    )


async def enable_app(repl, cat, name, builtin=False):
    """Register an app and keep it on, replacing any loaded copy.

    Raises AppsError, leaving the app off and unsaved, if it does not
    load: the uploaded file stays for a second try.
    """
    cls = class_name(name)
    path = f'{cat.path(name, builtin)}.{cls}'
    entries = cat.entries(drop=cls)
    was_on = cls in cat.ring or any(
        e.endswith('.' + cls) for e in cat.apps_setting or ())
    out = await repl.exec(
        _drop_snippet(cls)
        + '_n = len(wasp.system.launcher_ring)\n'
        + f'wasp.system.register("{path}", no_except=True)\n'
        + 'print(len(wasp.system.launcher_ring) > _n)\n')
    ok, report = _verdict(out)
    if not ok:
        if was_on:
            # The old copy was running or saved: keep it off for good
            await repl.exec(f'import wasp\n'
                            f'wasp.system.save_settings(apps={entries!r})\n')
        raise AppsError(_load_failed(name, report, False))
    await repl.exec(f'import wasp\n'
                    f'wasp.system.save_settings(apps={entries + [path]!r})\n')


async def enable_face(repl, cat, name, builtin=False):
    """Register a face and make it the watch face.

    Raises AppsError, leaving the current face in place, if it does not
    load: the watch is never left without a face.
    """
    cls = class_name(name)
    path = f'{cat.path(name, builtin)}.{cls}'
    out = await repl.exec(
        'import wasp\n'
        '_o = wasp.system.quick_ring[0]\n'
        f'wasp.system.register("{path}", watch_face=True, no_except=True)\n'
        'print(wasp.system.quick_ring[0] is not _o)\n')
    ok, report = _verdict(out)
    if not ok:
        raise AppsError(_load_failed(name, report, True))
    await repl.exec(
        'import wasp\n'
        f'wasp.system.save_settings(face="{path}")\n'
        'if wasp.system.app is _o:\n'
        '    wasp.system.switch(wasp.system.quick_ring[0])\n'
        'del _o\n')


async def _record_face(repl, name):
    await repl.exec(
        'import wasp\n'
        "_f = wasp.system._settings.get('wasptool_faces') or []\n"
        f"if '{name}' not in _f:\n"
        f"    wasp.system.save_settings(wasptool_faces=_f + ['{name}'])\n"
        'del _f\n')


async def _forget_face(repl, name):
    await repl.exec(
        'import wasp\n'
        "_f = wasp.system._settings.get('wasptool_faces') or []\n"
        f"if '{name}' in _f:\n"
        f"    wasp.system.save_settings(wasptool_faces="
        f"[n for n in _f if n != '{name}'])\n"
        'del _f\n')


async def disable_app(repl, cat, name):
    """Take an app off, like unticking it in the Software app."""
    cls = class_name(name)
    if cls not in cat.ring and not any(
            e.endswith('.' + cls) for e in cat.apps_setting or []):
        return f'{name} is off'
    entries = cat.entries(drop=cls)
    await repl.exec(_drop_snippet(cls))
    await repl.exec(f'import wasp\n'
                    f'wasp.system.save_settings(apps={entries!r})\n')
    return f'{name} is off'


async def remove(repl, cat, name, is_face):
    """Delete an uploaded app or face, turning it off first."""
    if name not in cat.uploaded:
        if is_face:
            raise AppsError(f'{name} is built in: it cannot be removed')
        raise AppsError(f'{name} is built in: use "wasptool app off {name}" '
                        'to turn it off')
    if is_face and class_name(name) == cat.face_class:
        # Never leave the watch without a face: go to a built-in one and
        # save it, before the file goes
        module, label = cat.faces_list[0]
        builtin = f'{module}.{label.replace(" ", "")}App'
        out = await repl.exec(
            'import wasp\n'
            '_o = wasp.system.quick_ring[0]\n'
            f'wasp.system.register("{builtin}", watch_face=True, '
            'no_except=True)\n'
            'print(wasp.system.quick_ring[0] is not _o)\n')
        ok, _ = _verdict(out)
        if not ok:
            raise AppsError(f'cannot switch to the built-in face {label}: '
                            'leaving the watch as it is')
        await repl.exec(
            'import wasp\n'
            f'wasp.system.save_settings(face="{builtin}")\n'
            'if wasp.system.app is _o:\n'
            '    wasp.system.switch(wasp.system.quick_ring[0])\n'
            'del _o\n')
    cls = class_name(name)
    if not is_face and (cat.apps_setting is not None or cls in cat.ring):
        entries = cat.entries(drop=cls)
        await repl.exec(_drop_snippet(cls))
        await repl.exec(f'import wasp\n'
                        f'wasp.system.save_settings(apps={entries!r})\n')
    if name in cat.wasptool_faces:
        await _forget_face(repl, name)
    await repl.exec(
        'import os\n'
        f'for _f in ("apps/{name}.mpy", "apps/{name}.py"):\n'
        '    try:\n'
        '        os.remove(_f)\n'
        '    except OSError:\n'
        '        pass\n'
        'del _f\n')


def builtin_uploads(cat):
    """(name, is_face) for every upload the firmware now running has built
    in, sorted by name.

    The registry is the one the watch reports, so this is what the firmware
    just installed has, not what the host built. An upload that is not built
    in is not here, and so is never changed or deleted.
    """
    out = [(name, name in cat.faces)
           for name in cat.uploaded
           if name in cat.software or name in cat.faces]
    return sorted(out)


def switch_state(cat, name, is_face):
    """What an upload is doing now, for the question."""
    if is_face:
        return ('in use as your watch face'
                if class_name(name) == cat.face_class
                else 'not the watch face')
    cls = class_name(name)
    return 'on' if (cls in cat.ring
                    or any(e.endswith('.' + cls)
                           for e in cat.apps_setting or ())) else 'off'


def switch_prompt(cat, matches):
    """The question, at most 80 columns wide."""
    width = max(15, max(len(name) for name, _ in matches) + 2)
    lines = ['Installed. These uploads are now built in:']
    for name, is_face in matches:
        lines.append(f'  {name:<{width}}{switch_state(cat, name, is_face)}')
    return '\n'.join(lines)


def switched_entries(cat, names):
    """(the apps setting, whether it differs from what is saved)

    Every entry naming an upload that is now built in names its built-in
    module instead, in the same place, so each app stays on or off as it
    was. A setting that was never saved stays unsaved: there is nothing to
    change in what the firmware will load at the restart.
    """
    entries = []
    for entry in cat.entries():
        head, _, cls = entry.rpartition('.')
        module, _, stem = head.rpartition('.')
        if module == 'apps' and stem in names:
            entry = f'{cat.builtin_module(stem)}.{cls}'
        if entry not in entries:
            entries.append(entry)
    if cat.apps_setting is None:
        # Never saved: what the firmware loads at the restart is what the
        # registry has, so there is nothing to pin the setting down with
        return entries, False
    return entries, entries != list(cat.apps_setting)


def stem_of_class(cat, cls):
    """The name of the built-in face that is this class, if there is one."""
    for name, (_, label) in cat.faces.items():
        if label.replace(' ', '') + 'App' == cls:
            return name
    return None


class Switched:
    """What a switch did, for the report after the restart."""

    def __init__(self, deleted, face):
        self.deleted = list(deleted)
        self.face = face


async def switch_to_builtins(repl, cat, yes=False, ask=None):
    """Move to the built-in copies of the uploads that are now built in.

    Returns a Switched and restarts the watch, or None when there is
    nothing to do or nothing was changed. The settings are moved and saved
    before any file goes, so a built-in face that does not load leaves the
    uploads the watch is using in place.
    """
    matches = builtin_uploads(cat)
    if not matches:
        return None
    print(switch_prompt(cat, matches))
    if not yes:
        answer = ask() if ask else None
        if answer is None:
            print('Not switching: there is no terminal to ask on. Run '
                  '"wasptool app switch --yes" to switch anyway')
            return None
        if not answer:
            print('The watch keeps using the uploads.')
            return None
    names = [name for name, _ in matches]
    face = cat.face_setting_stem
    if face in names:
        # The built-in copy of the face in use, saved before anything goes
        await enable_face(repl, cat, face, builtin=True)
    else:
        face = stem_of_class(cat, cat.face_class) or face
    entries, changed = switched_entries(cat, names)
    if changed:
        await repl.exec('import wasp\n'
                        f'wasp.system.save_settings(apps={entries!r})\n')
    for name in names:
        await repl.exec(
            'import os\n'
            f'for _f in ("apps/{name}.mpy", "apps/{name}.py"):\n'
            '    try:\n'
            '        os.remove(_f)\n'
            '    except OSError:\n'
            '        pass\n'
            'del _f\n')
    await watch.reset(repl)
    return Switched(names, face)


def switch_report(result, face_path, ram):
    """What the watch is using now, at most 80 columns wide."""
    stem = result.face
    if face_path:
        module = face_path[:face_path.rindex('.')]
        stem = module[module.rindex('.') + 1:]
    face = stem or result.face or 'unknown'
    lines = [f'{"Watch face":<13}{face} (built in)',
             f'{"Deleted":<13}{", ".join(result.deleted)}',
             f'{"RAM free":<13}'
             + ('n/a' if ram is None else f'{ram // 1024} KB')]
    if ram is None:
        lines.append('The watch has not been reached again.')
    return '\n'.join(lines)


def icon_names():
    """The icons wasp/icons.py defines, or None without the file."""
    try:
        tree = ast.parse((REPO_ROOT / 'wasp' / 'icons.py').read_text())
    except (OSError, SyntaxError, ValueError):
        return None
    return {t.id for node in tree.body if isinstance(node, ast.Assign)
            for t in node.targets if isinstance(t, ast.Name)}


def _build_parser():
    """The repository's tools/configure_wasp_apps.py, or None outside one."""
    path = REPO_ROOT / 'tools' / 'configure_wasp_apps.py'
    if not path.exists():
        return None
    spec = importlib.util.spec_from_file_location('configure_wasp_apps', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check_opt_in(name, label, icon):
    """The record's fields must be ones the watch accepts."""
    cls = class_name(name)
    if (not name.isidentifier() or cls in (
            'AlarmApp', 'TimerApp', 'PomodoroApp', 'StopwatchApp',
            'HeartApp', 'StepCounterApp')):
        raise AppsError(f'{name} cannot load on demand')
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9 ]{0,11}', label):
        raise AppsError('NAME must be 1-12 letters, digits or spaces')
    known = icon_names()
    if known is not None and icon not in known:
        raise AppsError(f'icons.{icon} is not in wasp/icons.py')


def declared(path):
    """What the class in a .py opts in with, (NAME, icon), or None.

    Read with the build's parser (tools/configure_wasp_apps.py), which
    never imports the file, exactly as for an application the build
    freezes. Outside a checkout nothing can be read: a file that mentions
    ON_DEMAND is then refused rather than silently kept loaded.
    """
    path = Path(path)
    source = path.read_bytes()
    parser = _build_parser()
    if parser is None:
        if b'ON_DEMAND' in source:
            raise AppsError(
                f'{path} sets ON_DEMAND: run wasptool from the wasp-os '
                'repository so the build\'s parser can read it, or push a '
                'precompiled .mpy with --on-demand NAME ICON')
        return None
    name = path.stem
    try:
        node = parser._on_demand_class('', str(path))
        if node is not None:
            label, icon = parser._validate_on_demand(str(path), node)
    except SystemExit as e:
        # How the build reports a bad declaration; it names the file
        raise AppsError(str(e)) from None
    except SyntaxError as e:
        raise AppsError(f'{path}: {e}') from None
    if node is None:
        return None
    # The watch imports apps.<stem>.<Class>, as the build does for a frozen app
    if node.name != class_name(name):
        cls = class_name(name)
        raise AppsError(f'{path}: the class that sets ON_DEMAND must be '
                        f'called {cls}')
    _check_opt_in(name, label, icon[len('icons.'):])
    return label, icon[len('icons.'):]


def tagged(data, name, ext, label, icon):
    """Append the bounded final comment read by wasp._upload_entry."""
    _check_opt_in(name, label, icon)
    record = (f'\n#wasp1|{len(data)}|{ext}|apps.{name}.{class_name(name)}'
              f'|{label}|{icon}\n').encode('ascii')
    if not data or len(record) > 128:
        raise AppsError('empty app or on-demand record too long')
    return data + record


async def _install(repl, data, name, ext, progress):
    # Neither Software nor the importer can see a partial transfer. Reserve
    # exclusively, even if a previous disconnected session left a file.
    part = 'apps/.push-' + secrets.token_hex(6)
    dest = f'apps/{name}.{ext}'
    other = f'apps/{name}.' + ('mpy' if ext == 'py' else 'py')
    await watch._mkdirs(repl, part)
    await repl.exec(f'open({part!r}, "xb").close()')
    try:
        await watch.push(repl, data, part, progress)
        await repl.exec(
            'import os\n'
            f'if os.stat({part!r})[6] != {len(data)}:\n'
            '    raise OSError("incomplete upload")\n'
            f'os.rename({part!r}, {dest!r})')
    except Exception:
        await repl.exec(f'import os\ntry:\n os.remove({part!r})\n'
                        'except OSError:\n pass')
        raise
    # .py wins over .mpy. Never report success if the old source still wins.
    await repl.exec(f'import os\ntry:\n os.remove({other!r})\n'
                    'except OSError as _err:\n if _err.args[0] != 2: raise')
    return dest


async def push(repl, data, name, is_face, progress=None, *, source=False,
               on_demand=None):
    """Upload an app or a face and turn it on.

    Returns the result line. On a load failure the file is kept, the
    app left off and unsaved, and AppsError is raised.
    """
    _check_name(name)
    ext = 'py' if source else 'mpy'
    if on_demand:
        data = tagged(data, name, ext, *on_demand)
        if is_face or (await catalog(repl)).is_face(name):
            raise AppsError('watch faces cannot load on demand')
    dest = await _install(repl, data, name, ext, progress)
    if is_face:
        await _record_face(repl, name)
    else:
        await _forget_face(repl, name)
    cat = await catalog(repl)
    if is_face:
        await enable_face(repl, cat, name)
        return f'{dest} is now the watch face'
    await enable_app(repl, cat, name)
    return f'{dest} is on'
