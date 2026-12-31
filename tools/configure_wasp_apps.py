#!/usr/bin/env python3
"""Configure the wasp distribution based on the provided wasp.toml config

    This script generates the following files and directories
        wasp/apps/user/
        wasp/boards/manifest_user_apps.py
        wasp/appregistry.py

The appregistry carries an on_demand_list besides the other lists: for
every app whose class sets ON_DEMAND = True, one entry of (module path,
class name, NAME, icon reference), e.g. ('apps.user.flashlight.FlashlightApp',
'FlashlightApp', 'Torch', 'icons.torch'). App sources are parsed with the
ast module and never imported or executed, so only constant data is read
and frozen into the firmware as flash, not heap.

NAME must be a string constant and ICON must be an icons.<name>
reference (absent means icons.app). Anything else, and any opted-in app
that is quick_ring or a watch face, stops the build with a one-line error.
The on-demand scan also covers the system apps register_defaults()
registers by name — apps.system.about, .settings and .software — whose
sources are not in wasp.toml and so are never scanned from it.
"""

import ast
import tomllib
import os
import sys


def _snake_case_to_pascal_case(s):
    out = ''
    for word in s.split('_'):
        out = out + word[:1].upper() + word[1:]
    return out


def _file_path_to_class_name(path):
    return _snake_case_to_pascal_case(path.split('/')[-1].split('.')[0]) + 'App'


def _file_path_to_display_name(path):
    return _snake_case_to_pascal_case(path.split('/')[-1].split('.')[0])


def _module(path):
    return 'apps.user.' + path.split('/')[-1].split('.')[0]


def _on_demand_class(base, path):
    """The class in the source file that sets ON_DEMAND = True, or None.

    The source is parsed with ast and never imported or executed, so a
    file that would fail on import still yields its constants.
    """
    with open(os.path.join(base, path), 'r') as source:
        tree = ast.parse(source.read(), filename=path)
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if (isinstance(item, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == 'ON_DEMAND'
                            for t in item.targets)
                    and isinstance(item.value, ast.Constant)
                    and item.value.value is True):
                return node
    return None


def _class_attr(node, name):
    """The value node of the class attribute, or None if not set."""
    for item in node.body:
        if (isinstance(item, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == name
                        for t in item.targets)):
            return item.value
    return None


def _validate_on_demand(path, node):
    """The (NAME, icon) of an opted-in class, or stop the build.

    NAME must be a string constant and ICON an icons.<name> reference
    (absent means icons.app).
    """
    name_node = _class_attr(node, 'NAME')
    if (isinstance(name_node, ast.Constant)
            and isinstance(name_node.value, str)):
        name = name_node.value
    else:
        raise SystemExit(
            path + ': on-demand app ' + node.name + " must define NAME = "
            "'<label>' (a string constant)")
    icon = 'icons.app'
    icon_node = _class_attr(node, 'ICON')
    if icon_node is not None:
        if (isinstance(icon_node, ast.Attribute)
                and isinstance(icon_node.value, ast.Name)
                and icon_node.value.id == 'icons'):
            icon = 'icons.' + icon_node.attr
        else:
            raise SystemExit(
                path + ': on-demand ICON must be an icons.<name> '
                'reference; move the icon into wasp/icons.py')
    return name, icon


def _on_demand_entries(config, base):
    """One (module path, class name, NAME, icon) per opted-in app.

    base is the directory the config's file paths are relative to.
    Stops the build (SystemExit with a one-line message) on anything the
    on-demand runtime cannot use.
    """
    for face in config.get('watchface') or []:
        if _on_demand_class(base, face.get('file')) is not None:
            raise SystemExit(
                face.get('file') + ': an on-demand app cannot be a watch '
                'face; remove ON_DEMAND = True from its class')
    entries = []
    for app in config.get('app') or []:
        path = app.get('file')
        node = _on_demand_class(base, path)
        if node is None:
            continue
        if app.get('quick_ring'):
            raise SystemExit(
                path + ': an on-demand app cannot be on the quick ring; '
                'remove quick_ring from wasp.toml or ON_DEMAND = True '
                'from its class')
        name, icon = _validate_on_demand(path, node)
        entries.append((_module(path) + '.' + node.name, node.name, name, icon))
    # System apps registered by name in register_defaults() are not in
    # wasp.toml, so their sources are never scanned above. Scan the fixed
    # list register_defaults() puts in the launcher ring, so opting one in
    # (e.g. About) needs no wasp.toml entry. step_counter.py is not in the
    # list: it is registered quick_ring=True and can never be an entry.
    # A missing file is skipped: fixture roots have no wasp/apps/system/.
    for stem in ('about', 'settings', 'software'):
        path = 'wasp/apps/system/' + stem + '.py'
        if not os.path.exists(os.path.join(base, path)):
            continue
        node = _on_demand_class(base, path)
        if node is None:
            continue
        name, icon = _validate_on_demand(path, node)
        entries.append(('apps.system.' + stem + '.' + node.name,
                        node.name, name, icon))
    return entries


