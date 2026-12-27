"""Unit tests for the :mod:`gtkdm.channels` seam and adapters."""

from __future__ import annotations

import ast
import inspect
import unittest

from gtkdm.channels import (
    Alarm,
    Channel,
    ChannelMetadata,
    FakeChannel,
    FakeChannelFactory,
    GepicsChannelAdapter,
    NoOpChannel,
    get_channel_factory,
    is_live_channel_factory,
    reset_channel_factory,
    set_channel_factory,
    use_channel_factory,
)


class TestChannelSeamAndNoOp(unittest.TestCase):
    """Verify seam types, pure-Python import hygiene, and NoOpChannel behavior."""

    def test_channels_module_has_no_top_level_gui_or_epics_imports(self) -> None:
        """``gtkdm.channels`` must not import gi, Gtk, gepics, or epics at top level."""
        import gtkdm.channels as channels_mod

        tree = ast.parse(inspect.getsource(channels_mod))
        top_level_imports: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level_imports.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level_imports.add(node.module.split('.')[0])

        forbidden = {'gi', 'gepics', 'epics'}
        self.assertEqual(top_level_imports & forbidden, set())

    def test_alarm_enum_members(self) -> None:
        """Alarm enum exposes NORMAL, MINOR, MAJOR, and INVALID."""
        self.assertEqual(
            [member.name for member in Alarm],
            ['NORMAL', 'MINOR', 'MAJOR', 'INVALID'],
        )

    def test_channel_metadata_defaults(self) -> None:
        """ChannelMetadata provides safe defaults for disconnected channels."""
        meta = ChannelMetadata()
        self.assertEqual(meta.data_type, '')
        self.assertEqual(meta.count, 1)
        self.assertEqual(meta.units, '')
        self.assertEqual(meta.precision, 0)
        self.assertEqual(meta.enum_strs, ())
        self.assertIsNone(meta.alarm_limits)
        self.assertIsNone(meta.ctrl_limits)

    def test_noop_channel_contract(self) -> None:
        """NoOpChannel satisfies Channel and silently no-ops all operations."""
        ch = NoOpChannel('DEV:PV')
        self.assertIsInstance(ch, Channel)
        self.assertEqual(ch.name, 'DEV:PV')
        self.assertFalse(ch.is_active())
        self.assertIsNone(ch.value)
        self.assertEqual(ch.char_value, '')
        self.assertEqual(ch.metadata, ChannelMetadata())
        self.assertFalse(ch.put(42))

        handle = ch.connect('changed', lambda *_: self.fail('NoOpChannel must not emit'))
        ch.disconnect(handle)
        ch.close()
        ch.close()  # idempotent


class TestFakeChannelFactory(unittest.TestCase):
    """Verify FakeChannelFactory shared state, fan-out, puts, and handle isolation."""

    def test_fan_out_and_per_widget_handle_isolation(self) -> None:
        """Closing one handle must not disconnect sibling handles on the same PV."""
        factory = FakeChannelFactory()
        h1 = factory('DEV:TEMP')
        h2 = factory('DEV:TEMP')
        self.assertIsInstance(h1, FakeChannel)
        self.assertIsInstance(h1, Channel)
        self.assertIsNot(h1, h2)

        events1: list[tuple[str, object]] = []
        events2: list[tuple[str, object]] = []
        h1.connect('active', lambda ch, conn: events1.append(('active', conn)))
        h1.connect('changed', lambda ch, val: events1.append(('changed', val)))
        h1.connect('alarm', lambda ch, alm: events1.append(('alarm', alm)))
        h2.connect('active', lambda ch, conn: events2.append(('active', conn)))
        h2.connect('changed', lambda ch, val: events2.append(('changed', val)))
        h2.connect('alarm', lambda ch, alm: events2.append(('alarm', alm)))

        pv = factory.pv('DEV:TEMP')
        meta = ChannelMetadata(data_type='float', units='C', precision=2)
        pv.emit_active(True, metadata=meta)
        pv.emit_change(23.5, char_value='23.50')
        pv.emit_alarm(Alarm.MINOR)

        self.assertEqual(h1.metadata, meta)
        self.assertEqual(h1.value, 23.5)
        self.assertEqual(h1.char_value, '23.50')
        self.assertTrue(h1.is_active())
        self.assertEqual(
            events1,
            [('active', True), ('changed', 23.5), ('alarm', Alarm.MINOR)],
        )
        self.assertEqual(events2, events1)

        # Close h1; h2 must remain fully subscribed
        h1.close()
        h1.close()  # idempotent
        self.assertTrue(h1.closed)
        self.assertFalse(h2.closed)

        pv.emit_change(24.0)
        self.assertEqual(len(events1), 3)
        self.assertEqual(events2[-1], ('changed', 24.0))

    def test_put_recording_and_disconnect_behavior(self) -> None:
        """Writes succeed and record when active; fail when disconnected or closed."""
        factory = FakeChannelFactory()
        ch = factory('DEV:SET')
        pv = factory.pv('DEV:SET')

        # Disconnected put returns False and is not recorded
        self.assertFalse(ch.put(1.0))
        self.assertEqual(pv.puts, [])

        pv.emit_active(True)
        self.assertTrue(ch.put(2.5))
        self.assertEqual(pv.puts, [2.5])

        # Simulated backend failure returns False
        pv.put_succeeds = False
        self.assertFalse(ch.put(3.5))
        self.assertEqual(pv.puts, [2.5])

        # Closed handle rejects writes even when PV is active
        pv.put_succeeds = True
        ch.close()
        self.assertFalse(ch.put(4.5))
        self.assertEqual(pv.puts, [2.5])

    def test_disconnect_single_handler(self) -> None:
        """disconnect(handle) unsubscribes only the specified handler."""
        factory = FakeChannelFactory()
        ch = factory('DEV:SIG')
        seen_a: list[object] = []
        seen_b: list[object] = []
        ha = ch.connect('changed', lambda _ch, val: seen_a.append(val))
        ch.connect('changed', lambda _ch, val: seen_b.append(val))

        ch.disconnect(ha)
        factory.pv('DEV:SIG').emit_change(7)
        self.assertEqual(seen_a, [])
        self.assertEqual(seen_b, [7])


