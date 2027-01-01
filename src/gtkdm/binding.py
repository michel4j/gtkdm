"""Pure-Python PV Binding module for Monitors and Controls.

Consolidates PV lifecycle, ``.DESC`` label fallback, trailing-edge throttling,
value coercion, display formatting, and deterministic Control write-guarding
with zero GTK or ``gepics`` imports.
"""

from __future__ import annotations

import html
import logging
import math
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Protocol, runtime_checkable

from .channels import (
    Alarm,
    Channel,
    ChannelFactory,
    ChannelMetadata,
    Handle,
    get_channel_factory,
)

logger = logging.getLogger(__name__)

_FLOAT_TYPES = frozenset({'float', 'double'})
_INT_TYPES = frozenset({'int', 'short', 'long', 'enum'})
_UNSET = object()


@runtime_checkable
class Scheduler(Protocol):
    """Protocol for one-shot delayed callback scheduling."""

    def schedule_once(self, delay_ms: int, fn: Callable[[], None]) -> Any:
        """Schedule ``fn`` to run once after ``delay_ms`` milliseconds.

        :param delay_ms: Delay before invoking ``fn``.
        :param fn: Zero-argument callback to execute.
        :returns: Opaque handle usable with :meth:`cancel`.
        """
        ...

    def cancel(self, handle: Any) -> None:
        """Cancel a previously scheduled callback if still pending.

        :param handle: Handle returned by :meth:`schedule_once`.
        """
        ...


class FakeScheduler:
    """Deterministic synchronous :class:`Scheduler` for Tier 1 unit tests."""

    def __init__(self) -> None:
        """Initialize the virtual clock at ``0`` ms with no pending callbacks."""
        self._now_ms = 0
        self._next_id = 0
        self._tasks: dict[int, tuple[int, Callable[[], None]]] = {}

    @property
    def pending_count(self) -> int:
        """Return the number of currently scheduled, uncancelled callbacks."""
        return len(self._tasks)

    def schedule_once(self, delay_ms: int, fn: Callable[[], None]) -> int:
        """Schedule ``fn`` at ``now + delay_ms`` on the virtual clock.

        :param delay_ms: Non-negative delay in milliseconds.
        :param fn: Callback to invoke when the virtual clock reaches the due time.
        :returns: Integer timer handle.
        """
        self._next_id += 1
        handle = self._next_id
        self._tasks[handle] = (self._now_ms + max(0, int(delay_ms)), fn)
        return handle

    def cancel(self, handle: Any) -> None:
        """Cancel ``handle`` if still pending.

        :param handle: Timer handle returned by :meth:`schedule_once`.
        """
        self._tasks.pop(handle, None)

    def advance(self, delta_ms: int) -> None:
        """Advance the virtual clock by ``delta_ms`` and run due callbacks in order.

        :param delta_ms: Elapsed milliseconds to advance.
        """
        target = self._now_ms + max(0, int(delta_ms))
        while True:
            due = [
                (due_ms, hid, fn)
                for hid, (due_ms, fn) in self._tasks.items()
                if due_ms <= target
            ]
            if not due:
                break
            due.sort(key=lambda item: (item[0], item[1]))
            due_ms, hid, fn = due[0]
            self._now_ms = due_ms
            self._tasks.pop(hid, None)
            fn()
        self._now_ms = target


def desc_channel_name(channel_name: str) -> str:
    """Return the EPICS ``.DESC`` PV name for ``channel_name``, stripping any existing ``.FIELD``.

    :param channel_name: Primary PV name (e.g. ``'DEV:SIG'`` or ``'DEV:SIG.RBV'``).
    :returns: Description PV name (e.g. ``'DEV:SIG.DESC'``).
    """
    return f"{channel_name.split('.', 1)[0]}.DESC"


