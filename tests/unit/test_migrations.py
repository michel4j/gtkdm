"""Tier 1 unit tests for pure-Python GTK 3 to GTK 4 ``.ui`` XML migrations."""

from __future__ import annotations

import unittest
import xml.etree.ElementTree as ET

from gtkdm.migrations import migrate_xml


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
        self.assertEqual(len(reqs), 1)
        self.assertEqual((reqs[0].get('lib'), reqs[0].get('version')), ('gtk', '4.0'))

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


if __name__ == '__main__':
    unittest.main()