class _StubRawPV:
    """Minimal stub for ``epics.PV`` callback tables used by GepicsChannelAdapter tests."""

    def __init__(self) -> None:
        self.callbacks: dict[int, tuple[object, dict[str, object]]] = {}
        self.connection_callbacks: list[object] = []
        self.removed_indices: list[int] = []

    def remove_callback(self, index: int) -> None:
        self.removed_indices.append(index)
        self.callbacks.pop(index, None)


class _StubGepicsAlarm:
    """Minimal stub mimicking ``gepics.Alarm`` enum members."""

    def __init__(self, name: str, value: int) -> None:
        self.name = name
        self.value = value


class _StubGepicsPV:
    """Minimal pure-Python stub mimicking ``gepics.PV`` without importing gepics."""

    def __init__(
        self,
        name: str,
        *,
        raw: _StubRawPV | None = None,
        ctrlvars: dict[str, object] | None = None,
        metadata_error: Exception | None = None,
        put_result: object = 1,
        put_error: Exception | None = None,
    ) -> None:
        self.name = name
        self.raw = raw if raw is not None else _StubRawPV()
        self.value: object = None
        self.char_value = ''
        self._active = False
        self._ctrlvars = ctrlvars
        self._metadata_error = metadata_error
        self._put_result = put_result
        self._put_error = put_error
        self.put_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
        self._next_hid = 0
        self._handlers: dict[int, tuple[str, object]] = {}
        self.disconnected_handles: list[int] = []

        # Register callbacks on raw just like real gepics.PV
        idx = len(self.raw.callbacks) + 1
        self.raw.callbacks[idx] = (self.on_change, {})
        self.raw.connection_callbacks.append(self.on_connect)

    def on_change(self, **kwargs: object) -> None:
        pass

    def on_connect(self, **kwargs: object) -> None:
        pass

    def is_active(self) -> bool:
        return self._active

    def get_with_metadata(
        self,
        *,
        form: str | None = None,
        with_ctrlvars: bool = True,
    ) -> dict[str, object] | None:
        self.last_metadata_kwargs = {'form': form, 'with_ctrlvars': with_ctrlvars}
        if self._metadata_error is not None:
            raise self._metadata_error
        return self._ctrlvars

    def connect(self, signal: str, handler: object) -> int:
        self._next_hid += 1
        self._handlers[self._next_hid] = (signal, handler)
        return self._next_hid

    def disconnect(self, handle: int) -> None:
        self.disconnected_handles.append(handle)
        self._handlers.pop(handle, None)

    def emit(self, signal: str, payload: object) -> None:
        if signal == 'active':
            self._active = bool(payload)
        elif signal == 'changed':
            self.value = payload
            self.char_value = '' if payload is None else str(payload)
        for sig, handler in list(self._handlers.values()):
            if sig == signal:
                handler(self, payload)  # type: ignore[operator]

    def put(self, *args: object, **kwargs: object) -> object:
        self.put_calls.append((args, kwargs))
        if self._put_error is not None:
            raise self._put_error
        return self._put_result


