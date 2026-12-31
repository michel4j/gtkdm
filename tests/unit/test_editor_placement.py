"""Tier 1 pure-Python unit tests for Ticket #91 cross-container placement and layout cleanup."""

from __future__ import annotations

import unittest

from gtkdm.editor.model import Document, Item, PlaceholderMode, SlotTarget
from gtkdm.editor.model.clipboard import (
    ClipboardPayloadError,
    plan_paste,
    sanitize_layout_for_target,
)


class TestSanitizeLayoutForTarget(unittest.TestCase):
    """Verify ``sanitize_layout_for_target`` retains only keys valid for the target container."""

    def _dirty_item(self) -> Item:
        """Create an item populated with free-pos, grid, and unknown stale layout keys."""
        return Item(
            uuid='__item',
            object_class='GtkButton',
            layout={
                'transform': 'translate(24, 40)',
                'column': '2',
                'row': '1',
                'column-span': '3',
                'row-span': '2',
                'expand': 'true',
                'fill': 'true',
            },
        )

    def test_free_positioned_targets_keep_only_transform(self) -> None:
        """``Layout`` and ``GtkFixed`` preserve only ``'transform'`` and drop all other keys."""
        for target_cls in ('Layout', 'GtkFixed'):
            item = self._dirty_item()
            sanitize_layout_for_target(item, target_cls)
            self.assertEqual(item.layout, {'transform': 'translate(24, 40)'}, target_cls)

    def test_grid_target_keeps_only_grid_keys(self) -> None:
        """``GtkGrid`` preserves only ``column``, ``row``, ``column-span``, and ``row-span``."""
        item = self._dirty_item()
        sanitize_layout_for_target(item, 'GtkGrid')
        self.assertEqual(
            item.layout,
            {'column': '2', 'row': '1', 'column-span': '3', 'row-span': '2'},
        )

    def test_ordered_paned_single_child_and_top_level_clear_layout(self) -> None:
        """Ordered, paned, single-child, and top-level (``None``) targets clear ``item.layout``."""
        for target_cls in (
            'GtkBox',
            'GtkNotebook',
            'GtkOverlay',
            'DisplayMenu',
            'GtkPaned',
            'GtkFrame',
            'GtkScrolledWindow',
            'GtkExpander',
            'AdwBin',
            None,
        ):
            item = self._dirty_item()
            sanitize_layout_for_target(item, target_cls)
            self.assertEqual(item.layout, {}, repr(target_cls))


class TestCrossContainerLayoutCleanup(unittest.TestCase):
    """Verify ``plan_paste`` strips incompatible root ``<layout>`` keys while preserving descendants."""

    def test_plan_paste_cleans_root_layout_across_container_pairs(self) -> None:
        """Pasting across container types strips stale root keys without touching descendant layouts."""
        # Build a GtkGrid container holding a child with valid grid layout
        grid_child = Item(
            uuid='__gc',
            object_class='GtkLabel',
            layout={'column': '1', 'row': '0', 'column-span': '2'},
        )
        grid_src = Item(
            uuid='__gs',
            object_class='GtkGrid',
            layout={
                'transform': 'translate(16, 24)',
                'column': '1',
                'row': '2',
                'column-span': '2',
                'row-span': '2',
                'stale': 'yes',
            },
            children=[grid_child],
        )
        grid_child.parent = grid_src

        # 1. Into GtkBox: root layout cleared, descendant grid layout intact
        doc_box = Document.new_empty(child_class='GtkBox')
        box = doc_box.root.children[0]
        pasted_box, p_uuid, _idx = plan_paste(doc_box, grid_src, selected_uuid=box.uuid)
        self.assertEqual(p_uuid, box.uuid)
        self.assertEqual(pasted_box.layout, {})
        self.assertEqual(
            pasted_box.children[0].layout,
            {'column': '1', 'row': '0', 'column-span': '2'},
        )

        # 2. Into GtkFixed: only transform retained (collision-stepped)
        doc_fixed = Document.new_empty(child_class='GtkFixed')
        fixed = doc_fixed.root.children[0]
        pasted_fixed, p_uuid, _idx = plan_paste(doc_fixed, grid_src, selected_uuid=fixed.uuid)
        self.assertEqual(p_uuid, fixed.uuid)
        self.assertEqual(pasted_fixed.layout, {'transform': 'translate(32, 40)'})
        self.assertEqual(
            pasted_fixed.children[0].layout,
            {'column': '1', 'row': '0', 'column-span': '2'},
        )

        # 3. Into GtkPaned: root layout cleared
        doc_paned = Document.new_empty(child_class='GtkPaned')
        paned = doc_paned.root.children[0]
        pasted_paned, p_uuid, _idx = plan_paste(doc_paned, grid_src, selected_uuid=paned.uuid)
        self.assertEqual(p_uuid, paned.uuid)
        self.assertEqual(pasted_paned.layout, {})

        # 4. Into GtkFrame (single-child): root layout cleared
        doc_frame = Document.new_empty(child_class='GtkFrame')
        frame = doc_frame.root.children[0]
        pasted_frame, p_uuid, _idx = plan_paste(doc_frame, grid_src, selected_uuid=frame.uuid)
        self.assertEqual(p_uuid, frame.uuid)
        self.assertEqual(pasted_frame.layout, {})

        # 5. Into top-level sibling (GtkAdjustment with stale layout): cleared
        adj = Item(
            uuid='__adj',
            object_class='GtkAdjustment',
            id='adj_clean',
            layout={'transform': 'translate(8, 8)', 'column': '1'},
        )
        pasted_adj, p_uuid, _idx = plan_paste(doc_box, adj)
        self.assertIsNone(p_uuid)
        self.assertEqual(pasted_adj.layout, {})


