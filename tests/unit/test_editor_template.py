"""Tier 1 pure-Python tests for the canonical editor ``app.ui`` template contract."""

from __future__ import annotations

from pathlib import Path
import unittest
import xml.etree.ElementTree as ElementTree

EDITOR_DIR = Path(__file__).resolve().parents[2] / 'src' / 'gtkdm' / 'editor'
APP_UI_PATH = EDITOR_DIR / 'resources' / 'app.ui'
APP_BLP_PATH = EDITOR_DIR / 'resources' / 'app.blp'
FILES_PY_PATH = EDITOR_DIR / 'widgets' / 'files.py'

EXPECTED_ACTIONS = frozenset({
    'app.new',
    'app.open',
    'app.save',
    'app.save-as',
    'app.undo',
    'app.redo',
    'app.cut',
    'app.copy',
    'app.paste',
    'app.duplicate',
    'app.move-up',
    'app.move-down',
    'app.delete',
    'app.about',
    'app.quit',
})


class TestEditorTemplateContract(unittest.TestCase):
    """Verify ``app.ui`` chrome, action alignment, and removal of dead ``gtk-wright`` files."""

    def test_legacy_blp_and_files_module_are_removed(self) -> None:
        """``app.blp`` and ``widgets/files.py`` are deleted to prevent template drift and duplication."""
        self.assertFalse(APP_BLP_PATH.exists(), 'app.blp must be deleted')
        self.assertFalse(FILES_PY_PATH.exists(), 'widgets/files.py must be deleted')

    def test_app_ui_has_no_dead_chrome_or_tab_widgets(self) -> None:
        """``app.ui`` removes dead tabs, unused sidebar chrome, and ``AdwTabBar``/``AdwTabView``."""
        xml_text = APP_UI_PATH.read_text(encoding='utf-8')
        root = ElementTree.fromstring(xml_text)

        ids = {elem.attrib['id'] for elem in root.iter() if 'id' in elem.attrib}
        classes = {elem.attrib['class'] for elem in root.iter('object') if 'class' in elem.attrib}

        dead_ids = {
            'doc_tabs',
            'doc_view',
            'projects_view',
            'signals_view',
            'a11y_view',
            'code_view',
            'doc_settings',
        }
        self.assertTrue(ids.isdisjoint(dead_ids), f'Dead IDs still present: {ids & dead_ids}')
        self.assertNotIn('AdwTabBar', classes)
        self.assertNotIn('AdwTabView', classes)
        self.assertNotIn('example4.ui', xml_text)
        self.assertNotIn('example3.ui', xml_text)
        self.assertNotIn('DO NOT EDIT!', xml_text)

        # Single-document canvas remains present
        self.assertIn('canvas', ids)

    def test_app_ui_actions_align_with_application_and_strip_menu_accels(self) -> None:
        """Every action referenced in ``app.ui`` is registered on ``Application`` and menu XML has no accels."""
        root = ElementTree.fromstring(APP_UI_PATH.read_text(encoding='utf-8'))

        referenced_actions: set[str] = set()
        for prop in root.iter('property'):
            if prop.attrib.get('name') == 'action-name' and prop.text:
                referenced_actions.add(prop.text.strip())
        for attr in root.iter('attribute'):
            if attr.attrib.get('name') == 'action' and attr.text:
                referenced_actions.add(attr.text.strip())
            self.assertNotEqual(
                attr.attrib.get('name'),
                'accel',
                'Menu XML must not define accel attributes; Application owns accelerators',
            )

        unknown = referenced_actions - EXPECTED_ACTIONS
        self.assertEqual(unknown, set(), f'Unregistered actions in app.ui: {unknown}')
        self.assertTrue({'app.new', 'app.open', 'app.save', 'app.save-as', 'app.undo', 'app.redo', 'app.delete'}.issubset(referenced_actions))

    def test_context_menu_contains_clipboard_duplicate_reorder_and_delete_actions(self) -> None:
        """Canvas ``context_menu`` contains clipboard, duplicate, reorder, and delete actions only."""
        root = ElementTree.fromstring(APP_UI_PATH.read_text(encoding='utf-8'))
        ctx = root.find("./menu[@id='context_menu']")
        self.assertIsNotNone(ctx)
        assert ctx is not None

        sections = [
            [
                attr.text.strip()
                for attr in section.iter('attribute')
                if attr.attrib.get('name') == 'action' and attr.text
            ]
            for section in ctx.findall('./section')
        ]
        self.assertEqual(
            sections,
            [
                ['app.cut', 'app.copy', 'app.paste', 'app.duplicate'],
                ['app.move-up', 'app.move-down'],
                ['app.delete'],
            ],
        )

        ctx_only = {'app.cut', 'app.copy', 'app.paste', 'app.duplicate'}
        app_menu = root.find("./menu[@id='app_menu']")
        self.assertIsNotNone(app_menu)
        assert app_menu is not None
        app_menu_actions = {
            attr.text.strip()
            for attr in app_menu.iter('attribute')
            if attr.attrib.get('name') == 'action' and attr.text
        }
        self.assertTrue(app_menu_actions.isdisjoint(ctx_only))

        for header in root.iter('object'):
            if header.attrib.get('class') == 'AdwHeaderBar':
                header_actions = {
                    prop.text.strip()
                    for prop in header.iter('property')
                    if prop.attrib.get('name') == 'action-name' and prop.text
                }
                self.assertTrue(header_actions.isdisjoint(ctx_only))


if __name__ == '__main__':
    unittest.main()
