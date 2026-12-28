"""Tier 2 GTK 4 tests for the in-process GtkDM Display Designer (gtkdm.editor)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from gtkdm.channels import is_live_channel_factory, reset_channel_factory
from gtkdm.editor.model import Document
from tests.gtk.harness import GtkTestCase


class TestCanvasProjection(GtkTestCase):
    """Verify ``CanvasProjection`` GTK builder seam and ``ProjectionError`` handling."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_from_document_builds_tree_applies_root_props_and_is_side_effect_free(self) -> None:
        """CanvasProjection builds widgets by UUID, applies root scalar props, and never mutates Document."""
        from gtkdm.editor.projection import CanvasProjection

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', properties={'label': 'Hello'}, obj_id='lbl1')
        xml_before = doc.to_xml_string()

        proj1 = CanvasProjection.from_document(doc)
        self.assertIsNotNone(proj1.root)
        self.assertEqual(proj1.root.get_property('title'), 'New Display')
        self.assertEqual(proj1.root.get_property('default-width'), 600)
        self.assertEqual(proj1.root.get_property('default-height'), 400)

        lbl_widget = proj1.get_widget(lbl.uuid)
        self.assertIsNotNone(lbl_widget)
        self.assertEqual(lbl_widget.get_label(), 'Hello')

        # Rebuilding leaves Document completely unmutated
        proj2 = CanvasProjection.from_document(doc)
        self.assertIsNotNone(proj2.get_widget(lbl.uuid))
        self.assertEqual(doc.to_xml_string(), xml_before)

    def test_from_document_resolves_sibling_object_references(self) -> None:
        """Sibling top-level objects with XML IDs resolve references inside ``Gtk.Builder``."""
        from gi.repository import Gtk
        from gtkdm.editor.projection import CanvasProjection

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">100</property>
    <property name="value">42</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkSpinButton" id="spin1">
        <property name="adjustment">adj1</property>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        proj = CanvasProjection.from_document(doc)
        spin_item = doc.get_item_by_id('spin1')
        assert spin_item is not None
        spin = proj.get_widget(spin_item.uuid)
        self.assertIsInstance(spin, Gtk.SpinButton)
        self.assertEqual(spin.get_adjustment().get_value(), 42.0)

    def test_from_document_raises_projection_error_on_invalid_widget_class(self) -> None:
        """Unknown GTK widget classes raise ``ProjectionError`` instead of returning None."""
        from gtkdm.editor.projection import CanvasProjection, ProjectionError

        bad_xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="NonExistentGtkWidgetClass"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(bad_xml)
        with self.assertRaises(ProjectionError):
            CanvasProjection.from_document(doc)


