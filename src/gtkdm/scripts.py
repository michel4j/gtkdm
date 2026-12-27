"""Command-line entrypoints for GtkDM displays, charting, editor, and utilities."""

import argparse
import json
import logging
import os
import subprocess
import sys
import sysconfig
import xml.etree.ElementTree as ET
import zipfile

import gtkdm
from gtkdm.glade import migrations

PROJECT_DIR = gtkdm.PLUGIN_DIR
logger = logging.getLogger('gtkdm')


def main():
    """Launch the GtkDM operator display application."""
    command_args = sys.argv[:]
    parser = argparse.ArgumentParser(description='Gtk Display Manager for EPICS.')
    parser.add_argument('display', metavar='display', type=str, help='Display File Name')
    parser.add_argument('-v', '--verbose', action='store_true', help='Verbose Logging')
    parser.add_argument('-m', '--macros', type=str, help='Macros', required=False)
    parser.add_argument('--debug', action='store_true', help='Debug')
    args = parser.parse_args()

    import gi

    gi.require_version('Gtk', '4.0')
    from gi.repository import Gio, Gtk
    from gtkdm import channels, utils, widgets

    if args.verbose or args.debug:
        utils.log_to_console(level=logging.DEBUG)
    else:
        utils.log_to_console(level=logging.INFO)

    app = Gtk.Application(
        application_id='ca.lightsource.gtkdm',
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )

    def _on_activate(_app) -> None:
        gtkdm.load_css()
        channels.set_channel_factory(channels.GepicsChannelAdapter)
        widgets.Manager.set_application(app)
        widgets.Manager.start()
        widgets.Manager.reset(args.macros)
        widgets.Manager.set_command(command_args)
        widgets.Manager.show_display(args.display, main=True)

    app.connect('activate', _on_activate)
    app.run(None)


def _build_editor_env() -> dict[str, str]:
    """Build subprocess environment so Glade's embedded Python finds active packages.

    Glade links against the system ``libpython`` and does not inherit the active
    virtual environment's ``sys.path``. Propagating non-stdlib ``sys.path``
    entries via ``PYTHONPATH`` ensures custom widgets and their dependencies
    load inside Glade.

    :returns: Environment mapping for launching Glade.
    """
    env = os.environ.copy()

    def _merge_paths(existing: str | None, additions: list[str]) -> str:
        seen: set[str] = set()
        merged: list[str] = []
        raw = [*(existing.split(os.pathsep) if existing else []), *additions]
        for entry in raw:
            if entry and entry not in seen:
                seen.add(entry)
                merged.append(entry)
        return os.pathsep.join(merged)

    for var in ('GLADE_CATALOG_SEARCH_PATH', 'GLADE_MODULE_SEARCH_PATH'):
        existing = env.get(var)
        entries = [gtkdm.PLUGIN_DIR, *(existing.split(os.pathsep) if existing else [])]
        env[var] = _merge_paths(None, entries)

    stdlib = os.path.realpath(sysconfig.get_path('stdlib') or '')
    stdlib_prefix = f'{stdlib}{os.sep}' if stdlib else ''
    stdlib_zip = f'python{sys.version_info.major}{sys.version_info.minor}.zip'

    extra_python_paths: list[str] = []
    for entry in sys.path:
        if not entry:
            continue
        if os.path.basename(entry) == stdlib_zip:
            continue
        real_entry = os.path.realpath(entry)
        if stdlib and (real_entry == stdlib or real_entry.startswith(stdlib_prefix)):
            continue
        extra_python_paths.append(entry)

    pythonpath = _merge_paths(env.get('PYTHONPATH'), extra_python_paths)
    if pythonpath:
        env['PYTHONPATH'] = pythonpath

    return env


def editor():
    """Launch Glade with GtkDM widget catalogs and Python module search paths."""
    parser = argparse.ArgumentParser(description='Gtk Display Manager for EPICS.')
    parser.add_argument('display', metavar='display', nargs='?', type=str, help='Display File Name')
    args = parser.parse_args()

    env = _build_editor_env()
    cmd = ['glade', args.display] if args.display else ['glade']
    subprocess.check_call(cmd, env=env)


