"""Shared Libadwaita color-scheme switcher widget for GtkDM application menus."""

from __future__ import annotations

from pathlib import Path
import weakref

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, GObject, Gtk  # noqa: E402

from . import RESOURCES_DIR  # noqa: E402

_THEME_RESOURCES = Path(RESOURCES_DIR)

_SCHEME_TO_ADW = {
    'system': Adw.ColorScheme.DEFAULT,
    'light': Adw.ColorScheme.FORCE_LIGHT,
    'dark': Adw.ColorScheme.FORCE_DARK,
}


def _adw_to_scheme(scheme: Adw.ColorScheme) -> str:
    """Map an ``Adw.ColorScheme`` enum value to ``'system'``, ``'light'``, or ``'dark'``."""
    if scheme == Adw.ColorScheme.FORCE_LIGHT:
        return 'light'
    if scheme == Adw.ColorScheme.FORCE_DARK:
        return 'dark'
    return 'system'


@Gtk.Template.from_file(str(_THEME_RESOURCES / 'theme-switcher.ui'))
class ThemeSwitcher(Gtk.Box):
    """Three-way System / Light / Dark theme selector for ``Gtk.PopoverMenu``.

    Synchronizes bidirectionally with the process-wide ``Adw.StyleManager`` so
    multiple open windows stay consistent when the color scheme changes.
    """

    __gtype_name__ = 'ThemeSwitcher'

    system: Gtk.CheckButton = Gtk.Template.Child()
    light: Gtk.CheckButton = Gtk.Template.Child()
    dark: Gtk.CheckButton = Gtk.Template.Child()

    show_system = GObject.Property(type=bool, default=True)
    _css_provider: Gtk.CssProvider | None = None

    def __init__(self, **kwargs) -> None:
        """Initialize the theme switcher and synchronize with ``Adw.StyleManager``."""
        super().__init__(**kwargs)
        self._color_scheme = 'system'
        self._syncing = False

        self.style_manager = Adw.StyleManager.get_default()
        self.style_manager.bind_property(
            'system-supports-color-schemes',
            self,
            'show_system',
            GObject.BindingFlags.SYNC_CREATE,
        )
        self.bind_property(
            'show_system',
            self.system,
            'visible',
            GObject.BindingFlags.SYNC_CREATE,
        )

        self._ensure_css()
        self._sync_from_style_manager()

        self_ref = weakref.ref(self)

        def _on_external_change(_manager, _pspec) -> None:
            inst = self_ref()
            if inst is not None:
                inst._sync_from_style_manager()

        self.style_manager.connect('notify::color-scheme', _on_external_change)

    @classmethod
    def _ensure_css(cls) -> None:
        """Register the theme-switcher stylesheet once on the default GDK display."""
        if cls._css_provider is not None:
            return
        display = Gdk.Display.get_default()
        if display is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_path(str(_THEME_RESOURCES / 'theme-switcher.css'))
        Gtk.StyleContext.add_provider_for_display(
            display,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        cls._css_provider = provider

    def _sync_from_style_manager(self) -> None:
        """Update the active check button to reflect ``Adw.StyleManager``."""
        scheme = _adw_to_scheme(self.style_manager.get_color_scheme())
        self._syncing = True
        try:
            self._color_scheme = scheme
            if scheme == 'system':
                self.system.set_active(True)
            elif scheme == 'light':
                self.light.set_active(True)
            elif scheme == 'dark':
                self.dark.set_active(True)
        finally:
            self._syncing = False

    @Gtk.Template.Callback()
    def on_scheme_changed(self, _widget, _paramspec) -> None:
        """Apply the newly selected check button's color scheme."""
        if self._syncing:
            return
        if self.system.get_active():
            self.selected_color_scheme = 'system'
        elif self.light.get_active():
            self.selected_color_scheme = 'light'
        elif self.dark.get_active():
            self.selected_color_scheme = 'dark'

    @GObject.Property(type=str)
    def selected_color_scheme(self) -> str:
        """Active color scheme name (``'system'``, ``'light'``, or ``'dark'``)."""
        return self._color_scheme

    @selected_color_scheme.setter
    def selected_color_scheme(self, color_scheme: str) -> None:
        if color_scheme not in _SCHEME_TO_ADW:
            return
        self._color_scheme = color_scheme
        self._syncing = True
        try:
            if color_scheme == 'system':
                self.system.set_active(True)
            elif color_scheme == 'light':
                self.light.set_active(True)
            elif color_scheme == 'dark':
                self.dark.set_active(True)
        finally:
            self._syncing = False
        self.style_manager.set_color_scheme(_SCHEME_TO_ADW[color_scheme])