class TestItemRowAdapter(GtkTestCase):
    """Verify read-only ``ItemRow`` GObject snapshot adapter integrates with ``table.Table``."""

    def test_item_row_wraps_multi_root_hierarchy_into_table(self) -> None:
        """``ItemRow.from_item()`` populates ``table.Table`` with nested children and multi-root objects."""
        from gi.repository import Gtk
        from gtkdm.editor.projection import ItemRow
        from gtkdm.editor.widgets import table

        doc = Document.from_file(Path('examples/simple.ui'))
        view = Gtk.ColumnView()
        tree_table = table.Table(
            view,
            item_type=ItemRow,
            selectable=True,
            headers=False,
            columns={
                'name': table.Column(
                    title='Widget Hierarchy',
                    kind=table.WidgetTreeColumn,
                    field='object_class',
                    expand=True,
                ),
            },
        )
        for obj in doc.objects:
            tree_table.add_item(ItemRow.from_item(obj))

        self.assertEqual(tree_table.raw_store.get_n_items(), 2)
        first_row = tree_table.raw_store.get_item(0)
        second_row = tree_table.raw_store.get_item(1)
        self.assertIsInstance(first_row, ItemRow)
        self.assertEqual(first_row.object_class, 'DisplayMenu')
        self.assertEqual(first_row.id, 'displaymenu1')
        self.assertIs(first_row.item, doc.objects[0])
        self.assertEqual(second_row.object_class, 'GtkWindow')
        self.assertGreater(len(second_row.children), 0)
        self.assertGreater(tree_table.store.get_n_items(), 2)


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

    def test_main_window_loads_curated_displays_and_guards_non_widget_selection(self) -> None:
        """MainWindow loads simple.ui, calc.ui, and sim-beamline.ui live and guards sibling row clicks."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        for ui_file in ('examples/simple.ui', 'examples/calc.ui', 'examples/sim-beamline.ui'):
            with self.subTest(display=ui_file):
                win.load_design(Path(ui_file))
                self.pump_events()
                self.assertIsNotNone(win.root)
                self.assertIsNotNone(win.document)
                self.assertFalse(is_live_channel_factory())
                win.select_widget(win.root)
                self.assertIs(win.selected, win.root)

        # Verify multi-root simple.ui tree contains DisplayMenu and selecting it does not crash
        win.load_design(Path('examples/simple.ui'))
        self.pump_events()
        self.assertEqual(win.document_tree.raw_store.get_n_items(), 2)
        menu_row = win.document_tree.raw_store.get_item(0)
        self.assertEqual(menu_row.object_class, 'DisplayMenu')
        win.on_widget_selected(win.document_tree, win.document_tree.model, None, menu_row)

    def test_authoring_workflow_add_move_delete_set_id_undo_redo_save_and_launch(self) -> None:
        """Author creates a Display, edits/moves/renames/deletes with undo/redo, saves .ui, and launches."""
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
        layout_item = win.document.root.children[0]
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

        # 4. SetIdCommand via object_id apply + undo/redo refreshes document_tree
        win.select_widget(win._projection.get_widget(mon_item.uuid))
        win.object_id.set_text('mon_renamed')
        win.object_id.emit('apply')
        self.assertEqual(mon_item.id, 'mon_renamed')
        root_tree_row = win.document_tree.raw_store.get_item(0)
        self.assertEqual(root_tree_row.children[0].children[0].id, 'mon_renamed')

        self.assertTrue(win.undo())
        self.assertEqual(mon_item.id, 'mon1')
        root_tree_row = win.document_tree.raw_store.get_item(0)
        self.assertEqual(root_tree_row.children[0].children[0].id, 'mon1')

        self.assertTrue(win.redo())
        self.assertEqual(mon_item.id, 'mon_renamed')
        root_tree_row = win.document_tree.raw_store.get_item(0)
        self.assertEqual(root_tree_row.children[0].children[0].id, 'mon_renamed')
        self.assertTrue(win.undo())
        self.assertEqual(mon_item.id, 'mon1')

        # 5. Delete selected + undo/redo
        win.select_widget(win._projection.get_widget(mon_item.uuid))
        self.assertTrue(win.delete_selected())
        self.assertEqual(len(layout_item.children), 0)
        self.assertTrue(win.undo())
        self.assertEqual(len(layout_item.children), 1)
        self.assertTrue(win.redo())
        self.assertEqual(len(layout_item.children), 0)
        self.assertTrue(win.undo())
        self.assertEqual(len(layout_item.children), 1)

        # 6. Save to .ui and launch in gtkdm DisplayManager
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
        from gtkdm.editor.inspector.editors import (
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

    def test_main_window_object_id_validation_deselection_and_undo_selection_fallback(self) -> None:
        """MainWindow validates duplicate object_id, clears on deselection, and restores selection on undo/redo."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        self.assertTrue(win.object_id.get_show_apply_button())
        self.assertFalse(win.object_id.get_sensitive())

        win.new_design()
        self.pump_events()
        layout_item = win.document.root.children[0]
        m1 = win.add_widget('TextMonitor', obj_id='mon_a')
        m2 = win.add_widget('TextMonitor', obj_id='mon_b')
        assert m1 is not None and m2 is not None

        # Duplicate object_id raises .error + tooltip without mutating model
        win.select_widget(win._projection.get_widget(m2.uuid))
        self.assertTrue(win.object_id.get_sensitive())
        win.object_id.set_text('mon_a')
        win.object_id.emit('apply')
        self.assertTrue(win.object_id.has_css_class('error'))
        self.assertTrue(bool(win.object_id.get_tooltip_text()))
        self.assertEqual(m2.id, 'mon_b')

        # Editing clears .error; valid rename succeeds and refreshes document_tree
        win.object_id.set_text('mon_c')
        self.assertFalse(win.object_id.has_css_class('error'))
        win.object_id.emit('apply')
        self.assertEqual(m2.id, 'mon_c')

        # Undo while m2 is selected preserves selection on m2 (prev_uuid)
        self.assertTrue(win.undo())
        self.assertIsNotNone(win.selected)
        self.assertEqual(win.selected.get_buildable_id(), m2.uuid)
        self.assertEqual(m2.id, 'mon_b')

        # Undo adding m2 falls back to parent container (prev_parent_uuid == layout_item.uuid)
        self.assertTrue(win.undo())
        self.assertIsNotNone(win.selected)
        self.assertEqual(win.selected.get_buildable_id(), layout_item.uuid)

        # Deselecting via canvas clears text, clears .error, and disables object_id
        win.select_widget(win.canvas)
        self.assertIsNone(win.selected)
        self.assertEqual(win.object_id.get_text(), '')
        self.assertFalse(win.object_id.has_css_class('error'))
        self.assertFalse(win.object_id.get_sensitive())


if __name__ == '__main__':
    unittest.main()
