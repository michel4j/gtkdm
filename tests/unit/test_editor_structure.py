"""Tier 1 pure-Python tests for Reparent, Add Parent, Unwrap Container, and DnD planners."""

from __future__ import annotations

import unittest

from gtkdm.editor.model import (
    CONTAINER_SPECS,
    Document,
    Item,
    PlaceholderMode,
)
from gtkdm.editor.model.commands import (
    ReparentWidgetCommand,
    UnwrapContainerCommand,
    WrapWidgetCommand,
)
from gtkdm.editor.model.structure import (
    ADD_PARENT_CATALOG,
    DropZone,
    can_accept_into_row,
    can_reparent_item,
    can_unwrap_container,
    can_wrap_item,
    compute_drop_zone,
    is_auxiliary_slot,
    is_content_slot,
    list_reparent_destinations,
    make_notebook_page_item,
    notebook_page_child,
    resolve_tree_drop,
)


class TestNodeEligibilityAndRegistry(unittest.TestCase):
    """Verify container registration and the 3-way node eligibility partition."""

    def test_gtk_viewport_and_notebook_page_registered(self) -> None:
        """``GtkViewport`` and ``GtkNotebookPage`` are registered with expected modes."""
        vp_spec = CONTAINER_SPECS['GtkViewport']
        self.assertEqual(vp_spec.max_children, 1)
        self.assertIs(vp_spec.placeholder_mode, PlaceholderMode.SINGLE)

        page_spec = CONTAINER_SPECS['GtkNotebookPage']
        self.assertEqual(page_spec.max_children, 1)
        self.assertIs(page_spec.placeholder_mode, PlaceholderMode.PROPERTY_CHILD)

    def test_eligibility_matrix(self) -> None:
        """Content slots, GtkNotebookPage, protected roots, siblings, and aux slots partition cleanly."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkPopover" id="pop1">
    <property name="child">
      <object class="GtkLabel" id="pop_child"/>
    </property>
  </object>
  <object class="GtkWindow" id="win1">
    <child type="titlebar">
      <object class="GtkHeaderBar" id="hb1"/>
    </child>
    <child>
      <object class="GtkBox" id="box1">
        <child>
          <object class="GtkFrame" id="frame1">
            <child type="label">
              <object class="GtkLabel" id="frame_lbl"/>
            </child>
            <child>
              <object class="GtkButton" id="btn1"/>
            </child>
          </object>
        </child>
        <child>
          <object class="GtkPaned" id="paned1">
            <property name="start-child">
              <object class="GtkLabel" id="p_start"/>
            </property>
            <property name="end-child">
              <object class="GtkLabel" id="p_end"/>
            </property>
          </object>
        </child>
        <child>
          <object class="GtkOverlay" id="ov1">
            <child>
              <object class="GtkLabel" id="ov_main"/>
            </child>
            <child type="overlay">
              <object class="GtkLabel" id="ov_layer"/>
            </child>
          </object>
        </child>
        <child>
          <object class="GtkNotebook" id="nb1">
            <child>
              <object class="GtkNotebookPage" id="pg1">
                <property name="child">
                  <object class="GtkLabel" id="pg_child"/>
                </property>
                <property name="tab">
                  <object class="GtkLabel" id="pg_tab"/>
                </property>
              </object>
            </child>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        by_id = {n.id: n for n in doc.registry.values() if n.id}

        # Protected roots & top-level siblings
        for key in ('win1', 'pop1'):
            self.assertFalse(can_reparent_item(doc, by_id[key]), key)
            self.assertFalse(can_wrap_item(doc, by_id[key]), key)
            self.assertFalse(can_unwrap_container(doc, by_id[key]), key)

        # Auxiliary slots
        for key in ('hb1', 'frame_lbl', 'pg_tab'):
            self.assertTrue(is_auxiliary_slot(by_id[key]), key)
            self.assertFalse(can_reparent_item(doc, by_id[key]), key)
            self.assertFalse(can_wrap_item(doc, by_id[key]), key)
            self.assertFalse(can_unwrap_container(doc, by_id[key]), key)

        # Eligible content nodes (including inside top-level GtkPopover and GtkOverlay overlay slot)
        for key in ('pop_child', 'btn1', 'p_start', 'p_end', 'ov_main', 'ov_layer', 'pg_child'):
            self.assertTrue(is_content_slot(by_id[key]), key)
            self.assertTrue(can_reparent_item(doc, by_id[key]), key)
            self.assertTrue(can_wrap_item(doc, by_id[key]), key)

        # GtkNotebookPage is movable/reorderable, never directly wrapped or unwrapped
        pg1 = by_id['pg1']
        self.assertTrue(can_reparent_item(doc, pg1))
        self.assertFalse(can_wrap_item(doc, pg1))
        self.assertFalse(can_unwrap_container(doc, pg1))


class TestReparentSlotAndLayoutNormalization(unittest.TestCase):
    """Verify cross-parent slot rewriting, same-parent Paned validation, and auto-placement."""

    def test_same_parent_paned_slot_swap_and_collision_rejection(self) -> None:
        """Moving inside a GtkPaned swaps to an unoccupied slot and rejects occupied slots."""
        doc = Document.new_empty(child_class='GtkPaned')
        paned = doc.root.children[0]
        lbl1 = doc.add_child(paned.uuid, 'GtkLabel', obj_id='lbl1', child_name='start-child', is_property_child=True)

        # Swap start-child -> end-child via command and undo
        cmd = ReparentWidgetCommand(doc, lbl1.uuid, paned.uuid, child_name='end-child', is_property_child=True)
        doc.commands.push(cmd)
        self.assertEqual(lbl1.child_name, 'end-child')
        self.assertTrue(lbl1.is_property_child)

        # Occupying start-child blocks moving end-child into start-child
        doc.add_child(paned.uuid, 'GtkLabel', obj_id='lbl2', child_name='start-child', is_property_child=True)
        with self.assertRaises(ValueError):
            doc.reparent_item(lbl1.uuid, paned.uuid, child_name='start-child', is_property_child=True)

        # Undo restores lbl1? Remove lbl2 first to mirror normal undo sequence
        doc.remove_item(doc.get_item_by_id('lbl2').uuid)
        doc.commands.undo()
        self.assertEqual(lbl1.child_name, 'start-child')
        self.assertTrue(lbl1.is_property_child)

    def test_cross_parent_slot_normalization_and_overlay_preservation(self) -> None:
        """Slot metadata rewrites cleanly; overlay preserves only within GtkOverlay."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        ov1 = doc.add_child(box.uuid, 'GtkOverlay', obj_id='ov1')
        ov2 = doc.add_child(box.uuid, 'GtkOverlay', obj_id='ov2')
        layer = doc.add_child(ov1.uuid, 'GtkLabel', obj_id='layer', child_name='overlay', is_property_child=False)

        # Overlay -> Overlay preserves overlay slot
        doc.reparent_item(layer.uuid, ov2.uuid)
        self.assertEqual(layer.child_name, 'overlay')
        self.assertFalse(layer.is_property_child)

        # Overlay -> Box clears slot name
        cmd = ReparentWidgetCommand(doc, layer.uuid, box.uuid)
        doc.commands.push(cmd)
        self.assertIsNone(layer.child_name)
        self.assertFalse(layer.is_property_child)

        # Undo restores overlay slot on ov2
        doc.commands.undo()
        self.assertIs(layer.parent, ov2)
        self.assertEqual(layer.child_name, 'overlay')

    def test_cross_parent_auto_placement_layout_and_grid_spans(self) -> None:
        """Cross-parent reparent auto-places in Layout/GtkFixed and GtkGrid preserving spans."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        grid1 = doc.add_child(box.uuid, 'GtkGrid', obj_id='g1')
        grid2 = doc.add_child(box.uuid, 'GtkGrid', obj_id='g2')
        lay = doc.add_child(box.uuid, 'Layout', obj_id='lay1')
        doc.add_child(grid2.uuid, 'GtkLabel', obj_id='blocker', layout={'column': '0', 'row': '0'})
        doc.add_child(lay.uuid, 'GtkLabel', obj_id='pos0', layout={'transform': 'translate(0, 0)'})

        w = doc.add_child(
            grid1.uuid,
            'GtkButton',
            obj_id='btn',
            layout={'column': '1', 'row': '1', 'column-span': '2', 'row-span': '1'},
        )
        doc.reparent_item(w.uuid, grid2.uuid)
        self.assertEqual(w.layout, {'column': '1', 'row': '0', 'column-span': '2'})

        # Grid -> Layout clears grid keys and collision-steps past (0, 0)
        doc.reparent_item(w.uuid, lay.uuid)
        self.assertEqual(w.layout, {'transform': 'translate(16, 16)'})

        # Layout -> Box clears transform
        doc.reparent_item(w.uuid, box.uuid)
        self.assertEqual(w.layout, {})


class TestWrapWidgetCommand(unittest.TestCase):
    """Verify ``WrapWidgetCommand`` for all 11 Add Parent variants plus undo/redo."""

    def test_all_eleven_add_parent_variants_and_undo_redo(self) -> None:
        """All 11 catalog variants wrap with spec defaults and undo/redo cleanly."""
        self.assertEqual(len(ADD_PARENT_CATALOG), 11)
        for spec in ADD_PARENT_CATALOG:
            doc = Document.new_empty(child_class='Layout')
            root_layout = doc.root.children[0]
            target = doc.add_child(
                root_layout.uuid,
                'GtkButton',
                obj_id='btn',
                layout={'transform': 'translate(40, 24)'},
            )
            cmd = WrapWidgetCommand(doc, target.uuid, spec.key)
            doc.commands.push(cmd)
            wrapper = cmd.new_parent
            self.assertIsNotNone(wrapper, spec.key)
            assert wrapper is not None
            self.assertEqual(wrapper.object_class, spec.object_class, spec.key)
            self.assertEqual(wrapper.layout, {'transform': 'translate(40, 24)'}, spec.key)
            self.assertIs(wrapper.parent, root_layout, spec.key)
            self.assertEqual(cmd.redo_select_uuid, wrapper.uuid, spec.key)
            self.assertEqual(cmd.undo_select_uuid, target.uuid, spec.key)

            if spec.key == 'GtkBox:vertical':
                self.assertEqual(wrapper.properties.get('orientation'), 'vertical')
                self.assertEqual(target.layout, {})
            elif spec.object_class == 'GtkGrid':
                self.assertEqual(target.layout, {'column': '0', 'row': '0'})
                self.assertEqual(doc.get_grid_dimensions(wrapper.uuid), (3, 3))
            elif spec.object_class in ('Layout', 'GtkFixed'):
                self.assertEqual(target.layout, {'transform': 'translate(0, 0)'})
            elif spec.object_class == 'GtkPaned':
                self.assertEqual(target.child_name, 'start-child')
                self.assertTrue(target.is_property_child)
                self.assertEqual(target.layout, {})
            elif spec.object_class == 'GtkNotebook':
                self.assertEqual(len(wrapper.children), 1)
                page = wrapper.children[0]
                self.assertEqual(page.object_class, 'GtkNotebookPage')
                self.assertIs(notebook_page_child(page), target)
                self.assertEqual(target.child_name, 'child')
                self.assertTrue(target.is_property_child)
                self.assertEqual(target.layout, {})
            else:
                self.assertIsNone(target.child_name, spec.key)
                self.assertEqual(target.layout, {}, spec.key)

            # Undo restores exact original parent and layout
            doc.commands.undo()
            self.assertIs(target.parent, root_layout, spec.key)
            self.assertEqual(target.layout, {'transform': 'translate(40, 24)'}, spec.key)
            self.assertIsNone(doc.get_item(wrapper.uuid), spec.key)

            # Redo re-wraps cleanly
            doc.commands.redo()
            self.assertIsNotNone(doc.get_item(wrapper.uuid), spec.key)

    def test_wrap_root_child_and_notebook_page_child(self) -> None:
        """Both Document.root's sole child and a GtkNotebookPage child can be wrapped."""
        doc = Document.new_empty(child_class='GtkBox')
        sole = doc.root.children[0]
        cmd = WrapWidgetCommand(doc, sole.uuid, 'GtkFrame')
        doc.commands.push(cmd)
        assert cmd.new_parent is not None
        self.assertIs(doc.root.children[0], cmd.new_parent)
        self.assertIs(sole.parent, cmd.new_parent)

        doc2 = Document.new_empty(child_class='GtkNotebook')
        nb = doc2.root.children[0]
        inner = Item(uuid='__inner', object_class='GtkLabel')
        page = make_notebook_page_item('Page 1', content_child=inner)
        doc2.insert_existing_child(nb.uuid, page)
        cmd2 = WrapWidgetCommand(doc2, inner.uuid, 'GtkScrolledWindow')
        doc2.commands.push(cmd2)
        assert cmd2.new_parent is not None
        self.assertEqual(cmd2.new_parent.child_name, 'child')
        self.assertTrue(cmd2.new_parent.is_property_child)
        self.assertIs(notebook_page_child(page), cmd2.new_parent)
        doc2.commands.undo()
        self.assertIs(notebook_page_child(page), inner)


