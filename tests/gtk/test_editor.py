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

    def test_authoring_workflow_add_move_undo_redo_save_and_launch_in_gtkdm(self) -> None:
        """Author creates a Display, adds/moves widgets, undoes/redoes, saves .ui, and launches in gtkdm."""
        import tempfile
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm import widgets as gtkdm_widgets
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        # 1. Create empty Display with Layout root container
        win.new_design()
        self.pump_events()
        layout_item = win.document.model.children[0]
        self.assertEqual(layout_item.object_class, 'Layout')

        # 2. Add TextMonitor with {P} macro and move it with grid snap
        mon_item = win.add_widget(
            'TextMonitor',
            properties={'channel': '{P}:CUR'},
            obj_id='mon1',
        )
        self.assertIsNotNone(mon_item)
        self.assertEqual(len(layout_item.children), 1)
        win.move_selected_layout_child(35, 19, snap=8)
        self.assertEqual(mon_item.layout.get('transform'), 'translate(32, 16)')

        # 3. Undo move -> undo add -> redo add -> redo move
        self.assertTrue(win.undo())
        self.assertNotIn('transform', mon_item.layout)
        self.assertTrue(win.undo())
        self.assertEqual(len(layout_item.children), 0)
        self.assertTrue(win.redo())
        self.assertEqual(len(layout_item.children), 1)
        self.assertTrue(win.redo())
        self.assertEqual(mon_item.layout.get('transform'), 'translate(32, 16)')

        # 4. Save to .ui and launch in gtkdm DisplayManager
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / 'authored.ui'
            win.save_design(out_path)
            xml_text = out_path.read_text(encoding='utf-8')
            self.assertIn('{P}:CUR', xml_text)
            self.assertIn('translate(32, 16)', xml_text)

            orig_main = gtkdm_widgets.Manager.main_window
            try:
                gtkdm_widgets.Manager.show_display(str(out_path), macros_spec='P=SIM1', main=True)
                self.pump_events()
                launched = gtkdm_widgets.Manager.main_window
                self.assertIsNotNone(launched)
                mon = launched.builder.get_object('mon1')
                self.assertEqual(mon.channel, 'SIM1:CUR')
                launched.destroy()
                self.pump_events()
            finally:
                gtkdm_widgets.Manager.main_window = orig_main

    def test_epics_property_editors_render_and_validate(self) -> None:
        """EPICS property editors handle PV, macros, Color Sequence swatches, assets, and widget refs."""
        from gtkdm.editor.widgets.editors.epics import (
            AssetPathEntry,
            ColorSequenceEntry,
            MacroEntry,
            PVEntry,
            WidgetRefEntry,
        )

        pv_entry = PVEntry('{P}:TEMP')
        self.assertTrue(pv_entry.has_css_class('monospace'))

        macro_entry = MacroEntry('P=SIM1,R=DEV1')
        self.assertFalse(macro_entry.has_css_class('error'))
        macro_entry.set_text('not_a_macro')
        self.assertTrue(macro_entry.has_css_class('error'))

        seq = ColorSequenceEntry('GOR')
        self.mount_widget(seq)
        swatches = list(seq.swatches.observe_children())
        self.assertEqual(len(swatches), 3)

        asset = AssetPathEntry('display', 'sim-slits.ui')
        self.assertEqual(asset.entry.get_text(), 'sim-slits.ui')

        ref = WidgetRefEntry('widgets', 'lbl1, lbl2')
        self.assertEqual(ref.get_text(), 'lbl1, lbl2')


if __name__ == '__main__':
    unittest.main()
