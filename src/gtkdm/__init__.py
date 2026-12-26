"""GtkDM: GTK-based Display Manager for EPICS operator interfaces.

Package import is pure-Python and side-effect-free so headless tools and
Tier 1 unit tests can import submodules without a display server. Call
:func:`load_css` explicitly from GUI entrypoints and the Glade plugin.
"""

from __future__ import annotations

import os
from typing import Any

PLUGIN_DIR = os.path.join(os.path.dirname(__file__), 'glade')
NAME = __name__

_css_loaded = False


def _import_gtk_gdk() -> tuple[Any, Any]:
    """Lazily import GTK 3 and GDK."""
    import gi

    gi.require_version('Gtk', '3.0')
    gi.require_version('Gdk', '3.0')
    from gi.repository import Gdk, Gtk

    return Gtk, Gdk


def load_css() -> bool:
    """Load and register the GtkDM CSS stylesheet on the default GDK screen.

    Idempotent: subsequent calls after a successful registration return
    ``True`` without re-registering. Safely no-ops and returns ``False`` when
    no default GDK screen is available (for example, in headless runs).

    :returns: ``True`` if the stylesheet is registered on a screen, ``False``
        otherwise.
    """
    global _css_loaded
    if _css_loaded:
        return True

    Gtk, Gdk = _import_gtk_gdk()
    screen = Gdk.Screen.get_default()
    if screen is None:
        return False

    css = Gtk.CssProvider()
    with open(os.path.join(PLUGIN_DIR, 'style.css'), 'rb') as handle:
        css.load_from_data(handle.read())
    Gtk.StyleContext.add_provider_for_screen(
        screen,
        css,
        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
    )
    _css_loaded = True
    return True