def registry(config, base='.'):
    """The text of wasp/appregistry.py for the config.

    base is the directory the config's file paths are relative to; it is
    used to parse app sources for the on-demand scan.
    """
    out = ['# This file is auto generated from the wasp.toml. Manual changes will be overwritten. \n\n']

    # Software to display in the software app
    out.append('software_list = (\n')
    for app in config.get('app'):
        if not app.get('quick_ring'):
            out.append('    (\'' + _module(app.get('file')) + '\', \''
                       + _file_path_to_display_name(app.get('file')) + '\'),\n')
    out.append(')\n\n')

    # Software to display in the faces app
    out.append('faces_list = (\n')
    for face in config.get('watchface'):
        out.append('    (\'' + _module(face.get('file')) + '\',\''
                   + _file_path_to_display_name(face.get('file')) + '\'),\n')
    out.append(')\n\n')

    # Software to be loaded at startup (default watch face, quick ring apps, any apps marked auto_load in the config)
    out.append('autoload_list = (\n')

    # Fist app to autoload should be the default watch face
    default_watchface = None
    for watchface in config.get('watchface'):
        if watchface.get('default'):
            default_watchface = watchface
        elif not default_watchface:
            default_watchface = watchface
    watchface_path = _module(default_watchface.get('file')) + '.' + _file_path_to_class_name(default_watchface.get('file'))
    out.append('    (\'' + watchface_path + '\', True, False, True),\n')

    # The next apps should be the quick ring and any auto_load apps (in order specified in the config)
    for app in config.get('app'):
        if (app.get('quick_ring') or app.get('auto_load')):
            app_path = _module(app.get('file')) + '.' + _file_path_to_class_name(app.get('file'))
            app_quick_ring = str(not (app.get('quick_ring') is None))
            app_no_except = str(not (app.get('no_except') is None))
            out.append('    (\'' + app_path + '\', ' + app_quick_ring + ', False, ' + app_no_except + '),\n')
    out.append(')\n\n')

    # On-demand apps: name and icon read from the source at build time,
    # never imported; constant strings only, so they cost flash, not heap
    out.append('on_demand_list = (\n')
    for module_path, class_name, name, icon in _on_demand_entries(config, base):
        out.append('    (' + repr(module_path) + ', ' + repr(class_name)
                   + ', ' + repr(name) + ', ' + repr(icon) + '),\n')
    out.append(')\n\n')
    return ''.join(out)


def main(path):
    with open(path, 'rb') as config_file:
        config = tomllib.load(config_file)

    # Build the registry text first: an on-demand error stops the build
    # before any generated file is written or truncated.
    reg_text = registry(config)

    # Copy selected apps and watch faces to the wasp app user directory
    for app in config.get('app') + config.get('watchface'):
        os.system('cp ' + app.get('file') + ' wasp/apps/user/' + app.get('file').split('/')[-1])

    # Create the user app manifest containing all user apps and watch faces
    with open('wasp/boards/manifest_user_apps.py', 'w') as manifest_file:
        manifest_file.write('# This file is auto generated from the wasp.toml. Manual changes will be overwritten. \n\n')
        manifest_file.write('manifest = (\n')
        for app in config.get('app') + config.get('watchface'):
            manifest_file.write('    \'' + 'apps/user/' + app.get('file').split('/')[-1] + '\',\n')
        manifest_file.write(')')

    # Create a registry for the os to use to populate its lists
    with open('wasp/appregistry.py', 'w') as reg_file:
        reg_file.write(reg_text)


if __name__ == '__main__':
    main(sys.argv[1])
