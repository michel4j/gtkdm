"""Tier 2 GTK 4 tests for DisplayManager, DisplayWindow, Layout, and DisplayFrame."""

from __future__ import annotations

import os
import signal
import tempfile
import unittest
from unittest import mock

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
        self._orig_edit_mode = widgets_mod.Manager.edit_mode
        self._orig_registry = dict(widgets_mod.Manager.registry)
        self._orig_main = widgets_mod.Manager.main_window
        self._orig_macros = dict(widgets_mod.Manager.macros)
        widgets_mod.Manager.set_edit_mode(False)
        widgets_mod.Manager.registry.clear()
        widgets_mod.Manager.main_window = None
        widgets_mod.Manager.macros = {}

    def tearDown(self) -> None:
        for win in list(self._widgets.Manager.registry.values()):
            win.destroy()
        if self._widgets.Manager.main_window is not None:
            self._widgets.Manager.main_window.destroy()
        self.pump_events()
        self._widgets.Manager.set_edit_mode(self._orig_edit_mode)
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

            from gi.repository import Adw, Gtk
            from gtkdm.theme import ThemeSwitcher

            win = self._widgets.Manager.main_window
            self.assertIsInstance(win, self._widgets.DisplayWindow)
            self.assertIsInstance(win, Adw.ApplicationWindow)
            self.assertEqual(win.get_title(), 'Beamline SIM1')
            self.assertEqual(win._window_title.get_title(), 'GtkDM - Beamline SIM1')
            self.assertEqual(win._window_title.get_subtitle(), 'parent.ui')
            self.assertFalse(win.has_css_class('gtkdm'))
            self.assertTrue(win._content_box.has_css_class('gtkdm'))
            self.assertIsInstance(win.menu_button.get_popover(), Gtk.PopoverMenu)
            self.assertIsInstance(win.theme_switcher, ThemeSwitcher)
            for action_name in ('edit', 'reload', 'about', 'close'):
                self.assertIsNotNone(win.lookup_action(action_name))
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

    def test_sigusr1_present_handler_marshals_to_glib_main_loop(self) -> None:
        """present_handler schedules present() via GLib.idle_add and returns SOURCE_REMOVE."""
        mgr = self._widgets.DisplayManager()
        fake_win = mock.Mock()
        mgr.main_window = fake_win

        with mock.patch.object(self._widgets.GLib, 'idle_add') as idle_mock:
            mgr.present_handler(signal.SIGUSR1, None)
            idle_mock.assert_called_once_with(mgr.present)

        result = mgr.present()
        fake_win.present.assert_called_once_with()
        self.assertEqual(result, self._widgets.GLib.SOURCE_REMOVE)

    def test_detached_monitor_launches_subprocess_and_stops_cleanly(self) -> None:
        """manage_externals launches queued Detached Displays and stop() exits promptly."""
        mgr = self._widgets.DisplayManager()
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None

        with mock.patch.object(self._widgets.subprocess, 'Popen', return_value=fake_proc) as popen_mock:
            mgr.start()
            try:
                mgr.detach_queue.put(('k1', ['gtkdm', '/tmp/a.ui']))
                # Wait briefly for worker to consume the queued item
                import time
                deadline = time.monotonic() + 1.0
                while 'k1' not in mgr.detached and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIn('k1', mgr.detached)
                popen_mock.assert_called_once()
            finally:
                mgr.stop(timeout=1.0)
            self.assertIsNone(mgr._monitor_thread)
            self.assertFalse(mgr._started)

    def test_edit_mode_suppresses_display_button_launch(self) -> None:
        """DisplayButton ignores clicks when Manager.edit_mode is True."""
        with tempfile.TemporaryDirectory() as tmpdir:
            target_ui = os.path.join(tmpdir, 'target.ui')
            _write_gtk4_ui(target_ui, '      <object class="GtkLabel" id="lbl"/>')

            btn = self._widgets.DisplayButton()
            btn.props.display = target_ui
            self._widgets.Manager.set_edit_mode(True)
            btn.on_clicked(btn)
            self.assertEqual(len(self._widgets.Manager.registry), 0)

            self._widgets.Manager.set_edit_mode(False)
            btn.on_clicked(btn)
            self.pump_events()
            self.assertEqual(len(self._widgets.Manager.registry), 1)

    def test_display_window_reload_and_theme_switcher_sync(self) -> None:
        """Reload replaces display_content cleanly and ThemeSwitcher syncs across windows."""
        from gi.repository import Adw

        style_manager = Adw.StyleManager.get_default()
        orig_scheme = style_manager.get_color_scheme()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                ui_a = os.path.join(tmpdir, 'a.ui')
                ui_b = os.path.join(tmpdir, 'b.ui')
                _write_gtk4_ui(ui_a, '      <object class="GtkLabel" id="lbl"><property name="label">V1</property></object>')
                _write_gtk4_ui(ui_b, '      <object class="GtkLabel" id="lbl"><property name="label">B</property></object>')

                self._widgets.Manager.show_display(ui_a, main=True)
                self._widgets.Manager.show_display(ui_b)
                self.pump_events()

                win_a = self._widgets.Manager.main_window
                win_b = next(iter(self._widgets.Manager.registry.values()))
                self.assertEqual(win_a.builder.get_object('lbl').get_label(), 'V1')

                # Update file on disk and trigger reload action
                _write_gtk4_ui(ui_a, '      <object class="GtkLabel" id="lbl"><property name="label">V2</property></object>')
                win_a.activate_action('win.reload', None)
                self.pump_events()
                self.assertEqual(win_a.props.display_content.get_label(), 'V2')

                # ThemeSwitcher in win_a updates Adw.StyleManager and syncs win_b
                win_a.theme_switcher.dark.set_active(True)
                self.pump_events()
                self.assertEqual(style_manager.get_color_scheme(), Adw.ColorScheme.FORCE_DARK)
                self.assertTrue(win_b.theme_switcher.dark.get_active())

                win_b.theme_switcher.light.set_active(True)
                self.pump_events()
                self.assertEqual(style_manager.get_color_scheme(), Adw.ColorScheme.FORCE_LIGHT)
                self.assertTrue(win_a.theme_switcher.light.get_active())

                win_a.theme_switcher.system.set_active(True)
                self.pump_events()
                self.assertEqual(style_manager.get_color_scheme(), Adw.ColorScheme.DEFAULT)
                self.assertTrue(win_b.theme_switcher.system.get_active())
        finally:
            style_manager.set_color_scheme(orig_scheme)

    def test_entry_widgets_focusable_and_editable_in_legacy_displays_at_runtime(self) -> None:
        """Entry widgets in top-level and embedded displays can focus/edit even with legacy can-focus=False."""
        from gtkdm.channels import ChannelMetadata, FakeChannelFactory, reset_channel_factory

        factory = FakeChannelFactory()
        from gtkdm import channels

        channels.set_channel_factory(factory)
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                child_ui = os.path.join(tmpdir, 'child.ui')
                parent_ui = os.path.join(tmpdir, 'parent.ui')

                _write_gtk4_ui(
                    child_ui,
                    '      <object class="GtkBox">\n'
                    '        <property name="can-focus">False</property>\n'
                    '        <child>\n'
                    '          <object class="TextEntryMonitor" id="embedded_tem">\n'
                    '            <property name="can-focus">False</property>\n'
                    '            <property name="tgt-channel">SIM:TGT</property>\n'
                    '            <property name="fbk-channel">SIM:FBK</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>',
                )
                # Write parent with legacy can-focus=False on GtkWindow and containers
                parent_xml = (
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
                    '          <object class="TextControl" id="tc_edit">\n'
                    '            <property name="can-focus">False</property>\n'
                    '            <property name="channel">SIM:EDIT</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="TextControl" id="tc_ro">\n'
                    '            <property name="channel">SIM:RO</property>\n'
                    '            <property name="editable">False</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="GtkEntry" id="plain_entry"/>\n'
                    '        </child>\n'
                    '        <child>\n'
                    '          <object class="DisplayFrame" id="sub_frame">\n'
                    '            <property name="can-focus">False</property>\n'
                    '            <property name="display">child.ui</property>\n'
                    '          </object>\n'
                    '        </child>\n'
                    '      </object>\n'
                    '    </child>\n'
                    '  </object>\n'
                    '</interface>\n'
                )
                with open(parent_ui, 'w', encoding='utf-8') as handle:
                    handle.write(parent_xml)

                self._widgets.Manager.show_display(parent_ui, main=True)
                self.pump_events()

                for pv in list(factory._pvs.values()):
                    pv.emit_active(True, metadata=ChannelMetadata(data_type='double', precision=2))
                    pv.emit_change(1.5)
                self.pump_events()

                win = self._widgets.Manager.main_window
                self.assertTrue(win.get_can_focus())

                tc_edit = win.builder.get_object('tc_edit')
                self.assertTrue(tc_edit.entry.get_editable())
                self.assertTrue(tc_edit.entry.grab_focus())

                tc_ro = win.builder.get_object('tc_ro')
                self.assertFalse(tc_ro.entry.get_editable())
                self.assertFalse(tc_ro.entry.grab_focus())

                plain_entry = win.builder.get_object('plain_entry')
                self.assertTrue(plain_entry.get_editable())
                self.assertTrue(plain_entry.grab_focus())

                frame = win.builder.get_object('sub_frame')
                embedded_tem = frame.get_child().get_first_child()
                self.assertIsInstance(embedded_tem, self._widgets.TextEntryMonitor)
                self.assertEqual(embedded_tem.target_channel, 'SIM:TGT')
                self.assertEqual(embedded_tem.feedback_channel, 'SIM:FBK')
                self.assertTrue(embedded_tem.entries['target'].get_editable())
                self.assertTrue(embedded_tem.entries['target'].grab_focus())
                self.assertFalse(embedded_tem.entries['feedback'].get_editable())
                self.assertFalse(embedded_tem.entries['feedback'].grab_focus())
        finally:
            reset_channel_factory()


if __name__ == '__main__':
    unittest.main()
