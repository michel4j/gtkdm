"""Tier 1 pure-Python hardening tests for cross-window and external text/plain Paste (#92)."""

from __future__ import annotations

import subprocess
import unittest
from unittest import mock

from gtkdm.editor.model import (
    CURRENT_SCHEMA_VERSION,
    DESIGN_PLACEHOLDER_CLASS,
    EDITOR_CSS_CLASSES,
    SCHEMA_LIB,
    Document,
    Item,
    format_schema_version,
)
from gtkdm.editor.model.clipboard import (
    ClipboardPayloadError,
    deserialize_clipboard_xml,
    plan_paste,
)
from gtkdm.editor.model.commands import Command, CommandStack


class _RecordingCommand(Command):
    """Minimal pure-Python command double tracking execute/undo calls."""

    def __init__(self, label: str, log: list[str]) -> None:
        self.description = label
        self._log = log

    def execute(self) -> None:
        self._log.append(f'exec:{self.description}')

    def undo(self) -> None:
        self._log.append(f'undo:{self.description}')


class TestExternalPlainTextDeserialization(unittest.TestCase):
    """Verify bare ``<object>`` parsing, migration, CSS stripping, and silent no-ops."""

    def test_bare_object_migrates_legacy_schema_and_strips_editor_css(self) -> None:
        """Bare ``<object>`` via ``text/plain`` migrates v0/v1 properties and strips editor CSS."""
        bare_legacy = (
            '<object class="DisplayFrame" id="df1">'
            '<property name="shadow-type">in</property>'
            '<property name="can-focus">False</property>'
            '<property name="border-width">6</property>'
            '<style>'
            '<class name="card"/>'
            '<class name="design-selected"/>'
            '<class name="design-dragging"/>'
            '<class name="accent"/>'
            '</style>'
            '<child>'
            '<object class="GtkLabel" id="lbl1">'
            '<property name="can-focus">True</property>'
            '<style>'
            '<class name="title-4"/>'
            '<class name="design-layout"/>'
            '</style>'
            '</object>'
            '</child>'
            '</object>'
        )
        parsed = deserialize_clipboard_xml(bare_legacy, is_custom_mime=False)
        self.assertIsNotNone(parsed)
        assert parsed is not None

        self.assertEqual(parsed.object_class, 'DisplayFrame')
        self.assertEqual(parsed.id, 'df1')
        self.assertNotIn('shadow-type', parsed.properties)
        self.assertNotIn('can-focus', parsed.properties)
        self.assertNotIn('border-width', parsed.properties)
        self.assertEqual(parsed.properties.get('margin-top'), '6')
        self.assertEqual(parsed.properties.get('margin-bottom'), '6')
        self.assertEqual(parsed.properties.get('margin-start'), '6')
        self.assertEqual(parsed.properties.get('margin-end'), '6')
        self.assertEqual(parsed.styles, ['card', 'accent'])
        for cls_name in EDITOR_CSS_CLASSES:
            self.assertNotIn(cls_name, parsed.styles)

        child = parsed.children[0]
        self.assertNotIn('can-focus', child.properties)
        self.assertEqual(child.styles, ['title-4'])
        for cls_name in EDITOR_CSS_CLASSES:
            self.assertNotIn(cls_name, child.styles)

    def test_older_interface_migration_leaves_destination_requires_untouched(self) -> None:
        """Migrating an older ``<interface>`` payload never mutates destination ``Document.requires``."""
        doc = Document.new_empty(child_class='GtkBox')
        doc.requires = {'gtk': '4.0'}
        before_requires = dict(doc.requires)

        old_v1_payload = (
            '<interface>'
            '<requires lib="gtk" version="4.0"/>'
            f'<requires lib="{SCHEMA_LIB}" version="1.0"/>'
            '<object class="GtkBox" id="old_box">'
            '<property name="can-focus">False</property>'
            '<child>'
            '<object class="GtkEntry" id="old_entry">'
            '<property name="can-focus">True</property>'
            '</object>'
            '</child>'
            '</object>'
            '</interface>'
        )
        parsed = deserialize_clipboard_xml(old_v1_payload, is_custom_mime=False)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertNotIn('can-focus', parsed.properties)
        self.assertNotIn('can-focus', parsed.children[0].properties)

        cloned, parent_uuid, index = plan_paste(doc, parsed, selected_uuid=doc.root.children[0].uuid)
        doc.insert_existing_child(parent_uuid, cloned, index=index)
        self.assertEqual(doc.requires, before_requires)

    def test_raw_blueprint_and_unrelated_plain_text_are_silent_noops_without_subprocess(self) -> None:
        """Raw ``.blp`` and plain text return ``None`` and never invoke ``blueprint-compiler``."""
        samples = (
            '',
            '   \t\n',
            'just some text copied from a terminal',
            'using Gtk 4.0;\n\nGtkBox {\n  orientation: vertical;\n  GtkLabel { label: "Hello"; }\n}\n',
            'template $MyWidget : Gtk.Box {}',
            '<html><body>not ui xml</body></html>',
            '<interface><unclosed',
        )
        with (
            mock.patch.object(subprocess, 'run', side_effect=AssertionError('subprocess.run forbidden')),
            mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('subprocess.Popen forbidden')),
            mock.patch.object(subprocess, 'check_output', side_effect=AssertionError('check_output forbidden')),
        ):
            for text in samples:
                self.assertIsNone(deserialize_clipboard_xml(text, is_custom_mime=False), repr(text))


