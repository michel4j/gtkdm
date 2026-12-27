"""Pure-Python Channel seam, adapters, and process-level Channel provider.

Defines the :class:`Channel` protocol, seam-owned :class:`Alarm` and
:class:`ChannelMetadata` types, and swappable adapters (:class:`NoOpChannel`,
:class:`FakeChannelFactory`, :class:`GepicsChannelAdapter`) so Monitors,
Controls, and unit tests remain decoupled from ``gepics`` and ``epics``.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Iterator, Literal, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

Handle = int
SignalName = Literal['changed', 'active', 'alarm']
ChannelFactory = Callable[[str], 'Channel']

VALID_SIGNALS = frozenset({'changed', 'active', 'alarm'})


class _SignalDispatcher:
    """Internal per-handle signal subscription table shared by channel adapters."""

    def __init__(self) -> None:
        self._next_handle = 0
        self._handlers: dict[Handle, tuple[str, Callable[..., Any]]] = {}

    def connect(
        self,
        signal: str,
        handler: Callable[..., Any],
        *,
        closed: bool = False,
        record: bool = True,
    ) -> Handle:
        """Validate ``signal`` and register ``handler`` when open and recording."""
        if signal not in VALID_SIGNALS:
            raise ValueError(f'Unknown channel signal: {signal!r}')
        self._next_handle += 1
        handle = self._next_handle
        if record and not closed:
            self._handlers[handle] = (signal, handler)
        return handle

    def disconnect(self, handle: Handle) -> None:
        """Remove a registered handler by handle."""
        self._handlers.pop(handle, None)

    def clear(self) -> None:
        """Remove all registered handlers."""
        self._handlers.clear()

    def dispatch(self, signal: str, sender: Any, payload: Any) -> None:
        """Invoke all handlers subscribed to ``signal``."""
        for sig, handler in list(self._handlers.values()):
            if sig == signal:
                handler(sender, payload)


class Alarm(Enum):
    """Control-system alarm severity levels matching the domain glossary."""

    NORMAL = 0
    MINOR = 1
    MAJOR = 2
    INVALID = 3


@dataclass(frozen=True)
class ChannelMetadata:
    """Normalized control-system metadata associated with a :class:`Channel`.

    :param data_type: Normalized base DBR type name with ``time_`` and
        ``ctrl_`` prefixes stripped (e.g. ``'float'``, ``'enum'``, ``''``).
    :param count: Element count (``1`` for scalar PVs, ``> 1`` for arrays).
    :param units: Engineering units string.
    :param precision: Display decimal precision.
    :param enum_strs: Ordered enumeration state labels.
    :param alarm_limits: Tuple ``(lolo, lo, hi, hihi)`` when available.
    :param ctrl_limits: Tuple ``(low, high)`` when available.
    """

    data_type: str = ''
    count: int = 1
    units: str = ''
    precision: int = 0
    enum_strs: tuple[str, ...] = ()
    alarm_limits: tuple[float, float, float, float] | None = None
    ctrl_limits: tuple[float, float] | None = None


@runtime_checkable
class Channel(Protocol):
    """Protocol for a single widget's handle to a named control-system PV."""

    @property
    def name(self) -> str:
        """Return the Process Variable name."""
        ...

    @property
    def value(self) -> Any:
        """Return the latest PV value, or ``None`` if unavailable."""
        ...

    @property
    def char_value(self) -> str:
        """Return the string representation of the latest PV value."""
        ...

    @property
    def metadata(self) -> ChannelMetadata:
        """Return the latest normalized :class:`ChannelMetadata`."""
        ...

    def is_active(self) -> bool:
        """Return ``True`` when the underlying channel is connected."""
        ...

    def connect(self, signal: str, handler: Callable[..., Any]) -> Handle:
        """Subscribe ``handler`` to ``signal`` (``'changed'``, ``'active'``, or ``'alarm'``).

        :param signal: Signal name to subscribe to.
        :param handler: Callback invoked when the signal fires.
        :returns: Subscription handle usable with :meth:`disconnect`.
        """
        ...

    def disconnect(self, handle: Handle) -> None:
        """Remove a previously registered signal subscription.

        :param handle: Handle returned by :meth:`connect`.
        """
        ...

    def put(self, value: Any) -> bool:
        """Write ``value`` asynchronously without blocking the caller.

        :param value: Value to write to the channel.
        :returns: ``True`` if the write was accepted, ``False`` on failure or
            when disconnected/closed.
        """
        ...

    def close(self) -> None:
        """Release all subscriptions and resources; safe to call repeatedly."""
        ...