def coerce_value(raw: Any, metadata: ChannelMetadata) -> Any:
    """Coerce ``raw`` to the Python type expected by ``metadata.data_type``.

    :param raw: User-entered or widget-emitted value.
    :param metadata: Normalized :class:`ChannelMetadata` for the target channel.
    :returns: Coerced value ready for :meth:`Channel.put`.
    :raises ValueError: If ``raw`` cannot be converted to the target numeric type.
    """
    dtype = metadata.data_type
    if dtype in _FLOAT_TYPES:
        return _coerce_float(raw)
    if dtype in _INT_TYPES:
        return _coerce_int(raw)
    if dtype == 'char':
        if metadata.count > 1:
            return str(raw)
        return _coerce_int(raw)
    if dtype == 'string':
        return str(raw)
    return raw


def _coerce_float(raw: Any) -> float:
    """Convert ``raw`` to a finite ``float``, raising ``ValueError`` on bad inputs."""
    if raw is None or isinstance(raw, bool):
        raise ValueError(f'Cannot coerce {raw!r} to float')
    try:
        val = float(raw)
    except (TypeError, ValueError) as err:
        raise ValueError(f'Cannot coerce {raw!r} to float') from err
    if not math.isfinite(val):
        raise ValueError(f'Non-finite float value: {raw!r}')
    return val


def _coerce_int(raw: Any) -> int:
    """Convert ``raw`` to ``int``, rounding finite float-like inputs."""
    if raw is None:
        raise ValueError('Cannot coerce None to int')
    if isinstance(raw, bool):
        return int(raw)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise ValueError(f'Non-finite int value: {raw!r}')
        return int(round(raw))
    text = str(raw).strip()
    try:
        return int(text)
    except ValueError:
        return int(round(_coerce_float(text)))


def format_value(
    value: Any,
    metadata: ChannelMetadata,
    *,
    is_active: bool = True,
    char_value: str = '',
    precision: int = -1,
    scientific: bool = False,
    show_units: bool = False,
    color: str | None = None,
    markup: bool = False,
) -> str:
    """Format a PV value for display or editable entry widgets.

    :param value: Latest PV value.
    :param metadata: Normalized :class:`ChannelMetadata`.
    :param is_active: When ``False``, returns the disconnected indicator ``'⚠'``.
    :param char_value: String representation provided by the channel.
    :param precision: Widget precision override (``< 0`` uses ``metadata.precision``).
    :param scientific: When ``True``, format floats using significant-figure scientific format.
    :param show_units: When ``True``, append ``metadata.units`` if non-empty.
    :param color: Optional Pango foreground color; implies markup escaping and
        wrapping in ``<span color="...">...</span>``.
    :param markup: When ``True``, escape Pango markup characters (``&``, ``<``, ``>``).
    :returns: Formatted display string.
    """
    if not is_active:
        return '⚠'

    suffix = f' {metadata.units}' if show_units and metadata.units else ''
    dtype = metadata.data_type

    if dtype == 'enum':
        try:
            text = f'{metadata.enum_strs[int(value)]}{suffix}'
        except (IndexError, TypeError, ValueError):
            text = f'{"" if value is None else value}{suffix}'
    elif dtype in _FLOAT_TYPES:
        if value is None:
            text = ''
        else:
            digits = precision if precision >= 0 else metadata.precision
            if digits <= 0:
                text = f'{value:g}{suffix}'
            elif scientific:
                text = f'{value:.{digits + 1}g}{suffix}'
            else:
                text = f'{value:.{digits}f}{suffix}'
    else:
        raw_text = char_value if char_value else ('' if value is None else str(value))
        cleaned = raw_text.strip('"').strip("'")
        text = f'{cleaned}{suffix}'

    if color:
        escaped = html.escape(text, quote=False)
        escaped_color = html.escape(color, quote=True)
        return f'<span color="{escaped_color}">{escaped}</span>'
    if markup:
        return html.escape(text, quote=False)
    return text


