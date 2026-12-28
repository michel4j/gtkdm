"""Libadwaita application entrypoint for the GtkDM GTK 4 Display Designer."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

import gtkdm  # noqa: E402
from gtkdm import channels, widgets as _gtkdm_widgets  # noqa: E402, F401
from gtkdm.editor.main_window import MainWindow  # noqa: E402
from gtkdm.editor.widgets import files  # noqa: E402

if TYPE_CHECKING:
    from gtkdm.editor.model import Document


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
        self.set_accels_for_action('app.undo', ['<Control>z'])
        self.set_accels_for_action('app.redo', ['<Control><Shift>z', '<Control>y'])
        self.set_accels_for_action('app.delete', ['Delete'])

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
            self.window = MainWindow(application=app)
            self.window.set_title('GtkDM Display Designer')
        self.window.present()
        if self._initial_display is not None and self._initial_display.exists():
            self.window.load_design(self._initial_display)
            self._initial_display = None

    def on_new_action(self, *_args) -> None:
        """Create a new empty Display document on the design canvas."""
        if self.window is not None:
            self.window.new_design()

    def on_undo_action(self, *_args) -> None:
        """Undo the most recent authoring command."""
        if self.window is not None:
            self.window.undo()

    def on_redo_action(self, *_args) -> None:
        """Redo the most recently undone authoring command."""
        if self.window is not None:
            self.window.redo()

    def on_delete_action(self, *_args) -> None:
        """Remove the currently selected widget from the Display."""
        if self.window is not None:
            self.window.delete_selected()

    def on_open_action(self, *_args) -> None:
        """Open a file chooser dialog to load a ``.ui`` or ``.blp`` Display."""
        files.open_file_dialog(
            title='Open Display File',
            handler=self.window.load_design,
            filters=files.FILTER,
            parent=self.window,
        )

    def on_open_recent(self, _action, param: GLib.Variant) -> None:
        """Open a Display selected from the recent files menu.

        :param _action: Triggered ``Gio.SimpleAction``.
        :param param: Variant holding the filesystem path string.
        """
        self.window.load_design(Path(param.get_string()).resolve())

    def on_save_action(self, *_args) -> None:
        """Save the active Display to its current path or prompt for a new path."""
        doc = self.get_document()
        if doc is None or doc.path is None:
            self.on_save_as_action()
        else:
            self.window.save_design(doc.path)

    def on_save_as_action(self, *_args) -> None:
        """Open a save dialog to write the active Display to a new path."""
        doc = self.get_document()
        files.save_file_dialog(
            title='Save Display File',
            filename=doc.path if doc else None,
            handler=self.window.save_design,
            filters=files.FILTER,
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
            self.icon_theme.add_resource_path('/org/apps4j/GtkWright/icons/scalable')

    def get_document(self) -> Document | None:
        """Return the active :class:`~gtkdm.editor.model.Document`, if any."""
        return self.window.document if self.window is not None else None