class NoOpChannel:
    """Glade-safe :class:`Channel` adapter that never connects or performs I/O."""

    def __init__(self, name: str) -> None:
        """Initialize a disconnected no-op channel handle.

        :param name: Process Variable name.
        """
        self._name = name
        self._metadata = ChannelMetadata()
        self._dispatcher = _SignalDispatcher()

    @property
    def name(self) -> str:
        """Return the Process Variable name."""
        return self._name

    @property
    def value(self) -> Any:
        """Return ``None`` (no-op channels never hold live values)."""
        return None

    @property
    def char_value(self) -> str:
        """Return an empty string."""
        return ''

    @property
    def metadata(self) -> ChannelMetadata:
        """Return default empty :class:`ChannelMetadata`."""
        return self._metadata

    def is_active(self) -> bool:
        """Return ``False`` (no-op channels are never connected)."""
        return False

    def connect(self, signal: str, handler: Callable[..., Any]) -> Handle:
        """Accept a subscription and return a unique dummy handle.

        :param signal: Signal name (``'changed'``, ``'active'``, or ``'alarm'``).
        :param handler: Ignored callback.
        :returns: Dummy handle.
        :raises ValueError: If ``signal`` is not a recognized signal name.
        """
        return self._dispatcher.connect(signal, handler, record=False)

    def disconnect(self, handle: Handle) -> None:
        """Silently ignore handle disconnection.

        :param handle: Dummy handle returned by :meth:`connect`.
        """

    def put(self, value: Any) -> bool:
        """Ignore writes and return ``False``.

        :param value: Ignored value.
        :returns: Always ``False``.
        """
        return False

    def close(self) -> None:
        """Idempotent no-op teardown."""


class FakePVState:
    """Shared in-memory backing state for a single PV name in tests."""

    def __init__(self, name: str) -> None:
        """Initialize backing state for ``name``.

        :param name: Process Variable name.
        """
        self.name = name
        self.connected = False
        self.value: Any = None
        self.char_value = ''
        self.alarm = Alarm.NORMAL
        self.metadata = ChannelMetadata()
        self.puts: list[Any] = []
        self.put_succeeds = True
        self._handles: list[FakeChannel] = []

    def _attach(self, handle: FakeChannel) -> None:
        """Register an open handle to receive events for this PV."""
        self._handles.append(handle)

    def _detach(self, handle: FakeChannel) -> None:
        """Unregister a closed handle without affecting sibling handles."""
        if handle in self._handles:
            self._handles.remove(handle)

    def emit_active(
        self,
        connected: bool,
        metadata: ChannelMetadata | None = None,
    ) -> None:
        """Update connection state and optional metadata, then notify open handles.

        :param connected: New connection state.
        :param metadata: Optional :class:`ChannelMetadata` applied before
            notifying subscribers.
        """
        if metadata is not None:
            self.metadata = metadata
        self.connected = connected
        for handle in list(self._handles):
            handle._dispatch('active', connected)

    def emit_change(self, value: Any, char_value: str | None = None) -> None:
        """Update the PV value and notify all open handles.

        :param value: New PV value.
        :param char_value: Optional string form; defaults to ``str(value)``
            (or ``''`` when ``value is None``).
        """
        self.value = value
        if char_value is not None:
            self.char_value = char_value
        else:
            self.char_value = '' if value is None else str(value)
        for handle in list(self._handles):
            handle._dispatch('changed', value)

    def emit_alarm(self, alarm: Alarm) -> None:
        """Update the PV alarm severity and notify all open handles.

        :param alarm: New :class:`Alarm` severity.
        """
        self.alarm = alarm
        for handle in list(self._handles):
            handle._dispatch('alarm', alarm)


