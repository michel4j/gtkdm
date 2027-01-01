"""Tier 1 pure-Python unit tests for widget refs, GtkSizeGroup ``<widgets>``, auto-ID, and integrity commands."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model import (
    EDITOR_CSS_CLASSES,
    REF_HOVER_CSS_CLASS,
    Document,
    Item,
    clone_subtree,
    resolve_ids_and_remap,
)
from gtkdm.editor.model.commands import (
    CommandStack,
    RemoveNotebookPageCommand,
    RemoveWidgetCommand,
    SetIdCommand,
    SetMultiReferenceCommand,
    SetReferenceCommand,
    UnwrapContainerCommand,
)
from gtkdm.editor.model.refs import (
    REF_PROPERTY_SPECS,
    CurrentRefStatus,
    RefPropertySpec,
    ReferenceCandidate,
    classify_current_refs,
    generate_auto_id,
    list_reference_candidates,
    prune_incoming_refs,
    restore_ref_snapshot,
    rewrite_incoming_refs,
)


def _sg_xml(extra_body: str = '', *, root_children: str = '') -> str:
    """Build a minimal valid GTK 4 ``.ui`` XML document with a ``GtkSizeGroup``."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<interface>\n'
        '  <requires lib="gtk" version="4.0"/>\n'
        '  <requires lib="gtkdm" version="1.0"/>\n'
        f'{extra_body}'
        '  <object class="GtkWindow" id="win1">\n'
        '    <child>\n'
        '      <object class="GtkBox" id="box1">\n'
        f'{root_children}'
        '      </object>\n'
        '    </child>\n'
        '  </object>\n'
        '</interface>\n'
    )


