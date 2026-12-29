"""Shared Tier 2 GTK 4 widget test harness gated on display server availability."""

from __future__ import annotations

import os
import unittest
from typing import Any

_DISPLAY_AVAILABLE: bool | None = None


def has_gtk_display() -> bool:
    """Return ``True`` when a GTK 4 display server is available for widget tests.

    :returns: ``True`` if ``DISPLAY`` or ``WAYLAND_DISPLAY`` is set and GTK 4
        initializes with a default GDK display, ``False`` otherwise.
    """
    global _DISPLAY_AVAILABLE
    if _DISPLAY_AVAILABLE is not None:
        return _DISPLAY_AVAILABLE

    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        _DISPLAY_AVAILABLE = False
        return False

    try:
        import gi

        gi.require_version('Gtk', '4.0')
        gi.require_version('Gdk', '4.0')
        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gdk, Gtk

        ok = Gtk.init_check()
        if ok:
            Adw.init()
        _DISPLAY_AVAILABLE = bool(ok and Gdk.Display.get_default() is not None)
    except Exception:
        _DISPLAY_AVAILABLE = False
    return _DISPLAY_AVAILABLE


class GtkTestCase(unittest.TestCase):
    """Base ``TestCase`` for Tier 2 GTK 4 widget tests running under Xvfb."""

    @classmethod
    def setUpClass(cls) -> None:
        """Skip the entire test class cleanly when no display server is present."""
        if not has_gtk_display():
            raise unittest.SkipTest('requires X11/Xvfb or Wayland display (run with xvfb-run)')
        super().setUpClass()

    def setUp(self) -> None:
        """Track mounted top-level windows for teardown."""
        super().setUp()
        self._windows: list[Any] = []

    def tearDown(self) -> None:
        """Destroy all mounted windows and flush pending GLib events."""
        for window in self._windows:
            window.destroy()
        self._windows.clear()
        self.pump_events()
        super().tearDown()

    def mount_widget(self, widget: Any) -> Any:
        """Mount ``widget`` in a top-level ``Gtk.Window``, realize it, and pump events.

        :param widget: GTK 4 widget instance to mount and realize.
        :returns: Hosting ``Gtk.Window`` instance.
        """
        from gi.repository import Gtk

        window = Gtk.Window()
        window.set_child(widget)
        window.realize()
        window.set_visible(True)
        self._windows.append(window)
        self.pump_events()
        return window

    def pump_events(self, max_iterations: int = 100) -> None:
        """Drain pending GLib main-context iterations up to ``max_iterations``.

        :param max_iterations: Safety cap to prevent infinite pumping on active timers.
        """
        from gi.repository import GLib

        ctx = GLib.MainContext.default()
        for _ in range(max_iterations):
            if not ctx.pending():
                break
            ctx.iteration(False)
