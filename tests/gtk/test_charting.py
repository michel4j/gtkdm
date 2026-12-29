"""Tier 2 GTK 4 tests for Strip Chart (gtkdm.charting) and its ColumnView Table/Form (gtkdm.gui)."""

from __future__ import annotations

import os
import unittest

from gtkdm.channels import FakeChannelFactory, reset_channel_factory, use_channel_factory
from tests.gtk.harness import GtkTestCase


class TestChartingAndGuiGtk4(GtkTestCase):
    """Verify GTK 4 ColumnView Table, Form, ChartConfig, LegendItem, and ChartWindow."""

    def test_column_view_table_add_get_and_remove_selected(self) -> None:
        """ChartConfigTable backed by Gtk.ColumnView stores, returns, and deletes rows."""
        from gi.repository import Gtk
        from gtkdm.charting import ChartConfigTable

        view = Gtk.ColumnView()
        table = ChartConfigTable(view)
        self.mount_widget(view)

        table.add_items([
            {'name': 'SIM:A', 'show': True, 'color': '#ff0000', 'ymin': 0.0, 'ymax': 10.0, 'log': False, 'units': 'mA', 'comments': 'A'},
            {'name': 'SIM:B', 'show': False, 'color': '#00ff00', 'ymin': -1.0, 'ymax': 1.0, 'log': True, 'units': 'V', 'comments': 'B'},
        ])
        self.pump_events()

        self.assertEqual(table.size(), 2)
        items = table.get_items()
        self.assertEqual([r['name'] for r in items], ['SIM:A', 'SIM:B'])

        table.selection.set_selected(0)
        self.assertTrue(table.remove_selected())
        self.assertEqual(table.size(), 1)
        self.assertEqual(table.get_items()[0]['name'], 'SIM:B')

    def test_chart_config_template_and_form_round_trip(self) -> None:
        """ChartConfig GTK 4 template loads cleanly and ConfigForm reads/writes all field types."""
        from gtkdm.charting import ChartConfig, ConfigForm

        win = ChartConfig()
        self._windows.append(win)
        form = ConfigForm(win)
        form.set_values(
            period=120.0,
            samples=3600,
            refresh_freq=2.0,
            sample_freq=5.0,
            line_width=1.5,
            x_grid=True,
            y_grid=False,
            dark=True,
        )
        vals = form.get_values()
        self.assertEqual(vals['period'], 120.0)
        self.assertEqual(vals['samples'], 3600)
        self.assertEqual(vals['refresh_freq'], 2.0)
        self.assertEqual(vals['sample_freq'], 5.0)
        self.assertEqual(vals['line_width'], 1.5)
        self.assertTrue(vals['x_grid'])
        self.assertFalse(vals['y_grid'])
        self.assertTrue(vals['dark'])

    def test_gui_validators_and_pruned_api(self) -> None:
        """Validator clamping/defaults work and unused generic gui.py machinery is removed."""
        from gtkdm import charting, gui

        v_float = gui.Validator.Float(lo=0.1, hi=10.0, default=1.0, fmt='{:0.1f}')
        self.assertEqual(v_float.clean('2.5'), 2.5)
        self.assertEqual(v_float.clean(-5.0), 0.1)
        self.assertEqual(v_float.clean(99.0), 10.0)
        self.assertEqual(v_float.clean('bad'), 1.0)
        self.assertEqual(v_float.format(2.5), '2.5')

        v_int = gui.Validator.Int(lo=1, hi=100, default=10)
        self.assertEqual(v_int.clean('42'), 42)
        self.assertEqual(v_int.clean(0), 1)
        self.assertEqual(v_int.clean(500), 100)
        self.assertEqual(v_int.clean('nope'), 10)
        self.assertEqual(v_int.format(42), '42')

        v_bool = gui.Validator.Bool(default=True)
        self.assertTrue(v_bool.clean(1))
        self.assertFalse(v_bool.clean(0))
        self.assertEqual(v_bool.format(True), '1')
        self.assertEqual(v_bool.format(False), '0')

        self.assertFalse(hasattr(gui, 'DATA_TYPES'))
        for removed in ('String', 'Slug', 'Enum', 'Value', 'Pass'):
            self.assertFalse(hasattr(gui.Validator, removed))
        for removed in ('ICON', 'INT'):
            self.assertFalse(hasattr(gui.ColumnType, removed))
        for removed in ('TEXT', 'CHOICES'):
            self.assertFalse(hasattr(gui.FieldType, removed))
        for removed in ('monitor_changes', 'get_defaults'):
            self.assertFalse(hasattr(gui.Form, removed))
        for removed in ('set_validator', 'default', 'start_monitor', 'monitor_paused', 'send_change'):
            self.assertFalse(hasattr(gui.FormField, removed))
        for removed in ('parent', 'sortable', 'flat', 'single_click'):
            self.assertFalse(hasattr(charting.ChartConfigTable, removed))

    def test_legend_item_select_and_middle_click_copy(self) -> None:
        """LegendItem toggles selected CSS class and copies PV name on middle-click."""
        from gtkdm.charting import LegendItem

        copied: list[str] = []
        item = LegendItem('SIM:CUR', color='#1f77b4', units='mA', on_copy=copied.append)
        self.mount_widget(item)

        item.select(True)
        self.assertTrue(item.label.has_css_class('selected'))
        item.select(False)
        self.assertFalse(item.label.has_css_class('selected'))

        item._copy_gesture.emit('pressed', 1, 0.0, 0.0)
        self.assertEqual(copied, ['SIM:CUR'])

    def test_legacy_charting_helpers_removed(self) -> None:
        """Legacy spec and margin helpers live in gtkdm.charts, not gtkdm.charting."""
        from gtkdm import charting

        for removed in ('stp_to_spec', 'plt_to_spec', 'standard_margins', 'stack_margins', 'get_margins'):
            self.assertFalse(
                hasattr(charting, removed),
                f'{removed} should be removed from gtkdm.charting',
            )

    def test_chart_window_loads_stp_spec_and_opens_configure(self) -> None:
        """ChartWindow renders examples/strip.stp with live StripSampler and tears down cleanly."""
        from gtkdm import charting, charts

        stp_path = os.path.abspath('examples/strip.stp')
        spec = charts.load_stp_spec(stp_path)
        self.assertGreater(len(spec.plots), 0)

        factory = FakeChannelFactory()
        first_pv_name = spec.plots[0].name
        first_pv = factory.pv(first_pv_name)
        first_pv.emit_active(True)
        first_pv.emit_change(42.5)

        try:
            with use_channel_factory(factory):
                from gi.repository import Gtk
                from gtkdm.theme import ThemeSwitcher

                win = charting.ChartWindow(title='strip.stp')
                self._windows.append(win)
                self.assertEqual(win._window_title.get_title(), 'GtkDM Chart')
                self.assertEqual(win._window_title.get_subtitle(), 'strip.stp')
                self.assertFalse(win.has_css_class('gtkdm'))
                self.assertIsInstance(win.menu_button.get_popover(), Gtk.PopoverMenu)
                self.assertIsInstance(win.theme_switcher, ThemeSwitcher)
                self.assertIsNotNone(win.lookup_action('about'))
                self.assertIsNotNone(win.lookup_action('close'))
                win.setup_chart(spec)
                win.present()
                self.pump_events()

                self.assertEqual(len(win.controller.lines), len(spec.plots))
                self.assertEqual(len(win.labels), len(spec.plots))
                self.assertIn('Pause', win.toolbar.widgets)

                sampler = win.sampler
                self.assertIsNotNone(sampler)
                sampler.sample_data()
                sampler.request_refresh()
                self.pump_events()

                self.assertTrue(win.activated)
                self.assertIn('42.5', win.labels[0].value.get_text())

                # Exercise auto_scale, stack, and reset through ChartWindow shell
                win.auto_scale(2.0)
                win.stack()
                win.reset()
                self.pump_events()

                cfg_win, cfg_table, _cfg_form = win.configure()
                self._windows.append(cfg_win)
                self.pump_events()
                self.assertEqual(cfg_table.size(), len(spec.plots))

                win.on_close(None)
                self.pump_events()
                self.assertTrue(sampler.closed)
                self.assertEqual(len(first_pv._handles), 0)
        finally:
            reset_channel_factory()

    def test_chart_manager_find_chart_uses_shared_loader(self) -> None:
        """ChartManager.find_chart honors root_path sequences and returns normalized paths."""
        import tempfile
        from gtkdm import charting

        with tempfile.TemporaryDirectory() as tmpdir:
            dir_a = os.path.join(tmpdir, 'a')
            dir_b = os.path.join(tmpdir, 'b')
            os.makedirs(dir_a)
            os.makedirs(dir_b)
            chart_file = os.path.join(dir_b, 'trend.stp')
            with open(chart_file, 'w', encoding='utf-8') as handle:
                handle.write('')

            mgr = charting.ChartManager()
            mgr.search_paths = []
            found = mgr.find_chart('trend.stp', root_path=[dir_a, dir_b])
            self.assertEqual(found, os.path.abspath(chart_file))
            self.assertIsNone(mgr.find_chart('missing.stp', root_path=[dir_a, dir_b]))


if __name__ == '__main__':
    unittest.main()
