"""Tier 2 GTK 4 tests for ``DesignCanvas``, ``RootManager``, and ``WidgetSelector``."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import Adw, Gdk, Gio, Gtk  # noqa: E402

from gtkdm.channels import reset_channel_factory  # noqa: E402
from gtkdm.editor.model import DESIGN_CANVAS_CSS_CLASS, Document, SELECTED_CSS_CLASS  # noqa: E402
from gtkdm.editor.projection import CanvasProjection  # noqa: E402
from gtkdm.editor.widgets.editors.gallery import WidgetSelector  # noqa: E402
from gtkdm.editor.widgets.window import Root, RootManager  # noqa: E402
from tests.gtk.harness import GtkTestCase  # noqa: E402


class TestRootManagerAndProjectionSizeSync(GtkTestCase):
    """Verify ``CanvasProjection`` size sync, ``RootManager`` shrinking/commit, and ``WidgetSelector``."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def test_canvas_projection_syncs_default_size_to_root_size_request(self) -> None:
        """``CanvasProjection.from_document`` syncs positive ``default-width``/``default-height`` to size request."""
        doc = Document.new_empty()
        proj = CanvasProjection.from_document(doc)
        self.assertEqual(proj.root.get_size_request(), (600, 400))

        # Updated dimensions propagate on fresh projection
        doc.set_property(doc.root.uuid, 'default-width', '480')
        doc.set_property(doc.root.uuid, 'default-height', '320')
        proj2 = CanvasProjection.from_document(doc)
        self.assertEqual(proj2.root.get_size_request(), (480, 320))

    def test_root_manager_shrinks_to_min_floor_and_commits_on_drag_end(self) -> None:
        """``RootManager`` allows shrinking down to ``MIN_WIDTH``/``MIN_HEIGHT`` and emits commit on drag-end."""
        Adw.init()
        canvas = Gtk.Fixed()
        canvas.set_size_request(800, 600)
        commits: list[tuple[Root, int, int]] = []
        manager = RootManager(
            canvas,
            on_resize_commit=lambda root_widget, w, h: commits.append((root_widget, w, h)),
        )
        self.assertEqual(RootManager.MIN_WIDTH, 120)
        self.assertEqual(RootManager.MIN_HEIGHT, 80)

        doc = Document.new_empty()
        proj = CanvasProjection.from_document(doc)
        canvas.put(proj.root, 20, 20)
        self.mount_widget(canvas)

        # Simulate south-east shrink below current 600x400 and below minimum floor
        manager.target_window = proj.root
        manager.resize_mode = RootManager.ResizeMode.SOUTH_EAST
        manager._initial_rect = (20, 20, 600, 400)

        # Shrink to 350x250 (smaller than default_width=600, default_height=400)
        manager.on_drag_update(manager.drag_ctrl, -250.0, -150.0)
        self.assertEqual(proj.root.get_size_request(), (350, 250))

        # Clamp below floor to 120x80
        manager.on_drag_update(manager.drag_ctrl, -550.0, -390.0)
        self.assertEqual(proj.root.get_size_request(), (120, 80))

        # drag-end emits commit with clamped final dimensions and resets state
        manager.on_drag_end(manager.drag_ctrl, -550.0, -390.0)
        self.assertEqual(len(commits), 1)
        self.assertIs(commits[0][0], proj.root)
        self.assertEqual((commits[0][1], commits[0][2]), (120, 80))
        self.assertIsNone(manager.target_window)
        self.assertEqual(manager.resize_mode, RootManager.ResizeMode.NONE)

        # No-op drag (zero offset) does not emit commit
        manager.target_window = proj.root
        manager.resize_mode = RootManager.ResizeMode.EAST
        manager._initial_rect = (20, 20, 120, 80)
        manager.on_drag_end(manager.drag_ctrl, 0.0, 0.0)
        self.assertEqual(len(commits), 1)

    def test_widget_selector_notifies_callback_on_activation(self) -> None:
        """``WidgetSelector`` invokes ``on_widget_selected`` with chosen spec and coordinates."""
        Adw.init()
        chosen: list[tuple[str, float, float]] = []
        selector = WidgetSelector(
            xpos=48.0,
            ypos=72.0,
            on_widget_selected=lambda spec, x, y: chosen.append((spec.gtype_name, x, y)),
        )
        host = Gtk.Fixed()
        selector.set_parent(host)
        self.mount_widget(host)

        first_spec = selector.gallery.model.get_item(0)
        self.assertIsNotNone(first_spec)
        selector.on_select(selector.gallery.icon_view, 0)

        self.assertEqual(len(chosen), 1)
        self.assertEqual(chosen[0], (first_spec.gtype_name, 48.0, 72.0))
        selector.unparent()