class TestSizeGroupModelAndXml(unittest.TestCase):
    """Verify ``REF_HOVER_CSS_CLASS``, ``Item.size_group_widgets``, XML I/O, and safe canvas export."""

    def test_ref_hover_css_class_in_editor_css_classes(self) -> None:
        """``REF_HOVER_CSS_CLASS`` equals ``'design-ref-hover'`` and belongs to ``EDITOR_CSS_CLASSES``."""
        self.assertEqual(REF_HOVER_CSS_CLASS, 'design-ref-hover')
        self.assertIn(REF_HOVER_CSS_CLASS, EDITOR_CSS_CLASSES)

    def test_set_size_group_widgets_normalizes_and_omits_empty_xml(self) -> None:
        """``set_size_group_widgets`` strips, drops empties, dedups in order, and omits empty ``<widgets>``."""
        doc = Document.new_empty(child_class='GtkBox')
        sg = Item(uuid='__sg1', object_class='GtkSizeGroup', id='sg1', properties={'mode': 'horizontal'})
        doc.insert_top_level(sg)

        result = doc.set_size_group_widgets(sg.uuid, ['  lbl1 ', '', 'lbl2', 'lbl1', '  ', 'lbl3'])
        self.assertEqual(result, ['lbl1', 'lbl2', 'lbl3'])
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'lbl2', 'lbl3'])

        # Clearing omits <widgets/> from canonical XML
        cleared = doc.set_size_group_widgets(sg.uuid, ['   ', ''])
        self.assertEqual(cleared, [])
        self.assertEqual(sg.size_group_widgets, [])
        xml_el = ElementTree.fromstring(doc.to_xml_string())
        sg_el = xml_el.find("./object[@id='sg1']")
        self.assertIsNotNone(sg_el)
        assert sg_el is not None
        self.assertIsNone(sg_el.find('./widgets'))

    def test_parse_merges_multiple_widgets_blocks_strips_ignores_empty_dedups(self) -> None:
        """``_parse_object_element`` merges multiple ``<widgets>`` blocks and normalizes entries."""
        xml = _sg_xml(
            '  <object class="GtkSizeGroup" id="sg1">\n'
            '    <property name="mode">horizontal</property>\n'
            '    <widgets>\n'
            '      <widget name="  lbl1  "/>\n'
            '      <widget/>\n'
            '      <widget name="   "/>\n'
            '      <widget name="lbl2"/>\n'
            '    </widgets>\n'
            '    <widgets>\n'
            '      <widget name="lbl1"/>\n'
            '      <widget name="lbl3"/>\n'
            '    </widgets>\n'
            '  </object>\n',
            root_children=(
                '        <child><object class="GtkLabel" id="lbl1"/></child>\n'
                '        <child><object class="GtkLabel" id="lbl2"/></child>\n'
                '        <child><object class="GtkLabel" id="lbl3"/></child>\n'
            ),
        )
        doc = Document.from_xml_string(xml)
        sg = doc.get_item_by_id('sg1')
        self.assertIsNotNone(sg)
        assert sg is not None
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'lbl2', 'lbl3'])

        # Canonical XML emits single <widgets> block immediately after <property>
        out_el = ElementTree.fromstring(doc.to_xml_string())
        sg_el = out_el.find("./object[@id='sg1']")
        assert sg_el is not None
        tags = [child.tag for child in sg_el]
        self.assertEqual(tags, ['property', 'widgets'])
        widgets_el = sg_el.find('./widgets')
        assert widgets_el is not None
        names = [w.get('name') for w in widgets_el.findall('./widget')]
        self.assertEqual(names, ['lbl1', 'lbl2', 'lbl3'])

    def test_validate_for_save_allows_dangling_refs(self) -> None:
        """``validate_for_save()`` stays non-blocking when single-ID or ``<widgets>`` refs dangle."""
        xml = _sg_xml(
            '  <object class="GtkSizeGroup" id="sg1">\n'
            '    <widgets><widget name="ghost"/></widgets>\n'
            '  </object>\n',
            root_children=(
                '        <child><object class="GtkLabel" id="lbl1">'
                '<property name="mnemonic-widget">missing_entry</property>'
                '</object></child>\n'
            ),
        )
        doc = Document.from_xml_string(xml)
        doc.validate_for_save()
        self.assertIn('ghost', doc.to_xml_string())
        self.assertIn('missing_entry', doc.to_xml_string())

    def test_to_canvas_xml_strips_dangling_self_nonwidget_without_mutating_document(self) -> None:
        """``to_canvas_xml`` remaps valid refs and strips dangling/self/non-widget entries safely."""
        xml = _sg_xml(
            '  <object class="GtkAdjustment" id="adj1"/>\n'
            '  <object class="GtkSizeGroup" id="sg1">\n'
            '    <property name="mode">horizontal</property>\n'
            '    <widgets>\n'
            '      <widget name="lbl1"/>\n'
            '      <widget name="missing"/>\n'
            '      <widget name="sg1"/>\n'
            '      <widget name="adj1"/>\n'
            '      <widget name="lbl2"/>\n'
            '    </widgets>\n'
            '  </object>\n',
            root_children=(
                '        <child><object class="GtkLabel" id="lbl1">'
                '<property name="mnemonic-widget">missing_entry</property>'
                '</object></child>\n'
                '        <child><object class="GtkLabel" id="lbl2">'
                '<property name="mnemonic-widget">lbl2</property>'
                '</object></child>\n'
                '        <child><object class="GtkEntry" id="ent1">'
                '<property name="buffer">missing_buf</property>'
                '</object></child>\n'
                '        <child><object class="GtkLabel" id="lbl3">'
                '<property name="mnemonic-widget">ent1</property>'
                '</object></child>\n'
                '        <child><object class="GtkScale" id="scale1">'
                '<property name="adjustment">adj1</property>'
                '</object></child>\n'
            ),
        )
        doc = Document.from_xml_string(xml)
        sg = doc.get_item_by_id('sg1')
        lbl1 = doc.get_item_by_id('lbl1')
        lbl2 = doc.get_item_by_id('lbl2')
        lbl3 = doc.get_item_by_id('lbl3')
        ent1 = doc.get_item_by_id('ent1')
        scale1 = doc.get_item_by_id('scale1')
        assert sg and lbl1 and lbl2 and lbl3 and ent1 and scale1

        canvas_xml = doc.to_canvas_xml(
            'MimicGtkWindow',
            is_widget=lambda cls: cls in {'GtkLabel', 'GtkEntry', 'GtkScale', 'GtkBox', 'GtkWindow'},
        )
        root_el = ElementTree.fromstring(canvas_xml)

        # sg1 keeps only lbl1 and lbl2 mapped to UUIDs
        sg_el = root_el.find("./object[@id='sg1']")
        assert sg_el is not None
        w_names = [w.get('name') for w in sg_el.findall('./widgets/widget')]
        self.assertEqual(w_names, [lbl1.uuid, lbl2.uuid])

        # Dangling and self single-ID refs omitted on canvas export
        lbl1_el = root_el.find(f".//object[@id='{lbl1.uuid}']")
        lbl2_el = root_el.find(f".//object[@id='{lbl2.uuid}']")
        ent1_el = root_el.find(f".//object[@id='{ent1.uuid}']")
        lbl3_el = root_el.find(f".//object[@id='{lbl3.uuid}']")
        scale1_el = root_el.find(f".//object[@id='{scale1.uuid}']")
        assert lbl1_el is not None and lbl2_el is not None and ent1_el is not None
        assert lbl3_el is not None and scale1_el is not None
        self.assertIsNone(lbl1_el.find("./property[@name='mnemonic-widget']"))
        self.assertIsNone(lbl2_el.find("./property[@name='mnemonic-widget']"))
        self.assertIsNone(ent1_el.find("./property[@name='buffer']"))
        # Valid descendant -> descendant remaps to UUID
        self.assertEqual(lbl3_el.findtext("./property[@name='mnemonic-widget']"), ent1.uuid)
        # Valid descendant -> sibling keeps sibling id
        self.assertEqual(scale1_el.findtext("./property[@name='adjustment']"), 'adj1')

        # Document and canonical XML are unmutated
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'missing', 'sg1', 'adj1', 'lbl2'])
        self.assertEqual(lbl1.properties['mnemonic-widget'], 'missing_entry')
        self.assertEqual(lbl2.properties['mnemonic-widget'], 'lbl2')
        self.assertEqual(ent1.properties['buffer'], 'missing_buf')

        # If all <widgets> entries are filtered out, <widgets> element is omitted
        doc.set_size_group_widgets(sg.uuid, ['missing', 'adj1', 'sg1'])
        canvas_xml2 = doc.to_canvas_xml(
            'MimicGtkWindow',
            is_widget=lambda cls: cls in {'GtkLabel', 'GtkEntry', 'GtkScale', 'GtkBox', 'GtkWindow'},
        )
        sg_el2 = ElementTree.fromstring(canvas_xml2).find("./object[@id='sg1']")
        assert sg_el2 is not None
        self.assertIsNone(sg_el2.find('./widgets'))

    def test_to_canvas_xml_maps_sibling_descendant_ids(self) -> None:
        """``valid_canvas_ids`` covers non-root sibling subtrees including sibling descendants."""
        xml = _sg_xml(
            '  <object class="DisplayMenu" id="menu1">\n'
            '    <child><object class="GtkLabel" id="menu_lbl"/></child>\n'
            '  </object>\n'
            '  <object class="GtkSizeGroup" id="sg1">\n'
            '    <widgets><widget name="menu_lbl"/></widgets>\n'
            '  </object>\n',
        )
        doc = Document.from_xml_string(xml)
        canvas_xml = doc.to_canvas_xml('MimicGtkWindow', is_widget=lambda cls: cls == 'GtkLabel')
        sg_el = ElementTree.fromstring(canvas_xml).find("./object[@id='sg1']")
        assert sg_el is not None
        self.assertEqual([w.get('name') for w in sg_el.findall('./widgets/widget')], ['menu_lbl'])

    def test_to_canvas_xml_omits_dangling_ref_when_primary_root_has_no_ids(self) -> None:
        """Dangling single-ID ref on a sibling is stripped even if primary root subtree has zero IDs."""
        doc = Document.new_empty(child_class='GtkBox')
        doc.root.children[0].id = ''
        lbl = Item(
            uuid='__sib_lbl',
            object_class='GtkLabel',
            id='sib_lbl',
            properties={'mnemonic-widget': 'nonexistent'},
        )
        doc.insert_top_level(lbl)
        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        lbl_el = ElementTree.fromstring(canvas_xml).find("./object[@id='sib_lbl']")
        assert lbl_el is not None
        self.assertIsNone(lbl_el.find("./property[@name='mnemonic-widget']"))

    def test_set_id_rejects_whitespace_and_comma(self) -> None:
        """``Document.set_id`` rejects non-empty IDs containing whitespace or commas."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        for bad_id in ('has space', ' leading', 'trailing ', 'has\ttab', 'has\nnewline', 'a,b', ','):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(ValueError):
                    doc.set_id(layout.uuid, bad_id)
        doc.set_id(layout.uuid, '')
        self.assertEqual(layout.id, '')
        doc.set_id(layout.uuid, 'valid_id-1')
        self.assertEqual(layout.id, 'valid_id-1')


class TestCloneAndRemapWidgetLists(unittest.TestCase):
    """Verify ``clone_subtree`` and ``resolve_ids_and_remap`` for ``<widgets>`` and multi-ID refs."""

    def test_clone_subtree_deep_copies_size_group_widgets(self) -> None:
        """``clone_subtree`` copies ``size_group_widgets`` so mutating clone never affects source."""
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['lbl1', 'lbl2'])
        cloned = clone_subtree(sg)
        self.assertEqual(cloned.size_group_widgets, ['lbl1', 'lbl2'])
        self.assertIsNot(cloned.size_group_widgets, sg.size_group_widgets)
        cloned.size_group_widgets.append('lbl3')
        self.assertEqual(sg.size_group_widgets, ['lbl1', 'lbl2'])

    def test_resolve_ids_and_remap_same_doc_and_cross_doc(self) -> None:
        """Remaps internal hits (deduped), keeps valid externals, and prunes dangling when requested."""
        # Build a container holding sg1 -> [lbl1, ext_lbl, ghost], lbl1, and hs1 -> "lbl1, ext_lbl, ghost, lbl1"
        box = Item(uuid='__box', object_class='GtkBox', id='box1')
        lbl1 = Item(uuid='__l1', object_class='GtkLabel', id='lbl1', parent=box)
        sg = Item(
            uuid='__sg',
            object_class='GtkSizeGroup',
            id='sg1',
            parent=box,
            size_group_widgets=['lbl1', 'ext_lbl', 'ghost', 'lbl1'],
        )
        hs = Item(
            uuid='__hs',
            object_class='HideSwitch',
            id='hs1',
            parent=box,
            properties={'widgets': 'lbl1, ext_lbl, ghost, lbl1'},
            property_attrs={'widgets': {'translatable': 'yes'}},
        )
        box.children = [lbl1, sg, hs]

        # Same-document paste: clear_dangling_external=False keeps valid external and dangling
        same_doc_clone = clone_subtree(box)
        rename_map = resolve_ids_and_remap(
            same_doc_clone,
            existing_ids={'box1', 'lbl1', 'sg1', 'hs1', 'ext_lbl'},
            clear_dangling_external=False,
        )
        self.assertEqual(rename_map['lbl1'], 'lbl1_1')
        cloned_sg = same_doc_clone.children[1]
        cloned_hs = same_doc_clone.children[2]
        self.assertEqual(cloned_sg.size_group_widgets, ['lbl1_1', 'ext_lbl', 'ghost'])
        self.assertEqual(cloned_hs.properties['widgets'], 'lbl1_1, ext_lbl, ghost')

        # Cross-document paste: clear_dangling_external=True prunes dangling from both
        cross_clone = clone_subtree(box)
        resolve_ids_and_remap(
            cross_clone,
            existing_ids={'box1', 'lbl1', 'ext_lbl'},
            clear_dangling_external=True,
        )
        cross_sg = cross_clone.children[1]
        cross_hs = cross_clone.children[2]
        self.assertEqual(cross_sg.size_group_widgets, ['lbl1_1', 'ext_lbl'])
        self.assertEqual(cross_hs.properties['widgets'], 'lbl1_1, ext_lbl')

        # Pruning all entries empties HideSwitch.widgets and pops property + property_attrs
        only_dangling = Item(
            uuid='__hs2',
            object_class='HideSwitch',
            id='hs2',
            properties={'widgets': 'ghost1, ghost2'},
            property_attrs={'widgets': {'translatable': 'yes'}},
        )
        resolve_ids_and_remap(only_dangling, existing_ids={'other'}, clear_dangling_external=True)
        self.assertNotIn('widgets', only_dangling.properties)
        self.assertNotIn('widgets', only_dangling.property_attrs)

    def test_duplicating_member_widget_leaves_size_group_untouched(self) -> None:
        """``prepare_duplicate`` on a ``GtkSizeGroup`` member does not auto-add the clone."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['lbl1'])
        doc.insert_top_level(sg)

        cloned, parent_uuid, idx = doc.prepare_duplicate(lbl.uuid)
        assert parent_uuid is not None
        doc.insert_existing_child(parent_uuid, cloned, index=idx)
        self.assertEqual(cloned.id, 'lbl1_1')
        self.assertEqual(sg.size_group_widgets, ['lbl1'])


