"""Tier 1 unit tests for pure-Python GTK 3 to GTK 4 ``.ui`` XML migrations."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from gtkdm.migrations import (
    CURRENT_SCHEMA_VERSION,
    SCHEMA_LIB,
    UnsupportedSchemaVersionError,
    format_schema_version,
    get_schema_version,
    migrate_tree,
    migrate_xml,
    parse_schema_version,
    set_schema_version,
)


class TestGtk3To4Migrations(unittest.TestCase):
    """Verify deterministic GTK 3→4 XML transforms and {macro} preservation."""

    def test_requires_and_macros_and_border_width_and_visible(self) -> None:
        """Migrates <requires>, expands border-width, strips visible=True, preserves {macros}."""
        src = (
            '<interface>'
            '<requires lib="gtk+" version="3.20"/>'
            '<requires lib="gtkdmplugin" version="0.0"/>'
            '<object class="GtkWindow">'
            '  <property name="window-position">center</property>'
            '  <property name="title">{P}:Main</property>'
            '  <child>'
            '    <object class="GtkBox">'
            '      <property name="visible">True</property>'
            '      <property name="border-width">6</property>'
            '      <child>'
            '        <object class="TextMonitor">'
            '          <property name="visible">False</property>'
            '          <property name="channel">{P}:CUR</property>'
            '        </object>'
            '        <packing><property name="expand">True</property><property name="position">0</property></packing>'
            '      </child>'
            '    </object>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(src)
        self.assertTrue(modified)
        root = ET.fromstring(out)

        reqs = root.findall('./requires')
        self.assertEqual(
            [(r.get('lib'), r.get('version')) for r in reqs],
            [('gtk', '4.0'), (SCHEMA_LIB, format_schema_version(CURRENT_SCHEMA_VERSION))],
        )

        win = root.find('./object[@class="GtkWindow"]')
        self.assertIsNone(win.find('./property[@name="window-position"]'))
        self.assertEqual(win.find('./property[@name="title"]').text, '{P}:Main')

        box = win.find('./child/object[@class="GtkBox"]')
        self.assertIsNone(box.find('./property[@name="visible"]'))
        self.assertIsNone(box.find('./property[@name="border-width"]'))
        for edge in ('margin-top', 'margin-bottom', 'margin-start', 'margin-end'):
            self.assertEqual(box.find(f'./property[@name="{edge}"]').text, '6')

        mon = box.find('./child/object[@class="TextMonitor"]')
        self.assertEqual(mon.find('./property[@name="visible"]').text, 'False')
        self.assertEqual(mon.find('./property[@name="channel"]').text, '{P}:CUR')
        self.assertEqual(mon.find('./property[@name="hexpand"]').text, 'True')
        self.assertIsNone(box.find('./child/packing'))

        # Idempotent on second pass
        _out2, modified2 = migrate_xml(out)
        self.assertFalse(modified2)

    def test_grid_and_layout_packing_to_gtk4_layout(self) -> None:
        """Converts GtkGrid attach props and Layout x/y into GTK 4 <layout> elements."""
        src = (
            '<interface><requires lib="gtk+" version="3.22"/>'
            '<object class="GtkGrid">'
            '  <child>'
            '    <object class="GtkLabel" id="g1"/>'
            '    <packing><property name="left_attach">2</property><property name="top_attach">1</property><property name="width">3</property></packing>'
            '  </child>'
            '  <child><placeholder/></child>'
            '</object>'
            '<object class="Layout">'
            '  <child>'
            '    <object class="TextMonitor" id="m1"/>'
            '    <packing><property name="x">40</property><property name="y">25</property></packing>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(src)
        self.assertTrue(modified)
        root = ET.fromstring(out)

        grid = root.find('./object[@class="GtkGrid"]')
        self.assertEqual(len(grid.findall('./child')), 1)
        g1 = grid.find('./child/object[@id="g1"]')
        self.assertEqual(g1.find('./layout/property[@name="column"]').text, '2')
        self.assertEqual(g1.find('./layout/property[@name="row"]').text, '1')
        self.assertEqual(g1.find('./layout/property[@name="column-span"]').text, '3')

        m1 = root.find('./object[@class="Layout"]/child/object[@id="m1"]')
        self.assertEqual(m1.find('./layout/property[@name="transform"]').text, 'translate(40, 25)')

    def test_notebook_pages_and_scrolled_window_shadow(self) -> None:
        """Converts GtkNotebook page+tab pairs to GtkNotebookPage and ScrolledWindow shadow-type to has-frame."""
        src = (
            '<interface><requires lib="gtk+" version="3.20"/>'
            '<object class="GtkNotebook">'
            '  <child>'
            '    <object class="GtkScrolledWindow" id="sw1"><property name="shadow-type">in</property></object>'
            '  </child>'
            '  <child type="tab">'
            '    <object class="GtkLabel" id="tab1"><property name="label">Tab 1</property></object>'
            '    <packing><property name="tab-fill">False</property></packing>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(src)
        self.assertTrue(modified)
        root = ET.fromstring(out)

        page = root.find('./object[@class="GtkNotebook"]/child/object[@class="GtkNotebookPage"]')
        self.assertIsNotNone(page)
        sw = page.find('./property[@name="child"]/object[@id="sw1"]')
        self.assertEqual(sw.find('./property[@name="has-frame"]').text, 'True')
        tab = page.find('./property[@name="tab"]/object[@id="tab1"]')
        self.assertIsNotNone(tab)

    def test_removes_frame_shadow_type_double_buffered_and_unwraps_alignment(self) -> None:
        """Strips GtkFrame.shadow-type and double-buffered, and unwraps GtkAlignment."""
        src = (
            '<interface><requires lib="gtk+" version="3.22"/>'
            '<object class="GtkFrame">'
            '  <property name="shadow-type">in</property>'
            '  <child>'
            '    <object class="GtkAlignment">'
            '      <property name="left-padding">12</property>'
            '      <property name="valign">start</property>'
            '      <property name="xalign">0</property>'
            '      <property name="xscale">0</property>'
            '      <child>'
            '        <object class="GtkGrid" id="g1">'
            '          <property name="double-buffered">False</property>'
            '        </object>'
            '      </child>'
            '    </object>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(src)
        self.assertTrue(modified)
        root = ET.fromstring(out)

        frame = root.find('./object[@class="GtkFrame"]')
        self.assertIsNone(frame.find('./property[@name="shadow-type"]'))
        self.assertIsNone(root.find('.//object[@class="GtkAlignment"]'))

        grid = frame.find('./child/object[@id="g1"]')
        self.assertIsNotNone(grid)
        self.assertIsNone(grid.find('./property[@name="double-buffered"]'))
        self.assertEqual(grid.find('./property[@name="margin-start"]').text, '12')
        self.assertEqual(grid.find('./property[@name="valign"]').text, 'start')
        self.assertEqual(grid.find('./property[@name="halign"]').text, 'start')

        # Idempotent on second pass
        _out2, modified2 = migrate_xml(out)
        self.assertFalse(modified2)


class TestSchemaVersioning(unittest.TestCase):
    """Verify GtkDM schema version parsing, stamping, step migrations, and forward-version rejection."""

    def test_format_and_parse_schema_version(self) -> None:
        """Valid integer versions format to ``X.0`` and round-trip; invalid/minor versions fail."""
        self.assertEqual(format_schema_version(0), '0.0')
        self.assertEqual(format_schema_version(1), '1.0')
        self.assertEqual(format_schema_version(12), '12.0')

        self.assertEqual(parse_schema_version('0.0'), 0)
        self.assertEqual(parse_schema_version('1.0'), 1)
        self.assertEqual(parse_schema_version(' 2.0 '), 2)

        for bad_int in (-1, True, '1'):
            with self.assertRaises(ValueError):
                format_schema_version(bad_int)  # type: ignore[arg-type]

        for bad_str in ('', '1', 'abc', '1.0.0', '-1.0'):
            with self.assertRaises(ValueError):
                parse_schema_version(bad_str)

        with self.assertRaises(UnsupportedSchemaVersionError):
            parse_schema_version('1.2')

    def test_get_and_set_schema_version(self) -> None:
        """``get_schema_version``/``set_schema_version`` handle unversioned, existing, and duplicate tags."""
        root = ET.fromstring('<interface><requires lib="gtk" version="4.0"/><object class="GtkBox"/></interface>')
        self.assertEqual(get_schema_version(root), 0)

        self.assertTrue(set_schema_version(root, 1))
        self.assertEqual(get_schema_version(root), 1)
        self.assertFalse(set_schema_version(root, 1))
        # Inserted immediately after existing <requires>, before <object>
        self.assertEqual([child.tag for child in root], ['requires', 'requires', 'object'])
        self.assertEqual((root[1].get('lib'), root[1].get('version')), (SCHEMA_LIB, '1.0'))

        # Duplicate tags: get_schema_version takes max, set_schema_version deduplicates
        ET.SubElement(root, 'requires', {'lib': SCHEMA_LIB, 'version': '3.0'})
        self.assertEqual(get_schema_version(root), 3)
        self.assertTrue(set_schema_version(root, 2))
        self.assertEqual(get_schema_version(root), 2)
        gtkdm_reqs = [r for r in root.findall('./requires') if r.get('lib') == SCHEMA_LIB]
        self.assertEqual(len(gtkdm_reqs), 1)
        self.assertEqual(gtkdm_reqs[0].get('version'), '2.0')

        # Missing version attribute raises ValueError
        bad_root = ET.fromstring('<interface><requires lib="gtkdm"/><object class="GtkBox"/></interface>')
        with self.assertRaises(ValueError):
            get_schema_version(bad_root)

    def test_multistep_migration_pipeline_and_newer_version_rejection(self) -> None:
        """``migrate_tree`` runs ordered step migrations up to ``target_version`` and rejects newer versions."""
        applied: list[str] = []

        def step_0_to_1(tree: ET.ElementTree) -> bool:
            applied.append('0->1')
            obj = tree.getroot().find('./object')
            assert obj is not None
            ET.SubElement(obj, 'property', {'name': 'step1'}).text = 'yes'
            return True

        def step_1_to_2(tree: ET.ElementTree) -> bool:
            applied.append('1->2')
            obj = tree.getroot().find('./object')
            assert obj is not None
            ET.SubElement(obj, 'property', {'name': 'step2'}).text = 'yes'
            return True

        steps = {0: step_0_to_1, 1: step_1_to_2}

        # Unversioned -> v2 runs both steps in order and stamps 2.0
        out, modified = migrate_xml(
            '<interface><requires lib="gtk" version="4.0"/><object class="GtkBox"/></interface>',
            target_version=2,
            migrations=steps,
        )
        self.assertTrue(modified)
        self.assertEqual(applied, ['0->1', '1->2'])
        root = ET.fromstring(out)
        self.assertEqual(get_schema_version(root), 2)
        self.assertEqual(root.find('./object/property[@name="step1"]').text, 'yes')
        self.assertEqual(root.find('./object/property[@name="step2"]').text, 'yes')

        # Second pass at v2 is a no-op
        applied.clear()
        _out2, modified2 = migrate_xml(out, target_version=2, migrations=steps)
        self.assertFalse(modified2)
        self.assertEqual(applied, [])

        # v1 -> v2 runs only step 1->2
        out_v1 = (
            '<interface><requires lib="gtk" version="4.0"/>'
            '<requires lib="gtkdm" version="1.0"/><object class="GtkBox"/></interface>'
        )
        _out3, modified3 = migrate_xml(out_v1, target_version=2, migrations=steps)
        self.assertTrue(modified3)
        self.assertEqual(applied, ['1->2'])

        # Newer version (> target_version) raises UnsupportedSchemaVersionError
        future_xml = (
            '<interface><requires lib="gtk" version="4.0"/>'
            '<requires lib="gtkdm" version="99.0"/><object class="GtkBox"/></interface>'
        )
        with self.assertRaises(UnsupportedSchemaVersionError):
            migrate_xml(future_xml)
        with self.assertRaises(UnsupportedSchemaVersionError):
            migrate_tree(ET.ElementTree(ET.fromstring(future_xml)))

    def test_v1_to_v2_strips_legacy_can_focus_properties(self) -> None:
        """v1->v2 strips legacy ``can-focus``/``can_focus`` while preserving ``editable``."""
        v1_xml = (
            '<interface>'
            '<requires lib="gtk" version="4.0"/>'
            '<requires lib="gtkdm" version="1.0"/>'
            '<object class="GtkWindow">'
            '  <property name="can-focus">False</property>'
            '  <child>'
            '    <object class="GtkBox">'
            '      <property name="can_focus">False</property>'
            '      <child>'
            '        <object class="TextControl" id="tc1">'
            '          <property name="can-focus">True</property>'
            '          <property name="editable">False</property>'
            '        </object>'
            '      </child>'
            '      <child>'
            '        <object class="TextEntryMonitor" id="tem1">'
            '          <property name="can-focus">False</property>'
            '        </object>'
            '      </child>'
            '    </object>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(v1_xml)
        self.assertTrue(modified)
        root = ET.fromstring(out)
        self.assertEqual(get_schema_version(root), CURRENT_SCHEMA_VERSION)
        for prop in root.findall('.//property'):
            self.assertNotIn(prop.get('name'), {'can-focus', 'can_focus'})
        tc1 = root.find('.//object[@id="tc1"]')
        assert tc1 is not None
        self.assertEqual(tc1.find('./property[@name="editable"]').text, 'False')

        # Second pass is a no-op
        _out2, modified2 = migrate_xml(out)
        self.assertFalse(modified2)

    def test_v2_to_v3_renames_obscure_properties(self) -> None:
        """v2->v3 renames prec/sci/tgt-channel/fbk-channel cleanly across widget classes."""
        v2_xml = (
            '<interface>'
            '<requires lib="gtk" version="4.0"/>'
            '<requires lib="gtkdm" version="2.0"/>'
            '<object class="GtkBox">'
            '  <child>'
            '    <object class="TextMonitor" id="tm1">'
            '      <property name="prec">3</property>'
            '      <property name="sci">True</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="ArrayMonitor" id="am1">'
            '      <property name="prec">2</property>'
            '      <property name="sci">False</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="TextPanel" id="tp1">'
            '      <property name="prec">1</property>'
            '      <property name="sci">True</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="TextControl" id="tc1">'
            '      <property name="prec">4</property>'
            '      <property name="sci">True</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="TextEntryMonitor" id="tem1">'
            '      <property name="prec">3</property>'
            '      <property name="sci">True</property>'
            '      <property name="tgt-channel">{P}:SP</property>'
            '      <property name="fbk-channel">{P}:RBV</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="TextEntryMonitor" id="tem_under">'
            '      <property name="tgt_channel">{P}:USP</property>'
            '      <property name="fbk_channel">{P}:URBV</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="TextEntryMonitor" id="tem_dup">'
            '      <property name="tgt-channel">{P}:OLD</property>'
            '      <property name="target-channel">{P}:NEW</property>'
            '      <property name="prec">1</property>'
            '      <property name="precision">5</property>'
            '    </object>'
            '  </child>'
            '  <child>'
            '    <object class="GtkLabel" id="lbl1">'
            '      <property name="prec">9</property>'
            '      <property name="sci">True</property>'
            '    </object>'
            '  </child>'
            '</object>'
            '</interface>'
        )
        out, modified = migrate_xml(v2_xml)
        self.assertTrue(modified)
        root = ET.fromstring(out)
        self.assertEqual(get_schema_version(root), CURRENT_SCHEMA_VERSION)

        for obj_id, expected_prec, expected_sci in (
            ('tm1', '3', 'True'),
            ('am1', '2', 'False'),
            ('tp1', '1', 'True'),
            ('tc1', '4', 'True'),
            ('tem1', '3', 'True'),
        ):
            obj = root.find(f'.//object[@id="{obj_id}"]')
            assert obj is not None
            self.assertIsNone(obj.find('./property[@name="prec"]'))
            self.assertIsNone(obj.find('./property[@name="sci"]'))
            self.assertEqual(obj.find('./property[@name="precision"]').text, expected_prec)
            self.assertEqual(obj.find('./property[@name="scientific"]').text, expected_sci)

        tem1 = root.find('.//object[@id="tem1"]')
        assert tem1 is not None
        self.assertIsNone(tem1.find('./property[@name="tgt-channel"]'))
        self.assertIsNone(tem1.find('./property[@name="fbk-channel"]'))
        self.assertEqual(tem1.find('./property[@name="target-channel"]').text, '{P}:SP')
        self.assertEqual(tem1.find('./property[@name="feedback-channel"]').text, '{P}:RBV')

        tem_under = root.find('.//object[@id="tem_under"]')
        assert tem_under is not None
        self.assertIsNone(tem_under.find('./property[@name="tgt_channel"]'))
        self.assertIsNone(tem_under.find('./property[@name="fbk_channel"]'))
        self.assertEqual(tem_under.find('./property[@name="target-channel"]').text, '{P}:USP')
        self.assertEqual(tem_under.find('./property[@name="feedback-channel"]').text, '{P}:URBV')

        # Existing new property wins with no duplicate elements
        tem_dup = root.find('.//object[@id="tem_dup"]')
        assert tem_dup is not None
        self.assertIsNone(tem_dup.find('./property[@name="tgt-channel"]'))
        self.assertIsNone(tem_dup.find('./property[@name="prec"]'))
        targets = tem_dup.findall('./property[@name="target-channel"]')
        precisions = tem_dup.findall('./property[@name="precision"]')
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0].text, '{P}:NEW')
        self.assertEqual(len(precisions), 1)
        self.assertEqual(precisions[0].text, '5')

        # Unrelated class is untouched
        lbl1 = root.find('.//object[@id="lbl1"]')
        assert lbl1 is not None
        self.assertEqual(lbl1.find('./property[@name="prec"]').text, '9')
        self.assertEqual(lbl1.find('./property[@name="sci"]').text, 'True')

        # Second pass is a no-op
        _out2, modified2 = migrate_xml(out)
        self.assertFalse(modified2)


if __name__ == '__main__':
    unittest.main()
