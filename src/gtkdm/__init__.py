"""GtkDM: GTK-based Display Manager for EPICS operator interfaces.

Package import is pure-Python and side-effect-free so headless tools and
Tier 1 unit tests can import submodules without a display server. Call
:func:`load_css` explicitly from GUI entrypoints and the Glade plugin.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

RESOURCES_DIR = str(Path(__file__).parent / 'resources')
PLUGIN_DIR = RESOURCES_DIR
NAME = __name__

_css_loaded = False


def _import_gtk_gdk() -> tuple[Any, Any]:
    """Lazily import GTK 4 and GDK."""
    import gi

    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, Gtk

    return Gtk, Gdk


def load_css() -> bool:
    """Load and register the GtkDM CSS stylesheet on the default GDK display.

    Idempotent: subsequent calls after a successful registration return
    ``True`` without re-registering. Safely no-ops and returns ``False`` when
    no default GDK display is available (for example, in headless runs).

    :returns: ``True`` if the stylesheet is registered on a display, ``False``
        otherwise.
    """
    global _css_loaded
    if _css_loaded:
        return True

    Gtk, Gdk = _import_gtk_gdk()
    display = Gdk.Display.get_default()
    if display is None:
        return False

    css = Gtk.CssProvider()
    css.load_from_path(str(Path(RESOURCES_DIR) / 'style.css'))
    Gtk.StyleContext.add_provider_for_display(
        display,
        css,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _css_loaded = True
    return True
