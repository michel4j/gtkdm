"""Tier 1 pure-Python unit tests for ``gtkdm.editor.model`` and ``CommandStack``."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model import (
    CONTAINER_SPECS,
    CURRENT_SCHEMA_VERSION,
    DEFAULT_GRID_COLUMNS,
    DEFAULT_GRID_ROWS,
    DEFAULT_LINEAR_SLOTS,
    DESIGN_LAYOUT_CSS_CLASS,
    DESIGN_PLACEHOLDER_CLASS,
    DESIGN_PLACEHOLDER_CSS_CLASS,
    DRAGGING_CSS_CLASS,
    EDITOR_CSS_CLASSES,
    SCHEMA_LIB,
    SELECTED_CSS_CLASS,
    BlueprintError,
    ContainerSpec,
    Document,
    DocumentParseError,
    Item,
    PlaceholderMode,
    UnsupportedSchemaVersionError,
    get_container_spec,
    is_container,
    is_free_positioned,
    is_ordered_container,
)
from gtkdm.editor.model.commands import (
    AddWidgetCommand,
    Command,
    CommandStack,
    MoveLayoutChildCommand,
    RemoveWidgetCommand,
    ReparentWidgetCommand,
    ResizeRootCommand,
    SetIdCommand,
    SetPropertyCommand,
    SetStylesCommand,
    snap_coord,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
MODEL_DIR = REPO_ROOT / 'src' / 'gtkdm' / 'editor' / 'model'
EXAMPLES_DIR = REPO_ROOT / 'examples'


def _item_signature(item: Item) -> tuple:
    """Return a UUID-independent structural snapshot of an :class:`Item` subtree."""
    return (
        item.object_class,
        item.id,
        item.is_property_child,
        item.child_name,
        dict(item.properties),
        {k: dict(v) for k, v in item.property_attrs.items()},
        dict(item.layout),
        list(item.styles),
        [dict(s) for s in item.signals],
        tuple(_item_signature(child) for child in item.children),
    )


def _doc_signature(doc: Document) -> tuple:
    """Return a UUID-independent semantic snapshot of a :class:`Document`."""
    return (
        dict(doc.requires),
        tuple(_item_signature(obj) for obj in doc.objects),
    )


class TestEditorModelImportHygiene(unittest.TestCase):
    """Enforce zero ``gi``/``gepics``/``epics`` imports in ``gtkdm.editor.model``."""

    FORBIDDEN_TOP_MODULES = frozenset({'gi', 'gepics', 'epics'})

    def test_ast_forbids_gi_and_epics_imports_in_model_package(self) -> None:
        """No module in ``src/gtkdm/editor/model`` imports ``gi``, ``gepics``, or ``epics``."""
        py_files = sorted(MODEL_DIR.rglob('*.py'))
        self.assertGreaterEqual(len(py_files), 2)
        for path in py_files:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split('.')[0]
                        self.assertNotIn(
                            top,
                            self.FORBIDDEN_TOP_MODULES,
                            f'Forbidden import {alias.name!r} in {path}',
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split('.')[0]
                    self.assertNotIn(
                        top,
                        self.FORBIDDEN_TOP_MODULES,
                        f'Forbidden from-import {node.module!r} in {path}',
                    )

    def test_headless_subprocess_imports_model_without_gi(self) -> None:
        """Importing ``gtkdm.editor.model`` with no DISPLAY never loads ``gi`` or EPICS."""
        code = (
            'import sys\n'
            'import gtkdm.editor\n'
            'import gtkdm.editor.model\n'
            'import gtkdm.editor.model.commands\n'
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
            f'Headless model import failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}',
        )

    def test_lazy_editor_package_unknown_attr_raises_attribute_error(self) -> None:
        """Accessing a nonexistent attribute on ``gtkdm.editor`` raises AttributeError."""
        import gtkdm.editor

        with self.assertRaises(AttributeError):
            _ = gtkdm.editor.NonExistentSymbol  # type: ignore[attr-defined]


class TestDocumentParseAndValidation(unittest.TestCase):
    """Verify pure-Python ``Document`` and ``Item`` parsing, registry, and validation."""

    def test_new_empty_creates_canonical_window_and_layout(self) -> None:
        """Document.new_empty() builds a GtkWindow with Layout child and synced registry."""
        doc = Document.new_empty()
        self.assertEqual(doc.requires, {'gtk': '4.0', SCHEMA_LIB: f'{CURRENT_SCHEMA_VERSION}.0'})
        self.assertEqual(doc.schema_version, CURRENT_SCHEMA_VERSION)
        self.assertEqual(doc.source_schema_version, CURRENT_SCHEMA_VERSION)
        self.assertFalse(doc.migrated)
        self.assertEqual(len(doc.objects), 1)
        self.assertIs(doc.root, doc.objects[0])
        self.assertEqual(doc.root.object_class, 'GtkWindow')
        self.assertEqual(doc.root.properties['title'], 'New Display')
        self.assertEqual(len(doc.root.children), 1)

        layout = doc.root.children[0]
        self.assertEqual(layout.object_class, 'Layout')
        self.assertEqual(layout.id, 'layout1')
        self.assertIs(layout.parent, doc.root)
        self.assertIs(doc.get_item(doc.root.uuid), doc.root)
        self.assertIs(doc.get_item(layout.uuid), layout)
        self.assertIs(doc.get_item_by_id('layout1'), layout)
        self.assertIsNone(doc.get_item_by_id('missing'))

    def test_parses_childless_objects_and_property_object_children(self) -> None:
        """Childless ``<object/>`` elements parse cleanly in top-level, child, and property slots."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow" id="win1">
    <property name="title"/>
    <child>
      <object class="GtkBox" id="box1">
        <child>
          <object class="GtkSeparator" id="sep1"/>
        </child>
        <property name="child">
          <object class="GtkLabel" id="lbl1"/>
        </property>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        self.assertEqual(doc.root.id, 'win1')
        self.assertEqual(doc.root.properties['title'], '')

        box = doc.get_item_by_id('box1')
        self.assertIsNotNone(box)
        sep = doc.get_item_by_id('sep1')
        lbl = doc.get_item_by_id('lbl1')
        self.assertIsNotNone(sep)
        self.assertIsNotNone(lbl)
        assert sep is not None and lbl is not None
        self.assertFalse(sep.is_property_child)
        self.assertTrue(lbl.is_property_child)
        self.assertEqual(lbl.child_name, 'child')
        self.assertIn(sep.uuid, doc.registry)
        self.assertIn(lbl.uuid, doc.registry)

    def test_multi_root_objects_preserve_order_and_select_window_root(self) -> None:
        """Multi-root interfaces preserve all objects and pick the window as ``Document.root``."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="DisplayMenu" id="menu1"/>
  <object class="GtkAdjustment" id="adj1"/>
  <object class="AdwApplicationWindow" id="main_win">
    <child>
      <object class="Layout" id="layout1"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        self.assertEqual([o.object_class for o in doc.objects], ['DisplayMenu', 'GtkAdjustment', 'AdwApplicationWindow'])
        self.assertEqual(doc.root.id, 'main_win')
        self.assertIsNotNone(doc.get_item_by_id('menu1'))
        self.assertIsNotNone(doc.get_item_by_id('adj1'))

    def test_multi_root_without_window_falls_back_to_first_object(self) -> None:
        """When no top-level object is a window class, ``Document.root`` is ``objects[0]``."""
        xml = """<interface><object class="GtkBox" id="b1"/><object class="GtkGrid" id="g1"/></interface>"""
        doc = Document.from_xml_string(xml)
        self.assertEqual(doc.root.id, 'b1')

    def test_preserves_property_attrs_and_verbatim_macros(self) -> None:
        """Scalar properties preserve ``translatable``/extra attrs and verbatim ``{macro}`` tokens."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkWindow">
    <property name="title" translatable="yes" context="hdr">{P}: Main</property>
    <child>
      <object class="TextMonitor" id="mon1">
        <property name="channel">{P}:{R}:VAL</property>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        self.assertEqual(doc.root.properties['title'], '{P}: Main')
        self.assertEqual(doc.root.property_attrs['title'], {'translatable': 'yes', 'context': 'hdr'})
        mon = doc.get_item_by_id('mon1')
        assert mon is not None
        self.assertEqual(mon.properties['channel'], '{P}:{R}:VAL')
        self.assertNotIn('channel', mon.property_attrs)

    def test_parse_errors_and_missing_file_fail_fast(self) -> None:
        """Malformed XML, non-interface root, ``<template>``, empty interface, and missing files raise."""
        with self.assertRaises(DocumentParseError):
            Document.from_xml_string('<interface><unclosed>')

        with self.assertRaises(DocumentParseError):
            Document.from_xml_string('<not-interface><object class="GtkWindow"/></not-interface>')

        with self.assertRaises(DocumentParseError):
            Document.from_xml_string('<interface><requires lib="gtk" version="4.0"/></interface>')

        with self.assertRaises(DocumentParseError):
            Document.from_xml_string('<interface><template class="MyWin" parent="GtkWindow"/></interface>')

        with self.assertRaises(FileNotFoundError):
            Document.from_file('/nonexistent/path/display.ui')

    def test_duplicate_non_empty_xml_id_rejected_on_parse_and_mutations(self) -> None:
        """Duplicate non-empty XML ``id`` values raise ``ValueError`` across parse, add, and set_id."""
        dup_xml = """<interface>
  <object class="GtkWindow" id="dup">
    <child><object class="Layout" id="dup"/></child>
  </object>
</interface>"""
        with self.assertRaises(ValueError):
            Document.from_xml_string(dup_xml)

        doc = Document.new_empty()
        layout = doc.root.children[0]
        a = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')
        b = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl2')

        with self.assertRaises(ValueError):
            doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')

        with self.assertRaises(ValueError):
            doc.set_id(b.uuid, 'lbl1')

        # Clearing an ID to '' or setting to same ID succeeds
        doc.set_id(b.uuid, '')
        self.assertEqual(b.id, '')
        doc.set_id(a.uuid, 'lbl1')
        self.assertIs(doc.get_item_by_id('lbl1'), a)

        with self.assertRaises(KeyError):
            doc.set_id('__unknown', 'x')

    def test_strict_registry_sync_rejects_duplicate_uuid_or_already_parented_item(self) -> None:
        """Registry stays synchronized across multi-node subtree remove/insert and rejects collisions."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        box = doc.add_child(layout.uuid, 'GtkBox', obj_id='box1')
        child = doc.add_child(box.uuid, 'GtkLabel', obj_id='lbl1')

        with self.assertRaises(ValueError):
            doc.insert_existing_child(layout.uuid, box)

        dup_uuid_item = Item(uuid=child.uuid, object_class='GtkButton')
        with self.assertRaises(ValueError):
            doc.insert_existing_child(layout.uuid, dup_uuid_item)

        # Removing a multi-node subtree unregisters parent and all descendants
        removed, old_parent, old_idx = doc.remove_item(box.uuid)
        self.assertIs(removed, box)
        self.assertIs(old_parent, layout)
        self.assertEqual(old_idx, 0)
        self.assertNotIn(box.uuid, doc.registry)
        self.assertNotIn(child.uuid, doc.registry)
        self.assertIsNone(doc.get_item_by_id('lbl1'))

        # Re-inserting a subtree whose descendant collides on XML id fails atomically
        conflict = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')
        with self.assertRaises(ValueError):
            doc.insert_existing_child(layout.uuid, removed)
        self.assertNotIn(box.uuid, doc.registry)
        self.assertNotIn(child.uuid, doc.registry)
        self.assertEqual(layout.children, [conflict])

        # Removing conflicting item allows full subtree re-insertion and re-registration
        doc.remove_item(conflict.uuid)
        doc.insert_existing_child(layout.uuid, removed, index=old_idx)
        self.assertIs(doc.get_item(box.uuid), box)
        self.assertIs(doc.get_item(child.uuid), child)
        self.assertIs(doc.get_item_by_id('lbl1'), child)

        # Subtree with descendant UUID collision fails atomically
        fresh_parent = Item(uuid='__fresh_parent', object_class='GtkBox')
        bad_descendant = Item(uuid=child.uuid, object_class='GtkLabel', parent=fresh_parent)
        fresh_parent.children.append(bad_descendant)
        with self.assertRaises(ValueError):
            doc.insert_existing_child(layout.uuid, fresh_parent)
        self.assertNotIn('__fresh_parent', doc.registry)


class TestDocumentSerializationAndIO(unittest.TestCase):
    """Verify canonical XML serialization, ``to_canvas_xml``, and ``.ui``/``.blp`` I/O."""

    def test_canonical_to_xml_string_ordering_indentation_and_attrs(self) -> None:
        """``to_xml_string()`` emits canonical declaration, 2-space indent, element & attribute order."""
        xml = """<interface>
  <requires lib="gtk" version="4.0"/>
  <object id="win" class="GtkWindow">
    <signal name="destroy" handler="on_destroy"/>
    <child>
      <object class="Layout" id="layout1">
        <layout><property name="column">0</property></layout>
        <style><class name="panel"/></style>
        <property name="hexpand" translatable="yes">True</property>
      </object>
    </child>
    <property name="title">{P}: Demo</property>
  </object>