class FakeChannel:
    """Independent per-widget :class:`Channel` handle backed by :class:`FakePVState`."""

    def __init__(self, state: FakePVState) -> None:
        """Attach a new handle to ``state``.

        :param state: Shared backing state for this PV name.
        """
        self._state = state
        self._closed = False
        self._dispatcher = _SignalDispatcher()
        state._attach(self)

    @property
    def name(self) -> str:
        """Return the Process Variable name."""
        return self._state.name

    @property
    def value(self) -> Any:
        """Return the backing PV's latest value."""
        return self._state.value

    @property
    def char_value(self) -> str:
        """Return the backing PV's string value."""
        return self._state.char_value

    @property
    def metadata(self) -> ChannelMetadata:
        """Return the backing PV's normalized :class:`ChannelMetadata`."""
        return self._state.metadata

    @property
    def closed(self) -> bool:
        """Return ``True`` once :meth:`close` has been called on this handle."""
        return self._closed

    def is_active(self) -> bool:
        """Return ``True`` when this handle is open and the backing PV is connected."""
        return not self._closed and self._state.connected

    def connect(self, signal: str, handler: Callable[..., Any]) -> Handle:
        """Register ``handler`` for ``signal`` on this handle.

        :param signal: Signal name (``'changed'``, ``'active'``, or ``'alarm'``).
        :param handler: Callback invoked with ``(channel, payload)``.
        :returns: Subscription handle usable with :meth:`disconnect`.
        :raises ValueError: If ``signal`` is not a recognized signal name.
        """
        return self._dispatcher.connect(signal, handler, closed=self._closed)

    def disconnect(self, handle: Handle) -> None:
        """Remove the subscription identified by ``handle``.

        :param handle: Handle returned by :meth:`connect`.
        """
        self._dispatcher.disconnect(handle)

    def put(self, value: Any) -> bool:
        """Record a non-blocking write when open, connected, and allowed.

        :param value: Value to write.
        :returns: ``True`` if recorded, ``False`` otherwise.
        """
        if self._closed or not self._state.connected or not self._state.put_succeeds:
            return False
        self._state.puts.append(value)
        return True

    def close(self) -> None:
        """Detach this handle from the backing state without affecting siblings."""
        if self._closed:
            return
        self._closed = True
        self._dispatcher.clear()
        self._state._detach(self)

    def _dispatch(self, signal: str, payload: Any) -> None:
        """Deliver ``signal`` to handlers registered on this handle."""
        if self._closed:
            return
        self._dispatcher.dispatch(signal, self, payload)


class FakeChannelFactory:
    """Pure-Python synchronous Channel factory for unit and GTK widget tests."""

    def __init__(self) -> None:
        """Initialize an empty registry of :class:`FakePVState` instances."""
        self._pvs: dict[str, FakePVState] = {}

    def pv(self, name: str) -> FakePVState:
        """Return (creating if needed) the shared backing state for ``name``.

        :param name: Process Variable name.
        :returns: Backing :class:`FakePVState` for ``name``.
        """
        state = self._pvs.get(name)
        if state is None:
            state = FakePVState(name)
            self._pvs[name] = state
        return state

    def __call__(self, name: str) -> FakeChannel:
        """Create a fresh independent :class:`FakeChannel` handle for ``name``.

        :param name: Process Variable name.
        :returns: New :class:`FakeChannel` handle.
        """
        return FakeChannel(self.pv(name))


def _normalize_data_type(raw_type: Any) -> str:
    """Strip ``time_`` and ``ctrl_`` prefixes from an EPICS DBR type name."""
    if not raw_type:
        return ''
    text = str(raw_type)
    for prefix in ('time_', 'ctrl_'):
        if text.startswith(prefix):
            return text[len(prefix):]
    return text


def _normalize_alarm(raw_alarm: Any) -> Alarm:
    """Convert a ``gepics.Alarm``, integer severity, or name into :class:`Alarm`."""
    if isinstance(raw_alarm, Alarm):
        return raw_alarm
    val = getattr(raw_alarm, 'value', raw_alarm)
    try:
        return Alarm(int(val))
    except (ValueError, TypeError):
        name = getattr(raw_alarm, 'name', str(raw_alarm)).upper()
        return Alarm.__members__.get(name, Alarm.INVALID)


def _extract_metadata(meta: dict[str, Any] | None, pv: Any) -> ChannelMetadata:
    """Build normalized :class:`ChannelMetadata` from a ctrlvars dict and PV."""
    data = meta if isinstance(meta, dict) else {}

    def _get(key: str, default: Any = None) -> Any:
        if key in data and data[key] is not None:
            return data[key]
        val = getattr(pv, key, default)
        return default if val is None else val

    data_type = _normalize_data_type(_get('type', ''))
    count = int(_get('count', 1) or 1)
    units = str(_get('units', '') or '')
    precision = int(_get('precision', 0) or 0)

    raw_enums = _get('enum_strs', ())
    enum_strs = tuple(str(item) for item in raw_enums) if raw_enums else ()

    lolo = _get('lower_alarm_limit', None)
    lo = _get('lower_warning_limit', None)
    hi = _get('upper_warning_limit', None)
    hihi = _get('upper_alarm_limit', None)
    alarm_limits: tuple[float, float, float, float] | None = None
    if None not in (lolo, lo, hi, hihi):
        alarm_limits = (float(lolo), float(lo), float(hi), float(hihi))

    ctrl_lo = _get('lower_ctrl_limit', None)
    ctrl_hi = _get('upper_ctrl_limit', None)
    ctrl_limits: tuple[float, float] | None = None
    if None not in (ctrl_lo, ctrl_hi):
        ctrl_limits = (float(ctrl_lo), float(ctrl_hi))

    return ChannelMetadata(
        data_type=data_type,
        count=count,
        units=units,
        precision=precision,
        enum_strs=enum_strs,
        alarm_limits=alarm_limits,
        ctrl_limits=ctrl_limits,
    )