_HIERARCHY: dict[str, set[str]] = {
    'GtkWidget': {'GtkWidget', 'GtkLabel', 'GtkEntry', 'GtkButton', 'GtkBox', 'GtkFrame',
                  'GtkStack', 'GtkCheckButton', 'GtkToggleButton', 'GtkPopover', 'GtkPopoverMenu',
                  'DisplayMenu', 'DisplayMenuItem', 'DisplayFrame', 'MenuButton', 'HideSwitch',
                  'GtkWindow', 'AdwWindow', 'Layout', 'GtkNotebook', 'GtkNotebookPage', 'GtkScale',
                  'GtkTextView', 'GtkScrolledWindow'},
    'GtkPopover': {'GtkPopover', 'GtkPopoverMenu', 'DisplayMenu'},
    'DisplayMenu': {'DisplayMenu'},
    'DisplayFrame': {'DisplayFrame'},
    'GtkAdjustment': {'GtkAdjustment'},
    'GtkTextBuffer': {'GtkTextBuffer'},
    'GtkEntryBuffer': {'GtkEntryBuffer'},
    'GtkCheckButton': {'GtkCheckButton'},
    'GtkToggleButton': {'GtkToggleButton'},
    'GtkStack': {'GtkStack'},
}


def _fake_is_compatible(candidate_class: str, target_type: str) -> bool:
    """Minimal GType hierarchy predicate for headless pure-Python candidate tests."""
    return candidate_class in _HIERARCHY.get(target_type, {target_type})


