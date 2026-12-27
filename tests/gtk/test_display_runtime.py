"""Tier 2 GTK 4 tests for DisplayManager, DisplayWindow, Layout, and DisplayFrame."""

from __future__ import annotations

import os
import tempfile
import unittest

from tests.gtk.harness import GtkTestCase


def _write_gtk4_ui(path: str, body_xml: str, title: str = 'Test Display') -> None:
    """Write a minimal GTK 4 ``.ui`` Display file containing ``body_xml``."""
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<interface>\n'
        '  <requires lib="gtk" version="4.0"/>\n'
        '  <object class="GtkWindow">\n'
        f'    <property name="title">{title}</property>\n'
        '    <child>\n'
        f'{body_xml}\n'
        '    </child>\n'
        '  </object>\n'
        '</interface>\n'
    )
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)


class TestDisplayRuntimeGtk4(GtkTestCase):
    """Verify DisplayManager, DisplayWindow, Layout, and DisplayFrame on GTK 4."""

    def setUp(self) -> None:
        super().setUp()
        import gtkdm.widgets as widgets_mod

        self._widgets = widgets_mod
        self._orig_editor = widgets_mod.EDITOR
        self._orig_registry = dict(widgets_mod.Manager.registry)
        self._orig_main = widgets_mod.Manager.main_window
        self._orig_macros = dict(widgets_mod.Manager.macros)
        widgets_mod.EDITOR = False
        widgets_mod.Manager.registry.clear()
        widgets_mod.Manager.main_window = None
        widgets_mod.Manager.macros = {}

    def tearDown(self) -> None:
        for win in list(self._widgets.Manager.registry.values()):
            win.destroy()
        if self._widgets.Manager.main_window is not None:
            self._widgets.Manager.main_window.destroy()
        self.pump_events()
        self._widgets.EDITOR = self._orig_editor
        self._widgets.Manager.registry.clear()
        self._widgets.Manager.registry.update(self._orig_registry)
        self._widgets.Manager.main_window = self._orig_main
        self._widgets.Manager.macros = self._orig_macros
        super().tearDown()

    def test_show_display_rewrites_window_interpolates_macros_and_embeds_frame(self) -> None:
        """show_display loads a GTK 4 DisplayWindow, expands {macros}, and embeds DisplayFrame."""
        with tempfile.TemporaryDirectory() as tmpdir:
            child_ui = os.path.join(tmpdir, 'child.ui')
            parent_ui = os.path.join(tmpdir, 'parent.ui')

            _write_gtk4_ui(
                child_ui,
                '      <object class="GtkLabel" id="child_lbl">\n'
                '        <property name="label">Sub:{P}</property>\n'
                '      </object>',
            )
            _write_gtk4_ui(
                parent_ui,
                '      <object class="Layout" id="root_layout">\n'
                '        <child>\n'
                '          <object class="GtkLabel" id="main_lbl">\n'
                '            <property name="label">Main:{P}</property>\n'
                '          </object>\n'
                '        </child>\n'
                '        <child>\n'
                '          <object class="DisplayFrame" id="frame1">\n'
                '            <property name="display">child.ui</property>\n'
                '            <property name="macros">P={P}</property>\n'
                '          </object>\n'
                '        </child>\n'
                '      </object>',
                title='Beamline {P}',
            )

            self._widgets.Manager.show_display(parent_ui, macros_spec='P=SIM1', main=True)
            self.pump_events()

            win = self._widgets.Manager.main_window
            self.assertIsInstance(win, self._widgets.DisplayWindow)
            self.assertEqual(win.get_title(), 'Beamline SIM1')
            self.assertEqual(win._title_label.get_label(), 'GtkDM - Beamline SIM1')
            self.assertEqual(win._subtitle_label.get_label(), 'parent.ui')
            self.assertEqual(win.builder.get_object('main_lbl').get_label(), 'Main:SIM1')

            frame = win.builder.get_object('frame1')
            embedded = frame.get_child()
            self.assertIsNotNone(embedded)
            self.assertEqual(embedded.get_label(), 'Sub:SIM1')
            self.assertEqual(
                self._widgets.Manager.get_display_dirs(embedded),
                [os.path.abspath(tmpdir)],
            )

    def test_related_display_deduplication_and_registry_cleanup_on_close(self) -> None:
        """Related displays deduplicate by (file, macros) and clean up registry on destroy."""
        with tempfile.TemporaryDirectory() as tmpdir:
            rel_ui = os.path.join(tmpdir, 'rel.ui')
            _write_gtk4_ui(rel_ui, '      <object class="GtkLabel" id="lbl"/>')

            self._widgets.Manager.show_display(rel_ui, macros_spec='P=A')
            self.pump_events()
            self.assertEqual(len(self._widgets.Manager.registry), 1)
            win = next(iter(self._widgets.Manager.registry.values()))

            # Second call with same key reuses existing window
            self._widgets.Manager.show_display(rel_ui, macros_spec='P=A')
            self.assertEqual(len(self._widgets.Manager.registry), 1)
            self.assertIs(next(iter(self._widgets.Manager.registry.values())), win)

            # Destroying the window removes it from registry
            win.destroy()
            self.pump_events()
            self.assertEqual(len(self._widgets.Manager.registry), 0)


if __name__ == '__main__':
    unittest.main()
