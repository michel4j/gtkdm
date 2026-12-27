"""Tier 1 pure-Python unit tests for :mod:`gtkdm.timeseries`."""

from __future__ import annotations

import ast
from datetime import datetime
import inspect
import unittest

import numpy

from gtkdm import timeseries
from gtkdm.timeseries import StripBuffer, TimeSeriesBuffer, XYBuffer


class TestTimeSeriesModulePurity(unittest.TestCase):
    """Verify gtkdm.timeseries has zero GTK, GLib, or EPICS imports."""

    def test_no_gui_or_epics_imports(self) -> None:
        """AST check ensures gi, gepics, and epics are never imported."""
        tree = ast.parse(inspect.getsource(timeseries))
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split('.')[0])
        self.assertEqual(imported & {'gi', 'gepics', 'epics'}, set())


class TestStripBuffer(unittest.TestCase):
    """Verify StripBuffer rolling writes, relative x_data, history restore, and snapshots."""

    def test_empty_buffer_returns_none_and_fallback_end_time(self) -> None:
        """Empty StripBuffer returns None for x/y and uses now_fn for end_time."""
        buf = StripBuffer('DEV:A', 'DEV:B', period=60.0, samples=10)
        self.assertEqual(buf.names, ('time', 'DEV:A', 'DEV:B'))
        self.assertEqual(buf.count, 3)
        self.assertIsNone(buf.x_data())
        self.assertIsNone(buf.y_data())
        sentinel = datetime(2026, 1, 1, 12, 0, 0)
        self.assertEqual(buf.end_time(now_fn=lambda: sentinel), sentinel)

    def test_record_shifts_newest_to_row_zero_and_computes_relative_x(self) -> None:
        """Recording samples shifts older rows down and offsets x_data relative to row 0."""
        buf = StripBuffer('DEV:A', 'DEV:B', samples=4, sample_freq=2.0)
        buf.record(1000.0, [1.5, numpy.array([10.0, 20.0])])
        buf.record(1002.5, [2.5, None])

        x = buf.x_data()
        y = buf.y_data()
        self.assertIsNotNone(x)
        self.assertIsNotNone(y)
        assert x is not None and y is not None

        numpy.testing.assert_allclose(x[:2], [0.0, -2.5])
        self.assertTrue(numpy.isnan(x[2]))
        numpy.testing.assert_allclose(y[0, 0], 2.5)
        self.assertTrue(numpy.isnan(y[0, 1]))
        numpy.testing.assert_allclose(y[1, :], [1.5, 20.0])
        self.assertEqual(buf.end_time(), datetime.fromtimestamp(1002.5))

        # Display slicing
        x_disp = buf.x_data(display=True)
        assert x_disp is not None
        self.assertEqual(len(x_disp), buf.display_size)

    def test_structured_round_trip_and_history_restore(self) -> None:
        """get_structured() exports named fields and restores overlapping columns."""
        src = StripBuffer('DEV:A', 'DEV:B', samples=5)
        src.record(2000.0, [10.0, 20.0])
        src.record(2001.0, [11.0, 21.0])
        structured = src.get_structured()

        self.assertEqual(structured.dtype.names, ('time', 'DEV:A', 'DEV:B'))
        numpy.testing.assert_allclose(structured['time'][:2], [2001.0, 2000.0])
        numpy.testing.assert_allclose(structured['DEV:A'][:2], [11.0, 10.0])

        # Restore into a new buffer with a subset + a new PV
        dst = StripBuffer('DEV:B', 'DEV:C', samples=3, data=structured)
        self.assertEqual(dst.names, ('time', 'DEV:B', 'DEV:C'))
        y = dst.y_data()
        assert y is not None
        numpy.testing.assert_allclose(y[:2, 0], [21.0, 20.0])
        self.assertTrue(numpy.isnan(y[:, 1]).all())

    def test_snapshots_are_isolated_copies(self) -> None:
        """Mutating returned x_data/y_data/structured arrays does not corrupt buffer state."""
        buf = StripBuffer('DEV:A', samples=3)
        buf.record(500.0, [42.0])

        x = buf.x_data()
        y = buf.y_data()
        s = buf.get_structured()
        assert x is not None and y is not None
        x[:] = 999.0
        y[:] = -999.0
        s['DEV:A'][:] = -1.0

        y_after = buf.y_data()
        assert y_after is not None
        self.assertEqual(y_after[0, 0], 42.0)


class TestXYBuffer(unittest.TestCase):
    """Verify XYBuffer scalar rolling mode, '#' index column, and waveform array mode."""

    def test_scalar_rolling_mode_with_explicit_x(self) -> None:
        """XYBuffer without '#' shifts scalar rows upward and appends newest at -1."""
        buf = XYBuffer('DEV:X', 'DEV:Y', buffer=3)
        self.assertEqual(buf.offset, 0)
        self.assertEqual(buf.pv_names, ('DEV:X', 'DEV:Y'))
        self.assertIsNone(buf.x_data())

        buf.record_scalar_row([1.0, 10.0])
        buf.record_scalar_row([2.0, 20.0])
        buf.record_scalar_row([3.0, None])

        x = buf.x_data()
        y = buf.y_data()
        assert x is not None and y is not None
        numpy.testing.assert_allclose(x, [1.0, 2.0, 3.0])
        numpy.testing.assert_allclose(y[:2, 0], [10.0, 20.0])
        self.assertTrue(numpy.isnan(y[2, 0]))

    def test_index_column_mode_and_waveform_resize(self) -> None:
        """XYBuffer with '#' auto-populates x indices and resizes cleanly for arrays."""
        buf = XYBuffer('#', 'DEV:WF', 'DEV:SCALAR', buffer=2)
        self.assertEqual(buf.offset, 1)
        self.assertEqual(buf.pv_names, ('DEV:WF', 'DEV:SCALAR'))
        numpy.testing.assert_allclose(buf.x_data(), [0.0, 1.0])

        buf.configure_array_mode(4)
        self.assertTrue(buf.arrays)
        self.assertEqual(buf.size, 4)
        numpy.testing.assert_allclose(buf.x_data(), [0.0, 1.0, 2.0, 3.0])

        buf.record_array_frame([[10.0, 20.0, 30.0, 40.0], 5.0])
        y = buf.y_data()
        assert y is not None
        numpy.testing.assert_allclose(y[:, 0], [10.0, 20.0, 30.0, 40.0])
        self.assertEqual(y[0, 1], 5.0)
        self.assertTrue(numpy.isnan(y[1:, 1]).all())

        # None clears the column to NaN
        buf.update_column(0, None)
        y2 = buf.y_data()
        assert y2 is not None
        self.assertTrue(numpy.isnan(y2[:, 0]).all())

    def test_unified_get_structured_for_xy(self) -> None:
        """XYBuffer inherits the unified get_structured() implementation."""
        buf = XYBuffer('#', 'DEV:Y', buffer=2)
        buf.record_scalar_row([7.5])
        s = buf.get_structured()
        self.assertEqual(s.dtype.names, ('#', 'DEV:Y'))
        numpy.testing.assert_allclose(s['#'], [0.0, 1.0])
        self.assertEqual(s['DEV:Y'][-1], 7.5)

    def test_empty_names_raises_value_error(self) -> None:
        """Both TimeSeriesBuffer and XYBuffer reject empty column name lists."""
        with self.assertRaises(ValueError):
            TimeSeriesBuffer([])
        with self.assertRaises(ValueError):
            XYBuffer()


if __name__ == '__main__':
    unittest.main()