class TestDesignCanvas(GtkTestCase):
    """Verify deep ``DesignCanvas`` controller lifecycle, gestures, resize, and insertion seams."""

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def _make_canvas(self, **callbacks):
        """Construct a mounted ``Gtk.Fixed`` + ``DesignCanvas`` test harness."""
        from gtkdm.editor.canvas import DesignCanvas

        Adw.init()
        surface = Gtk.Fixed()
        surface.add_css_class(DESIGN_CANVAS_CSS_CLASS)
        surface.set_size_request(900, 700)
        menu = Gio.Menu()
        menu.append('Delete', 'win.delete')
        design_canvas = DesignCanvas(surface, menu, **callbacks)
        self.mount_widget(surface)
        return surface, menu, design_canvas

    def test_single_instance_controllers_do_not_accumulate_across_rebuilds(self) -> None:
        """Repeated ``mount()`` and ``rebuild()`` calls never stack duplicate controllers on ``Gtk.Fixed``."""
        surface, _menu, design_canvas = self._make_canvas()
        initial_count = surface.observe_controllers().get_n_items()
        self.assertGreaterEqual(initial_count, 4)

        doc = Document.new_empty()
        layout = doc.root.children[0]
        design_canvas.mount(doc, select_uuid=layout.uuid)
        self.assertEqual(surface.observe_controllers().get_n_items(), initial_count)

        for _ in range(5):
            design_canvas.rebuild(select_uuid=layout.uuid)
            self.assertEqual(surface.observe_controllers().get_n_items(), initial_count)

        # Mounting a brand-new document keeps controller count strictly constant
        doc2 = Document.new_empty()
        design_canvas.mount(doc2)
        self.assertEqual(surface.observe_controllers().get_n_items(), initial_count)

    def test_selection_lifecycle_css_class_and_empty_canvas_deselection(self) -> None:
        """Selecting widgets toggles ``design-selected`` and notifies ``on_selection_changed``."""
        selections: list[tuple[str | None, Gtk.Widget | None]] = []
        surface, _menu, design_canvas = self._make_canvas(
            on_selection_changed=lambda item, widget: selections.append(
                (item.uuid if item is not None else None, widget)
            ),
        )

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', properties={'label': 'Hi'}, obj_id='lbl1')
        design_canvas.mount(doc, select_uuid=layout.uuid)

        layout_widget = design_canvas.get_widget(layout.uuid)
        lbl_widget = design_canvas.get_widget(lbl.uuid)
        assert layout_widget is not None and lbl_widget is not None

        self.assertIs(design_canvas.selected_widget, layout_widget)
        self.assertEqual(design_canvas.selected_uuid, layout.uuid)
        self.assertTrue(layout_widget.has_css_class(SELECTED_CSS_CLASS))
        self.assertEqual(selections[-1], (layout.uuid, layout_widget))

        # Switch selection to child widget
        design_canvas.select_widget(lbl_widget)
        self.assertFalse(layout_widget.has_css_class(SELECTED_CSS_CLASS))
        self.assertTrue(lbl_widget.has_css_class(SELECTED_CSS_CLASS))
        self.assertEqual(design_canvas.selected_uuid, lbl.uuid)
        self.assertEqual(selections[-1], (lbl.uuid, lbl_widget))

        # Selecting the canvas surface deselects cleanly
        design_canvas.select_widget(surface)
        self.assertIsNone(design_canvas.selected_widget)
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertFalse(lbl_widget.has_css_class(SELECTED_CSS_CLASS))
        self.assertEqual(selections[-1], (None, None))

        # Selecting by UUID works and invalid UUID returns False
        self.assertTrue(design_canvas.select_uuid(lbl.uuid))
        self.assertEqual(design_canvas.selected_uuid, lbl.uuid)
        self.assertFalse(design_canvas.select_uuid('__missing'))

    def test_root_resize_commit_undo_redo_and_save_reload_persistence(self) -> None:
        """Root resize commits ``ResizeRootCommand``, skips no-ops, supports undo/redo, and persists to XML."""
        mutated_calls: list[int] = []
        _surface, _menu, design_canvas = self._make_canvas(
            on_document_mutated=lambda: mutated_calls.append(1),
        )

        doc = Document.new_empty()
        layout = doc.root.children[0]
        design_canvas.mount(doc, select_uuid=layout.uuid)
        self.assertEqual(design_canvas.root.get_size_request(), (600, 400))

        # Simulate RootManager drag-end resizing from 600x400 to 443x293 (snapped -> 440x296)
        mgr = design_canvas.root_manager
        mgr.target_window = design_canvas.root
        mgr.resize_mode = RootManager.ResizeMode.SOUTH_EAST
        mgr._initial_rect = (20, 20, 600, 400)
        mgr.on_drag_end(mgr.drag_ctrl, -157.0, -107.0)

        self.assertEqual(doc.root.properties['default-width'], '440')
        self.assertEqual(doc.root.properties['default-height'], '296')
        self.assertEqual(design_canvas.root.get_size_request(), (440, 296))
        self.assertEqual(design_canvas.selected_uuid, layout.uuid)
        self.assertEqual(len(mutated_calls), 1)

        # No-op resize to same snapped dimensions does not push a duplicate command
        self.assertFalse(design_canvas.resize_root(441, 295))
        self.assertEqual(len(mutated_calls), 1)

        # Undo restores 600x400 visually and in model
        self.assertIsNotNone(doc.commands.undo())
        design_canvas.rebuild(select_uuid=layout.uuid)
        self.assertEqual(doc.root.properties['default-width'], '600')
        self.assertEqual(doc.root.properties['default-height'], '400')
        self.assertEqual(design_canvas.root.get_size_request(), (600, 400))

        # Redo reapplies 440x296
        self.assertIsNotNone(doc.commands.redo())
        design_canvas.rebuild(select_uuid=layout.uuid)
        self.assertEqual(design_canvas.root.get_size_request(), (440, 296))

        # Save to .ui and reload into DesignCanvas preserves 440x296
        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / 'resized.ui'
            doc.save_to_file(out_path)
            reloaded = Document.from_file(out_path)
            design_canvas.mount(reloaded)
            self.assertEqual(design_canvas.root.get_size_request(), (440, 296))

    def test_move_selected_layout_child_pushes_snapped_command(self) -> None:
        """``move_selected_layout_child`` pushes ``MoveLayoutChildCommand`` and notifies mutation."""
        mutated_calls: list[int] = []
        _surface, _menu, design_canvas = self._make_canvas(
            on_document_mutated=lambda: mutated_calls.append(1),
        )

        doc = Document.new_empty()
        layout = doc.root.children[0]
        mon = doc.add_child(layout.uuid, 'TextMonitor', obj_id='mon1')
        design_canvas.mount(doc, select_uuid=mon.uuid)

        self.assertTrue(design_canvas.move_selected_layout_child(35, 19))
        self.assertEqual(mon.layout.get('transform'), 'translate(32, 16)')
        self.assertEqual(design_canvas.selected_uuid, mon.uuid)
        self.assertEqual(len(mutated_calls), 1)

        # No-op move to same snapped coordinates returns False
        self.assertFalse(design_canvas.move_selected_layout_child(33, 17))
        self.assertEqual(len(mutated_calls), 1)

    def test_secondary_click_opens_wired_widget_selector_and_widget_context_menu(self) -> None:
        """Canvas secondary click wires ``WidgetSelector``; widget secondary click selects + opens menu."""
        add_requests: list[tuple[str, str | None, dict[str, str] | None]] = []
        surface, _menu, design_canvas = self._make_canvas(
            on_add_widget_requested=lambda gtype, *, parent_uuid=None, layout=None: add_requests.append(
                (gtype, parent_uuid, layout)
            ),
        )

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', properties={'label': 'Hi'}, obj_id='lbl1')
        design_canvas.mount(doc, select_uuid=layout.uuid)

        # 1. Canvas secondary click opens WidgetSelector and wires activation to on_add_widget_requested
        design_canvas.open_widget_selector(75.0, 99.0)
        popover = design_canvas.active_popover
        self.assertIsInstance(popover, WidgetSelector)
        assert isinstance(popover, WidgetSelector)

        first_spec = popover.gallery.model.get_item(0)
        self.assertIsNotNone(first_spec)
        popover.on_select(popover.gallery.icon_view, 0)

        self.assertEqual(len(add_requests), 1)
        gtype_name, parent_uuid, req_layout = add_requests[0]
        self.assertEqual(gtype_name, first_spec.gtype_name)
        self.assertEqual(parent_uuid, layout.uuid)
        self.assertIsNotNone(req_layout)
        assert req_layout is not None
        self.assertIn('transform', req_layout)
        self.assertTrue(req_layout['transform'].startswith('translate('))

        # 2. Widget secondary click selects widget and opens PopoverMenu
        lbl_widget = design_canvas.get_widget(lbl.uuid)
        assert lbl_widget is not None
        design_canvas.open_widget_context_menu(lbl_widget, 10.0, 12.0)
        self.assertEqual(design_canvas.selected_uuid, lbl.uuid)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)


if __name__ == '__main__':
    unittest.main()
