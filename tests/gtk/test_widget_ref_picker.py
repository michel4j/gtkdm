"""Tier 2 GTK 4 tests for :class:`WidgetRefPicker`, searchable popover, and cell-recycle lifecycle."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from gtkdm import widgets as gtkdm_widgets  # noqa: E402
from gtkdm.channels import reset_channel_factory  # noqa: E402
from gtkdm.editor.inspector import MutationKind, PropertyInspector, PropertyKind  # noqa: E402
from gtkdm.editor.inspector.editors import WidgetRefPicker, create_editor  # noqa: E402
from gtkdm.editor.inspector.view import PropertyRow  # noqa: E402
from gtkdm.editor.main_window import MainWindow  # noqa: E402
from gtkdm.editor.model import Document, REF_HOVER_CSS_CLASS  # noqa: E402
from gtkdm.editor.projection import CanvasProjection, ProjectionError  # noqa: E402
from gtkdm.editor.widgets.window import SiblingFrame  # noqa: E402
from tests.gtk.harness import GtkTestCase  # noqa: E402


def _iter_table_rows(table) -> list[PropertyRow]:
    """Flatten all visible :class:`PropertyRow` items in an ``_InspectorTable``."""
    rows: list[PropertyRow] = []
    model = table.tree_model
    for idx in range(model.get_n_items()):
        tree_row = model.get_row(idx)
        if tree_row is None:
            continue
        item = tree_row.get_item()
        if isinstance(item, PropertyRow):
            rows.append(item)
            if item.is_group and not tree_row.get_expanded():
                rows.extend(item.children)
    return rows


def _find_property_row(rows: list[PropertyRow], name: str) -> PropertyRow | None:
    """Return the first non-group :class:`PropertyRow` matching ``name``."""
    for row in rows:
        if not row.is_group and row.descriptor is not None and row.descriptor.name == name:
            return row
    return None


def _walk_widgets(root: Gtk.Widget):
    """Yield ``root`` and all descendant widgets in pre-order."""
    yield root
    child = root.get_first_child()
    while child is not None:
        yield from _walk_widgets(child)
        child = child.get_next_sibling()


def _find_first(root: Gtk.Widget, cls: type, *, predicate=None):
    """Return first descendant widget matching ``cls`` and optional ``predicate``."""
    for w in _walk_widgets(root):
        if isinstance(w, cls) and (predicate is None or predicate(w)):
            return w
    return None


def _find_all(root: Gtk.Widget, cls: type) -> list:
    """Return all descendant widgets matching ``cls``."""
    return [w for w in _walk_widgets(root) if isinstance(w, cls)]


def _send_key(widget: Gtk.Widget, keyval: int, state: Gdk.ModifierType = Gdk.ModifierType(0)) -> bool:
    """Invoke registered ``EventControllerKey`` handlers on ``widget`` for ``keyval``."""
    for ctrl in list(widget.observe_controllers()):
        if isinstance(ctrl, Gtk.EventControllerKey):
            if ctrl.emit('key-pressed', keyval, 0, state):
                return True
    return False


class TestWidgetRefPicker(GtkTestCase):
    """End-to-end GTK 4 verification of :class:`WidgetRefPicker` and inspector wiring."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def _make_window(self) -> MainWindow:
        Adw.init()
        reset_channel_factory()
        win = MainWindow()
        self._windows.append(win)
        win.present()
        self.pump_events()
        return win

    def _open_picker_for_prop(self, win: MainWindow, item_uuid: str, prop_name: str) -> tuple[WidgetRefPicker, callable]:
        self.assertTrue(win.design_canvas.select_uuid(item_uuid))
        self.pump_events()
        rows = _iter_table_rows(win.inspector._property_table)
        row = _find_property_row(rows, prop_name)
        self.assertIsNotNone(row, f'Property row {prop_name!r} not found')
        assert row is not None
        self.assertEqual(row.descriptor.kind, PropertyKind.WIDGET_REF)
        picker, cleanup = create_editor(row, win.inspector._make_row_callbacks(row))
        self.assertIsInstance(picker, WidgetRefPicker)
        return picker, cleanup

    def _mount_in_window(self, win: MainWindow, widget: Gtk.Widget) -> None:
        win.canvas.put(widget, 10, 10)
        self.pump_events()

    def test_all_single_and_multi_ref_properties_edit_via_picker(self) -> None:
        """All single-ref ``GParamObject`` props, ``HideSwitch.widgets``, and ``GtkSizeGroup.widgets`` edit cleanly."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]

        df = doc.add_child(box.uuid, 'DisplayFrame', obj_id='frame1')
        db = doc.add_child(box.uuid, 'DisplayButton', obj_id='db1')
        dm = win.add_widget('DisplayMenu', obj_id='menu1')
        mb = doc.add_child(box.uuid, 'MenuButton', obj_id='mb1')
        cc1 = doc.add_child(box.uuid, 'CheckControl', obj_id='chk1')
        cc2 = doc.add_child(box.uuid, 'CheckControl', obj_id='chk2')
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        entry = doc.add_child(box.uuid, 'GtkEntry', obj_id='ent1')
        sw = doc.add_child(box.uuid, 'GtkScrolledWindow', obj_id='sw1')
        adj_h = win.add_widget('GtkAdjustment', obj_id='adj_h')
        adj_v = win.add_widget('GtkAdjustment', obj_id='adj_v')
        tv = doc.add_child(box.uuid, 'GtkTextView', obj_id='tv1')
        buf = win.add_widget('GtkTextBuffer', obj_id='buf1')
        hs = doc.add_child(box.uuid, 'HideSwitch', obj_id='hs1')
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        win.rebuild_canvas(select_uuid=box.uuid)

        single_cases = [
            (db, 'frame', df),
            (mb, 'menu', dm),
            (cc1, 'group', cc2),
            (lbl, 'mnemonic-widget', entry),
            (sw, 'hadjustment', adj_h),
            (sw, 'vadjustment', adj_v),
            (tv, 'buffer', buf),
        ]
        for source, prop_name, target in single_cases:
            picker, cleanup = self._open_picker_for_prop(win, source.uuid, prop_name)
            self._mount_in_window(win, picker)
            pop = picker.open_popover()
            self.pump_events()
            self.assertTrue(pop.get_autohide())
            self.assertTrue(pop.has_css_class('popup-selector'))
            self.assertEqual(pop.get_position(), Gtk.PositionType.LEFT)

            lb = _find_first(pop, Gtk.ListBox)
            self.assertIsNotNone(lb)
            target_row = None
            for r in _find_all(lb, Gtk.ListBoxRow):
                if _find_first(r, Gtk.Label, predicate=lambda l, tid=target.id: l.get_text() == tid):
                    target_row = r
                    break
            self.assertIsNotNone(target_row, f'Candidate {target.id!r} missing for {prop_name}')
            lb.emit('row-activated', target_row)
            self.pump_events()
            self.assertEqual(source.properties.get(prop_name), target.id)
            cleanup()
            win.canvas.remove(picker)

        # SiblingFrame for bound DisplayMenu stays intact on canvas
        self.assertIsInstance(win.design_canvas.projection.get_canvas_widget(dm.uuid), SiblingFrame)

        # HideSwitch.widgets multi-select
        hs_picker, hs_cleanup = self._open_picker_for_prop(win, hs.uuid, 'widgets')
        self._mount_in_window(win, hs_picker)
        hs_pop = hs_picker.open_popover()
        self.pump_events()
        lb = _find_first(hs_pop, Gtk.ListBox)
        apply_btn = _find_first(hs_pop, Gtk.Button, predicate=lambda b: b.get_label() == 'Apply')
        self.assertFalse(apply_btn.get_sensitive())
        for r in _find_all(lb, Gtk.ListBoxRow):
            if _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'lbl1'):
                chk = _find_first(r, Gtk.CheckButton)
                chk.set_active(True)
                break
        self.assertTrue(apply_btn.get_sensitive())
        self.assertTrue(hs_pop.get_visible())
        apply_btn.emit('clicked')
        self.pump_events()
        self.assertEqual(hs.properties.get('widgets'), 'lbl1')
        self.assertEqual(hs_picker.summary_label.get_text(), 'lbl1')
        hs_cleanup()
        win.canvas.remove(hs_picker)

        # Synthetic GtkSizeGroup.widgets multi-select
        sg_picker, sg_cleanup = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, sg_picker)
        sg_pop = sg_picker.open_popover()
        self.pump_events()
        lb = _find_first(sg_pop, Gtk.ListBox)
        apply_btn = _find_first(sg_pop, Gtk.Button, predicate=lambda b: b.get_label() == 'Apply')
        for r in _find_all(lb, Gtk.ListBoxRow):
            if _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() in ('lbl1', 'ent1')):
                chk = _find_first(r, Gtk.CheckButton)
                chk.set_active(True)
        apply_btn.emit('clicked')
        self.pump_events()
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'ent1'])
        sg_cleanup()
        win.canvas.remove(sg_picker)

    def test_auto_id_assignment_and_single_step_undo(self) -> None:
        """Picking an unnamed target auto-assigns an ID and sets the ref in 1 undo step."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        ent = doc.add_child(box.uuid, 'GtkEntry')  # unnamed!
        win.rebuild_canvas(select_uuid=lbl.uuid)

        picker, cleanup = self._open_picker_for_prop(win, lbl.uuid, 'mnemonic-widget')
        self._mount_in_window(win, picker)
        pop = picker.open_popover()
        self.pump_events()
        lb = _find_first(pop, Gtk.ListBox)
        auto_row = None
        for r in _find_all(lb, Gtk.ListBoxRow):
            if (
                _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'GtkEntry')
                and _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == '(auto-ID)')
            ):
                auto_row = r
                break
        self.assertIsNotNone(auto_row)
        lb.emit('row-activated', auto_row)
        self.pump_events()

        self.assertTrue(ent.id.startswith('entry_'))
        self.assertEqual(lbl.properties.get('mnemonic-widget'), ent.id)
        assigned_id = ent.id

        cleanup()
        win.canvas.remove(picker)

        # Single-step undo clears BOTH ref and auto-ID
        self.assertTrue(win.undo())
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertEqual(ent.id, '')

        # Redo deterministically reuses assigned ID
        self.assertTrue(win.redo())
        self.assertEqual(ent.id, assigned_id)
        self.assertEqual(lbl.properties.get('mnemonic-widget'), assigned_id)

    def test_single_select_noop_and_bound_checkmark_and_clear(self) -> None:
        """Picking active target is a no-op; bound row shows ``object-select-symbolic``; clear removes ref."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        ent = doc.add_child(box.uuid, 'GtkEntry', obj_id='ent1')
        doc.set_property(lbl.uuid, 'mnemonic-widget', 'ent1')
        win.rebuild_canvas(select_uuid=lbl.uuid)

        picker, cleanup = self._open_picker_for_prop(win, lbl.uuid, 'mnemonic-widget')
        self._mount_in_window(win, picker)
        self.assertEqual(picker.summary_label.get_text(), 'ent1')
        self.assertTrue(picker.clear_btn.get_sensitive())
        self.assertFalse(picker.summary_btn.has_css_class('warning'))

        pop = picker.open_popover()
        self.pump_events()
        lb = _find_first(pop, Gtk.ListBox)
        bound_row = None
        for r in _find_all(lb, Gtk.ListBoxRow):
            if _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'ent1'):
                bound_row = r
                break
        self.assertIsNotNone(bound_row)
        check_img = _find_first(
            bound_row,
            Gtk.Image,
            predicate=lambda img: img.get_icon_name() == 'object-select-symbolic',
        )
        self.assertIsNotNone(check_img)

        # Clicking current bound row is a no-op (no undo step added)
        self.assertFalse(doc.commands.can_undo)
        lb.emit('row-activated', bound_row)
        self.pump_events()
        self.assertFalse(doc.commands.can_undo)

        # Clear button clears ref in 1 undo step
        picker.clear_btn.emit('clicked')
        self.pump_events()
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertTrue(doc.commands.can_undo)
        cleanup()
        win.canvas.remove(picker)

    def test_multi_select_staging_discard_and_uncheck_dangling(self) -> None:
        """Multi-select stages locally, discards on Cancel/Escape/outside-click, and unchecks dangling IDs."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl2')
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        doc.set_size_group_widgets(sg.uuid, ['ghost_id', 'lbl1'])
        win.rebuild_canvas(select_uuid=sg.uuid)

        # Inline summary warns on dangling ref
        picker, cleanup = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, picker)
        self.assertTrue(picker.summary_btn.has_css_class('warning'))
        self.assertTrue(picker.warning_icon.get_visible())
        self.assertIn('missing', picker.summary_label.get_text())

        # Cancel discards staged changes
        pop = picker.open_popover()
        self.pump_events()
        lb = _find_first(pop, Gtk.ListBox)
        self.assertIsNotNone(_find_first(lb, Gtk.Label, predicate=lambda l: l.get_text() == 'Missing targets'))
        warn_row = _find_first(lb, Gtk.ListBoxRow, predicate=lambda r: r.has_css_class('warning'))
        self.assertIsNotNone(warn_row)
        warn_chk = _find_first(warn_row, Gtk.CheckButton)
        self.assertTrue(warn_chk.get_active())
        cancel_btn = _find_first(pop, Gtk.Button, predicate=lambda b: b.get_label() == 'Cancel')
        apply_btn = _find_first(pop, Gtk.Button, predicate=lambda b: b.get_label() == 'Apply')
        self.assertFalse(apply_btn.get_sensitive())

        warn_chk.set_active(False)
        self.assertTrue(apply_btn.get_sensitive())
        cancel_btn.emit('clicked')
        self.pump_events()
        self.assertEqual(sg.size_group_widgets, ['ghost_id', 'lbl1'])

        # Outside-click / popdown discards staged changes
        pop2 = picker.open_popover()
        self.pump_events()
        lb2 = _find_first(pop2, Gtk.ListBox)
        warn_row2 = _find_first(lb2, Gtk.ListBoxRow, predicate=lambda r: r.has_css_class('warning'))
        _find_first(warn_row2, Gtk.CheckButton).set_active(False)
        pop2.popdown()
        self.pump_events()
        self.assertEqual(sg.size_group_widgets, ['ghost_id', 'lbl1'])

        # Uncheck dangling + toggle lbl2, revert lbl2 -> still dirty, Apply commits 1 atomic undo step
        pop3 = picker.open_popover()
        self.pump_events()
        lb3 = _find_first(pop3, Gtk.ListBox)
        warn_row3 = _find_first(lb3, Gtk.ListBoxRow, predicate=lambda r: r.has_css_class('warning'))
        _find_first(warn_row3, Gtk.CheckButton).set_active(False)
        for r in _find_all(lb3, Gtk.ListBoxRow):
            if _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'lbl2'):
                _find_first(r, Gtk.CheckButton).set_active(True)
                break
        self.assertTrue(pop3.get_visible())
        _find_first(pop3, Gtk.Button, predicate=lambda b: b.get_label() == 'Apply').emit('clicked')
        self.pump_events()
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'lbl2'])

        # Undo restores dangling ref + original list in 1 step
        self.assertTrue(win.undo())
        self.assertEqual(sg.size_group_widgets, ['ghost_id', 'lbl1'])
        cleanup()
        win.canvas.remove(picker)

    def test_search_indentation_empty_states_and_two_stage_escape(self) -> None:
        """Search filters by id/class/hint, flattens indentation, shows empty states, and handles two-stage Escape."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        inner = doc.add_child(box.uuid, 'GtkBox', obj_id='inner_box')
        doc.add_child(inner.uuid, 'GtkLabel', obj_id='alpha_lbl', properties={'label': 'Special Hint'})
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        win.rebuild_canvas(select_uuid=sg.uuid)

        picker, cleanup = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, picker)
        pop = picker.open_popover()
        self.pump_events()
        search = _find_first(pop, Gtk.SearchEntry)
        lb = _find_first(pop, Gtk.ListBox)

        # Depth indentation before search
        indented_row = _find_first(
            lb,
            Gtk.ListBoxRow,
            predicate=lambda r: _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'alpha_lbl') is not None,
        )
        self.assertIsNotNone(indented_row)
        depth_margin = indented_row.get_child().get_margin_start()
        self.assertGreater(depth_margin, 8)

        # Filter by hint flattens indentation
        search.set_text('special hint')
        self.pump_events()
        flat_row = _find_first(
            lb,
            Gtk.ListBoxRow,
            predicate=lambda r: _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'alpha_lbl') is not None,
        )
        self.assertIsNotNone(flat_row)
        self.assertEqual(flat_row.get_child().get_margin_start(), 8)

        # No-match state
        search.set_text('zzzz_no_match')
        self.pump_events()
        self.assertIsNotNone(_find_first(lb, Gtk.Label, predicate=lambda l: l.get_text() == 'No matching items'))

        # Two-stage Escape: clears text first, keeps popover open
        self.assertTrue(_send_key(search, Gdk.KEY_Escape))
        self.pump_events()
        self.assertEqual(search.get_text(), '')
        self.assertTrue(pop.get_visible())

        # Second Escape: closes popover
        self.assertTrue(_send_key(search, Gdk.KEY_Escape))
        self.pump_events()
        self.assertIsNone(picker.active_popover)
        self.assertFalse(pop.get_visible())
        cleanup()
        win.canvas.remove(picker)

        # Empty compatible target state
        lbl_empty = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl_empty')
        win.rebuild_canvas(select_uuid=lbl_empty.uuid)
        # No GtkCheckButton etc.; test DisplayButton.frame with zero DisplayFrames
        db = doc.add_child(box.uuid, 'DisplayButton', obj_id='db_empty')
        win.rebuild_canvas(select_uuid=db.uuid)
        f_picker, f_cleanup = self._open_picker_for_prop(win, db.uuid, 'frame')
        self._mount_in_window(win, f_picker)
        f_pop = f_picker.open_popover()
        self.pump_events()
        self.assertIsNotNone(
            _find_first(
                f_pop,
                Gtk.Label,
                predicate=lambda l: l.get_text() == 'No compatible DisplayFrame in display',
            )
        )
        f_cleanup()
        win.canvas.remove(f_picker)

    def test_keyboard_navigation_space_and_ctrl_enter(self) -> None:
        """``Up``/``Down``, ``Space``, ``Ctrl+Enter``, and ``Enter`` drive single- and multi-select pickers."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        doc.add_child(box.uuid, 'GtkLabel', obj_id='k_lbl1')
        doc.add_child(box.uuid, 'GtkEntry', obj_id='k_ent1')
        hs = doc.add_child(box.uuid, 'HideSwitch', obj_id='k_hs')
        win.rebuild_canvas(select_uuid=hs.uuid)

        # Multi-select: Down selects row, Space toggles checkbox when focus outside search, Ctrl+Enter commits
        picker, cleanup = self._open_picker_for_prop(win, hs.uuid, 'widgets')
        self._mount_in_window(win, picker)
        pop = picker.open_popover()
        self.pump_events()
        search = _find_first(pop, Gtk.SearchEntry)
        lb = _find_first(pop, Gtk.ListBox)

        self.assertTrue(_send_key(search, Gdk.KEY_Down))
        self.assertIsNotNone(lb.get_selected_row())
        # Move down until k_lbl1 selected
        for _ in range(5):
            sel = lb.get_selected_row()
            if sel is not None and _find_first(sel, Gtk.Label, predicate=lambda l: l.get_text() == 'k_lbl1'):
                break
            _send_key(search, Gdk.KEY_Down)
        sel = lb.get_selected_row()
        self.assertIsNotNone(sel)
        sel.grab_focus()
        self.pump_events()
        self.assertTrue(_send_key(pop, Gdk.KEY_space))
        self.assertTrue(_find_first(sel, Gtk.CheckButton).get_active())
        self.assertTrue(_send_key(pop, Gdk.KEY_Return, Gdk.ModifierType.CONTROL_MASK))
        self.pump_events()
        self.assertEqual(hs.properties.get('widgets'), 'k_lbl1')
        cleanup()
        win.canvas.remove(picker)

        # Single-select: Down + Enter commits immediately
        lbl_picker, lbl_cleanup = self._open_picker_for_prop(win, doc.get_item_by_id('k_lbl1').uuid, 'mnemonic-widget')
        self._mount_in_window(win, lbl_picker)
        lbl_pop = lbl_picker.open_popover()
        self.pump_events()
        lbl_search = _find_first(lbl_pop, Gtk.SearchEntry)
        lbl_search.set_text('k_ent1')
        self.pump_events()
        self.assertTrue(_send_key(lbl_search, Gdk.KEY_Return))
        self.pump_events()
        self.assertEqual(doc.get_item_by_id('k_lbl1').properties.get('mnemonic-widget'), 'k_ent1')
        lbl_cleanup()
        win.canvas.remove(lbl_picker)

    def test_hideswitch_mutation_kind_tree_vs_in_place(self) -> None:
        """``HideSwitch.widgets`` emits ``TREE`` when auto-IDs are assigned, else ``IN_PLACE``."""
        doc = Document.new_empty()
        box = doc.root.children[0]
        hs = doc.add_child(box.uuid, 'HideSwitch', obj_id='hs1')
        named = doc.add_child(box.uuid, 'GtkLabel', obj_id='named_lbl')
        unnamed = doc.add_child(box.uuid, 'GtkLabel')
        mutations: list[MutationKind] = []
        inspector = PropertyInspector(
            Gtk.ColumnView(),
            Gtk.ColumnView(),
            Adw.EntryRow(),
            on_mutation=mutations.append,
        )
        inspector.inspect(doc, hs, gtkdm_widgets.HideSwitch())
        row = _find_property_row(_iter_table_rows(inspector._property_table), 'widgets')
        assert row is not None
        cb = inspector._make_row_callbacks(row)
        assert cb.ref_context is not None

        cb.ref_context.on_commit_multi([named.uuid], [])
        self.assertEqual(mutations[-1], MutationKind.IN_PLACE)

        cb.ref_context.on_commit_multi([named.uuid, unnamed.uuid], [])
        self.assertEqual(mutations[-1], MutationKind.TREE)
        self.assertTrue(unnamed.id.startswith('label_'))
        inspector.clear()

    def test_hover_highlight_shortcut_guard_and_zero_leaked_popovers(self) -> None:
        """Open popover guards shortcuts, hovers apply ``.design-ref-hover``, and recycle/clear leak 0 popovers."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='h_lbl')
        sg = win.add_widget('GtkSizeGroup', obj_id='h_sg')
        win.rebuild_canvas(select_uuid=sg.uuid)

        picker, cleanup = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, picker)
        pop = picker.open_popover()
        self.pump_events()

        # MainWindow shortcut guard active while popover open
        self.assertTrue(win.inspector.has_active_popover())
        self.assertTrue(win.is_text_input_focused())

        # Selecting a candidate row triggers .design-ref-hover on canvas and never serializes to XML
        lb = _find_first(pop, Gtk.ListBox)
        lbl_row = _find_first(
            lb,
            Gtk.ListBoxRow,
            predicate=lambda r: _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'h_lbl') is not None,
        )
        lb.select_row(lbl_row)
        self.pump_events()
        canvas_lbl = win.design_canvas.projection.get_canvas_widget(lbl.uuid)
        self.assertTrue(canvas_lbl.has_css_class(REF_HOVER_CSS_CLASS))
        self.assertNotIn(REF_HOVER_CSS_CLASS, doc.to_xml_string())

        # ColumnView recycle / cleanup pops down BEFORE unparenting -> 0 leaked visible popovers
        cleanup()
        self.pump_events()
        self.assertFalse(pop.get_visible())
        self.assertIsNone(pop.get_parent())
        self.assertIsNone(picker.active_popover)
        self.assertFalse(win.inspector.has_active_popover())
        self.assertFalse(canvas_lbl.has_css_class(REF_HOVER_CSS_CLASS))
        win.canvas.remove(picker)

        # inspector.clear() also tears down open popover cleanly
        picker2, cleanup2 = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, picker2)
        pop2 = picker2.open_popover()
        self.pump_events()
        self.assertTrue(pop2.get_visible())
        win.inspector.clear()
        self.pump_events()
        self.assertFalse(pop2.get_visible())
        self.assertIsNone(pop2.get_parent())
        self.assertFalse(win.inspector.has_active_popover())
        cleanup2()
        win.canvas.remove(picker2)

    def test_transactional_projection_error_rollback(self) -> None:
        """``ProjectionError`` during ref commit rolls back model and leaves ``CommandStack`` untouched."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        ent = doc.add_child(box.uuid, 'GtkEntry')  # unnamed
        sg = win.add_widget('GtkSizeGroup', obj_id='sg1')
        win.rebuild_canvas(select_uuid=lbl.uuid)
        doc.commands.clear()

        # Single-ref rollback
        picker, cleanup = self._open_picker_for_prop(win, lbl.uuid, 'mnemonic-widget')
        self._mount_in_window(win, picker)
        assert picker.ref_context is not None
        with patch.object(CanvasProjection, 'from_document', side_effect=ProjectionError('boom')):
            picker.ref_context.on_commit_single(ent.uuid)
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertEqual(ent.id, '')
        self.assertFalse(doc.commands.can_undo)
        cleanup()
        win.canvas.remove(picker)

        # GtkSizeGroup.widgets rollback
        sg_picker, sg_cleanup = self._open_picker_for_prop(win, sg.uuid, 'widgets')
        self._mount_in_window(win, sg_picker)
        assert sg_picker.ref_context is not None
        with patch.object(CanvasProjection, 'from_document', side_effect=ProjectionError('sg boom')):
            sg_picker.ref_context.on_commit_multi([lbl.uuid], [])
        self.assertEqual(sg.size_group_widgets, [])
        self.assertFalse(doc.commands.can_undo)
        sg_cleanup()
        win.canvas.remove(sg_picker)

    def test_real_column_view_recycle_and_motion_hover_sibling_frame(self) -> None:
        """Real ``ColumnView`` unbind tears down an open popover; motion hover highlights ``SiblingFrame``."""
        win = self._make_window()
        win.new_design()
        doc = win.document
        box = doc.root.children[0]
        mb = doc.add_child(box.uuid, 'MenuButton', obj_id='m_btn')
        dm = win.add_widget('DisplayMenu', obj_id='m_pop')
        win.rebuild_canvas(select_uuid=mb.uuid)
        self.pump_events()

        # Find the real WidgetRefPicker mounted inside property_view for MenuButton.menu
        # Expand all group rows so menu row is bound in the live ColumnView
        table = win.inspector._property_table
        for idx in range(table.tree_model.get_n_items()):
            tr = table.tree_model.get_row(idx)
            if tr is not None and isinstance(tr.get_item(), PropertyRow) and tr.get_item().is_group:
                tr.set_expanded(True)
        self.pump_events()

        live_picker = _find_first(
            win.property_view,
            WidgetRefPicker,
            predicate=lambda p: p.prop_name == 'menu',
        )
        self.assertIsNotNone(live_picker)
        assert live_picker is not None
        pop = live_picker.open_popover()
        self.pump_events()
        self.assertTrue(pop.get_visible())
        self.assertTrue(win.inspector.has_active_popover())

        # Motion enter on DisplayMenu row highlights its SiblingFrame; leave clears it
        lb = _find_first(pop, Gtk.ListBox)
        dm_row = _find_first(
            lb,
            Gtk.ListBoxRow,
            predicate=lambda r: _find_first(r, Gtk.Label, predicate=lambda l: l.get_text() == 'm_pop') is not None,
        )
        self.assertIsNotNone(dm_row)
        motion = next(c for c in dm_row.observe_controllers() if isinstance(c, Gtk.EventControllerMotion))
        motion.emit('enter', 5.0, 5.0)
        dm_frame = win.design_canvas.projection.get_canvas_widget(dm.uuid)
        self.assertIsInstance(dm_frame, SiblingFrame)
        self.assertTrue(dm_frame.has_css_class(REF_HOVER_CSS_CLASS))
        motion.emit('leave')
        self.assertFalse(dm_frame.has_css_class(REF_HOVER_CSS_CLASS))

        # Trigger real ColumnView unbind/recycle via raw_store.remove_all()
        table.raw_store.remove_all()
        self.pump_events()
        self.assertFalse(pop.get_visible())
        self.assertIsNone(pop.get_parent())
        self.assertFalse(win.inspector.has_active_popover())
        self.assertFalse(dm_frame.has_css_class(REF_HOVER_CSS_CLASS))


if __name__ == '__main__':
    unittest.main()
