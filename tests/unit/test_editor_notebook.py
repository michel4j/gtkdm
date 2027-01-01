"""Tier 1 pure-Python tests for ``GtkNotebook`` and ``GtkNotebookPage`` authoring."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model import (
    DESIGN_PLACEHOLDER_CLASS,
    Document,
    DocumentValidationError,
    Item,
)
from gtkdm.editor.model.clipboard import ClipboardPayloadError, plan_paste
from gtkdm.editor.model.commands import (
    AddNotebookPageCommand,
    RemoveNotebookPageCommand,
    ReparentIntoNewNotebookPageCommand,
)
from gtkdm.editor.model.structure import (
    make_notebook_page_item,
    next_notebook_page_label,
    notebook_page_child,
    notebook_page_tab,
    notebook_pages,
)


class TestNotebookModelAndSaveSafety(unittest.TestCase):
    """Verify placeholder emission, save-time validation, and naming for ``GtkNotebookPage``."""

    def test_empty_notebook_page_emits_placeholder_in_canvas_xml_and_blocks_save(self) -> None:
        """Empty page projects a ``DesignPlaceholder`` child and raises on canonical ``to_xml()``."""
        doc = Document.new_empty(child_class='GtkNotebook')
        nb = doc.root.children[0]
        p1 = make_notebook_page_item('Page 1', content_child=Item(uuid='__c1', object_class='GtkLabel'))
        p2 = make_notebook_page_item('Page 2')
        doc.insert_existing_child(nb.uuid, p1)
        doc.insert_existing_child(nb.uuid, p2)

        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        root = ElementTree.fromstring(canvas_xml)
        pages = root.findall(f".//object[@id='{nb.uuid}']/child/object[@class='GtkNotebookPage']")
        self.assertEqual(len(pages), 2)
        p2_child = pages[1].find("./property[@name='child']/object")
        self.assertIsNotNone(p2_child)
        assert p2_child is not None
        self.assertEqual(p2_child.attrib['class'], DESIGN_PLACEHOLDER_CLASS)
        slot_name = p2_child.find("./property[@name='slot-name']")
        self.assertIsNotNone(slot_name)
        assert slot_name is not None
        self.assertEqual(slot_name.text, 'child')

        # Canonical save blocks empty page with actionable error message
        with self.assertRaises(DocumentValidationError) as ctx:
            doc.to_xml()
        self.assertIn('Page 2', str(ctx.exception))
        self.assertIn('no content widget', str(ctx.exception))

        # Filling Page 2 allows canonical save
        doc.add_child(p2.uuid, 'GtkButton', obj_id='btn2')
        xml_str = doc.to_xml_string()
        self.assertIn('GtkNotebookPage', xml_str)
        self.assertNotIn(DESIGN_PLACEHOLDER_CLASS, xml_str)

    def test_next_unused_page_label(self) -> None:
        """``next_notebook_page_label`` picks the lowest unused 1-based ``Page N``."""
        doc = Document.new_empty(child_class='GtkNotebook')
        nb = doc.root.children[0]
        self.assertEqual(next_notebook_page_label(nb), 'Page 1')
        doc.insert_existing_child(nb.uuid, make_notebook_page_item('Page 1'))
        doc.insert_existing_child(nb.uuid, make_notebook_page_item('Page 3'))
        self.assertEqual(next_notebook_page_label(nb), 'Page 2')
        doc.insert_existing_child(nb.uuid, make_notebook_page_item('Page 2'))
        self.assertEqual(next_notebook_page_label(nb), 'Page 4')

    def test_strict_notebook_page_invariant(self) -> None:
        """``GtkNotebook`` accepts only ``GtkNotebookPage`` and vice versa."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        with self.assertRaises(ValueError):
            doc.add_child(nb.uuid, 'GtkLabel', obj_id='bad')
        with self.assertRaises(ValueError):
            doc.insert_existing_child(box.uuid, make_notebook_page_item('Page 1'))