class _TrailingThrottle:
    """Internal trailing-edge throttle helper backed by a :class:`Scheduler`."""

    def __init__(
        self,
        delay_ms: int,
        scheduler: Scheduler | None,
        callback: Callable[[Any], None],
    ) -> None:
        self._delay_ms = delay_ms
        self._scheduler = scheduler
        self._callback = callback
        self._timer_handle: Any = None
        self._pending: Any = _UNSET
        self._cancelled = False

    def set_scheduler(self, scheduler: Scheduler) -> None:
        """Attach a default scheduler when none was provided at construction."""
        if self._scheduler is None:
            self._scheduler = scheduler

    def push(self, value: Any) -> None:
        """Deliver ``value`` immediately when idle or coalesce during cooldown."""
        if self._cancelled:
            return
        if self._delay_ms <= 0 or self._scheduler is None:
            self._callback(value)
            return
        if self._timer_handle is None:
            self._callback(value)
            if not self._cancelled:
                self._timer_handle = self._scheduler.schedule_once(self._delay_ms, self._flush)
        else:
            self._pending = value

    def cancel(self) -> None:
        """Cancel any pending cooldown timer and drop coalesced values."""
        self._cancelled = True
        if self._timer_handle is not None and self._scheduler is not None:
            self._scheduler.cancel(self._timer_handle)
        self._timer_handle = None
        self._pending = _UNSET

    def _flush(self) -> None:
        """Deliver the coalesced trailing value if one arrived during cooldown."""
        self._timer_handle = None
        if self._cancelled:
            return
        if self._pending is not _UNSET:
            value = self._pending
            self._pending = _UNSET
            self._callback(value)
            if not self._cancelled and self._scheduler is not None:
                self._timer_handle = self._scheduler.schedule_once(self._delay_ms, self._flush)


class _BaseBinding:
    """Shared lifecycle, listener, write-guard, and restore machinery for PV bindings."""

    def __init__(
        self,
        *,
        scheduler: Scheduler | None,
        restore_delay_ms: int,
        on_restore: Callable[[], None] | None,
    ) -> None:
        self._scheduler = scheduler
        self._handles: list[tuple[Channel, Handle]] = []
        self._throttles: list[_TrailingThrottle] = []
        self._closed = False
        self._applying_depth = 0
        self._restore_delay_ms = restore_delay_ms
        self._on_restore = on_restore
        self._restore_handle: Any = None
        self._active_listeners: list[Callable[[bool], None]] = []
        self._alarm_listeners: list[Callable[[Alarm], None]] = []

    def ensure_scheduler(self, scheduler: Scheduler) -> None:
        """Attach ``scheduler`` as the default if none was supplied at construction.

        :param scheduler: Fallback :class:`Scheduler` (for example ``GLibScheduler``).
        """
        if self._scheduler is None:
            self._scheduler = scheduler
        for throttle in self._throttles:
            throttle.set_scheduler(scheduler)

    def add_active_listener(self, listener: Callable[[bool], None]) -> None:
        """Register an additional ``active`` listener.

        :param listener: Callback invoked with the new connection state.
        """
        self._active_listeners.append(listener)

    def add_alarm_listener(self, listener: Callable[[Alarm], None]) -> None:
        """Register an additional ``alarm`` listener.

        :param listener: Callback invoked with the new :class:`Alarm` severity.
        """
        self._alarm_listeners.append(listener)

    @contextmanager
    def applying_update(self) -> Iterator[None]:
        """Suppress re-entrant writes while updating widget state from a PV."""
        self._applying_depth += 1
        try:
            yield
        finally:
            self._applying_depth -= 1

    def schedule_restore(self) -> None:
        """Schedule (or reschedule) the cancellable focus-out restore callback."""
        self.cancel_restore()
        if (
            self._closed
            or self._restore_delay_ms <= 0
            or self._on_restore is None
            or self._scheduler is None
        ):
            return
        self._restore_handle = self._scheduler.schedule_once(
            self._restore_delay_ms,
            self._fire_restore,
        )

    def cancel_restore(self) -> None:
        """Cancel any pending focus-out restore timer."""
        if self._restore_handle is not None and self._scheduler is not None:
            self._scheduler.cancel(self._restore_handle)
        self._restore_handle = None

    def _write_channel(self, ch: Channel, raw: Any, *, coerce: bool, label: str) -> bool:
        """Guard, optionally coerce, and write ``raw`` to ``ch``."""
        if self._closed or self._applying_depth > 0 or not ch.is_active():
            return False
        value = raw
        if coerce:
            try:
                value = coerce_value(raw, ch.metadata)
            except ValueError as err:
                logger.warning('%s: invalid value %r: %s', label, raw, err)
                return False
        return ch.put(value)

    def _teardown_common(self) -> None:
        """Cancel timers and disconnect all registered channel signal handles."""
        self.cancel_restore()
        for throttle in self._throttles:
            throttle.cancel()
        for ch, handle in self._handles:
            ch.disconnect(handle)
        self._handles.clear()

    def _fire_restore(self) -> None:
        """Invoke ``on_restore`` when the restore timer elapses."""
        self._restore_handle = None
        if not self._closed and self._on_restore is not None:
            self._on_restore()

    def _notify_active(self, _ch: Channel, connected: bool) -> None:
        """Forward connection events to registered active listeners."""
        if self._closed:
            return
        for listener in list(self._active_listeners):
            listener(connected)

    def _notify_alarm(self, _ch: Channel, alarm: Alarm) -> None:
        """Forward alarm events to registered alarm listeners."""
        if self._closed:
            return
        for listener in list(self._alarm_listeners):
            listener(alarm)


