"""Tier 1 pure-Python unit tests for :mod:`gtkdm.loader`."""

from __future__ import annotations

import ast
import inspect
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET

from gtkdm import loader


class TestLoaderModulePurity(unittest.TestCase):
    """Verify gtkdm.loader has zero GTK, GLib, or EPICS imports."""

    def test_no_gui_or_epics_imports(self) -> None:
        """AST check ensures gi, gepics, and epics are never imported."""
        tree = ast.parse(inspect.getsource(loader))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split('.')[0])
        self.assertEqual(imported & {'gi', 'gepics', 'epics'}, set())


class TestPathResolution(unittest.TestCase):
    """Verify default_search_paths and resolve_path precedence and normalization."""

    def test_default_search_paths_uses_os_pathsep_and_deduplicates(self) -> None:
        """default_search_paths splits on os.pathsep, skips empties, and deduplicates."""
        env_val = os.pathsep.join(['/dir/a', '', '/dir/b', '/dir/a'])
        with mock.patch.dict(os.environ, {'GTKDM_DISPLAY_PATH': env_val}, clear=False):
            paths = loader.default_search_paths(cwd='/dir/a')
        self.assertEqual(paths, ['/dir/a', '/dir/b'])

    def test_resolve_path_precedence_root_before_search_paths(self) -> None:
        """root_path entries take precedence over fallback search_paths."""
        with tempfile.TemporaryDirectory() as tmp:
            root_a = Path(tmp, 'root_a')
            root_b = Path(tmp, 'root_b')
            fallback = Path(tmp, 'fallback')
            for d in (root_a, root_b, fallback):
                d.mkdir()

            (root_b / 'screen.ui').write_text('<interface/>', encoding='utf-8')
            (fallback / 'screen.ui').write_text('<interface/>', encoding='utf-8')
            (fallback / 'chart.stp').write_text('', encoding='utf-8')

            # Sequence root_path searches in order before fallback
            found = loader.resolve_path(
                'screen.ui',
                root_path=[root_a, root_b],
                search_paths=[fallback],
            )
            self.assertEqual(found, str((root_b / 'screen.ui').resolve()))

            # Fallback used when absent from root_path
            found_chart = loader.resolve_path(
                'chart.stp',
                root_path=root_a,
                search_paths=[fallback],
            )
            self.assertEqual(found_chart, str((fallback / 'chart.stp').resolve()))

            # Absolute path normalized when existing, None when missing
            abs_ui = root_b / 'screen.ui'
            self.assertEqual(
                loader.resolve_path(str(abs_ui)),
                str(abs_ui.resolve()),
            )
            self.assertIsNone(loader.resolve_path(str(Path(tmp, 'missing.ui'))))
            self.assertIsNone(loader.resolve_path(''))
            self.assertIsNone(loader.resolve_path(None))


class TestMacrosAndDedupKeys(unittest.TestCase):
    """Verify Macro parsing, merging, safe formatting, and ADR-0003 dedup keys."""

    def test_parse_compress_and_merge_macros(self) -> None:
        """parse_macro_spec, compress_macro, and merge_macros normalize key order."""
        self.assertEqual(loader.parse_macro_spec(''), {})
        self.assertEqual(loader.parse_macro_spec(None), {})
        self.assertEqual(
            loader.parse_macro_spec('B=2,A=SIM:1,EMPTY='),
            {'B': '2', 'A': 'SIM:1', 'EMPTY': ''},
        )
        self.assertEqual(
            loader.compress_macro({'B': '2', 'A': '1'}),
            'A=1,B=2',
        )
        merged, spec = loader.merge_macros({'P': 'BL1', 'R': 'M1'}, 'R=M2,EXTRA=ok')
        self.assertEqual(merged, {'P': 'BL1', 'R': 'M2', 'EXTRA': 'ok'})
        self.assertEqual(spec, 'EXTRA=ok,P=BL1,R=M2')

    def test_format_with_macros_preserves_missing_keys(self) -> None:
        """Known placeholders substitute while missing placeholders stay intact."""
        text, missing = loader.format_with_macros(
            '{P}:{MISSING}:{R}:{MISSING}',
            {'P': 'SIM', 'R': 'TEMP'},
        )
        self.assertEqual(text, 'SIM:{MISSING}:TEMP:{MISSING}')
        self.assertEqual(missing, ['MISSING'])

    def test_format_with_macros_handles_invalid_braces_gracefully(self) -> None:
        """Malformed format braces return original text without raising."""
        text, missing = loader.format_with_macros('unmatched { brace', {'P': 'X'})
        self.assertEqual(text, 'unmatched { brace')
        self.assertEqual(missing, [])

    def test_display_key_uses_abspath_and_canonical_macros(self) -> None:
        """Dedup key distinguishes identically named files in different dirs and ignores macro order."""
        with tempfile.TemporaryDirectory() as tmp:
            p1 = Path(tmp, 'dir1', 'main.ui')
            p2 = Path(tmp, 'dir2', 'main.ui')

            k1_a = loader.display_key(p1, 'B=2,A=1')
            k1_b = loader.display_key(str(p1), {'A': '1', 'B': '2'})
            k2 = loader.display_key(p2, 'A=1,B=2')

            self.assertEqual(k1_a, k1_b)
            self.assertNotEqual(k1_a, k2)