</interface>"""
        doc = Document.from_xml_string(xml)
        out = doc.to_xml_string()

        self.assertTrue(out.startswith('<?xml version="1.0" encoding="UTF-8"?>\n'))
        self.assertTrue(out.endswith('\n'))
        self.assertIn('<object class="GtkWindow" id="win">', out)
        self.assertIn('<property name="hexpand" translatable="yes">True</property>', out)
        self.assertIn('<property name="title">{P}: Demo</property>', out)

        # Verify canonical child element order inside <object>:
        # scalar properties -> style -> layout -> children -> signals
        root_el = ElementTree.fromstring(out)
        win_el = root_el.find('./object')
        assert win_el is not None
        win_tags = [c.tag for c in win_el]
        self.assertEqual(win_tags, ['property', 'child', 'signal'])

        layout_el = win_el.find('./child/object')
        assert layout_el is not None
        layout_tags = [c.tag for c in layout_el]
        self.assertEqual(layout_tags, ['property', 'style', 'layout'])

    def test_to_canvas_xml_is_pure_and_transforms_root_and_siblings(self) -> None:
        """``to_canvas_xml()`` never mutates ``Document``, swaps root, strips named children & signals."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="DisplayMenu" id="menu1">
    <signal name="closed" handler="on_close"/>
  </object>
  <object class="GtkAdjustment"/>
  <object class="GtkWindow" id="main_win">
    <property name="title">Demo</property>
    <signal name="close-request" handler="on_close"/>
    <child type="titlebar">
      <object class="GtkHeaderBar" id="hdr1"/>
    </child>
    <child>
      <object class="Layout" id="layout1">
        <child>
          <object class="GtkLabel" id="lbl1">
            <property name="label">Hello</property>
            <signal name="activate-link" handler="on_link"/>
          </object>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        before_sig = _doc_signature(doc)

        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        self.assertEqual(_doc_signature(doc), before_sig)

        parsed = ElementTree.fromstring(canvas_xml)
        objs = parsed.findall('./object')
        self.assertEqual(len(objs), 3)

        # Sibling top-level with explicit XML id keeps XML id
        self.assertEqual(objs[0].get('class'), 'DisplayMenu')
        self.assertEqual(objs[0].get('id'), 'menu1')
        self.assertEqual(objs[0].findall('.//signal'), [])

        # Sibling top-level without XML id uses its UUID
        adj_item = doc.objects[1]
        self.assertEqual(objs[1].get('class'), 'GtkAdjustment')
        self.assertEqual(objs[1].get('id'), adj_item.uuid)

        # Root swapped to MimicGtkWindow with uuid, type_name prop only, named child stripped
        root_el = objs[2]
        self.assertEqual(root_el.get('class'), 'MimicGtkWindow')
        self.assertEqual(root_el.get('id'), doc.root.uuid)
        props = {p.get('name'): p.text for p in root_el.findall('./property')}
        self.assertEqual(props, {'type_name': 'GtkWindow'})
        self.assertEqual(len(root_el.findall('./child')), 1)
        self.assertEqual(parsed.findall('.//signal'), [])

        # Descendants carry UUIDs
        layout_item = doc.get_item_by_id('layout1')
        lbl_item = doc.get_item_by_id('lbl1')
        assert layout_item is not None and lbl_item is not None
        self.assertIsNotNone(root_el.find(f'.//object[@id="{layout_item.uuid}"]'))
        self.assertIsNotNone(root_el.find(f'.//object[@id="{lbl_item.uuid}"]'))

        # Normal to_xml() still preserves signals
        saved_xml = doc.to_xml_string()
        self.assertIn('on_close', saved_xml)
        self.assertIn('on_link', saved_xml)

    def test_save_to_file_atomic_and_requires_path(self) -> None:
        """``save_to_file()`` writes atomically, updates ``path``, and rejects missing path."""
        doc = Document.new_empty()
        with self.assertRaises(ValueError):
            doc.save_to_file()

        with tempfile.TemporaryDirectory() as tmpdir:
            dest = Path(tmpdir) / 'demo.ui'
            saved = doc.save_to_file(dest)
            self.assertEqual(saved, dest.resolve())
            self.assertEqual(doc.path, dest.resolve())

            reloaded = Document.from_file(dest)
            self.assertEqual(_doc_signature(reloaded), _doc_signature(doc))

            # Atomic failure leaves existing file intact
            original_content = dest.read_text(encoding='utf-8')
            with mock.patch('gtkdm.editor.model.os.replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    doc.save_to_file(dest)
            self.assertEqual(dest.read_text(encoding='utf-8'), original_content)

    def test_blueprint_io_via_injectable_runner_and_error_handling(self) -> None:
        """``.blp`` load/save route through the Blueprint seam and wrap missing/failed compiler."""
        sample_xml = Document.new_empty().to_xml_string().encode('utf-8')
        calls: list[tuple[tuple[str, ...], bytes | None]] = []

        def fake_runner(args, input_bytes=None):
            calls.append((tuple(args), input_bytes))
            if args[0] == 'compile':
                return sample_xml
            if args[0] == 'decompile':
                return b'using Gtk 4.0;\nGtk.Window {}\n'
            raise AssertionError(f'Unexpected args: {args}')

        with tempfile.TemporaryDirectory() as tmpdir:
            blp_path = Path(tmpdir) / 'panel.blp'
            blp_path.write_text('using Gtk 4.0;\n', encoding='utf-8')

            doc = Document.from_file(blp_path, blueprint_runner=fake_runner)
            self.assertEqual(doc.path, blp_path.resolve())
            self.assertEqual(len(doc.registry), 2)
            self.assertIsNotNone(doc.get_item_by_id('layout1'))
            self.assertEqual(calls[0][0], ('compile', str(blp_path.resolve())))

            out_blp = Path(tmpdir) / 'saved.blp'
            out_blp.write_text('ORIGINAL', encoding='utf-8')
            doc.save_to_file(out_blp, blueprint_runner=fake_runner)
            self.assertEqual(out_blp.read_text(encoding='utf-8'), 'using Gtk 4.0;\nGtk.Window {}\n')
            self.assertEqual(calls[1][0], ('decompile', '/dev/stdin'))
            self.assertIsNotNone(calls[1][1])

            # Missing compiler -> BlueprintError chaining FileNotFoundError
            def missing_runner(_args, _input=None):
                raise FileNotFoundError('blueprint-compiler')

            with self.assertRaises(BlueprintError) as ctx:
                Document.from_file(blp_path, blueprint_runner=missing_runner)
            self.assertIsInstance(ctx.exception.__cause__, FileNotFoundError)

            # Failed exit -> BlueprintError chaining CalledProcessError, existing file untouched
            existing = out_blp.read_text(encoding='utf-8')

            def failing_runner(args, _input=None):
                raise subprocess.CalledProcessError(1, ['blueprint-compiler', *args], stderr=b'syntax error')

            with self.assertRaises(BlueprintError) as ctx2:
                doc.save_to_file(out_blp, blueprint_runner=failing_runner)
            self.assertIsInstance(ctx2.exception.__cause__, subprocess.CalledProcessError)
            self.assertIn('syntax error', str(ctx2.exception))
            self.assertEqual(out_blp.read_text(encoding='utf-8'), existing)

    @unittest.skipUnless(shutil.which('blueprint-compiler'), 'blueprint-compiler not installed')
    def test_blueprint_live_cli_round_trip_smoke(self) -> None:
        """Live ``blueprint-compiler`` round-trips a simple Display when installed."""
        doc = Document.new_empty()
        with tempfile.TemporaryDirectory() as tmpdir:
            blp_path = Path(tmpdir) / 'live.blp'
            doc.save_to_file(blp_path)
            reloaded = Document.from_file(blp_path)
            self.assertEqual(reloaded.root.object_class, doc.root.object_class)

    def test_all_9_example_displays_corpus_smoke(self) -> None:
        """All 9 ``examples/*.ui`` Displays round-trip semantically with pure ``to_canvas_xml``."""
        ui_files = sorted(EXAMPLES_DIR.glob('*.ui'))
        self.assertEqual(len(ui_files), 9)

        for ui_path in ui_files:
            with self.subTest(display=ui_path.name):
                doc = Document.from_file(ui_path)
                before_sig = _doc_signature(doc)

                xml_out = doc.to_xml_string()
                reparsed = Document.from_xml_string(xml_out)
                self.assertEqual(_doc_signature(reparsed), before_sig)

                canvas_xml = doc.to_canvas_xml(f'Mimic{doc.root.object_class}')
                self.assertEqual(_doc_signature(doc), before_sig)
                ElementTree.fromstring(canvas_xml)

        # Explicit multi-root fixture assertions for unmodified examples/simple.ui
        simple = Document.from_file(EXAMPLES_DIR / 'simple.ui')
        self.assertEqual(len(simple.objects), 2)
        self.assertEqual(simple.objects[0].object_class, 'DisplayMenu')
        self.assertEqual(simple.objects[0].id, 'displaymenu1')
        self.assertEqual(simple.root.object_class, 'GtkWindow')


class TestContainerAndStructuralInvariants(unittest.TestCase):
    """Verify ``CONTAINER_SPECS``, target resolution, capacity, and structural invariants."""

    def test_container_specs_helpers(self) -> None:
        """Public container helpers expose free-positioned and capacity metadata accurately."""
        self.assertTrue(is_container('Layout'))
        self.assertTrue(is_container('GtkFixed'))
        self.assertTrue(is_container('GtkBox'))
        self.assertTrue(is_container('GtkWindow'))
        self.assertFalse(is_container('GtkLabel'))

        self.assertTrue(is_free_positioned('Layout'))
        self.assertTrue(is_free_positioned('GtkFixed'))
        self.assertFalse(is_free_positioned('GtkBox'))
        self.assertFalse(is_free_positioned('GtkLabel'))

        self.assertEqual(
            get_container_spec('GtkPaned'),
            ContainerSpec(free_positioned=False, max_children=2, placeholder_mode=PlaceholderMode.PANED),
        )
        self.assertEqual(
            get_container_spec('GtkFrame'),
            ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
        )
        self.assertIsNone(get_container_spec('GtkLabel'))
        self.assertIn('DisplayMenu', CONTAINER_SPECS)

    def test_resolve_target_container_walkup_and_preorder_fallback(self) -> None:
        """``resolve_target_container()`` walks up from selection and falls back pre-order."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        label = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')

        # Walking up from non-container leaf reaches Layout
        self.assertIs(doc.resolve_target_container(label.uuid), layout)
        # Full GtkWindow falls back pre-order to Layout
        self.assertIs(doc.resolve_target_container(doc.root.uuid), layout)
        # None selection falls back pre-order to Layout
        self.assertIs(doc.resolve_target_container(None), layout)

        # Document with only full single-child containers returns None
        full_xml = """<interface>
  <object class="GtkWindow">
    <child>
      <object class="GtkFrame">
        <child type="label"><object class="GtkLabel"/></child>
        <child><object class="GtkLabel"/></child>
      </object>
    </child>
  </object>
</interface>"""
        full_doc = Document.from_xml_string(full_xml)
        self.assertIsNone(full_doc.resolve_target_container())

    def test_named_slot_excluded_from_max_children_and_permissive_xml_load(self) -> None:
        """Named slots like ``type="label"`` do not consume ``max_children``; XML load stays permissive."""
        frame_xml = """<interface>
  <object class="GtkWindow">
    <child>
      <object class="GtkFrame" id="frame1">
        <child type="label"><object class="GtkLabel" id="flbl"/></child>
      </object>
    </child>
  </object>
</interface>"""
        doc = Document.from_xml_string(frame_xml)
        frame = doc.get_item_by_id('frame1')
        assert frame is not None
        # Named label slot doesn't fill max_children=1
        doc.add_child(frame.uuid, 'GtkBox', obj_id='content_box')
        # Second unnamed child exceeds max_children=1
        with self.assertRaises(ValueError):
            doc.add_child(frame.uuid, 'GtkLabel', obj_id='extra')

        # Permissive XML load allows custom/unknown containers
        custom_xml = """<interface>
  <object class="CustomPanel">
    <child><object class="GtkLabel"/></child>
  </object>
</interface>"""
        custom_doc = Document.from_xml_string(custom_xml)
        self.assertEqual(len(custom_doc.root.children), 1)
        # Editor mutation still rejects non-container parent
        with self.assertRaises(ValueError):
            custom_doc.add_child(custom_doc.root.uuid, 'GtkLabel')

    def test_mutation_error_invariants_and_reparent_layout_semantics(self) -> None:
        """Mutations fail fast on invalid targets/cycles/root-ops and manage layout across reparents."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        box = doc.add_child(layout.uuid, 'GtkBox', obj_id='box1')
        grid = doc.add_child(layout.uuid, 'GtkGrid', obj_id='grid1')
        lbl = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')

        # Unknown UUID -> KeyError
        with self.assertRaises(KeyError):
            doc.add_child('__missing', 'GtkLabel')
        with self.assertRaises(KeyError):
            doc.remove_item('__missing')
        with self.assertRaises(KeyError):
            doc.reparent_item('__missing', box.uuid)
        with self.assertRaises(KeyError):
            doc.move_layout_child('__missing', 10, 20)
        with self.assertRaises(KeyError):
            doc.set_property('__missing', 'label', 'hi')

        # Cannot remove or reparent top-level object
        with self.assertRaises(ValueError):
            doc.remove_item(doc.root.uuid)
        with self.assertRaises(ValueError):
            doc.reparent_item(doc.root.uuid, box.uuid)

        # Cannot reparent into self or descendant (cycle)
        nested = doc.add_child(box.uuid, 'GtkBox', obj_id='box2')
        with self.assertRaises(ValueError):
            doc.reparent_item(box.uuid, box.uuid)
        with self.assertRaises(ValueError):
            doc.reparent_item(box.uuid, nested.uuid)

        # move_layout_child succeeds in Layout, fails in GtkBox
        transform = doc.move_layout_child(lbl.uuid, 35, 19, snap=8)
        self.assertEqual(transform, 'translate(32, 16)')
        self.assertEqual(lbl.layout['transform'], 'translate(32, 16)')

        # Cross-container reparent clears stale layout
        doc.reparent_item(lbl.uuid, box.uuid)
        self.assertEqual(lbl.layout, {})
        with self.assertRaises(ValueError):
            doc.move_layout_child(lbl.uuid, 16, 16)

        # Cross-parent reparent to another GtkGrid auto-places via next_unoccupied_grid_footprint
        doc.set_property(lbl.uuid, 'column', '2', is_layout=True)
        grid2 = doc.add_child(layout.uuid, 'GtkGrid', obj_id='grid2')
        doc.reparent_item(lbl.uuid, grid.uuid, layout={'column': '1', 'row': '0'})
        doc.reparent_item(lbl.uuid, grid2.uuid)
        self.assertEqual(lbl.layout, {'column': '0', 'row': '0'})

        # Same-parent reorder skips max_children capacity check
        frame = doc.add_child(layout.uuid, 'GtkFrame', obj_id='frame1')
        only_child = doc.add_child(frame.uuid, 'GtkLabel', obj_id='only')
        doc.reparent_item(only_child.uuid, frame.uuid, index=0)
        self.assertEqual(frame.children, [only_child])


class _FailingCommand(Command):
    """Command that raises on execute to test stack atomicity."""

    def execute(self) -> None:
        raise ValueError('boom')

    def undo(self) -> None:
        pass


class TestEditorCommandStackAndCommands(unittest.TestCase):
    """Verify ``CommandStack`` and all 6 reversible commands."""

    def test_stack_depth_redo_invalidation_and_failed_execute_untouched(self) -> None:
        """CommandStack enforces ``max_depth``, clears redo on push, and stays intact on error."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        stack = CommandStack(max_depth=2)

        c1 = AddWidgetCommand(doc, layout.uuid, 'GtkLabel', obj_id='l1')
        c2 = AddWidgetCommand(doc, layout.uuid, 'GtkLabel', obj_id='l2')
        c3 = AddWidgetCommand(doc, layout.uuid, 'GtkLabel', obj_id='l3')

        stack.push(c1)
        stack.push(c2)
        stack.push(c3)  # drops c1 due to max_depth=2

        self.assertTrue(stack.can_undo)
        self.assertIs(stack.undo(), c3)
        self.assertTrue(stack.can_redo)

        # Failed execute leaves undo & redo untouched
        with self.assertRaises(ValueError):
            stack.push(_FailingCommand())
        self.assertTrue(stack.can_undo)
        self.assertTrue(stack.can_redo)

        # Pushing a succeeding command after undo invalidates redo history
        c4 = AddWidgetCommand(doc, layout.uuid, 'GtkLabel', obj_id='l4')
        stack.push(c4)
        self.assertFalse(stack.can_redo)
        self.assertIsNone(stack.redo())

        # Undo both remaining commands (c1 was evicted by max_depth=2)
        self.assertIs(stack.undo(), c4)
        self.assertIs(stack.redo(), c4)
        self.assertIs(stack.undo(), c4)
        self.assertIs(stack.undo(), c2)
        self.assertIsNone(stack.undo())
        self.assertFalse(stack.can_undo)

    def test_all_six_commands_execute_undo_redo(self) -> None:
        """All 6 commands execute, undo, and redo cleanly through ``Document`` seams."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        box = doc.add_child(layout.uuid, 'GtkBox', obj_id='box1')

        # 1. AddWidgetCommand (execute, undo, redo)
        add_cmd = AddWidgetCommand(doc, layout.uuid, 'GtkLabel', properties={'label': 'Hi'}, obj_id='lbl1')
        doc.commands.push(add_cmd)
        lbl = add_cmd.created_item
        assert lbl is not None
        self.assertIn(lbl, layout.children)
        doc.commands.undo()
        self.assertNotIn(lbl, layout.children)
        doc.commands.redo()
        self.assertIn(lbl, layout.children)

        # 2. MoveLayoutChildCommand (execute, undo, redo)
        move_cmd = MoveLayoutChildCommand(doc, lbl.uuid, 35, 19, snap=8)
        doc.commands.push(move_cmd)
        self.assertEqual(lbl.layout.get('transform'), 'translate(32, 16)')
        doc.commands.undo()
        self.assertNotIn('transform', lbl.layout)
        doc.commands.redo()
        self.assertEqual(lbl.layout.get('transform'), 'translate(32, 16)')

        # 3. ReparentWidgetCommand (clears layout on cross-container, restores on undo, re-clears on redo)
        rep_cmd = ReparentWidgetCommand(doc, lbl.uuid, box.uuid)
        doc.commands.push(rep_cmd)
        self.assertIs(lbl.parent, box)
        self.assertEqual(lbl.layout, {})
        doc.commands.undo()
        self.assertIs(lbl.parent, layout)
        self.assertEqual(lbl.layout, {'transform': 'translate(32, 16)'})
        doc.commands.redo()
        self.assertIs(lbl.parent, box)
        self.assertEqual(lbl.layout, {})
        doc.commands.undo()

        # 4. SetPropertyCommand (including None pruning property_attrs, undo, redo)
        lbl.property_attrs['label'] = {'translatable': 'yes'}
        clear_prop = SetPropertyCommand(doc, lbl.uuid, 'label', None)
        doc.commands.push(clear_prop)
        self.assertNotIn('label', lbl.properties)
        self.assertNotIn('label', lbl.property_attrs)
        doc.commands.undo()
        self.assertEqual(lbl.properties['label'], 'Hi')
        self.assertEqual(lbl.property_attrs.get('label'), {'translatable': 'yes'})
        doc.commands.redo()
        self.assertNotIn('label', lbl.properties)
        self.assertNotIn('label', lbl.property_attrs)
        doc.commands.undo()

        # 5. SetIdCommand (execute, undo, redo)
        id_cmd = SetIdCommand(doc, lbl.uuid, 'lbl_renamed')
        doc.commands.push(id_cmd)
        self.assertEqual(lbl.id, 'lbl_renamed')
        self.assertIs(doc.get_item_by_id('lbl_renamed'), lbl)
        doc.commands.undo()
        self.assertEqual(lbl.id, 'lbl1')
        self.assertIs(doc.get_item_by_id('lbl1'), lbl)
        doc.commands.redo()
        self.assertEqual(lbl.id, 'lbl_renamed')
        doc.commands.undo()

        # 6. RemoveWidgetCommand (execute, undo, redo)
        rem_cmd = RemoveWidgetCommand(doc, lbl.uuid)
        doc.commands.push(rem_cmd)
        self.assertNotIn(lbl.uuid, doc.registry)
        self.assertNotIn(lbl, layout.children)
        doc.commands.undo()
        self.assertIn(lbl.uuid, doc.registry)
        self.assertIn(lbl, layout.children)
        doc.commands.redo()
        self.assertNotIn(lbl.uuid, doc.registry)
        doc.commands.undo()

        # Invalid command fails fast without polluting undo stack
        with self.assertRaises(ValueError):
            doc.commands.push(RemoveWidgetCommand(doc, doc.root.uuid))
        with self.assertRaises(KeyError):
            doc.commands.push(SetPropertyCommand(doc, '__missing', 'label', 'x'))

    def test_snap_coord_snaps_and_clamps_non_negative(self) -> None:
        """``snap_coord`` rounds to nearest grid multiple and clamps negatives to 0."""
        self.assertEqual(snap_coord(13.2, grid=8), 16)
        self.assertEqual(snap_coord(11.9, grid=8), 8)
        self.assertEqual(snap_coord(-20.0, grid=8), 0)
        self.assertEqual(snap_coord(13.4, grid=1), 13)

    def test_editor_css_classes_constants(self) -> None:
        """Canonical ``EDITOR_CSS_CLASSES`` and ``SELECTED_CSS_CLASS`` cover all editor classes."""
        self.assertEqual(SELECTED_CSS_CLASS, 'design-selected')
        self.assertEqual(DRAGGING_CSS_CLASS, 'design-dragging')
        self.assertEqual(DESIGN_LAYOUT_CSS_CLASS, 'design-layout')
        self.assertIsInstance(EDITOR_CSS_CLASSES, frozenset)
        self.assertEqual(
            EDITOR_CSS_CLASSES,
            frozenset({
                'design-selected',
                'design-dragging',
                'design-root',
                'root-window',
                'root-widget',
                'design-canvas',
                'design-layout',
                'design-placeholder',
                'design-empty-notebook',
                'design-ref-hover',
            }),
        )

    def test_document_set_styles_normalizes_dedups_and_filters_editor_classes(self) -> None:
        """``Document.set_styles`` strips, drops empties/editor classes, preserves order, omits empty ``<style>``."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')

        result = doc.set_styles(
            lbl.uuid,
            ['  heading ', '', 'design-selected', 'accent', 'heading', 'design-root', 'root-window', '  '],
        )
        self.assertEqual(result, ['heading', 'accent'])
        self.assertEqual(lbl.styles, ['heading', 'accent'])
        xml_with_styles = doc.to_xml_string()
        self.assertIn('<style>', xml_with_styles)
        self.assertIn('name="heading"', xml_with_styles)
        self.assertIn('name="accent"', xml_with_styles)
        self.assertNotIn('design-selected', xml_with_styles)

        # Clearing to empty removes <style> from emitted XML
        cleared = doc.set_styles(lbl.uuid, ['design-selected', '   '])
        self.assertEqual(cleared, [])
        self.assertEqual(lbl.styles, [])
        self.assertNotIn('<style>', doc.to_xml_string())

        with self.assertRaises(KeyError):
            doc.set_styles('__missing', ['accent'])

    def test_set_styles_command_execute_undo_redo_and_xml_roundtrip(self) -> None:
        """``SetStylesCommand`` snapshots/restores exact order across execute, undo, redo, and XML."""
        doc = Document.new_empty()
        layout = doc.root.children[0]
        lbl = doc.add_child(layout.uuid, 'GtkLabel', obj_id='lbl1')

        cmd1 = SetStylesCommand(doc, lbl.uuid, ['first', 'second', 'design-selected', 'first'])
        doc.commands.push(cmd1)
        self.assertEqual(lbl.styles, ['first', 'second'])

        cmd2 = SetStylesCommand(doc, lbl.uuid, ['third'])
        doc.commands.push(cmd2)
        self.assertEqual(lbl.styles, ['third'])

        # Undo restores exact order of prior list
        doc.commands.undo()
        self.assertEqual(lbl.styles, ['first', 'second'])

        # Undo again restores empty list
        doc.commands.undo()
        self.assertEqual(lbl.styles, [])
        self.assertNotIn('<style>', doc.to_xml_string())

        # Redo reapplies normalized list and round-trips through XML
        doc.commands.redo()
        self.assertEqual(lbl.styles, ['first', 'second'])
        reparsed = Document.from_xml_string(doc.to_xml_string())
        reparsed_lbl = reparsed.get_item_by_id('lbl1')
        assert reparsed_lbl is not None
        self.assertEqual(reparsed_lbl.styles, ['first', 'second'])

        # Redo second command
        doc.commands.redo()
        self.assertEqual(lbl.styles, ['third'])

    def test_resize_root_command_atomic_execute_undo_redo_and_snapping(self) -> None:
        """``ResizeRootCommand`` updates root size atomically with optional snap and exact undo."""
        doc = Document.new_empty()
        self.assertEqual(doc.root.properties['default-width'], '600')
        self.assertEqual(doc.root.properties['default-height'], '400')

        # Snap=8 default rounds 443 -> 440, 293 -> 296
        cmd = ResizeRootCommand(doc, 443, 293, snap=8)
        self.assertEqual((cmd.new_width, cmd.new_height), (440, 296))
        doc.commands.push(cmd)
        self.assertEqual(doc.root.properties['default-width'], '440')
        self.assertEqual(doc.root.properties['default-height'], '296')

        # Single undo restores both dimensions atomically
        doc.commands.undo()
        self.assertEqual(doc.root.properties['default-width'], '600')
        self.assertEqual(doc.root.properties['default-height'], '400')

        # Redo reapplies both
        doc.commands.redo()
        self.assertEqual(doc.root.properties['default-width'], '440')
        self.assertEqual(doc.root.properties['default-height'], '296')

        # snap <= 1 disables snapping
        unsnapped = ResizeRootCommand(doc, 321.4, 205.6, snap=1)
        doc.commands.push(unsnapped)
        self.assertEqual(doc.root.properties['default-width'], '321')
        self.assertEqual(doc.root.properties['default-height'], '206')

    def test_resize_root_command_restores_absent_props_and_rejects_non_positive(self) -> None:
        """``ResizeRootCommand`` removes previously absent properties on undo and rejects <= 0."""
        xml = '<interface><object class="GtkWindow"><child><object class="Layout"/></child></object></interface>'
        doc = Document.from_xml_string(xml)
        self.assertNotIn('default-width', doc.root.properties)
        self.assertNotIn('default-height', doc.root.properties)

        cmd = ResizeRootCommand(doc, 320, 240, snap=8)
        doc.commands.push(cmd)
        self.assertEqual(doc.root.properties['default-width'], '320')
        self.assertEqual(doc.root.properties['default-height'], '240')

        doc.commands.undo()
        self.assertNotIn('default-width', doc.root.properties)
        self.assertNotIn('default-height', doc.root.properties)

        with self.assertRaises(ValueError):
            ResizeRootCommand(doc, 0, 200)
        with self.assertRaises(ValueError):
            ResizeRootCommand(doc, 200, -10)

    def test_child_order_info_and_target_child_index_reordering(self) -> None:
        """``is_ordered_container``, ``child_order_info``, and ``target_child_index`` govern sibling reordering."""
        self.assertTrue(is_ordered_container('GtkBox'))
        self.assertTrue(is_ordered_container('GtkNotebook'))
        self.assertTrue(is_ordered_container('GtkOverlay'))
        self.assertTrue(is_ordered_container('DisplayMenu'))
        self.assertFalse(is_ordered_container('Layout'))
        self.assertFalse(is_ordered_container('GtkWindow'))

        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        # Root and single-child window child are not reorderable
        self.assertIsNone(doc.child_order_info(doc.root.uuid))
        self.assertIsNone(doc.child_order_info(box.uuid))

        a = doc.add_child(box.uuid, 'GtkLabel', obj_id='a')
        b = doc.add_child(box.uuid, 'GtkLabel', obj_id='b')
        c = doc.add_child(box.uuid, 'GtkLabel', obj_id='c')

        self.assertEqual(doc.child_order_info(a.uuid), (0, 3))
        self.assertEqual(doc.child_order_info(b.uuid), (1, 3))
        self.assertEqual(doc.child_order_info(c.uuid), (2, 3))

        # No-op when targeting current position (or clamped out-of-range equivalent)
        self.assertIsNone(doc.target_child_index(a.uuid, 0))
        self.assertIsNone(doc.target_child_index(a.uuid, -5))
        self.assertIsNone(doc.target_child_index(c.uuid, 2))
        self.assertIsNone(doc.target_child_index(c.uuid, 99))

        # Move 'a' to index 2 via ReparentWidgetCommand -> [b, c, a]
        idx = doc.target_child_index(a.uuid, 2)
        self.assertEqual(idx, 2)
        doc.commands.push(ReparentWidgetCommand(doc, a.uuid, box.uuid, index=idx))
        self.assertEqual([child.id for child in box.children], ['b', 'c', 'a'])
        self.assertEqual(a.layout, {})

        # Exported XML reflects new child order without synthetic position layout prop
        xml = doc.to_xml_string()
        self.assertNotIn('name="position"', xml)
        self.assertLess(xml.index('id="b"'), xml.index('id="c"'))
        self.assertLess(xml.index('id="c"'), xml.index('id="a"'))

        # Undo restores [a, b, c]; redo restores [b, c, a]
        doc.commands.undo()
        self.assertEqual([child.id for child in box.children], ['a', 'b', 'c'])
        doc.commands.redo()
        self.assertEqual([child.id for child in box.children], ['b', 'c', 'a'])

        # Mixed named and unnamed children: named siblings are skipped in position calculation
        named = Item(uuid='__named_child', object_class='GtkLabel', id='named', parent=box, child_name='prefix')
        box.children.insert(0, named)
        doc.registry[named.uuid] = named
        self.assertIsNone(doc.child_order_info(named.uuid))
        self.assertEqual(doc.child_order_info(b.uuid), (0, 3))
        self.assertEqual(doc.child_order_info(a.uuid), (2, 3))
        target_first = doc.target_child_index(a.uuid, 0)
        self.assertEqual(target_first, 1)
        doc.reparent_item(a.uuid, box.uuid, index=target_first)
        self.assertEqual([child.id for child in box.children], ['named', 'a', 'b', 'c'])


class TestContainerPlaceholdersAndSlots(unittest.TestCase):
    """Verify projection-only placeholder XML synthesis, slot defaults/clamping, and ``GtkPaned`` slots."""

    @staticmethod
    def _find_placeholders(canvas_xml: str) -> list[ElementTree.Element]:
        root = ElementTree.fromstring(canvas_xml)
        return [el for el in root.findall('.//object') if el.get('class') == DESIGN_PLACEHOLDER_CLASS]

    def test_single_child_container_placeholder_on_canvas_only(self) -> None:
        """Empty single-child containers emit 1 placeholder in canvas XML and 0 in canonical XML."""
        doc = Document.new_empty(child_class='GtkFrame')
        frame = doc.root.children[0]

        # Empty GtkFrame -> 1 placeholder; occupied GtkWindow -> 0 placeholders
        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        phs = self._find_placeholders(canvas_xml)
        self.assertEqual(len(phs), 1)
        self.assertEqual(phs[0].findtext("./property[@name='parent-uuid']"), frame.uuid)
        self.assertEqual(phs[0].findtext("./property[@name='slot-kind']"), 'single')
        self.assertIsNotNone(phs[0].find(f"./style/class[@name='{DESIGN_PLACEHOLDER_CSS_CLASS}']"))
        self.assertNotIn(DESIGN_PLACEHOLDER_CLASS, doc.to_xml_string())

        # Adding a child removes the placeholder
        lbl = doc.add_child(frame.uuid, 'GtkLabel')
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 0)

        # Removing the child restores the placeholder; removing frame gives root window a placeholder
        doc.remove_item(lbl.uuid)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 1)
        doc.remove_item(frame.uuid)
        phs_root = self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))
        self.assertEqual(len(phs_root), 1)
        self.assertEqual(phs_root[0].findtext("./property[@name='parent-uuid']"), doc.root.uuid)

    def test_paned_named_slots_and_xml_serialization(self) -> None:
        """``GtkPaned`` emits ``start-child``/``end-child`` placeholders and serializes property children."""
        doc = Document.new_empty(child_class='GtkPaned')
        paned = doc.root.children[0]

        phs = self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))
        self.assertEqual(len(phs), 2)
        slot_names = [ph.findtext("./property[@name='slot-name']") for ph in phs]
        self.assertEqual(slot_names, ['start-child', 'end-child'])

        # Insert into end-child explicitly via AddWidgetCommand
        cmd_end = AddWidgetCommand(
            doc, paned.uuid, 'GtkLabel', obj_id='end_lbl', child_name='end-child', is_property_child=True
        )
        doc.commands.push(cmd_end)
        self.assertEqual(cmd_end.created_item.child_name, 'end-child')
        self.assertTrue(cmd_end.created_item.is_property_child)

        # Only start-child placeholder remains
        phs2 = self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))
        self.assertEqual([ph.findtext("./property[@name='slot-name']") for ph in phs2], ['start-child'])

        # Canonical XML uses <property name="end-child"> and no placeholders
        canonical = doc.to_xml_string()
        self.assertNotIn(DESIGN_PLACEHOLDER_CLASS, canonical)
        self.assertIn('<property name="end-child">', canonical)

        # Unnamed add_child auto-fills remaining start-child
        start_lbl = doc.add_child(paned.uuid, 'GtkButton', obj_id='start_btn')
        self.assertEqual(start_lbl.child_name, 'start-child')
        self.assertTrue(start_lbl.is_property_child)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 0)

        # Full paned rejects a 3rd child or duplicate slot
        with self.assertRaises(ValueError):
            doc.add_child(paned.uuid, 'GtkLabel')

        # Undo restores start-child/end-child cleanly
        doc.commands.undo()
        phs3 = self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))
        self.assertEqual([ph.findtext("./property[@name='slot-name']") for ph in phs3], ['end-child'])

    def test_linear_box_slots_defaults_clamping_and_overflow(self) -> None:
        """``GtkBox`` emits trailing placeholders, clamps shrink, and auto-expands on overflow."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        self.assertEqual(doc.get_linear_slots(box.uuid), DEFAULT_LINEAR_SLOTS)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 3)

        # Adding 2 children leaves 1 trailing placeholder
        c1 = doc.add_child(box.uuid, 'GtkLabel')
        c2 = doc.add_child(box.uuid, 'GtkLabel')
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 1)

        # Shrinking below occupied count clamps to 2
        self.assertEqual(doc.set_linear_slots(box.uuid, 1), 2)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 0)

        # Overflowing auto-expands slots to 3
        c3 = doc.add_child(box.uuid, 'GtkLabel')
        self.assertEqual(doc.get_linear_slots(box.uuid), 3)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 0)

        # Removing a child reveals 1 trailing placeholder again
        doc.remove_item(c3.uuid)
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 1)
        self.assertNotIn(DESIGN_PLACEHOLDER_CLASS, doc.to_xml_string())

        # Loaded non-empty GtkBox gets len(children); empty loaded GtkBox gets DEFAULT_LINEAR_SLOTS
        loaded_nonempty = Document.from_xml_string(doc.to_xml_string())
        loaded_box = loaded_nonempty.root.children[0]
        self.assertEqual(loaded_nonempty.get_linear_slots(loaded_box.uuid), 2)
        self.assertEqual(len(self._find_placeholders(loaded_nonempty.to_canvas_xml('MimicGtkWindow'))), 0)

        doc.remove_item(c1.uuid)
        doc.remove_item(c2.uuid)
        loaded_empty = Document.from_xml_string(doc.to_xml_string())
        self.assertEqual(loaded_empty.get_linear_slots(loaded_empty.root.children[0].uuid), DEFAULT_LINEAR_SLOTS)

    def test_grid_placeholders_spans_clamping_auto_expand_and_next_cell(self) -> None:
        """``GtkGrid`` emits unoccupied cell placeholders respecting spans and supports row-major placement."""
        doc = Document.new_empty(child_class='GtkGrid')
        grid = doc.root.children[0]
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (DEFAULT_GRID_COLUMNS, DEFAULT_GRID_ROWS))
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 9)

        # Add a 2x2 spanning child at (0, 0) -> covers 4 cells, leaving 5 placeholders
        span_child = doc.add_child(
            grid.uuid,
            'GtkLabel',
            layout={'column': '0', 'row': '0', 'column-span': '2', 'row-span': '2'},
        )
        phs = self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))
        coords = {
            (int(ph.findtext("./property[@name='grid-column']")), int(ph.findtext("./property[@name='grid-row']")))
            for ph in phs
        }
        self.assertEqual(coords, {(2, 0), (2, 1), (0, 2), (1, 2), (2, 2)})

        # Shrinking clamps to occupied bounding box (2, 2)
        self.assertEqual(doc.set_grid_dimensions(grid.uuid, columns=1, rows=1), (2, 2))
        self.assertEqual(len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))), 0)

        # next_unoccupied_grid_cell expands rows by 1 when full -> (0, 2)
        self.assertEqual(doc.next_unoccupied_grid_cell(grid.uuid), (0, 2))
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (2, 3))

        # Editing child layout past current bounds auto-expands grid dimensions
        doc.set_property(span_child.uuid, 'column', '3', is_layout=True)
        self.assertEqual(doc.get_grid_dimensions(grid.uuid), (5, 3))

        # Loaded non-empty GtkGrid uses occupied bounding box; empty loaded uses 3x3
        loaded = Document.from_xml_string(doc.to_xml_string())
        self.assertEqual(loaded.get_grid_dimensions(loaded.root.children[0].uuid), (5, 2))

        empty_grid_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<interface><object class="GtkWindow"><child><object class="GtkGrid"/></child></object></interface>'
        )
        loaded_empty = Document.from_xml_string(empty_grid_xml)
        self.assertEqual(
            loaded_empty.get_grid_dimensions(loaded_empty.root.children[0].uuid),
            (DEFAULT_GRID_COLUMNS, DEFAULT_GRID_ROWS),
        )

    def test_no_placeholders_for_free_positioned_and_deferred_containers(self) -> None:
        """``Layout``, ``GtkFixed``, ``GtkNotebook``, ``GtkOverlay``, ``DisplayMenu`` emit no placeholders."""
        for cls_name in ('Layout', 'GtkFixed', 'GtkNotebook', 'GtkOverlay', 'DisplayMenu'):
            doc = Document.new_empty(child_class=cls_name)
            self.assertEqual(
                len(self._find_placeholders(doc.to_canvas_xml('MimicGtkWindow'))),
                0,
                f'Unexpected placeholder for {cls_name}',
            )

    def test_canvas_xml_emits_placeholders_inside_top_level_sibling_containers(self) -> None:
        """``to_canvas_xml()`` emits placeholders inside sibling containers; canonical XML omits them."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="DisplayMenu" id="menu1">
    <child>
      <object class="GtkBox" id="menu_box">
        <property name="orientation">vertical</property>
      </object>
    </child>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="Layout"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        canvas_xml = doc.to_canvas_xml('MimicGtkWindow')
        placeholders = self._find_placeholders(canvas_xml)
        self.assertEqual(len(placeholders), 3)
        menu_box = doc.get_item_by_id('menu_box')
        assert menu_box is not None
        self.assertTrue(
            all(
                ph.find('./property[@name="parent-uuid"]').text == menu_box.uuid
                for ph in placeholders
            )
        )
        # Canonical XML never leaks editor-only placeholders
        self.assertEqual(self._find_placeholders(doc.to_xml_string()), [])


class TestDocumentSchemaVersioning(unittest.TestCase):
    """Verify editor ``Document`` schema version tracking, auto-migration on load, and forward-version errors."""

    def test_legacy_unversioned_gtk3_document_migrates_in_memory_and_stamps_on_save(self) -> None:
        """Unversioned GTK 3 XML auto-migrates on load and stamps ``<requires lib="gtkdm" version="1.0"/>``."""
        legacy_xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk+" version="3.22"/>
  <requires lib="gtkdmplugin" version="0.0"/>
  <object class="GtkWindow" id="win1">
    <property name="window-position">center</property>
    <property name="title">{P}: Legacy</property>
    <child>
      <object class="Layout" id="layout1">
        <property name="visible">True</property>
        <property name="border-width">6</property>
        <child>
          <object class="TextMonitor" id="mon1">
            <property name="color">#ff0000</property>
            <property name="channel">{P}:VAL</property>
          </object>
          <packing>
            <property name="x">24</property>
            <property name="y">48</property>
          </packing>
        </child>
      </object>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(legacy_xml)
        self.assertEqual(doc.source_schema_version, 0)
        self.assertEqual(doc.schema_version, CURRENT_SCHEMA_VERSION)
        self.assertTrue(doc.migrated)
        self.assertEqual(doc.requires, {'gtk': '4.0', SCHEMA_LIB: f'{CURRENT_SCHEMA_VERSION}.0'})

        self.assertNotIn('window-position', doc.root.properties)
        self.assertEqual(doc.root.properties['title'], '{P}: Legacy')

        layout = doc.get_item_by_id('layout1')
        mon = doc.get_item_by_id('mon1')
        assert layout is not None and mon is not None
        self.assertNotIn('visible', layout.properties)
        self.assertNotIn('border-width', layout.properties)
        self.assertEqual(layout.properties['margin-top'], '6')
        self.assertNotIn('color', mon.properties)
        self.assertEqual(mon.properties['channel'], '{P}:VAL')
        self.assertEqual(mon.layout.get('transform'), 'translate(24, 48)')

        # Serialized output stamps schema version; reloading reports no migration needed
        saved_xml = doc.to_xml_string()
        self.assertIn(f'<requires lib="{SCHEMA_LIB}" version="{CURRENT_SCHEMA_VERSION}.0" />', saved_xml)
        reloaded = Document.from_xml_string(saved_xml)
        self.assertEqual(reloaded.source_schema_version, CURRENT_SCHEMA_VERSION)
        self.assertEqual(reloaded.schema_version, CURRENT_SCHEMA_VERSION)
        self.assertFalse(reloaded.migrated)
        self.assertEqual(_doc_signature(reloaded), _doc_signature(doc))

    def test_newer_schema_version_raises_unsupported_error(self) -> None:
        """Loading a document with a schema version newer than supported fails fast."""
        future_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <requires lib="gtkdm" version="{CURRENT_SCHEMA_VERSION + 1}.0"/>
  <object class="GtkWindow"/>
</interface>
"""
        with self.assertRaises(UnsupportedSchemaVersionError):
            Document.from_xml_string(future_xml)

        minor_xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <requires lib="gtkdm" version="1.1"/>
  <object class="GtkWindow"/>
