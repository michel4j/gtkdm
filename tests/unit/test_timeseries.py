"""Tier 1 pure-Python unit tests for :mod:`gtkdm.timeseries`."""

from __future__ import annotations

import ast
from datetime import datetime
import inspect
import threading
import unittest

import numpy

from gtkdm import timeseries
from gtkdm.channels import ChannelMetadata, FakeChannelFactory
from gtkdm.timeseries import (
    StripBuffer,
    StripSampler,
    TimeSeriesBuffer,
    XYBuffer,
    XYSampler,
)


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


class _FakeClock:
    """Deterministic monotonic + wall clock for headless sampler tests."""

    def __init__(self, *, limit: float, start_wall: float = 1000.0) -> None:
        self.now: float = 0.0
        self.limit: float = limit
        self.start_wall: float = start_wall

    def monotonic(self) -> float:
        return self.now

    def wall(self) -> float:
        return self.start_wall + self.now

    def wait(self, timeout: float) -> bool:
        self.now += timeout
        return self.now > self.limit


class TestTimeSeriesSamplers(unittest.TestCase):
    """Verify StripSampler and XYSampler throttling, startup safety, event mode, and teardown."""

    def test_strip_sampler_throttling_4hz_sample_1hz_refresh_over_3s(self) -> None:
        """At 4 Hz sample and 1 Hz refresh over 3 s, exactly 3 refreshes are dispatched."""
        factory = FakeChannelFactory()
        pv_a = factory.pv('DEV:A')
        pv_a.emit_active(True)
        pv_a.emit_change(12.5)

        clock = _FakeClock(limit=3.0)
        refreshes: list[StripSampler] = []

        sampler = StripSampler(
            'DEV:A',
            samples=20,
            sample_freq=4.0,
            refresh_freq=1.0,
            channel_factory=factory,
            monotonic=clock.monotonic,
            wall_clock=clock.wall,
            wait_fn=clock.wait,
            auto_start=False,
        )
        sampler.add_listener(refreshes.append)
        sampler._run_loop()

        self.assertEqual(len(refreshes), 3)
        y = sampler.y_data()
        assert y is not None
        valid_samples = int(numpy.sum(~numpy.isnan(y[:, 0])))
        self.assertEqual(valid_samples, 12)
        sampler.close()

    def test_xy_sampler_throttling_4hz_sample_1hz_refresh_over_3s(self) -> None:
        """XYSampler also dispatches exactly 3 refreshes in 3 s at 4 Hz / 1 Hz."""
        factory = FakeChannelFactory()
        pv_x = factory.pv('DEV:X')
        pv_y = factory.pv('DEV:Y')
        pv_x.emit_active(True)
        pv_y.emit_active(True)
        pv_x.emit_change(1.0)
        pv_y.emit_change(2.0)

        clock = _FakeClock(limit=3.0)
        refreshes: list[XYSampler] = []

        sampler = XYSampler(
            'DEV:X',
            'DEV:Y',
            buffer=20,
            sample_freq=4.0,
            refresh_freq=1.0,
            channel_factory=factory,
            monotonic=clock.monotonic,
            wall_clock=clock.wall,
            wait_fn=clock.wait,
            auto_start=False,
        )
        sampler.add_listener(refreshes.append)
        sampler._run_loop()

        self.assertEqual(len(refreshes), 3)
        sampler.close()

    def test_forced_immediate_sample_at_startup_has_no_init_race(self) -> None:
        """Channels, names, offset, and history are ready before the worker thread runs."""
        factory = FakeChannelFactory()
        pv_a = factory.pv('DEV:A')
        pv_a.emit_active(True)
        pv_a.emit_change(5.5)

        seed = StripBuffer('DEV:A', samples=4)
        seed.record(500.0, [1.25])
        history = seed.get_structured()

        sampled_strip = threading.Event()
        sampled_xy = threading.Event()

        class _ImmediateStrip(StripSampler):
            def _run_loop(self) -> None:
                self.sample_data()
                sampled_strip.set()

        class _ImmediateXY(XYSampler):
            def _run_loop(self) -> None:
                self.sample_data()
                sampled_xy.set()

        strip = _ImmediateStrip(
            'DEV:A',
            samples=4,
            data=history,
            channel_factory=factory,
            wall_clock=lambda: 501.0,
        )
        xy = _ImmediateXY('#', 'DEV:A', buffer=3, channel_factory=factory)

        try:
            self.assertTrue(sampled_strip.wait(timeout=1.0))
            self.assertTrue(sampled_xy.wait(timeout=1.0))
            sy = strip.y_data()
            assert sy is not None
            numpy.testing.assert_allclose(sy[:2, 0], [5.5, 1.25])
            xy_y = xy.y_data()
            assert xy_y is not None
            self.assertEqual(xy_y[-1, 0], 5.5)
        finally:
            strip.close()
            xy.close()

    def test_xy_event_driven_mode_updates_without_worker_thread(self) -> None:
        """sample_freq=0 stays event-driven on channel 'changed' with no worker thread."""
        factory = FakeChannelFactory()
        pv_wf = factory.pv('DEV:WF')

        refreshes: list[XYSampler] = []
        sampler = XYSampler(
            '#',
            'DEV:WF',
            buffer=2,
            sample_freq=0.0,
            channel_factory=factory,
        )
        sampler.add_listener(refreshes.append)

        self.assertIsNone(sampler._thread)

        pv_wf.emit_active(True, metadata=ChannelMetadata(count=3))
        self.assertTrue(sampler.buffer.arrays)
        self.assertEqual(sampler.size, 3)

        pv_wf.emit_change([10.0, 20.0, 30.0])
        self.assertEqual(len(refreshes), 1)
        numpy.testing.assert_allclose(sampler.x_data(), [0.0, 1.0, 2.0])
        y = sampler.y_data()
        assert y is not None
        numpy.testing.assert_allclose(y[:, 0], [10.0, 20.0, 30.0])

        sampler.close()
        pv_wf.emit_change([99.0, 99.0, 99.0])
        self.assertEqual(len(refreshes), 1)

    def test_close_is_idempotent_stops_thread_quickly_and_closes_channels(self) -> None:
        """close() wakes the worker immediately, joins cleanly, and detaches channels."""
        factory = FakeChannelFactory()
        pv_a = factory.pv('DEV:A')
        pv_a.emit_active(True)
        pv_a.emit_change(3.14)

        sampler = StripSampler(
            'DEV:A',
            samples=5,
            sample_freq=0.1,
            refresh_freq=0.1,
            channel_factory=factory,
        )
        worker = sampler._thread
        self.assertIsNotNone(worker)
        assert worker is not None
        self.assertEqual(len(pv_a._handles), 1)

        sampler.close(timeout=0.5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(pv_a._handles), 0)
        self.assertTrue(sampler.closed)

        # Second close is a safe no-op
        sampler.close()


if __name__ == '__main__':
    unittest.main()
