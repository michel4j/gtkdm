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

        # Sibling top-level objects are also retrievable by internal UUID
        adj_item = doc.get_item_by_id('adj1')
        assert adj_item is not None
        adj = proj.get_widget(adj_item.uuid)
        self.assertIsInstance(adj, Gtk.Adjustment)
        self.assertIs(adj, spin.get_adjustment())

    def test_from_document_maps_sibling_descendant_uuids(self) -> None:
        """Descendants inside non-root sibling objects are retrievable via ``get_widget(uuid)``."""
        from gi.repository import Gtk
        from gtkdm.editor.projection import CanvasProjection

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkPopover" id="pop1">
    <property name="child">
      <object class="GtkLabel" id="pop_lbl">
        <property name="label">Inside Popover</property>
      </object>
    </property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        proj = CanvasProjection.from_document(doc)
        pop_item = doc.get_item_by_id('pop1')
        lbl_item = doc.get_item_by_id('pop_lbl')
        assert pop_item is not None and lbl_item is not None
        self.assertIsInstance(proj.get_widget(pop_item.uuid), Gtk.Popover)
        self.assertIsInstance(proj.get_widget(lbl_item.uuid), Gtk.Label)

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
        win.select_widget(win.design_canvas.get_widget(mon_item.uuid))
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
        win.select_widget(win.design_canvas.get_widget(mon_item.uuid))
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
            CODE_ENTRY_CSS_CLASS,
            ColorSequenceEntry,
            MacroEntry,
            PVEntry,
            WidgetRefPicker,
        )

        pv_entry = PVEntry('{P}:TEMP')
        self.assertTrue(pv_entry.has_css_class(CODE_ENTRY_CSS_CLASS))
        self.assertFalse(pv_entry.has_css_class('monospace'))

        macro_entry = MacroEntry('P=SIM1,R=DEV1')
        self.assertTrue(macro_entry.has_css_class(CODE_ENTRY_CSS_CLASS))
        self.assertFalse(macro_entry.has_css_class('error'))
        macro_entry.set_text('not_a_macro')
        self.assertTrue(macro_entry.has_css_class('error'))

        seq = ColorSequenceEntry('GOR')
        self.assertTrue(seq.entry.has_css_class(CODE_ENTRY_CSS_CLASS))
        self.mount_widget(seq)
        swatches = list(seq.swatches.observe_children())
        self.assertEqual(len(swatches), 3)

        ref = WidgetRefPicker('widgets', 'w1, w2')
        self.assertTrue(ref.has_css_class('linked'))
        self.assertEqual(ref.summary_label.get_text(), 'w1, w2')
        self.assertTrue(ref.clear_btn.get_sensitive())

        asset = AssetPathEntry('display', 'sim-slits.ui')
        self.assertEqual(asset.entry.get_text(), 'sim-slits.ui')

        ref2 = WidgetRefPicker('widgets', 'lbl1, lbl2')
        self.assertEqual(ref2.summary_label.get_text(), 'lbl1, lbl2')
        ref2.clear_btn.emit('clicked')
        self.assertEqual(ref2.summary_label.get_text(), '(none)')
        self.assertFalse(ref2.clear_btn.get_sensitive())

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
        win.select_widget(win.design_canvas.get_widget(m2.uuid))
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

    def test_main_window_canvas_controllers_do_not_accumulate_across_operations(self) -> None:
        """Canvas event controllers remain constant across add, move, delete, undo, redo, and load."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        initial_controllers = win.canvas.observe_controllers().get_n_items()

        win.new_design()
        self.pump_events()
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

        mon = win.add_widget('TextMonitor', obj_id='mon1')
        assert mon is not None
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

        self.assertTrue(win.move_selected_layout_child(40, 24))
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

        self.assertTrue(win.delete_selected())
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

        self.assertTrue(win.undo())
        self.assertTrue(win.redo())
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

        win.load_design(Path('examples/simple.ui'))
        self.pump_events()
        self.assertEqual(win.canvas.observe_controllers().get_n_items(), initial_controllers)

    def test_main_window_root_resize_undo_redo_and_save_reload_persistence(self) -> None:
        """Root resize via DesignCanvas commits undoably, updates Root size, and persists on reload."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        win.new_design()
        self.pump_events()
        self.assertEqual(win.root.get_size_request(), (600, 400))

        # Resize smaller than default (verifying shrinking is allowed) and snap to 8px grid
        self.assertTrue(win.design_canvas.resize_root(443, 299))
        self.assertEqual(win.document.root.properties.get('default-width'), '440')
        self.assertEqual(win.document.root.properties.get('default-height'), '296')
        self.assertEqual(win.root.get_size_request(), (440, 296))

        # Undo restores 600x400; redo re-applies 440x296
        self.assertTrue(win.undo())
        self.assertEqual(win.document.root.properties.get('default-width'), '600')
        self.assertEqual(win.document.root.properties.get('default-height'), '400')
        self.assertEqual(win.root.get_size_request(), (600, 400))

        self.assertTrue(win.redo())
        self.assertEqual(win.root.get_size_request(), (440, 296))

        # Save and reload preserves resized dimensions on Root
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / 'resized.ui'
            win.save_design(out_path)
            win.load_design(out_path)
            self.pump_events()
            self.assertEqual(win.document.root.properties.get('default-width'), '440')
            self.assertEqual(win.document.root.properties.get('default-height'), '296')
            self.assertEqual(win.root.get_size_request(), (440, 296))

    def test_main_window_context_menu_widget_selector_inserts_and_syncs_chrome(self) -> None:
        """Choosing a widget from DesignCanvas's WidgetSelector inserts it and refreshes MainWindow chrome."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)

        win.new_design()
        self.pump_events()
        layout_item = win.document.root.children[0]
        self.assertEqual(len(layout_item.children), 0)

        selector = win.design_canvas.open_widget_selector(64, 48)
        chosen_spec = selector.gallery.model.get_item(0)
        self.assertIsNotNone(chosen_spec)
        selector.on_select(selector.gallery.icon_view, 0)
        self.pump_events()

        self.assertEqual(len(layout_item.children), 1)
        created = layout_item.children[0]
        self.assertEqual(created.object_class, chosen_spec.gtype_name)
        self.assertIn('transform', created.layout)
        self.assertIsNotNone(win.selected)
        self.assertEqual(win.selected.get_buildable_id(), created.uuid)

        root_tree_row = win.document_tree.raw_store.get_item(0)
        self.assertEqual(len(root_tree_row.children[0].children), 1)
        self.assertEqual(root_tree_row.children[0].children[0].object_class, chosen_spec.gtype_name)
        self.assertTrue(win.object_id.get_sensitive())


class TestApplicationSeam(GtkTestCase):
    """Verify ``Application`` action sync, accelerators, folded file dialogs, guards, and error alerts."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_application_registers_accelerators_and_initial_disabled_actions(self) -> None:
        """``Application`` owns all accelerators and disables document-scoped actions on init."""
        from gi.repository import Gtk
        from gtkdm.editor.app import Application

        app = Application()

        def parsed(action_name: str) -> list[tuple[bool, int, int]]:
            return [Gtk.accelerator_parse(a) for a in app.get_accels_for_action(action_name)]

        self.assertEqual(parsed('app.save-as'), [Gtk.accelerator_parse('<Control><Shift>s')])
        self.assertEqual(parsed('app.quit'), [Gtk.accelerator_parse('<Control>q')])
        self.assertEqual(parsed('app.undo'), [Gtk.accelerator_parse('<Control>z')])
        self.assertEqual(
            parsed('app.redo'),
            [Gtk.accelerator_parse('<Control><Shift>z'), Gtk.accelerator_parse('<Control>y')],
        )
        self.assertEqual(parsed('app.delete'), [Gtk.accelerator_parse('Delete')])

        for name in ('undo', 'redo', 'delete', 'save', 'save-as'):
            action = app.lookup_action(name)
            self.assertIsNotNone(action, f'Missing action {name}')
            self.assertFalse(action.get_enabled(), f'{name} must start disabled with no document')

    def test_sync_actions_tracks_document_stack_and_selection_state(self) -> None:
        """``Application.sync_actions()`` updates ``undo``/``redo``/``delete``/``save``/``save-as``."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        app = Application()
        win = MainWindow()
        self._windows.append(win)
        app.window = win
        app.sync_actions()

        def enabled(name: str) -> bool:
            action = app.lookup_action(name)
            assert action is not None
            return action.get_enabled()

        # No document open
        self.assertFalse(enabled('save'))
        self.assertFalse(enabled('save-as'))
        self.assertFalse(enabled('undo'))
        self.assertFalse(enabled('redo'))
        self.assertFalse(enabled('delete'))

        # New Display selects child Layout (non-root) with empty command stack
        app.on_new_action()
        self.pump_events()
        self.assertTrue(enabled('save'))
        self.assertTrue(enabled('save-as'))
        self.assertFalse(enabled('undo'))
        self.assertFalse(enabled('redo'))
        self.assertTrue(enabled('delete'))

        # Selecting root GtkWindow disables delete
        win.select_widget(win.root)
        app.sync_actions()
        self.assertFalse(enabled('delete'))

        # Adding widget enables undo and delete, keeps redo disabled
        win.add_widget('TextMonitor', obj_id='m1')
        app.sync_actions()
        self.assertTrue(enabled('undo'))
        self.assertFalse(enabled('redo'))
        self.assertTrue(enabled('delete'))

        # Undo disables undo and enables redo
        app.on_undo_action()
        self.assertFalse(enabled('undo'))
        self.assertTrue(enabled('redo'))

    def test_display_filters_and_file_dialogs_support_blp_and_filename_none(self) -> None:
        """Folded dialog helpers expose 4 ordered filters and handle ``filename=None`` Save As safely."""
        from gtkdm.editor.app import (
            build_display_filters,
            build_open_dialog,
            build_save_dialog,
        )

        filters = build_display_filters()
        names = [filters.get_item(i).get_name() for i in range(filters.get_n_items())]
        self.assertEqual(
            names,
            [
                'Display Files (*.ui, *.blp)',
                'GTK Builder UI Files (*.ui)',
                'Blueprint Files (*.blp)',
                'All Files (*)',
            ],
        )

        # Save As with filename=None sets untitled.ui and does not crash
        unsaved_dialog = build_save_dialog(title='Save Display File', filename=None)
        self.assertEqual(unsaved_dialog.get_initial_name(), 'untitled.ui')
        self.assertIsNone(unsaved_dialog.get_initial_folder())
        self.assertEqual(unsaved_dialog.get_default_filter().get_name(), 'Display Files (*.ui, *.blp)')

        # Save As with existing path sets initial folder + filename via set_initial_file
        sample = Path('examples/simple.ui')
        saved_dialog = build_save_dialog(title='Save Display File', filename=sample)
        self.assertIsNotNone(saved_dialog.get_initial_folder())
        self.assertEqual(Path(saved_dialog.get_initial_folder().get_path()), sample.parent.resolve())
        self.assertEqual(saved_dialog.get_initial_name(), sample.name)

        # Open dialog with initial_folder sets initial_folder
        open_dialog = build_open_dialog(title='Open Display File', initial_folder=sample.parent)
        self.assertIsNotNone(open_dialog.get_initial_folder())
        self.assertEqual(Path(open_dialog.get_initial_folder().get_path()), sample.parent.resolve())
        self.assertEqual(open_dialog.get_default_filter().get_name(), 'Display Files (*.ui, *.blp)')

    def test_window_none_guards_and_error_alert_reporting(self) -> None:
        """File actions guard ``self.window is None`` and surface I/O/parse/Blueprint errors via ``_present_error``."""
        from unittest.mock import MagicMock
        from gi.repository import GLib
        from gtkdm.editor.app import Application
        from gtkdm.editor.model import BlueprintError, DocumentParseError

        app = Application()
        # No window: none of these should raise
        app.on_open_action()
        app.on_save_action()
        app.on_save_as_action()
        app.on_open_recent(None, GLib.Variant('s', '/nonexistent/display.ui'))

        # Error reporting on load/save
        presented: list[tuple[str, str]] = []
        app._present_error = lambda heading, body: presented.append((heading, body))

        stub_window = MagicMock()
        app.window = stub_window

        for exc in (DocumentParseError('bad xml'), BlueprintError('bad blp'), OSError('disk full')):
            stub_window.load_design.side_effect = exc
            app._load_display(Path('/tmp/bad.ui'))
            stub_window.save_design.side_effect = exc
            app._save_display(Path('/tmp/bad.ui'))

        self.assertEqual(len(presented), 6)
        self.assertIn('bad xml', presented[0][1])
        self.assertIn('bad blp', presented[2][1])
        self.assertIn('disk full', presented[4][1])

    def test_end_to_end_action_activation_auto_sync_and_window_title(self) -> None:
        """``MainWindow(on_state_changed=app.sync_actions)`` auto-syncs actions and updates title."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw, GLib
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow, WINDOW_TITLE

        Adw.init()
        app = Application()
        win = MainWindow(on_state_changed=app.sync_actions)
        self._windows.append(win)
        app.window = win
        app.sync_actions()

        def enabled(name: str) -> bool:
            action = app.lookup_action(name)
            assert action is not None
            return action.get_enabled()

        def activate(name: str, param: GLib.Variant | None = None) -> None:
            action = app.lookup_action(name)
            assert action is not None
            action.activate(param)

        self.assertEqual(win.get_title(), WINDOW_TITLE)
        self.assertFalse(enabled('save'))
        self.assertFalse(enabled('undo'))

        # Activate app.new via Gio.SimpleAction (no manual sync_actions calls below)
        activate('new')
        self.pump_events()
        self.assertEqual(win.get_title(), f'Untitled — {WINDOW_TITLE}')
        self.assertTrue(enabled('save'))
        self.assertTrue(enabled('save-as'))
        self.assertTrue(enabled('delete'))
        self.assertFalse(enabled('undo'))
        self.assertFalse(enabled('redo'))

        # Selecting root auto-disables delete
        win.select_widget(win.root)
        self.assertFalse(enabled('delete'))

        # Adding widget auto-enables undo and delete
        mon = win.add_widget('TextMonitor', properties={'channel': '{P}:VAL'}, obj_id='m1')
        assert mon is not None
        self.assertTrue(enabled('undo'))
        self.assertFalse(enabled('redo'))
        self.assertTrue(enabled('delete'))

        # Canvas move and inspector rename keep undo enabled
        self.assertTrue(win.move_selected_layout_child(24, 16, snap=8))
        self.assertTrue(enabled('undo'))
        win.object_id.set_text('m1_renamed')
        win.object_id.emit('apply')
        self.assertEqual(mon.id, 'm1_renamed')
        self.assertTrue(enabled('undo'))

        # Activate undo/redo/delete via Gio.SimpleAction
        activate('undo')
        self.assertEqual(mon.id, 'm1')
        self.assertTrue(enabled('redo'))

        activate('redo')
        self.assertEqual(mon.id, 'm1_renamed')
        self.assertFalse(enabled('redo'))

        activate('delete')
        self.assertIsNone(win.document.get_item(mon.uuid))
        self.assertTrue(enabled('undo'))

        # Save, save in-place via app.save, and open via app.open-recent
        with tempfile.TemporaryDirectory() as tmpdir:
            ui_path = Path(tmpdir) / 'beamline.ui'
            self.assertTrue(app._save_display(ui_path))
            self.assertEqual(win.get_title(), f'beamline.ui — {WINDOW_TITLE}')

            activate('undo')
            activate('save')
            self.assertIn('m1_renamed', ui_path.read_text(encoding='utf-8'))

            activate('new')
            self.assertEqual(win.get_title(), f'Untitled — {WINDOW_TITLE}')

            activate('open-recent', GLib.Variant('s', str(ui_path)))
            self.pump_events()
            self.assertEqual(win.get_title(), f'beamline.ui — {WINDOW_TITLE}')
            self.assertIsNotNone(win.document.get_item_by_id('m1_renamed'))

    def test_blp_save_and_load_round_trip(self) -> None:
        """Displays save to and reload from ``.blp`` via ``blueprint-compiler`` and update title."""
        import shutil
        import gi

        if shutil.which('blueprint-compiler') is None:
            self.skipTest('blueprint-compiler not installed on host')

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow, WINDOW_TITLE

        Adw.init()
        app = Application()
        win = MainWindow(on_state_changed=app.sync_actions)
        self._windows.append(win)
        app.window = win

        win.new_design()
        self.pump_events()
        mon = win.add_widget('TextMonitor', properties={'channel': '{P}:TEMP'}, obj_id='temp_mon')
        assert mon is not None

        with tempfile.TemporaryDirectory() as tmpdir:
            blp_path = Path(tmpdir) / 'panel.blp'
            self.assertTrue(app._save_display(blp_path))
            self.assertTrue(blp_path.exists())
            self.assertEqual(win.get_title(), f'panel.blp — {WINDOW_TITLE}')
            blp_text = blp_path.read_text(encoding='utf-8')
            self.assertIn('TextMonitor', blp_text)
            self.assertIn('{P}:TEMP', blp_text)

            # Clear and reload from .blp
            win.new_design()
            self.assertTrue(app._load_display(blp_path))
            self.pump_events()
            self.assertEqual(win.get_title(), f'panel.blp — {WINDOW_TITLE}')
            reloaded = win.document.get_item_by_id('temp_mon')
            self.assertIsNotNone(reloaded)
            assert reloaded is not None
            self.assertEqual(reloaded.object_class, 'TextMonitor')
            self.assertEqual(reloaded.properties.get('channel'), '{P}:TEMP')

    def test_recent_files_registration_and_ui_blp_filtering(self) -> None:
        """``MainWindow`` registers opened/saved Displays and filters recent items by MIME or ``.ui``/``.blp``."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        win = MainWindow()
        self._windows.append(win)

        mock_manager = MagicMock()
        win.recent_manager = mock_manager

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            ui_path = tmp / 'saved.ui'
            blp_path = tmp / 'sample.blp'
            txt_path = tmp / 'notes.txt'
            missing_ui = tmp / 'missing.ui'
            blp_path.write_text('using Gtk 4.0;\nWindow {}\n', encoding='utf-8')
            txt_path.write_text('ignored', encoding='utf-8')

            win.new_design()
            win.save_design(ui_path)
            mock_manager.add_item.assert_called_with(ui_path.resolve().as_uri())

            mock_manager.reset_mock()
            win.load_design(ui_path)
            mock_manager.add_item.assert_called_with(ui_path.resolve().as_uri())

            def make_recent(uri: str, mime: str, name: str):
                return SimpleNamespace(
                    get_uri=lambda: uri,
                    get_mime_type=lambda: mime,
                    get_display_name=lambda: name,
                )

            stub_manager = SimpleNamespace(
                get_items=lambda: [
                    make_recent(ui_path.resolve().as_uri(), 'application/x-designer', 'saved.ui'),
                    make_recent(blp_path.resolve().as_uri(), 'text/plain', 'sample.blp'),
                    make_recent(txt_path.resolve().as_uri(), 'text/plain', 'notes.txt'),
                    make_recent(missing_ui.resolve().as_uri(), 'application/x-designer', 'missing.ui'),
                    make_recent('https://example.com/remote.ui', 'application/x-designer', 'remote.ui'),
                ]
            )
            win.on_recent_files_changed(stub_manager)

            labels = [
                win.recent_menu.get_item_attribute_value(i, 'label', None).get_string()
                for i in range(win.recent_menu.get_n_items())
            ]
            self.assertEqual(labels, ['saved.ui', 'sample.blp'])

    def test_present_error_builds_alert_dialog_and_handles_corrupt_files(self) -> None:
        """``_present_error`` creates an ``Adw.AlertDialog`` with ``OK`` and catches malformed Displays."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        app = Application()
        win = MainWindow(on_state_changed=app.sync_actions)
        self._windows.append(win)
        app.window = win

        dialog = app._present_error('Failed to Open Display', 'Malformed XML')
        self.assertIsInstance(dialog, Adw.AlertDialog)
        self.assertEqual(dialog.get_heading(), 'Failed to Open Display')
        self.assertEqual(dialog.get_body(), 'Malformed XML')
        self.assertTrue(dialog.has_response('ok'))
        self.assertEqual(dialog.get_response_label('ok'), 'OK')
        dialog.force_close()
        self.pump_events()

        # Real malformed .ui file triggers _present_error without crashing
        presented: list[tuple[str, str]] = []
        app._present_error = lambda heading, body: presented.append((heading, body))
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_ui = Path(tmpdir) / 'corrupt.ui'
            bad_ui.write_text('<interface><broken', encoding='utf-8')
            self.assertFalse(app._load_display(bad_ui))
        self.assertEqual(len(presented), 1)
        self.assertEqual(presented[0][0], 'Failed to Open Display')

    def test_box_child_reorder_actions_and_undo_redo(self) -> None:
        """``app.move-up`` / ``app.move-down`` and ``MainWindow`` reorder ``GtkBox`` children with undo/redo."""
        import gi

        gi.require_version('Adw', '1')
        gi.require_version('Gtk', '4.0')
        from gi.repository import Adw, Gtk
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        app = Application()
        win = MainWindow(on_state_changed=app.sync_actions)
        self._windows.append(win)
        app.window = win

        win.new_design(child_class='GtkBox')
        assert win.document is not None
        box_item = win.document.root.children[0]
        a = win.add_widget('GtkLabel', parent_uuid=box_item.uuid, properties={'label': 'A'}, obj_id='a')
        b = win.add_widget('GtkLabel', parent_uuid=box_item.uuid, properties={'label': 'B'}, obj_id='b')
        c = win.add_widget('GtkLabel', parent_uuid=box_item.uuid, properties={'label': 'C'}, obj_id='c')
        assert a is not None and b is not None and c is not None
        self.pump_events()

        move_up = app.lookup_action('move-up')
        move_down = app.lookup_action('move-down')
        assert move_up is not None and move_down is not None

        # Last child 'c' selected -> can move up, cannot move down
        self.assertTrue(move_up.get_enabled())
        self.assertFalse(move_down.get_enabled())

        # Move 'c' up -> [a, c, b]
        app.on_move_up_action()
        self.pump_events()
        self.assertEqual([child.id for child in box_item.children], ['a', 'c', 'b'])
        self.assertTrue(move_up.get_enabled())
        self.assertTrue(move_down.get_enabled())

        # Verify live Gtk.Box widget order matches model
        box_widget = win.design_canvas.get_widget(box_item.uuid)
        self.assertIsInstance(box_widget, Gtk.Box)
        live_labels: list[str] = []
        child_w = box_widget.get_first_child()
        while child_w is not None:
            if isinstance(child_w, Gtk.Label):
                live_labels.append(child_w.get_label())
            child_w = child_w.get_next_sibling()
        self.assertEqual(live_labels, ['A', 'C', 'B'])

        # Move 'c' up again -> [c, a, b]; now at top so move-up disabled
        app.on_move_up_action()
        self.pump_events()
        self.assertEqual([child.id for child in box_item.children], ['c', 'a', 'b'])
        self.assertFalse(move_up.get_enabled())
        self.assertTrue(move_down.get_enabled())

        # Move 'c' down -> [a, c, b]
        app.on_move_down_action()
        self.pump_events()
        self.assertEqual([child.id for child in box_item.children], ['a', 'c', 'b'])

        # Undo restores [c, a, b]; redo restores [a, c, b]
        win.undo()
        self.pump_events()
        self.assertEqual([child.id for child in box_item.children], ['c', 'a', 'b'])
        win.redo()
        self.pump_events()
        self.assertEqual([child.id for child in box_item.children], ['a', 'c', 'b'])

    def test_schema_version_compatible_with_gtk_builder_and_migrates_on_load(self) -> None:
        """Saved v1 ``.ui`` loads in ``Gtk.Builder`` + ``loader``; legacy GTK 3 migrates on load; future version errors cleanly."""
        import gi

        gi.require_version('Adw', '1')
        gi.require_version('Gtk', '4.0')
        from gi.repository import Adw, Gtk
        from gtkdm import loader
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow
        from gtkdm.editor.model import CURRENT_SCHEMA_VERSION

        Adw.init()
        reset_channel_factory()

        legacy_gtk3_ui = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk+" version="3.20"/>
  <requires lib="gtkdmplugin" version="0.0"/>
  <object class="GtkWindow">
    <property name="window-position">center</property>
    <property name="title">Legacy Display</property>
    <child>
      <object class="Layout" id="layout1">
        <property name="visible">True</property>
        <child>
          <object class="TextMonitor" id="mon1">
            <property name="channel">SIM:TEMP</property>
          </object>
          <packing>
            <property name="x">16</property>
            <property name="y">32</property>
          </packing>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        future_ui = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <requires lib="gtkdm" version="99.0"/>
  <object class="GtkWindow"/>
