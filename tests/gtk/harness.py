"""Shared Tier 2 GTK3 widget test harness gated on X11/Xvfb display availability."""

from __future__ import annotations

import os
import unittest
from typing import Any

_DISPLAY_AVAILABLE: bool | None = None


def has_gtk_display() -> bool:
    """Return ``True`` when a GTK 3 display server is available for widget tests.

    :returns: ``True`` if ``DISPLAY`` or ``WAYLAND_DISPLAY`` is set and GTK 3
        initializes with a default GDK screen, ``False`` otherwise.
    """
    global _DISPLAY_AVAILABLE
    if _DISPLAY_AVAILABLE is not None:
        return _DISPLAY_AVAILABLE

    if not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        _DISPLAY_AVAILABLE = False
        return False

    try:
        import gi

        gi.require_version('Gtk', '3.0')
        gi.require_version('Gdk', '3.0')
        from gi.repository import Gdk, Gtk

        ok, _ = Gtk.init_check([])
        _DISPLAY_AVAILABLE = bool(ok and Gdk.Screen.get_default() is not None)
    except Exception:
        _DISPLAY_AVAILABLE = False
    return _DISPLAY_AVAILABLE


class GtkTestCase(unittest.TestCase):
    """Base ``TestCase`` for Tier 2 GTK3 widget tests running under Xvfb."""

    @classmethod
    def setUpClass(cls) -> None:
        """Skip the entire test class cleanly when no display server is present."""
        if not has_gtk_display():
            raise unittest.SkipTest('requires X11/Xvfb display (run with xvfb-run)')
        super().setUpClass()

    def setUp(self) -> None:
        """Track mounted top-level windows for teardown."""
        super().setUp()
        self._windows: list[Any] = []

    def tearDown(self) -> None:
        """Destroy all mounted windows and flush pending GTK events."""
        for window in self._windows:
            window.destroy()
        self._windows.clear()
        self.pump_events()
        super().tearDown()

    def mount_widget(self, widget: Any) -> Any:
        """Mount ``widget`` in an offscreen window, realize it, and pump events.

        :param widget: GTK widget instance to mount and realize.
        :returns: Hosting ``Gtk.OffscreenWindow`` instance.
        """
        from gi.repository import Gtk

        window = Gtk.OffscreenWindow()
        window.add(widget)
        window.realize()
        window.show_all()
        self._windows.append(window)
        self.pump_events()
        return window

    def pump_events(self) -> None:
        """Drain all currently pending GTK main-loop iterations."""
        from gi.repository import Gtk

        while Gtk.events_pending():
            Gtk.main_iteration_do(False)

    @staticmethod
    def make_button_press(button: int) -> Any:
        """Construct a ``Gdk.Event`` button-press event for ``button``.

        :param button: Mouse button number (e.g. ``1`` left, ``2`` middle).
        :returns: ``Gdk.Event`` suitable for ``widget.emit('button-press-event', event)``.
        """
        from gi.repository import Gdk

        event = Gdk.Event.new(Gdk.EventType.BUTTON_PRESS)
        event.button = button
        return event
