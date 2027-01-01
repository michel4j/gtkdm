"""Tier 2 GTK 4 integration tests for hierarchy-tree DnD, ReparentDialog, and action wiring."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from tests.gtk.harness import GtkTestCase, has_gtk_display

if has_gtk_display():
    import gi

    gi.require_version('Adw', '1')
    gi.require_version('Gdk', '4.0')
    gi.require_version('GLib', '2.0')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Adw, Gdk, GLib, Gtk

    from gtkdm.editor.app import Application
    from gtkdm.editor.model import Document, Item
    from gtkdm.editor.model.commands import WrapWidgetCommand
    from gtkdm.editor.model.structure import (
        DropZone,
        ReparentPlan,
        make_notebook_page_item,
        notebook_page_tab,
    )
    from gtkdm.editor.projection import ProjectionError
    from gtkdm.editor.widgets.table import TreeDragPayload


class TestTreeDragAndDrop(GtkTestCase):
    """Verify view-level ``Gtk.ColumnView`` DnD controllers, CSS cleanup, and timers."""

    def mount_app_window(self) -> tuple[Application, object]:
        """Create and present a ``MainWindow`` directly without wrapping in ``Gtk.Window``."""
        app = Application()
        app._ensure_ui_resources()
        from gtkdm.editor.main_window import MainWindow

        win = MainWindow(application=app, on_state_changed=app.sync_actions)
        app.window = win
        win.present()
        self._windows.append(win)
        self.pump_events()
        return app, win

    def test_dnd_controllers_attached_zones_cycle_rejection_and_css_cleanup(self) -> None:
        """View-level DragSource/DropTarget reject cycles, toggle drop CSS, and clean up timers."""
        _app, win = self.mount_app_window()
        win.new_design(child_class='GtkBox')
        doc = win.document
        assert doc is not None
        box = doc.root.children[0]
        a = doc.add_child(box.uuid, 'GtkLabel', obj_id='a')
        b = doc.add_child(box.uuid, 'GtkLabel', obj_id='b')
        sub = doc.add_child(box.uuid, 'GtkBox', obj_id='sub')
        leaf = doc.add_child(sub.uuid, 'GtkLabel', obj_id='leaf')
        win.rebuild_canvas(select_uuid=a.uuid)
        self.pump_events()

        tree = win.document_tree
        self.assertIsNotNone(tree.drag_source)
        self.assertIsNotNone(tree.drop_target)
        assert tree.drag_source is not None and tree.drop_target is not None
        self.assertEqual(tree.drag_source.get_actions(), Gdk.DragAction.MOVE)
        self.assertEqual(tree.drag_source.get_button(), Gdk.BUTTON_PRIMARY)
        self.assertEqual(tree.drag_source.get_propagation_phase(), Gtk.PropagationPhase.BUBBLE)

        # Create synthetic row widgets for deterministic controller signal tests
        fake_row_sub = Gtk.Box()
        fake_row_b = Gtk.Box()
        fake_row_b.set_size_request(100, 40)
        fake_row_sub.set_size_request(100, 40)

        rows_by_uuid = {}
        for idx in range(tree.store.get_n_items()):
            tr = tree.store.get_item(idx)
            rows_by_uuid[tr.get_item().uuid] = tr

        # Stub hit-test & row coords while exercising real DragSource/DropTarget signals
        with (
            patch.object(tree, '_is_expander_hit', return_value=False),
            patch.object(tree, 'pick_row_widget_at', return_value=(rows_by_uuid[a.uuid], fake_row_b)),
        ):
            provider = tree.drag_source.emit('prepare', 10.0, 10.0)
            self.assertIsNotNone(provider)
            self.assertEqual(tree._active_drag_uuid, a.uuid)

        # Hover over b (bottom half -> drop-after)
        with (
            patch.object(tree, 'pick_row_widget_at', return_value=(rows_by_uuid[b.uuid], fake_row_b)),
            patch.object(tree, '_compute_row_rel_y', return_value=(35.0, 40.0)),
        ):
            action = tree.drop_target.emit('motion', 10.0, 35.0)
            self.assertEqual(action, Gdk.DragAction.MOVE)
            self.assertTrue(fake_row_b.has_css_class('drop-after'))

        # Leave clears drop CSS
        tree.drop_target.emit('leave')
        self.assertFalse(fake_row_b.has_css_class('drop-after'))

        # Hover over collapsed container schedules auto-expand timer; destroy/clear cancels it
        rows_by_uuid[sub.uuid].set_expanded(False)
        with (
            patch.object(tree, 'pick_row_widget_at', return_value=(rows_by_uuid[sub.uuid], fake_row_sub)),
            patch.object(tree, '_compute_row_rel_y', return_value=(20.0, 40.0)),
        ):
            action = tree.drop_target.emit('motion', 10.0, 20.0)
            self.assertEqual(action, Gdk.DragAction.MOVE)
            self.assertTrue(fake_row_sub.has_css_class('drop-into'))
            self.assertIsNotNone(tree._auto_expand_source_id)

        # Cycle check: dragging sub into leaf returns DragAction(0) and clears CSS + timer
        tree._active_drag_uuid = sub.uuid
        with (
            patch.object(tree, 'pick_row_widget_at', return_value=(rows_by_uuid[leaf.uuid], fake_row_b)),
            patch.object(tree, '_compute_row_rel_y', return_value=(20.0, 40.0)),
        ):
            action = tree.drop_target.emit('motion', 10.0, 20.0)
            self.assertEqual(action, Gdk.DragAction(0))
            self.assertFalse(fake_row_sub.has_css_class('drop-into'))
            self.assertIsNone(tree._auto_expand_source_id)

        # Drop commits reorder inside drop handler
        tree._active_drag_uuid = a.uuid
        payload = TreeDragPayload(a.uuid)
        with (
            patch.object(tree, 'pick_row_widget_at', return_value=(rows_by_uuid[b.uuid], fake_row_b)),
            patch.object(tree, '_compute_row_rel_y', return_value=(35.0, 40.0)),
        ):
            accepted = tree.drop_target.emit('drop', payload, 10.0, 35.0)
            self.assertTrue(accepted)
        self.assertEqual([c.id for c in box.children], ['b', 'a', 'sub'])
        self.assertIsNone(tree._active_drag_uuid)

        # clear_items cleans up any lingering timer
        tree._schedule_auto_expand(rows_by_uuid[sub.uuid])
        tree.clear_items()
        self.assertIsNone(tree._auto_expand_source_id)

    def test_sync_actions_matrix_and_reparent_dialog_and_rollback(self) -> None:
        """``sync_actions()``, ``ReparentDialog``, and ``ProjectionError`` rollback behave per spec."""
        app, win = self.mount_app_window()
        win.new_design(child_class='GtkBox')
        doc = win.document
        assert doc is not None
        box = doc.root.children[0]
        btn = doc.add_child(box.uuid, 'GtkButton', obj_id='btn1')
        target_box = doc.add_child(box.uuid, 'GtkBox', obj_id='target_box')
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        page = make_notebook_page_item('Page 1')
        doc.insert_existing_child(nb.uuid, page)
        tab = notebook_page_tab(page)
        assert tab is not None
        win.rebuild_canvas(select_uuid=doc.root.uuid)
        app.sync_actions()

        def _en(name: str) -> bool:
            act = app.lookup_action(name)
            assert act is not None
            return act.get_enabled()

        # Root window: all structural & page actions disabled
        for name in ('reparent', 'add-parent', 'unwrap-container', 'add-page', 'remove-page'):
            self.assertFalse(_en(name), f'root: {name}')

        # Sole child with no other eligible destination disables reparent
        win.new_design(child_class='GtkBox')
        assert win.document is not None
        sole = win.document.root.children[0]
        win.design_canvas.select_uuid(sole.uuid)
        app.sync_actions()
        self.assertFalse(_en('reparent'))
        self.assertTrue(_en('add-parent'))

        # Restore multi-container document for full matrix
        win.document = doc
        win.design_canvas.mount(doc, select_uuid=btn.uuid)
        app.sync_actions()

        # Regular widget inside GtkBox: reparent + add-parent enabled; unwrap disabled (not container)
        win.design_canvas.select_uuid(btn.uuid)
        app.sync_actions()
        self.assertTrue(_en('reparent'))
        self.assertTrue(_en('add-parent'))
        self.assertFalse(_en('unwrap-container'))
        self.assertFalse(_en('add-page'))
        self.assertFalse(_en('remove-page'))

        # Non-empty GtkNotebook: add-page + remove-page enabled
        win.design_canvas.select_uuid(nb.uuid)
        app.sync_actions()
        self.assertTrue(_en('add-page'))
        self.assertTrue(_en('remove-page'))

        # Tab widget: delete, cut, duplicate, reparent, add-parent, unwrap disabled; add/remove-page enabled
        win.design_canvas.select_uuid(tab.uuid)
        app.sync_actions()
        self.assertFalse(_en('delete'))
        self.assertFalse(_en('cut'))
        self.assertFalse(_en('duplicate'))
        self.assertFalse(_en('reparent'))
        self.assertFalse(_en('add-parent'))
        self.assertFalse(_en('unwrap-container'))
        self.assertTrue(_en('add-page'))
        self.assertTrue(_en('remove-page'))

        # ReparentDialog filtering & commit
        win.design_canvas.select_uuid(btn.uuid)
        dlg = win.open_reparent_dialog()
        self.assertIsNotNone(dlg)
        assert dlg is not None
        dlg.search_entry.set_text('target_box')
        self.pump_events()
        plans = dlg.get_visible_plans()
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0].target_parent_uuid, target_box.uuid)
        self.assertTrue(dlg.confirm_selected())
        self.pump_events()
        self.assertIs(btn.parent, target_box)

        # Transactional ProjectionError rollback leaves document, bounds, and undo stack untouched
        undo_before = len(doc.commands._undo)
        bounds_before = doc.snapshot_editor_bounds()
        toasts: list[str] = []
        with (
            patch.object(win, 'rebuild_canvas', side_effect=ProjectionError('boom')),
            patch.object(win, 'show_toast', side_effect=lambda msg, **_kw: toasts.append(msg)),
        ):
            ok = win._commit_command(WrapWidgetCommand(doc, btn.uuid, 'GtkFrame'), error_prefix='Cannot wrap')
        self.assertFalse(ok)
        self.assertIs(btn.parent, target_box)
        self.assertEqual(len(doc.commands._undo), undo_before)
        self.assertEqual(doc.snapshot_editor_bounds(), bounds_before)
        self.assertTrue(toasts and 'boom' in toasts[0])


if __name__ == '__main__':
    unittest.main()