</interface>
"""
        with self.assertRaises(UnsupportedSchemaVersionError):
            Document.from_xml_string(minor_xml)

    def test_malformed_schema_version_raises_document_parse_error(self) -> None:
        """Non-numeric or missing ``version`` on ``<requires lib="gtkdm"/>`` raises ``DocumentParseError``."""
        for bad_tag in ('<requires lib="gtkdm" version="bogus"/>', '<requires lib="gtkdm"/>'):
            xml = f'<interface><requires lib="gtk" version="4.0"/>{bad_tag}<object class="GtkWindow"/></interface>'
            with self.assertRaises(DocumentParseError):
                Document.from_xml_string(xml)

    def test_to_xml_always_stamps_schema_version(self) -> None:
        """``to_xml_string()`` stamps ``gtkdm`` schema version even if ``doc.requires`` was mutated."""
        doc = Document.new_empty()
        doc.requires.pop(SCHEMA_LIB, None)
        out = doc.to_xml_string()
        root_el = ElementTree.fromstring(out)
        gtkdm_req = root_el.find(f'./requires[@lib="{SCHEMA_LIB}"]')
        self.assertIsNotNone(gtkdm_req)
        assert gtkdm_req is not None
        self.assertEqual(gtkdm_req.get('version'), f'{CURRENT_SCHEMA_VERSION}.0')


if __name__ == '__main__':
    unittest.main()