class TestGepicsChannelAdapter(unittest.TestCase):
    """Verify GepicsChannelAdapter signal bridging, metadata normalization, put, and close."""

    def test_metadata_refreshed_before_active_and_normalized(self) -> None:
        """Metadata is fetched and normalized before active(True) listeners run."""
        stub = _StubGepicsPV(
            'DEV:AI',
            ctrlvars={
                'type': 'ctrl_double',
                'count': 1,
                'units': 'mA',
                'precision': 3,
                'enum_strs': ('Off', 'On'),
                'lower_alarm_limit': 0.0,
                'lower_warning_limit': 1.0,
                'upper_warning_limit': 9.0,
                'upper_alarm_limit': 10.0,
                'lower_ctrl_limit': -5.0,
                'upper_ctrl_limit': 15.0,
            },
        )
        adapter = GepicsChannelAdapter('DEV:AI', pv_factory=lambda _n: stub)
        self.assertIsInstance(adapter, Channel)

        observed_meta: list[ChannelMetadata] = []
        observed_alarms: list[Alarm] = []
        observed_values: list[object] = []

        adapter.connect('active', lambda ch, conn: observed_meta.append(ch.metadata))
        adapter.connect('alarm', lambda _ch, alm: observed_alarms.append(alm))
        adapter.connect('changed', lambda _ch, val: observed_values.append(val))

        stub.emit('active', True)
        stub.emit('changed', 4.25)
        stub.emit('alarm', _StubGepicsAlarm('MAJOR', 2))

        self.assertEqual(len(observed_meta), 1)
        expected = ChannelMetadata(
            data_type='double',
            count=1,
            units='mA',
            precision=3,
            enum_strs=('Off', 'On'),
            alarm_limits=(0.0, 1.0, 9.0, 10.0),
            ctrl_limits=(-5.0, 15.0),
        )
        self.assertEqual(observed_meta[0], expected)
        self.assertEqual(adapter.metadata, expected)
        self.assertEqual(
            stub.last_metadata_kwargs,
            {'form': 'ctrl', 'with_ctrlvars': True},
        )
        self.assertEqual(observed_values, [4.25])
        self.assertEqual(observed_alarms, [Alarm.MAJOR])

    def test_time_prefix_stripping_all_alarms_and_disconnect(self) -> None:
        """Strips time_ prefix, maps all Alarm severities, and honors disconnect()."""
        stub = _StubGepicsPV(
            'DEV:ENUM',
            ctrlvars={'type': 'time_enum', 'count': 1, 'enum_strs': ('Off', 'On')},
        )
        adapter = GepicsChannelAdapter('DEV:ENUM', pv_factory=lambda _n: stub)

        alarms: list[Alarm] = []
        values: list[object] = []
        adapter.connect('alarm', lambda _ch, alm: alarms.append(alm))
        vh = adapter.connect('changed', lambda _ch, val: values.append(val))

        stub.emit('active', True)
        self.assertEqual(adapter.metadata.data_type, 'enum')

        for raw in (
            _StubGepicsAlarm('NORMAL', 0),
            _StubGepicsAlarm('MINOR', 1),
            _StubGepicsAlarm('MAJOR', 2),
            _StubGepicsAlarm('INVALID', 3),
            'unknown',
        ):
            stub.emit('alarm', raw)
        self.assertEqual(
            alarms,
            [Alarm.NORMAL, Alarm.MINOR, Alarm.MAJOR, Alarm.INVALID, Alarm.INVALID],
        )

        adapter.disconnect(vh)
        stub.emit('changed', 1)
        self.assertEqual(values, [])

    def test_metadata_fetch_failure_is_caught_gracefully(self) -> None:
        """ChannelAccessGetFailure during active refresh does not raise."""
        stub = _StubGepicsPV('DEV:ERR', metadata_error=RuntimeError('CA get failed'))
        adapter = GepicsChannelAdapter('DEV:ERR', pv_factory=lambda _n: stub)

        active_events: list[bool] = []
        adapter.connect('active', lambda _ch, conn: active_events.append(conn))
        with self.assertLogs('gtkdm.channels', level='WARNING'):
            stub.emit('active', True)

        self.assertEqual(active_events, [True])
        self.assertEqual(adapter.metadata, ChannelMetadata())

    def test_put_is_non_blocking_and_catches_errors(self) -> None:
        """put() passes no wait=True, returns False on error/None/disconnected."""
        stub = _StubGepicsPV('DEV:AO', put_result=1)
        adapter = GepicsChannelAdapter('DEV:AO', pv_factory=lambda _n: stub)

        # Disconnected write returns False without calling underlying put
        self.assertFalse(adapter.put(5.0))
        self.assertEqual(stub.put_calls, [])

        stub.emit('active', True)
        self.assertTrue(adapter.put(5.0))
        self.assertEqual(stub.put_calls[-1], ((5.0,), {}))

        # Underlying put returning None (e.g. gepics CASeverityException) -> False
        stub._put_result = None
        self.assertFalse(adapter.put(6.0))

        # Underlying put raising exception -> logged, returns False
        stub._put_error = RuntimeError('CASeverityException')
        with self.assertLogs('gtkdm.channels', level='WARNING'):
            self.assertFalse(adapter.put(7.0))

    def test_close_disconnects_handlers_and_detaches_raw_callbacks_idempotently(self) -> None:
        """close() disconnects GObject signals and detaches only this handle's raw callbacks."""
        shared_raw = _StubRawPV()
        stub1 = _StubGepicsPV('DEV:SHARED', raw=shared_raw)
        stub2 = _StubGepicsPV('DEV:SHARED', raw=shared_raw)
        stubs = iter([stub1, stub2])

        ch1 = GepicsChannelAdapter('DEV:SHARED', pv_factory=lambda _n: next(stubs))
        ch2 = GepicsChannelAdapter('DEV:SHARED', pv_factory=lambda _n: next(stubs))

        seen2: list[object] = []
        ch2.connect('changed', lambda _ch, val: seen2.append(val))

        ch1.close()
        ch1.close()  # idempotent

        # stub1's GObject handlers and raw callbacks are detached; stub2 remains intact
        self.assertEqual(stub1._handlers, {})
        self.assertNotIn(stub1.on_connect, shared_raw.connection_callbacks)
        self.assertIn(stub2.on_connect, shared_raw.connection_callbacks)
        remaining_cbs = [entry[0] for entry in shared_raw.callbacks.values()]
        self.assertNotIn(stub1.on_change, remaining_cbs)
        self.assertIn(stub2.on_change, remaining_cbs)

        stub2.emit('changed', 99)
        self.assertEqual(seen2, [99])

    def test_value_is_cached_without_touching_underlying_pv_on_read(self) -> None:
        """GepicsChannelAdapter.value reads cached state without invoking pv.value."""
        stub = _StubGepicsPV('DEV:CACHED', ctrlvars={'type': 'time_double', 'count': 1, 'value': 7.5})
        adapter = GepicsChannelAdapter('DEV:CACHED', pv_factory=lambda _n: stub)

        stub.emit('active', True)
        self.assertEqual(adapter.value, 7.5)

        stub.emit('changed', 9.25)
        self.assertEqual(adapter.value, 9.25)
        self.assertEqual(adapter.char_value, '9.25')

        # Direct mutation on underlying stub without signal does not leak through
        stub.value = -999.0
        self.assertEqual(adapter.value, 9.25)
        adapter.close()