def _default_gepics_pv_factory(name: str) -> Any:
    """Lazily import ``gepics`` and instantiate a ``gepics.PV`` for ``name``."""
    import gepics

    return gepics.PV(name)


def _detach_raw_callbacks(pv: Any) -> None:
    """Defensively detach ``pv.on_change`` and ``pv.on_connect`` from ``pv.raw``."""
    raw = getattr(pv, 'raw', None)
    if raw is None:
        return

    on_change = getattr(pv, 'on_change', None)
    callbacks = getattr(raw, 'callbacks', None)
    remove_callback = getattr(raw, 'remove_callback', None)
    if on_change is not None and isinstance(callbacks, dict) and callable(remove_callback):
        matching = [
            idx
            for idx, entry in list(callbacks.items())
            if entry == on_change or (isinstance(entry, tuple) and entry and entry[0] == on_change)
        ]
        for idx in matching:
            try:
                remove_callback(idx)
            except Exception:  # pragma: no cover - defensive teardown
                logger.debug('Failed to remove callback %s from %s', idx, getattr(pv, 'name', ''))

    on_connect = getattr(pv, 'on_connect', None)
    conn_callbacks = getattr(raw, 'connection_callbacks', None)
    if on_connect is not None and isinstance(conn_callbacks, list):
        while on_connect in conn_callbacks:
            conn_callbacks.remove(on_connect)


