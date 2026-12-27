"""Pure-Python time-series ring buffers and structured export.

Provides thread-safe NumPy ring buffers (:class:`StripBuffer`,
:class:`XYBuffer`) shared by standalone Strip Chart and embedded Plot
consumers, with zero GTK, GLib, or EPICS imports.
"""

from __future__ import annotations

from datetime import datetime
import threading
from typing import Any, Callable, Sequence

import numpy
from numpy.lib import recfunctions


def _compute_display_size(size: int, sample_freq: float) -> int:
    """Compute the default display slice length for a buffer."""
    if sample_freq > 0:
        return max(1, int(size / sample_freq) + 1)
    return max(1, int(size))


class TimeSeriesBuffer:
    """Thread-safe 2D NumPy ring buffer with unified structured export."""

    def __init__(
        self,
        names: Sequence[str],
        *,
        size: int = 1,
        sample_freq: float = 1.0,
    ) -> None:
        """Initialize a NaN-filled time-series buffer.

        :param names: Ordered column names for the buffer.
        :param size: Number of rows to retain (clamped to at least 1).
        :param sample_freq: Nominal sampling frequency in Hz used to derive
            :attr:`display_size`.
        :raises ValueError: If ``names`` is empty.
        """
        if not names:
            raise ValueError('TimeSeriesBuffer requires at least one column name')
        self._lock = threading.RLock()
        self.names: tuple[str, ...] = tuple(names)
        self.count: int = len(self.names)
        self.size: int = max(1, int(size))
        self.sample_freq: float = float(sample_freq)
        self.display_size: int = _compute_display_size(self.size, self.sample_freq)
        self._data: numpy.ndarray = numpy.full(
            (self.size, self.count), numpy.nan, dtype=float
        )

    def resize(
        self,
        size: int,
        *,
        sample_freq: float | None = None,
    ) -> None:
        """Reallocate the buffer to ``size`` rows filled with ``NaN``.

        :param size: New row count (clamped to at least 1).
        :param sample_freq: Optional updated sampling frequency in Hz.
        """
        with self._lock:
            self.size = max(1, int(size))
            if sample_freq is not None:
                self.sample_freq = float(sample_freq)
            self.display_size = _compute_display_size(self.size, self.sample_freq)
            self._data = numpy.full(
                (self.size, self.count), numpy.nan, dtype=float
            )

    def x_data(self, display: bool = False) -> numpy.ndarray | None:
        """Return a snapshot copy of the X column, or ``None`` if empty.

        :param display: When ``True``, slice to :attr:`display_size` rows.
        :returns: 1D float array copy, or ``None`` when all X values are NaN.
        """
        with self._lock:
            if not numpy.any(~numpy.isnan(self._data[:, 0])):
                return None
            view = self._data[:self.display_size, 0] if display else self._data[:, 0]
            return view.copy()

    def y_data(self, display: bool = False) -> numpy.ndarray | None:
        """Return a snapshot copy of all Y columns, or ``None`` if empty.

        :param display: When ``True``, slice to :attr:`display_size` rows.
        :returns: 2D float array copy, or ``None`` when all X values are NaN.
        """
        with self._lock:
            if not numpy.any(~numpy.isnan(self._data[:, 0])):
                return None
            view = self._data[:self.display_size, 1:] if display else self._data[:, 1:]
            return view.copy()

    def get_structured(self) -> numpy.ndarray:
        """Export a snapshot of the buffer as a named NumPy structured array.

        :returns: 1D structured array whose fields match :attr:`names`.
        """
        with self._lock:
            dtype = numpy.dtype([(name, float) for name in self.names])
            return recfunctions.unstructured_to_structured(self._data.copy(), dtype)


