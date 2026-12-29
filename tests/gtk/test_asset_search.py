"""Tier 2 GTK3 tests for parent-display-relative child asset resolution."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from unittest import mock

from tests.gtk.harness import GtkTestCase


_MINIMAL_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16">'
    '<rect width="16" height="16" fill="#00ff00"/>'
    '</svg>'
)

_MINIMAL_PLOT_YAML = (
    'x-label: Time\n'
    'y-label: Value\n'
    'series:\n'
    '  - x-data: DEV:X\n'
    '    y-data:\n'
    '      - y: DEV:Y\n'
)


def _write_ui(path: str, body_xml: str, extra_objects_xml: str = '') -> None:
    """Write a minimal Glade ``.ui`` file containing ``body_xml`` inside a ``GtkWindow``.

    :param path: Destination file path.
    :param body_xml: XML markup for the window's direct child widget.
    :param extra_objects_xml: Optional sibling top-level ``<object>`` XML blocks.
    """
    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<interface>\n'
        '  <requires lib="gtk" version="4.0"/>\n'
        f'{extra_objects_xml}'
        '  <object class="GtkWindow">\n'
        '    <child>\n'
        f'{body_xml}\n'
        '    </child>\n'
        '  </object>\n'
        '</interface>\n'
    )
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(content)


def _write_symbol(path: str) -> None:
    """Create a minimal valid ``.sym`` archive at ``path``.

    :param path: Destination ``.sym`` file path.
    """
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('frame0.svg', _MINIMAL_SVG)
        archive.writestr('frame1.svg', _MINIMAL_SVG)
        archive.writestr('symbol.json', json.dumps(['frame0.svg', 'frame1.svg']))


class TestDisplayAssetSearch(GtkTestCase):
    """Verify child assets always search the parent display's folder in addition to search paths."""

    def setUp(self) -> None:
        """Isolate ``Manager`` state before each test."""
        super().setUp()
        import gtkdm.widgets as widgets_mod

        self._widgets = widgets_mod
        self._orig_edit_mode = widgets_mod.Manager.edit_mode
        self._orig_search_paths = list(widgets_mod.Manager.search_paths)
        self._orig_registry = dict(widgets_mod.Manager.registry)
        self._orig_main_window = widgets_mod.Manager.main_window
        self._orig_symbol_registry = dict(widgets_mod.SymbolFrames.registry)
        widgets_mod.Manager.set_edit_mode(False)
        widgets_mod.Manager.registry.clear()
        widgets_mod.Manager.main_window = None

    def tearDown(self) -> None:
        """Destroy any windows created via ``Manager`` and restore global state."""
        for window in list(self._widgets.Manager.registry.values()):
            window.destroy()
        if self._widgets.Manager.main_window is not None:
            self._widgets.Manager.main_window.destroy()
        self.pump_events()
        self._widgets.Manager.set_edit_mode(self._orig_edit_mode)
        self._widgets.Manager.search_paths = self._orig_search_paths
        self._widgets.Manager.registry.clear()
        self._widgets.Manager.registry.update(self._orig_registry)
        self._widgets.Manager.main_window = self._orig_main_window
        self._widgets.SymbolFrames.registry.clear()
        self._widgets.SymbolFrames.registry.update(self._orig_symbol_registry)
        super().tearDown()

    def test_find_display_searches_root_paths_before_search_paths(self) -> None:
        """``find_display`` prioritizes ``root_path`` entries over ``search_paths`` and falls back."""
        mgr = self._widgets.DisplayManager()
        with (
            tempfile.TemporaryDirectory() as parent_dir,
            tempfile.TemporaryDirectory() as fallback_dir,
        ):
            mgr.search_paths = [fallback_dir]

            parent_asset = os.path.join(parent_dir, 'shared.ui')
            fallback_shared = os.path.join(fallback_dir, 'shared.ui')
            fallback_only = os.path.join(fallback_dir, 'only_fallback.ui')
            for file_path in (parent_asset, fallback_shared, fallback_only):
                with open(file_path, 'w', encoding='utf-8') as handle:
                    handle.write('<interface/>')

            self.assertEqual(mgr.find_display('shared.ui', root_path=parent_dir), os.path.abspath(parent_asset))
            self.assertEqual(mgr.find_display('shared.ui', root_path=[parent_dir]), os.path.abspath(parent_asset))
            self.assertEqual(mgr.find_display('only_fallback.ui', root_path=parent_dir), os.path.abspath(fallback_only))
            self.assertIsNone(mgr.find_display('missing.ui', root_path=parent_dir))
            self.assertIsNone(mgr.find_display('', root_path=parent_dir))

    def test_symbol_and_plot_find_assets_in_parent_display_directory(self) -> None:
        """``Symbol`` and ``Plot`` resolve relative files from their parent ``DisplayWindow`` folder."""
        with (
            tempfile.TemporaryDirectory() as display_dir,
            tempfile.TemporaryDirectory() as unrelated_dir,
        ):
            self._widgets.Manager.search_paths = [unrelated_dir]

            _write_symbol(os.path.join(display_dir, 'valve.sym'))
            with open(os.path.join(display_dir, 'trend.plot'), 'w', encoding='utf-8') as handle:
                handle.write(_MINIMAL_PLOT_YAML)

            main_ui = os.path.join(display_dir, 'main.ui')
            _write_ui(
                main_ui,
                (
                    '      <object class="GtkBox">\n'
                    '        <property name="visible">True</property>\n'
                    '        <child>\n'
                    '          <object class="Symbol" id="sym1">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="file">valve.sym</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="Plot" id="plot1">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="specs">trend.plot</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="Plot" id="plot_missing">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="specs">does_not_exist.plot</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>'
                ),
            )

            self._widgets.Manager.show_display(main_ui, multiple=True)
            self.pump_events()

            # Retrieve created window via Gtk.Window.list_toplevels()
            from gi.repository import Gtk

            windows = [w for w in Gtk.Window.list_toplevels() if isinstance(w, self._widgets.DisplayWindow)]
            self.assertEqual(len(windows), 1)
            window = windows[0]
            self._windows.append(window)

            sym = window.builder.get_object('sym1')
            plot = window.builder.get_object('plot1')
            plot_missing = window.builder.get_object('plot_missing')

            self.assertIsNotNone(sym.frames)
            self.assertIsNotNone(sym.image)
            self.assertEqual(plot.spec.x_label, 'Time')
            self.assertTrue(plot_missing.spec.is_empty)

    def test_display_button_and_menu_item_open_sibling_displays(self) -> None:
        """``DisplayButton`` and ``DisplayMenuItem`` resolve related displays in parent display's folder."""
        with (
            tempfile.TemporaryDirectory() as display_dir,
            tempfile.TemporaryDirectory() as unrelated_dir,
        ):
            self._widgets.Manager.search_paths = [unrelated_dir]

            related_btn_ui = os.path.join(display_dir, 'from_button.ui')
            related_menu_ui = os.path.join(display_dir, 'from_menu.ui')
            _write_ui(related_btn_ui, '      <object class="GtkLabel"><property name="visible">True</property></object>')
            _write_ui(related_menu_ui, '      <object class="GtkLabel"><property name="visible">True</property></object>')

            menu_xml = (
                '  <object class="DisplayMenu" id="menu1">\n'
                '    <child>\n'
                '      <object class="GtkBox">\n'
                '        <property name="visible">True</property>\n'
                '        <child>\n'
                '          <object class="DisplayMenuItem" id="menuitem1">\n'
                '            <property name="visible">True</property>\n'
                '            <property name="label">Open Menu Child</property>\n'
                '            <property name="file">from_menu.ui</property>\n'
                '          </object>\n'
                '        </child>\n'
                '      </object>\n'
                '    </child>\n'
                '  </object>\n'
            )
            main_ui = os.path.join(display_dir, 'main.ui')
            _write_ui(
                main_ui,
                (
                    '      <object class="GtkBox">\n'
                    '        <property name="visible">True</property>\n'
                    '        <child>\n'
                    '          <object class="DisplayButton" id="btn1">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="label">Open Button Child</property>\n'
                    '            <property name="display">from_button.ui</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="MenuButton" id="mbtn1">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="label">Menu</property>\n'
                    '            <property name="menu">menu1</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>'
                ),
                extra_objects_xml=menu_xml,
            )

            self._widgets.Manager.show_display(main_ui, multiple=True)
            self.pump_events()

            from gi.repository import Gtk

            main_win = [w for w in Gtk.Window.list_toplevels() if isinstance(w, self._widgets.DisplayWindow)][0]
            self._windows.append(main_win)

            btn = main_win.builder.get_object('btn1')
            menu_item = main_win.builder.get_object('menuitem1')

            btn.on_clicked(btn.button)
            menu_item.on_clicked(menu_item.entry)
            self.pump_events()

            opened_paths = {os.path.abspath(win.props.path) for win in self._widgets.Manager.registry.values()}
            self.assertIn(os.path.abspath(related_btn_ui), opened_paths)
            self.assertIn(os.path.abspath(related_menu_ui), opened_paths)

    def test_embedded_display_searches_its_own_folder_then_parent_display_folder(self) -> None:
        """Child assets inside an embedded display search the embedded display's folder first."""
        with (
            tempfile.TemporaryDirectory() as outer_dir,
            tempfile.TemporaryDirectory() as sub_dir,
            tempfile.TemporaryDirectory() as unrelated_dir,
        ):
            self._widgets.Manager.search_paths = [unrelated_dir]

            # Asset unique to sub_dir, plus a related display in sub_dir and one in outer_dir
            _write_symbol(os.path.join(sub_dir, 'sub_only.sym'))
            sub_related_ui = os.path.join(sub_dir, 'sub_related.ui')
            outer_related_ui = os.path.join(outer_dir, 'outer_related.ui')
            _write_ui(sub_related_ui, '      <object class="GtkLabel"><property name="visible">True</property></object>')
            _write_ui(outer_related_ui, '      <object class="GtkLabel"><property name="visible">True</property></object>')

            sub_ui = os.path.join(sub_dir, 'sub.ui')
            _write_ui(
                sub_ui,
                (
                    '      <object class="GtkBox">\n'
                    '        <property name="visible">True</property>\n'
                    '        <child>\n'
                    '          <object class="Symbol" id="sub_sym">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="file">sub_only.sym</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="DisplayButton" id="sub_btn">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="display">sub_related.ui</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="DisplayButton" id="outer_btn">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="display">outer_related.ui</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>'
                ),
            )

            main_ui = os.path.join(outer_dir, 'main.ui')
            _write_ui(
                main_ui,
                (
                    '      <object class="DisplayFrame" id="frame1">\n'
                    '        <property name="visible">True</property>\n'
                    f'        <property name="display">{sub_ui}</property>\n'
                    '      </object>'
                ),
            )

            self._widgets.Manager.show_display(main_ui, multiple=True)
            self.pump_events()

            from gi.repository import Gtk

            main_win = [w for w in Gtk.Window.list_toplevels() if isinstance(w, self._widgets.DisplayWindow)][0]
            self._windows.append(main_win)

            frame = main_win.builder.get_object('frame1')
            embedded_box = frame.get_child()
            children = list(embedded_box.observe_children())
            sub_sym, sub_btn, outer_btn = children

            self.assertIsNotNone(sub_sym.frames)
            self.assertEqual(
                self._widgets.Manager.get_display_dirs(sub_sym),
                [os.path.abspath(sub_dir), os.path.abspath(outer_dir)],
            )

            sub_btn.on_clicked(sub_btn.button)
            outer_btn.on_clicked(outer_btn.button)
            self.pump_events()

            opened_paths = {os.path.abspath(win.props.path) for win in self._widgets.Manager.registry.values()}
            self.assertIn(os.path.abspath(sub_related_ui), opened_paths)
            self.assertIn(os.path.abspath(outer_related_ui), opened_paths)

    def test_display_button_with_frame_embeds_sibling_display(self) -> None:
        """``DisplayButton`` with a target ``DisplayFrame`` resolves displays in parent display's folder."""
        with (
            tempfile.TemporaryDirectory() as display_dir,
            tempfile.TemporaryDirectory() as unrelated_dir,
        ):
            self._widgets.Manager.search_paths = [unrelated_dir]

            child_ui = os.path.join(display_dir, 'child_panel.ui')
            _write_ui(
                child_ui,
                '      <object class="GtkLabel" id="embedded_lbl"><property name="visible">True</property><property name="label">Loaded</property></object>',
            )

            main_ui = os.path.join(display_dir, 'main.ui')
            _write_ui(
                main_ui,
                (
                    '      <object class="GtkBox">\n'
                    '        <property name="visible">True</property>\n'
                    '        <child>\n'
                    '          <object class="DisplayFrame" id="target_frame">\n'
                    '            <property name="visible">True</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="DisplayButton" id="embed_btn">\n'
                    '            <property name="visible">True</property>\n'
                    '            <property name="display">child_panel.ui</property>\n'
                    '            <property name="frame">target_frame</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>'
                ),
            )

            self._widgets.Manager.show_display(main_ui, multiple=True)
            self.pump_events()

            from gi.repository import Gtk

            main_win = [w for w in Gtk.Window.list_toplevels() if isinstance(w, self._widgets.DisplayWindow)][0]
            self._windows.append(main_win)

            frame = main_win.builder.get_object('target_frame')
            btn = main_win.builder.get_object('embed_btn')
            btn.on_clicked(btn.button)
            self.pump_events()

            embedded = frame.get_child()
            self.assertIsInstance(embedded, Gtk.Label)
            self.assertEqual(embedded.get_label(), 'Loaded')
            self.assertEqual(getattr(embedded, '_display_path', None), os.path.abspath(child_ui))

    def test_diagram_resolves_image_via_find_display_in_editor_projection(self) -> None:
        """``Diagram`` resolves sibling and search-path images in editor ``CanvasProjection``."""
        from pathlib import Path

        from gtkdm.editor.model import Document
        from gtkdm.editor.projection import CanvasProjection

        svg_bytes = (
            '<svg xmlns="http://www.w3.org/2000/svg" width="24" height="12">'
            '<rect width="24" height="12" fill="blue"/>'
            '</svg>'
        )

        with (
            tempfile.TemporaryDirectory() as display_dir,
            tempfile.TemporaryDirectory() as search_dir,
        ):
            self._widgets.Manager.search_paths = [search_dir]

            with open(os.path.join(display_dir, 'local.svg'), 'w', encoding='utf-8') as handle:
                handle.write(svg_bytes)
            with open(os.path.join(search_dir, 'shared.svg'), 'w', encoding='utf-8') as handle:
                handle.write(svg_bytes)

            ui_path = os.path.join(display_dir, 'editor_diag.ui')
            _write_ui(
                ui_path,
                (
                    '      <object class="GtkBox">\n'
                    '        <child>\n'
                    '          <object class="Diagram" id="diag_local">\n'
                    '            <property name="pixbuf">local.svg</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="Diagram" id="diag_shared">\n'
                    '            <property name="pixbuf">shared.svg</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>'
                ),
            )

            doc = Document.from_file(Path(ui_path))
            proj = CanvasProjection.from_document(doc)
            self.mount_widget(proj.root)

            def _find_by_id(target_id: str):
                stack = list(doc.objects)
                while stack:
                    cur = stack.pop()
                    if cur.id == target_id:
                        return proj.get_widget(cur.uuid)
                    stack.extend(cur.children)
                return None

            diag_local = _find_by_id('diag_local')
            diag_shared = _find_by_id('diag_shared')
            assert diag_local is not None and diag_shared is not None

            self.assertIsNotNone(diag_local.image)
            self.assertEqual((diag_local.image.get_width(), diag_local.image.get_height()), (24, 12))
            self.assertIsNotNone(diag_shared.image)
            self.assertEqual((diag_shared.image.get_width(), diag_shared.image.get_height()), (24, 12))

            # Live property update reloads image and clears on empty string
            diag_local.pixbuf = ''
            self.assertIsNone(diag_local.image)
            diag_local.pixbuf = 'shared.svg'
            self.assertIsNotNone(diag_local.image)


if __name__ == '__main__':
    unittest.main()
