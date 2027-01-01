"""Tier 1 pure-Python unit tests for ``gtkdm.editor.inspector.core`` and import hygiene."""

from __future__ import annotations

import ast
import math
import os
from pathlib import Path
import subprocess
import sys
import unittest

from gtkdm.editor.inspector.core import (
    ADJUSTMENT_LOWER_LIMIT,
    ADJUSTMENT_UPPER_LIMIT,
    EXCLUDED_OBJECT_PROPERTIES,
    SYNTHETIC_WIDGET_LIST_PARAM_TYPE,
    MutationKind,
    PropertyDescriptor,
    PropertyKind,
    calc_digits,
    categorize_icons,
    clamp_adjustment_bounds,
    classify_property,
    filter_reference_candidates,
    format_css_classes,
    format_ref_summary,
    get_asset_filter,
    is_excluded_property,
    parse_css_classes,
    serialize_property_value,
)
from gtkdm.editor.model.refs import CurrentRefStatus, ReferenceCandidate

REPO_ROOT = Path(__file__).resolve().parents[2]
INSPECTOR_DIR = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'inspector'


class _FakeEnumMember:
    """Minimal enum-member stand-in exposing ``value_nick`` for pure-Python tests."""

    def __init__(self, value_nick: str) -> None:
        self.value_nick = value_nick


class _FakeBoxed:
    """Minimal boxed stand-in exposing ``to_string()`` for RGBA/Transform tests."""

    def __init__(self, text: str) -> None:
        self._text = text

    def to_string(self) -> str:
        """Return serialized representation."""
        return self._text


class TestInspectorImportHygiene(unittest.TestCase):
    """Enforce zero ``gi``/EPICS imports in core/init and zero ``GObject.Binding`` in inspector."""

    FORBIDDEN_TOP_MODULES = frozenset({'gi', 'gepics', 'epics'})

    def test_ast_forbids_gi_and_epics_in_core_and_init(self) -> None:
        """``inspector/core.py`` and ``inspector/__init__.py`` never import ``gi``/``gepics``/``epics``."""
        for filename in ('core.py', '__init__.py'):
            path = INSPECTOR_DIR / filename
            self.assertTrue(path.is_file(), f'Missing {path}')
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertNotIn(top, self.FORBIDDEN_TOP_MODULES, f'Forbidden import {alias.name!r} in {path}')
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    self.assertNotIn(
                        top, self.FORBIDDEN_TOP_MODULES, f'Forbidden from-import {node.module!r} in {path}'
                    )

    def test_ast_forbids_gobject_binding_in_inspector_package(self) -> None:
        """No module in ``src/gtkdm/editor/inspector/`` uses ``bind_property`` or ``GObject.Binding``."""
        py_files = sorted(INSPECTOR_DIR.rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 2)
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    self.assertNotEqual(node.attr, 'bind_property', f'Forbidden bind_property in {path}')
                    self.assertNotEqual(node.attr, 'Binding', f'Forbidden GObject.Binding in {path}')
                    self.assertNotEqual(node.attr, 'BindingFlags', f'Forbidden GObject.BindingFlags in {path}')

    def test_headless_subprocess_imports_inspector_core_without_gi(self) -> None:
        """Importing ``gtkdm.editor.inspector`` and ``.core`` with no DISPLAY never loads ``gi`` or EPICS."""
        code = (
            'import sys\n'
            'import gtkdm.editor.inspector\n'
            'import gtkdm.editor.inspector.core\n'
            'assert "gi" not in sys.modules, "gi was imported"\n'
            'assert "gepics" not in sys.modules, "gepics was imported"\n'
            'assert "epics" not in sys.modules, "epics was imported"\n'
        )
        env = os.environ.copy()
        env['DISPLAY'] = ''
        env['WAYLAND_DISPLAY'] = ''
        result = subprocess.run(
            [sys.executable, '-c', code],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f'Headless inspector.core import failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}',
        )

    def test_headless_subprocess_imports_icons_and_view_without_display(self) -> None:
        """Importing ``inspector.icons`` and ``inspector.view`` with no DISPLAY never crashes."""
        code = (
            'import importlib.util\n'
            'if importlib.util.find_spec("gi") is None:\n'
            '    raise SystemExit(0)\n'
            'import gtkdm.editor.inspector.icons as icons_mod\n'
            'import gtkdm.editor.inspector.view as view_mod\n'
            'store = icons_mod.get_icon_store(None)\n'
            'assert store.get_n_items() == 0\n'
            'assert store.get_item_type() == icons_mod.IconSpec.__gtype__\n'
            'assert hasattr(view_mod, "PropertyInspector")\n'
        )
        env = os.environ.copy()
        env['DISPLAY'] = ''
        env['WAYLAND_DISPLAY'] = ''
        result = subprocess.run(
            [sys.executable, '-c', code],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            result.returncode,
            0,
            f'Headless icons/view import failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}',
        )

    def test_slim_down_and_deleted_files_guards(self) -> None:
        """Absorbed legacy files are deleted; ``table.py`` has only 7 symbols; ``CustomBoxLayout`` gone."""
        for rel in (
            'src/gtkdm/editor/utils/gobject.py',
            'src/gtkdm/editor/widgets/editors/epics.py',
            'src/gtkdm/editor/widgets/editors/icons.py',
            'src/gtkdm/editor/widgets/editors/iconspec.py',
        ):
            self.assertFalse((REPO_ROOT / rel).exists(), f'Legacy file still exists: {rel}')

        table_path = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'widgets' / 'table.py'
        table_tree = ast.parse(table_path.read_text(encoding='utf-8'), filename=str(table_path))
        top_defs = {
            node.name
            for node in table_tree.body
            if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        }
        expected_table_symbols = {
            'Table',
            'Column',
            'TableColumn',
            'TreeColumn',
            'TreeDragPayload',
            'WidgetLabel',
            'WidgetTreeColumn',
            'toggle_expand',
        }
        self.assertEqual(top_defs, expected_table_symbols)

        mw_path = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'main_window.py'
        mw_src = mw_path.read_text(encoding='utf-8')
        self.assertNotIn('CustomBoxLayout', mw_src)
        self.assertNotIn('CustomBoxLayoutChild', mw_src)
        self.assertNotIn('signals_table', mw_src)