</interface>
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            legacy_path = Path(tmpdir) / 'legacy.ui'
            legacy_path.write_text(legacy_gtk3_ui, encoding='utf-8')
            saved_path = Path(tmpdir) / 'migrated.ui'
            future_path = Path(tmpdir) / 'future.ui'
            future_path.write_text(future_ui, encoding='utf-8')

            # 1. MainWindow loads legacy GTK 3 file, auto-migrates in memory, and renders on canvas
            win = MainWindow()
            self._windows.append(win)
            win.load_design(legacy_path)
            self.pump_events()
            assert win.document is not None
            self.assertTrue(win.document.migrated)
            self.assertEqual(win.document.source_schema_version, 0)
            self.assertEqual(win.document.schema_version, CURRENT_SCHEMA_VERSION)
            self.assertIsNotNone(win.root)

            # 2. Saving writes <requires lib="gtkdm" version="1.0" /> which Gtk.Builder & loader accept
            win.save_design(saved_path)
            saved_xml = saved_path.read_text(encoding='utf-8')
            self.assertIn(f'<requires lib="gtkdm" version="{CURRENT_SCHEMA_VERSION}.0" />', saved_xml)

            builder = Gtk.Builder()
            builder.add_from_string(saved_xml)
            self.assertIsNotNone(builder.get_object('mon1'))

            prepared = loader.prepare_window_display(saved_path)
            runtime_builder = Gtk.Builder()
            runtime_builder.add_from_string(prepared.xml)
            display_win = runtime_builder.get_object(prepared.object_id)
            self.assertIsNotNone(display_win)
            self._windows.append(display_win)

            # 3. Application._load_display catches UnsupportedSchemaVersionError cleanly
            app = Application()
            app.window = win
            errors: list[tuple[str, str]] = []
            app._present_error = lambda heading, body: errors.append((heading, body))  # type: ignore[method-assign]
            self.assertFalse(app._load_display(future_path))
            self.assertEqual(len(errors), 1)
            self.assertEqual(errors[0][0], 'Failed to Open Display')
            self.assertIn('99', errors[0][1])