class TestUnwrapContainerCommand(unittest.TestCase):
    """Verify ``UnwrapContainerCommand`` promotion rules, aux drop/restore, and undo/redo."""

    def test_single_child_and_auxiliary_label_drop_restore(self) -> None:
        """Unwrapping GtkFrame drops its auxiliary ``label`` child and restores it on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        frame = doc.add_child(box.uuid, 'GtkFrame', obj_id='frame1')
        aux_lbl = doc.add_child(frame.uuid, 'GtkLabel', obj_id='flbl', child_name='label', is_property_child=False)
        content = doc.add_child(frame.uuid, 'GtkButton', obj_id='btn1')

        cmd = UnwrapContainerCommand(doc, frame.uuid)
        doc.commands.push(cmd)
        self.assertEqual(box.children, [content])
        self.assertIsNone(doc.get_item(frame.uuid))
        self.assertIsNone(doc.get_item(aux_lbl.uuid))
        self.assertEqual(cmd.redo_select_uuid, content.uuid)
        self.assertEqual(cmd.undo_select_uuid, frame.uuid)

        doc.commands.undo()
        self.assertEqual(box.children, [frame])
        self.assertEqual(frame.children, [aux_lbl, content])
        self.assertIsNotNone(doc.get_item(aux_lbl.uuid))

    def test_multi_child_ordered_splice_and_paned_unwrap(self) -> None:
        """Unwrapping splices in order inside GtkBox and handles 1- or 2-child GtkPaned."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        before = doc.add_child(box.uuid, 'GtkLabel', obj_id='before')
        inner = doc.add_child(box.uuid, 'GtkBox', obj_id='inner')
        c1 = doc.add_child(inner.uuid, 'GtkLabel', obj_id='c1')
        c2 = doc.add_child(inner.uuid, 'GtkLabel', obj_id='c2')
        after = doc.add_child(box.uuid, 'GtkLabel', obj_id='after')

        doc.commands.push(UnwrapContainerCommand(doc, inner.uuid))
        self.assertEqual(box.children, [before, c1, c2, after])
        doc.commands.undo()
        self.assertEqual(box.children, [before, inner, after])

        # 2-child Box inside empty GtkPaned fills start-child and end-child
        doc_p = Document.new_empty(child_class='GtkPaned')
        paned = doc_p.root.children[0]
        pbox = doc_p.add_child(paned.uuid, 'GtkBox', obj_id='pbox', child_name='start-child', is_property_child=True)
        p1 = doc_p.add_child(pbox.uuid, 'GtkLabel', obj_id='p1')
        p2 = doc_p.add_child(pbox.uuid, 'GtkLabel', obj_id='p2')
        self.assertTrue(can_unwrap_container(doc_p, pbox))
        doc_p.commands.push(UnwrapContainerCommand(doc_p, pbox.uuid))
        self.assertEqual(p1.child_name, 'start-child')
        self.assertEqual(p2.child_name, 'end-child')

        # 3 children cannot unwrap into GtkPaned
        doc_p.commands.undo()
        doc_p.add_child(pbox.uuid, 'GtkLabel', obj_id='p3')
        self.assertFalse(can_unwrap_container(doc_p, pbox))

    def test_layout_in_layout_coordinate_composition_and_grid_promotion(self) -> None:
        """Free-in-free adds parent (px, py) to child (cx, cy); Grid anchors and expands."""
        doc = Document.new_empty(child_class='Layout')
        outer = doc.root.children[0]
        inner = doc.add_child(outer.uuid, 'Layout', obj_id='inner', layout={'transform': 'translate(10, 20)'})
        c1 = doc.add_child(inner.uuid, 'GtkLabel', obj_id='c1', layout={'transform': 'translate(5, 8)'})
        c2 = doc.add_child(inner.uuid, 'GtkLabel', obj_id='c2', layout={'transform': 'translate(40, 12)'})

        doc.commands.push(UnwrapContainerCommand(doc, inner.uuid))
        self.assertEqual(c1.layout, {'transform': 'translate(15, 28)'})
        self.assertEqual(c2.layout, {'transform': 'translate(50, 32)'})
        doc.commands.undo()
        self.assertEqual(c1.layout, {'transform': 'translate(5, 8)'})

        # Grid single-child inherits spans; multi-child anchors first at parent (col, row)
        doc_g = Document.new_empty(child_class='GtkGrid')
        grid = doc_g.root.children[0]
        gbox = doc_g.add_child(grid.uuid, 'GtkBox', obj_id='gbox', layout={'column': '1', 'row': '1', 'column-span': '2'})
        g1 = doc_g.add_child(gbox.uuid, 'GtkLabel', obj_id='g1')
        cmd = UnwrapContainerCommand(doc_g, gbox.uuid)
        doc_g.commands.push(cmd)
        self.assertEqual(g1.layout, {'column': '1', 'row': '1', 'column-span': '2'})
        doc_g.commands.undo()
        g2 = doc_g.add_child(gbox.uuid, 'GtkLabel', obj_id='g2')
        doc_g.commands.push(UnwrapContainerCommand(doc_g, gbox.uuid))
        self.assertEqual(g1.layout, {'column': '1', 'row': '1'})
        self.assertEqual(g2.layout, {'column': '0', 'row': '0'})

    def test_unwrap_notebook_extracts_non_empty_children_and_restores_wrappers(self) -> None:
        """Unwrapping GtkNotebook promotes non-empty page children and restores pages/tabs on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        c1 = Item(uuid='__c1', object_class='GtkLabel', id='lbl1')
        c2 = Item(uuid='__c2', object_class='GtkButton', id='btn1')
        p1 = make_notebook_page_item('Page 1', content_child=c1)
        p_empty = make_notebook_page_item('Empty')
        p2 = make_notebook_page_item('Page 2', content_child=c2)
        doc.insert_existing_child(nb.uuid, p1)
        doc.insert_existing_child(nb.uuid, p_empty)
        doc.insert_existing_child(nb.uuid, p2)

        cmd = UnwrapContainerCommand(doc, nb.uuid)
        doc.commands.push(cmd)
        self.assertEqual(box.children, [c1, c2])
        self.assertIsNone(c1.child_name)
        self.assertFalse(c1.is_property_child)
        self.assertIsNone(doc.get_item(p1.uuid))
        self.assertIsNone(doc.get_item(p_empty.uuid))

        doc.commands.undo()
        self.assertEqual(box.children, [nb])
        self.assertEqual(nb.children, [p1, p_empty, p2])
        self.assertIs(notebook_page_child(p1), c1)
        self.assertIs(notebook_page_child(p2), c2)

    def test_unwrap_prunes_refs_to_dropped_container_and_restores_on_undo(self) -> None:
        """Unwrap prunes incoming refs to the dropped container and restores them on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        frame = doc.add_child(box.uuid, 'GtkFrame', obj_id='frame_ref')
        btn = doc.add_child(frame.uuid, 'GtkButton', obj_id='btn_in')
        other = doc.add_child(box.uuid, 'GtkLabel', obj_id='ext', properties={'mnemonic-widget': 'frame_ref'})

        doc.commands.push(UnwrapContainerCommand(doc, frame.uuid))
        self.assertEqual(box.children, [btn, other])
        self.assertNotIn('mnemonic-widget', other.properties)

        doc.commands.undo()
        self.assertEqual(other.properties['mnemonic-widget'], 'frame_ref')