class TestPropertyClassification(unittest.TestCase):
    """Verify ``PropertyKind`` classification across all 13 kinds and exclusions."""

    def test_classifies_all_13_property_kinds(self) -> None:
        """Every supported property kind maps deterministically from GParamSpec metadata."""
        cases = [
            (('visible', 'GParamBoolean', 'gboolean', 'GtkWidget'), PropertyKind.SCALAR),
            (('spacing', 'GParamInt', 'gint', 'GtkBox'), PropertyKind.SCALAR),
            (('width-chars', 'GParamUInt', 'guint', 'GtkLabel'), PropertyKind.SCALAR),
            (('xalign', 'GParamFloat', 'gfloat', 'GtkLabel'), PropertyKind.SCALAR),
            (('low-limit', 'GParamDouble', 'gdouble', 'TextMonitor'), PropertyKind.SCALAR),
            (('label', 'GParamString', 'gchararray', 'GtkLabel'), PropertyKind.SCALAR),
            (('invisible-char', 'GParamUnichar', 'guint', 'GtkEntry'), PropertyKind.SCALAR),
            (('orientation', 'GParamEnum', 'GtkOrientation', 'GtkBox'), PropertyKind.ENUM),
            (('flags-prop', 'GParamFlags', 'GdkModifierType', 'GtkWidget'), PropertyKind.FLAGS),
            (('color', 'GParamBoxed', 'GdkRGBA', 'Shape'), PropertyKind.RGBA),
            (('transform', 'GParamBoxed', 'GskTransform', 'GtkFixedLayoutChild'), PropertyKind.TRANSFORM),
            (('css-classes', 'GParamBoxed', 'GStrv', 'GtkWidget'), PropertyKind.CSS_CLASSES),
            (('icon-name', 'GParamString', 'gchararray', 'GtkButton'), PropertyKind.ICON),
            (('channel', 'GParamString', 'gchararray', 'TextMonitor'), PropertyKind.PV),
            (('target-channel', 'GParamString', 'gchararray', 'TextEntryMonitor'), PropertyKind.PV),
            (('feedback-channel', 'GParamString', 'gchararray', 'TextEntryMonitor'), PropertyKind.PV),
            (('macros', 'GParamString', 'gchararray', 'DisplayButton'), PropertyKind.MACRO),
            (('colors', 'GParamString', 'gchararray', 'Indicator'), PropertyKind.COLOR_SEQ),
            (('display', 'GParamString', 'gchararray', 'DisplayButton'), PropertyKind.ASSET),
            (('file', 'GParamString', 'gchararray', 'Symbol'), PropertyKind.ASSET),
            (('file', 'GParamString', 'gchararray', 'DisplayMenuItem'), PropertyKind.ASSET),
            (('specs', 'GParamString', 'gchararray', 'Plot'), PropertyKind.ASSET),
            (('pixbuf', 'GParamString', 'gchararray', 'Diagram'), PropertyKind.ASSET),
            (('pixbuf', 'GParamObject', 'GdkPixbuf', 'Diagram'), PropertyKind.ASSET),
            (('widgets', 'GParamString', 'gchararray', 'HideSwitch'), PropertyKind.WIDGET_REF),
            (('frame', 'GParamObject', 'DisplayFrame', 'DisplayButton'), PropertyKind.WIDGET_REF),
            (('menu', 'GParamObject', 'DisplayMenu', 'MenuButton'), PropertyKind.WIDGET_REF),
            (('mnemonic-widget', 'GParamObject', 'GtkWidget', 'GtkLabel'), PropertyKind.WIDGET_REF),
            (('hadjustment', 'GParamObject', 'GtkAdjustment', 'GtkScrolledWindow'), PropertyKind.WIDGET_REF),
            (('attributes', 'GParamBoxed', 'PangoAttrList', 'GtkLabel'), PropertyKind.READONLY),
            (('action-target', 'GParamVariant', 'GVariant', 'GtkButton'), PropertyKind.READONLY),
        ]
        seen_kinds: set[PropertyKind] = set()
        for args, expected in cases:
            with self.subTest(args=args):
                got = classify_property(*args)
                self.assertEqual(got, expected)
                seen_kinds.add(got)
        self.assertEqual(seen_kinds, set(PropertyKind))

    def test_exclusions_hide_root_internal_and_structural_object_props(self) -> None:
        """Excluded editor-internal and structural GParamObject properties are filtered out."""
        self.assertTrue(is_excluded_property('template', 'GParamBoolean', is_root_mimic=True))
        self.assertTrue(is_excluded_property('type-name', 'GParamString', is_root_mimic=True))
        self.assertTrue(is_excluded_property('properties', 'GParamBoxed', is_root_mimic=True))
        self.assertFalse(is_excluded_property('title', 'GParamString', is_root_mimic=True))
        for prop in ('child', 'start-child', 'end-child', 'label-widget', 'titlebar', 'layout-manager', 'display'):
            self.assertTrue(is_excluded_property(prop, 'GParamObject'))
        # DisplayButton::display is GParamString (an asset path), NOT excluded!
        self.assertFalse(is_excluded_property('display', 'GParamString'))
        # Legacy PV property names are no longer classified as PV properties.
        for legacy in ('tgt-channel', 'fbk-channel'):
            self.assertNotEqual(
                classify_property(legacy, 'GParamString', 'gchararray', 'TextEntryMonitor'),
                PropertyKind.PV,
            )


