"""Tier 1 regression guards ensuring pruned ``gtk-wright`` scaffolding stays deleted."""

from __future__ import annotations

import ast
from pathlib import Path
import unittest

from gtkdm.editor.model import (
    DESIGN_PLACEHOLDER_CSS_CLASS,
    EDITOR_CSS_CLASSES,
    ROOT_WIDGET_CSS_CLASS,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
EDITOR_ROOT = REPO_ROOT / 'src' / 'gtkdm' / 'editor'


class TestEditorHygiene(unittest.TestCase):
    """Verify dead ``gtk-wright`` modules, symbols, and stylesheet rules remain removed."""

    def test_pruned_files_and_directories_do_not_exist(self) -> None:
        """Deleted ``editor/utils/``, ``placeholder.py``, and ``theme-switcher.blp`` stay absent."""
        for rel in (
            'src/gtkdm/editor/utils',
            'src/gtkdm/editor/utils/colors.py',
            'src/gtkdm/editor/utils/__init__.py',
            'src/gtkdm/editor/widgets/placeholder.py',
            'src/gtkdm/editor/widgets/theme-switcher.blp',
        ):
            self.assertFalse((REPO_ROOT / rel).exists(), f'Pruned path still exists: {rel}')

    def test_no_editor_module_imports_editor_utils(self) -> None:
        """No Python module under ``src/gtkdm/editor`` imports ``gtkdm.editor.utils``."""
        for py_path in EDITOR_ROOT.rglob('*.py'):
            tree = ast.parse(py_path.read_text(encoding='utf-8'), filename=str(py_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertFalse(
                            alias.name == 'gtkdm.editor.utils'
                            or alias.name.startswith('gtkdm.editor.utils.'),
                            f'Unexpected import {alias.name!r} in {py_path}',
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertFalse(
                        node.module == 'gtkdm.editor.utils'
                        or node.module.startswith('gtkdm.editor.utils.'),
                        f'Unexpected from-import {node.module!r} in {py_path}',
                    )

    def test_window_module_pruned_symbols_and_stdlib_logger(self) -> None:
        """``window.py`` removes ``RootWidget``/``ROOT_TYPES`` and uses stdlib ``logging``."""
        window_path = EDITOR_ROOT / 'widgets' / 'window.py'
        source = window_path.read_text(encoding='utf-8')
        tree = ast.parse(source, filename=str(window_path))

        defined_classes = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
        assigned_names = {
            target.id
            for node in tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        self.assertNotIn('RootWidget', defined_classes)
        self.assertNotIn('ROOT_TYPES', assigned_names)
        self.assertIn("logging.getLogger('gtkdm.editor')", source)

    def test_main_window_pruned_methods(self) -> None:
        """``main_window.py`` removes ``foreach_child``, ``fetch_signal_ids``, and ``fetch_signals``."""
        mw_path = EDITOR_ROOT / 'main_window.py'
        tree = ast.parse(mw_path.read_text(encoding='utf-8'), filename=str(mw_path))
        all_defs = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        for removed in ('foreach_child', 'fetch_signal_ids', 'fetch_signals'):
            self.assertNotIn(removed, all_defs)

    def test_legacy_css_rules_removed_but_strip_constants_retained(self) -> None:
        """Dead rules are removed from ``style.css`` while ``EDITOR_CSS_CLASSES`` keeps stripping them."""
        css_text = (EDITOR_ROOT / 'resources' / 'style.css').read_text(encoding='utf-8')
        self.assertNotIn('.design-placeholder', css_text)
        self.assertNotIn('.root-widget', css_text)
        self.assertIn(DESIGN_PLACEHOLDER_CSS_CLASS, EDITOR_CSS_CLASSES)
        self.assertIn(ROOT_WIDGET_CSS_CLASS, EDITOR_CSS_CLASSES)


if __name__ == '__main__':
    unittest.main()
