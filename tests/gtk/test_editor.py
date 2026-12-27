"""Tier 2 GTK 4 tests for the in-process GtkDM Display Designer (gtkdm.editor)."""

from __future__ import annotations

from pathlib import Path
import unittest

from gtkdm.channels import is_live_channel_factory, reset_channel_factory
from tests.gtk.harness import GtkTestCase


class TestGtkdmEditorPhase5a(GtkTestCase):
    """Verify curated GtkDM widget palette and live Display loading with NoOpChannel."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_widget_gallery_contains_all_35_gtkdm_widgets_and_core_containers(self) -> None:
        """Palette exposes all 35 GtkDM widgets plus curated core GTK 4 containers."""
        from gtkdm.editor.widgets.editors.gallery import (
            CORE_GTK_PALETTE,
            GTKDM_PALETTE,
            WidgetGallery,
        )

        gallery = WidgetGallery()
        self.mount_widget(gallery)

        all_specs = [gallery.store.get_item(i) for i in range(gallery.store.get_n_items())]
        gtkdm_names = {s.name for s in all_specs if s.context in GTKDM_PALETTE}
        gtk_names = {s.name for s in all_specs if s.context == 'gtk'}

        expected_gtkdm = {n for group in GTKDM_PALETTE.values() for n in group}
        self.assertEqual(len(expected_gtkdm), 35)
        self.assertEqual(gtkdm_names, expected_gtkdm)
        self.assertEqual(gtk_names, {f'Gtk.{n}' for n in CORE_GTK_PALETTE})

        # Search filter matches case-insensitively
        gallery.filter.set_property('search', 'textmon')
        matched = [gallery.filtered_store.get_item(i).name for i in range(gallery.filtered_store.get_n_items())]
        self.assertIn('TextMonitor', matched)

    def test_main_window_loads_migrated_gtkdm_displays_live_with_noop_channel(self) -> None:
        """MainWindow loads examples/simple.ui and examples/calc.ui live without EPICS connections."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        for ui_file in ('examples/simple.ui', 'examples/calc.ui'):
            with self.subTest(display=ui_file):
                win.load_design(Path(ui_file))
                self.pump_events()
                self.assertIsNotNone(win.root)
                self.assertIsNotNone(win.document)
                self.assertFalse(is_live_channel_factory())
                win.select_widget(win.root)
                self.assertIs(win.selected, win.root)


if __name__ == '__main__':
    unittest.main()