class TestTicket88MainWindowAndTree(GtkTestCase):
    """Verify Ticket #88 tree sync, tree context menu, gallery switch, non-widget selection, and toasts."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_table_single_selection_select_uuid_and_pick_row_at(self) -> None:
        """``Table`` supports ``autoselect=False``, ``can_unselect=True``, suppressed ``select_uuid``, and hit-testing."""
        from gi.repository import Gtk
        from gtkdm.editor.projection import ItemRow
        from gtkdm.editor.widgets import table

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', properties={'label': 'Alpha'}, obj_id='lbl1')

        callbacks: list[str] = []
        view = Gtk.ColumnView()
        tree = table.Table(
            view,
            item_type=ItemRow,
            selectable=True,
            headers=False,
            selection_func=lambda _t, _m, _r, item: callbacks.append(item.uuid),
            columns={
                'name': table.Column(
                    title='Widget Hierarchy',
                    kind=table.WidgetTreeColumn,
                    field='object_class',
                    expand=True,
                ),
            },
        )
        self.assertIsInstance(tree.model, Gtk.SingleSelection)
        self.assertFalse(tree.model.get_autoselect())
        self.assertTrue(tree.model.get_can_unselect())

        for obj in doc.objects:
            tree.add_item(ItemRow.from_item(obj))

        host = self.mount_widget(view)
        host.set_default_size(300, 200)
        host.present()
        self.pump_events(150)

        # Programmatic select_uuid highlights row without firing selection_func
        self.assertTrue(tree.select_uuid(lbl.uuid))
        self.assertEqual(callbacks, [])
        selected_row = tree.model.get_selected_item()
        self.assertIsNotNone(selected_row)
        self.assertEqual(selected_row.get_item().uuid, lbl.uuid)

        # Clearing selection with None unselects cleanly without firing selection_func
        self.assertFalse(tree.select_uuid(None))
        self.assertEqual(tree.model.get_selected(), Gtk.INVALID_LIST_POSITION)
        self.assertEqual(callbacks, [])

        # Hit-testing a visible row (label or trailing blank cell area) returns its Gtk.TreeListRow
        row_at = tree.pick_row_at(20.0, 10.0)
        self.assertIsInstance(row_at, Gtk.TreeListRow)
        self.assertEqual(row_at.get_item().uuid, doc.root.uuid)
        blank_row_at = tree.pick_row_at(180.0, 10.0)
        self.assertIsInstance(blank_row_at, Gtk.TreeListRow)
        self.assertEqual(blank_row_at.get_item().uuid, doc.root.uuid)

    def test_main_window_toast_overlay_and_show_toast(self) -> None:
        """``MainWindow`` wraps its content in ``Adw.ToastOverlay`` and exposes ``show_toast``."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        win = MainWindow()
        self._windows.append(win)

        self.assertIsInstance(win.toast_overlay, Adw.ToastOverlay)
        self.assertIs(win.get_content(), win.toast_overlay)
        self.assertIsInstance(win.toast_overlay.get_child(), Adw.NavigationSplitView)

        toast = win.show_toast('Copied GtkLabel', timeout=5)
        self.assertIsInstance(toast, Adw.Toast)
        self.assertEqual(toast.get_title(), 'Copied GtkLabel')
        self.assertEqual(toast.get_timeout(), 5)

    def test_placeholder_selection_switches_utility_stack_to_gallery_and_stays(self) -> None:
        """Selecting a ``DesignPlaceholder`` switches ``utility_stack`` to Gallery and does not switch back."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gtk
        from gtkdm.editor.main_window import MainWindow
        from gtkdm.editor.widgets.placeholder import DesignPlaceholder

        Adw.init()
        win = MainWindow()
        self._windows.append(win)
        win.new_design(child_class='GtkGrid')
        win.present()
        self.pump_events(150)

        # Ensure sidebar starts on Widget Hierarchy page (not gallery)
        self.assertIsNot(win.utility_stack.get_visible_child(), win.gallery_view)

        grid_item = win.document.root.children[0]
        grid_w = win.design_canvas.get_widget(grid_item.uuid)
        assert isinstance(grid_w, Gtk.Grid)
        ph = grid_w.get_child_at(1, 0)
        assert isinstance(ph, DesignPlaceholder)

        win.design_canvas.select_widget(ph)
        self.assertIs(win.utility_stack.get_visible_child(), win.gallery_view)

        # Inserting a widget does NOT auto-switch away from Gallery
        created = win.add_widget('GtkLabel')
        self.assertIsNotNone(created)
        self.assertIs(win.utility_stack.get_visible_child(), win.gallery_view)

    def test_non_widget_tree_selection_sync_and_tree_context_menu(self) -> None:
        """Tree selection supports non-widget ``GObject``s, stays in sync, and opens context menu on right-click."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gtk
        from gtkdm.editor.main_window import MainWindow

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">100</property>
    <property name="value">25</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="box1">
        <child>
          <object class="GtkLabel" id="lbl1">
            <property name="label">Hello</property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        Adw.init()
        win = MainWindow()
        self._windows.append(win)
        with tempfile.TemporaryDirectory() as tmpdir:
            ui_path = Path(tmpdir) / 'with_adj.ui'
            ui_path.write_text(xml, encoding='utf-8')
            win.load_design(ui_path)
        win.present()
        self.pump_events(200)

        adj_item = win.document.get_item_by_id('adj1')
        lbl_item = win.document.get_item_by_id('lbl1')
        assert adj_item is not None and lbl_item is not None

        # 1. Right-click first visible row (adj1) selects it and opens context menu PopoverMenu
        popover = win.open_tree_context_menu(20.0, 10.0)
        self.assertIsInstance(popover, Gtk.PopoverMenu)
        self.assertIs(win._active_tree_popover, popover)
        self.assertEqual(win.design_canvas.selected_uuid, adj_item.uuid)
        self.assertEqual(win.inspector.object_id.get_text(), 'adj1')
        self.assertTrue(win.inspector.object_id.get_sensitive())
        selected_tree_row = win.document_tree.model.get_selected_item()
        self.assertIsNotNone(selected_tree_row)
        self.assertEqual(selected_tree_row.get_item().uuid, adj_item.uuid)

        # Closing popover clears _active_tree_popover and unparents it
        popover.popdown()
        self.pump_events(100)
        self.assertIsNone(win._active_tree_popover)
        self.assertIsNone(popover.get_parent())

        # 2. Canvas/programmatic selection syncs tree highlight to lbl1
        self.assertTrue(win.design_canvas.select_uuid(lbl_item.uuid))
        selected_tree_row = win.document_tree.model.get_selected_item()
        self.assertIsNotNone(selected_tree_row)
        self.assertEqual(selected_tree_row.get_item().uuid, lbl_item.uuid)

        # 3. _refresh_document_tree() preserves selected highlight
        win._refresh_document_tree()
        selected_tree_row = win.document_tree.model.get_selected_item()
        self.assertIsNotNone(selected_tree_row)
        self.assertEqual(selected_tree_row.get_item().uuid, lbl_item.uuid)