class TestGridPlaceholderSpanAndExpansion(unittest.TestCase):
    """Verify ``GtkGrid`` placeholder span preservation, grid expansion, and ``1×1`` clamping."""

    def test_placeholder_preserves_unobstructed_span_and_expands_grid_dimensions(self) -> None:
        """Unobstructed multi-cell paste onto a ``GRID`` slot preserves span and grows grid bounds."""
        doc = Document.new_empty(child_class='GtkGrid')
        grid = doc.root.children[0]
        doc.set_grid_dimensions(grid.uuid, columns=3, rows=3)

        multi = Item(
            uuid='__m',
            object_class='GtkButton',
            layout={'column-span': '2', 'row-span': '2', 'transform': 'translate(16, 16)', 'stale': 'x'},
        )
        # Paste at (2, 2) on a 3x3 grid -> footprint covers (2..3, 2..3), expands to 4x4
        slot = SlotTarget(parent_uuid=grid.uuid, slot_kind=PlaceholderMode.GRID, grid_column=2, grid_row=2)
        cloned, parent_uuid, _idx = plan_paste(doc, multi, slot_target=slot)
        self.assertEqual(parent_uuid, grid.uuid)
        self.assertEqual(
            cloned.layout,
            {'column': '2', 'row': '2', 'column-span': '2', 'row-span': '2'},
        )
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (4, 4))

    def test_placeholder_clamps_overlapping_footprint_to_one_by_one(self) -> None:
        """Overlapping multi-cell paste onto a ``GRID`` slot clamps to ``1×1`` and drops span keys."""
        doc = Document.new_empty(child_class='GtkGrid')
        grid = doc.root.children[0]
        doc.set_grid_dimensions(grid.uuid, columns=3, rows=3)
        # Occupy (1, 1) which collides with a 2x2 footprint anchored at (0, 0)
        doc.add_child(grid.uuid, 'GtkLabel', layout={'column': '1', 'row': '1'})

        multi = Item(
            uuid='__m',
            object_class='GtkButton',
            layout={'column-span': '2', 'row-span': '2', 'transform': 'translate(8, 8)'},
        )
        slot = SlotTarget(parent_uuid=grid.uuid, slot_kind=PlaceholderMode.GRID, grid_column=0, grid_row=0)
        cloned, parent_uuid, _idx = plan_paste(doc, multi, slot_target=slot)
        self.assertEqual(parent_uuid, grid.uuid)
        self.assertEqual(cloned.layout, {'column': '0', 'row': '0'})
        self.assertNotIn('column-span', cloned.layout)
        self.assertNotIn('row-span', cloned.layout)
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (3, 3))

    def test_placeholder_rejects_already_occupied_anchor_cell(self) -> None:
        """Pasting onto an already-occupied ``GRID`` slot raises ``ClipboardPayloadError``."""
        doc = Document.new_empty(child_class='GtkGrid')
        grid = doc.root.children[0]
        doc.add_child(grid.uuid, 'GtkLabel', layout={'column': '1', 'row': '0'})

        slot = SlotTarget(parent_uuid=grid.uuid, slot_kind=PlaceholderMode.GRID, grid_column=1, grid_row=0)
        with self.assertRaises(ClipboardPayloadError):
            plan_paste(doc, Item(uuid='__b', object_class='GtkButton'), slot_target=slot)


class TestFreePositionedPlacement(unittest.TestCase):
    """Verify snapped explicit ``free_pos`` placement versus stateless ``(+16, +16)`` stepping."""

    def test_explicit_free_pos_snaps_to_8px_including_zero_and_negative_clamping(self) -> None:
        """Explicit ``free_pos`` snaps to 8px grid, handles ``(0, 0)``, and clamps negatives to 0."""
        for container_cls in ('Layout', 'GtkFixed'):
            doc = Document.new_empty(child_class=container_cls)
            container = doc.root.children[0]
            src = Item(uuid='__s', object_class='GtkLabel', layout={'transform': 'translate(32, 32)'})

            c1, _p, _i = plan_paste(doc, src, selected_uuid=container.uuid, free_pos=(101.0, 43.0))
            self.assertEqual(c1.layout, {'transform': 'translate(104, 40)'})

            c_zero, _p, _i = plan_paste(doc, src, selected_uuid=container.uuid, free_pos=(0.0, 0.0))
            self.assertEqual(c_zero.layout, {'transform': 'translate(0, 0)'})

            c_neg, _p, _i = plan_paste(doc, src, selected_uuid=container.uuid, free_pos=(-12.0, 3.0))
            self.assertEqual(c_neg.layout, {'transform': 'translate(0, 0)'})

    def test_without_free_pos_uses_collision_stepping(self) -> None:
        """Omitting ``free_pos`` steps by ``(+16, +16)`` over occupied sibling coordinates."""
        doc = Document.new_empty(child_class='Layout')
        layout = doc.root.children[0]
        doc.add_child(layout.uuid, 'GtkLabel', layout={'transform': 'translate(16, 16)'})
        doc.add_child(layout.uuid, 'GtkLabel', layout={'transform': 'translate(32, 32)'})

        src = Item(uuid='__s', object_class='GtkLabel', layout={'transform': 'translate(0, 0)'})
        cloned, _p, _i = plan_paste(doc, src, selected_uuid=layout.uuid)
        self.assertEqual(cloned.layout, {'transform': 'translate(48, 48)'})


if __name__ == '__main__':
    unittest.main()