class PVBinding(_BaseBinding):
    """Single-PV binding composing Channel lifecycle, throttling, formatting, and write-guarding."""

    def __init__(
        self,
        channel_name: str,
        *,
        channel_factory: ChannelFactory | None = None,
        scheduler: Scheduler | None = None,
        on_change: Callable[[Any], None] | None = None,
        on_active: Callable[[bool], None] | None = None,
        on_alarm: Callable[[Alarm], None] | None = None,
        desc_fallback: bool = False,
        on_desc: Callable[[str], None] | None = None,
        throttle_ms: int = 0,
        restore_delay_ms: int = 0,
        on_restore: Callable[[], None] | None = None,
    ) -> None:
        """Open a primary :class:`Channel` (and optional ``.DESC`` channel) and wire callbacks.

        :param channel_name: Primary Process Variable name.
        :param channel_factory: Optional per-widget factory override; defaults to
            :func:`gtkdm.channels.get_channel_factory`.
        :param scheduler: Optional :class:`Scheduler` for throttling and restore timers.
        :param on_change: Callback invoked with each (optionally throttled) PV value.
        :param on_active: Callback invoked with connection state changes.
        :param on_alarm: Callback invoked with :class:`Alarm` changes.
        :param desc_fallback: When ``True``, also subscribe to ``<record>.DESC``.
        :param on_desc: Callback invoked with the ``.DESC`` string value.
        :param throttle_ms: Trailing-edge throttle window in milliseconds (``0`` disables).
        :param restore_delay_ms: Focus-out restore delay in milliseconds (``0`` disables).
        :param on_restore: Callback invoked when the restore timer fires.
        """
        super().__init__(
            scheduler=scheduler,
            restore_delay_ms=restore_delay_ms,
            on_restore=on_restore,
        )
        factory = get_channel_factory() if channel_factory is None else channel_factory
        self._channel_name = channel_name
        self._channel: Channel = factory(channel_name)
        self._desc_channel: Channel | None = None

        if on_active is not None:
            self._active_listeners.append(on_active)
        if on_alarm is not None:
            self._alarm_listeners.append(on_alarm)

        self._handles.append((self._channel, self._channel.connect('active', self._notify_active)))
        self._handles.append((self._channel, self._channel.connect('alarm', self._notify_alarm)))

        if on_change is not None:
            throttle = _TrailingThrottle(throttle_ms, scheduler, on_change)
            self._throttles.append(throttle)
            self._handles.append(
                (self._channel, self._channel.connect('changed', lambda _ch, val: throttle.push(val)))
            )

        if desc_fallback and channel_name:
            self._desc_channel = factory(desc_channel_name(channel_name))
            if on_desc is not None:
                self._handles.append(
                    (
                        self._desc_channel,
                        self._desc_channel.connect(
                            'changed',
                            lambda _ch, val: on_desc('' if val is None else str(val)),
                        ),
                    )
                )

    @property
    def channel(self) -> Channel:
        """Return the primary :class:`Channel` handle."""
        return self._channel

    @property
    def is_connected(self) -> bool:
        """Return ``True`` when open and the primary channel is connected."""
        return not self._closed and self._channel.is_active()

    @property
    def metadata(self) -> ChannelMetadata:
        """Return the primary channel's normalized :class:`ChannelMetadata`."""
        return self._channel.metadata

    @property
    def tooltip_text(self) -> str:
        """Return tooltip text identifying the bound PV."""
        return self._channel_name

    def write(self, raw: Any, *, coerce: bool = True) -> bool:
        """Guard, optionally coerce, and write ``raw`` to the primary channel.

        :param raw: Value to write.
        :param coerce: When ``True``, coerce ``raw`` via :func:`coerce_value`.
        :returns: ``True`` if the channel accepted the write, ``False`` otherwise.
        """
        return self._write_channel(self._channel, raw, coerce=coerce, label=self._channel_name)

    def format_value(
        self,
        value: Any,
        *,
        precision: int = -1,
        scientific: bool = False,
        show_units: bool = False,
        color: str | None = None,
        markup: bool = False,
    ) -> str:
        """Format ``value`` using the primary channel's live state and metadata.

        :param value: Value to format.
        :param precision: Widget precision override (``< 0`` uses metadata precision).
        :param scientific: When ``True``, use scientific notation for floats.
        :param show_units: When ``True``, append engineering units.
        :param color: Optional Pango foreground color.
        :param markup: When ``True``, escape Pango markup characters.
        :returns: Formatted display string.
        """
        return format_value(
            value,
            self._channel.metadata,
            is_active=self.is_connected,
            char_value=self._channel.char_value,
            precision=precision,
            scientific=scientific,
            show_units=show_units,
            color=color,
            markup=markup,
        )

    def close(self) -> None:
        """Disconnect all signals, cancel all timers, and close channels idempotently."""
        if self._closed:
            return
        self._closed = True
        self._teardown_common()
        self._channel.close()
        if self._desc_channel is not None:
            self._desc_channel.close()