def migrate_file(filename):
    tree = ET.parse(filename)
    modified = False

    # rename classes
    for obj_type, to_rename in migrations.RENAME['classes'].items():
        selector = f".//object[@class='{obj_type}']"
        for obj in tree.findall(selector):
            obj_class = obj.attrib['class']
            if obj_class in to_rename:
                new_name = to_rename[obj_class]
                obj.attrib['class'] = new_name
                logger.info(f"Renaming:  {obj_class} to {new_name}")
                modified = True

    # remove classes
    for obj_type, to_remove in migrations.REMOVE['classes']:
        selector = f".//object[@class='{obj_type}']"
        for obj in tree.findall(selector):
            obj_class = obj.attrib['class']
            if obj_class in to_remove:
                tree.remove(obj)
                logger.info(f"Removing:  {obj_class}")
                modified = True

    # rename properties
    for obj_type, to_rename in migrations.RENAME['properties'].items():
        selector = f".//object[@class='{obj_type}']"
        for obj in tree.findall(selector):
            for prop in obj.findall('property'):
                prop_name = prop.attrib['name']

                if prop_name in to_rename:
                    new_name = to_rename[prop_name]
                    prop.attrib['name'] = new_name
                    logger.info(f"Renaming:  {obj_type}.{prop_name} to {obj_type}.{new_name}")
                    modified = True

    # remove properties
    for obj_type, to_remove in migrations.REMOVE['properties'].items():
        selector = f".//object[@class='{obj_type}']"
        for obj in tree.findall(selector):
            for prop in obj.findall('property'):
                prop_name = prop.attrib['name']
                if prop_name in to_remove:
                    obj.remove(prop)
                    logger.info(f"Removing:  {obj_type}.{prop_name}")
                    modified = True

    if modified:
        backup_file = f'{filename}.bk'
        os.rename(filename, backup_file)
        tree.write(filename, encoding='utf-8')
        logger.info(f'{filename} overwritten. Previous file backed-up as {backup_file}')
    else:
        logger.info(f"No changes. {filename} not modified!")


def migrate():
    """Migrate legacy GtkDM UI files in place."""
    parser = argparse.ArgumentParser(description='Migrate Gtk Display Manager UI file.')
    parser.add_argument('files', metavar='Files', type=str, help='Display Files', nargs='+')
    parser.add_argument('-v', '--verbose', action='store_true', help='Verbose Logging')
    args = parser.parse_args()

    level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(level=level, format='%(asctime)s %(message)s')
    for filename in args.files:
        logger.info(f'Migrating display file {filename} ...')
        migrate_file(filename)


def make_symbol():
    parser = argparse.ArgumentParser(description='Create Gtk DM Symbol')
    parser.add_argument('-n', '--name', type=str, help='Symbol Name', required=True)
    parser.add_argument('images', metavar='images', type=str, nargs='+', help='State files in sequence')
    args = parser.parse_args()

    sym_file = '{}.sym'.format(args.name)
    with zipfile.ZipFile(sym_file, 'w', zipfile.ZIP_DEFLATED) as sym:
        names = []
        for image in args.images:
            directory, file_name = os.path.split(image)
            if directory:
                os.chdir(directory)
            if os.path.exists(file_name):
                if file_name not in names:
                    print('Adding {} to {} ...'.format(file_name, sym_file))
                    sym.write(file_name)
                names.append(file_name)
            else:
                print('{} not found! Skipping ...'.format(image))
        sym.writestr('symbol.json', json.dumps(names))
    print('{} ready.'.format(sym_file))


def charting_main():
    """Launch the GtkDM Strip Chart application."""
    parser = argparse.ArgumentParser(description='Gtk Display Manager Charting')
    parser.add_argument('chart', nargs='?', metavar='display', type=str, help='Chart File Name')
    parser.add_argument('-v', '--verbose', action='store_true', help='Verbose Logging')
    args = parser.parse_args()

    import gi

    gi.require_version('Gtk', '4.0')
    gi.require_version('Adw', '1')
    from gi.repository import Adw, Gio
    from gtkdm import charting, utils

    if args.verbose:
        utils.log_to_console(level=logging.DEBUG)
    else:
        utils.log_to_console(level=logging.INFO)

    app = Adw.Application(
        application_id='ca.lightsource.gtkdm.charting',
        flags=Gio.ApplicationFlags.NON_UNIQUE,
    )

    def _on_activate(_app) -> None:
        gtkdm.load_css()
        charting.Manager.set_application(app)
        charting.Manager.load_chart(args.chart)

    app.connect('activate', _on_activate)
    app.run(None)

