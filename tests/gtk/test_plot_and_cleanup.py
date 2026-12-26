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
        """Plot skips XYData/StripData under NoOpChannel and creates it under a live provider."""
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

            # 1. Default NoOpChannel -> no XYData instantiated even if EDITOR is False
            reset_channel_factory()
            with (
                mock.patch.object(widgets_mod, 'EDITOR', False),
                mock.patch.object(widgets_mod, 'XYData') as xy_mock,
            ):
                plot = Plot()
                plot.props.specs = spec_path
                self.mount_widget(plot)
                xy_mock.assert_not_called()

            # 2. Live Channel factory -> XYData instantiated even if EDITOR is True
            fake_data = mock.Mock()
            with (
                mock.patch.object(widgets_mod, 'EDITOR', True),
                use_channel_factory(FakeChannelFactory()),
                mock.patch.object(widgets_mod, 'XYData', return_value=fake_data) as xy_mock,
            ):
                plot = Plot()
                plot.props.specs = spec_path
                self.mount_widget(plot)
                xy_mock.assert_called_once()
                fake_data.connect.assert_called_once()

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