class TestXmlSerialization(unittest.TestCase):
    """Verify canonical GTK 4 ``.ui`` XML value serialization and default omission."""

    def test_boolean_serialization_and_default_omission(self) -> None:
        """Booleans serialize as lowercase ``'true'``/``'false'`` and omit on default."""
        desc = PropertyDescriptor('visible', 'Visible', PropertyKind.SCALAR, 'GParamBoolean', 'gboolean', 'GtkWidget', default=True)
        self.assertIsNone(serialize_property_value(desc, True))
        self.assertEqual(serialize_property_value(desc, False), 'false')

    def test_int_and_uint_clamping_and_serialization(self) -> None:
        """Integers clamp to bounds, serialize base-10, and omit when matching default."""
        desc = PropertyDescriptor(
            'default-width', 'Default Width', PropertyKind.SCALAR, 'GParamInt', 'gint', 'GtkWindow',
            default=-1, minimum=-1, maximum=10000,
        )
        self.assertIsNone(serialize_property_value(desc, -1))
        self.assertEqual(serialize_property_value(desc, 640), '640')
        self.assertEqual(serialize_property_value(desc, 20000), '10000')
        self.assertIsNone(serialize_property_value(desc, -50))  # clamped to -1 == default

    def test_float_and_double_clamping_and_c_locale_format(self) -> None:
        """Floats/doubles use C-locale ``:g`` formatting and omit defaults."""
        desc = PropertyDescriptor(
            'xalign', 'X align', PropertyKind.SCALAR, 'GParamFloat', 'gfloat', 'GtkLabel',
            default=0.5, minimum=0.0, maximum=1.0,
        )
        self.assertIsNone(serialize_property_value(desc, 0.5))
        self.assertEqual(serialize_property_value(desc, 0.25), '0.25')
        self.assertEqual(serialize_property_value(desc, 2.5), '1')

    def test_unichar_serialization(self) -> None:
        """Unichar serializes as a single UTF-8 character, never an integer codepoint."""
        desc = PropertyDescriptor('invisible-char', 'Char', PropertyKind.SCALAR, 'GParamUnichar', 'guint', 'GtkEntry', default=0)
        self.assertEqual(serialize_property_value(desc, '*'), '*')
        self.assertEqual(serialize_property_value(desc, ord('*')), '*')
        self.assertIsNone(serialize_property_value(desc, ''))
        self.assertIsNone(serialize_property_value(desc, 0))

    def test_enum_and_flags_serialization(self) -> None:
        """Enums serialize as canonical ``value_nick``; flags serialize ``|``-joined or ``None`` on 0."""
        enum_desc = PropertyDescriptor(
            'orientation', 'Orientation', PropertyKind.ENUM, 'GParamEnum', 'GtkOrientation', 'GtkBox',
            default='horizontal',
        )
        self.assertIsNone(serialize_property_value(enum_desc, _FakeEnumMember('horizontal')))
        self.assertEqual(serialize_property_value(enum_desc, _FakeEnumMember('vertical')), 'vertical')
        self.assertEqual(serialize_property_value(enum_desc, 'vertical'), 'vertical')

        flags_desc = PropertyDescriptor(
            'hints', 'Hints', PropertyKind.FLAGS, 'GParamFlags', 'GtkInputHints', 'GtkEntry',
            default=0,
        )
        self.assertIsNone(serialize_property_value(flags_desc, []))
        self.assertIsNone(serialize_property_value(flags_desc, 0))
        self.assertEqual(serialize_property_value(flags_desc, ['spellcheck', 'lowercase']), 'spellcheck|lowercase')

        non_empty_flags = PropertyDescriptor(
            'hints', 'Hints', PropertyKind.FLAGS, 'GParamFlags', 'GtkInputHints', 'GtkEntry',
            default=['spellcheck'],
        )
        self.assertIsNone(serialize_property_value(non_empty_flags, ['spellcheck']))
        self.assertEqual(serialize_property_value(non_empty_flags, []), '0')

    def test_rgba_and_transform_serialization(self) -> None:
        """RGBA and Transform serialize via ``to_string()``; ``None`` and ``'none'`` omit."""
        rgba_desc = PropertyDescriptor('color', 'Color', PropertyKind.RGBA, 'GParamBoxed', 'GdkRGBA', 'Shape', default=None)
        self.assertIsNone(serialize_property_value(rgba_desc, None))
        self.assertEqual(serialize_property_value(rgba_desc, _FakeBoxed('rgb(255,0,0)')), 'rgb(255,0,0)')

        xf_desc = PropertyDescriptor(
            'transform', 'Transform', PropertyKind.TRANSFORM, 'GParamBoxed', 'GskTransform', 'GtkFixedLayoutChild',
            default=None, is_layout=True,
        )
        self.assertIsNone(serialize_property_value(xf_desc, None))
        self.assertIsNone(serialize_property_value(xf_desc, _FakeBoxed('none')))
        self.assertIsNone(serialize_property_value(xf_desc, 'none'))
        self.assertEqual(serialize_property_value(xf_desc, _FakeBoxed('translate(16, 24)')), 'translate(16, 24)')

    def test_string_nullable_default_and_macro_preservation(self) -> None:
        """Nullable ``None``-default strings omit ``""``; non-empty strings preserve ``{MACRO}`` verbatim."""
        nullable_desc = PropertyDescriptor('label', 'Label', PropertyKind.SCALAR, 'GParamString', 'gchararray', 'GtkButton', default=None)
        self.assertIsNone(serialize_property_value(nullable_desc, None))
        self.assertIsNone(serialize_property_value(nullable_desc, ''))
        self.assertEqual(serialize_property_value(nullable_desc, 'Click'), 'Click')

        pv_desc = PropertyDescriptor('channel', 'Channel', PropertyKind.PV, 'GParamString', 'gchararray', 'TextMonitor', default='')
        self.assertIsNone(serialize_property_value(pv_desc, ''))
        self.assertEqual(serialize_property_value(pv_desc, '{P}:TEMP.VAL'), '{P}:TEMP.VAL')

    def test_object_ref_and_pixbuf_empty_omitted(self) -> None:
        """``GParamObject`` XML-ID refs and ``Diagram::pixbuf`` strip and omit empty/whitespace."""
        ref_desc = PropertyDescriptor('frame', 'Frame', PropertyKind.WIDGET_REF, 'GParamObject', 'DisplayFrame', 'DisplayButton', default=None)
        self.assertIsNone(serialize_property_value(ref_desc, ''))
        self.assertIsNone(serialize_property_value(ref_desc, '   '))
        self.assertEqual(serialize_property_value(ref_desc, '  main_frame  '), 'main_frame')

        pix_desc = PropertyDescriptor('pixbuf', 'Pixbuf', PropertyKind.ASSET, 'GParamObject', 'GdkPixbuf', 'Diagram', default=None)
        self.assertIsNone(serialize_property_value(pix_desc, '  '))
        self.assertEqual(serialize_property_value(pix_desc, 'diagram.svg'), 'diagram.svg')


