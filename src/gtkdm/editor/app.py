"""Libadwaita application entrypoint for the GtkDM GTK 4 Display Designer."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
import sys
from typing import TYPE_CHECKING

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import gtkdm  # noqa: E402
from gtkdm import channels, widgets as _gtkdm_widgets  # noqa: E402, F401
from gtkdm.editor.main_window import MainWindow  # noqa: E402
from gtkdm.editor.model import (  # noqa: E402
    BlueprintError,
    DocumentParseError,
    DocumentValidationError,
    UnsupportedSchemaVersionError,
)
from gtkdm.editor.model.structure import (  # noqa: E402
    can_reparent_item,
    can_unwrap_container,
    can_wrap_item,
    is_auxiliary_slot,
    list_reparent_destinations,
    notebook_pages,
    resolve_notebook_page_context,
)

if TYPE_CHECKING:
    from gtkdm.editor.model import Document

DISPLAY_FILE_FILTERS: tuple[tuple[str, tuple[str, ...], str | None], ...] = (
    ('Display Files (*.ui, *.blp)', ('*.ui', '*.blp'), 'application/x-designer'),
    ('GTK Builder UI Files (*.ui)', ('*.ui',), None),
    ('Blueprint Files (*.blp)', ('*.blp',), None),
    ('All Files (*)', ('*',), None),
)

_DISPLAY_IO_ERRORS = (
    BlueprintError,
    DocumentParseError,
    DocumentValidationError,
    UnsupportedSchemaVersionError,
    OSError,
)


def build_file_filter(
    name: str,
    patterns: Sequence[str],
    mime_type: str | None = None,
) -> Gtk.FileFilter:
    """Create a ``Gtk.FileFilter`` matching glob patterns and an optional MIME type.

    :param name: User-visible filter label.
    :param patterns: Filename glob patterns to accept.
    :param mime_type: Optional MIME type added on non-Windows platforms.
    :returns: Configured ``Gtk.FileFilter``.
    """
    file_filter = Gtk.FileFilter.new()
    file_filter.set_name(name)
    for pattern in patterns:
        file_filter.add_pattern(pattern)
    if mime_type and sys.platform != 'win32':
        file_filter.add_mime_type(mime_type)
    return file_filter


def build_display_filters() -> Gio.ListStore:
    """Build the ordered ``Gio.ListStore`` of Display file filters for Open/Save dialogs.

    :returns: ``Gio.ListStore`` containing the four canonical ``Gtk.FileFilter`` entries.
    """
    store = Gio.ListStore.new(Gtk.FileFilter)
    for name, patterns, mime_type in DISPLAY_FILE_FILTERS:
        store.append(build_file_filter(name, patterns, mime_type))
    return store


def build_open_dialog(
    title: str = 'Open Display File',
    initial_folder: Path | None = None,
) -> Gtk.FileDialog:
    """Configure a ``Gtk.FileDialog`` for opening ``.ui`` or ``.blp`` Display files.

    :param title: Dialog window title.
    :param initial_folder: Optional directory to open initially.
    :returns: Configured ``Gtk.FileDialog`` ready for ``open()``.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(title)
    filters = build_display_filters()
    dialog.set_filters(filters)
    dialog.set_default_filter(filters.get_item(0))
    if initial_folder is not None:
        dialog.set_initial_folder(Gio.File.new_for_path(str(initial_folder.resolve())))
    return dialog


def build_save_dialog(
    title: str = 'Save Display File',
    filename: Path | None = None,
) -> Gtk.FileDialog:
    """Configure a ``Gtk.FileDialog`` for saving a Display to ``.ui`` or ``.blp``.

    When ``filename`` is ``None`` (an unsaved Display), suggests ``untitled.ui``
    via ``set_initial_name()`` instead of calling ``set_initial_file()``.

    :param title: Dialog window title.
    :param filename: Existing Display path, or ``None`` for an unsaved Display.
    :returns: Configured ``Gtk.FileDialog`` ready for ``save()``.
    """
    dialog = Gtk.FileDialog.new()
    dialog.set_title(title)
    filters = build_display_filters()
    dialog.set_filters(filters)
    dialog.set_default_filter(filters.get_item(0))
    if filename is None:
        dialog.set_initial_name('untitled.ui')
    else:
        dialog.set_initial_file(Gio.File.new_for_path(str(filename.resolve())))
    return dialog


