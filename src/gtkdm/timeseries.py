"""Pure-Python time-series ring buffers and structured export.

Provides thread-safe NumPy ring buffers (:class:`StripBuffer`,
:class:`XYBuffer`) shared by standalone Strip Chart and embedded Plot
consumers, with zero GTK, GLib, or EPICS imports.
"""

from __future__ import annotations

from datetime import datetime
import threading
import time
from typing import Any, Callable, Sequence

import numpy
from numpy.lib import recfunctions

from . import channels
from .channels import Channel, ChannelFactory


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


class TimeSeriesSampler:
    """Throttled, Channel-backed sampler driving a :class:`TimeSeriesBuffer`.

    Separates background polling and ``time.monotonic()`` refresh throttling
    from GTK/GLib via an injectable ``dispatch`` callable. Subclasses must
    finish initializing channels and state before calling :meth:`start`.
    """

    def __init__(
        self,
        buffer: TimeSeriesBuffer,
        pv_names: Sequence[str],
        *,
        sample_freq: float = 1.0,
        refresh_freq: float = 1.0,
        channel_factory: ChannelFactory | None = None,
        dispatch: Callable[[Callable[[], Any]], Any] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        wait_fn: Callable[[float], bool] | None = None,
    ) -> None:
        """Initialize channels and scheduling state without starting a thread.

        :param buffer: Backing :class:`TimeSeriesBuffer` instance.
        :param pv_names: Ordered Process Variable names to open via the
            :class:`~gtkdm.channels.Channel` factory.
        :param sample_freq: Sampling frequency in Hz (``0`` disables polling).
        :param refresh_freq: UI refresh notification frequency in Hz.
        :param channel_factory: Optional factory overriding the active
            process-level :func:`~gtkdm.channels.get_channel_factory`.
        :param dispatch: Callable used to marshal listener notifications onto
            the UI thread (e.g. ``GLib.idle_add``); defaults to synchronous
            invocation.
        :param monotonic: Monotonic clock callable for interval deadlines.
        :param wall_clock: Wall-clock callable for sample timestamps.
        :param wait_fn: Optional wait primitive ``(timeout) -> bool`` returning
            ``True`` when stopped; defaults to ``self._stop_event.wait``.
        """
        factory = (
            channels.get_channel_factory()
            if channel_factory is None
            else channel_factory
        )
        self.buffer: TimeSeriesBuffer = buffer
        self.sample_freq: float = float(sample_freq)
        self.refresh_freq: float = float(refresh_freq)
        self.sample_every: float = (
            1.0 / self.sample_freq if self.sample_freq > 0 else 0.0
        )
        self.refresh_every: float = (
            1.0 / self.refresh_freq if self.refresh_freq > 0 else 0.0
        )
        self._dispatch: Callable[[Callable[[], Any]], Any] = (
            (lambda fn: fn()) if dispatch is None else dispatch
        )
        self._monotonic: Callable[[], float] = monotonic
        self._wall_clock: Callable[[], float] = wall_clock
        self._stop_event = threading.Event()
        self._wait: Callable[[float], bool] = (
            self._stop_event.wait if wait_fn is None else wait_fn
        )
        self._closed: bool = False
        self._thread: threading.Thread | None = None
        self._listener_lock = threading.RLock()
        self._next_listener_id: int = 0
        self._listeners: dict[int, Callable[[Any], None]] = {}
        self.channels: list[Channel] = [factory(name) for name in pv_names]

    @property
    def count(self) -> int:
        """Return total column count of the backing buffer."""
        return self.buffer.count

    @property
    def names(self) -> tuple[str, ...]:
        """Return ordered column names of the backing buffer."""
        return self.buffer.names

    @property
    def size(self) -> int:
        """Return row capacity of the backing buffer."""
        return self.buffer.size

    @property
    def closed(self) -> bool:
        """Return ``True`` once :meth:`close` / :meth:`destroy` has been called."""
        return self._closed

    def add_listener(self, callback: Callable[[Any], None]) -> int:
        """Subscribe ``callback(sampler)`` to throttled refresh notifications.

        :param callback: Callable invoked when the buffer refreshes.
        :returns: Integer handle usable with :meth:`remove_listener`.
        """
        with self._listener_lock:
            self._next_listener_id += 1
            handle = self._next_listener_id
            if not self._closed:
                self._listeners[handle] = callback
            return handle

    def remove_listener(self, handle: int) -> None:
        """Unsubscribe a listener previously registered via :meth:`add_listener`.

        :param handle: Handle returned by :meth:`add_listener`.
        """
        with self._listener_lock:
            self._listeners.pop(handle, None)

    def _notify_listeners(self) -> bool:
        """Invoke all active listeners; returns ``False`` for ``GLib.idle_add``."""
        if self._closed:
            return False
        with self._listener_lock:
            callbacks = list(self._listeners.values())
        for cb in callbacks:
            if self._closed:
                break
            cb(self)
        return False

    def request_refresh(self) -> None:
        """Dispatch a listener notification through the configured UI marshaler."""
        if not self._closed:
            self._dispatch(self._notify_listeners)

    def start(self) -> None:
        """Start the background polling thread when polling frequencies are positive."""
        if (
            self._closed
            or self._thread is not None
            or self.sample_freq <= 0
            or self.refresh_freq <= 0
        ):
            return
        thread = threading.Thread(
            target=self._run_loop,
            name=f'{type(self).__name__}-worker',
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def _run_loop(self) -> None:
        """Execute monotonic sample and refresh deadlines until stopped."""
        now = self._monotonic()
        next_sample = now + self.sample_every
        next_refresh = now + self.refresh_every

        while not self._closed:
            now = self._monotonic()
            if now >= next_sample:
                self.sample_data()
                while next_sample <= now:
                    next_sample += self.sample_every
            if now >= next_refresh:
                self.request_refresh()
                while next_refresh <= now:
                    next_refresh += self.refresh_every
            if self._closed:
                break
            next_wake = min(next_sample, next_refresh)
            sleep_time = max(0.0, next_wake - self._monotonic())
            if self._wait(sleep_time):
                break

    def sample_data(self) -> None:
        """Read current channel values into the backing buffer."""
        raise NotImplementedError()

    def x_data(self, display: bool = False) -> numpy.ndarray | None:
        """Return a snapshot copy of the X column from the backing buffer."""
        return self.buffer.x_data(display=display)

    def y_data(self, display: bool = False) -> numpy.ndarray | None:
        """Return a snapshot copy of Y columns from the backing buffer."""
        return self.buffer.y_data(display=display)

    def get_structured(self) -> numpy.ndarray:
        """Export a named structured array snapshot from the backing buffer."""
        return self.buffer.get_structured()

    def close(self, timeout: float = 0.5) -> None:
        """Stop the worker thread, clear listeners, and close all channels idempotently.

        :param timeout: Maximum seconds to wait for the worker thread to join.
        """
        if self._closed:
            return
        self._closed = True
        self._stop_event.set()
        with self._listener_lock:
            self._listeners.clear()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
        for ch in self.channels:
            ch.close()

    destroy = close


class StripSampler(TimeSeriesSampler):
    """Polling sampler for Strip Chart and strip-mode embedded Plot series."""

    def __init__(
        self,
        *names: str,
        period: float = 60.0,
        samples: int = 7200,
        sample_freq: float = 1.0,
        refresh_freq: float = 1.0,
        data: numpy.ndarray | None = None,
        channel_factory: ChannelFactory | None = None,
        dispatch: Callable[[Callable[[], Any]], Any] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        wait_fn: Callable[[float], bool] | None = None,
        auto_start: bool = True,
    ) -> None:
        """Initialize a strip-chart buffer, open channels, and start polling.

        :param names: Process Variable names to trend.
        :param period: Visible time window in seconds.
        :param samples: Ring-buffer sample capacity.
        :param sample_freq: Sampling frequency in Hz (clamped to ``>= 0.1``).
        :param refresh_freq: Refresh frequency in Hz (clamped to ``>= 0.1``).
        :param data: Optional structured history array to restore before start.
        :param channel_factory: Optional Channel factory override.
        :param dispatch: Optional UI-thread marshaler callable.
        :param monotonic: Optional monotonic clock callable.
        :param wall_clock: Optional wall-clock callable for timestamps.
        :param wait_fn: Optional wait callable for deterministic tests.
        :param auto_start: When ``True``, starts the worker thread after setup.
        """
        clamped_sample = max(0.1, float(sample_freq))
        clamped_refresh = max(0.1, float(refresh_freq))
        buf = StripBuffer(
            *names,
            period=period,
            samples=samples,
            sample_freq=clamped_sample,
            data=data,
        )
        self.buffer: StripBuffer
        super().__init__(
            buf,
            buf.pv_names,
            sample_freq=clamped_sample,
            refresh_freq=clamped_refresh,
            channel_factory=channel_factory,
            dispatch=dispatch,
            monotonic=monotonic,
            wall_clock=wall_clock,
            wait_fn=wait_fn,
        )
        if auto_start:
            self.start()

    @property
    def period(self) -> float:
        """Return the configured visible display period in seconds."""
        return self.buffer.period

    def end_time(
        self,
        now_fn: Callable[[], datetime] = datetime.now,
    ) -> datetime:
        """Return the newest sample timestamp, or ``now_fn()`` if empty."""
        return self.buffer.end_time(now_fn=now_fn)

    def sample_data(self) -> None:
        """Sample all active channels and prepend a timestamped row."""
        values = [ch.value if ch.is_active() else None for ch in self.channels]
        self.buffer.record(self._wall_clock(), values)


class XYSampler(TimeSeriesSampler):
    """Polling or event-driven sampler for embedded XY Plot series."""

    def __init__(
        self,
        *names: str,
        buffer: int = 1,
        sample_freq: float = 1.0,
        refresh_freq: float = 1.0,
        channel_factory: ChannelFactory | None = None,
        dispatch: Callable[[Callable[[], Any]], Any] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        wait_fn: Callable[[float], bool] | None = None,
        auto_start: bool = True,
    ) -> None:
        """Initialize an XY buffer, wire channel signals, and optionally poll.

        When ``sample_freq`` is ``0``, the sampler stays purely event-driven on
        channel ``'changed'`` signals and does not spawn a worker thread.

        :param names: Column names starting with the X PV name or ``'#'``.
        :param buffer: Scalar buffer length (resized automatically for arrays).
        :param sample_freq: Polling frequency in Hz, or ``0`` for event-driven.
        :param refresh_freq: Refresh frequency in Hz when polling.
        :param channel_factory: Optional Channel factory override.
        :param dispatch: Optional UI-thread marshaler callable.
        :param monotonic: Optional monotonic clock callable.
        :param wall_clock: Optional wall-clock callable.
        :param wait_fn: Optional wait callable for deterministic tests.
        :param auto_start: When ``True``, starts polling if ``sample_freq > 0``.
        """
        xy_buf = XYBuffer(*names, buffer=buffer, sample_freq=sample_freq)
        self.buffer: XYBuffer
        self._event_driven: bool = bool(numpy.isclose(sample_freq, 0.0))
        super().__init__(
            xy_buf,
            xy_buf.pv_names,
            sample_freq=0.0 if self._event_driven else float(sample_freq),
            refresh_freq=float(refresh_freq),
            channel_factory=channel_factory,
            dispatch=dispatch,
            monotonic=monotonic,
            wall_clock=wall_clock,
            wait_fn=wait_fn,
        )
        for index, ch in enumerate(self.channels):
            ch.connect('active', self._on_channel_active)
            if self._event_driven:
                ch.connect(
                    'changed',
                    lambda _ch, val, idx=index: self._on_channel_changed(idx, val),
                )
        if auto_start and not self._event_driven:
            self.start()

    def _on_channel_active(self, _channel: Channel, _connected: bool) -> None:
        """Configure scalar vs. waveform array mode once all channels connect."""
        if self._closed:
            return
        if self.channels and all(ch.is_active() for ch in self.channels):
            max_count = max(ch.metadata.count for ch in self.channels)
            self.buffer.configure_array_mode(max_count)

    def _on_channel_changed(self, index: int, value: Any) -> None:
        """Update a single column and trigger refresh in event-driven mode."""
        if self._closed:
            return
        self.buffer.update_column(index, value)
        self.request_refresh()

    def sample_data(self) -> None:
        """Sample all channels into the XY buffer (array or scalar mode)."""
        values = [ch.value if ch.is_active() else None for ch in self.channels]
        if self.buffer.arrays:
            self.buffer.record_array_frame(values)
        else:
            self.buffer.record_scalar_row(values)