class MultiPVBinding(_BaseBinding):
    """Multi-PV binding composing named roles with optional channel deduplication."""

    def __init__(
        self,
        roles: dict[str, str],
        *,
        primary_role: str | None = None,
        channel_factory: ChannelFactory | None = None,
        scheduler: Scheduler | None = None,
        deduplicate: bool = True,
        on_change: dict[str, Callable[[Any], None]] | None = None,
        on_active: dict[str, Callable[[bool], None]] | None = None,
        on_alarm: dict[str, Callable[[Alarm], None]] | None = None,
        throttle_ms: dict[str, int] | None = None,
        restore_delay_ms: int = 0,
        on_restore: Callable[[], None] | None = None,
    ) -> None:
        """Open named :class:`Channel` roles and wire per-role callbacks.

        :param roles: Mapping of role name (e.g. ``'target'``, ``'feedback'``) to PV name.
        :param primary_role: Role driving :attr:`is_connected` and bridge active/alarm
            listeners; defaults to the first role in ``roles``.
        :param channel_factory: Optional per-widget factory override.
        :param scheduler: Optional :class:`Scheduler` for throttling and restore timers.
        :param deduplicate: When ``True``, roles sharing the same non-empty PV name
            share a single :class:`Channel` handle.
        :param on_change: Optional per-role ``changed`` callbacks.
        :param on_active: Optional per-role ``active`` callbacks.
        :param on_alarm: Optional per-role ``alarm`` callbacks.
        :param throttle_ms: Optional per-role trailing-edge throttle windows in ms.
        :param restore_delay_ms: Focus-out restore delay in milliseconds (``0`` disables).
        :param on_restore: Callback invoked when the restore timer fires.
        """
        super().__init__(
            scheduler=scheduler,
            restore_delay_ms=restore_delay_ms,
            on_restore=on_restore,
        )
        factory = get_channel_factory() if channel_factory is None else channel_factory
        self._role_names: dict[str, str] = dict(roles)
        self._primary_role = primary_role or next(iter(roles), '')
        self._channels: dict[str, Channel] = {}
        self._unique_channels: list[Channel] = []

        by_name: dict[str, Channel] = {}
        for role, pv_name in self._role_names.items():
            if deduplicate and pv_name and pv_name in by_name:
                ch = by_name[pv_name]
            else:
                ch = factory(pv_name)
                if pv_name:
                    by_name[pv_name] = ch
                self._unique_channels.append(ch)
            self._channels[role] = ch

        change_cbs = on_change or {}
        active_cbs = on_active or {}
        alarm_cbs = on_alarm or {}
        throttle_cfg = throttle_ms or {}

        for role, ch in self._channels.items():
            if role in active_cbs:
                cb = active_cbs[role]
                self._handles.append((ch, ch.connect('active', self._wrap(cb))))
            if role in alarm_cbs:
                cb = alarm_cbs[role]
                self._handles.append((ch, ch.connect('alarm', self._wrap(cb))))
            if role in change_cbs:
                throttle = _TrailingThrottle(
                    throttle_cfg.get(role, 0),
                    scheduler,
                    change_cbs[role],
                )
                self._throttles.append(throttle)
                self._handles.append(
                    (ch, ch.connect('changed', self._wrap(throttle.push)))
                )

        if self._primary_role in self._channels:
            primary = self._channels[self._primary_role]
            self._handles.append((primary, primary.connect('active', self._notify_active)))
            self._handles.append((primary, primary.connect('alarm', self._notify_alarm)))

    def channel(self, role: str) -> Channel:
        """Return the :class:`Channel` handle bound to ``role``.

        :param role: Role name from ``roles``.
        :returns: Bound :class:`Channel`.
        """
        return self._channels[role]

    @property
    def is_connected(self) -> bool:
        """Return ``True`` when open and the primary role channel is connected."""
        if self._closed or self._primary_role not in self._channels:
            return False
        return self._channels[self._primary_role].is_active()

    @property
    def tooltip_text(self) -> str:
        """Return unique non-empty PV names joined by ``',\\n'``."""
        unique = list(dict.fromkeys(name for name in self._role_names.values() if name))
        return ',\n'.join(unique)

    def write(self, role: str, raw: Any, *, coerce: bool = True) -> bool:
        """Guard, optionally coerce, and write ``raw`` to ``role``'s channel.

        :param role: Role name to write to.
        :param raw: Value to write.
        :param coerce: When ``True``, coerce ``raw`` via :func:`coerce_value`.
        :returns: ``True`` if the channel accepted the write, ``False`` otherwise.
        """
        if role not in self._channels:
            return False
        ch = self._channels[role]
        return self._write_channel(ch, raw, coerce=coerce, label=f'{ch.name} ({role})')

    def close(self) -> None:
        """Disconnect all signals, cancel all timers, and close all unique channels idempotently."""
        if self._closed:
            return
        self._closed = True
        self._teardown_common()
        for ch in self._unique_channels:
            ch.close()

    def _wrap(self, fn: Callable[[Any], None]) -> Callable[[Channel, Any], None]:
        """Guard a role callback against firing after :meth:`close`."""
        def _handler(_ch: Channel, payload: Any) -> None:
            if not self._closed:
                fn(payload)

        return _handler
