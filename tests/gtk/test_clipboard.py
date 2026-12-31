"""Tier 2 GTK 4 tests for ``GdkClipboardAdapter`` and end-to-end Copy/Cut/Paste flows."""

from __future__ import annotations

import time
import unittest

from tests.gtk.harness import GtkTestCase


class TestGdkClipboardAdapter(GtkTestCase):
    """Verify ``GdkClipboardAdapter`` async I/O, union provider, errors, and cancellation."""

    def _await_read(self, adapter, *, cancellable=None, timeout: float = 2.0) -> tuple[str | None, bool]:
        """Run ``adapter.read_async`` with a bounded GLib pump loop and timeout guard."""
        from gi.repository import GLib

        result: list[tuple[str | None, bool]] = []
        adapter.read_async(lambda text, is_custom: result.append((text, is_custom)), cancellable=cancellable)
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            ctx.iteration(False)
            if not result:
                time.sleep(0.005)
        self.assertTrue(result, 'Timed out waiting for GdkClipboardAdapter.read_async (possible deadlock)')
        return result[0]

    def test_round_trip_custom_mime_and_text_fallback(self) -> None:
        """``write`` offers custom MIME + plain text and ``read_async`` reads locally without deadlock."""
        from gi.repository import Gdk, Gio, GLib, Gtk
        from gtkdm.editor.clipboard import GdkClipboardAdapter
        from gtkdm.editor.model.clipboard import GTKDM_WIDGET_MIME

        # X11 requires a realized window/surface to hold clipboard selection ownership across events.
        win = self.mount_widget(Gtk.Label(label='Clipboard host'))
        if win.get_display().__gtype__.name == 'GdkWaylandDisplay':
            self.skipTest(
                'Wayland clipboard requires focused input serial; run with WAYLAND_DISPLAY= GDK_BACKEND=x11 xvfb-run -a'
            )
        gdk_cb = win.get_clipboard()
        adapter = GdkClipboardAdapter(gdk_cb)

        changes: list[bool] = []
        handler_id = adapter.connect_changed(lambda: changes.append(True))
        try:
            payload = '<interface><object class="GtkLabel" id="l1"><property name="label">Hi</property></object></interface>'
            adapter.write(payload)
            self.pump_events(50)

            formats = gdk_cb.get_formats()
            self.assertTrue(formats.contain_mime_type(GTKDM_WIDGET_MIME))
            self.assertTrue(formats.contain_mime_type('text/plain;charset=utf-8'))
            self.assertTrue(formats.contain_mime_type('text/plain'))
            self.assertTrue(adapter.has_pasteable_format())
            self.assertTrue(changes)

            text, is_custom = self._await_read(adapter)
            self.assertTrue(is_custom)
            self.assertEqual(text, payload)

            # Plain-text-only content falls back with is_custom=False
            plain = '<object class="GtkButton" id="b1"/>'
            gdk_cb.set_content(Gdk.ContentProvider.new_for_value(plain))
            self.pump_events(50)
            self.assertTrue(adapter.has_pasteable_format())
            text2, is_custom2 = self._await_read(adapter)
            self.assertFalse(is_custom2)
            self.assertEqual(text2, plain)

            # Foreign-only content triggers NOT_SUPPORTED -> silent (None, False)
            gdk_cb.set_content(
                Gdk.ContentProvider.new_for_bytes('application/x-other-binary', GLib.Bytes.new(b'\x01\x02'))
            )
            self.pump_events(50)
            self.assertFalse(adapter.has_pasteable_format())
            self.assertEqual(self._await_read(adapter), (None, False))

            # Cleared clipboard -> (None, False)
            gdk_cb.set_content(None)
            self.pump_events(50)
            self.assertFalse(adapter.has_pasteable_format())
            self.assertEqual(self._await_read(adapter), (None, False))

            # Pre-cancelled Gio.Cancellable -> (None, False)
            adapter.write(payload)
            self.pump_events(50)
            cancellable = Gio.Cancellable.new()
            cancellable.cancel()
            self.assertEqual(self._await_read(adapter, cancellable=cancellable), (None, False))
        finally:
            adapter.disconnect(handler_id)
            gdk_cb.set_content(None)
            self.pump_events(20)


