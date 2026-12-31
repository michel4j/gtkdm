"""Tier 1 pure-Python unit tests for Ticket #89 Duplicate, refs, placement, and commands."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'model'


class TestRefsModule(unittest.TestCase):
    """Verify pure-Python ID-ref catalog, subtree cloning, ID suffixing, and remapping."""

    def test_refs_module_has_zero_gi_imports(self) -> None:
        """``model/refs.py`` and ``inspector/core.py`` import no ``gi``, GTK, or EPICS modules."""
        forbidden = frozenset({'gi', 'gepics', 'epics'})
        for path in (MODEL_DIR / 'refs.py', REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'inspector' / 'core.py'):
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split('.')[0], forbidden)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split('.')[0], forbidden)

        code = (
            'import sys\n'
            'import gtkdm.editor.model.refs\n'
            'import gtkdm.editor.inspector.core\n'
            'assert "gi" not in sys.modules\n'
        )
        env = os.environ.copy()
        env['DISPLAY'] = ''
        env['WAYLAND_DISPLAY'] = ''
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_shared_id_ref_catalog(self) -> None:
        """``inspector.core.WIDGET_REF_PROPERTIES`` is the exact catalog exported by ``model.refs``."""
        from gtkdm.editor.inspector import core as inspector_core
        from gtkdm.editor.model import (
            MULTI_ID_REF_PROPERTIES,
            SINGLE_ID_REF_PROPERTIES,
            WIDGET_REF_PROPERTIES,
        )
        from gtkdm.editor.model import refs

        expected_single = frozenset({
            'menu', 'frame', 'mnemonic-widget', 'adjustment', 'hadjustment',
            'vadjustment', 'group', 'popover', 'buffer', 'stack',
        })
        self.assertEqual(SINGLE_ID_REF_PROPERTIES, expected_single)
        self.assertEqual(MULTI_ID_REF_PROPERTIES, frozenset({'widgets'}))
        self.assertEqual(WIDGET_REF_PROPERTIES, expected_single | frozenset({'widgets'}))
        self.assertIs(inspector_core.WIDGET_REF_PROPERTIES, refs.WIDGET_REF_PROPERTIES)

    def test_clone_subtree_assigns_fresh_uuids_and_clears_root_slot(self) -> None:
        """``clone_subtree`` deep-copies all mutable containers, re-links parents, and clears root slot."""
        from gtkdm.editor.model import Item, clone_subtree

        root = Item(
            uuid='__root',
            object_class='GtkBox',
            id='box1',
            is_property_child=True,
            child_name='start-child',
            properties={'spacing': '4'},
            property_attrs={'spacing': {'translatable': 'no'}},
            layout={'column': '1'},
            styles=['card'],
            signals=[{'name': 'destroy', 'handler': 'on_destroy'}],
        )
        child = Item(
            uuid='__child',
            object_class='GtkLabel',
            id='lbl1',
            parent=root,
            is_property_child=True,
            child_name='label-widget',
            properties={'label': 'Hello'},
        )
        root.children.append(child)

        cloned = clone_subtree(root, clear_root_slot=True)
        self.assertNotEqual(cloned.uuid, root.uuid)
        self.assertNotEqual(cloned.children[0].uuid, child.uuid)
        self.assertIsNone(cloned.parent)
        self.assertIsNone(cloned.child_name)
        self.assertFalse(cloned.is_property_child)
        self.assertIs(cloned.children[0].parent, cloned)
        self.assertEqual(cloned.children[0].child_name, 'label-widget')
        self.assertTrue(cloned.children[0].is_property_child)

        # Mutating clone does not leak back into source
        cloned.properties['spacing'] = '12'
        cloned.property_attrs['spacing']['translatable'] = 'yes'
        cloned.layout['column'] = '2'
        cloned.styles.append('accent')
        cloned.signals[0]['handler'] = 'other'
        self.assertEqual(root.properties['spacing'], '4')
        self.assertEqual(root.property_attrs['spacing']['translatable'], 'no')
        self.assertEqual(root.layout['column'], '1')
        self.assertEqual(root.styles, ['card'])
        self.assertEqual(root.signals[0]['handler'], 'on_destroy')

        # clear_root_slot=False keeps slot metadata
        cloned_kept = clone_subtree(root, clear_root_slot=False)
        self.assertEqual(cloned_kept.child_name, 'start-child')
        self.assertTrue(cloned_kept.is_property_child)

    def test_resolve_ids_and_remap_suffixing_and_references(self) -> None:
        """Colliding IDs increment ``_N`` suffix; internal refs remap; external refs follow policy."""
        from gtkdm.editor.model import Item, resolve_ids_and_remap

        box = Item(uuid='__b', object_class='GtkBox', id='box')
        target = Item(uuid='__t', object_class='GtkEntry', id='entry_1', parent=box)
        label = Item(
            uuid='__l',
            object_class='GtkLabel',
            id='',
            parent=box,
            properties={
                'mnemonic_widget': 'entry_1',
                'label': 'entry_1',  # arbitrary string must NOT be rewritten
                'adjustment': 'ext_ok',
                'hadjustment': 'ext_missing',
            },
            signals=[
                {'name': 'clicked', 'handler': 'cb', 'object': 'entry_1'},
                {'name': 'clicked', 'handler': 'cb2', 'object': 'ext_missing'},
            ],
        )
        switch = Item(
            uuid='__s',
            object_class='HideSwitch',
            id='sw',
            parent=box,
            properties={'widgets': 'entry_1, ext_ok, ext_missing, box'},
        )
        box.children.extend([target, label, switch])

        existing = {'box', 'entry_1', 'entry_2', 'ext_ok'}
        rename_map = resolve_ids_and_remap(box, existing, clear_dangling_external=False)

        self.assertEqual(box.id, 'box_1')
        self.assertEqual(target.id, 'entry_3')  # skipped taken entry_2
        self.assertEqual(label.id, '')  # empty stays empty
        self.assertEqual(switch.id, 'sw')  # non-colliding kept verbatim
        self.assertEqual(rename_map, {'box': 'box_1', 'entry_1': 'entry_3'})

        # Normalized underscore prop name remaps internal ref; arbitrary label untouched
        self.assertEqual(label.properties['mnemonic_widget'], 'entry_3')
        self.assertEqual(label.properties['label'], 'entry_1')
        self.assertEqual(label.properties['adjustment'], 'ext_ok')
        self.assertEqual(label.properties['hadjustment'], 'ext_missing')

        # Comma-separated widgets remaps only renamed internal tokens, preserving order
        self.assertEqual(switch.properties['widgets'], 'entry_3, ext_ok, ext_missing, box_1')

        # Signals remap internal target, leave external untouched
        self.assertEqual(label.signals[0]['object'], 'entry_3')
        self.assertEqual(label.signals[1]['object'], 'ext_missing')

        # clear_dangling_external=True clears dangling single-ID refs, leaves widgets & signals alone
        label2 = Item(
            uuid='__l2',
            object_class='GtkLabel',
            id='lbl2',
            properties={
                'adjustment': 'ext_ok',
                'hadjustment': 'ext_missing',
                'widgets': 'ext_missing, ext_ok',
            },
            property_attrs={'hadjustment': {'translatable': 'no'}},
            signals=[{'name': 'x', 'handler': 'h', 'object': 'ext_missing'}],
        )
        resolve_ids_and_remap(label2, {'ext_ok'}, clear_dangling_external=True)
        self.assertEqual(label2.properties['adjustment'], 'ext_ok')
        self.assertNotIn('hadjustment', label2.properties)
        self.assertNotIn('hadjustment', label2.property_attrs)
        self.assertEqual(label2.properties['widgets'], 'ext_missing, ext_ok')
        self.assertEqual(label2.signals[0]['object'], 'ext_missing')

    def test_resolve_ids_skips_ids_already_assigned_within_subtree(self) -> None:
        """If two nodes in the same subtree share an ID, the second suffixes without colliding."""
        from gtkdm.editor.model import Item, resolve_ids_and_remap

        root = Item(uuid='__r', object_class='GtkBox', id='dup')
        child = Item(uuid='__c', object_class='GtkLabel', id='dup', parent=root)
        root.children.append(child)

        resolve_ids_and_remap(root, {'dup_1'})
        self.assertEqual(root.id, 'dup')
        self.assertEqual(child.id, 'dup_2')


class TestDocumentDuplicateAndPlacement(unittest.TestCase):
    """Verify ``Document`` duplicate helpers, top-level sibling APIs, and container placement rules."""

    def test_protected_root_can_accept_child_and_existing_ids(self) -> None:
        """``is_protected_root``, ``can_accept_child``, and ``existing_ids`` report document state accurately."""
        from gtkdm.editor.model import Document, Item

        adj = Item(uuid='__adj', object_class='GtkAdjustment', id='adj1')
        win = Item(uuid='__win', object_class='GtkWindow', id='main_win')
        frame = Item(uuid='__frm', object_class='GtkFrame', id='frm1', parent=win)
        win.children.append(frame)
        doc = Document(objects=[adj, win])

        self.assertTrue(doc.is_protected_root(win))
        self.assertFalse(doc.is_protected_root(adj))
        self.assertFalse(doc.is_protected_root(frame))
        self.assertEqual(doc.existing_ids(), {'adj1', 'main_win', 'frm1'})

        self.assertTrue(doc.can_accept_child(frame.uuid))
        self.assertFalse(doc.can_accept_child(win.uuid))
        self.assertFalse(doc.can_accept_child('__nonexistent'))
        lbl = doc.add_child(frame.uuid, 'GtkLabel', obj_id='lbl1')
        self.assertFalse(doc.can_accept_child(frame.uuid))
        self.assertFalse(doc.can_accept_child(lbl.uuid))

    def test_insert_and_remove_top_level_siblings(self) -> None:
        """``insert_top_level`` and ``remove_top_level`` manage non-root siblings and reject roots/windows."""
        from gtkdm.editor.model import Document, Item

        doc = Document.new_empty()
        adj1 = Item(uuid='__adj1', object_class='GtkAdjustment', id='adj1')
        adj2 = Item(uuid='__adj2', object_class='GtkAdjustment', id='adj2')

        # Default index inserts before doc.root
        doc.insert_top_level(adj1)
        self.assertEqual([obj.uuid for obj in doc.objects], [adj1.uuid, doc.root.uuid])
        self.assertIs(doc.get_item(adj1.uuid), adj1)

        # Explicit index inserts after adj1
        doc.insert_top_level(adj2, index=1)
        self.assertEqual([obj.uuid for obj in doc.objects], [adj1.uuid, adj2.uuid, doc.root.uuid])

        # Reject window class or parented item
        extra_win = Item(uuid='__w2', object_class='AdwWindow', id='w2')
        with self.assertRaises(ValueError):
            doc.insert_top_level(extra_win)
        with self.assertRaises(ValueError):
            doc.insert_top_level(doc.root.children[0])

        # Reject removing root or child
        with self.assertRaises(ValueError):
            doc.remove_top_level(doc.root.uuid)
        with self.assertRaises(ValueError):
            doc.remove_top_level(doc.root.children[0].uuid)

        # Remove top-level sibling returns (item, old_index) and unregisters
        removed, idx = doc.remove_top_level(adj1.uuid)
        self.assertIs(removed, adj1)
        self.assertEqual(idx, 0)
        self.assertIsNone(doc.get_item(adj1.uuid))
        self.assertEqual([obj.uuid for obj in doc.objects], [adj2.uuid, doc.root.uuid])

    def test_free_positioned_collision_stepping_and_no_transform_start(self) -> None:
        """``next_free_position`` steps ``(+16, +16)`` snapped to 8px from transform or ``(0, 0)``."""
        from gtkdm.editor.model import Document

        doc = Document.new_empty(child_class='Layout')
        layout = doc.root.children[0]
        a = doc.add_child(layout.uuid, 'GtkButton', layout={'transform': 'translate(10, 14)'})
        # Snapped source (10,14) + (16,16) = (26,30) -> (24,32)
        self.assertEqual(doc.next_free_position(layout.uuid, a.layout), (24, 32))

        # Occupy (24, 32) -> steps again to (40, 48)
        doc.add_child(layout.uuid, 'GtkButton', layout={'transform': 'translate(24, 32)'})
        self.assertEqual(doc.next_free_position(layout.uuid, a.layout), (40, 48))

        # Missing transform starts at (0, 0); if occupied, steps to (16, 16)
        b = doc.add_child(layout.uuid, 'GtkLabel')
        self.assertEqual(doc.next_free_position(layout.uuid, b.layout), (16, 16))
        doc.add_child(layout.uuid, 'GtkLabel', layout={'transform': 'translate(16, 16)'})
        self.assertEqual(doc.next_free_position(layout.uuid, b.layout), (32, 32))

        # prepare_duplicate applies computed transform
        cloned, parent_uuid, index = doc.prepare_duplicate(a.uuid)
        self.assertEqual(parent_uuid, layout.uuid)
        self.assertIsNone(index)
        self.assertEqual(cloned.layout['transform'], 'translate(40, 48)')

    def test_ordered_container_duplicate_inserts_at_selected_index_plus_one(self) -> None:
        """Ordered containers place the duplicate at ``selected_index + 1``."""
        from gtkdm.editor.model import Document

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        first = doc.add_child(box.uuid, 'GtkLabel', obj_id='l1')
        doc.add_child(box.uuid, 'GtkLabel', obj_id='l2')

        cloned, parent_uuid, index = doc.prepare_duplicate(first.uuid)
        self.assertEqual(parent_uuid, box.uuid)
        self.assertEqual(index, 1)
        self.assertEqual(cloned.id, 'l1_1')

    def test_grid_span_preserving_row_major_fit_and_expansion(self) -> None:
        """``next_unoccupied_grid_footprint`` preserves spans and expands columns/rows as needed."""
        from gtkdm.editor.model import Document

        doc = Document.new_empty(child_class='GtkGrid')
        grid = doc.root.children[0]
        # Default 3x3; occupy (0,0) with 2x1
        wide = doc.add_child(
            grid.uuid,
            'GtkLabel',
            obj_id='w',
            layout={'column': '0', 'row': '0', 'column-span': '2', 'row-span': '1'},
        )
        # Only col 2 left in row 0, so a 2x1 duplicate wraps to (0, 1)
        cloned, parent_uuid, index = doc.prepare_duplicate(wide.uuid)
        self.assertEqual(parent_uuid, grid.uuid)
        self.assertIsNone(index)
        self.assertEqual(cloned.layout, {'column': '0', 'row': '1', 'column-span': '2', 'row-span': '1'})

        # col_span > cols expands columns
        cols, rows = doc.get_grid_dimensions(grid.uuid)
        self.assertEqual((cols, rows), (3, 3))
        pos = doc.next_unoccupied_grid_footprint(grid.uuid, col_span=4, row_span=1)
        self.assertEqual(pos, (0, 1))
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (4, 3))

        # Fill remaining rows completely and verify row expansion
        doc.set_grid_dimensions(grid.uuid, columns=2, rows=1)
        doc.add_child(grid.uuid, 'GtkLabel', layout={'column': '0', 'row': '0'})
        doc.add_child(grid.uuid, 'GtkLabel', layout={'column': '1', 'row': '0'})
        pos_expanded = doc.next_unoccupied_grid_footprint(grid.uuid, col_span=1, row_span=2)
        self.assertEqual(pos_expanded, (0, 1))
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (2, 3))

    def test_paned_free_slot_and_full_parent_guard(self) -> None:
        """``prepare_duplicate`` picks the free ``GtkPaned`` slot and rejects full or protected items."""
        from gtkdm.editor.model import Document

        doc = Document.new_empty(child_class='GtkPaned')
        paned = doc.root.children[0]
        self.assertEqual(doc.first_free_paned_slot(paned.uuid), 'start-child')

        start = doc.add_child(paned.uuid, 'GtkLabel', obj_id='s', child_name='start-child', is_property_child=True)
        self.assertEqual(doc.first_free_paned_slot(paned.uuid), 'end-child')

        cloned, parent_uuid, index = doc.prepare_duplicate(start.uuid)
        self.assertEqual(parent_uuid, paned.uuid)
        self.assertIsNone(index)
        self.assertEqual(cloned.child_name, 'end-child')
        self.assertTrue(cloned.is_property_child)

        doc.insert_existing_child(parent_uuid, cloned)
        self.assertIsNone(doc.first_free_paned_slot(paned.uuid))
        with self.assertRaises(ValueError):
            doc.prepare_duplicate(start.uuid)
        with self.assertRaises(ValueError):
            doc.prepare_duplicate(doc.root.uuid)

    def test_prepare_duplicate_top_level_sibling_does_not_bundle_refs(self) -> None:
        """Duplicating a non-root top-level object inserts at ``index + 1`` without cloning refs."""
        from gtkdm.editor.model import Document, Item

        adj = Item(uuid='__adj', object_class='GtkAdjustment', id='adj1')
        menu = Item(uuid='__menu', object_class='DisplayMenu', id='menu1', properties={'adjustment': 'adj1'})
        win = Item(uuid='__win', object_class='GtkWindow')
        doc = Document(objects=[adj, menu, win])

        cloned, parent_uuid, index = doc.prepare_duplicate(menu.uuid)
        self.assertIsNone(parent_uuid)
        self.assertEqual(index, 2)
        self.assertEqual(cloned.id, 'menu1_1')
        self.assertEqual(cloned.properties['adjustment'], 'adj1')
        self.assertEqual(len(doc.objects), 3)  # adj1 was NOT cloned or bundled


class TestInsertSubtreeCommand(unittest.TestCase):
    """Verify atomic ``InsertSubtreeCommand`` undo/redo and selection hints."""

    def test_container_insert_preserves_instance_and_selection_hints(self) -> None:
        """Undo removes the inserted subtree and hints prior/parent/root; redo re-inserts exact instance."""
        from gtkdm.editor.model import Document
        from gtkdm.editor.model.commands import InsertSubtreeCommand

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        first = doc.add_child(box.uuid, 'GtkLabel', obj_id='l1')
        doc.add_child(box.uuid, 'GtkLabel', obj_id='l2')

        cloned, parent_uuid, index = doc.prepare_duplicate(first.uuid)
        cmd = InsertSubtreeCommand(
            doc,
            cloned,
            parent_uuid=parent_uuid,
            index=index,
            description='Duplicate GtkLabel',
            prev_selection_uuid=first.uuid,
        )
        doc.commands.push(cmd)
        self.assertEqual(box.children[1].uuid, cloned.uuid)
        self.assertIs(box.children[1], cloned)
        self.assertEqual(cmd.description, 'Duplicate GtkLabel')

        # Undo removes cloned and prefers prev_selection_uuid
        doc.commands.undo()
        self.assertIsNone(doc.get_item(cloned.uuid))
        self.assertEqual(cmd.undo_select_uuid, first.uuid)

        # Redo re-inserts the exact same Item instance at index 1 and hints cloned.uuid
        doc.commands.redo()
        self.assertIs(box.children[1], cloned)
        self.assertEqual(cmd.redo_select_uuid, cloned.uuid)

        # Fallback order when prev_selection_uuid is missing/gone: parent_uuid -> doc.root.uuid
        cmd_no_prev = InsertSubtreeCommand(
            doc,
            doc.prepare_duplicate(first.uuid)[0],
            parent_uuid=box.uuid,
            prev_selection_uuid='__missing',
        )
        self.assertEqual(cmd_no_prev.undo_select_uuid, box.uuid)

        cmd_no_parent = InsertSubtreeCommand(
            doc,
            doc.prepare_duplicate(first.uuid)[0],
            parent_uuid='__missing_parent',
            prev_selection_uuid='__missing',
        )
        self.assertEqual(cmd_no_parent.undo_select_uuid, doc.root.uuid)

    def test_top_level_insert_undo_redo_preserves_index_and_instance(self) -> None:
        """``InsertSubtreeCommand`` with ``parent_uuid=None`` manages ``Document.objects`` siblings."""
        from gtkdm.editor.model import Document, Item
        from gtkdm.editor.model.commands import InsertSubtreeCommand

        adj = Item(uuid='__adj', object_class='GtkAdjustment', id='adj1')
        win = Item(uuid='__win', object_class='GtkWindow')
        doc = Document(objects=[adj, win])

        cloned, parent_uuid, index = doc.prepare_duplicate(adj.uuid)
        self.assertIsNone(parent_uuid)
        cmd = InsertSubtreeCommand(
            doc,
            cloned,
            parent_uuid=None,
            index=index,
            description='Duplicate GtkAdjustment',
            prev_selection_uuid=adj.uuid,
        )
        doc.commands.push(cmd)
        self.assertEqual([o.uuid for o in doc.objects], [adj.uuid, cloned.uuid, win.uuid])

        doc.commands.undo()
        self.assertEqual([o.uuid for o in doc.objects], [adj.uuid, win.uuid])
        self.assertEqual(cmd.undo_select_uuid, adj.uuid)

        doc.commands.redo()
        self.assertIs(doc.objects[1], cloned)
        self.assertEqual(cmd.redo_select_uuid, cloned.uuid)

        # Fallback to doc.root when prev_selection_uuid is absent on top-level command
        cmd_fallback = InsertSubtreeCommand(doc, cloned, parent_uuid=None)
        self.assertEqual(cmd_fallback.undo_select_uuid, win.uuid)

    def test_to_canvas_xml_remaps_descendant_single_id_refs_without_mutation(self) -> None:
        """``to_canvas_xml`` maps descendant ``GParamObject`` refs to UUIDs while preserving model text."""
        import xml.etree.ElementTree as ElementTree
        from gtkdm.editor.model import Document

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        entry = doc.add_child(box.uuid, 'GtkEntry', obj_id='entry_1')
        lbl = doc.add_child(box.uuid, 'GtkLabel', properties={'mnemonic-widget': 'entry_1'})

        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        root_el = ElementTree.fromstring(canvas_xml)
        lbl_el = root_el.find(f".//object[@id='{lbl.uuid}']")
        self.assertIsNotNone(lbl_el)
        assert lbl_el is not None
        prop_el = lbl_el.find("./property[@name='mnemonic-widget']")
        self.assertIsNotNone(prop_el)
        assert prop_el is not None
        self.assertEqual(prop_el.text, entry.uuid)
        # Model itself is untouched
        self.assertEqual(lbl.properties['mnemonic-widget'], 'entry_1')


if __name__ == '__main__':
    unittest.main()
