"""Tier 2 GTK 4 tests for BlankWidget and static Layout widgets."""

from __future__ import annotations

import os
import tempfile
import unittest

import cairo

from tests.gtk.harness import GtkTestCase


class TestLayoutWidgetsGtk4(GtkTestCase):
    """Verify BlankWidget, TextLabel, DateLabel, Diagram, and HideSwitch on GTK 4."""

    def test_text_label_binds_text_xalign_and_font_classes(self) -> None:
        """TextLabel displays text, binds xalign, and applies FontMixin CSS classes."""
        from gtkdm.widgets import TextLabel

        lbl = TextLabel(text='Beam Current', xalign=0.0, bold=True, monospace=True, font_size=1)
        self.mount_widget(lbl)

        self.assertEqual(lbl.label.get_label(), 'Beam Current')
        self.assertAlmostEqual(lbl.label.get_xalign(), 0.0)
        self.assertTrue(lbl.has_css_class('bold-font'))
        self.assertTrue(lbl.has_css_class('mono-font'))
        self.assertTrue(lbl.has_css_class('lg'))

        lbl.text = 'Updated'
        self.assertEqual(lbl.label.get_label(), 'Updated')

    def test_date_label_updates_on_realize_and_cleans_timer_on_unrealize(self) -> None:
        """DateLabel formats current time on realize and cancels its GLib timer on unrealize."""
        from gtkdm.widgets import DateLabel

        dl = DateLabel(format='%Y', refresh=2.0)
        win = self.mount_widget(dl)
        self.assertEqual(len(dl.label.get_text()), 4)
        self.assertIsNotNone(dl._timer_id)

        win.destroy()
        self.pump_events()
        self.assertIsNone(dl._timer_id)

    def test_blank_widget_and_diagram_draw_with_and_without_pixbuf(self) -> None:
        """BlankWidget delegates to do_draw; Diagram renders both placeholder and resolved image."""
        import os
        import tempfile

        from gi.repository import GdkPixbuf
        from gtkdm.widgets import Diagram

        diag = Diagram()
        diag.set_content_width(64)
        diag.set_content_height(64)
        self.mount_widget(diag)

        # Direct Cairo surface draw without image (placeholder box)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 64, 64)
        cr = cairo.Context(surf)
        diag.do_draw(cr)
        self.assertIsNone(diag.image)

        # Draw with image resolved via pixbuf file path
        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = os.path.join(tmpdir, 'diagram.png')
            pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 16, 16)
            pb.fill(0x00FF00FF)
            pb.savev(img_path, 'png', [], [])
            diag.pixbuf = img_path
            self.assertIsNotNone(diag.image)
            self.assertEqual((diag.image.get_width(), diag.image.get_height()), (16, 16))
            diag.do_draw(cr)
        self.assertEqual(diag.get_top_level(), diag.get_root())

    def test_hide_switch_binds_target_visibility_in_display_window(self) -> None:
        """HideSwitch binds its Switch.active to target widgets' visibility inside DisplayWindow."""
        from gtkdm import widgets

        ui = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<interface>\n'
            '  <requires lib="gtk" version="4.0"/>\n'
            '  <object class="GtkWindow">\n'
            '    <child>\n'
            '      <object class="GtkBox">\n'
            '        <child>\n'
            '          <object class="HideSwitch" id="sw1">\n'
            '            <property name="widgets">target_lbl</property>\n'
            '            <property name="default">True</property>\n'
            '          </object>\n'
            '        </child>\n'
            '        <child>\n'
            '          <object class="GtkLabel" id="target_lbl">\n'
            '            <property name="label">Secret</property>\n'
            '          </object>\n'
            '        </child>\n'
            '      </object>\n'
            '    </child>\n'
            '  </object>\n'
            '</interface>\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, 'hide.ui')
            with open(path, 'w', encoding='utf-8') as f:
                f.write(ui)
            orig_main = widgets.Manager.main_window
            try:
                widgets.Manager.show_display(path, main=True)
                self.pump_events()
                win = widgets.Manager.main_window
                sw = win.builder.get_object('sw1')
                target = win.builder.get_object('target_lbl')
                self.assertTrue(target.get_visible())
                sw.btn.set_active(False)
                self.assertFalse(target.get_visible())
                sw.btn.set_active(True)
                self.assertTrue(target.get_visible())
                win.destroy()
                self.pump_events()
                self.assertIsNone(sw._timer_id)
            finally:
                widgets.Manager.main_window = orig_main

    def test_widget_inheritance_hierarchy_and_flattened_containers(self) -> None:
        """Single-child wrappers inherit Adw.Bin, clean buttons/checks inherit directly, multi-child stay Gtk.Box."""
        from gi.repository import Adw, Gtk
        from gtkdm import widgets

        for cls in (
            widgets.DisplayFrame,
            widgets.TextMonitor,
            widgets.ArrayMonitor,
            widgets.TextLabel,
            widgets.DateLabel,
            widgets.ScaleControl,
            widgets.TweakControl,
            widgets.TextControl,
            widgets.CommandButton,
            widgets.MessageButton,
            widgets.OnOffButton,
            widgets.OnOffSwitch,
            widgets.ChoiceMenu,
            widgets.MenuButton,
            widgets.MessageLog,
            widgets.HideSwitch,
            widgets.Plot,
        ):
            self.assertTrue(issubclass(cls, Adw.Bin), msg=cls.__name__)
            self.assertFalse(issubclass(cls, Gtk.Box), msg=cls.__name__)

        for cls in (
            widgets.DisplayButton,
            widgets.ShellButton,
            widgets.DisplayMenuItem,
            widgets.ShellMenuItem,
        ):
            self.assertTrue(issubclass(cls, Gtk.Button), msg=cls.__name__)

        self.assertTrue(issubclass(widgets.CheckControl, Gtk.CheckButton))

        panel = widgets.TextPanel()
        self.assertIsInstance(panel, Gtk.Box)
        self.assertEqual(panel.get_orientation(), Gtk.Orientation.VERTICAL)
        self.assertIs(panel.desc_label.get_parent(), panel)
        self.assertIs(panel.value_label.get_parent(), panel)

        choice = widgets.ChoiceButton()
        self.assertIsInstance(choice, Gtk.Box)
        self.assertTrue(choice.has_css_class('linked'))
        for btn in choice.buttons:
            self.assertIs(btn.get_parent(), choice)


if __name__ == '__main__':
    unittest.main()
