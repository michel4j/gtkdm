"""Tier 1 pure-Python unit tests for Ticket #90 clipboard model, codec, planner, and Cut command."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model import (
    CURRENT_SCHEMA_VERSION,
    DESIGN_PLACEHOLDER_CLASS,
    EDITOR_CSS_CLASSES,
    SCHEMA_LIB,
    Document,
    Item,
    PlaceholderMode,
    SlotTarget,
)
from gtkdm.editor.model.commands import CommandStack, RemoveWidgetCommand
from gtkdm.migrations import format_schema_version

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'model'


class _DummyCancellable:
    """Minimal pure-Python cancellable double matching ``Gio.Cancellable.is_cancelled``."""

    def __init__(self, cancelled: bool = False) -> None:
        self._cancelled = cancelled

    def is_cancelled(self) -> bool:
        return self._cancelled


class TestClipboardImportHygiene(unittest.TestCase):
    """Ensure ``model/clipboard.py`` stays strictly pure Python with zero GI/EPICS imports."""

    def test_clipboard_model_has_zero_gi_imports(self) -> None:
        """``src/gtkdm/editor/model/clipboard.py`` never imports ``gi``, ``gepics``, or ``epics``."""
        path = MODEL_DIR / 'clipboard.py'
        self.assertTrue(path.exists(), 'src/gtkdm/editor/model/clipboard.py must exist')
        forbidden = frozenset({'gi', 'gepics', 'epics'})
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name.split('.')[0], forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn(node.module.split('.')[0], forbidden)

        code = (
            'import sys\n'
            'import gtkdm.editor.model.clipboard\n'
            'assert "gi" not in sys.modules\n'
        )
        env = os.environ.copy()
        env['DISPLAY'] = ''
        env['WAYLAND_DISPLAY'] = ''
        result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)


class TestInMemoryClipboard(unittest.TestCase):
    """Verify synchronous ``InMemoryClipboard`` semantics for headless tests."""

    def test_write_read_helpers_changed_and_cancelled(self) -> None:
        """``InMemoryClipboard`` supports custom XML, plain text, foreign, clear, and cancellation."""
        from gtkdm.editor.model.clipboard import GTKDM_WIDGET_MIME, InMemoryClipboard

        self.assertEqual(GTKDM_WIDGET_MIME, 'application/x-gtkdm-widget+xml')
        cb = InMemoryClipboard()
        events: list[int] = []
        cb.connect_changed(lambda: events.append(len(events) + 1))

        self.assertFalse(cb.has_pasteable_format())
        got: list[tuple[str | None, bool]] = []
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)))
        self.assertEqual(got, [(None, False)])

        cb.write('<interface/>')
        self.assertTrue(cb.has_pasteable_format())
        self.assertEqual(len(events), 1)
        got.clear()
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)))
        self.assertEqual(got, [('<interface/>', True)])

        # Cancelled read delivers (None, False)
        got.clear()
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)), cancellable=_DummyCancellable(True))
        self.assertEqual(got, [(None, False)])

        # Plain text helper
        cb.set_plain_text('<object class="GtkLabel"/>')
        self.assertTrue(cb.has_pasteable_format())
        got.clear()
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)))
        self.assertEqual(got, [('<object class="GtkLabel"/>', False)])

        # Custom XML helper
        cb.set_custom_xml('<interface><object class="GtkButton"/></interface>')
        self.assertTrue(cb.has_pasteable_format())
        got.clear()
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)))
        self.assertEqual(got, [('<interface><object class="GtkButton"/></interface>', True)])

        # Foreign-only clipboard reports not pasteable
        cb.set_foreign()
        self.assertFalse(cb.has_pasteable_format())
        got.clear()
        cb.read_async(lambda text, is_custom: got.append((text, is_custom)))
        self.assertEqual(got, [(None, False)])

        # Clear empties clipboard
        cb.set_plain_text('hello')
        cb.clear()
        self.assertFalse(cb.has_pasteable_format())
        self.assertEqual(len(events), 6)


class TestClipboardCodec(unittest.TestCase):
    """Verify canonical XML subtree serialization, deserialization, migration, and validation."""

    def test_serialize_and_deserialize_round_trip_preserves_subtree_and_drops_root_slot(self) -> None:
        """Serialization emits canonical ``<interface>`` envelope and preserves all metadata."""
        from gtkdm.editor.model.clipboard import (
            deserialize_clipboard_xml,
            serialize_item_to_clipboard_xml,
        )

        root = Item(
            uuid='__root',
            object_class='GtkBox',
            id='card',
            is_property_child=True,
            child_name='start-child',
            properties={'spacing': '8', 'tooltip-text': '{PV}:info'},
            property_attrs={'tooltip-text': {'translatable': 'yes'}},
            layout={'column': '1', 'column-span': '2', 'transform': 'translate(16, 24)'},
            styles=['card', 'design-selected', 'accent'],
            signals=[{'name': 'destroy', 'handler': 'on_destroy', 'object': 'entry1'}],
        )
        child = Item(
            uuid='__child',
            object_class='GtkLabel',
            id='lbl1',
            parent=root,
            is_property_child=True,
            child_name='label-widget',
            properties={'label': '{PREFIX}Title'},
            styles=['title-4', 'design-dragging'],
        )
        root.children.append(child)

        xml = serialize_item_to_clipboard_xml(root)
        el = ElementTree.fromstring(xml)
        self.assertEqual(el.tag, 'interface')
        requires = {r.get('lib'): r.get('version') for r in el.findall('./requires')}
        self.assertEqual(requires.get('gtk'), '4.0')
        self.assertEqual(requires.get(SCHEMA_LIB), format_schema_version(CURRENT_SCHEMA_VERSION))
        objs = el.findall('./object')
        self.assertEqual(len(objs), 1)
        self.assertEqual(objs[0].get('class'), 'GtkBox')
        self.assertEqual(objs[0].get('id'), 'card')

        parsed = deserialize_clipboard_xml(xml, is_custom_mime=True)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertNotEqual(parsed.uuid, root.uuid)
        self.assertIsNone(parsed.parent)
        self.assertIsNone(parsed.child_name)
        self.assertFalse(parsed.is_property_child)
        self.assertEqual(parsed.id, 'card')
        self.assertEqual(parsed.properties, {'spacing': '8', 'tooltip-text': '{PV}:info'})
        self.assertEqual(parsed.property_attrs, {'tooltip-text': {'translatable': 'yes'}})
        self.assertEqual(parsed.layout, {'column': '1', 'column-span': '2', 'transform': 'translate(16, 24)'})
        # Editor CSS classes stripped via normalize_styles()
        self.assertEqual(parsed.styles, ['card', 'accent'])
        for cls_name in EDITOR_CSS_CLASSES:
            self.assertNotIn(cls_name, parsed.styles)
        self.assertEqual(parsed.signals, [{'name': 'destroy', 'handler': 'on_destroy', 'object': 'entry1'}])

        self.assertEqual(len(parsed.children), 1)
        pchild = parsed.children[0]
        self.assertIs(pchild.parent, parsed)
        self.assertEqual(pchild.child_name, 'label-widget')
        self.assertTrue(pchild.is_property_child)
        self.assertEqual(pchild.properties, {'label': '{PREFIX}Title'})
        self.assertEqual(pchild.styles, ['title-4'])

    def test_plain_text_bare_object_and_silent_noops(self) -> None:
        """Plain text accepts bare ``<object>`` and returns ``None`` for unrelated text or ``.blp``."""
        from gtkdm.editor.model.clipboard import deserialize_clipboard_xml

        bare = '<object class="GtkButton" id="b1"><property name="label">OK</property></object>'
        parsed = deserialize_clipboard_xml(bare, is_custom_mime=False)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed.object_class, 'GtkButton')
        self.assertEqual(parsed.id, 'b1')
        self.assertEqual(parsed.properties['label'], 'OK')

        for ignored in ('', '   \n', 'hello world', 'using Gtk 4.0;\nGtkLabel { label: "hi"; }', '<div>hi</div>'):
            self.assertIsNone(deserialize_clipboard_xml(ignored, is_custom_mime=False), repr(ignored))

    def test_rejections_and_schema_migration(self) -> None:
        """Invalid payloads raise ``ClipboardPayloadError``; older schemas auto-migrate."""
        from gtkdm.editor.model.clipboard import ClipboardPayloadError, deserialize_clipboard_xml

        # Malformed or empty custom MIME raises
        with self.assertRaises(ClipboardPayloadError):
            deserialize_clipboard_xml('', is_custom_mime=True)
        with self.assertRaises(ClipboardPayloadError):
            deserialize_clipboard_xml('<interface><broken', is_custom_mime=True)

        # Bare <object> under custom MIME raises
        with self.assertRaises(ClipboardPayloadError):
            deserialize_clipboard_xml('<object class="GtkLabel"/>', is_custom_mime=True)

        # <template>, window classes, multi-object, DesignPlaceholder anywhere
        bad_payloads = [
            '<interface><template class="Foo" parent="GtkBox"/></interface>',
            '<template class="Foo" parent="GtkBox"/>',
            '<interface><object class="GtkWindow"/></interface>',
            '<interface><object class="AdwApplicationWindow"/></interface>',
            '<interface><object class="GtkLabel"/><object class="GtkButton"/></interface>',
            '<interface/>',
            f'<interface><object class="GtkBox"><child><object class="{DESIGN_PLACEHOLDER_CLASS}"/></child></object></interface>',
            f'<interface><requires lib="gtkdm" version="{CURRENT_SCHEMA_VERSION + 1}.0"/><object class="GtkLabel"/></interface>',
            '<interface><requires lib="gtkdm" version="bad"/><object class="GtkLabel"/></interface>',
        ]
        for payload in bad_payloads:
            with self.assertRaises(ClipboardPayloadError, msg=payload):
                deserialize_clipboard_xml(payload, is_custom_mime=True)

        # Older schema (unversioned v0) with removed legacy DisplayFrame property auto-migrates
        legacy = (
            '<interface>'
            '<requires lib="gtk" version="4.0"/>'
            '<object class="DisplayFrame" id="df">'
            '<property name="shadow-type">in</property>'
            '</object>'
            '</interface>'
        )
        migrated = deserialize_clipboard_xml(legacy, is_custom_mime=False)
        self.assertIsNotNone(migrated)
        assert migrated is not None
        self.assertEqual(migrated.object_class, 'DisplayFrame')
        self.assertNotIn('shadow-type', migrated.properties)


class TestPlanPaste(unittest.TestCase):
    """Verify ``plan_paste`` routing, ID preservation/suffixing, slot targets, and placement."""

    def test_top_level_sibling_routing(self) -> None:
        """Top-level classes route into ``Document.objects`` after selected sibling else before root."""
        from gtkdm.editor.model.clipboard import TOP_LEVEL_SIBLING_CLASSES, plan_paste

        for cls_name in ('DisplayMenu', 'GtkPopover', 'GtkPopoverMenu', 'GtkAdjustment', 'GtkSizeGroup', 'GtkTextBuffer'):
            self.assertIn(cls_name, TOP_LEVEL_SIBLING_CLASSES)

        doc = Document.new_empty()
        adj1 = Item(uuid='__adj1', object_class='GtkAdjustment', id='adj1')
        doc.insert_top_level(adj1)

        # Pasting GtkAdjustment with nothing selected inserts before doc.root (index None)
        incoming = Item(uuid='__src', object_class='GtkAdjustment', id='adj_new')
        cloned, parent_uuid, index = plan_paste(doc, incoming)
        self.assertIsNone(parent_uuid)
        self.assertIsNone(index)
        self.assertEqual(cloned.id, 'adj_new')

        # Pasting DisplayMenu (even though it's in CONTAINER_SPECS) routes to top-level after adj1
        menu_src = Item(uuid='__m', object_class='DisplayMenu', id='menu1')
        cloned_m, m_parent, m_index = plan_paste(doc, menu_src, selected_uuid=adj1.uuid)
        self.assertIsNone(m_parent)
        self.assertEqual(m_index, 1)
        self.assertEqual(cloned_m.id, 'menu1')

    def test_preserves_non_colliding_ids_and_remaps_colliding_ids(self) -> None:
        """``plan_paste`` keeps non-colliding IDs verbatim and suffixes/remaps colliding ones."""
        from gtkdm.editor.model.clipboard import plan_paste

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        doc.add_child(box.uuid, 'GtkEntry', obj_id='entry1')

        # Non-colliding ID preserved verbatim (Cut -> Paste scenario)
        fresh = Item(uuid='__f', object_class='GtkLabel', id='unique_lbl')
        cloned, parent_uuid, index = plan_paste(doc, fresh, selected_uuid=box.uuid)
        self.assertEqual(parent_uuid, box.uuid)
        self.assertIsNone(index)
        self.assertEqual(cloned.id, 'unique_lbl')

        # Colliding subtree remaps internal mnemonic-widget ref
        sub = Item(uuid='__s', object_class='GtkBox', id='sub')
        e = Item(uuid='__e', object_class='GtkEntry', id='entry1', parent=sub)
        lbl = Item(
            uuid='__l',
            object_class='GtkLabel',
            parent=sub,
            properties={'mnemonic-widget': 'entry1', 'adjustment': 'missing_adj'},
        )
        sub.children.extend([e, lbl])

        cloned2, _p, _i = plan_paste(doc, sub, selected_uuid=box.uuid, clear_dangling_external=True)
        self.assertEqual(cloned2.children[0].id, 'entry1_1')
        self.assertEqual(cloned2.children[1].properties['mnemonic-widget'], 'entry1_1')
        self.assertNotIn('adjustment', cloned2.children[1].properties)

    def test_ordered_container_sibling_vs_append_and_slot_target(self) -> None:
        """Ordered containers insert at ``selected_index + 1`` for sibling paste, append for container/slot."""
        from gtkdm.editor.model.clipboard import plan_paste

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        first = doc.add_child(box.uuid, 'GtkLabel', obj_id='l1')
        doc.add_child(box.uuid, 'GtkLabel', obj_id='l2')
        incoming = Item(uuid='__in', object_class='GtkButton', id='b1', layout={'transform': 'translate(10, 20)'})

        # Sibling selected -> index 1, transform stripped
        cloned_sib, p_uuid, idx = plan_paste(doc, incoming, selected_uuid=first.uuid)
        self.assertEqual(p_uuid, box.uuid)
        self.assertEqual(idx, 1)
        self.assertNotIn('transform', cloned_sib.layout)

        # Container selected -> append (None)
        _cloned_c, p_uuid, idx = plan_paste(doc, incoming, selected_uuid=box.uuid)
        self.assertEqual(p_uuid, box.uuid)
        self.assertIsNone(idx)

        # LINEAR slot target -> append (None)
        slot = SlotTarget(parent_uuid=box.uuid, slot_kind=PlaceholderMode.LINEAR)
        _cloned_s, p_uuid, idx = plan_paste(doc, incoming, slot_target=slot)
        self.assertEqual(p_uuid, box.uuid)
        self.assertIsNone(idx)

    def test_free_position_grid_paned_and_zero_capacity_error(self) -> None:
        """Free-pos, GtkGrid span clamping, GtkPaned slots, and zero-capacity abort work as specified."""
        from gtkdm.editor.model.clipboard import ClipboardPayloadError, plan_paste

        # Free-positioned free_pos overrides collision stepping and strips grid keys
        doc_free = Document.new_empty(child_class='Layout')
        layout = doc_free.root.children[0]
        src = Item(uuid='__src', object_class='GtkLabel', layout={'column': '2', 'transform': 'translate(8, 8)'})
        c_pos, p_uuid, _idx = plan_paste(doc_free, src, selected_uuid=layout.uuid, free_pos=(19, 34))
        self.assertEqual(p_uuid, layout.uuid)
        self.assertEqual(c_pos.layout, {'transform': 'translate(16, 32)'})

        c_auto, _p, _idx = plan_paste(doc_free, src, selected_uuid=layout.uuid)
        self.assertEqual(c_auto.layout, {'transform': 'translate(24, 24)'})

        # GtkGrid slot target clamps overlapping multi-cell span to 1x1
        doc_grid = Document.new_empty(child_class='GtkGrid')
        grid = doc_grid.root.children[0]
        doc_grid.add_child(grid.uuid, 'GtkLabel', layout={'column': '1', 'row': '0'})
        wide = Item(uuid='__w', object_class='GtkButton', layout={'column-span': '2', 'row-span': '1', 'transform': 'translate(8, 8)'})
        slot = SlotTarget(parent_uuid=grid.uuid, slot_kind=PlaceholderMode.GRID, grid_column=0, grid_row=0)
        c_grid, p_uuid, _idx = plan_paste(doc_grid, wide, slot_target=slot)
        self.assertEqual(p_uuid, grid.uuid)
        self.assertEqual(c_grid.layout.get('column'), '0')
        self.assertEqual(c_grid.layout.get('row'), '0')
        self.assertEqual(c_grid.layout.get('column-span', '1'), '1')
        self.assertNotIn('transform', c_grid.layout)

        # GtkPaned slot target assigns named property child
        doc_paned = Document.new_empty(child_class='GtkPaned')
        paned = doc_paned.root.children[0]
        p_slot = SlotTarget(
            parent_uuid=paned.uuid,
            slot_kind=PlaceholderMode.PANED,
            child_name='end-child',
            is_property_child=True,
        )
        c_paned, p_uuid, _idx = plan_paste(doc_paned, Item(uuid='__x', object_class='GtkLabel'), slot_target=p_slot)
        self.assertEqual(p_uuid, paned.uuid)
        self.assertEqual(c_paned.child_name, 'end-child')
        self.assertTrue(c_paned.is_property_child)

        # Zero capacity anywhere raises ClipboardPayloadError
        doc_full = Document.new_empty(child_class='GtkFrame')
        frm = doc_full.root.children[0]
        lbl = doc_full.add_child(frm.uuid, 'GtkLabel')
        with self.assertRaises(ClipboardPayloadError):
            plan_paste(doc_full, Item(uuid='__y', object_class='GtkLabel'), selected_uuid=lbl.uuid)


class TestRemoveWidgetCommandTopLevel(unittest.TestCase):
    """Verify ``RemoveWidgetCommand`` supports non-root top-level siblings, descriptions, and hints."""

    def test_remove_top_level_sibling_undo_redo_and_selection_hints(self) -> None:
        """Removing/cutting a top-level sibling restores exact index and hints selection."""
        doc = Document.new_empty()
        adj1 = Item(uuid='__adj1', object_class='GtkAdjustment', id='adj1')
        adj2 = Item(uuid='__adj2', object_class='GtkAdjustment', id='adj2')
        doc.insert_top_level(adj1, index=0)
        doc.insert_top_level(adj2, index=1)

        stack = CommandStack()
        # Removing adj2 (index 1) falls back to previous sibling adj1
        cmd2 = RemoveWidgetCommand(doc, adj2.uuid, description='Cut GtkAdjustment')
        self.assertEqual(cmd2.description, 'Cut GtkAdjustment')
        stack.push(cmd2)
        self.assertIsNone(doc.get_item(adj2.uuid))
        self.assertEqual(cmd2.redo_select_uuid, adj1.uuid)
        self.assertEqual(cmd2.undo_select_uuid, adj2.uuid)

        stack.undo()
        self.assertIs(doc.objects[1], adj2)
        self.assertIs(doc.get_item(adj2.uuid), adj2)

        # Removing adj1 (index 0) falls back to doc.root
        cmd1 = RemoveWidgetCommand(doc, adj1.uuid)
        self.assertEqual(cmd1.description, 'Remove GtkAdjustment')
        stack.push(cmd1)
        self.assertEqual(cmd1.redo_select_uuid, doc.root.uuid)
        self.assertEqual(cmd1.undo_select_uuid, adj1.uuid)

        stack.undo()
        self.assertIs(doc.objects[0], adj1)

    def test_remove_child_hints_parent_on_redo_and_item_on_undo(self) -> None:
        """Removing a child item hints ``parent.uuid`` on redo and ``item_uuid`` on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')

        cmd = RemoveWidgetCommand(doc, lbl.uuid, description='Cut GtkLabel')
        cmd.execute()
        self.assertEqual(cmd.redo_select_uuid, box.uuid)
        self.assertEqual(cmd.undo_select_uuid, lbl.uuid)
        cmd.undo()
        self.assertIs(box.children[0], lbl)


if __name__ == '__main__':
    unittest.main()