class TestAutoIdGeneration(unittest.TestCase):
    """Verify Blueprint-valid ``snake_case_{n}`` auto-ID generation."""

    def test_prefix_strip_acronyms_and_collisions(self) -> None:
        """Strips ``Gtk``/``Adw`` prefixes, handles acronyms, and skips occupied IDs."""
        self.assertEqual(generate_auto_id('GtkSizeGroup', set()), 'size_group_1')
        self.assertEqual(generate_auto_id('AdwBin', set()), 'bin_1')
        self.assertEqual(generate_auto_id('DisplayFrame', set()), 'display_frame_1')
        self.assertEqual(generate_auto_id('OnOffButton', set()), 'on_off_button_1')
        self.assertEqual(generate_auto_id('PVEntry', set()), 'pv_entry_1')
        self.assertEqual(
            generate_auto_id('GtkSizeGroup', {'size_group_1', 'size_group_3'}),
            'size_group_2',
        )
        self.assertEqual(
            generate_auto_id('GtkSizeGroup', {'size_group_1', 'size_group_2'}),
            'size_group_3',
        )


class TestReferenceRegistryAndCandidates(unittest.TestCase):
    """Verify ``REF_PROPERTY_SPECS``, ``list_reference_candidates``, and ``classify_current_refs``."""

    def test_ref_property_specs_cover_all_single_and_multi_refs(self) -> None:
        """Registry supplies ``RefPropertySpec`` for every single/multi reference property."""
        self.assertIsInstance(REF_PROPERTY_SPECS['widgets'], RefPropertySpec)
        self.assertTrue(REF_PROPERTY_SPECS['widgets'].is_multi)
        self.assertEqual(REF_PROPERTY_SPECS['widgets'].target_type, 'GtkWidget')
        self.assertEqual(REF_PROPERTY_SPECS[('GtkSizeGroup', 'widgets')].target_type, 'GtkWidget')
        self.assertEqual(REF_PROPERTY_SPECS[('HideSwitch', 'widgets')].target_type, 'GtkWidget')
        for single_prop in ('menu', 'frame', 'mnemonic-widget', 'adjustment', 'hadjustment',
                            'vadjustment', 'group', 'popover', 'buffer', 'stack'):
            self.assertIn(single_prop, REF_PROPERTY_SPECS)
            self.assertFalse(REF_PROPERTY_SPECS[single_prop].is_multi)

    def test_is_compatible_is_required_keyword_only(self) -> None:
        """Calling ``list_reference_candidates`` without keyword ``is_compatible`` raises ``TypeError``."""
        doc = Document.new_empty()
        with self.assertRaises(TypeError):
            list_reference_candidates(doc, doc.root.uuid, 'mnemonic-widget')  # type: ignore[call-arg]

    def test_exclusions_ordering_depth_and_hint(self) -> None:
        """Enforces self, placeholder, window, protected root, top-level popover, ancestor, and auxiliary rules."""
        doc = Document.new_empty(root_class='Layout', child_class='GtkBox')
        root = doc.root
        root.id = 'root_layout'
        box = root.children[0]
        box.id = 'box1'
        lbl = doc.add_child(
            box.uuid,
            'GtkLabel',
            obj_id='lbl_hint',
            properties={'label': '  Hello   world   from   a very very long label text  '},
        )
        hs = doc.add_child(box.uuid, 'HideSwitch', obj_id='hs1')
        ph = doc.add_child(box.uuid, 'DesignPlaceholder', obj_id='ph1')
        frame = doc.add_child(box.uuid, 'GtkFrame', obj_id='frame1')
        aux_lbl = doc.add_child(
            frame.uuid,
            'GtkLabel',
            obj_id='frame_label',
            child_name='label-widget',
            is_property_child=True,
            properties={'label': 'Section'},
        )
        win_like = doc.add_child(box.uuid, 'AdwWindow', obj_id='adw_win')
        menu = Item(uuid='__menu', object_class='DisplayMenu', id='menu1')
        menu_item = Item(
            uuid='__mi',
            object_class='DisplayMenuItem',
            id='mi1',
            parent=menu,
            properties={'label': 'Open'},
        )
        menu.children.append(menu_item)
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1')
        doc.insert_top_level(menu, index=len(doc.objects))
        doc.insert_top_level(sg, index=len(doc.objects))
        self.assertIs(doc.root, root)

        # HideSwitch.widgets: excludes self, placeholder, AdwWindow, protected non-window root,
        # top-level popover (menu1), ancestors (root_layout, box1); keeps popover descendants (mi1)
        # and auxiliary slots (frame_label)
        hs_cands = list_reference_candidates(doc, hs.uuid, 'widgets', is_compatible=_fake_is_compatible)
        hs_ids = [c.xml_id for c in hs_cands]
        self.assertNotIn('hs1', hs_ids)
        self.assertNotIn('ph1', hs_ids)
        self.assertNotIn('adw_win', hs_ids)
        self.assertNotIn('root_layout', hs_ids)
        self.assertNotIn('box1', hs_ids)
        self.assertNotIn('menu1', hs_ids)
        self.assertIn('mi1', hs_ids)
        self.assertIn('frame_label', hs_ids)
        self.assertIn('lbl_hint', hs_ids)
        self.assertIn('frame1', hs_ids)

        # Tree pre-order: root descendants precede menu_item (menu follows root in doc.objects)
        self.assertLess(hs_ids.index('lbl_hint'), hs_ids.index('mi1'))
        # Depth and 32-char hint truncation with whitespace collapsed
        lbl_cand = next(c for c in hs_cands if c.xml_id == 'lbl_hint')
        self.assertIsInstance(lbl_cand, ReferenceCandidate)
        self.assertEqual(lbl_cand.depth, 2)
        self.assertLessEqual(len(lbl_cand.hint), 32)
        self.assertTrue(lbl_cand.hint.startswith('Hello world from a very'))
        self.assertEqual(next(c for c in hs_cands if c.xml_id == 'mi1').depth, 1)
        self.assertEqual(next(c for c in hs_cands if c.xml_id == 'frame_label').depth, 3)

        # GtkSizeGroup.widgets: excludes protected non-window root and top-level popovers,
        # keeps box1 (not an ancestor of sg1)
        sg_cands = list_reference_candidates(doc, sg.uuid, 'widgets', is_compatible=_fake_is_compatible)
        sg_ids = [c.xml_id for c in sg_cands]
        self.assertNotIn('root_layout', sg_ids)
        self.assertNotIn('menu1', sg_ids)
        self.assertNotIn('sg1', sg_ids)
        self.assertIn('box1', sg_ids)
        self.assertIn('mi1', sg_ids)
        self.assertIn('frame_label', sg_ids)

        # Keep unused vars referenced cleanly
        self.assertIsNotNone(lbl)
        self.assertIsNotNone(ph)
        self.assertIsNotNone(aux_lbl)
        self.assertIsNotNone(win_like)

    def test_single_owner_menu_and_popover_allows_top_level_popovers(self) -> None:
        """Single-owner ``menu``/``popover`` excludes popovers owned by others, keeping source's own."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        m1 = Item(uuid='__m1', object_class='DisplayMenu', id='m1')
        m2 = Item(uuid='__m2', object_class='DisplayMenu', id='m2')
        m3 = Item(uuid='__m3', object_class='GtkPopover', id='m3')
        doc.insert_top_level(m1)
        doc.insert_top_level(m2)
        doc.insert_top_level(m3)
        btn1 = doc.add_child(box.uuid, 'MenuButton', obj_id='btn1', properties={'menu': 'm1'})
        btn2 = doc.add_child(box.uuid, 'MenuButton', obj_id='btn2', properties={'menu': 'm2'})

        cands1 = list_reference_candidates(
            doc, btn1.uuid, 'menu', is_compatible=_fake_is_compatible, target_type='GtkPopover'
        )
        self.assertEqual([c.xml_id for c in cands1], ['m1', 'm3'])

        cands2 = list_reference_candidates(
            doc, btn2.uuid, 'popover', is_compatible=_fake_is_compatible, target_type='GtkPopover'
        )
        self.assertEqual([c.xml_id for c in cands2], ['m2', 'm3'])

    def test_group_transitive_cycle_exclusion_and_polymorphic_targets(self) -> None:
        """Transitive ``group`` cycles are excluded; explicit ``target_type`` handles polymorphic refs."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        a = doc.add_child(box.uuid, 'GtkCheckButton', obj_id='cb_a')
        b = doc.add_child(box.uuid, 'GtkCheckButton', obj_id='cb_b', properties={'group': 'cb_a'})
        c = doc.add_child(box.uuid, 'GtkCheckButton', obj_id='cb_c', properties={'group': 'cb_b'})
        d = doc.add_child(box.uuid, 'GtkCheckButton', obj_id='cb_d')
        tb = doc.add_child(box.uuid, 'GtkToggleButton', obj_id='tb_1')

        # Picking group for cb_a must exclude cb_a (self), cb_b (points to a), cb_c (points to b->a)
        a_cands = list_reference_candidates(
            doc, a.uuid, 'group', is_compatible=_fake_is_compatible, target_type='GtkCheckButton'
        )
        self.assertEqual([item.xml_id for item in a_cands], ['cb_d'])

        # Polymorphic buffer: GtkTextBuffer vs GtkEntryBuffer
        tbuf = Item(uuid='__tbuf', object_class='GtkTextBuffer', id='tbuf1')
        ebuf = Item(uuid='__ebuf', object_class='GtkEntryBuffer', id='ebuf1')
        doc.insert_top_level(tbuf)
        doc.insert_top_level(ebuf)
        tv = doc.add_child(box.uuid, 'GtkTextView', obj_id='tv1')
        ent = doc.add_child(box.uuid, 'GtkEntry', obj_id='ent1')
        self.assertEqual(
            [x.xml_id for x in list_reference_candidates(
                doc, tv.uuid, 'buffer', is_compatible=_fake_is_compatible, target_type='GtkTextBuffer'
            )],
            ['tbuf1'],
        )
        self.assertEqual(
            [x.xml_id for x in list_reference_candidates(
                doc, ent.uuid, 'buffer', is_compatible=_fake_is_compatible, target_type='GtkEntryBuffer'
            )],
            ['ebuf1'],
        )
        self.assertIsNotNone(b)
        self.assertIsNotNone(c)
        self.assertIsNotNone(d)
        self.assertIsNotNone(tb)

    def test_classify_current_refs_valid_dangling_and_incompatible(self) -> None:
        """``classify_current_refs`` classifies valid, dangling, and incompatible IDs for single/multi refs."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        lbl = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')
        adj = Item(uuid='__adj', object_class='GtkAdjustment', id='adj1')
        sg = Item(
            uuid='__sg',
            object_class='GtkSizeGroup',
            id='sg1',
            size_group_widgets=['lbl1', 'ghost', 'adj1', 'sg1'],
        )
        doc.insert_top_level(adj)
        doc.insert_top_level(sg)

        statuses = classify_current_refs(doc, sg.uuid, 'widgets', is_compatible=_fake_is_compatible)
        self.assertEqual(
            statuses,
            [
                CurrentRefStatus(xml_id='lbl1', status='valid', target_uuid=lbl.uuid, target_class='GtkLabel'),
                CurrentRefStatus(xml_id='ghost', status='dangling', target_uuid=None, target_class=None),
                CurrentRefStatus(xml_id='adj1', status='incompatible', target_uuid=adj.uuid, target_class='GtkAdjustment'),
                CurrentRefStatus(xml_id='sg1', status='incompatible', target_uuid=sg.uuid, target_class='GtkSizeGroup'),
            ],
        )

        # Single ref with underscore key spelling
        lbl2 = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl2', properties={'mnemonic_widget': 'ghost_entry'})
        single_status = classify_current_refs(
            doc, lbl2.uuid, 'mnemonic-widget', is_compatible=_fake_is_compatible, target_type='GtkWidget'
        )
        self.assertEqual(single_status, [CurrentRefStatus(xml_id='ghost_entry', status='dangling')])


class TestAtomicReferenceCommands(unittest.TestCase):
    """Verify ``SetReferenceCommand`` and ``SetMultiReferenceCommand`` auto-ID, undo/redo, and ordering."""

    def test_set_reference_command_auto_id_undo_redo_and_noop(self) -> None:
        """Assigns auto-ID atomically, restores property_attrs on undo, reuses ID on redo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        ent = doc.add_child(box.uuid, 'GtkEntry')  # unnamed
        old_ent = doc.add_child(box.uuid, 'GtkEntry', obj_id='old_entry')
        lbl = doc.add_child(
            box.uuid,
            'GtkLabel',
            properties={'mnemonic-widget': 'old_entry'},
        )
        lbl.property_attrs['mnemonic-widget'] = {'translatable': 'yes'}
        stack = CommandStack()

        # No-op check when target already matches with existing ID
        noop_cmd = SetReferenceCommand(doc, lbl.uuid, 'mnemonic-widget', old_ent.uuid)
        self.assertTrue(noop_cmd.is_noop)

        cmd = SetReferenceCommand(doc, lbl.uuid, 'mnemonic-widget', ent.uuid)
        self.assertFalse(cmd.is_noop)
        self.assertEqual(cmd.undo_select_uuid, lbl.uuid)
        self.assertEqual(cmd.redo_select_uuid, lbl.uuid)

        stack.push(cmd)
        self.assertEqual(ent.id, 'entry_1')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'entry_1')
        self.assertTrue(cmd.auto_assigned_any)

        # Undo resets auto-assigned ID and restores old value + property_attrs
        stack.undo()
        self.assertEqual(ent.id, '')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'old_entry')
        self.assertEqual(lbl.property_attrs['mnemonic-widget'], {'translatable': 'yes'})

        # Redo deterministically reuses entry_1
        doc.add_child(box.uuid, 'GtkEntry', obj_id='entry_2')
        stack.redo()
        self.assertEqual(ent.id, 'entry_1')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'entry_1')

        # Clear reference via target_uuid=None
        clear_cmd = SetReferenceCommand(doc, lbl.uuid, 'mnemonic-widget', None)
        stack.push(clear_cmd)
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertNotIn('mnemonic-widget', lbl.property_attrs)
        self.assertTrue(SetReferenceCommand(doc, lbl.uuid, 'mnemonic-widget', None).is_noop)
        stack.undo()
        self.assertEqual(lbl.properties['mnemonic-widget'], 'entry_1')

    def test_set_multi_reference_command_size_group_and_hide_switch(self) -> None:
        """Handles preserve-kept + append-tree-order, auto-ID, empty pop, lossless undo, and redo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        w_a = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl_a')
        w_b = doc.add_child(box.uuid, 'GtkLabel')  # unnamed -> label_1
        w_c = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl_c')
        sg = Item(
            uuid='__sg',
            object_class='GtkSizeGroup',
            id='sg1',
            size_group_widgets=['ghost', 'lbl_c', 'lbl_a'],
        )
        hs = Item(
            uuid='__hs',
            object_class='HideSwitch',
            id='hs1',
            parent=box,
            properties={'widgets': 'lbl_c, lbl_a'},
            property_attrs={'widgets': {'translatable': 'yes'}},
        )
        box.children.append(hs)
        doc.registry[hs.uuid] = hs
        doc.insert_top_level(sg)

        # Keep ghost and lbl_c (preserving order), drop lbl_a, add unnamed w_b -> ['ghost', 'lbl_c', 'label_1']
        cmd_sg = SetMultiReferenceCommand(
            doc,
            sg.uuid,
            'widgets',
            [w_c.uuid, w_b.uuid],
            preserved_dangling_ids=['ghost'],
        )
        self.assertFalse(cmd_sg.is_noop)
        self.assertEqual(cmd_sg.undo_select_uuid, sg.uuid)
        self.assertEqual(cmd_sg.redo_select_uuid, sg.uuid)
        stack = CommandStack()
        stack.push(cmd_sg)
        self.assertEqual(w_b.id, 'label_1')
        self.assertEqual(sg.size_group_widgets, ['ghost', 'lbl_c', 'label_1'])
        self.assertTrue(cmd_sg.auto_assigned_any)

        stack.undo()
        self.assertEqual(w_b.id, '')
        self.assertEqual(sg.size_group_widgets, ['ghost', 'lbl_c', 'lbl_a'])

        stack.redo()
        self.assertEqual(w_b.id, 'label_1')
        self.assertEqual(sg.size_group_widgets, ['ghost', 'lbl_c', 'label_1'])

        # No-op check for unchanged multi-ref
        noop_sg = SetMultiReferenceCommand(
            doc,
            sg.uuid,
            'widgets',
            [w_c.uuid, w_b.uuid],
            preserved_dangling_ids=['ghost'],
        )
        self.assertTrue(noop_sg.is_noop)

        # HideSwitch.widgets: preserve kept [lbl_c, lbl_a], append newly added w_b (already label_1)
        # Wait: pass w_a and w_c reversed + w_b; kept order must remain lbl_c, lbl_a, then label_1
        cmd_hs = SetMultiReferenceCommand(doc, hs.uuid, 'widgets', [w_a.uuid, w_b.uuid, w_c.uuid])
        stack.push(cmd_hs)
        self.assertEqual(hs.properties['widgets'], 'lbl_c, lbl_a, label_1')

        # Emptying HideSwitch.widgets pops property and property_attrs; undo restores both
        empty_hs = SetMultiReferenceCommand(doc, hs.uuid, 'widgets', [])
        stack.push(empty_hs)
        self.assertNotIn('widgets', hs.properties)
        self.assertNotIn('widgets', hs.property_attrs)
        stack.undo()
        self.assertEqual(hs.properties['widgets'], 'lbl_c, lbl_a, label_1')
        stack.undo()
        self.assertEqual(hs.properties['widgets'], 'lbl_c, lbl_a')
        self.assertEqual(hs.property_attrs['widgets'], {'translatable': 'yes'})

    def test_set_multi_reference_appends_new_items_in_tree_preorder(self) -> None:
        """Newly checked items are appended in document tree pre-order regardless of input order."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        first = doc.add_child(box.uuid, 'GtkLabel', obj_id='first')
        second = doc.add_child(box.uuid, 'GtkLabel', obj_id='second')
        third = doc.add_child(box.uuid, 'GtkLabel', obj_id='third')
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['third'])
        doc.insert_top_level(sg)

        cmd = SetMultiReferenceCommand(doc, sg.uuid, 'widgets', [second.uuid, third.uuid, first.uuid])
        cmd.execute()
        self.assertEqual(sg.size_group_widgets, ['third', 'first', 'second'])


