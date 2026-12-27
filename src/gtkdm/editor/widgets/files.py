from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Callable

from gi.repository import Gio, Gtk


FILTER = [("Gtk Builder UI Files", "*.ui", "application/x-designer")]


def new_filter(name: str, pattern: str, mime_type: str | None = None) -> Gtk.FileFilter:
    f = Gtk.FileFilter.new()
    f.set_name(name)
    f.add_pattern(pattern)
    if mime_type and sys.platform != "win32":
        f.add_mime_type(mime_type)
    return f


def new_filters(filters):
    store = Gio.ListStore.new(Gtk.FileFilter)
    if filters:
        for name, pattern, mime_type in filters:
            store.append(new_filter(name, pattern, mime_type))
    store.append(new_filter("All Files", "*"))
    return store


def open_file_dialog(
    title,
    handler,
    parent=None,
    dirname=None,
    filters=None,
) -> None:
    dialog = Gtk.FileDialog.new()
    dialog.set_title(title)

    if dirname:
        dialog.set_initial_folder(Gio.File.parse_name(dirname))

    dialog.set_filters(new_filters(filters))

    def response(file_dialog, result):
        if result.had_error():
            # File dialog was cancelled
            return

        file = file_dialog.open_finish(result)
        handler(Path(file.get_path()))

    dialog.open(parent=parent, cancellable=None, callback=response)


def save_file_dialog(
    title: str,
    filename: Path,
    handler: Callable[[Path], None],
    parent=None,
    filters=None,
) -> Gtk.FileDialog:
    dialog = Gtk.FileDialog.new()
    dialog.set_title(title)
    dialog.set_initial_file(Gio.File.parse_name(str(filename.absolute())))

    dialog.set_filters(new_filters(filters))

    def response(file_dialog, result):
        if result.had_error():
            # File dialog was cancelled
            return

        path = Path(file_dialog.save_finish(result).get_path())
        handler(path)

    dialog.save(parent=parent, cancellable=None, callback=response)
    return dialog