class TestDisplayXmlPreparation(unittest.TestCase):
    """Verify window and embedded .ui XML rewriting, partial macro fill, and pixbuf resolution."""

    SAMPLE_UI = """\
<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <object class="DisplayMenu" id="menu1">
    <property name="name">{P}:menu</property>
  </object>
  <object class="GtkWindow" id="win1">
    <property name="title">{P} {MISSING} Panel</property>
    <child>
      <object class="Layout" id="root_layout">
        <child>
          <object class="TextMonitor" id="mon1">
            <property name="channel">{P}:TEMP</property>
          </object>
        </child>
        <child>
          <object class="Diagram" id="diag1">
            <property name="pixbuf">{IMG}</property>
          </object>
        </child>
        <child>
          <object class="Symbol" id="sym1">
            <property name="file">shutters.sym</property>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""

    def test_prepare_window_display_rewrites_window_macros_and_pixbuf(self) -> None:
        """prepare_window_display rewrites GtkWindow, partially interpolates macros, and resolves pixbuf."""
        with tempfile.TemporaryDirectory() as tmp:
            ui_path = Path(tmp, 'main.ui')
            img_path = Path(tmp, 'diagram.svg')
            ui_path.write_text(self.SAMPLE_UI, encoding='utf-8')
            img_path.write_text('<svg/>', encoding='utf-8')

            prepared = loader.prepare_window_display(
                ui_path,
                base_macros={'P': 'BL1'},
                macros_spec='IMG=diagram.svg',
                search_paths=[],
            )

            self.assertEqual(prepared.full_path, str(ui_path.resolve()))
            self.assertEqual(prepared.filename, 'main.ui')
            self.assertEqual(prepared.object_id, loader.WINDOW_OBJECT_ID)
            self.assertEqual(prepared.top_levels, (loader.WINDOW_OBJECT_ID,))
            self.assertEqual(prepared.missing_macros, ('MISSING',))
            self.assertEqual(prepared.key, loader.display_key(ui_path, {'P': 'BL1', 'IMG': 'diagram.svg'}))

            root = ET.fromstring(prepared.xml)
            win = root.find("./object[@id='related_display']")
            self.assertIsNotNone(win)
            assert win is not None
            self.assertEqual(win.get('class'), 'DisplayWindow')
            self.assertIsNone(win.find('./child'))
            content_prop = win.find("./property[@name='display-content']/object")
            self.assertIsNotNone(content_prop)
            assert content_prop is not None
            self.assertEqual(content_prop.get('class'), 'Layout')

            title_prop = win.find("./property[@name='title']")
            assert title_prop is not None
            self.assertEqual(title_prop.text, 'BL1 {MISSING} Panel')

            # Subsequent property still interpolated despite earlier missing macro
            chan_prop = root.find(".//object[@id='mon1']/property[@name='channel']")
            assert chan_prop is not None
            self.assertEqual(chan_prop.text, 'BL1:TEMP')

            # Relative pixbuf resolved to absolute path; Symbol file left untouched
            pix_prop = root.find(".//object[@id='diag1']/property[@name='pixbuf']")
            assert pix_prop is not None
            self.assertEqual(pix_prop.text, str(img_path.resolve()))

            sym_prop = root.find(".//object[@id='sym1']/property[@name='file']")
            assert sym_prop is not None
            self.assertEqual(sym_prop.text, 'shutters.sym')

    def test_prepare_embedded_display_extracts_child_and_non_window_top_levels(self) -> None:
        """prepare_embedded_display tags root child as embedded_display and lists non-window top-levels."""
        with tempfile.TemporaryDirectory() as tmp:
            ui_path = Path(tmp, 'sub.ui')
            ui_path.write_text(self.SAMPLE_UI, encoding='utf-8')

            prepared = loader.prepare_embedded_display(
                ui_path,
                base_macros={'P': 'BL2', 'MISSING': 'OK', 'IMG': 'none.svg'},
                search_paths=[],
            )

            self.assertEqual(prepared.object_id, loader.EMBEDDED_OBJECT_ID)
            self.assertEqual(prepared.top_levels, ('menu1', loader.EMBEDDED_OBJECT_ID))
            self.assertEqual(prepared.missing_macros, ())

            root = ET.fromstring(prepared.xml)
            embedded = root.find(".//object[@id='embedded_display']")
            self.assertIsNotNone(embedded)
            assert embedded is not None
            self.assertEqual(embedded.get('class'), 'Layout')

            menu_prop = root.find("./object[@id='menu1']/property[@name='name']")
            assert menu_prop is not None
            self.assertEqual(menu_prop.text, 'BL2:menu')

    def test_missing_window_or_child_raises_value_error(self) -> None:
        """Missing GtkWindow or missing embeddable child raises ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            no_win = Path(tmp, 'no_win.ui')
            no_win.write_text('<interface><object class="GtkBox" id="b"/></interface>', encoding='utf-8')
            empty_win = Path(tmp, 'empty_win.ui')
            empty_win.write_text('<interface><object class="GtkWindow" id="w"/></interface>', encoding='utf-8')

            with self.assertRaises(ValueError):
                loader.prepare_window_display(no_win)
            with self.assertRaises(ValueError):
                loader.prepare_embedded_display(empty_win)

    def test_prepare_display_migrates_legacy_can_focus_for_window_and_embedded(self) -> None:
        """prepare_window_display and prepare_embedded_display strip legacy can-focus in memory."""
        legacy_ui = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<interface>\n'
            '  <requires lib="gtk" version="4.0"/>\n'
            '  <requires lib="gtkdm" version="1.0"/>\n'
            '  <object class="GtkWindow">\n'
            '    <property name="can-focus">False</property>\n'
            '    <child>\n'
            '      <object class="GtkBox">\n'
            '        <property name="can-focus">False</property>\n'
            '        <child>\n'
            '          <object class="TextEntryMonitor" id="tem1">\n'
            '            <property name="can-focus">False</property>\n'
            '            <property name="tgt-channel">{P}:TGT</property>\n'
            '            <property name="fbk-channel">{P}:FBK</property>\n'
            '            <property name="prec">2</property>\n'
            '            <property name="sci">True</property>\n'
            '          </object>\n'
            '        </child>\n'
            '      </object>\n'
            '    </child>\n'
            '  </object>\n'
            '</interface>\n'
        )
        with tempfile.TemporaryDirectory() as tmp:
            ui_path = Path(tmp, 'legacy.ui')
            ui_path.write_text(legacy_ui, encoding='utf-8')

            for prepared in (
                loader.prepare_window_display(ui_path, base_macros={'P': 'SIM1'}),
                loader.prepare_embedded_display(ui_path, base_macros={'P': 'SIM1'}),
            ):
                root = ET.fromstring(prepared.xml)
                self.assertEqual(root.findall('.//property[@name="can-focus"]'), [])
                self.assertEqual(root.findall('.//property[@name="can_focus"]'), [])
                for old_name in ('tgt-channel', 'fbk-channel', 'prec', 'sci'):
                    self.assertEqual(root.findall(f'.//object[@id="tem1"]/property[@name="{old_name}"]'), [])
                tem_target = root.find('.//object[@id="tem1"]/property[@name="target-channel"]')
                tem_fbk = root.find('.//object[@id="tem1"]/property[@name="feedback-channel"]')
                tem_prec = root.find('.//object[@id="tem1"]/property[@name="precision"]')
                tem_sci = root.find('.//object[@id="tem1"]/property[@name="scientific"]')
                assert tem_target is not None and tem_fbk is not None
                assert tem_prec is not None and tem_sci is not None
                self.assertEqual(tem_target.text, 'SIM1:TGT')
                self.assertEqual(tem_fbk.text, 'SIM1:FBK')
                self.assertEqual(tem_prec.text, '2')
                self.assertEqual(tem_sci.text, 'True')


if __name__ == '__main__':
    unittest.main()