class TestTreeDndAndReparentPickerPlanners(unittest.TestCase):
    """Verify pure-Python drop-zone math, ``resolve_tree_drop``, and ``list_reparent_destinations``."""

    def test_drop_zones_25_50_25_and_50_50(self) -> None:
        """Container rows use 25/50/25 bands; leaf/full rows use 50/50 bands."""
        self.assertIs(compute_drop_zone(4, 40, allow_into=True), DropZone.BEFORE)
        self.assertIs(compute_drop_zone(20, 40, allow_into=True), DropZone.INTO)
        self.assertIs(compute_drop_zone(36, 40, allow_into=True), DropZone.AFTER)
        self.assertIs(compute_drop_zone(15, 40, allow_into=False), DropZone.BEFORE)
        self.assertIs(compute_drop_zone(25, 40, allow_into=False), DropZone.AFTER)

    def test_resolve_tree_drop_reorder_cycle_and_notebook_rules(self) -> None:
        """DnD resolves sibling reorder, rejects cycles/full targets, and wraps into Notebook."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        a = doc.add_child(box.uuid, 'GtkLabel', obj_id='a')
        b = doc.add_child(box.uuid, 'GtkLabel', obj_id='b')
        sub = doc.add_child(box.uuid, 'GtkBox', obj_id='sub')
        leaf = doc.add_child(sub.uuid, 'GtkLabel', obj_id='leaf')
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb')
        page_empty = make_notebook_page_item('Page 1')
        doc.insert_existing_child(nb.uuid, page_empty)

        # Cycle rejected
        self.assertFalse(can_accept_into_row(doc, sub.uuid, leaf.uuid))
        self.assertIsNone(resolve_tree_drop(doc, sub.uuid, leaf.uuid, 20, 40))

        # Reorder a after b inside box
        resolved = resolve_tree_drop(doc, a.uuid, b.uuid, 35, 40)
        self.assertIsNotNone(resolved)
        assert resolved is not None
        zone, plan = resolved
        self.assertIs(zone, DropZone.AFTER)
        self.assertEqual(plan.target_parent_uuid, box.uuid)
        self.assertEqual(plan.index, 1)

        # Drop into GtkNotebook fills empty active page first
        nb_drop = resolve_tree_drop(doc, a.uuid, nb.uuid, 20, 40, active_page_uuid=page_empty.uuid)
        assert nb_drop is not None
        self.assertEqual(nb_drop[1].target_parent_uuid, page_empty.uuid)
        self.assertFalse(nb_drop[1].wrap_in_new_notebook_page)

        # Once active page is occupied, wraps in new page
        doc.add_child(page_empty.uuid, 'GtkLabel', obj_id='occ', child_name='child', is_property_child=True)
        nb_drop2 = resolve_tree_drop(doc, a.uuid, nb.uuid, 20, 40, active_page_uuid=page_empty.uuid)
        assert nb_drop2 is not None
        self.assertEqual(nb_drop2[1].target_parent_uuid, nb.uuid)
        self.assertTrue(nb_drop2[1].wrap_in_new_notebook_page)

    def test_list_reparent_destinations_filters_and_labels(self) -> None:
        """Picker excludes self/descendants/current parent/full containers and labels slots."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        paned = doc.add_child(box.uuid, 'GtkPaned', obj_id='paned1')
        p_start = doc.add_child(paned.uuid, 'GtkLabel', obj_id='s', child_name='start-child', is_property_child=True)
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        p1 = make_notebook_page_item('Tab A')
        doc.insert_existing_child(nb.uuid, p1)
        frame = doc.add_child(box.uuid, 'GtkFrame', obj_id='full_frame')
        doc.add_child(frame.uuid, 'GtkLabel', obj_id='fchild')

        dests = list_reparent_destinations(doc, p_start.uuid)
        labels = [d.label for d in dests]
        self.assertIn('GtkPaned (paned1) — end-child', labels)
        self.assertIn('GtkNotebook (nb1) — New Page', labels)
        self.assertIn('GtkNotebookPage (Tab A) — child', labels)
        self.assertNotIn('GtkPaned (paned1) — start-child', labels)
        self.assertFalse(any('full_frame' in lbl for lbl in labels))


if __name__ == '__main__':
    unittest.main()
