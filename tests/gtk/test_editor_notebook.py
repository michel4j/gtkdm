"""Tier 2 GTK 4 integration tests for ``GtkNotebook`` / ``GtkNotebookPage`` projection & UX."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.gtk.harness import GtkTestCase, has_gtk_display

if has_gtk_display():
    import gi

    gi.require_version('Adw', '1')
    gi.require_version('Gtk', '4.0')
    from gi.repository import Gtk

    from gtkdm.editor.app import Application
    from gtkdm.editor.inspector.view import introspect_properties
    from gtkdm.editor.main_window import MainWindow
    from gtkdm.editor.model import Document, EMPTY_NOTEBOOK_CSS_CLASS, Item
    from gtkdm.editor.model.structure import (
        make_notebook_page_item,
        notebook_page_child,
        notebook_pages,
    )
    from gtkdm.editor.projection import CanvasProjection
    from gtkdm.editor.widgets.placeholder import DesignPlaceholder


class TestNotebookProjectionAndCanvas(GtkTestCase):
    """Verify GTK 4.24.2 ``GtkNotebook`` / ``GtkNotebookPage`` workarounds and active-page sync."""

    def _make_app_window(self) -> tuple[Application, MainWindow]:
        """Create and register a ``MainWindow`` owned by a fresh ``Application``."""
        app = Application()
        app._ensure_ui_resources()
        win = MainWindow(application=app, on_state_changed=app.sync_actions)
        app.window = win
        win.present()
        self._windows.append(win)
        self.pump_events()
        return app, win

    def test_zero_page_notebook_empty_page_placeholder_and_tab_props(self) -> None:
        """0-page notebook gets min-size CSS; empty page projects placeholder; tab-expand/fill sync."""
        doc = Document.new_empty(child_class='GtkNotebook')
        nb = doc.root.children[0]
        proj_empty = CanvasProjection.from_document(doc)
        nb_w = proj_empty.get_widget(nb.uuid)
        self.assertIsInstance(nb_w, Gtk.Notebook)
        assert isinstance(nb_w, Gtk.Notebook)
        self.assertEqual(nb_w.get_n_pages(), 0)
        self.assertTrue(nb_w.has_css_class(EMPTY_NOTEBOOK_CSS_CLASS))

        # Add an empty page with tab-expand=true and tab-fill=false
        page = make_notebook_page_item('Page 1')
        page.properties['tab-expand'] = 'true'
        page.properties['tab-fill'] = 'false'
        doc.insert_existing_child(nb.uuid, page)

        proj = CanvasProjection.from_document(doc)
        nb_w2 = proj.get_widget(nb.uuid)
        assert isinstance(nb_w2, Gtk.Notebook)
        self.assertFalse(nb_w2.has_css_class(EMPTY_NOTEBOOK_CSS_CLASS))
        self.assertEqual(nb_w2.get_n_pages(), 1)
        nth = nb_w2.get_nth_page(0)
        self.assertIsInstance(nth, DesignPlaceholder)
        nb_page = proj.get_widget(page.uuid)
        self.assertIsInstance(nb_page, Gtk.NotebookPage)
        assert isinstance(nb_page, Gtk.NotebookPage)
        self.assertTrue(nb_page.get_property('tab-expand'))
        self.assertFalse(nb_page.get_property('tab-fill'))

        # Inspector excludes GtkNotebookPage::tab-label and duplicate GtkNotebookPage::position
        rows = introspect_properties(nb_page, page, group=False, is_layout=False)
        prop_names = {r.descriptor.name for r in rows if r.descriptor is not None}
        self.assertNotIn('tab-label', prop_names)
        self.assertNotIn('position', prop_names)

    def test_active_page_preservation_and_nested_descendant_auto_reveal(self) -> None:
        """Active page persists across ``rebuild()`` and selecting deep descendants reveals tabs."""
        _app, win = self._make_app_window()
        win.new_design(child_class='GtkNotebook')
        doc = win.document
        assert doc is not None
        outer_nb = doc.root.children[0]
        p1 = make_notebook_page_item('Outer 1', content_child=Item(uuid='__o1', object_class='GtkLabel'))
        inner_nb = Item(uuid='__inner_nb', object_class='GtkNotebook')
        ip1 = make_notebook_page_item('Inner 1', content_child=Item(uuid='__i1', object_class='GtkLabel'))
        deep_btn = Item(uuid='__deep', object_class='GtkButton', id='deep_btn')
        ip2 = make_notebook_page_item('Inner 2', content_child=deep_btn)
        ip1.parent = inner_nb
        ip2.parent = inner_nb
        inner_nb.children = [ip1, ip2]
        p2 = make_notebook_page_item('Outer 2', content_child=inner_nb)
        doc.insert_existing_child(outer_nb.uuid, p1)
        doc.insert_existing_child(outer_nb.uuid, p2)

        win.rebuild_canvas()
        self.pump_events()
        outer_w = win.design_canvas.get_widget(outer_nb.uuid)
        assert isinstance(outer_w, Gtk.Notebook)
        outer_w.set_current_page(1)
        self.pump_events()

        # Rebuild preserves Outer page 1 active
        win.rebuild_canvas()
        self.pump_events()
        outer_w2 = win.design_canvas.get_widget(outer_nb.uuid)
        assert isinstance(outer_w2, Gtk.Notebook)
        self.assertEqual(outer_w2.get_current_page(), 1)

        # Selecting deep_btn reveals both Outer 2 (idx 1) and Inner 2 (idx 1)
        outer_w2.set_current_page(0)
        win.design_canvas.select_uuid(deep_btn.uuid)
        self.pump_events()
        inner_w = win.design_canvas.get_widget(inner_nb.uuid)
        assert isinstance(inner_w, Gtk.Notebook)
        self.assertEqual(outer_w2.get_current_page(), 1)
        self.assertEqual(inner_w.get_current_page(), 1)

    def test_legacy_tab_label_only_click_switching_fallback(self) -> None:
        """Legacy ``tab-label``-only ``GtkNotebook`` switches tabs via sibling ``tab`` index."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <child>
      <object class="GtkNotebook" id="nb_legacy">
        <child>
          <object class="GtkNotebookPage">
            <property name="tab-label">First</property>
            <property name="child"><object class="GtkLabel" id="l1"/></property>
          </object>
        </child>
        <child>
          <object class="GtkNotebookPage">
            <property name="tab-label">Second</property>
            <property name="child"><object class="GtkLabel" id="l2"/></property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        _app, win = self._make_app_window()
        win.document = Document.from_xml_string(xml)
        win.design_canvas.mount(win.document)
        self.pump_events()

        nb_item = win.document.get_item_by_id('nb_legacy')
        assert nb_item is not None
        nb_w = win.design_canvas.get_widget(nb_item.uuid)
        assert isinstance(nb_w, Gtk.Notebook)
        self.assertIsNone(nb_w.get_tab_label(nb_w.get_nth_page(1)))

        # Find the second 'tab' gizmo inside the notebook's header
        tabs: list[Gtk.Widget] = []

        def _collect_tabs(w: Gtk.Widget) -> None:
            if w.get_css_name() == 'tab':
                tabs.append(w)
                return
            child = w.get_first_child()
            while child is not None:
                _collect_tabs(child)
                child = child.get_next_sibling()

        _collect_tabs(nb_w)
        self.assertEqual(len(tabs), 2)
        switched = win.design_canvas._switch_notebook_tab_if_clicked(tabs[1])
        self.assertTrue(switched)
        self.assertEqual(nb_w.get_current_page(), 1)

    def test_add_notebook_auto_seeds_page_1_and_save_blocks_empty_page(self) -> None:
        """Adding ``GtkNotebook`` seeds Page 1; saving with an empty page alerts via ``_present_error``."""
        app, win = self._make_app_window()
        win.new_design(child_class='GtkBox')
        nb = win.add_widget('GtkNotebook')
        self.assertIsNotNone(nb)
        assert nb is not None
        pages = notebook_pages(nb)
        self.assertEqual(len(pages), 1)
        self.assertIsNone(notebook_page_child(pages[0]))

        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(app, '_present_error') as mock_err,
        ):
            dest = Path(tmpdir) / 'empty_page.ui'
            ok = app._save_display(dest)
            self.assertFalse(ok)
            self.assertFalse(dest.exists())
            mock_err.assert_called_once()
            self.assertIn('no content widget', mock_err.call_args.args[1])


if __name__ == '__main__':
    unittest.main()