class TestIncomingReferenceIntegrity(unittest.TestCase):
    """Verify atomic rewrite/prune/restore across rename, clear, delete, unwrap, and remove-page."""

    def test_set_id_command_rewrite_clear_underscore_signal_and_resolve_dangling(self) -> None:
        """``SetIdCommand`` rewrites/prunes refs, preserves underscore keys, updates signals, sets ``refs_affected``."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        target = doc.add_child(box.uuid, 'GtkEntry', obj_id='ent_old')
        lbl = doc.add_child(
            box.uuid,
            'GtkLabel',
            properties={'mnemonic_widget': 'ent_old'},
        )
        lbl.signals.append({'name': 'activate', 'handler': 'on_act', 'object': 'ent_old'})
        hs = doc.add_child(box.uuid, 'HideSwitch', properties={'widgets': 'ent_old, other'})
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['ent_old', 'other'])
        doc.insert_top_level(sg)

        stack = CommandStack()
        rename_cmd = SetIdCommand(doc, target.uuid, 'ent_new')
        self.assertEqual(rename_cmd.undo_select_uuid, target.uuid)
        self.assertEqual(rename_cmd.redo_select_uuid, target.uuid)
        stack.push(rename_cmd)

        self.assertTrue(rename_cmd.refs_affected)
        self.assertEqual(lbl.properties['mnemonic_widget'], 'ent_new')
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertEqual(lbl.signals[0]['object'], 'ent_new')
        self.assertEqual(hs.properties['widgets'], 'ent_new, other')
        self.assertEqual(sg.size_group_widgets, ['ent_new', 'other'])

        stack.undo()
        self.assertEqual(lbl.properties['mnemonic_widget'], 'ent_old')
        self.assertEqual(lbl.signals[0]['object'], 'ent_old')
        self.assertEqual(hs.properties['widgets'], 'ent_old, other')
        self.assertEqual(sg.size_group_widgets, ['ent_old', 'other'])

        stack.redo()
        self.assertEqual(lbl.properties['mnemonic_widget'], 'ent_new')

        # Clear ID prunes incoming refs and pops only signal 'object' attr
        clear_cmd = SetIdCommand(doc, target.uuid, '')
        stack.push(clear_cmd)
        self.assertTrue(clear_cmd.refs_affected)
        self.assertNotIn('mnemonic_widget', lbl.properties)
        self.assertEqual(lbl.signals[0], {'name': 'activate', 'handler': 'on_act'})
        self.assertEqual(hs.properties['widgets'], 'other')
        self.assertEqual(sg.size_group_widgets, ['other'])

        stack.undo()
        self.assertEqual(target.id, 'ent_new')
        self.assertEqual(lbl.properties['mnemonic_widget'], 'ent_new')
        self.assertEqual(lbl.signals[0]['object'], 'ent_new')
        self.assertEqual(hs.properties['widgets'], 'ent_new, other')
        self.assertEqual(sg.size_group_widgets, ['ent_new', 'other'])

        # Naming a previously unnamed item resolves a dangling ref -> refs_affected=True, no rewrite
        unnamed = doc.add_child(box.uuid, 'GtkLabel')
        lbl_dangling = doc.add_child(box.uuid, 'GtkLabel', properties={'mnemonic-widget': 'future_id'})
        name_cmd = SetIdCommand(doc, unnamed.uuid, 'future_id')
        stack.push(name_cmd)
        self.assertTrue(name_cmd.refs_affected)
        self.assertEqual(lbl_dangling.properties['mnemonic-widget'], 'future_id')
        # Naming with an unreferenced ID leaves refs_affected=False
        unnamed2 = doc.add_child(box.uuid, 'GtkLabel')
        name_cmd2 = SetIdCommand(doc, unnamed2.uuid, 'unused_id')
        stack.push(name_cmd2)
        self.assertFalse(name_cmd2.refs_affected)

    def test_set_id_command_rename_unreferenced_onto_dangling_target(self) -> None:
        """Renaming an already-named unreferenced item onto a dangling ref target sets ``refs_affected``."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        item = doc.add_child(box.uuid, 'GtkEntry', obj_id='unreferenced_old')
        lbl = doc.add_child(box.uuid, 'GtkLabel', properties={'mnemonic-widget': 'dangling_target'})
        stack = CommandStack()

        cmd = SetIdCommand(doc, item.uuid, 'dangling_target')
        stack.push(cmd)
        self.assertTrue(cmd.refs_affected)
        self.assertEqual(item.id, 'dangling_target')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'dangling_target')

        stack.undo()
        self.assertEqual(item.id, 'unreferenced_old')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'dangling_target')

        stack.redo()
        self.assertEqual(item.id, 'dangling_target')
        self.assertTrue(cmd.refs_affected)
        self.assertEqual(lbl.properties['mnemonic-widget'], 'dangling_target')

    def test_remove_widget_command_prunes_and_restores_subtree_refs(self) -> None:
        """``RemoveWidgetCommand`` prunes refs to all IDs in removed subtree and restores on undo."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        sub = doc.add_child(box.uuid, 'GtkBox', obj_id='sub_box')
        child = doc.add_child(sub.uuid, 'GtkLabel', obj_id='sub_lbl')
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['sub_box', 'sub_lbl'])
        hs = doc.add_child(box.uuid, 'HideSwitch', properties={'widgets': 'sub_lbl'})
        lbl = doc.add_child(
            box.uuid,
            'GtkLabel',
            properties={'mnemonic-widget': 'sub_lbl'},
        )
        lbl.signals.append({'name': 'activate', 'handler': 'h', 'object': 'sub_box'})
        doc.insert_top_level(sg)
        self.assertIsNotNone(child)

        stack = CommandStack()
        stack.push(RemoveWidgetCommand(doc, sub.uuid))
        self.assertEqual(sg.size_group_widgets, [])
        self.assertNotIn('widgets', hs.properties)
        self.assertNotIn('mnemonic-widget', lbl.properties)
        self.assertEqual(lbl.signals[0], {'name': 'activate', 'handler': 'h'})

        stack.undo()
        self.assertEqual(sg.size_group_widgets, ['sub_box', 'sub_lbl'])
        self.assertEqual(hs.properties['widgets'], 'sub_lbl')
        self.assertEqual(lbl.properties['mnemonic-widget'], 'sub_lbl')
        self.assertEqual(lbl.signals[0]['object'], 'sub_box')

    def test_unwrap_container_command_prunes_dropped_only_keeps_promoted(self) -> None:
        """``UnwrapContainerCommand`` prunes refs to container/aux slots while keeping promoted children."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        frame = doc.add_child(box.uuid, 'GtkFrame', obj_id='frame1')
        aux = doc.add_child(
            frame.uuid,
            'GtkLabel',
            obj_id='frame_lbl',
            child_name='label-widget',
            is_property_child=True,
        )
        content = doc.add_child(frame.uuid, 'GtkLabel', obj_id='content_lbl')
        sg = Item(
            uuid='__sg',
            object_class='GtkSizeGroup',
            id='sg1',
            size_group_widgets=['frame1', 'frame_lbl', 'content_lbl'],
        )
        doc.insert_top_level(sg)
        self.assertIsNotNone(aux)
        self.assertIsNotNone(content)

        stack = CommandStack()
        stack.push(UnwrapContainerCommand(doc, frame.uuid))
        self.assertEqual(sg.size_group_widgets, ['content_lbl'])

        stack.undo()
        self.assertEqual(sg.size_group_widgets, ['frame1', 'frame_lbl', 'content_lbl'])

    def test_remove_notebook_page_command_prunes_page_content_and_tab_refs(self) -> None:
        """``RemoveNotebookPageCommand`` prunes refs to page wrapper, content descendants, and tab."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        nb = doc.add_child(box.uuid, 'GtkNotebook', obj_id='nb1')
        page = doc.add_child(nb.uuid, 'GtkNotebookPage', obj_id='page1')
        tab = doc.add_child(
            page.uuid, 'GtkLabel', obj_id='tab1', child_name='tab', is_property_child=True
        )
        content = doc.add_child(
            page.uuid, 'GtkLabel', obj_id='page_lbl', child_name='child', is_property_child=True
        )
        sg = Item(
            uuid='__sg',
            object_class='GtkSizeGroup',
            id='sg1',
            size_group_widgets=['page1', 'tab1', 'page_lbl'],
        )
        doc.insert_top_level(sg)
        self.assertIsNotNone(tab)
        self.assertIsNotNone(content)

        stack = CommandStack()
        stack.push(RemoveNotebookPageCommand(doc, page.uuid))
        self.assertEqual(sg.size_group_widgets, [])

        stack.undo()
        self.assertEqual(sg.size_group_widgets, ['page1', 'tab1', 'page_lbl'])

    def test_direct_rewrite_prune_restore_helpers(self) -> None:
        """``rewrite_incoming_refs``, ``prune_incoming_refs``, and ``restore_ref_snapshot`` compose cleanly."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        doc.add_child(box.uuid, 'GtkLabel', obj_id='a')
        doc.add_child(box.uuid, 'GtkLabel', obj_id='b')
        sg = Item(uuid='__sg', object_class='GtkSizeGroup', id='sg1', size_group_widgets=['a', 'b'])
        doc.insert_top_level(sg)

        snap_rw = rewrite_incoming_refs(doc, 'a', 'b')
        self.assertEqual(sg.size_group_widgets, ['b'])
        restore_ref_snapshot(doc, snap_rw)
        self.assertEqual(sg.size_group_widgets, ['a', 'b'])

        snap_pr = prune_incoming_refs(doc, ['a'])
        self.assertEqual(sg.size_group_widgets, ['b'])
        restore_ref_snapshot(doc, snap_pr)
        self.assertEqual(sg.size_group_widgets, ['a', 'b'])


if __name__ == '__main__':
    unittest.main()