class TestPurePythonHelpers(unittest.TestCase):
    """Verify ``calc_digits``, ``clamp_adjustment_bounds``, CSS helpers, asset filters, icons, and ``MutationKind``."""

    def test_calc_digits_and_clamp_bounds_handle_unbounded_doubles(self) -> None:
        """Unbounded ``GParamDouble`` spans (±1.797e308) return safe fallback without ``OverflowError``."""
        self.assertEqual(calc_digits(-1.7976931348623157e308, 1.7976931348623157e308), (2, 0.1))
        self.assertEqual(calc_digits(-math.inf, math.inf), (2, 0.1))
        self.assertEqual(calc_digits(0.0, 1e9), (2, 0.1))
        self.assertEqual(calc_digits(0.0, 1.0, steps=10), (2, 0.1))
        self.assertEqual(calc_digits(0.0, 0.0), (2, 0.1))

        lo, hi = clamp_adjustment_bounds(-1.7976931348623157e308, 1.7976931348623157e308)
        self.assertEqual((lo, hi), (ADJUSTMENT_LOWER_LIMIT, ADJUSTMENT_UPPER_LIMIT))
        self.assertEqual(clamp_adjustment_bounds(-10.0, 250.0), (-10.0, 250.0))

    def test_css_class_parse_and_format(self) -> None:
        """``parse_css_classes`` splits on commas and whitespace; ``format_css_classes`` joins with ``', '``."""
        self.assertEqual(parse_css_classes('heading, accent  title-1\tflat'), ['heading', 'accent', 'title-1', 'flat'])
        self.assertEqual(parse_css_classes('  ,  '), [])
        self.assertEqual(format_css_classes(['heading', 'accent']), 'heading, accent')
        self.assertEqual(format_css_classes([]), '')

    def test_asset_filter_disambiguates_owner_class_and_prop_name(self) -> None:
        """Asset filters distinguish ``Symbol::file`` from ``DisplayMenuItem::file`` and cover ``Diagram::pixbuf``."""
        self.assertEqual(get_asset_filter('Symbol', 'file')[1], ('*.sym',))
        self.assertEqual(get_asset_filter('DisplayMenuItem', 'file')[1], ('*.ui', '*.blp'))
        self.assertEqual(get_asset_filter('Plot', 'specs')[1], ('*.plot', '*.yml', '*.yaml'))
        self.assertEqual(get_asset_filter('DisplayButton', 'display')[1], ('*.ui', '*.blp'))
        self.assertEqual(
            get_asset_filter('Diagram', 'pixbuf')[1],
            ('*.svg', '*.png', '*.jpg', '*.jpeg', '*.gif', '*.webp'),
        )

    def test_categorize_icons_and_mutation_kind(self) -> None:
        """Icon categorization places known names into categories and unknowns into ``'other'``."""
        grouped = categorize_icons(['document-open-symbolic', 'face-smile', 'custom-beamline-valve'])
        self.assertIn('document-open-symbolic', grouped['actions'])
        self.assertIn('face-smile', grouped['emotes'])
        self.assertIn('custom-beamline-valve', grouped['other'])
        self.assertEqual(
            {MutationKind.IN_PLACE, MutationKind.TREE, MutationKind.REBUILD},
            {'in-place', 'tree', 'rebuild'},
        )