class TestPayloadValidationRejections(unittest.TestCase):
    """Verify invalid custom MIME and rejected XML structures raise ``ClipboardPayloadError``."""

    def test_rejects_malformed_custom_mime_and_disallowed_constructs(self) -> None:
        """Malformed custom XML, newer schema, ``<template>``, windows, multi-object, placeholders fail."""
        bad_custom = [
            '',
            '   ',
            '<interface><broken',
            '<object class="GtkLabel"/>',
            'using Gtk 4.0; GtkLabel { label: "x"; }',
            '<div>not interface</div>',
            f'<interface><requires lib="{SCHEMA_LIB}" version="{format_schema_version(CURRENT_SCHEMA_VERSION + 1)}"/><object class="GtkLabel"/></interface>',
            f'<interface><requires lib="{SCHEMA_LIB}" version="{CURRENT_SCHEMA_VERSION}.1"/><object class="GtkLabel"/></interface>',
            f'<interface><requires lib="{SCHEMA_LIB}" version="bad"/><object class="GtkLabel"/></interface>',
            '<interface><template class="Foo" parent="GtkBox"/></interface>',
            '<template class="Foo" parent="GtkBox"/>',
            '<interface><object class="GtkBox"><child><template class="Inner" parent="GtkBox"/></child></object></interface>',
            '<interface><object class="GtkWindow"/></interface>',
            '<interface><object class="GtkApplicationWindow"/></interface>',
            '<interface><object class="AdwWindow"/></interface>',
            '<interface><object class="AdwApplicationWindow"/></interface>',
            '<interface><object class="GtkLabel"/><object class="GtkButton"/></interface>',
            '<interface/>',
            f'<interface><object class="{DESIGN_PLACEHOLDER_CLASS}"/></interface>',
            f'<interface><object class="GtkBox"><child><object class="GtkFrame"><child><object class="{DESIGN_PLACEHOLDER_CLASS}"/></child></object></child></object></interface>',
        ]
        for payload in bad_custom:
            with self.assertRaises(ClipboardPayloadError, msg=payload):
                deserialize_clipboard_xml(payload, is_custom_mime=True)

        bad_plain = [
            f'<interface><requires lib="{SCHEMA_LIB}" version="{format_schema_version(CURRENT_SCHEMA_VERSION + 1)}"/><object class="GtkLabel"/></interface>',
            '<template class="Foo" parent="GtkBox"/>',
            '<object class="GtkWindow"/>',
            '<object class="GtkBox"><child><object class="DesignPlaceholder"/></child></object>',
            '<interface><object class="GtkLabel"/><object class="GtkButton"/></interface>',
        ]
        for payload in bad_plain:
            with self.assertRaises(ClipboardPayloadError, msg=payload):
                deserialize_clipboard_xml(payload, is_custom_mime=False)