class TestMainWindowClipboard(GtkTestCase):
    """Verify end-to-end Copy, Cut, Paste, actions, focus guards, toasts, and teardown."""

    def _make_app_window(self, xml: str | None = None):
        from pathlib import Path
        import tempfile

        import gi

        gi.require_version('Adw', '1')
        from gi.repository import Adw
        from gtkdm.editor.app import Application
        from gtkdm.editor.main_window import MainWindow
        from gtkdm.editor.model.clipboard import InMemoryClipboard

        Adw.init()
        clipboard = InMemoryClipboard()
        app = Application()
        win = MainWindow(
            application=app,
            on_state_changed=app.sync_actions,
            clipboard=clipboard,
        )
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
        return app, win, clipboard

    def test_copy_cut_paste_subtree_and_top_level_with_undo_redo(self) -> None:
        """Copy is read-only; Cut->Paste preserves non-colliding IDs and supports top-level siblings."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">50</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="root_box">
        <child>
          <object class="GtkBox" id="card">
            <child>
              <object class="GtkEntry" id="entry1"/>
            </child>
            <child>
              <object class="GtkLabel" id="lbl1">
                <property name="mnemonic-widget">entry1</property>
                <property name="label">Name</property>
              </object>
            </child>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        app, win, cb = self._make_app_window(xml)
        card = win.document.get_item_by_id('card')
        adj = win.document.get_item_by_id('adj1')
        root_box = win.document.get_item_by_id('root_box')
        assert card is not None and adj is not None and root_box is not None

        # Accelerators registered
        self.assertEqual(app.get_accels_for_action('app.copy'), ['<Control>c'])
        self.assertEqual(app.get_accels_for_action('app.cut'), ['<Control>x'])
        self.assertEqual(app.get_accels_for_action('app.paste'), ['<Control>v'])

        # Spy inspector.flush()
        flushes: list[bool] = []
        orig_flush = win.inspector.flush
        win.inspector.flush = lambda: (flushes.append(True), orig_flush())  # type: ignore[method-assign]

        # Copy subtree pushes no command and populates clipboard
        win.design_canvas.select_uuid(card.uuid)
        self.pump_events(50)
        flushes.clear()
        payload = win.copy_selected()
        self.assertTrue(flushes)
        self.assertIsNotNone(payload)
        self.assertFalse(win.document.commands.can_undo)
        self.assertTrue(app.lookup_action('paste').get_enabled())

        # Cut subtree pushes RemoveWidgetCommand('Cut GtkBox') and selects parent
        flushes.clear()
        cut_payload = win.cut_selected()
        self.assertTrue(flushes)
        self.assertIsNotNone(cut_payload)
        self.assertEqual(len(root_box.children), 0)
        self.assertEqual(win.design_canvas.selected_uuid, root_box.uuid)
        self.assertTrue(win.document.commands.can_undo)
        self.assertEqual(win.document.commands._undo[-1].description, 'Cut GtkBox')

        # Paste restores non-colliding IDs verbatim and selects pasted root
        win.paste()
        self.assertEqual(len(root_box.children), 1)
        pasted = root_box.children[0]
        self.assertEqual(pasted.id, 'card')
        self.assertEqual(pasted.children[0].id, 'entry1')
        self.assertEqual(pasted.children[1].properties['mnemonic-widget'], 'entry1')
        self.assertEqual(win.design_canvas.selected_uuid, pasted.uuid)

        # Undo paste -> selects root_box; undo cut -> restores original card & selects it
        self.assertTrue(win.undo())
        self.assertEqual(len(root_box.children), 0)
        self.assertTrue(win.undo())
        self.assertEqual(len(root_box.children), 1)
        self.assertIs(root_box.children[0], card)
        self.assertEqual(win.design_canvas.selected_uuid, card.uuid)

        # Cut & Paste non-root top-level sibling GtkAdjustment
        win.design_canvas.select_uuid(adj.uuid)
        self.pump_events(50)
        self.assertIsNotNone(win.cut_selected())
        self.assertEqual([o.uuid for o in win.document.objects], [win.document.root.uuid])
        self.assertEqual(win.design_canvas.selected_uuid, win.document.root.uuid)
        win.paste()
        self.assertEqual(len(win.document.objects), 2)
        self.assertEqual(win.document.objects[0].object_class, 'GtkAdjustment')
        self.assertEqual(win.document.objects[0].id, 'adj1')
        self.assertEqual(win.design_canvas.selected_uuid, win.document.objects[0].uuid)

        # Delete non-root top-level sibling uses same fallback
        self.assertTrue(win.delete_selected())
        self.assertEqual([o.uuid for o in win.document.objects], [win.document.root.uuid])
        self.assertEqual(win.design_canvas.selected_uuid, win.document.root.uuid)

        # Window close-request cancels clipboard cancellable
        cancellable = win._clipboard_cancellable
        self.assertFalse(cancellable.is_cancelled())
        win.close()
        self.pump_events(50)
        self._windows.remove(win)
        self.assertTrue(cancellable.is_cancelled())

    def test_paste_slot_target_toast_errors_enablement_and_focus_guard(self) -> None:
        """Paste honors slot targets, shows toasts on errors without mutating, and guards focus."""
        from gi.repository import Adw, Gtk
        from gtkdm.editor.widgets.placeholder import DesignPlaceholder

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="GtkFrame" id="frm"/>
    </child>
  </object>
</interface>
"""
        app, win, cb = self._make_app_window(xml)
        frm = win.document.get_item_by_id('frm')
        assert frm is not None

        copy_act = app.lookup_action('copy')
        cut_act = app.lookup_action('cut')
        paste_act = app.lookup_action('paste')
        del_act = app.lookup_action('delete')
        assert copy_act and cut_act and paste_act and del_act

        # Root selected -> copy/cut/delete disabled; empty clipboard -> paste disabled
        win.design_canvas.select_uuid(win.document.root.uuid)
        self.assertFalse(copy_act.get_enabled())
        self.assertFalse(cut_act.get_enabled())
        self.assertFalse(del_act.get_enabled())
        self.assertFalse(paste_act.get_enabled())

        # Clipboard change refreshes paste sensitivity
        cb.set_plain_text('<object class="GtkLabel" id="p_lbl"><property name="label">Slot</property></object>')
        self.assertTrue(paste_act.get_enabled())

        # notify::is-active refreshes paste sensitivity (Wayland focus-in)
        sync_calls: list[bool] = []
        orig_notify = win._on_state_changed
        win._on_state_changed = lambda: (sync_calls.append(True), orig_notify())  # type: ignore[misc]
        win.notify('is-active')
        self.assertTrue(sync_calls)
        win._on_state_changed = orig_notify

        # Track toasts
        toasts: list[str] = []
        orig_toast = win.show_toast
        win.show_toast = lambda msg, **kw: (toasts.append(msg), orig_toast(msg, **kw))[1]  # type: ignore[method-assign]

        # Select DesignPlaceholder inside empty GtkFrame -> paste directly into slot
        frm_w = win.design_canvas.get_widget(frm.uuid)
        assert frm_w is not None
        ph = frm_w.get_child()
        self.assertIsInstance(ph, DesignPlaceholder)
        win.design_canvas.select_widget(ph)
        self.assertFalse(copy_act.get_enabled())
        self.assertFalse(cut_act.get_enabled())
        self.assertFalse(del_act.get_enabled())
        win.paste()
        self.assertEqual(len(frm.children), 1)
        pasted = frm.children[0]
        self.assertEqual(pasted.id, 'p_lbl')

        # Frame is now full -> pasting again shows toast with zero mutation
        undo_len = len(win.document.commands._undo)
        win.paste()
        self.assertEqual(len(frm.children), 1)
        self.assertEqual(len(win.document.commands._undo), undo_len)
        self.assertTrue(toasts)

        # Invalid custom MIME payload -> toast with zero mutation
        toasts.clear()
        cb.set_custom_xml('<interface><object class="GtkWindow"/></interface>')
        win.paste()
        self.assertEqual(len(frm.children), 1)
        self.assertEqual(len(win.document.commands._undo), undo_len)
        self.assertTrue(toasts)

        # Focus guard blocks app.copy / app.cut / app.paste inside EntryRow and modal dialog
        win.design_canvas.select_uuid(pasted.uuid)
        win.inspector.object_id.grab_focus()
        self.pump_events(50)
        cb.clear()
        copy_act.activate(None)
        self.assertFalse(cb.has_pasteable_format())
        cb.set_plain_text('<object class="GtkLabel"/>')
        cut_act.activate(None)
        self.assertEqual(len(frm.children), 1)
        paste_act.activate(None)
        self.assertEqual(len(frm.children), 1)

        dialog = Adw.AlertDialog.new('Modal', 'Guard')
        dialog.add_response('ok', 'OK')
        dialog.present(win)
        self.pump_events(100)
        cb.clear()
        copy_act.activate(None)
        self.assertFalse(cb.has_pasteable_format())
        dialog.force_close()
        self.pump_events(100)

    def test_paste_projection_error_rolls_back_document_stacks_and_preserves_canvas(self) -> None:
        """``ProjectionError`` during Paste leaves document, undo/redo stacks, and live canvas intact."""
        from gtkdm.editor.model.commands import AddWidgetCommand

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="root_box">
        <child>
          <object class="GtkLabel" id="existing_lbl">
            <property name="label">Keep me</property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        _app, win, cb = self._make_app_window(xml)
        root_box = win.document.get_item_by_id('root_box')
        existing_lbl = win.document.get_item_by_id('existing_lbl')
        assert root_box is not None and existing_lbl is not None

        # Seed BOTH undo and redo stacks so we verify neither is mutated on rollback.
        c1 = AddWidgetCommand(win.document, root_box.uuid, 'GtkLabel', obj_id='undo_lbl')
        c2 = AddWidgetCommand(win.document, root_box.uuid, 'GtkButton', obj_id='redo_btn')
        win.document.commands.push(c1)
        win.document.commands.push(c2)
        win.document.commands.undo()
        win.rebuild_canvas(select_uuid=existing_lbl.uuid)
        self.pump_events(50)

        undo_before = list(win.document.commands._undo)
        redo_before = list(win.document.commands._redo)
        slots_before = dict(win.document._editor_slots)
        grid_dims_before = dict(win.document._editor_grid_dims)
        xml_before = win.document.to_xml_string()
        live_root_before = win.design_canvas.root
        live_proj_before = win.design_canvas.projection
        selected_before = win.design_canvas.selected_uuid

        toasts: list[str] = []
        orig_toast = win.show_toast
        win.show_toast = lambda msg, **kw: (toasts.append(msg), orig_toast(msg, **kw))[1]  # type: ignore[method-assign]

        # Track state-change notifications and verify rollback triggers notification
        state_changes: list[bool] = []
        orig_notify = win._on_state_changed
        win._on_state_changed = lambda: (state_changes.append(True), orig_notify())  # type: ignore[misc]

        cb.set_plain_text('<object class="NonExistentGtkWidgetClass" id="bad_widget"/>')
        results: list[object] = []
        win.paste(on_complete=lambda item: results.append(item))
        self.pump_events(50)

        self.assertEqual(results, [None])
        self.assertTrue(toasts)
        self.assertIn('Cannot paste widget:', toasts[-1])
        self.assertTrue(state_changes)

        # Document, transient bounds, and BOTH undo & redo stacks completely untouched
        self.assertEqual(win.document.to_xml_string(), xml_before)
        self.assertIsNone(win.document.get_item_by_id('bad_widget'))
        self.assertEqual(win.document._editor_slots, slots_before)
        self.assertEqual(win.document._editor_grid_dims, grid_dims_before)
        self.assertEqual(win.document.commands._undo, undo_before)
        self.assertEqual(win.document.commands._redo, redo_before)

        # Existing live canvas widget tree, projection, and selection stay completely intact
        self.assertIs(win.design_canvas.root, live_root_before)
        self.assertIs(win.design_canvas.projection, live_proj_before)
        self.assertEqual(win.design_canvas.selected_uuid, selected_before)
        self.assertIsNotNone(win.design_canvas.get_widget(existing_lbl.uuid))
        self.assertIs(win.inspector._item, existing_lbl)

    def test_paste_unprojectable_multicell_widget_rolls_back_grid_dimensions(self) -> None:
        """Unprojectable multi-cell widget pasted into ``GtkGrid`` rolls back grid dims and stacks."""
        from gtkdm.editor.model.commands import AddWidgetCommand

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="GtkGrid" id="grid">
        <child>
          <object class="GtkLabel" id="cell_lbl">
            <property name="label">Keep</property>
            <layout>
              <property name="column">0</property>
              <property name="row">0</property>
            </layout>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        _app, win, cb = self._make_app_window(xml)
        grid = win.document.get_item_by_id('grid')
        cell_lbl = win.document.get_item_by_id('cell_lbl')
        assert grid is not None and cell_lbl is not None

        # Seed both undo and redo stacks and verify default grid dimensions are smaller than 4x4.
        c1 = AddWidgetCommand(
            win.document,
            grid.uuid,
            'GtkLabel',
            layout={'column': '1', 'row': '0'},
            obj_id='undo_grid_lbl',
        )
        c2 = AddWidgetCommand(
            win.document,
            grid.uuid,
            'GtkButton',
            layout={'column': '2', 'row': '0'},
            obj_id='redo_grid_btn',
        )
        win.document.commands.push(c1)
        win.document.commands.push(c2)
        win.document.commands.undo()
        win.rebuild_canvas(select_uuid=grid.uuid)
        self.pump_events(50)

        dims_before = win.document.get_grid_dimensions(grid.uuid)
        self.assertLess(dims_before[0], 4)
        self.assertLess(dims_before[1], 4)
        undo_before = list(win.document.commands._undo)
        redo_before = list(win.document.commands._redo)
        xml_before = win.document.to_xml_string()

        toasts: list[str] = []
        orig_toast = win.show_toast
        win.show_toast = lambda msg, **kw: (toasts.append(msg), orig_toast(msg, **kw))[1]  # type: ignore[method-assign]

        cb.set_plain_text(
            '<object class="NonExistentGtkWidgetClass" id="bad_grid_widget">'
            '<layout>'
            '<property name="column-span">4</property>'
            '<property name="row-span">4</property>'
            '</layout>'
            '</object>'
        )
        results: list[object] = []
        win.paste(on_complete=lambda item: results.append(item))
        self.pump_events(50)

        self.assertEqual(results, [None])
        self.assertTrue(toasts)
        self.assertIn('Cannot paste widget:', toasts[-1])
        self.assertEqual(win.document.get_grid_dimensions(grid.uuid), dims_before)
        self.assertEqual(win.document.to_xml_string(), xml_before)
        self.assertIsNone(win.document.get_item_by_id('bad_grid_widget'))
        self.assertEqual(win.document.commands._undo, undo_before)
        self.assertEqual(win.document.commands._redo, redo_before)


if __name__ == '__main__':
    unittest.main()