class TestTicket89DuplicateAndGuards(GtkTestCase):
    """Verify Ticket #89 Duplicate end-to-end, action enablement, undo/redo hints, and focus guards."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def _make_app_window(self, xml: str | None = None):
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        app = Application()
        win = MainWindow(application=app, on_state_changed=app.sync_actions)
        app.window = win
        self._windows.append(win)
        if xml is not None:
            with tempfile.TemporaryDirectory() as tmpdir:
                ui_path = Path(tmpdir) / 'design.ui'
                ui_path.write_text(xml, encoding='utf-8')
                win.load_design(ui_path)
        else:
            win.new_design(child_class='GtkBox')
        win.present()
        app.sync_actions()
        self.pump_events(150)
        return app, win

    def test_duplicate_subtree_flushes_inspector_and_honors_undo_redo_hints(self) -> None:
        """``duplicate_selected`` flushes pending ID edit, clones with remapped refs, and hints undo/redo."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="root_box">
        <child>
          <object class="GtkBox" id="card">
            <child>
              <object class="GtkEntry" id="entry_1"/>
            </child>
            <child>
              <object class="GtkLabel" id="lbl">
                <property name="mnemonic-widget">entry_1</property>
                <property name="label">Name</property>
              </object>
            </child>
          </object>
        </child>
        <child>
          <object class="GtkLabel" id="after"/>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        app, win = self._make_app_window(xml)
        card = win.document.get_item_by_id('card')
        root_box = win.document.get_item_by_id('root_box')
        assert card is not None and root_box is not None

        win.design_canvas.select_uuid(card.uuid)
        self.pump_events(100)

        # Pending Inspector flush must run before cloning; test both flush() call and committed ID
        flushed: list[bool] = []
        orig_flush = win.inspector.flush

        def _spy_flush() -> None:
            flushed.append(True)
            orig_flush()

        win.inspector.flush = _spy_flush  # type: ignore[method-assign]
        win.inspector.object_id.set_text('panel')
        win.inspector.object_id.emit('apply')
        flushed.clear()

        dup = win.duplicate_selected()
        self.assertTrue(flushed, 'duplicate_selected must call inspector.flush()')
        self.assertIsNotNone(dup)
        assert dup is not None

        # Source got rename; clone suffixed and inserted at index 1
        self.assertEqual(card.id, 'panel')
        self.assertEqual(dup.id, 'panel_1')
        self.assertEqual(root_box.children[1].uuid, dup.uuid)
        self.assertEqual(win.design_canvas.selected_uuid, dup.uuid)

        # Internal mnemonic-widget remapped to cloned entry_2
        dup_entry, dup_lbl = dup.children
        self.assertEqual(dup_entry.id, 'entry_2')
        self.assertEqual(dup_lbl.properties['mnemonic-widget'], 'entry_2')

        # Undo removes duplicate and restores selection to original card
        self.assertTrue(win.undo())
        self.assertIsNone(win.document.get_item(dup.uuid))
        self.assertEqual(win.design_canvas.selected_uuid, card.uuid)

        # Redo re-inserts exact instance and re-selects duplicate
        self.assertTrue(win.redo())
        self.assertIs(root_box.children[1], dup)
        self.assertEqual(win.design_canvas.selected_uuid, dup.uuid)

        # Duplicate accelerator registered
        self.assertEqual(app.get_accels_for_action('app.duplicate'), ['<Control>d'])

    def test_duplicate_top_level_sibling_and_enablement_matrix(self) -> None:
        """``app.duplicate`` enables for non-root top-level siblings and disables for protected/full targets."""
        from gi.repository import Gtk
        from gtkdm.editor.widgets.placeholder import DesignPlaceholder

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">10</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="box1">
        <child>
          <object class="GtkFrame" id="frm">
            <child>
              <object class="GtkLabel" id="only_child">
                <property name="label">Full</property>
              </object>
            </child>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        app, win = self._make_app_window(xml)
        dup_action = app.lookup_action('duplicate')
        self.assertIsNotNone(dup_action)
        assert dup_action is not None

        adj = win.document.get_item_by_id('adj1')
        only_child = win.document.get_item_by_id('only_child')
        box = win.document.get_item_by_id('box1')
        assert adj is not None and only_child is not None and box is not None

        # Empty selection -> disabled
        win.design_canvas.clear_selection()
        self.assertFalse(dup_action.get_enabled())

        # Document.root -> disabled
        win.design_canvas.select_uuid(win.document.root.uuid)
        self.assertFalse(dup_action.get_enabled())

        # Child of full GtkFrame -> disabled
        win.design_canvas.select_uuid(only_child.uuid)
        self.assertFalse(dup_action.get_enabled())

        # DesignPlaceholder -> disabled (empty_box emits DEFAULT_LINEAR_SLOTS placeholders)
        empty_box = win.add_widget('GtkBox', parent_uuid=box.uuid, obj_id='empty_box')
        assert empty_box is not None
        box_w = win.design_canvas.get_widget(empty_box.uuid)
        assert isinstance(box_w, Gtk.Box)
        child_w = box_w.get_first_child()
        placeholder = None
        while child_w is not None:
            if isinstance(child_w, DesignPlaceholder):
                placeholder = child_w
                break
            child_w = child_w.get_next_sibling()
        self.assertIsNotNone(placeholder)
        win.design_canvas.select_widget(placeholder)
        self.assertFalse(dup_action.get_enabled())

        # Non-root top-level sibling GtkAdjustment -> enabled & duplicates in place
        win.design_canvas.select_uuid(adj.uuid)
        # Programmatic select_uuid does not steal GTK focus from Gallery's SearchEntry
        win.set_focus(None)
        self.pump_events(50)
        self.assertTrue(dup_action.get_enabled())
        self.assertFalse(win.is_text_input_focused())

        dup_action.activate(None)
        self.assertEqual(len(win.document.objects), 3)
        dup_adj = win.document.objects[1]
        self.assertEqual(dup_adj.object_class, 'GtkAdjustment')
        self.assertEqual(dup_adj.id, 'adj1_1')
        self.assertEqual(win.design_canvas.selected_uuid, dup_adj.uuid)

        self.assertTrue(win.undo())
        self.assertEqual([o.uuid for o in win.document.objects], [adj.uuid, win.document.root.uuid])
        self.assertEqual(win.design_canvas.selected_uuid, adj.uuid)

        self.assertTrue(win.redo())
        self.assertEqual(win.design_canvas.selected_uuid, dup_adj.uuid)

    def test_focus_guard_blocks_ctrl_d_in_inputs_popovers_and_dialogs(self) -> None:
        """``app.duplicate`` is ignored when focus is in an entry, text view, popover, or modal dialog."""
        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw, Gtk

        app, win = self._make_app_window()
        box = win.document.root.children[0]
        lbl = win.add_widget('GtkLabel', parent_uuid=box.uuid, properties={'label': 'Item'}, obj_id='item1')
        assert lbl is not None
        win.design_canvas.select_uuid(lbl.uuid)
        self.pump_events(100)

        dup_action = app.lookup_action('duplicate')
        assert dup_action is not None

        # 1. Focus inside Inspector Adw.EntryRow (object_id) blocks duplicate
        win.inspector.object_id.grab_focus()
        self.pump_events(50)
        self.assertTrue(win.is_text_input_focused())
        dup_action.activate(None)
        self.assertEqual(len(box.children), 1)

        # 2. Context menu open allows duplicate even while focus was in EntryRow
        popover = win.open_tree_context_menu(20.0, 10.0)
        self.pump_events(50)
        self.assertTrue(win.is_context_menu_open())
        self.assertFalse(win.is_text_input_focused())
        popover.popdown()
        self.pump_events(100)

        # Re-select lbl cleanly
        win.design_canvas.select_uuid(lbl.uuid)
        self.pump_events(50)

        # 3. Focus inside Gtk.TextView blocks duplicate
        tv = Gtk.TextView()
        tv_win = Gtk.Box()
        win.utility_stack.add_named(tv_win, 'tv_test')
        tv_win.append(tv)
        win.utility_stack.set_visible_child(tv_win)
        tv.grab_focus()
        self.pump_events(50)
        self.assertTrue(win.is_text_input_focused())
        dup_action.activate(None)
        self.assertEqual(len(box.children), 1)
        win.utility_stack.set_visible_child(win.gallery_view)

        # 4. Open menu_button popover blocks duplicate
        win.design_canvas.select_uuid(lbl.uuid)
        win.menu_button.popup()
        self.pump_events(50)
        self.assertTrue(win.is_text_input_focused())
        dup_action.activate(None)
        self.assertEqual(len(box.children), 1)
        win.menu_button.popdown()
        self.pump_events(100)

        # 5. Open modal Adw.AlertDialog blocks duplicate
        dialog = Adw.AlertDialog.new('Confirm', 'Test')
        dialog.add_response('ok', 'OK')
        dialog.present(win)
        self.pump_events(100)
        self.assertTrue(win.is_text_input_focused())
        dup_action.activate(None)
        self.assertEqual(len(box.children), 1)
        dialog.force_close()
        self.pump_events(100)

        # 6. Once focus leaves text inputs and overlays are closed, app.duplicate works
        win.design_canvas.select_uuid(lbl.uuid)
        self.pump_events(50)
        self.assertFalse(win.is_text_input_focused())
        dup_action.activate(None)
        self.assertEqual(len(box.children), 2)

    def test_top_level_sibling_projection_popover_menu_and_standalone_widget(self) -> None:
        """``CanvasProjection`` wraps popovers/standalone widgets cleanly and omits non-widget GObjects."""
        from gi.repository import Gtk
        from gtkdm.editor.projection import CanvasProjection
        from gtkdm.editor.widgets.window import SiblingFrame
        from gtkdm.widgets import DisplayMenu

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1"/>
  <object class="DisplayMenu" id="menu1">
    <child>
      <object class="GtkBox" id="menu_box"/>
    </child>
  </object>
  <object class="GtkPopoverMenu" id="popmenu1"/>
  <object class="GtkBox" id="standalone_box">
    <child>
      <object class="GtkLabel" id="standalone_lbl">
        <property name="label">Standalone</property>
      </object>
    </child>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="Layout"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        adj = doc.get_item_by_id('adj1')
        menu = doc.get_item_by_id('menu1')
        menu_box = doc.get_item_by_id('menu_box')
        popmenu = doc.get_item_by_id('popmenu1')
        standalone = doc.get_item_by_id('standalone_box')
        standalone_lbl = doc.get_item_by_id('standalone_lbl')
        assert adj and menu and menu_box and popmenu and standalone and standalone_lbl

        proj = CanvasProjection.from_document(doc)

        # Non-widget GObject stays off-canvas
        self.assertNotIn(adj.uuid, proj.sibling_frames)
        self.assertIsNone(proj.get_canvas_widget(adj.uuid))
        self.assertIsInstance(proj.get_widget(adj.uuid), Gtk.Adjustment)

        # DisplayMenu wrapped in SiblingFrame while get_widget() returns live DisplayMenu
        self.assertIn(menu.uuid, proj.sibling_frames)
        self.assertIsInstance(proj.sibling_frames[menu.uuid], SiblingFrame)
        self.assertIsInstance(proj.get_widget(menu.uuid), DisplayMenu)
        self.assertIs(proj.get_canvas_widget(menu.uuid), proj.sibling_frames[menu.uuid])
        self.assertEqual(proj.resolve_item_uuid(proj.sibling_frames[menu.uuid]), menu.uuid)
        self.assertEqual(proj.resolve_item_uuid(proj.get_widget(menu_box.uuid)), menu_box.uuid)

        # GtkPopoverMenu gets a SiblingFrame without detaching its internal ScrolledWindow
        self.assertIn(popmenu.uuid, proj.sibling_frames)
        pm_obj = proj.get_widget(popmenu.uuid)
        assert isinstance(pm_obj, Gtk.PopoverMenu)
        self.assertIsNotNone(pm_obj.get_child())

        # Standalone GtkBox wrapped cleanly without duplicate selection-chain entries
        self.assertIn(standalone.uuid, proj.sibling_frames)
        sb_frame = proj.sibling_frames[standalone.uuid]
        self.assertIs(sb_frame.get_child(), proj.get_widget(standalone.uuid))

    def test_add_display_menu_rename_header_children_undo_redo_and_duplicate(self) -> None:
        """Adding ``DisplayMenu`` creates a canvas sibling with live ID rename, children, undo/redo, duplicate, delete."""
        from gtkdm.editor.widgets.window import SiblingFrame
        from gtkdm.widgets import DisplayMenu

        _app, win = self._make_app_window()
        win.new_design()
        self.pump_events(100)

        # 1. Add DisplayMenu -> routed to top-level sibling and mounted in SiblingFrame
        menu_item = win.add_widget('DisplayMenu', obj_id='menu_a')
        assert menu_item is not None
        self.assertIsNone(menu_item.parent)
        self.assertIn(menu_item, win.document.objects)
        self.assertIn(menu_item.uuid, win.design_canvas.sibling_frames)
        frame = win.design_canvas.sibling_frames[menu_item.uuid]
        self.assertIsInstance(frame, SiblingFrame)
        self.assertIs(win.design_canvas.selected_widget, frame)
        self.assertIsInstance(win.inspector._widget, DisplayMenu)

        # 2. Renaming XML ID rebuilds top-level sibling and updates SiblingFrame header
        win.object_id.set_text('menu_renamed')
        win.object_id.emit('apply')
        self.assertEqual(menu_item.id, 'menu_renamed')
        frame = win.design_canvas.sibling_frames[menu_item.uuid]
        self.assertEqual(frame.item_id, 'menu_renamed')
        self.assertEqual(frame._id_label.get_text(), 'menu_renamed')

        # 3. Adding child GtkBox inside DisplayMenu populates the SiblingFrame
        box_item = win.add_widget('GtkBox', parent_uuid=menu_item.uuid, obj_id='menu_box')
        assert box_item is not None
        self.assertIs(win.design_canvas.sibling_frames[menu_item.uuid].get_child(), win.design_canvas.get_widget(box_item.uuid))

        # 4. Duplicate and delete DisplayMenu with undo/redo
        win.design_canvas.select_uuid(menu_item.uuid)
        dup = win.duplicate_selected()
        assert dup is not None
        self.assertIsNone(dup.parent)
        self.assertIn(dup.uuid, win.design_canvas.sibling_frames)
        self.assertTrue(win.delete_selected())
        self.assertNotIn(dup.uuid, win.design_canvas.sibling_frames)
        self.assertTrue(win.undo())
        self.assertIn(dup.uuid, win.design_canvas.sibling_frames)
        self.assertTrue(win.undo())
        self.assertNotIn(dup.uuid, win.design_canvas.sibling_frames)
        self.assertTrue(win.redo())
        self.assertIn(dup.uuid, win.design_canvas.sibling_frames)


if __name__ == '__main__':
    unittest.main()