class TestNotebookCommandsAndGuards(unittest.TestCase):
    """Verify Add/Remove Page commands, tab deletion guard, and paste/duplicate rules."""

    def test_add_and_remove_notebook_page_commands_undo_redo(self) -> None:
        """``AddNotebookPageCommand`` and ``RemoveNotebookPageCommand`` preserve order and hints."""
        doc = Document.new_empty(child_class='GtkNotebook')
        nb = doc.root.children[0]

        add1 = AddNotebookPageCommand(doc, nb.uuid, prev_selection_uuid=nb.uuid, prev_active_page_uuid=None)
        doc.commands.push(add1)
        p1 = add1.created_page
        assert p1 is not None
        self.assertEqual(len(notebook_pages(nb)), 1)
        self.assertEqual(add1.redo_select_uuid, p1.uuid)
        self.assertEqual(add1.redo_active_page, (nb.uuid, p1.uuid))

        add2 = AddNotebookPageCommand(doc, nb.uuid, prev_selection_uuid=p1.uuid, prev_active_page_uuid=p1.uuid)
        doc.commands.push(add2)
        p2 = add2.created_page
        assert p2 is not None
        self.assertEqual(len(notebook_pages(nb)), 2)

        rem1 = RemoveNotebookPageCommand(doc, p1.uuid)
        doc.commands.push(rem1)
        self.assertEqual(notebook_pages(nb), [p2])
        self.assertEqual(rem1.redo_select_uuid, p2.uuid)
        self.assertEqual(rem1.redo_active_page, (nb.uuid, p2.uuid))
        self.assertEqual(rem1.undo_select_uuid, p1.uuid)
        self.assertEqual(rem1.undo_active_page, (nb.uuid, p1.uuid))

        doc.commands.undo()
        self.assertEqual(notebook_pages(nb), [p1, p2])

        # Removing last remaining pages down to 0 is allowed
        doc.commands.push(RemoveNotebookPageCommand(doc, p1.uuid))
        rem_last = RemoveNotebookPageCommand(doc, p2.uuid)
        doc.commands.push(rem_last)
        self.assertEqual(notebook_pages(nb), [])
        self.assertEqual(rem_last.redo_select_uuid, nb.uuid)
        self.assertEqual(rem_last.redo_active_page, (nb.uuid, None))

    def test_reparent_into_new_notebook_page_command(self) -> None:
        """``ReparentIntoNewNotebookPageCommand`` atomically wraps widget and restores on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        btn = doc.add_child(box.uuid, 'GtkButton', obj_id='btn1')
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        p1 = make_notebook_page_item('Page 1', content_child=Item(uuid='__x', object_class='GtkLabel'))
        doc.insert_existing_child(nb.uuid, p1)

        cmd = ReparentIntoNewNotebookPageCommand(doc, btn.uuid, nb.uuid, prev_active_page_uuid=p1.uuid)
        doc.commands.push(cmd)
        assert cmd.created_page is not None
        self.assertIs(notebook_page_child(cmd.created_page), btn)
        self.assertEqual(cmd.redo_active_page, (nb.uuid, cmd.created_page.uuid))
        self.assertEqual(cmd.undo_active_page, (nb.uuid, p1.uuid))

        doc.commands.undo()
        self.assertIs(btn.parent, box)
        self.assertEqual(notebook_pages(nb), [p1])

    def test_tab_delete_cut_and_duplicate_blocked(self) -> None:
        """``GtkNotebookPage`` ``tab`` widgets block Delete, Cut, and Duplicate."""
        doc = Document.new_empty(child_class='GtkNotebook')
        nb = doc.root.children[0]
        page = make_notebook_page_item('Page 1')
        doc.insert_existing_child(nb.uuid, page)
        tab = notebook_page_tab(page)
        assert tab is not None
        self.assertFalse(doc.can_delete_item(tab))
        with self.assertRaises(ValueError):
            doc.prepare_duplicate(tab.uuid)

    def test_paste_notebook_page_restriction_and_paste_widget_onto_notebook(self) -> None:
        """``GtkNotebookPage`` pastes only into ``GtkNotebook``; widgets fill empty active page else wrap."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        p1 = make_notebook_page_item('Page 1')
        doc.insert_existing_child(nb.uuid, p1)

        page_src = make_notebook_page_item('Copied', content_child=Item(uuid='__src_c', object_class='GtkLabel'))
        with self.assertRaises(ClipboardPayloadError):
            plan_paste(doc, page_src, selected_uuid=box.uuid)

        cloned_page, parent_uuid, _idx = plan_paste(doc, page_src, selected_uuid=nb.uuid)
        self.assertEqual(cloned_page.object_class, 'GtkNotebookPage')
        self.assertEqual(parent_uuid, nb.uuid)

        # Widget pasted onto GtkNotebook with empty active page fills that page's child slot
        btn_src = Item(uuid='__btn_src', object_class='GtkButton', layout={'transform': 'translate(10, 10)'})
        placed, p_uuid, _idx = plan_paste(doc, btn_src, selected_uuid=nb.uuid, active_page_uuid=p1.uuid)
        self.assertEqual(placed.object_class, 'GtkButton')
        self.assertEqual(p_uuid, p1.uuid)
        self.assertEqual(placed.child_name, 'child')
        self.assertTrue(placed.is_property_child)
        self.assertEqual(placed.layout, {})

        # Once active page has a child, pasting onto GtkNotebook wraps in a new GtkNotebookPage
        doc.insert_existing_child(p1.uuid, placed)
        placed2, p_uuid2, _idx2 = plan_paste(doc, btn_src, selected_uuid=nb.uuid, active_page_uuid=p1.uuid)
        self.assertEqual(placed2.object_class, 'GtkNotebookPage')
        self.assertEqual(p_uuid2, nb.uuid)
        self.assertIsNotNone(notebook_page_child(placed2))


if __name__ == '__main__':
    unittest.main()