class StripBuffer(TimeSeriesBuffer):
    """Timestamped rolling buffer for Strip Chart and strip-mode Plot series."""

    def __init__(
        self,
        *names: str,
        period: float = 60.0,
        samples: int = 7200,
        sample_freq: float = 1.0,
        data: numpy.ndarray | None = None,
    ) -> None:
        """Initialize a rolling strip-chart buffer with optional history restore.

        :param names: Process Variable column names (excluding ``'time'``).
        :param period: Visible display time span in seconds.
        :param samples: Total number of samples retained in the ring buffer.
        :param sample_freq: Nominal sampling frequency in Hz.
        :param data: Optional structured array from a prior
            :meth:`get_structured` call used to seed matching columns.
        """
        self.period: float = float(period)
        self.pv_names: tuple[str, ...] = tuple(names)
        super().__init__(
            ('time',) + self.pv_names,
            size=samples,
            sample_freq=sample_freq,
        )
        if data is not None:
            self.restore_history(data)

    def restore_history(self, data: numpy.ndarray) -> None:
        """Copy overlapping named columns from a structured array into this buffer.

        :param data: Structured NumPy array produced by :meth:`get_structured`.
        """
        keys = data.dtype.names or ()
        with self._lock:
            n = min(data.shape[0], self._data.shape[0])
            for i, name in enumerate(self.names):
                if name in keys:
                    self._data[:n, i] = data[name][:n]

    def record(
        self,
        timestamp: float,
        values: Sequence[Any],
    ) -> None:
        """Prepend a new timestamped sample row to the rolling buffer.

        Newest samples occupy row ``0``; older rows shift down by one slot.
        Array-valued inputs use their last element; ``None`` or empty inputs
        are recorded as ``NaN``.

        :param timestamp: Sample wall-clock timestamp in epoch seconds.
        :param values: Sequence of PV readings aligned with :attr:`pv_names`.
        """
        with self._lock:
            if self.size > 1:
                self._data[1:, :] = self._data[:-1, :]
            self._data[0, 0] = float(timestamp)
            self._data[0, 1:] = numpy.nan
            for i, value in enumerate(values[: len(self.pv_names)]):
                if value is None:
                    continue
                if isinstance(value, numpy.ndarray):
                    if value.size == 0:
                        continue
                    value = value.ravel()[-1]
                self._data[0, i + 1] = float(value)

    def x_data(self, display: bool = False) -> numpy.ndarray | None:
        """Return timestamps relative to the newest sample (row ``0``).

        :param display: When ``True``, slice to :attr:`display_size` rows.
        :returns: 1D relative-time array copy (``<= 0``), or ``None`` if empty.
        """
        with self._lock:
            if not numpy.any(~numpy.isnan(self._data[:, 0])):
                return None
            xoffset = self._data[0, 0]
            view = self._data[:self.display_size, 0] if display else self._data[:, 0]
            return (view - xoffset).copy()

    def end_time(
        self,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> datetime:
        """Return the timestamp of the newest recorded sample, or current time.

        :param now_fn: Fallback callable returning a :class:`datetime` when the
            buffer has no recorded timestamps.
        :returns: :class:`datetime` of row ``0`` or ``now_fn()``.
        """
        with self._lock:
            if numpy.any(~numpy.isnan(self._data[:, 0])):
                return datetime.fromtimestamp(float(self._data[0, 0]))
        return now_fn()


class XYBuffer(TimeSeriesBuffer):
    """Buffer for embedded XY Plot series supporting scalar and waveform modes."""

    def __init__(
        self,
        *names: str,
        buffer: int = 1,
        sample_freq: float = 1.0,
    ) -> None:
        """Initialize an XY plot buffer.

        When the first name is ``'#'``, column ``0`` holds an auto-generated
        integer index ``0 .. size - 1`` and :attr:`pv_names` omits ``'#'``.

        :param names: Column names starting with the X-axis PV name or ``'#'``.
        :param buffer: Number of scalar rows to retain (overridden when
            switched into waveform/array mode).
        :param sample_freq: Nominal sampling frequency in Hz.
        :raises ValueError: If ``names`` is empty.
        """
        if not names:
            raise ValueError('XYBuffer requires at least one column name')
        self.offset: int = 1 if names[0] == '#' else 0
        self.pv_names: tuple[str, ...] = tuple(names[self.offset:])
        self.arrays: bool = False
        super().__init__(names, size=buffer, sample_freq=sample_freq)
        if self.offset == 1:
            self._data[:, 0] = numpy.arange(self.size, dtype=float)

    def configure_array_mode(self, max_count: int) -> None:
        """Switch between scalar rolling mode and waveform array mode.

        :param max_count: Maximum element count reported across connected PVs.
            Values ``<= 1`` select scalar mode; values ``> 1`` enable array
            mode and resize the buffer to ``max_count`` rows.
        """
        with self._lock:
            if max_count <= 1:
                self.arrays = False
            else:
                self.arrays = True
                self.resize(max_count)
            if self.offset == 1:
                self._data[:, 0] = numpy.arange(self.size, dtype=float)

    def update_column(self, pv_index: int, values: Any) -> None:
        """Write scalar or waveform ``values`` into a single PV column.

        :param pv_index: Zero-based index into :attr:`pv_names`.
        :param values: Scalar number, 1D sequence/array, or ``None`` (fills
            the column with ``NaN``).
        """
        col = pv_index + self.offset
        with self._lock:
            if values is None:
                self._data[:, col] = numpy.nan
                return
            if isinstance(values, (int, float, numpy.number)):
                arr = numpy.array([float(values)], dtype=float)
            else:
                arr = numpy.asarray(values, dtype=float).ravel()
            n = min(arr.size, self.size)
            if n > 0:
                self._data[:n, col] = arr[:n]
            if self.offset == 1:
                self._data[:, 0] = numpy.arange(self.size, dtype=float)

    def record_scalar_row(self, values: Sequence[Any]) -> None:
        """Append one scalar sample row at the end of the rolling XY buffer.

        :param values: Sequence of scalar PV readings aligned with
            :attr:`pv_names` (``None`` entries become ``NaN``).
        """
        with self._lock:
            if self.size > 1:
                self._data[:-1, self.offset:] = self._data[1:, self.offset:]
            for i, value in enumerate(values[: len(self.pv_names)]):
                self._data[-1, i + self.offset] = (
                    numpy.nan if value is None else float(value)
                )
            if self.offset == 1:
                self._data[:, 0] = numpy.arange(self.size, dtype=float)

    def record_array_frame(self, columns: Sequence[Any]) -> None:
        """Write a full frame of waveform/scalar readings across all PV columns.

        :param columns: Sequence of per-PV values aligned with :attr:`pv_names`.
        """
        with self._lock:
            for i, values in enumerate(columns[: len(self.pv_names)]):
                self.update_column(i, values)