class GepicsChannelAdapter:
    """Production :class:`Channel` adapter wrapping a ``gepics.PV`` handle."""

    def __init__(
        self,
        name: str,
        *,
        pv_factory: Callable[[str], Any] | None = None,
    ) -> None:
        """Create an independent ``gepics.PV``-backed channel handle.

        :param name: Process Variable name.
        :param pv_factory: Optional callable creating the underlying PV object;
            defaults to lazily importing and instantiating ``gepics.PV``.
        """
        factory = _default_gepics_pv_factory if pv_factory is None else pv_factory
        self._name = name
        self._pv = factory(name)
        self._metadata = ChannelMetadata()
        self._value: Any = None
        self._char_value: str = ''
        self._closed = False
        self._dispatcher = _SignalDispatcher()
        self._pv_signal_handles: list[int] = [
            self._pv.connect('active', self._on_pv_active),
            self._pv.connect('changed', self._on_pv_changed),
            self._pv.connect('alarm', self._on_pv_alarm),
        ]

    @property
    def name(self) -> str:
        """Return the Process Variable name."""
        return self._name

    @property
    def value(self) -> Any:
        """Return the latest cached PV value, or ``None`` if unavailable."""
        return self._value

    @property
    def char_value(self) -> str:
        """Return the cached string representation of the latest PV value."""
        return self._char_value

    @property
    def metadata(self) -> ChannelMetadata:
        """Return the latest normalized :class:`ChannelMetadata`."""
        return self._metadata

    def is_active(self) -> bool:
        """Return ``True`` when open and the wrapped PV is connected."""
        if self._closed:
            return False
        return bool(self._pv.is_active())

    def connect(self, signal: str, handler: Callable[..., Any]) -> Handle:
        """Subscribe ``handler`` to ``signal`` on this channel handle.

        :param signal: Signal name (``'changed'``, ``'active'``, or ``'alarm'``).
        :param handler: Callback invoked with ``(channel, payload)``.
        :returns: Subscription handle usable with :meth:`disconnect`.
        :raises ValueError: If ``signal`` is not a recognized signal name.
        """
        return self._dispatcher.connect(signal, handler, closed=self._closed)

    def disconnect(self, handle: Handle) -> None:
        """Remove a previously registered signal subscription.

        :param handle: Handle returned by :meth:`connect`.
        """
        self._dispatcher.disconnect(handle)

    def put(self, value: Any) -> bool:
        """Write ``value`` asynchronously without blocking.

        :param value: Value to write to the PV.
        :returns: ``True`` if the write succeeded, ``False`` if disconnected,
            closed, or rejected by the backend.
        """
        if self._closed or not self.is_active():
            return False
        try:
            result = self._pv.put(value)
        except Exception as err:
            logger.warning('%s: failed to put %r: %s', self._name, value, err)
            return False
        return result is not None and result is not False

    def close(self) -> None:
        """Disconnect GObject handlers and detach raw callbacks idempotently."""
        if self._closed:
            return
        self._closed = True
        self._dispatcher.clear()
        for hid in self._pv_signal_handles:
            try:
                self._pv.disconnect(hid)
            except Exception:  # pragma: no cover - defensive teardown
                logger.debug('Failed to disconnect GObject handle %s on %s', hid, self._name)
        self._pv_signal_handles.clear()
        _detach_raw_callbacks(self._pv)

    def _refresh_metadata(self) -> None:
        """Fetch ctrlvars from the wrapped PV and update :attr:`metadata`."""
        try:
            raw_meta = self._pv.get_with_metadata(form='ctrl', with_ctrlvars=True)
        except Exception as err:
            logger.warning('%s: failed to fetch metadata: %s', self._name, err)
            self._metadata = ChannelMetadata()
            return
        self._metadata = _extract_metadata(raw_meta, self._pv)
        if isinstance(raw_meta, dict) and raw_meta.get('value') is not None:
            self._value = raw_meta['value']
            if raw_meta.get('char_value') is not None:
                self._char_value = str(raw_meta['char_value'])
            elif not self._char_value:
                self._char_value = str(self._value)
        elif self._value is None:
            val = getattr(self._pv, 'value', None)
            if val is not None:
                self._value = val
                char_val = getattr(self._pv, 'char_value', None)
                self._char_value = str(val) if char_val is None else str(char_val)

    def _on_pv_active(self, _pv: Any, connected: bool) -> None:
        """Refresh metadata on connect, then dispatch ``'active'`` subscribers."""
        if self._closed:
            return
        is_connected = bool(connected)
        if is_connected:
            self._refresh_metadata()
        self._dispatcher.dispatch('active', self, is_connected)

    def _on_pv_changed(self, _pv: Any, value: Any) -> None:
        """Cache the latest value and dispatch ``'changed'`` subscribers."""
        if self._closed:
            return
        self._value = value
        char_val = getattr(self._pv, 'char_value', None)
        if char_val is None:
            self._char_value = '' if value is None else str(value)
        else:
            self._char_value = str(char_val)
        self._dispatcher.dispatch('changed', self, value)

    def _on_pv_alarm(self, _pv: Any, alarm: Any) -> None:
        """Normalize alarm severity and dispatch ``'alarm'`` subscribers."""
        if self._closed:
            return
        self._dispatcher.dispatch('alarm', self, _normalize_alarm(alarm))


_DEFAULT_FACTORY: ChannelFactory = NoOpChannel
_current_factory: ChannelFactory = _DEFAULT_FACTORY


def get_channel_factory() -> ChannelFactory:
    """Return the active process-level :class:`Channel` factory.

    Defaults to :class:`NoOpChannel` so bare imports remain Glade-safe.

    :returns: Active channel factory callable.
    """
    return _current_factory


def set_channel_factory(factory: ChannelFactory) -> None:
    """Set the active process-level :class:`Channel` factory.

    :param factory: Callable taking a PV name and returning a :class:`Channel`.
    """
    global _current_factory
    _current_factory = factory


def reset_channel_factory() -> None:
    """Restore the process-level :class:`Channel` factory to :class:`NoOpChannel`."""
    global _current_factory
    _current_factory = _DEFAULT_FACTORY


@contextmanager
def use_channel_factory(factory: ChannelFactory) -> Iterator[ChannelFactory]:
    """Temporarily activate ``factory`` for the duration of a ``with`` block.

    :param factory: Channel factory to activate inside the context.
    :returns: Context manager yielding ``factory`` and restoring the previous
        factory on exit.
    """
    previous = _current_factory
    set_channel_factory(factory)
    try:
        yield factory
    finally:
        set_channel_factory(previous)


def is_live_channel_factory() -> bool:
    """Return ``True`` when the active provider is not the no-op Glade default.

    :returns: ``False`` for :class:`NoOpChannel`, ``True`` otherwise.
    """
    return _current_factory is not _DEFAULT_FACTORY