class TestReferenceInspectorHelpers(unittest.TestCase):
    """Verify ref exclusions, synthetic param type, summary formatting, and candidate filtering."""

    def test_new_excluded_object_properties_and_synthetic_param_type(self) -> None:
        """``content``, ``visible-child``, and ``input-interceptor`` are excluded; synthetic type matches spec."""
        for prop in ('content', 'visible-child', 'input-interceptor'):
            self.assertIn(prop, EXCLUDED_OBJECT_PROPERTIES)
            self.assertTrue(is_excluded_property(prop, 'GParamObject'))
        self.assertEqual(SYNTHETIC_WIDGET_LIST_PARAM_TYPE, 'SyntheticWidgetList')
        self.assertEqual(
            classify_property('widgets', SYNTHETIC_WIDGET_LIST_PARAM_TYPE, 'GtkWidget', 'GtkSizeGroup'),
            PropertyKind.WIDGET_REF,
        )

    def test_format_ref_summary_single_and_multi(self) -> None:
        """Formats empty, valid single/multi, >2 widget count, and dangling/incompatible warnings."""
        self.assertEqual(format_ref_summary([], is_multi=False), ('(none)', '', False))
        self.assertEqual(format_ref_summary([], is_multi=True), ('(none)', '', False))

        v1 = CurrentRefStatus('entry_1', 'valid', '__1', 'GtkEntry')
        v2 = CurrentRefStatus('lbl_1', 'valid', '__2', 'GtkLabel')
        v3 = CurrentRefStatus('btn_1', 'valid', '__3', 'GtkButton')
        d1 = CurrentRefStatus('ghost_1', 'dangling')
        i1 = CurrentRefStatus('adj_1', 'incompatible', '__a', 'GtkAdjustment')

        # Single valid / dangling / incompatible
        self.assertEqual(format_ref_summary([v1], is_multi=False), ('entry_1', 'entry_1 (GtkEntry)', False))
        lbl_d, tip_d, warn_d = format_ref_summary([d1], is_multi=False)
        self.assertTrue(warn_d)
        self.assertIn('ghost_1', lbl_d)
        self.assertIn('ghost_1', tip_d)
        lbl_i, tip_i, warn_i = format_ref_summary([i1], is_multi=False)
        self.assertTrue(warn_i)
        self.assertIn('adj_1', lbl_i)
        self.assertIn('GtkAdjustment', tip_i)

        # Multi valid: <=2 IDs vs >2 count
        self.assertEqual(format_ref_summary([v1, v2], is_multi=True)[0], 'entry_1, lbl_1')
        self.assertFalse(format_ref_summary([v1, v2], is_multi=True)[2])
        self.assertEqual(format_ref_summary([v1, v2, v3], is_multi=True)[0], '3 widgets')
        self.assertFalse(format_ref_summary([v1, v2, v3], is_multi=True)[2])

        # Multi warnings
        lbl_md, tip_md, warn_md = format_ref_summary([v1, d1], is_multi=True)
        self.assertTrue(warn_md)
        self.assertIn('entry_1', lbl_md)
        self.assertIn('1 missing', lbl_md)
        self.assertIn('ghost_1', tip_md)

        lbl_only_i, tip_only_i, warn_only_i = format_ref_summary([i1], is_multi=True)
        self.assertTrue(warn_only_i)
        self.assertEqual(lbl_only_i, '1 incompatible')
        self.assertIn('adj_1', tip_only_i)

        lbl_both, tip_both, warn_both = format_ref_summary([d1, i1], is_multi=True)
        self.assertTrue(warn_both)
        self.assertIn('1 missing', lbl_both)
        self.assertIn('1 incompatible', lbl_both)
        self.assertIn('ghost_1', tip_both)
        self.assertIn('adj_1', tip_both)

    def test_filter_reference_candidates_matches_id_class_and_hint(self) -> None:
        """Case-insensitive substring filter matches ``xml_id``, ``object_class``, and ``hint``."""
        cands = [
            ReferenceCandidate('__1', 'GtkLabel', 'lbl_temp', 1, 'Temperature'),
            ReferenceCandidate('__2', 'GtkEntry', '', 1, 'Setpoint PV'),
            ReferenceCandidate('__3', 'DisplayFrame', 'frame_main', 0, 'Beamline'),
        ]
        self.assertEqual(filter_reference_candidates(cands, '   '), cands)
        self.assertEqual(filter_reference_candidates(cands, 'TEMP'), [cands[0]])
        self.assertEqual(filter_reference_candidates(cands, 'entry'), [cands[1]])
        self.assertEqual(filter_reference_candidates(cands, 'beam'), [cands[2]])
        self.assertEqual(filter_reference_candidates(cands, 'no_match'), [])


if __name__ == '__main__':
    unittest.main()