class TestCrossWindowDanglingRefs(unittest.TestCase):
    """Verify default ``plan_paste`` dangling external reference cleanup rules."""

    def test_plan_paste_defaults_to_clearing_dangling_single_id_refs_only(self) -> None:
        """Cross-window paste clears missing ``GParamObject`` refs while preserving valid refs and ``widgets``."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        doc.insert_top_level(Item(uuid='__adj_keep', object_class='GtkAdjustment', id='shared_adj'))

        incoming = Item(
            uuid='__sub',
            object_class='GtkBox',
            id='panel',
        )
        entry = Item(uuid='__e', object_class='GtkEntry', id='entry_in', parent=incoming)
        lbl = Item(
            uuid='__l',
            object_class='GtkLabel',
            parent=incoming,
            properties={
                'mnemonic-widget': 'entry_in',       # internal ref -> kept
                'adjustment': 'shared_adj',          # valid external ref -> kept
                'hadjustment': 'missing_adj',        # dangling external ref -> cleared
                'frame': 'missing_frame',            # dangling external ref -> cleared
            },
            property_attrs={'hadjustment': {'translatable': 'no'}},
        )
        hsw = Item(
            uuid='__h',
            object_class='HideSwitch',
            parent=incoming,
            properties={'widgets': 'entry_in, other_window_widget, third_widget'},
        )
        incoming.children.extend([entry, lbl, hsw])

        # Note: clear_dangling_external is NOT passed; relies on default True
        cloned, parent_uuid, _index = plan_paste(doc, incoming, selected_uuid=box.uuid)
        self.assertEqual(parent_uuid, box.uuid)

        p_lbl = cloned.children[1]
        self.assertEqual(p_lbl.properties.get('mnemonic-widget'), 'entry_in')
        self.assertEqual(p_lbl.properties.get('adjustment'), 'shared_adj')
        self.assertNotIn('hadjustment', p_lbl.properties)
        self.assertNotIn('hadjustment', p_lbl.property_attrs)
        self.assertNotIn('frame', p_lbl.properties)

        p_hsw = cloned.children[2]
        self.assertEqual(p_hsw.properties.get('widgets'), 'entry_in, other_window_widget, third_widget')

    def test_colliding_internal_ref_remapped_while_dangling_external_cleared(self) -> None:
        """Colliding internal IDs remap cleanly and dangling external refs clear simultaneously."""
        doc = Document.new_empty(child_class='GtkBox')
        box = doc.root.children[0]
        doc.add_child(box.uuid, 'GtkEntry', obj_id='entry1')

        incoming = Item(uuid='__s', object_class='GtkBox', id='sub')
        e = Item(uuid='__e', object_class='GtkEntry', id='entry1', parent=incoming)
        lbl = Item(
            uuid='__l',
            object_class='GtkLabel',
            parent=incoming,
            properties={'mnemonic-widget': 'entry1', 'buffer': 'missing_buf'},
        )
        hsw = Item(
            uuid='__h',
            object_class='HideSwitch',
            parent=incoming,
            properties={'widgets': 'entry1, missing_widget'},
        )
        incoming.children.extend([e, lbl, hsw])

        cloned, _p, _i = plan_paste(doc, incoming, selected_uuid=box.uuid)
        self.assertEqual(cloned.children[0].id, 'entry1_1')
        self.assertEqual(cloned.children[1].properties.get('mnemonic-widget'), 'entry1_1')
        self.assertNotIn('buffer', cloned.children[1].properties)
        self.assertEqual(cloned.children[2].properties.get('widgets'), 'entry1_1, missing_widget')


class TestCommandStackRecordExecuted(unittest.TestCase):
    """Verify ``CommandStack.record_executed`` appends without re-executing, caps depth, clears redo."""

    def test_record_executed_appends_caps_depth_and_clears_redo(self) -> None:
        """``record_executed`` records an already-run command, clears redo, and honors ``max_depth``."""
        log: list[str] = []
        stack = CommandStack(max_depth=2)

        c1 = _RecordingCommand('c1', log)
        c2 = _RecordingCommand('c2', log)
        c3 = _RecordingCommand('c3', log)
        c4 = _RecordingCommand('c4', log)

        stack.push(c1)
        stack.push(c2)
        stack.undo()
        self.assertTrue(stack.can_redo)
        log.clear()

        # Simulate transactional caller that already ran c3.execute()
        c3.execute()
        log.clear()
        stack.record_executed(c3)
        self.assertEqual(log, [])  # must NOT call execute() again
        self.assertFalse(stack.can_redo)
        self.assertTrue(stack.can_undo)

        # Depth cap of 2 drops oldest command when c4 is recorded
        stack.record_executed(c4)
        self.assertEqual(stack.undo(), c4)
        self.assertEqual(stack.undo(), c3)
        self.assertIsNone(stack.undo())


if __name__ == '__main__':
    unittest.main()
