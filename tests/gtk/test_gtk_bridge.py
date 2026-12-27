"""Tier 2 GTK 4 tests for the thin ``attach_widget`` bridge."""

from __future__ import annotations

import unittest
from unittest import mock

from gtkdm.binding import PVBinding
from gtkdm.channels import Alarm, FakeChannelFactory
from gtkdm.gtk_binding import attach_widget
from tests.gtk.harness import GtkTestCase


class TestGtkBridge(GtkTestCase):
    """Verify attach_widget CSS classes, sensitivity, tooltip/copy, reconnects, and teardown."""

    def test_control_sensitivity_css_classes_and_destroy_teardown(self) -> None:
        """Controls start insensitive, toggle active/alarm CSS classes, and close on unrealize."""
        from gi.repository import Gtk

        factory = FakeChannelFactory()
        widget = Gtk.Box()
        binding = PVBinding('DEV:CTRL', channel_factory=factory)
        attach_widget(widget, binding, is_control=True, alarm_enabled=True)

        self.assertFalse(widget.get_sensitive())
        window = self.mount_widget(widget)
        pv = factory.pv('DEV:CTRL')

        # Connect -> sensitive & no gtkdm-inactive
        pv.emit_active(True)
        self.pump_events()
        self.assertTrue(widget.get_sensitive())
        self.assertFalse(widget.has_css_class('gtkdm-inactive'))

        # Alarm CSS transitions
        pv.emit_alarm(Alarm.MINOR)
        self.assertTrue(widget.has_css_class('gtkdm-warning'))
        self.assertFalse(widget.has_css_class('gtkdm-critical'))

        pv.emit_alarm(Alarm.MAJOR)
        self.assertFalse(widget.has_css_class('gtkdm-warning'))
        self.assertTrue(widget.has_css_class('gtkdm-critical'))

        pv.emit_alarm(Alarm.INVALID)
        self.assertFalse(widget.has_css_class('gtkdm-warning'))
        self.assertFalse(widget.has_css_class('gtkdm-critical'))

        # Disconnect -> insensitive & gtkdm-inactive
        pv.emit_active(False)
        self.assertFalse(widget.get_sensitive())
        self.assertTrue(widget.has_css_class('gtkdm-inactive'))

        # Destroy window -> unrealizes widget -> closes binding
        window.destroy()
        self.pump_events()
        self.assertTrue(binding.channel.closed)

    def test_middle_click_copy_is_idempotent_across_reconnects(self) -> None:
        """Middle-click gesture copies PV name once even after multiple reconnect cycles."""
        from gi.repository import Gdk, Gtk

        factory = FakeChannelFactory()
        copied: list[str] = []
        widget = Gtk.Box()
        binding = PVBinding('DEV:MON', channel_factory=factory)
        attach_widget(widget, binding, copy_text=copied.append)
        self.mount_widget(widget)

        self.assertEqual(widget.get_tooltip_text(), 'DEV:MON')

        pv = factory.pv('DEV:MON')
        for _ in range(3):
            pv.emit_active(True)
            pv.emit_active(False)
        pv.emit_active(True)

        gesture = widget._gtkdm_copy_gesture
        self.assertEqual(gesture.get_button(), Gdk.BUTTON_MIDDLE)

        # Emitting pressed invokes copy_text exactly once (zero handler leak)
        gesture.emit('pressed', 1, 0.0, 0.0)
        self.assertEqual(copied, ['DEV:MON'])

    def test_custom_alarm_target_and_tooltip_targets(self) -> None:
        """attach_widget applies alarm CSS on alarm_target and independent tooltip_targets."""
        from gi.repository import Gtk

        factory = FakeChannelFactory()
        copied: list[str] = []
        container = Gtk.Box()
        child_a = Gtk.Box()
        child_b = Gtk.Box()
        container.append(child_a)
        container.append(child_b)

        binding = PVBinding('DEV:SP', channel_factory=factory)
        attach_widget(
            container,
            binding,
            alarm_target=child_b,
            tooltip_targets=[(child_a, 'DEV:SP'), (child_b, 'DEV:RBV')],
            copy_text=copied.append,
        )
        self.mount_widget(container)

        factory.pv('DEV:SP').emit_alarm(Alarm.MAJOR)
        self.assertTrue(child_b.has_css_class('gtkdm-critical'))
        self.assertFalse(container.has_css_class('gtkdm-critical'))

        self.assertEqual(child_a.get_tooltip_text(), 'DEV:SP')
        self.assertEqual(child_b.get_tooltip_text(), 'DEV:RBV')

        child_b._gtkdm_copy_gesture.emit('pressed', 1, 0.0, 0.0)
        self.assertEqual(copied, ['DEV:RBV'])

    def test_default_clipboard_and_glib_scheduler_wiring(self) -> None:
        """attach_widget wires GLibScheduler by default and safely no-ops when clipboard is None."""
        from gi.repository import Gtk

        factory = FakeChannelFactory()
        widget = Gtk.Box()
        binding = PVBinding('DEV:CLIP', channel_factory=factory, throttle_ms=50)
        attach_widget(widget, binding)
        self.mount_widget(widget)

        # Default copy path must not raise when get_primary_clipboard returns None
        with mock.patch.object(widget, 'get_primary_clipboard', return_value=None):
            widget._gtkdm_copy_gesture.emit('pressed', 1, 0.0, 0.0)

        # GLibScheduler is wired by default: burst schedules and close() cancels cleanly
        pv = factory.pv('DEV:CLIP')
        pv.emit_active(True)
        pv.emit_change(1)
        pv.emit_change(2)
        binding.close()


if __name__ == '__main__':
    unittest.main()