def open_file_dialog(
    title: str,
    handler: Callable[[Path], None],
    parent: Gtk.Window | None = None,
    initial_folder: Path | None = None,
) -> Gtk.FileDialog:
    """Present an Open Display ``Gtk.FileDialog`` and invoke ``handler`` with the chosen path.

    :param title: Dialog window title.
    :param handler: Callback invoked with the selected :class:`~pathlib.Path`.
    :param parent: Optional transient parent window.
    :param initial_folder: Optional starting directory.
    :returns: Presented ``Gtk.FileDialog``.
    """
    dialog = build_open_dialog(title=title, initial_folder=initial_folder)

    def _on_response(file_dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        if result.had_error():
            return
        try:
            chosen = file_dialog.open_finish(result)
        except GLib.Error:
            return
        if chosen is not None and chosen.get_path():
            handler(Path(chosen.get_path()))

    dialog.open(parent=parent, cancellable=None, callback=_on_response)
    return dialog


def save_file_dialog(
    title: str,
    filename: Path | None,
    handler: Callable[[Path], None],
    parent: Gtk.Window | None = None,
) -> Gtk.FileDialog:
    """Present a Save Display ``Gtk.FileDialog`` and invoke ``handler`` with the chosen path.

    :param title: Dialog window title.
    :param filename: Current Display path, or ``None`` for an unsaved Display.
    :param handler: Callback invoked with the target :class:`~pathlib.Path`.
    :param parent: Optional transient parent window.
    :returns: Presented ``Gtk.FileDialog``.
    """
    dialog = build_save_dialog(title=title, filename=filename)

    def _on_response(file_dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        if result.had_error():
            return
        try:
            chosen = file_dialog.save_finish(result)
        except GLib.Error:
            return
        if chosen is not None and chosen.get_path():
            handler(Path(chosen.get_path()))

    dialog.save(parent=parent, cancellable=None, callback=_on_response)
    return dialog


class Application(Adw.Application):
    """Libadwaita application hosting the GtkDM GTK 4 Display Designer.

    Keeps the process-level Channel provider on :class:`~gtkdm.channels.NoOpChannel`
    so all 35 custom GtkDM widgets render live on the design canvas without
    initiating live EPICS Channel Access connections.

    :param display_path: Optional Display file to open automatically on activation.
    """

    window: MainWindow | None
    css_provider: Gtk.CssProvider | None
    icon_theme: Gtk.IconTheme | None

    def __init__(self, display_path: str | Path | None = None, **kwargs):
        super().__init__(
            application_id='ca.lightsource.gtkdm.editor',
            flags=Gio.ApplicationFlags.NON_UNIQUE,
            **kwargs,
        )
        self._initial_display = Path(display_path) if display_path else None
        self.window = None
        self.css_provider = None
        self.icon_theme = None
        self._resources_loaded = False
        self.connect('activate', self.on_activate)

        actions = [
            ('quit', None, self.on_quit_action),
            ('about', None, self.on_about_action),
            ('new', None, self.on_new_action),
            ('open', None, self.on_open_action),
            ('save', None, self.on_save_action),
            ('save-as', None, self.on_save_as_action),
            ('undo', None, self.on_undo_action),
            ('redo', None, self.on_redo_action),
            ('copy', None, self.on_copy_action),
            ('cut', None, self.on_cut_action),
            ('paste', None, self.on_paste_action),
            ('duplicate', None, self.on_duplicate_action),
            ('move-up', None, self.on_move_up_action),
            ('move-down', None, self.on_move_down_action),
            ('reparent', None, self.on_reparent_action),
            ('add-parent', GLib.VariantType.new('s'), self.on_add_parent_action),
            ('unwrap-container', None, self.on_unwrap_container_action),
            ('add-page', None, self.on_add_page_action),
            ('remove-page', None, self.on_remove_page_action),
            ('delete', None, self.on_delete_action),
            ('open-recent', GLib.VariantType.new('s'), self.on_open_recent),
        ]
        for name, param_type, handler in actions:
            action = Gio.SimpleAction.new(name, parameter_type=param_type)
            action.connect('activate', handler)
            self.add_action(action)

        self.set_accels_for_action('app.new', ['<Control>n'])
        self.set_accels_for_action('app.open', ['<Control>o'])
        self.set_accels_for_action('app.save', ['<Control>s'])
        self.set_accels_for_action('app.save-as', ['<Control><Shift>s'])
        self.set_accels_for_action('app.undo', ['<Control>z'])
        self.set_accels_for_action('app.redo', ['<Control><Shift>z', '<Control>y'])
        self.set_accels_for_action('app.copy', ['<Control>c'])
        self.set_accels_for_action('app.cut', ['<Control>x'])
        self.set_accels_for_action('app.paste', ['<Control>v'])
        self.set_accels_for_action('app.duplicate', ['<Control>d'])
        self.set_accels_for_action('app.move-up', ['<Alt>Up'])
        self.set_accels_for_action('app.move-down', ['<Alt>Down'])
        self.set_accels_for_action('app.delete', ['Delete'])
        self.set_accels_for_action('app.quit', ['<Control>q'])
        self.sync_actions()

    def _set_action_enabled(self, name: str, enabled: bool) -> None:
        """Set enabled state on a registered ``Gio.SimpleAction`` if present."""
        action = self.lookup_action(name)
        if isinstance(action, Gio.SimpleAction):
            action.set_enabled(enabled)

    def sync_actions(self) -> None:
        """Synchronize clipboard, edit, history, and file action enabled states."""
        doc = self.get_document()
        has_doc = doc is not None
        can_undo = bool(doc is not None and doc.commands.can_undo)
        can_redo = bool(doc is not None and doc.commands.can_redo)

        can_copy = False
        can_cut = False
        can_paste = False
        can_duplicate = False
        can_delete = False
        can_move_up = False
        can_move_down = False
        can_reparent = False
        can_add_parent = False
        can_unwrap = False
        can_add_page = False
        can_remove_page = False
        if doc is not None and self.window is not None:
            can_paste = bool(self.window.clipboard.has_pasteable_format())
            canvas = getattr(self.window, 'design_canvas', None)
            uid = canvas.selected_uuid if canvas is not None else None
            slot_target = canvas.selected_slot_target if canvas is not None else None
            nb_item, direct_page = resolve_notebook_page_context(doc, uid, slot_target)
            if nb_item is not None:
                can_add_page = True
                can_remove_page = direct_page is not None or bool(notebook_pages(nb_item))
            if uid:
                selected_item = doc.get_item(uid)
                is_editable = selected_item is not None and not doc.is_protected_root(selected_item)
                can_copy = is_editable
                can_cut = selected_item is not None and doc.can_delete_item(selected_item)
                can_delete = selected_item is not None and doc.can_delete_item(selected_item)
                if is_editable and selected_item is not None and not is_auxiliary_slot(selected_item):
                    can_duplicate = (
                        selected_item.parent is None
                        or doc.can_accept_child(selected_item.parent.uuid)
                    )
                can_reparent = can_reparent_item(doc, uid) and bool(list_reparent_destinations(doc, uid))
                can_add_parent = can_wrap_item(doc, uid)
                can_unwrap = can_unwrap_container(doc, uid)
                order_info = doc.child_order_info(uid)
                if isinstance(order_info, tuple) and len(order_info) == 2:
                    pos, count = order_info
                    can_move_up = pos > 0
                    can_move_down = pos < count - 1

        self._set_action_enabled('undo', can_undo)
        self._set_action_enabled('redo', can_redo)
        self._set_action_enabled('copy', can_copy)
        self._set_action_enabled('cut', can_cut)
        self._set_action_enabled('paste', can_paste)
        self._set_action_enabled('duplicate', can_duplicate)
        self._set_action_enabled('move-up', can_move_up)
        self._set_action_enabled('move-down', can_move_down)
        self._set_action_enabled('reparent', can_reparent)
        self._set_action_enabled('add-parent', can_add_parent)
        self._set_action_enabled('unwrap-container', can_unwrap)
        self._set_action_enabled('add-page', can_add_page)
        self._set_action_enabled('remove-page', can_remove_page)
        self._set_action_enabled('delete', can_delete)
        self._set_action_enabled('save', has_doc)
        self._set_action_enabled('save-as', has_doc)

    def _present_error(self, heading: str, body: str) -> Adw.AlertDialog:
        """Present a modal ``Adw.AlertDialog`` with a single ``OK`` response.

        :param heading: Short error summary heading.
        :param body: Detailed error message.
        :returns: Presented ``Adw.AlertDialog``.
        """
        dialog = Adw.AlertDialog.new(heading, body)
        dialog.add_response('ok', 'OK')
        dialog.set_default_response('ok')
        dialog.set_close_response('ok')
        parent = self.window if self.window is not None else self.get_active_window()
        dialog.present(parent)
        return dialog

    def _load_display(self, path: Path) -> bool:
        """Load a Display file into :attr:`window`, presenting an error alert on failure.

        :param path: Filesystem path of the ``.ui`` or ``.blp`` Display to open.
        :returns: ``True`` if loading succeeded, ``False`` otherwise.
        """
        if self.window is None:
            return False
        try:
            self.window.load_design(path)
            return True
        except _DISPLAY_IO_ERRORS as err:
            self._present_error('Failed to Open Display', str(err))
            return False
        finally:
            self.sync_actions()

    def _save_display(self, path: Path) -> bool:
        """Save the active Display to ``path``, presenting an error alert on failure.

        :param path: Target ``.ui`` or ``.blp`` filesystem path.
        :returns: ``True`` if saving succeeded, ``False`` otherwise.
        """
        if self.window is None:
            return False
        try:
            self.window.save_design(path)
            return True
        except _DISPLAY_IO_ERRORS as err:
            self._present_error('Failed to Save Display', str(err))
            return False
        finally:
            self.sync_actions()

    def _ensure_ui_resources(self) -> None:
        """Load editor icon resources, editor CSS, and GtkDM widget CSS once."""
        if self._resources_loaded or Gdk.Display.get_default() is None:
            return
        self._resources_loaded = True
        channels.reset_channel_factory()
        gtkdm.load_css()
        self.load_resources(Path(__file__).parent / 'resources' / 'icons.gresource')
        self.add_styles(Path(__file__).parent / 'resources' / 'style.css')

    def on_activate(self, app: Adw.Application) -> None:
        """Initialize editor UI resources, present the main window, and load initial Display.

        :param app: Active Libadwaita application instance.
        """
        self._ensure_ui_resources()
        if self.window is None:
            self.window = MainWindow(
                application=app,
                on_state_changed=self.sync_actions,
            )
        self.window.present()
        if self._initial_display is not None:
            initial = self._initial_display
            self._initial_display = None
            self._load_display(initial)
        self.sync_actions()

    def on_new_action(self, *_args) -> None:
        """Create a new empty Display document on the design canvas."""
        if self.window is not None:
            self.window.new_design()
            self.sync_actions()

    def on_undo_action(self, *_args) -> None:
        """Undo the most recent authoring command."""
        if self.window is not None:
            self.window.undo()
            self.sync_actions()

    def on_redo_action(self, *_args) -> None:
        """Redo the most recently undone authoring command."""
        if self.window is not None:
            self.window.redo()
            self.sync_actions()

    def _run_guarded_action(self, callback: Callable[[MainWindow], object]) -> None:
        """Invoke ``callback`` on :attr:`window` unless a text input, popover, or dialog guards it."""
        if self.window is None:
            return
        if not self.window.is_context_menu_open() and self.window.is_text_input_focused():
            return
        callback(self.window)
        self.sync_actions()

    def on_copy_action(self, *_args) -> None:
        """Copy the selected item unless a text input, non-context popover, or dialog is active."""
        self._run_guarded_action(lambda win: win.copy_selected())

    def on_cut_action(self, *_args) -> None:
        """Cut the selected item unless a text input, non-context popover, or dialog is active."""
        self._run_guarded_action(lambda win: win.cut_selected())

    def on_paste_action(self, *_args) -> None:
        """Paste clipboard content unless a text input, non-context popover, or dialog is active."""
        self._run_guarded_action(lambda win: win.paste())

    def on_duplicate_action(self, *_args) -> None:
        """Duplicate the selected item unless a text input, non-context popover, or dialog is active."""
        self._run_guarded_action(lambda win: win.duplicate_selected())

    def on_move_up_action(self, *_args) -> None:
        """Move the currently selected widget one position earlier among its siblings."""
        if self.window is not None:
            self.window.move_selected_up()
            self.sync_actions()

    def on_move_down_action(self, *_args) -> None:
        """Move the currently selected widget one position later among its siblings."""
        if self.window is not None:
            self.window.move_selected_down()
            self.sync_actions()

    def on_reparent_action(self, *_args) -> None:
        """Open the searchable **Reparent to…** modal picker for the selected widget."""
        self._run_guarded_action(lambda win: win.open_reparent_dialog())

    def on_add_parent_action(self, _action, param: GLib.Variant) -> None:
        """Wrap the selected widget in the container specified by ``param``."""
        target_spec = param.get_string()
        self._run_guarded_action(lambda win: win.add_parent_to_selected(target_spec))

    def on_unwrap_container_action(self, *_args) -> None:
        """Unwrap the selected container and promote its content children."""
        self._run_guarded_action(lambda win: win.unwrap_selected_container())

    def on_add_page_action(self, *_args) -> None:
        """Append a new empty page to the active ``GtkNotebook``."""
        self._run_guarded_action(lambda win: win.add_notebook_page())

    def on_remove_page_action(self, *_args) -> None:
        """Remove the targeted or active page from the enclosing ``GtkNotebook``."""
        self._run_guarded_action(lambda win: win.remove_notebook_page())

    def on_delete_action(self, *_args) -> None:
        """Remove the currently selected widget from the Display."""
        if self.window is not None:
            self.window.delete_selected()
            self.sync_actions()

    def on_open_action(self, *_args) -> None:
        """Open a file chooser dialog to load a ``.ui`` or ``.blp`` Display."""
        if self.window is None:
            return
        doc = self.get_document()
        initial_folder = doc.path.parent if (doc is not None and doc.path is not None) else None
        open_file_dialog(
            title='Open Display File',
            handler=self._load_display,
            parent=self.window,
            initial_folder=initial_folder,
        )

    def on_open_recent(self, _action, param: GLib.Variant) -> None:
        """Open a Display selected from the recent files menu.

        :param _action: Triggered ``Gio.SimpleAction``.
        :param param: Variant holding the filesystem path string.
        """
        if self.window is None:
            return
        self._load_display(Path(param.get_string()).resolve())

    def on_save_action(self, *_args) -> None:
        """Save the active Display to its current path or prompt for a new path."""
        if self.window is None:
            return
        doc = self.get_document()
        if doc is None:
            return
        if doc.path is None:
            self.on_save_as_action()
        else:
            self._save_display(doc.path)

    def on_save_as_action(self, *_args) -> None:
        """Open a save dialog to write the active Display to a new path."""
        if self.window is None:
            return
        doc = self.get_document()
        if doc is None:
            return
        save_file_dialog(
            title='Save Display File',
            filename=doc.path,
            handler=self._save_display,
            parent=self.window,
        )

    def on_about_action(self, *_args) -> None:
        """Present the GtkDM Display Designer about dialog."""
        from gtkdm import version

        about = Adw.AboutDialog(
            application_name='GtkDM Display Designer',
            application_icon='applications-engineering',
            comments='GTK 4 Display Designer for EPICS Operator Interfaces',
            developer_name='Michel Fodje',
            developers=['Michel Fodje'],
            license_type=Gtk.License.MIT_X11,
            website='https://github.com/michel4j/gtkdm',
            version=version.get_version(),
        )
        about.present(self.get_active_window())

    def on_quit_action(self, *_args) -> None:
        """Quit the Display Designer application."""
        self.quit()

    def add_styles(self, css_file: str | Path) -> None:
        """Register an editor CSS stylesheet on the default GDK display.

        :param css_file: Path to the CSS stylesheet file.
        """
        css_path = Path(css_file)
        display = Gdk.Display.get_default()
        if css_path.exists() and display is not None:
            css_provider = Gtk.CssProvider()
            try:
                css_provider.load_from_path(str(css_path))
                self.css_provider = css_provider
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    css_provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )
            except GLib.Error as err:
                print(f'Error loading CSS: {err}')

    def load_resources(self, path: Path) -> None:
        """Register the compiled ``icons.gresource`` bundle with the GTK icon theme.

        :param path: Path to the compiled GResource bundle.
        """
        if not path.exists():
            return
        with open(path, 'rb') as handle:
            data = handle.read()
        resource_data = GLib.Bytes.new(data)
        resources = Gio.Resource.new_from_data(resource_data)
        Gio.resources_register(resources)

        display = Gdk.Display.get_default()
        if display is not None:
            self.icon_theme = Gtk.IconTheme.get_for_display(display)
            self.icon_theme.add_resource_path('/org/apps4j/gtkdm/icons/scalable')

    def get_document(self) -> Document | None:
        """Return the active :class:`~gtkdm.editor.model.Document`, if any."""
        return self.window.document if self.window is not None else None
