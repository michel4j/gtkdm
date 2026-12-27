from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk, Adw, Gdk, GObject


@Gtk.Template.from_file(str(Path(__file__).parent / "theme-switcher.ui"))
class ThemeSwitcher(Gtk.Box):
    __gtype_name__ = "ThemeSwitcher"

    color_scheme = "light"

    system = Gtk.Template.Child()
    light = Gtk.Template.Child()
    dark = Gtk.Template.Child()

    show_system = GObject.Property(type=bool, default=True)
    css_provider = None

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

        self.style_manager = Adw.StyleManager.get_default()
        self.style_manager.bind_property(
            "system-supports-color-schemes",
            self, "show_system",
            GObject.BindingFlags.SYNC_CREATE
        )

        if self.css_provider is None:
            self.css_provider = Gtk.CssProvider()
            self.css_provider.load_from_path(str(Path(__file__).parent / 'theme-switcher.css'))
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(),
                self.css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    @Gtk.Template.Callback()
    def on_scheme_changed(self, widget, paramspec):
        if self.system.get_active():
            self.selected_color_scheme = "system"
        if self.light.get_active():
            self.selected_color_scheme = "light"
        if self.dark.get_active():
            self.selected_color_scheme = "dark"

    @GObject.Property(type=str)
    def selected_color_scheme(self):
        """
        Read-write integer property.
        """

        return self.color_scheme

    @selected_color_scheme.setter
    def selected_color_scheme(self, color_scheme):
        self.color_scheme = color_scheme

        if color_scheme == "system":
            self.system.set_active(True)
            self.style_manager.set_color_scheme(Adw.ColorScheme.PREFER_LIGHT)
        if color_scheme == "light":
            self.light.set_active(True)
            self.style_manager.set_color_scheme(Adw.ColorScheme.FORCE_LIGHT)
        if color_scheme == "dark":
            self.dark.set_active(True)
            self.style_manager.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
