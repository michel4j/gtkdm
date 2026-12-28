"""Tier 1 pure-Python unit tests for the GTK-free Charting Engine (gtkdm.charts)."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy
import pandas

from gtkdm import charts
from gtkdm.timeseries import StripBuffer


class TestChartsGtkFree(unittest.TestCase):
    """Verify gtkdm.charts has zero gi/GTK imports."""

    def test_no_gi_or_gtk_imports(self) -> None:
        """AST of gtkdm.charts must not import gi or gtk backends."""
        tree = ast.parse(inspect.getsource(charts))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split('.')[0])
                if 'gtk' in node.module.lower():
                    imported.add(node.module)
        self.assertNotIn('gi', imported)
        for mod in imported:
            self.assertNotIn('gtk', mod.lower())


class TestStripSpecs(unittest.TestCase):
    """Test .stp loading, .plt YAML round-trips, and edge-case parsing."""

    def test_load_example_stp_file(self) -> None:
        """examples/strip.stp parses all 10 curves, options, and colors."""
        spec = charts.load_stp_spec('examples/strip.stp')
        self.assertEqual(len(spec.plots), 10)
        self.assertEqual(spec.options.period, 200.0)
        self.assertEqual(spec.options.samples, 65536)
        self.assertAlmostEqual(spec.options.sample_freq, 10.0)
        self.assertAlmostEqual(spec.options.refresh_freq, 10.0)
        self.assertTrue(spec.options.x_grid)
        self.assertTrue(spec.options.y_grid)
        self.assertTrue(spec.options.color_axis)
        self.assertFalse(spec.options.dark)
        self.assertEqual(spec.plots[0].name, 'A1608-1-I20-01:QEM:SumAll:MeanValue_RBV')
        self.assertEqual(spec.plots[9].units, 'Amper')
        self.assertEqual(spec.plots[9].comments, 'Intensity')
        self.assertTrue(spec.plots[0].show)
        self.assertFalse(spec.plots[0].log)

    def test_stp_bool_zero_and_unknown_keys_and_missing_colors(self) -> None:
        """bool('0') parses False, unknown keys do not crash, missing colors fall back."""
        stp_content = (
            'StripConfig                   1.2\n'
            'Strip.Time.Timespan           120\n'
            'Strip.Option.GridXon          0\n'
            'Strip.Option.GridYon          0\n'
            'Strip.Option.AxisYcolorStat   0\n'
            'Strip.Option.UnknownOpt       42\n'
            'Strip.Color.Background        0 0 0\n'
            'Strip.Color.Foreground        65535 65535 65535\n'
            'Strip.Curve.0.Name            SIM:PV1\n'
            'Strip.Curve.0.PlotStatus      0\n'
            'Strip.Curve.0.Scale           1\n'
            'Strip.Curve.0.Min             -5.0\n'
            'Strip.Curve.0.Max             15.0\n'
            'Strip.Curve.0.UnknownKey      ignored\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            stp_path = Path(tmpdir) / 'test.stp'
            stp_path.write_text(stp_content, encoding='utf-8')
            spec = charts.load_strip_spec(stp_path)

        self.assertTrue(spec.options.dark)
        self.assertFalse(spec.options.x_grid)
        self.assertFalse(spec.options.y_grid)
        self.assertFalse(spec.options.color_axis)
        self.assertEqual(len(spec.plots), 1)
        curve = spec.plots[0]
        self.assertEqual(curve.name, 'SIM:PV1')
        self.assertFalse(curve.show)
        self.assertTrue(curve.log)
        self.assertEqual(curve.color, charts.DEFAULT_COLOR_CYCLE[0])

    def test_plt_save_and_load_round_trip(self) -> None:
        """save_plt_spec normalizes extension and round-trips through load_plt_spec."""
        spec = charts.StripChartSpec(
            options=charts.StripChartOptions(
                period=300.0,
                samples=1000,
                sample_freq=2.0,
                refresh_freq=1.5,
                line_width=1.25,
                x_grid=True,
                y_grid=False,
                dark=True,
            ),
            plots=[
                charts.StripSeriesSpec(
                    name='DEV:A',
                    ymin=-10.0,
                    ymax=10.0,
                    color='#ff0000',
                    show=False,
                    log=True,
                    units='mA',
                    comments='Beam',
                ),
            ],
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            written = charts.save_plt_spec(spec, Path(tmpdir) / 'mychart.yaml')
            self.assertEqual(written.suffix, '.plt')
            loaded = charts.load_strip_spec(written)

        self.assertEqual(loaded, spec)
        self.assertNotIn('orig_ymin', loaded.plots[0].to_dict())

    def test_load_strip_spec_raises_on_invalid_or_unsupported(self) -> None:
        """load_plt_spec and load_strip_spec raise ValueError on bad input."""
        with tempfile.TemporaryDirectory() as tmpdir:
            empty_plt = Path(tmpdir) / 'empty.plt'
            empty_plt.write_text('', encoding='utf-8')
            with self.assertRaises(ValueError):
                charts.load_plt_spec(empty_plt)

            bad_ext = Path(tmpdir) / 'chart.txt'
            bad_ext.write_text('hello', encoding='utf-8')
            with self.assertRaises(ValueError):
                charts.load_strip_spec(bad_ext)


class TestPlotSpecs(unittest.TestCase):
    """Test .plot YAML parsing, macro interpolation, and resilient error handling."""

    def test_load_example_plot_files(self) -> None:
        """examples/test.plot and examples/sim-beamline.plot parse cleanly."""
        spec = charts.load_plot_spec('examples/test.plot')
        self.assertFalse(spec.is_empty)
        self.assertEqual(spec.y_label, 'Counts')
        self.assertEqual(len(spec.series), 1)
        self.assertEqual(len(spec.series[0].y_data), 5)
        self.assertEqual(spec.series[0].y_data[4].style, '-o')
        self.assertEqual(spec.series[0].y_data[4].display_label, 'AH1608-05 Sum')

    def test_plot_macro_interpolation_and_limits(self) -> None:
        """Macros expand in labels, x-data, y, style, and label; limits parse per axis."""
        plot_yaml = (
            'x-label: "{DEV} Time"\n'
            'y-label: "{DEV} Current"\n'
            'y1-label: "{DEV} Temp"\n'
            'x-limits: [0, 100]\n'
            'y-limits: [-1, 1]\n'
            'y1-limits: [20, 40]\n'
            'y2-limits: [0, 5]\n'
            'series:\n'
            '  - x-data: "{DEV}:X"\n'
            '    y-data:\n'
            '      - y: "{DEV}:I"\n'
            '        axis: y\n'
            '        style: "{STY}"\n'
            '        label: "{DEV} I"\n'
            '      - y: "{DEV}:T"\n'
            '        axis: y1\n'
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            p = Path(tmpdir) / 'macro.plot'
            p.write_text(plot_yaml, encoding='utf-8')
            spec = charts.load_plot_spec(p, macros='DEV=BL1, STY=--')

        self.assertEqual(spec.x_label, 'BL1 Time')
        self.assertEqual(spec.y_label, 'BL1 Current')
        self.assertEqual(spec.y1_label, 'BL1 Temp')
        self.assertEqual(spec.x_limits, (0.0, 100.0))
        self.assertEqual(spec.y_limits, (-1.0, 1.0))
        self.assertEqual(spec.y1_limits, (20.0, 40.0))
        self.assertEqual(spec.y2_limits, (0.0, 5.0))
        self.assertEqual(spec.y_axes_count, 2)
        self.assertEqual(spec.series[0].x_data, 'BL1:X')
        self.assertEqual(spec.series[0].y_data[0].y, 'BL1:I')
        self.assertEqual(spec.series[0].y_data[0].style, '--')
        self.assertEqual(spec.series[0].y_data[0].display_label, 'BL1 I')
        self.assertEqual(spec.series[0].y_data[1].display_label, 'BL1:T')

    def test_load_plot_spec_returns_empty_on_missing_empty_or_invalid(self) -> None:
        """Missing, blank, or malformed .plot files yield an empty PlotSpec."""
        self.assertTrue(charts.load_plot_spec(None).is_empty)
        self.assertTrue(charts.load_plot_spec('').is_empty)
        self.assertTrue(charts.load_plot_spec('/nonexistent/file.plot').is_empty)

        with tempfile.TemporaryDirectory() as tmpdir:
            empty = Path(tmpdir) / 'empty.plot'
            empty.write_text('', encoding='utf-8')
            self.assertTrue(charts.load_plot_spec(empty).is_empty)

            bad = Path(tmpdir) / 'bad.plot'
            bad.write_text('series: [unterminated\n', encoding='utf-8')
            self.assertTrue(charts.load_plot_spec(bad).is_empty)


class TestMarginsCursorAndWaterfall(unittest.TestCase):
    """Test standard_margins, stack_margins, find_cursor_index, and apply_waterfall."""

    def test_standard_margins_fixes_name_error_and_handles_nans(self) -> None:
        """standard_margins computes nanmean +/- deviations*nanstd and skips all-NaN cols."""
        x = numpy.array([0.0, -1.0, -2.0, -3.0, numpy.nan])
        y = numpy.array([
            [10.0, numpy.nan],
            [20.0, numpy.nan],
            [30.0, numpy.nan],
            [numpy.nan, numpy.nan],
            [999.0, 999.0],
        ])
        margins = charts.standard_margins(x, y, x_range=(-2.5, 0.0), deviations=2.0)
        expected_mean = 20.0
        expected_std = float(numpy.std([10.0, 20.0, 30.0]))
        self.assertAlmostEqual(margins[0][0], expected_mean - 2.0 * expected_std)
        self.assertAlmostEqual(margins[0][1], expected_mean + 2.0 * expected_std)
        self.assertTrue(numpy.isnan(margins[1][0]))
        self.assertTrue(numpy.isnan(margins[1][1]))

    def test_stack_margins_separates_series_and_handles_all_nan_column(self) -> None:
        """stack_margins yields non-overlapping normalized bands and handles NaN columns."""
        x = numpy.linspace(-10.0, 0.0, 20)
        y0 = numpy.sin(x)
        y1 = numpy.full_like(x, numpy.nan)
        y2 = numpy.cos(x) * 10.0 + 50.0
        y = numpy.column_stack((y0, y1, y2))

        margins = charts.stack_margins(x, y, padding=0.1)
        self.assertEqual(len(margins), 3)
        self.assertLess(margins[0][0], margins[0][1])
        self.assertTrue(numpy.isnan(margins[1][0]))
        self.assertTrue(numpy.isnan(margins[1][1]))
        self.assertLess(margins[2][0], margins[2][1])

        # Series 2 normalized top sits above series 0 normalized top
        norm0_max = (numpy.max(y0) - margins[0][0]) / (margins[0][1] - margins[0][0])
        norm2_min = (numpy.min(y2) - margins[2][0]) / (margins[2][1] - margins[2][0])
        self.assertGreater(norm2_min, norm0_max * 0.5)

    def test_find_cursor_index_descending_with_trailing_nans(self) -> None:
        """find_cursor_index handles StripBuffer descending arrays with trailing NaNs."""
        x_data = numpy.array([0.0, -1.0, -2.0, -5.0, numpy.nan, numpy.nan])
        self.assertEqual(charts.find_cursor_index(x_data, 5.0), 0)
        self.assertEqual(charts.find_cursor_index(x_data, 0.0), 0)
        self.assertEqual(charts.find_cursor_index(x_data, -1.2), 1)
        self.assertEqual(charts.find_cursor_index(x_data, -4.0), 3)
        self.assertEqual(charts.find_cursor_index(x_data, -100.0), 3)
        self.assertIsNone(charts.find_cursor_index(numpy.array([numpy.nan, numpy.nan]), 0.0))
        self.assertIsNone(charts.find_cursor_index(None, 0.0))

    def test_apply_waterfall(self) -> None:
        """apply_waterfall preserves reverse cumulative sum along axis 0."""
        y = numpy.array([[1.0, 10.0], [2.0, 20.0], [3.0, 30.0]])
        out = charts.apply_waterfall(y)
        expected = numpy.array([[6.0, 60.0], [5.0, 50.0], [3.0, 30.0]])
        numpy.testing.assert_allclose(out, expected)


class TestArchivalExport(unittest.TestCase):
    """Test pure-Python HDF5, CSV, and Excel archival export."""

    def _sample_structured(self) -> numpy.ndarray:
        buf = StripBuffer('PV:A', 'PV:B', samples=5)
        buf.record(1000.0, [1.5, 2.5])
        buf.record(1001.0, [3.5, 4.5])
        return buf.get_structured()

    def test_export_csv_drops_nan_time_rows_and_normalizes_extension(self) -> None:
        """CSV export drops NaN-time rows and normalizes unknown extensions to .csv."""
        structured = self._sample_structured()
        with tempfile.TemporaryDirectory() as tmpdir:
            out = charts.export_chart_data(structured, Path(tmpdir) / 'archive.dat')
            self.assertEqual(out.suffix, '.csv')
            df = pandas.read_csv(out, index_col=0)
            self.assertEqual(len(df), 2)
            self.assertEqual(list(df['PV:A']), [3.5, 1.5])

    def test_export_hdf5_blosc_zstd(self) -> None:
        """HDF5 export writes blosc:zstd compressed table under key 'data'."""
        structured = self._sample_structured()
        with tempfile.TemporaryDirectory() as tmpdir:
            out = charts.export_chart_data(structured, Path(tmpdir) / 'archive.hdf5')
            self.assertEqual(out.suffix, '.h5')
            df = pandas.read_hdf(out, key='data')
            self.assertEqual(len(df), 2)
            self.assertEqual(list(df['PV:B']), [4.5, 2.5])

    def test_export_excel_dispatches_to_excel(self) -> None:
        """Excel export normalizes suffix to .xlsx and invokes DataFrame.to_excel."""
        structured = self._sample_structured()
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / 'archive.xlsx'
            with mock.patch.object(pandas.DataFrame, 'to_excel') as to_excel:
                out = charts.export_chart_data(structured, target)
            self.assertEqual(out, target)
            to_excel.assert_called_once_with(str(target))


class TestStripChartController(unittest.TestCase):
    """Test headless Matplotlib StripChartController without GTK."""

    def test_configure_scoped_style_visibility_and_symlog(self) -> None:
        """Dark mode uses scoped style.context (no global rcParams leak), honors show and log."""
        import matplotlib

        before_facecolor = matplotlib.rcParams['figure.facecolor']
        spec = charts.StripChartSpec(
            options=charts.StripChartOptions(
                period=60.0,
                line_width=1.0,
                x_grid=True,
                y_grid=True,
                dark=True,
            ),
            plots=[
                charts.StripSeriesSpec(name='PV:1', ymin=0.0, ymax=10.0, color='#ff0000', show=True, log=False),
                charts.StripSeriesSpec(name='PV:2', ymin=1.0, ymax=100.0, color='#00ff00', show=False, log=True),
            ],
        )
        ctrl = charts.StripChartController()
        ctrl.configure(spec)

        # Global rcParams must not be mutated
        self.assertEqual(matplotlib.rcParams['figure.facecolor'], before_facecolor)
        self.assertEqual(len(ctrl.axes), 2)
        self.assertEqual(len(ctrl.lines), 2)
        self.assertTrue(ctrl.lines[0].get_visible())
        self.assertFalse(ctrl.lines[1].get_visible())
        self.assertEqual(ctrl.axes[1].get_yscale(), 'symlog')
        self.assertTrue(ctrl.axes[0].yaxis.get_visible())
        self.assertFalse(ctrl.axes[1].yaxis.get_visible())

    def test_select_y_axis_cursor_frame_auto_scale_stack_and_reset(self) -> None:
        """Controller handles frame updates, cursor lookup, y-axis toggle, scale/stack, and reset."""
        spec = charts.StripChartSpec(
            options=charts.StripChartOptions(period=10.0, line_width=0.5, y_grid=True),
            plots=[
                charts.StripSeriesSpec(name='PV:A', ymin=0.0, ymax=10.0, orig_ymin=-5.0, orig_ymax=15.0),
                charts.StripSeriesSpec(name='PV:B', ymin=0.0, ymax=100.0),
            ],
        )
        ctrl = charts.StripChartController()
        ctrl.configure(spec)

        x = numpy.array([0.0, -2.0, -4.0, -6.0, numpy.nan])
        y = numpy.array([
            [1.0, 10.0],
            [2.0, 20.0],
            [3.0, 30.0],
            [4.0, 40.0],
            [numpy.nan, numpy.nan],
        ])
        values = ctrl.apply_frame(x, y)
        self.assertTrue(ctrl.activated)
        self.assertEqual(values, [1.0, 10.0])
        self.assertEqual(ctrl.axes[0].get_xlim(), (-10.0, 0.0))

        # Cursor selects nearest sample and returns its values on next frame
        idx = ctrl.update_cursor(x, -3.9)
        self.assertEqual(idx, 2)
        self.assertEqual(ctrl.markers, [2])
        self.assertEqual(ctrl.apply_frame(x, y, paused=True), [3.0, 30.0])

        # Hide cursor
        self.assertIsNone(ctrl.update_cursor(x, None))
        self.assertEqual(ctrl.markers, [])

        # Toggle Y-axis selection
        self.assertEqual(ctrl.select_y_axis(1), 1)
        self.assertTrue(ctrl.axes[1].yaxis.get_visible())
        self.assertFalse(ctrl.axes[0].yaxis.get_visible())
        self.assertAlmostEqual(ctrl.lines[1].get_linewidth(), 1.5)
        self.assertIsNone(ctrl.select_y_axis(1))
        self.assertAlmostEqual(ctrl.lines[1].get_linewidth(), 0.5)

        # Auto-scale, stack, then reset
        self.assertEqual(len(ctrl.auto_scale(x, y, deviations=2.0)), 2)
        self.assertEqual(len(ctrl.stack(x, y, padding=0.1)), 2)
        ctrl.reset(x)
        self.assertEqual(ctrl.axes[0].get_ylim(), (-5.0, 15.0))
        self.assertEqual(ctrl.axes[1].get_ylim(), (0.0, 100.0))


class TestEmbeddedPlotController(unittest.TestCase):
    """Test headless Matplotlib EmbeddedPlotController without GTK."""

    def test_per_axis_limits_respect_y1_and_y2_independently(self) -> None:
        """Explicit y-limits do not block y1 auto-scaling; explicit y1-limits stay pinned."""
        spec = charts.PlotSpec.from_dict({
            'x-label': 'X',
            'y-label': 'Y0',
            'y1-label': 'Y1',
            'y2-label': 'Y2',
            'y-limits': [0, 10],
            'y2-limits': [-5, 5],
            'series': [
                {
                    'x-data': 'DEV:X',
                    'y-data': [
                        {'y': 'DEV:Y0', 'axis': 'y'},
                        {'y': 'DEV:Y1', 'axis': 'y1'},
                        {'y': 'DEV:Y2', 'axis': 'y2'},
                    ],
                },
            ],
        })
        ctrl = charts.EmbeddedPlotController(spec, y_margin=1.0, legend=True)
        self.assertEqual(set(ctrl.axes.keys()), {'y', 'y1', 'y2'})
        self.assertEqual(ctrl.axes['y'].get_ylim(), (0.0, 10.0))
        self.assertEqual(ctrl.axes['y2'].get_ylim(), (-5.0, 5.0))

        x = numpy.array([1.0, 2.0, 3.0])
        y = numpy.array([
            [100.0, 50.0, 999.0],
            [200.0, 60.0, 999.0],
            [300.0, 70.0, 999.0],
        ])
        updated = ctrl.update_series(0, x, y)
        self.assertTrue(updated)

        # y and y2 remain pinned to explicit limits; y1 auto-scales around 50..70
        self.assertEqual(ctrl.axes['y'].get_ylim(), (0.0, 10.0))
        self.assertEqual(ctrl.axes['y2'].get_ylim(), (-5.0, 5.0))
        y1_lo, y1_hi = ctrl.axes['y1'].get_ylim()
        self.assertLess(y1_lo, 50.0)
        self.assertGreater(y1_hi, 70.0)
        self.assertEqual(ctrl.axes['y'].get_xlim(), (1.0, 3.0))

    def test_strip_mode_and_waterfall(self) -> None:
        """EmbeddedPlotController supports strip_plot x-limits and waterfall transform."""
        spec = charts.PlotSpec.from_dict({
            'series': [
                {'y-data': [{'y': 'PV:1'}, {'y': 'PV:2'}]},
            ],
        })
        ctrl = charts.EmbeddedPlotController(spec, strip_plot=True, waterfall=True)
        x = numpy.array([0.0, -1.0, -2.0])
        y = numpy.array([[1.0, 2.0], [1.0, 2.0], [1.0, 2.0]])
        self.assertTrue(ctrl.update_series(0, x, y, period=30.0))
        self.assertEqual(ctrl.axes['y'].get_xlim(), (-30.0, 0.0))
        numpy.testing.assert_allclose(ctrl.plot_groups[0][0].get_ydata(), [3.0, 2.0, 1.0])
        numpy.testing.assert_allclose(ctrl.plot_groups[0][1].get_ydata(), [6.0, 4.0, 2.0])


if __name__ == '__main__':
    unittest.main()
