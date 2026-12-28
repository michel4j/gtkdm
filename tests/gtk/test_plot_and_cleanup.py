"""Tier 2 GTK3 tests for Plot provider alignment and legacy PV mixin removal."""

from __future__ import annotations

import ast
import inspect
import os
import tempfile
import unittest
from unittest import mock

from gtkdm.channels import (
    FakeChannelFactory,
    reset_channel_factory,
    use_channel_factory,
)
from tests.gtk.harness import GtkTestCase


class TestPlotAlignmentAndCleanup(GtkTestCase):
    """Verify Plot gates on is_live_channel_factory() and legacy PV mixins are removed."""

    def tearDown(self) -> None:
        """Reset process-level Channel provider and destroy mounted windows."""
        reset_channel_factory()
        super().tearDown()

    def test_legacy_pv_mixins_and_helpers_removed_from_widgets(self) -> None:
        """ActiveMixin, AlarmMixin, ENTRY_CONVERTERS, format_pv_value, and gepics imports are gone."""
        import gtkdm.widgets as widgets_mod

        for removed in ('ActiveMixin', 'AlarmMixin', 'ENTRY_CONVERTERS', 'format_pv_value'):
            self.assertFalse(
                hasattr(widgets_mod, removed),
                f'{removed} should be removed from gtkdm.widgets',
            )

        tree = ast.parse(inspect.getsource(widgets_mod))
        top_level: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level.add(node.module.split('.')[0])
        self.assertEqual(top_level & {'gepics', 'epics'}, set())

    def test_plot_gates_live_data_on_is_live_channel_factory(self) -> None:
        """Plot skips samplers under NoOpChannel and streams live FakeChannelFactory data."""
        import gtkdm.widgets as widgets_mod
        from gtkdm.widgets import Plot

        spec_yaml = (
            'series:\n'
            '  - x-data: DEV:X\n'
            '    y-data:\n'
            '      - y: DEV:Y\n'
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            spec_path = os.path.join(tmpdir, 'plot.yml')
            with open(spec_path, 'w', encoding='utf-8') as handle:
                handle.write(spec_yaml)

            # 1. Default NoOpChannel -> no XYSampler instantiated even if edit_mode is False
            reset_channel_factory()
            with (
                mock.patch.object(widgets_mod.Manager, 'edit_mode', False),
                mock.patch.object(widgets_mod, 'XYSampler') as xy_mock,
            ):
                plot = Plot()
                plot.props.specs = spec_path
                self.mount_widget(plot)
                xy_mock.assert_not_called()

            # 2. Live Channel factory -> real event-driven XYSampler streams data & tears down cleanly
            factory = FakeChannelFactory()
            pv_x = factory.pv('DEV:X')
            pv_y = factory.pv('DEV:Y')
            with (
                mock.patch.object(widgets_mod.Manager, 'edit_mode', True),
                use_channel_factory(factory),
            ):
                plot = Plot()
                plot.props.specs = spec_path
                plot.props.sample = 0.0
                win = self.mount_widget(plot)
                self.assertEqual(len(plot.samplers), 1)
                sampler = plot.samplers[0]
                self.assertIsNone(sampler._thread)

                pv_x.emit_active(True)
                pv_y.emit_active(True)
                pv_x.emit_change(2.0)
                pv_y.emit_change(8.5)
                self.pump_events()

                line = plot.controller.plot_groups[0][0]
                self.assertEqual(list(line.get_xdata()), [2.0])
                self.assertEqual(list(line.get_ydata()), [8.5])

                win.destroy()
                self.pump_events()
                self.assertTrue(sampler.closed)
                self.assertEqual(len(pv_x._handles), 0)
                self.assertEqual(len(pv_y._handles), 0)

    def test_non_pv_navigation_and_shell_widgets_remain_functional(self) -> None:
        """DisplayButton, DisplayMenuItem, and ShellMenuItem remain intact."""
        from gtkdm.widgets import DisplayButton, DisplayMenuItem, ShellMenuItem

        for cls in (DisplayButton, DisplayMenuItem, ShellMenuItem):
            with self.subTest(widget=cls.__name__):
                win = self.mount_widget(cls(label='Test'))
                win.destroy()
                self.pump_events()


if __name__ == '__main__':
    unittest.main()
