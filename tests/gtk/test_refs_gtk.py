"""Tier 2 GTK 4 tests for GType compatibility, safe GtkSizeGroup projection, palette creation, introspection, and ref-hover."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import Adw, Gtk  # noqa: E402

from gtkdm.channels import reset_channel_factory  # noqa: E402
from gtkdm.editor.model import (  # noqa: E402
    Document,
    REF_HOVER_CSS_CLASS,
)
from gtkdm.editor.projection import CanvasProjection  # noqa: E402
from gtkdm.editor.widgets.window import SiblingFrame  # noqa: E402
from tests.gtk.harness import GtkTestCase  # noqa: E402


class TestGtkTypeSeamAndSafeProjection(GtkTestCase):
    """Verify ``gtk_is_compatible``, ``gtk_is_widget``, safe projection, and ``.blp`` round-trip."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_gtk_is_compatible_and_is_widget_resolve_lazy_types(self) -> None:
        """Lazy unregistered GTK/Adw/GtkDM classes resolve without ``RuntimeError``; unknown return ``False``."""
        from gtkdm.editor.projection import gtk_is_compatible, gtk_is_widget

        # Lazy unregistered GTK/Adw widget & object types
        self.assertTrue(gtk_is_compatible('GtkLabel', 'GtkWidget'))
        self.assertTrue(gtk_is_compatible('GtkToggleButton', 'GtkButton'))
        self.assertTrue(gtk_is_compatible('GtkCheckButton', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkToggleButton', 'GtkCheckButton'))
        self.assertTrue(gtk_is_compatible('GtkEntryBuffer', 'GObject'))
        self.assertTrue(gtk_is_compatible('GtkSizeGroup', 'GObject'))
        self.assertTrue(gtk_is_compatible('AdwWindow', 'GtkWindow'))

        # GtkDM custom widgets
        self.assertTrue(gtk_is_compatible('DisplayMenu', 'GtkPopover'))
        self.assertTrue(gtk_is_compatible('TextMonitor', 'GtkWidget'))
        self.assertTrue(gtk_is_compatible('DisplayFrame', 'GtkWidget'))

        # Incompatible / non-widget checks
        self.assertFalse(gtk_is_compatible('GtkSizeGroup', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkAdjustment', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkTextBuffer', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkEntryBuffer', 'GtkTextBuffer'))
        self.assertTrue(gtk_is_widget('GtkLabel'))
        self.assertTrue(gtk_is_widget('DisplayMenu'))
        self.assertTrue(gtk_is_widget('TextMonitor'))
        self.assertFalse(gtk_is_widget('GtkSizeGroup'))
        self.assertFalse(gtk_is_widget('GtkAdjustment'))
        self.assertFalse(gtk_is_widget('GtkTextBuffer'))

        # Unknown / empty class names return False cleanly
        self.assertFalse(gtk_is_compatible('NoSuchWidgetXYZ', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkLabel', 'NoSuchBaseXYZ'))
        self.assertFalse(gtk_is_compatible('', 'GtkWidget'))
        self.assertFalse(gtk_is_compatible('GtkLabel', ''))
        self.assertFalse(gtk_is_widget('NoSuchWidgetXYZ'))

    def test_projection_handles_dangling_refs_and_non_widget_size_group_entries(self) -> None:
        """``CanvasProjection.from_document()`` strips dangling/non-widget refs without mutating model."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkSizeGroup" id="sg1">
    <property name="mode">horizontal</property>
    <widgets>
      <widget name="lbl1"/>
      <widget name="missing_widget"/>
      <widget name="adj1"/>
      <widget name="sg1"/>
    </widgets>
  </object>
  <object class="GtkAdjustment" id="adj1"/>
  <object class="GtkWindow" id="win1">
    <child>
      <object class="GtkBox" id="box1">
        <child>
          <object class="GtkLabel" id="lbl1">
            <property name="label">Hello</property>
            <property name="mnemonic-widget">no_such_target</property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        proj = CanvasProjection.from_document(doc)

        sg_item = doc.get_item_by_id('sg1')
        lbl_item = doc.get_item_by_id('lbl1')
        self.assertIsNotNone(sg_item)
        self.assertIsNotNone(lbl_item)

        sg_live = proj.get_widget(sg_item.uuid)
        lbl_live = proj.get_widget(lbl_item.uuid)
        self.assertIsInstance(sg_live, Gtk.SizeGroup)
        self.assertEqual(sg_live.get_mode(), Gtk.SizeGroupMode.HORIZONTAL)
        self.assertEqual(sg_live.get_widgets(), [lbl_live])

        # Model retains the original dangling/non-widget refs for inspector warning display
        self.assertEqual(sg_item.size_group_widgets, ['lbl1', 'missing_widget', 'adj1', 'sg1'])
        self.assertEqual(lbl_item.properties.get('mnemonic-widget'), 'no_such_target')

    @unittest.skipUnless(shutil.which('blueprint-compiler'), 'blueprint-compiler not installed')
    def test_blueprint_round_trip_size_group_widgets(self) -> None:
        """``.blp`` compile/decompile round-trip preserves ``GtkSizeGroup`` ``<widgets>``."""
        blp = """using Gtk 4.0;

SizeGroup sg1 {
  mode: horizontal;

  widgets [
    lbl1,
    lbl2,
  ]
}

Window win1 {
  Box box1 {
    Label lbl1 {
      label: "One";
    }

    Label lbl2 {
      label: "Two";
    }
  }
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            blp_path = Path(tmpdir) / 'sample.blp'
            blp_path.write_text(blp, encoding='utf-8')
            doc = Document.from_file(blp_path)
            sg_item = doc.get_item_by_id('sg1')
            self.assertIsNotNone(sg_item)
            self.assertEqual(sg_item.size_group_widgets, ['lbl1', 'lbl2'])

            out_path = Path(tmpdir) / 'roundtrip.blp'
            doc.save_to_file(out_path)
            text = out_path.read_text(encoding='utf-8')
            self.assertIn('SizeGroup sg1', text)
            self.assertIn('lbl1', text)
            self.assertIn('lbl2', text)

            reloaded = Document.from_file(out_path)
            sg2 = reloaded.get_item_by_id('sg1')
            self.assertIsNotNone(sg2)
            self.assertEqual(sg2.size_group_widgets, ['lbl1', 'lbl2'])

    def test_display_menu_sibling_frame_stays_intact_when_bound(self) -> None:
        """``DisplayMenu`` remains wrapped in a ``SiblingFrame`` when bound by ``MenuButton.menu``."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="DisplayMenu" id="menu1">
    <child>
      <object class="DisplayMenuItem" id="mi1">
        <property name="label">Item 1</property>
      </object>
    </child>
  </object>
  <object class="GtkWindow" id="win1">
    <child>
      <object class="GtkBox">
        <child>
          <object class="MenuButton" id="mb1">
            <property name="menu">menu1</property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        proj = CanvasProjection.from_document(doc)
        menu_item = doc.get_item_by_id('menu1')
        mb_item = doc.get_item_by_id('mb1')
        self.assertIsNotNone(menu_item)
        self.assertIsNotNone(mb_item)

        frame = proj.get_canvas_widget(menu_item.uuid)
        self.assertIsInstance(frame, SiblingFrame)
        self.assertIn(menu_item.uuid, proj.sibling_frames)
        self.assertIs(proj.get_widget(mb_item.uuid).get_property('menu'), proj.get_widget(menu_item.uuid))


class TestCorePaletteAndNonWidgetCreation(GtkTestCase):
    """Verify ``Core GTK 4`` non-widget siblings, auto-ID, hierarchy switch, and undo/redo."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_core_palette_includes_size_group_adjustment_text_buffer(self) -> None:
        """``CORE_GTK_PALETTE`` exposes ``SizeGroup``, ``Adjustment``, and ``TextBuffer``."""
        from gtkdm.editor.widgets.editors.gallery import CORE_GTK_PALETTE, get_widget_store

        for name in ('SizeGroup', 'Adjustment', 'TextBuffer'):
            self.assertIn(name, CORE_GTK_PALETTE)
        store = get_widget_store()
        gtk_names = {
            store.get_item(i).name
            for i in range(store.get_n_items())
            if store.get_item(i).context == 'gtk'
        }
        for name in ('SizeGroup', 'Adjustment', 'TextBuffer'):
            self.assertIn(f'Gtk.{name}', gtk_names)

    def test_main_window_creates_non_widget_siblings_with_auto_id_and_switches_tree(self) -> None:
        """Adding ``GtkSizeGroup``/``GtkAdjustment``/``GtkTextBuffer`` auto-IDs, switches stack, and undoes cleanly."""
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        win = MainWindow()
        self._windows.append(win)
        win.new_design()
        initial_sel = win.design_canvas.selected_uuid

        for cls_name, expected_id in (
            ('GtkSizeGroup', 'size_group_1'),
            ('GtkAdjustment', 'adjustment_1'),
            ('GtkTextBuffer', 'text_buffer_1'),
        ):
            with self.subTest(object_class=cls_name):
                win.utility_stack.set_visible_child(win.gallery_view)
                prev_sel = win.design_canvas.selected_uuid
                item = win.add_widget(cls_name)
                self.pump_events()
                self.assertIsNotNone(item)
                self.assertIsNone(item.parent)
                self.assertEqual(item.id, expected_id)
                self.assertEqual(item.properties, {})
                self.assertIsNone(win.design_canvas.projection.get_canvas_widget(item.uuid))
                # Left stack switched to Widget Hierarchy
                self.assertIs(win.utility_stack.get_visible_child(), win.widgets_view.get_child())
                # Right inspector populated for the newly selected item
                self.assertEqual(win.inspector._item.uuid, item.uuid)
                self.assertEqual(win.object_id.get_text(), expected_id)

                # Undo restores previous selection and removes item
                self.assertTrue(win.undo())
                self.assertIsNone(win.document.get_item(item.uuid))
                self.assertEqual(win.design_canvas.selected_uuid, prev_sel)

                # Redo re-inserts and re-selects item with the same auto-ID
                self.assertTrue(win.redo())
                restored = win.document.get_item(item.uuid)
                self.assertIsNotNone(restored)
                self.assertEqual(restored.id, expected_id)
                self.assertEqual(win.design_canvas.selected_uuid, item.uuid)

        self.assertIsNotNone(initial_sel)

        # Adding DisplayMenu keeps empty ID unchanged (visual sibling)
        dm = win.add_widget('DisplayMenu')
        self.assertIsNotNone(dm)
        self.assertEqual(dm.id, '')
        self.assertIsInstance(win.design_canvas.projection.get_canvas_widget(dm.uuid), SiblingFrame)


class TestIntrospectionAndInspectorHooks(GtkTestCase):
    """Verify write-only ``group``, synthetic ``GtkSizeGroup.widgets``, and ``PropertyInspector`` host hooks."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_introspect_surfaces_write_only_group_without_warnings(self) -> None:
        """``introspect_properties()`` surfaces write-only ``group`` on ``CheckControl``/``GtkCheckButton``/``GtkToggleButton``."""
        from gtkdm import widgets as gtkdm_widgets
        from gtkdm.editor.inspector.core import PropertyKind
        from gtkdm.editor.inspector.view import introspect_properties

        doc = Document.new_empty()
        layout = doc.root.children[0]

        for cls_name, factory in (
            ('CheckControl', lambda: gtkdm_widgets.CheckControl()),
            ('GtkCheckButton', lambda: Gtk.CheckButton()),
            ('GtkToggleButton', lambda: Gtk.ToggleButton()),
        ):
            with self.subTest(object_class=cls_name):
                item = doc.add_child(layout.uuid, cls_name, properties={'group': 'grp_ref'})
                live = factory()
                rows = introspect_properties(live, item, group=False)
                group_rows = [r for r in rows if r.descriptor is not None and r.descriptor.name == 'group']
                self.assertEqual(len(group_rows), 1)
                row = group_rows[0]
                self.assertEqual(row.descriptor.kind, PropertyKind.WIDGET_REF)
                self.assertEqual(row.descriptor.param_type_name, 'GParamObject')
                self.assertEqual(row.value, 'grp_ref')
                self.assertFalse(row.is_default)

                # Underscore key in item.properties is also read without calling obj.get_property()
                item_us = doc.add_child(layout.uuid, cls_name, properties={'mnemonic_widget': 'lbl_1'})
                if cls_name == 'GtkCheckButton':
                    # Also verify unset group is default with empty value
                    unset_item = doc.add_child(layout.uuid, cls_name)
                    unset_rows = introspect_properties(live, unset_item, group=False)
                    unset_grp = next(r for r in unset_rows if r.descriptor.name == 'group')
                    self.assertEqual(unset_grp.value, '')
                    self.assertTrue(unset_grp.is_default)
                self.assertIsNotNone(item_us)

        # Also verify hyphen/underscore lookup on readable WIDGET_REF (mnemonic-widget)
        lbl_item = doc.add_child(layout.uuid, 'GtkLabel', properties={'mnemonic_widget': 'target_entry'})
        lbl_rows = introspect_properties(Gtk.Label(), lbl_item, group=False)
        mnem = next(r for r in lbl_rows if r.descriptor.name == 'mnemonic-widget')
        self.assertEqual(mnem.value, 'target_entry')
        self.assertFalse(mnem.is_default)

    def test_introspect_injects_synthetic_size_group_widgets_row(self) -> None:
        """``GtkSizeGroup`` exposes ``[mode, widgets]`` under ``'Gtk.SizeGroup'`` group."""
        from gtkdm.editor.inspector.core import (
            PropertyKind,
            SYNTHETIC_WIDGET_LIST_PARAM_TYPE,
        )
        from gtkdm.editor.inspector.view import introspect_properties

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkSizeGroup" id="sg1">
    <property name="mode">horizontal</property>
    <widgets>
      <widget name="lbl1"/>
      <widget name="lbl2"/>
    </widgets>
  </object>
  <object class="GtkWindow" id="win1">
    <child>
      <object class="GtkBox">
        <child><object class="GtkLabel" id="lbl1"/></child>
        <child><object class="GtkLabel" id="lbl2"/></child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        sg_item = doc.get_item_by_id('sg1')
        sg_obj = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)

        groups = introspect_properties(sg_obj, sg_item, group=True)
        sg_group = next((g for g in groups if g.group_name == 'Gtk.SizeGroup'), None)
        self.assertIsNotNone(sg_group)
        self.assertEqual([r.descriptor.name for r in sg_group.children], ['mode', 'widgets'])
        widgets_row = sg_group.children[1]
        self.assertEqual(widgets_row.descriptor.kind, PropertyKind.WIDGET_REF)
        self.assertEqual(widgets_row.descriptor.param_type_name, SYNTHETIC_WIDGET_LIST_PARAM_TYPE)
        self.assertEqual(widgets_row.descriptor.value_type_name, 'GtkWidget')
        self.assertEqual(widgets_row.descriptor.owner_class, 'GtkSizeGroup')
        self.assertEqual(widgets_row.value, ['lbl1', 'lbl2'])
        self.assertFalse(widgets_row.is_default)

        # Empty size_group_widgets reports is_default=True
        doc.set_size_group_widgets(sg_item.uuid, [])
        groups_empty = introspect_properties(sg_obj, sg_item, group=True)
        sg_group_empty = next(g for g in groups_empty if g.group_name == 'Gtk.SizeGroup')
        self.assertEqual(sg_group_empty.children[1].value, [])
        self.assertTrue(sg_group_empty.children[1].is_default)

    def test_inspector_active_popover_tracking_and_set_id_command_routing(self) -> None:
        """``PropertyInspector`` tracks ``active_popover``, clears hover on close, and routes ref/top-level ``SetIdCommand``."""
        from gtkdm.editor.inspector import MutationKind, PropertyInspector
        from gtkdm.editor.model import Item, _new_uuid
        from gtkdm.editor.model.commands import InsertSubtreeCommand, SetIdCommand

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')
        sg = Item(uuid=_new_uuid(), object_class='GtkSizeGroup', id='sg1')
        doc.commands.push(InsertSubtreeCommand(doc, sg, parent_uuid=None))
        doc.set_size_group_widgets(sg.uuid, ['lbl1'])

        prop_view = Gtk.ColumnView()
        layout_view = Gtk.ColumnView()
        obj_id_row = Adw.EntryRow()
        mutations: list[MutationKind] = []
        committed: list[tuple[object, str]] = []
        hovers: list[str | None] = []

        def _fake_commit(cmd: object, prefix: str) -> bool:
            committed.append((cmd, prefix))
            cmd.execute()
            doc.commands.record_executed(cmd)
            return True

        inspector = PropertyInspector(
            prop_view,
            layout_view,
            obj_id_row,
            on_mutation=mutations.append,
            on_commit_command=_fake_commit,
            on_hover_candidate=hovers.append,
        )

        # Active popover tracking & teardown
        host = Gtk.Button()
        self.mount_widget(host)
        pop = Gtk.Popover()
        pop.set_parent(host)
        pop.popup()
        self.pump_events()
        inspector.active_popover = pop
        self.assertTrue(inspector.has_active_popover())
        inspector.close_active_popover()
        self.assertFalse(inspector.has_active_popover())
        self.assertIsNone(inspector.active_popover)
        self.assertIsNone(pop.get_parent())
        self.assertEqual(hovers[-1], None)

        # Renaming referenced item routes SetIdCommand through on_commit_command
        inspector.inspect(doc, lbl, Gtk.Label())
        obj_id_row.set_text('lbl_renamed')
        obj_id_row.emit('apply')
        self.assertEqual(len(committed), 1)
        self.assertIsInstance(committed[0][0], SetIdCommand)
        self.assertEqual(sg.size_group_widgets, ['lbl_renamed'])

        # Renaming top-level sibling also routes through on_commit_command
        inspector.inspect(doc, sg, Gtk.SizeGroup())
        obj_id_row.set_text('sg_renamed')
        obj_id_row.emit('apply')
        self.assertEqual(len(committed), 2)
        self.assertIsInstance(committed[1][0], SetIdCommand)

        # Without on_commit_command, SetIdCommand emits MutationKind.REBUILD when refs_affected
        standalone_mutations: list[MutationKind] = []
        standalone = PropertyInspector(
            Gtk.ColumnView(),
            Gtk.ColumnView(),
            Adw.EntryRow(),
            on_mutation=standalone_mutations.append,
        )
        standalone.inspect(doc, lbl, Gtk.Label())
        standalone.object_id.set_text('lbl_again')
        standalone.object_id.emit('apply')
        self.assertEqual(standalone_mutations, [MutationKind.REBUILD])

        # Invalid whitespace ID sets .error without invoking on_commit_command
        inspector.inspect(doc, lbl, Gtk.Label())
        obj_id_row.set_text('bad id')
        obj_id_row.emit('apply')
        self.assertTrue(obj_id_row.has_css_class('error'))
        self.assertEqual(len(committed), 2)


class TestCanvasRefHoverAndMainWindowWiring(GtkTestCase):
    """Verify ``DesignCanvas.set_ref_hover()``, CSS rules, and ``MainWindow`` host wiring."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_set_ref_hover_highlights_widgets_and_sibling_frames_and_clears(self) -> None:
        """``set_ref_hover()`` highlights tree widgets and ``SiblingFrame``s, no-ops on non-widgets, and auto-clears."""
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        win = MainWindow()
        self._windows.append(win)
        win.new_design(child_class='GtkBox')
        box = win.document.root.children[0]
        lbl_a = win.document.add_child(box.uuid, 'GtkLabel', obj_id='lbl_a', properties={'label': 'A'})
        lbl_b = win.document.add_child(box.uuid, 'GtkLabel', obj_id='lbl_b', properties={'label': 'B'})
        dm = win.add_widget('DisplayMenu', obj_id='menu1')
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        win.rebuild_canvas()

        wa = win.design_canvas.projection.get_canvas_widget(lbl_a.uuid)
        wb = win.design_canvas.projection.get_canvas_widget(lbl_b.uuid)
        frame = win.design_canvas.projection.get_canvas_widget(dm.uuid)
        self.assertIsInstance(wa, Gtk.Widget)
        self.assertIsInstance(wb, Gtk.Widget)
        self.assertIsInstance(frame, SiblingFrame)

        # Hover regular widget
        win.design_canvas.set_ref_hover(lbl_a.uuid)
        self.assertTrue(wa.has_css_class(REF_HOVER_CSS_CLASS))
        self.assertFalse(wb.has_css_class(REF_HOVER_CSS_CLASS))

        # Move hover to another widget clears prior
        win.design_canvas.set_ref_hover(lbl_b.uuid)
        self.assertFalse(wa.has_css_class(REF_HOVER_CSS_CLASS))
        self.assertTrue(wb.has_css_class(REF_HOVER_CSS_CLASS))

        # Hover DisplayMenu highlights its SiblingFrame
        win.design_canvas.set_ref_hover(dm.uuid)
        self.assertFalse(wb.has_css_class(REF_HOVER_CSS_CLASS))
        self.assertTrue(frame.has_css_class(REF_HOVER_CSS_CLASS))

        # Hover non-widget sibling is a clean no-op and clears prior highlight
        win.design_canvas.set_ref_hover(sg.uuid)
        self.assertFalse(frame.has_css_class(REF_HOVER_CSS_CLASS))

        # Re-apply and verify never serialized in to_xml()
        win.design_canvas.set_ref_hover(lbl_a.uuid)
        self.assertTrue(wa.has_css_class(REF_HOVER_CSS_CLASS))
        self.assertNotIn(REF_HOVER_CSS_CLASS, win.document.to_xml_string())

        # Clear selection clears hover
        win.design_canvas.clear_selection()
        self.assertFalse(wa.has_css_class(REF_HOVER_CSS_CLASS))

        # Rebuild clears hover
        win.design_canvas.set_ref_hover(lbl_a.uuid)
        self.assertTrue(wa.has_css_class(REF_HOVER_CSS_CLASS))
        win.design_canvas.rebuild()
        wa_new = win.design_canvas.projection.get_canvas_widget(lbl_a.uuid)
        self.assertFalse(wa_new.has_css_class(REF_HOVER_CSS_CLASS))

        # Mount clears hover
        win.design_canvas.set_ref_hover(lbl_a.uuid)
        self.assertTrue(wa_new.has_css_class(REF_HOVER_CSS_CLASS))
        win.design_canvas.mount(Document.new_empty())
        self.assertIsNone(win.design_canvas._ref_hover_widget)

    def test_main_window_wires_inspector_callbacks_and_shortcut_guard(self) -> None:
        """``MainWindow`` wires ``on_commit_command``, ``on_hover_candidate``, and ``has_active_popover()``."""
        from gtkdm.editor.main_window import MainWindow

        Adw.init()
        win = MainWindow()
        self._windows.append(win)
        win.new_design()
        box = win.document.root.children[0]
        lbl = win.document.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        win.document.set_size_group_widgets(sg.uuid, ['lbl1'])
        win.rebuild_canvas(select_uuid=lbl.uuid)

        # Hover callback wired to design_canvas.set_ref_hover
        self.assertIsNotNone(win.inspector._on_hover_candidate)
        win.inspector._on_hover_candidate(lbl.uuid)
        self.assertTrue(
            win.design_canvas.projection.get_canvas_widget(lbl.uuid).has_css_class(REF_HOVER_CSS_CLASS)
        )
        win.inspector.close_active_popover()
        self.assertFalse(
            win.design_canvas.projection.get_canvas_widget(lbl.uuid).has_css_class(REF_HOVER_CSS_CLASS)
        )

        # Transactional on_commit_command wired for renaming referenced item
        self.assertIsNotNone(win.inspector._on_commit_command)
        win.object_id.set_text('lbl_new')
        win.object_id.emit('apply')
        self.assertEqual(lbl.id, 'lbl_new')
        self.assertEqual(sg.size_group_widgets, ['lbl_new'])

        # is_text_input_focused() returns True while inspector.active_popover is visible
        host = Gtk.Button()
        win.canvas.put(host, 10, 10)
        pop = Gtk.Popover()
        pop.set_autohide(False)
        pop.set_parent(host)
        pop.popup()
        self.pump_events()
        win.inspector.active_popover = pop
        self.assertTrue(win.is_text_input_focused())
        win.inspector.close_active_popover()
        self.pump_events()
        self.assertFalse(win.inspector.has_active_popover())

        # Transactional rollback on delete_selected / cut_selected works via _commit_command
        self.assertTrue(win.design_canvas.select_uuid(lbl.uuid))
        self.assertTrue(win.delete_selected())
        self.assertEqual(sg.size_group_widgets, [])
        self.assertTrue(win.undo())
        self.assertEqual(sg.size_group_widgets, ['lbl_new'])

        self.assertTrue(win.design_canvas.select_uuid(lbl.uuid))
        payload = win.cut_selected()
        self.assertIsNotNone(payload)
        self.assertEqual(sg.size_group_widgets, [])
        self.assertTrue(win.undo())
        self.assertEqual(sg.size_group_widgets, ['lbl_new'])

    def test_style_css_defines_ref_hover_and_linked_button_height(self) -> None:
        """``style.css`` defines ``.design-ref-hover`` and ``.list cell > box.linked > button``."""
        css_path = Path(__file__).resolve().parents[2] / 'src' / 'gtkdm' / 'editor' / 'resources' / 'style.css'
        css_text = css_path.read_text(encoding='utf-8')
        self.assertIn('.design-ref-hover', css_text)
        self.assertIn('.list cell > box.linked > button', css_text)