class TestChannelProvider(unittest.TestCase):
    """Verify process-level Channel provider defaults, switching, and context manager."""

    def tearDown(self) -> None:
        """Reset the process-level Channel provider after each test."""
        reset_channel_factory()

    def test_defaults_to_noop_and_not_live(self) -> None:
        """Bare import defaults to NoOpChannel and is_live_channel_factory() is False."""
        reset_channel_factory()
        factory = get_channel_factory()
        ch = factory('DEV:PV')
        self.assertIsInstance(ch, NoOpChannel)
        self.assertFalse(is_live_channel_factory())

    def test_set_and_reset_channel_factory(self) -> None:
        """set_channel_factory activates a live factory; reset restores NoOpChannel."""
        fake = FakeChannelFactory()
        set_channel_factory(fake)
        self.assertIs(get_channel_factory(), fake)
        self.assertTrue(is_live_channel_factory())
        self.assertIsInstance(get_channel_factory()('DEV:PV'), FakeChannel)

        reset_channel_factory()
        self.assertFalse(is_live_channel_factory())
        self.assertIsInstance(get_channel_factory()('DEV:PV'), NoOpChannel)

    def test_use_channel_factory_restores_previous_on_exit_and_error(self) -> None:
        """use_channel_factory restores prior factory even when body raises."""
        outer = FakeChannelFactory()
        inner = FakeChannelFactory()
        set_channel_factory(outer)

        with self.assertRaises(RuntimeError):
            with use_channel_factory(inner) as active:
                self.assertIs(active, inner)
                self.assertIs(get_channel_factory(), inner)
                raise RuntimeError('boom')

        self.assertIs(get_channel_factory(), outer)


if __name__ == '__main__':
    unittest.main()
