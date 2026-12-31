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
from gtkdm.editor.model import (  # noqa: E402
    DESIGN_CANVAS_CSS_CLASS,
    DESIGN_LAYOUT_CSS_CLASS,
    DRAGGING_CSS_CLASS,
    Document,
    SELECTED_CSS_CLASS,
)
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

    def test_disabled_widgets_are_selectable_context_clickable_and_draggable(self) -> None:
        """Insensitive controls and disabled subtrees remain clickable, right-clickable, and draggable."""
        surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]

        doc = Document.new_empty()
        layout = doc.root.children[0]
        cmd = doc.add_child(
            layout.uuid,
            'CommandButton',
            obj_id='cmd1',
            layout={'transform': 'translate(40, 40)'},
        )
        btn = doc.add_child(
            layout.uuid,
            'GtkButton',
            properties={'label': 'Disabled', 'sensitive': 'False'},
            obj_id='btn1',
            layout={'transform': 'translate(40, 120)'},
        )
        box = doc.add_child(
            layout.uuid,
            'GtkBox',
            properties={'sensitive': 'False'},
            obj_id='box1',
            layout={'transform': 'translate(40, 200)'},
        )
        lbl = doc.add_child(box.uuid, 'GtkLabel', properties={'label': 'Nested'}, obj_id='lbl1')

        design_canvas.mount(doc, select_uuid=layout.uuid)
        window.present()
        self.pump_events(200)

        def center_on_canvas(item_uuid: str) -> tuple[float, float]:
            w = design_canvas.get_widget(item_uuid)
            assert w is not None
            ok, rect = w.compute_bounds(surface)
            self.assertTrue(ok)
            self.assertGreater(rect.size.width, 0)
            self.assertGreater(rect.size.height, 0)
            return (
                rect.origin.x + rect.size.width / 2.0,
                rect.origin.y + rect.size.height / 2.0,
            )

        # Verify all three targets are genuinely insensitive on the live canvas
        for item in (cmd, btn, lbl):
            w = design_canvas.get_widget(item.uuid)
            assert w is not None
            self.assertFalse(w.is_sensitive(), f'{item.id} should be insensitive at edit time')

        # 1. Canvas primary click in CAPTURE phase picks and selects every insensitive target
        for item in (cmd, btn, lbl):
            cx, cy = center_on_canvas(item.uuid)
            design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, cx, cy)
            design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, cx, cy)
            self.assertEqual(
                design_canvas.selected_uuid,
                item.uuid,
                f'Primary click on insensitive {item.object_class} ({item.id}) did not select it',
            )

        # 2. Canvas secondary click on insensitive CommandButton selects it and opens a sensitive menu
        design_canvas.clear_selection()
        cx, cy = center_on_canvas(cmd.uuid)
        design_canvas._on_canvas_secondary_click(design_canvas._secondary_click, 1, cx, cy)
        self.assertEqual(design_canvas.selected_uuid, cmd.uuid)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)
        assert design_canvas.active_popover is not None
        self.assertTrue(
            design_canvas.active_popover.is_sensitive(),
            'Context menu opened for insensitive widget must itself remain sensitive',
        )

        # 3. Dragging an insensitive free-positioned widget moves it via MoveLayoutChildCommand
        design_canvas.select_uuid(layout.uuid)
        cx, cy = center_on_canvas(cmd.uuid)
        design_canvas._on_child_drag_begin(design_canvas._child_drag, cx, cy)
        design_canvas._on_child_drag_end(design_canvas._child_drag, 24.0, 16.0)
        self.assertEqual(cmd.layout.get('transform'), 'translate(64, 56)')
        self.assertEqual(design_canvas.selected_uuid, cmd.uuid)

        # 4. Canvas click & drag controllers run in CAPTURE phase
        self.assertEqual(
            design_canvas._primary_click.get_propagation_phase(),
            Gtk.PropagationPhase.CAPTURE,
        )
        self.assertEqual(
            design_canvas._secondary_click.get_propagation_phase(),
            Gtk.PropagationPhase.CAPTURE,
        )
        self.assertEqual(
            design_canvas._child_drag.get_propagation_phase(),
            Gtk.PropagationPhase.CAPTURE,
        )

    def test_successive_click_cycling_resets_reverse_drag_and_context_menu(self) -> None:
        """Successive clicks cycle Gtk.Widget ancestors -> None -> leaf, with reset/Shift/drag/menu rules."""
        surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]

        doc = Document.new_empty()
        layout = doc.root.children[0]
        box = doc.add_child(
            layout.uuid,
            'GtkBox',
            properties={'orientation': 'vertical', 'spacing': '8'},
            obj_id='box1',
            layout={'transform': 'translate(32, 32)'},
        )
        lbl_a = doc.add_child(box.uuid, 'GtkLabel', properties={'label': 'AlphaLabel'}, obj_id='lbl_a')
        lbl_b = doc.add_child(box.uuid, 'GtkLabel', properties={'label': 'BetaLabel'}, obj_id='lbl_b')

        design_canvas.mount(doc)
        window.present()
        self.pump_events(200)

        def center_of(item_uuid: str) -> tuple[float, float]:
            w = design_canvas.get_widget(item_uuid)
            assert w is not None
            ok, rect = w.compute_bounds(surface)
            self.assertTrue(ok)
            return (
                rect.origin.x + rect.size.width / 2.0,
                rect.origin.y + rect.size.height / 2.0,
            )

        def click(x: float, y: float) -> None:
            design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, x, y)
            design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, x, y)

        ax, ay = center_of(lbl_a.uuid)
        bx, by = center_of(lbl_b.uuid)

        # 1. Full forward cycle: lbl_a -> box1 -> layout -> root -> None -> lbl_a
        expected_cycle = [lbl_a.uuid, box.uuid, layout.uuid, doc.root.uuid, None, lbl_a.uuid]
        for expected in expected_cycle:
            click(ax, ay)
            self.assertEqual(design_canvas.selected_uuid, expected)

        # 2. Reverse (Shift+click) steps backward: lbl_a -> None -> root -> layout -> box1 -> lbl_a
        for expected in (None, doc.root.uuid, layout.uuid, box.uuid, lbl_a.uuid):
            design_canvas._cycle_selection_at(ax, ay, reverse=True)
            self.assertEqual(design_canvas.selected_uuid, expected)

        # 3. Clicking a different leaf mid-cycle resets immediately to that leaf
        click(ax, ay)  # now at box1
        self.assertEqual(design_canvas.selected_uuid, box.uuid)
        click(bx, by)  # different leaf -> resets to lbl_b
        self.assertEqual(design_canvas.selected_uuid, lbl_b.uuid)

        # 4. External selection resets cycle
        click(bx, by)  # now at box1
        self.assertEqual(design_canvas.selected_uuid, box.uuid)
        design_canvas.select_uuid(lbl_a.uuid)  # external selection
        click(bx, by)  # starts fresh at lbl_b
        self.assertEqual(design_canvas.selected_uuid, lbl_b.uuid)

        # 5. Clicking empty canvas space unselects all and resets cycle
        click(2.0, 2.0)
        self.assertIsNone(design_canvas.selected_uuid)
        click(ax, ay)
        self.assertEqual(design_canvas.selected_uuid, lbl_a.uuid)

        # 6. Right-click inside cycled ancestor preserves selection; outside resets to clicked leaf
        click(ax, ay)  # cycled to box1
        self.assertEqual(design_canvas.selected_uuid, box.uuid)
        design_canvas._on_canvas_secondary_click(design_canvas._secondary_click, 1, bx, by)
        self.assertEqual(design_canvas.selected_uuid, box.uuid)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)

        design_canvas.select_uuid(lbl_a.uuid)
        design_canvas._on_canvas_secondary_click(design_canvas._secondary_click, 1, bx, by)
        self.assertEqual(design_canvas.selected_uuid, lbl_b.uuid)

        # 7. Dragging after cycling up to free-positioned box1 moves box1 without advancing click cycle
        design_canvas.clear_selection()
        click(ax, ay)  # lbl_a
        click(ax, ay)  # box1 (free-positioned in layout)
        self.assertEqual(design_canvas.selected_uuid, box.uuid)
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, ax, ay)
        design_canvas._on_child_drag_begin(design_canvas._child_drag, ax, ay)
        design_canvas._on_child_drag_update(design_canvas._child_drag, 24.0, 16.0)
        design_canvas._on_child_drag_end(design_canvas._child_drag, 24.0, 16.0)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, ax + 24.0, ay + 16.0)
        self.assertEqual(box.layout.get('transform'), 'translate(56, 48)')
        self.assertEqual(design_canvas.selected_uuid, box.uuid)

    def test_notebook_tab_switching_and_root_header_direct_selection(self) -> None:
        """Clicking a GtkNotebook tab switches pages and cycles widgets; Root header selects Root directly."""
        surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <property name="default-width">500</property>
    <property name="default-height">350</property>
    <child>
      <object class="GtkNotebook" id="nb1">
        <property name="sensitive">False</property>
        <child>
          <object class="GtkNotebookPage">
            <property name="child">
              <object class="GtkLabel" id="page1_lbl">
                <property name="label">Page One</property>
              </object>
            </property>
            <property name="tab">
              <object class="GtkLabel" id="tab1_lbl">
                <property name="label">First Tab</property>
              </object>
            </property>
          </object>
        </child>
        <child>
          <object class="GtkNotebookPage">
            <property name="child">
              <object class="GtkLabel" id="page2_lbl">
                <property name="label">Page Two</property>
              </object>
            </property>
            <property name="tab">
              <object class="GtkLabel" id="tab2_lbl">
                <property name="label">Second Tab</property>
              </object>
            </property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        nb_item = doc.get_item_by_id('nb1')
        tab2_item = doc.get_item_by_id('tab2_lbl')
        page2_item = doc.get_item_by_id('page2_lbl')
        assert nb_item is not None and tab2_item is not None and page2_item is not None

        design_canvas.mount(doc)
        window.present()
        self.pump_events(200)

        nb_widget = design_canvas.get_widget(nb_item.uuid)
        tab2_widget = design_canvas.get_widget(tab2_item.uuid)
        assert isinstance(nb_widget, Gtk.Notebook) and tab2_widget is not None
        self.assertFalse(nb_widget.is_sensitive())
        self.assertEqual(nb_widget.get_current_page(), 0)

        ok, rect = tab2_widget.compute_bounds(surface)
        self.assertTrue(ok)
        tx = rect.origin.x + rect.size.width / 2.0
        ty = rect.origin.y + rect.size.height / 2.0

        # 1st click on Tab 2 switches notebook to page 1 and selects tab2_lbl
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, tx, ty)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, tx, ty)
        self.assertEqual(nb_widget.get_current_page(), 1)
        self.assertEqual(design_canvas.selected_uuid, tab2_item.uuid)

        # 2nd click on Tab 2 cycles up to GtkNotebook (skipping non-widget GtkNotebookPage)
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, tx, ty)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, tx, ty)
        self.assertEqual(design_canvas.selected_uuid, nb_item.uuid)

        # 3rd click cycles to Root, 4th to None, 5th wraps back to tab2_lbl
        for expected in (doc.root.uuid, None, tab2_item.uuid):
            design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, tx, ty)
            design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, tx, ty)
            self.assertEqual(design_canvas.selected_uuid, expected)

        # Clicking Root header selects Root directly without cycling
        assert isinstance(design_canvas.root, Root)
        ok, hrect = design_canvas.root._header.compute_bounds(surface)
        self.assertTrue(ok)
        hx = hrect.origin.x + hrect.size.width / 2.0
        hy = hrect.origin.y + hrect.size.height / 2.0
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, hx, hy)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, hx, hy)
        self.assertEqual(design_canvas.selected_uuid, doc.root.uuid)

    def test_placeholder_projection_selection_cycling_and_right_click_insertion(self) -> None:
        """Placeholders project into containers, cycle selection, and target ``WidgetSelector`` to their slot."""
        from gtkdm.editor.widgets.placeholder import DesignPlaceholder

        selections: list[tuple[str | None, Gtk.Widget | None]] = []
        add_requests: list[tuple[str, dict]] = []
        surface, _menu, design_canvas = self._make_canvas(
            on_selection_changed=lambda item, w: selections.append((item.uuid if item else None, w)),
            on_add_widget_requested=lambda gtype, **kw: add_requests.append((gtype, kw)),
        )

        # 1. GtkPaned projects two placeholders with start/end hints
        paned_doc = Document.new_empty(child_class='GtkPaned')
        paned_item = paned_doc.root.children[0]
        design_canvas.mount(paned_doc)
        self.pump_events(150)

        paned_w = design_canvas.get_widget(paned_item.uuid)
        assert isinstance(paned_w, Gtk.Paned)
        start_ph = paned_w.get_start_child()
        end_ph = paned_w.get_end_child()
        self.assertIsInstance(start_ph, DesignPlaceholder)
        self.assertIsInstance(end_ph, DesignPlaceholder)
        assert isinstance(end_ph, DesignPlaceholder)
        self.assertIsNone(end_ph.get_first_child())
        self.assertEqual(end_ph.to_slot_target().child_name, 'end-child')

        # Left-click end placeholder: selects placeholder, inspects parent paned, cycles [ph, paned, root, None]
        ok, rect = end_ph.compute_bounds(surface)
        self.assertTrue(ok)
        cx = rect.origin.x + rect.size.width / 2.0
        cy = rect.origin.y + rect.size.height / 2.0

        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, cx, cy)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, cx, cy)
        self.assertIs(design_canvas.selected_placeholder, end_ph)
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertTrue(end_ph.has_css_class(SELECTED_CSS_CLASS))
        self.assertEqual(selections[-1][0], paned_item.uuid)
        self.assertIs(selections[-1][1], paned_w)

        # 2nd click cycles up to GtkPaned itself
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, cx, cy)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, cx, cy)
        self.assertIsNone(design_canvas.selected_placeholder)
        self.assertEqual(design_canvas.selected_uuid, paned_item.uuid)

        # 3rd click -> root, 4th -> None, 5th -> back to end_ph
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, cx, cy)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, cx, cy)
        self.assertEqual(design_canvas.selected_uuid, paned_doc.root.uuid)
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, cx, cy)
        design_canvas._on_canvas_primary_release(design_canvas._primary_click, 1, cx, cy)
        self.assertIsNone(design_canvas.selected_widget)

        # Right-click end placeholder selects placeholder and opens PopoverMenu context menu
        design_canvas._on_canvas_secondary_click(design_canvas._secondary_click, 1, cx, cy)
        self.assertIs(design_canvas.selected_placeholder, end_ph)
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)

        # Direct open_widget_selector still targets end-child when invoked programmatically
        design_canvas.open_widget_selector(cx, cy, slot_target=end_ph.to_slot_target())
        self.assertIsInstance(design_canvas.active_popover, WidgetSelector)
        selector = design_canvas.active_popover
        assert isinstance(selector, WidgetSelector)
        selector.on_select(selector.gallery.icon_view, 0)
        self.assertEqual(len(add_requests), 1)
        _gtype, kw = add_requests[0]
        self.assertEqual(kw['parent_uuid'], paned_item.uuid)
        self.assertEqual(kw['child_name'], 'end-child')
        self.assertTrue(kw['is_property_child'])

    def test_mainwindow_placeholder_palette_insertion_grid_auto_place_and_action_sync(self) -> None:
        """``MainWindow`` routes palette clicks to selected placeholders/grid cells and disables delete/move."""
        from gtkdm.editor.app import Application
        from gtkdm.editor.widgets.placeholder import DesignPlaceholder

        app = Application()
        app.register()
        app.activate()
        self.pump_events(150)
        win = app.window
        assert win is not None
        try:
            # Mount a GtkGrid (3x3 default -> 9 placeholders)
            win.new_design(child_class='GtkGrid')
            self.pump_events(100)
            grid_item = win.document.root.children[0]
            grid_w = win.design_canvas.get_widget(grid_item.uuid)
            assert isinstance(grid_w, Gtk.Grid)

            # Find placeholder at (2, 1) and select it
            ph_2_1 = grid_w.get_child_at(2, 1)
            self.assertIsInstance(ph_2_1, DesignPlaceholder)
            assert isinstance(ph_2_1, DesignPlaceholder)
            self.assertEqual((ph_2_1.props.grid_column, ph_2_1.props.grid_row), (2, 1))

            win.design_canvas.select_widget(ph_2_1)
            self.assertIs(win.design_canvas.selected_placeholder, ph_2_1)
            self.assertIsNone(win.design_canvas.selected_uuid)
            # Delete / move-up / move-down are disabled while placeholder is selected
            self.assertFalse(app.lookup_action('delete').get_enabled())
            self.assertFalse(app.lookup_action('move-up').get_enabled())
            self.assertFalse(app.lookup_action('move-down').get_enabled())
            self.assertFalse(win.delete_selected())

            # Palette insertion places widget at (2, 1)
            created = win.add_widget('GtkLabel')
            assert created is not None
            self.assertEqual(created.layout, {'column': '2', 'row': '1'})

            # Selecting GtkGrid itself and inserting auto-places at first unoccupied cell (0, 0)
            win.design_canvas.select_uuid(grid_item.uuid)
            created2 = win.add_widget('GtkLabel')
            assert created2 is not None
            self.assertEqual(created2.layout, {'column': '0', 'row': '0'})

            # Exported XML never contains DesignPlaceholder
            self.assertNotIn('DesignPlaceholder', win.document.to_xml_string())
        finally:
            win.destroy()
            self.pump_events(50)

    def test_child_drag_live_preview_outline_noop_and_cancel(self) -> None:
        """Dragging a free-positioned child previews snapped drop position with ``design-dragging``."""
        surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]

        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(
            layout.uuid,
            'GtkLabel',
            properties={'label': 'Draggable'},
            obj_id='drag_lbl',
            layout={'transform': 'translate(32, 40)'},
        )

        design_canvas.mount(doc)
        window.present()
        self.pump_events(200)

        layout_w = design_canvas.get_widget(layout.uuid)
        lbl_w = design_canvas.get_widget(lbl.uuid)
        assert isinstance(layout_w, Gtk.Fixed) and isinstance(lbl_w, Gtk.Widget)

        ok, rect = lbl_w.compute_bounds(surface)
        self.assertTrue(ok)
        cx = rect.origin.x + rect.size.width / 2.0
        cy = rect.origin.y + rect.size.height / 2.0

        def child_xy(widget: Gtk.Widget) -> tuple[float, float]:
            tr = layout_w.get_child_transform(widget)
            return tr.to_translate() if tr is not None else (0.0, 0.0)

        # 1. Below threshold: no preview class, no position change
        design_canvas._on_child_drag_begin(design_canvas._child_drag, cx, cy)
        design_canvas._on_child_drag_update(design_canvas._child_drag, 1.0, 1.0)
        self.assertFalse(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (32.0, 40.0))

        # 2. Past threshold: live snapped move + design-dragging class, document still untouched
        design_canvas._on_child_drag_update(design_canvas._child_drag, 21.0, 14.0)
        self.assertTrue(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (56.0, 56.0))
        self.assertEqual(lbl.layout.get('transform'), 'translate(32, 40)')

        # 3. Cancel mid-drag reverts position and clears design-dragging without pushing a command
        design_canvas._on_child_drag_cancel(design_canvas._child_drag, None)
        self.assertFalse(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (32.0, 40.0))
        self.assertFalse(doc.commands.can_undo)

        # 4. Drag away then drop back onto original snapped cell (no-op): clears preview and restores position
        design_canvas._on_child_drag_begin(design_canvas._child_drag, cx, cy)
        design_canvas._on_child_drag_update(design_canvas._child_drag, 32.0, 24.0)
        self.assertTrue(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (64.0, 64.0))
        design_canvas._on_child_drag_end(design_canvas._child_drag, 1.0, -1.0)
        self.assertFalse(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (32.0, 40.0))
        self.assertFalse(doc.commands.can_undo)

        # 5. Drag and drop to new snapped cell commits command and clears design-dragging
        design_canvas._on_child_drag_begin(design_canvas._child_drag, cx, cy)
        design_canvas._on_child_drag_update(design_canvas._child_drag, 24.0, 16.0)
        self.assertTrue(lbl_w.has_css_class(DRAGGING_CSS_CLASS))
        self.assertEqual(child_xy(lbl_w), (56.0, 56.0))
        design_canvas._on_child_drag_end(design_canvas._child_drag, 24.0, 16.0)
        self.assertEqual(lbl.layout.get('transform'), 'translate(56, 56)')
        self.assertTrue(doc.commands.can_undo)
        rebuilt_lbl = design_canvas.get_widget(lbl.uuid)
        assert isinstance(rebuilt_lbl, Gtk.Widget)
        self.assertFalse(rebuilt_lbl.has_css_class(DRAGGING_CSS_CLASS))
        self.assertTrue(rebuilt_lbl.has_css_class(SELECTED_CSS_CLASS))

    def test_free_positioned_containers_receive_design_layout_css_class(self) -> None:
        """Projected ``Layout`` and ``GtkFixed`` containers get ``design-layout`` without leaking to XML."""
        _surface, _menu, design_canvas = self._make_canvas()
        doc = Document.new_empty()
        layout = doc.root.children[0]
        box = doc.add_child(layout.uuid, 'GtkBox', obj_id='box1')
        nested_fixed = doc.add_child(box.uuid, 'GtkFixed', obj_id='fixed1')

        design_canvas.mount(doc)

        layout_w = design_canvas.get_widget(layout.uuid)
        box_w = design_canvas.get_widget(box.uuid)
        fixed_w = design_canvas.get_widget(nested_fixed.uuid)
        assert isinstance(layout_w, Gtk.Widget)
        assert isinstance(box_w, Gtk.Widget)
        assert isinstance(fixed_w, Gtk.Widget)

        self.assertTrue(layout_w.has_css_class(DESIGN_LAYOUT_CSS_CLASS))
        self.assertTrue(fixed_w.has_css_class(DESIGN_LAYOUT_CSS_CLASS))
        self.assertFalse(box_w.has_css_class(DESIGN_LAYOUT_CSS_CLASS))
        self.assertNotIn(DESIGN_LAYOUT_CSS_CLASS, doc.to_xml_string())

    def test_empty_canvas_secondary_click_clears_selection_and_opens_context_menu(self) -> None:
        """Right-clicking empty canvas clears selection and opens ``Gtk.PopoverMenu``."""
        _surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]

        doc = Document.new_empty()
        layout = doc.root.children[0]
        design_canvas.mount(doc, select_uuid=layout.uuid)
        window.present()
        self.pump_events(150)

        self.assertEqual(design_canvas.selected_uuid, layout.uuid)
        design_canvas._on_canvas_secondary_click(design_canvas._secondary_click, 1, 2.0, 2.0)
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertIsNone(design_canvas.selected_widget)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)

    def test_select_uuid_supports_non_widget_top_level_gobject(self) -> None:
        """``select_uuid`` tracks non-widget sibling ``GObject``s and clears them cleanly."""
        events: list[tuple[str | None, object]] = []
        _surface, _menu, design_canvas = self._make_canvas(
            on_selection_changed=lambda item, obj: events.append(
                (item.uuid if item is not None else None, obj)
            ),
        )

        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">100</property>
    <property name="value">10</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox" id="box1"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        adj_item = doc.get_item_by_id('adj1')
        box_item = doc.get_item_by_id('box1')
        assert adj_item is not None and box_item is not None

        design_canvas.mount(doc, select_uuid=box_item.uuid)
        box_w = design_canvas.get_widget(box_item.uuid)
        assert isinstance(box_w, Gtk.Widget)
        self.assertTrue(box_w.has_css_class(SELECTED_CSS_CLASS))

        # Selecting non-widget clears widget highlight, sets selected_uuid & emits live Adjustment
        self.assertTrue(design_canvas.select_uuid(adj_item.uuid))
        self.assertEqual(design_canvas.selected_uuid, adj_item.uuid)
        self.assertIs(design_canvas.selected_item, adj_item)
        self.assertIsNone(design_canvas.selected_widget)
        self.assertIsNone(design_canvas.selected_placeholder)
        self.assertFalse(box_w.has_css_class(SELECTED_CSS_CLASS))
        self.assertEqual(events[-1][0], adj_item.uuid)
        self.assertIsInstance(events[-1][1], Gtk.Adjustment)

        # Selecting a widget clears non-widget uuid
        self.assertTrue(design_canvas.select_uuid(box_item.uuid))
        self.assertEqual(design_canvas.selected_uuid, box_item.uuid)
        self.assertIs(design_canvas.selected_widget, box_w)

        # Selecting non-widget then clearing resets selected_uuid and emits (None, None)
        self.assertTrue(design_canvas.select_uuid(adj_item.uuid))
        design_canvas.clear_selection()
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertEqual(events[-1], (None, None))

        # Rebuild without select_uuid clears non-widget selection and emits (None, None)
        self.assertTrue(design_canvas.select_uuid(adj_item.uuid))
        design_canvas.rebuild()
        self.assertIsNone(design_canvas.selected_uuid)
        self.assertEqual(events[-1], (None, None))

    def test_canvas_context_menu_paste_uses_snapped_cursor_and_clears_on_close(self) -> None:
        """Canvas menu Paste places at snapped cursor coords; dismiss/tree/Ctrl+V step by (+16, +16)."""
        from gi.repository import GLib
        from gtkdm.editor.app import Application
        from gtkdm.editor.model.clipboard import InMemoryClipboard

        class _DeferredClipboard(InMemoryClipboard):
            """In-memory clipboard delivering ``read_async`` on a later idle tick."""

            def read_async(self, callback, cancellable=None) -> None:
                def _deliver() -> bool:
                    InMemoryClipboard.read_async(self, callback, cancellable=cancellable)
                    return False

                GLib.idle_add(_deliver)

        def _find_paste_button(widget: Gtk.Widget) -> Gtk.Widget | None:
            if widget.get_css_name() == 'modelbutton' and widget.get_property('text') == 'Paste':
                return widget
            child = widget.get_first_child()
            while child is not None:
                found = _find_paste_button(child)
                if found is not None:
                    return found
                child = child.get_next_sibling()
            return None

        deferred_cb = _DeferredClipboard()
        app = Application()
        app.set_application_id('ca.lightsource.gtkdm.editor.test_context_paste')
        app.register()
        app.activate()
        self.pump_events(150)
        win = app.window
        assert win is not None
        if win._clipboard_changed_id is not None:
            win.clipboard.disconnect(win._clipboard_changed_id)
        win.clipboard = deferred_cb
        win._clipboard_changed_id = deferred_cb.connect_changed(win._notify_state_changed)
        try:
            win.new_design(child_class='Layout')
            self.pump_events(150)
            doc = win.document
            assert doc is not None
            layout = doc.root.children[0]
            src = doc.add_child(
                layout.uuid,
                'GtkLabel',
                properties={'label': 'Source'},
                obj_id='src_lbl',
                layout={'transform': 'translate(16, 16)'},
            )
            win.rebuild_canvas(select_uuid=src.uuid)
            win.copy_selected()
            app.sync_actions()
            self.pump_events(150)

            layout_w = win.design_canvas.get_widget(layout.uuid)
            assert isinstance(layout_w, Gtk.Widget)

            # 1. Right-click Layout at (101, 43) relative to layout -> click real Paste modelbutton
            popover = win.design_canvas.open_widget_context_menu(layout_w, 101.0, 43.0)
            self.pump_events(100)
            paste_btn = _find_paste_button(popover)
            self.assertIsNotNone(paste_btn)
            assert paste_btn is not None
            paste_btn.activate()
            self.pump_events(150)

            self.assertEqual(len(layout.children), 2)
            pasted1 = layout.children[-1]
            self.assertEqual(pasted1.layout.get('transform'), 'translate(104, 40)')
            # Pending coordinates are consumed after single use
            self.assertIsNone(win.design_canvas.consume_context_paste_point(layout.uuid))

            # 2. Right-click Layout at (200, 120), then dismiss popover without clicking Paste
            popover2 = win.design_canvas.open_widget_context_menu(layout_w, 200.0, 120.0)
            self.pump_events(50)
            popover2.popdown()
            self.pump_events(100)

            # Subsequent Ctrl+V / paste() must NOT reuse stale (200, 120); steps (+16, +16) from (16, 16)
            win.design_canvas.select_uuid(layout.uuid)
            win.paste()
            self.pump_events(150)
            self.assertEqual(len(layout.children), 3)
            pasted2 = layout.children[-1]
            self.assertEqual(pasted2.layout.get('transform'), 'translate(32, 32)')

            # 3. Right-clicking the hierarchy tree menu never sets canvas coords -> steps (+16, +16)
            tree_popover = win.open_tree_context_menu(10.0, 10.0)
            self.pump_events(100)
            win.design_canvas.select_uuid(layout.uuid)
            tree_paste = _find_paste_button(tree_popover)
            self.assertIsNotNone(tree_paste)
            assert tree_paste is not None
            tree_paste.activate()
            self.pump_events(150)
            self.assertEqual(len(layout.children), 4)
            pasted3 = layout.children[-1]
            self.assertEqual(pasted3.layout.get('transform'), 'translate(48, 48)')
        finally:
            win.destroy()
            self.pump_events(50)

    def test_sibling_frames_mount_cycle_drag_context_menu_and_persist_position(self) -> None:
        """Top-level sibling widgets mount in ``SiblingFrame``s with cycling, drag, menu, and rebuild persistence."""
        from gtkdm.editor.widgets.window import SiblingFrame
        from gtkdm.widgets import DisplayMenu, DisplayMenuItem

        _surface, _menu, design_canvas = self._make_canvas()
        window = self._windows[-1]
        initial_controllers = _surface.observe_controllers().get_n_items()

        doc = Document.from_file(Path('examples/simple.ui'))
        menu_item = doc.get_item_by_id('displaymenu1')
        assert menu_item is not None
        box_item = menu_item.children[0]
        entry_item = box_item.children[0]

        design_canvas.mount(doc)
        window.present()
        self.pump_events(150)

        # SiblingFrame mounted without overlapping root and without stacking controllers
        self.assertEqual(_surface.observe_controllers().get_n_items(), initial_controllers)
        self.assertIn(menu_item.uuid, design_canvas.sibling_frames)
        frame = design_canvas.sibling_frames[menu_item.uuid]
        self.assertIsInstance(frame, SiblingFrame)
        self.assertIs(frame.get_parent(), _surface)
        self.assertIsInstance(design_canvas.get_widget(menu_item.uuid), DisplayMenu)
        self.assertIs(design_canvas.projection.get_canvas_widget(menu_item.uuid), frame)
        self.assertEqual(design_canvas.projection.resolve_item_uuid(frame), menu_item.uuid)

        ok_r, root_bounds = design_canvas.root.compute_bounds(_surface)
        ok_f, frame_bounds = frame.compute_bounds(_surface)
        self.assertTrue(ok_r and ok_f)
        self.assertGreaterEqual(frame_bounds.get_y(), root_bounds.get_y() + root_bounds.get_height())

        # Click-cycling inside DisplayMenu: DisplayMenuItem -> GtkBox -> SiblingFrame -> None
        entry_w = design_canvas.get_widget(entry_item.uuid)
        assert isinstance(entry_w, DisplayMenuItem)
        chain = design_canvas._collect_selectable_ancestors(entry_w)
        self.assertEqual([item.uuid for _w, item in chain], [entry_item.uuid, box_item.uuid, menu_item.uuid])
        self.assertIs(chain[2][0], frame)

        # Header press selects SiblingFrame immediately and does NOT claim gesture (allows drag)
        ok_h, h_bounds = frame._header.compute_bounds(_surface)
        self.assertTrue(ok_h)
        hx = h_bounds.get_x() + h_bounds.get_width() / 2.0
        hy = h_bounds.get_y() + h_bounds.get_height() / 2.0
        design_canvas._on_canvas_primary_press(design_canvas._primary_click, 1, hx, hy)
        self.assertIs(design_canvas.selected_widget, frame)
        self.assertEqual(design_canvas.selected_uuid, menu_item.uuid)
        self.assertIsNone(design_canvas._press_pos)

        # Child drag ignores SiblingFrame headers
        design_canvas._on_child_drag_begin(design_canvas._child_drag, hx, hy)
        self.assertIsNone(design_canvas._drag_target)

        # Dragged user_position survives rebuild() and resets on mount() of a new document
        frame.on_drag_update(frame.drag_controller_move, 60.0, 25.0)
        dragged_pos = frame.user_position
        self.assertIsNotNone(dragged_pos)
        design_canvas.rebuild(select_uuid=menu_item.uuid)
        self.pump_events(100)
        rebuilt_frame = design_canvas.sibling_frames[menu_item.uuid]
        self.assertEqual(rebuilt_frame.user_position, dragged_pos)
        self.assertIs(design_canvas.selected_widget, rebuilt_frame)
        self.assertTrue(rebuilt_frame.has_css_class(SELECTED_CSS_CLASS))

        # Secondary-click on DisplayMenuItem selects it and opens context menu
        design_canvas.clear_selection()
        entry_w2 = design_canvas.get_widget(entry_item.uuid)
        assert isinstance(entry_w2, Gtk.Widget)
        ok_e, e_bounds = entry_w2.compute_bounds(_surface)
        self.assertTrue(ok_e)
        design_canvas._on_canvas_secondary_click(
            design_canvas._secondary_click,
            1,
            e_bounds.get_x() + e_bounds.get_width() / 2.0,
            e_bounds.get_y() + e_bounds.get_height() / 2.0,
        )
        self.assertEqual(design_canvas.selected_uuid, entry_item.uuid)
        self.assertIsInstance(design_canvas.active_popover, Gtk.PopoverMenu)

        # Mounting a fresh document clears saved sibling positions
        design_canvas.mount(Document.new_empty())
        self.assertEqual(design_canvas._sibling_positions, {})
        self.assertEqual(design_canvas.sibling_frames, {})


if __name__ == '__main__':
    unittest.main()
