"""Tier 1 pure-Python unit tests for :mod:`gtkdm.binding`."""

from __future__ import annotations

import ast
import inspect
import sys
import unittest

from gtkdm.binding import (
    FakeScheduler,
    MultiPVBinding,
    PVBinding,
    Scheduler,
    coerce_value,
    desc_channel_name,
    format_value,
)
from gtkdm.channels import Alarm, ChannelMetadata, FakeChannelFactory


class TestBindingHelpers(unittest.TestCase):
    """Verify pure-Python import hygiene, Scheduler, .DESC naming, coercion, and formatting."""

    def test_binding_module_has_no_gui_imports(self) -> None:
        """``gtkdm.binding`` must not import gi, Gtk, Gdk, or GLib at top level."""
        import gtkdm.binding as binding_mod

        tree = ast.parse(inspect.getsource(binding_mod))
        top_level: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top_level.add(alias.name.split('.')[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                top_level.add(node.module.split('.')[0])

        self.assertEqual(top_level & {'gi', 'gepics', 'epics'}, set())
        self.assertNotIn('gepics', sys.modules)

    def test_fake_scheduler_advance_and_cancel(self) -> None:
        """FakeScheduler fires callbacks in due order and respects cancel()."""
        sched = FakeScheduler()
        self.assertIsInstance(sched, Scheduler)
        fired: list[str] = []

        sched.schedule_once(100, lambda: fired.append('a'))
        h_cancel = sched.schedule_once(150, lambda: fired.append('cancelled'))
        sched.schedule_once(250, lambda: fired.append('b'))
        sched.cancel(h_cancel)

        sched.advance(99)
        self.assertEqual(fired, [])
        sched.advance(1)
        self.assertEqual(fired, ['a'])
        sched.advance(200)
        self.assertEqual(fired, ['a', 'b'])

    def test_desc_channel_name_strips_existing_field(self) -> None:
        """desc_channel_name strips any .FIELD suffix before appending .DESC."""
        self.assertEqual(desc_channel_name('DEV:SIG'), 'DEV:SIG.DESC')
        self.assertEqual(desc_channel_name('DEV:SIG.RBV'), 'DEV:SIG.DESC')
        self.assertEqual(desc_channel_name('DEV:SIG.VAL'), 'DEV:SIG.DESC')

    def test_coerce_value_matrix(self) -> None:
        """coerce_value covers all normalized DBR types and raises ValueError on invalid."""
        # Float / double
        self.assertEqual(coerce_value('3.25', ChannelMetadata(data_type='float')), 3.25)
        self.assertEqual(coerce_value(7, ChannelMetadata(data_type='double')), 7.0)

        # Integer & enum types (including float-like rounding)
        for dtype in ('int', 'short', 'long', 'enum'):
            meta = ChannelMetadata(data_type=dtype)
            self.assertEqual(coerce_value('42', meta), 42)
            self.assertEqual(coerce_value(3.6, meta), 4)
            self.assertEqual(coerce_value('2.4', meta), 2)

        # char waveform vs scalar char
        self.assertEqual(
            coerce_value('hello', ChannelMetadata(data_type='char', count=16)),
            'hello',
        )
        self.assertEqual(
            coerce_value('65', ChannelMetadata(data_type='char', count=1)),
            65,
        )

        # string (including empty string)
        self.assertEqual(coerce_value('', ChannelMetadata(data_type='string')), '')
        self.assertEqual(coerce_value(123, ChannelMetadata(data_type='string')), '123')

        # Invalid numeric input (including None / non-finite) raises ValueError
        for bad in ('not-a-number', None, 'inf', float('nan')):
            with self.assertRaises(ValueError):
                coerce_value(bad, ChannelMetadata(data_type='double'))
        for bad in ('abc', None, 'inf', float('nan')):
            with self.assertRaises(ValueError):
                coerce_value(bad, ChannelMetadata(data_type='short'))

    def test_format_value_units_precision_enum_and_pango_escape(self) -> None:
        """format_value honors is_active, show_units, precision, sci, enum, and Pango escape."""
        # Disconnected
        self.assertEqual(
            format_value(1.23, ChannelMetadata(data_type='float'), is_active=False),
            '⚠',
        )

        # Float with precision, sci, show_units toggle, and None guard
        fmeta = ChannelMetadata(data_type='double', units='mA', precision=2)
        self.assertEqual(format_value(1.234, fmeta, show_units=False), '1.23')
        self.assertEqual(format_value(1.234, fmeta, show_units=True), '1.23 mA')
        self.assertEqual(format_value(1234.5, fmeta, prec=1, sci=True), '1.2e+03')
        self.assertEqual(format_value(None, fmeta), '')

        # Enum lookup + out-of-range fallback
        emeta = ChannelMetadata(data_type='enum', enum_strs=('Off', 'On'))
        self.assertEqual(format_value(1, emeta), 'On')
        self.assertEqual(format_value(5, emeta), '5')

        # String Pango markup escaping when color or markup=True
        smeta = ChannelMetadata(data_type='string')
        self.assertEqual(
            format_value('A < B & C', smeta, char_value='A < B & C', color='#ff0000'),
            '<span color="#ff0000">A &lt; B &amp; C</span>',
        )
        self.assertEqual(
            format_value('A < B', smeta, char_value='A < B', markup=True),
            'A &lt; B',
        )
        self.assertEqual(
            format_value('A < B', smeta, char_value='A < B', markup=False),
            'A < B',
        )


class TestPVBinding(unittest.TestCase):
    """Verify PVBinding lifecycle, .DESC fallback, throttling, write-guarding, and restore."""

    def test_lifecycle_desc_fallback_and_close(self) -> None:
        """PVBinding wires primary + .DESC (.FIELD-stripped) and tears down idempotently."""
        factory = FakeChannelFactory()
        sched = FakeScheduler()
        changes: list[object] = []
        actives: list[bool] = []
        alarms: list[Alarm] = []
        descs: list[str] = []

        binding = PVBinding(
            'DEV:TEMP.RBV',
            channel_factory=factory,
            scheduler=sched,
            on_change=changes.append,
            on_active=actives.append,
            on_alarm=alarms.append,
            desc_fallback=True,
            on_desc=descs.append,
        )

        meta = ChannelMetadata(data_type='float', units='C', precision=1)
        factory.pv('DEV:TEMP.RBV').emit_active(True, metadata=meta)
        factory.pv('DEV:TEMP.RBV').emit_change(21.5)
        factory.pv('DEV:TEMP.RBV').emit_alarm(Alarm.MINOR)
        factory.pv('DEV:TEMP.DESC').emit_active(True)
        factory.pv('DEV:TEMP.DESC').emit_change('Sample Temp')

        self.assertTrue(binding.is_connected)
        self.assertEqual(binding.metadata, meta)
        self.assertEqual(binding.format_value(21.5, show_units=True), '21.5 C')
        self.assertEqual(actives, [True])
        self.assertEqual(changes, [21.5])
        self.assertEqual(alarms, [Alarm.MINOR])
        self.assertEqual(descs, ['Sample Temp'])

        binding.close()
        binding.close()  # idempotent
        self.assertFalse(binding.is_connected)
        self.assertTrue(binding.channel.closed)

        # Further emissions must not reach callbacks
        factory.pv('DEV:TEMP.RBV').emit_change(99.0)
        factory.pv('DEV:TEMP.DESC').emit_change('Ignored')
        self.assertEqual(changes, [21.5])
        self.assertEqual(descs, ['Sample Temp'])

    def test_trailing_edge_throttle_delivers_burst_end_and_cancels_on_close(self) -> None:
        """250ms trailing-edge throttle delivers final burst value and stops cleanly."""
        factory = FakeChannelFactory()
        sched = FakeScheduler()
        seen: list[object] = []

        binding = PVBinding(
            'DEV:FAST',
            channel_factory=factory,
            scheduler=sched,
            on_change=seen.append,
            throttle_ms=250,
        )
        pv = factory.pv('DEV:FAST')
        pv.emit_active(True)

        # Burst of 3 updates at t=0 -> immediate first, trailing final at t=250ms
        pv.emit_change(1)
        pv.emit_change(2)
        pv.emit_change(3)
        self.assertEqual(seen, [1])

        sched.advance(249)
        self.assertEqual(seen, [1])
        sched.advance(1)
        self.assertEqual(seen, [1, 3])

        # Cooldown expires with no new values -> zero pending timers (no perpetual spin)
        sched.advance(250)
        self.assertEqual(sched.pending_count, 0)

        # Close cancels pending throttle timer
        pv.emit_change(4)
        pv.emit_change(5)
        self.assertGreater(sched.pending_count, 0)
        binding.close()
        self.assertEqual(sched.pending_count, 0)
        sched.advance(500)
        self.assertEqual(seen, [1, 3, 4])

        # Close inside throttled callback must not reschedule a leaked timer
        sched2 = FakeScheduler()
        b2_holder: list[PVBinding] = []

        def _close_on_second(val: object) -> None:
            if val == 2:
                b2_holder[0].close()

        b2 = PVBinding(
            'DEV:CLOSE_CB',
            channel_factory=factory,
            scheduler=sched2,
            on_change=_close_on_second,
            throttle_ms=250,
        )
        b2_holder.append(b2)
        pv2 = factory.pv('DEV:CLOSE_CB')
        pv2.emit_active(True)
        pv2.emit_change(1)
        pv2.emit_change(2)
        sched2.advance(250)
        self.assertEqual(sched2.pending_count, 0)

    def test_write_guarding_coercion_and_applying_update(self) -> None:
        """write() blocks while disconnected, closed, invalid, or inside applying_update()."""
        factory = FakeChannelFactory()
        binding = PVBinding('DEV:SET', channel_factory=factory)
        pv = factory.pv('DEV:SET')

        # Disconnected -> blocked
        self.assertFalse(binding.write('10'))
        self.assertEqual(pv.puts, [])

        pv.emit_active(True, metadata=ChannelMetadata(data_type='short'))

        # Re-entrancy guard blocks writes (even nested)
        with binding.applying_update():
            self.assertFalse(binding.write('10'))
            with binding.applying_update():
                self.assertFalse(binding.write('11'))
            self.assertFalse(binding.write('12'))
        self.assertEqual(pv.puts, [])

        # Valid write coerces float-like string to int
        self.assertTrue(binding.write('12.6'))
        self.assertEqual(pv.puts, [13])

        # Invalid value logs warning and returns False without calling put
        with self.assertLogs('gtkdm.binding', level='WARNING'):
            self.assertFalse(binding.write('bad'))
        self.assertEqual(pv.puts, [13])

        # Closed -> blocked
        binding.close()
        self.assertFalse(binding.write('15'))
        self.assertEqual(pv.puts, [13])

    def test_cancellable_focus_out_restore_timer(self) -> None:
        """schedule_restore cancels prior timer on re-trigger, cancel_restore, or close."""
        factory = FakeChannelFactory()
        sched = FakeScheduler()
        restores: list[str] = []

        binding = PVBinding(
            'DEV:TXT',
            channel_factory=factory,
            scheduler=sched,
            restore_delay_ms=5000,
            on_restore=lambda: restores.append('restored'),
        )

        # Re-triggering cancels earlier timer
        binding.schedule_restore()
        sched.advance(3000)
        binding.schedule_restore()
        sched.advance(3000)
        self.assertEqual(restores, [])
        sched.advance(2000)
        self.assertEqual(restores, ['restored'])

        # cancel_restore prevents firing
        binding.schedule_restore()
        sched.advance(2000)
        binding.cancel_restore()
        sched.advance(5000)
        self.assertEqual(restores, ['restored'])

        # close() cancels pending restore timer
        binding.schedule_restore()
        binding.close()
        sched.advance(5000)
        self.assertEqual(restores, ['restored'])


class TestMultiPVBinding(unittest.TestCase):
    """Verify MultiPVBinding named roles, deduplication, tooltips, writes, and teardown."""

    def test_deduplicates_same_name_roles_and_closes_all_cleanly(self) -> None:
        """Shared PV names deduplicate to one handle; distinct roles stay independent."""
        factory = FakeChannelFactory()
        seen_target: list[object] = []
        seen_feedback: list[object] = []

        # Same-name deduplication (TextEntryMonitor with blank/equal feedback)
        same = MultiPVBinding(
            {'target': 'DEV:SP', 'feedback': 'DEV:SP'},
            channel_factory=factory,
            deduplicate=True,
            on_change={'target': seen_target.append, 'feedback': seen_feedback.append},
        )
        self.assertIs(same.channel('target'), same.channel('feedback'))
        self.assertEqual(same.tooltip_text, 'DEV:SP')
        factory.pv('DEV:SP').emit_active(True, metadata=ChannelMetadata(data_type='float'))
        factory.pv('DEV:SP').emit_change(5.5)
        self.assertEqual(seen_target, [5.5])
        self.assertEqual(seen_feedback, [5.5])
        same.close()
        self.assertTrue(same.channel('target').closed)

        # Distinct roles (OnOffButton / OnOffSwitch 3-PV)
        tri = MultiPVBinding(
            {'state': 'DEV:ST', 'on': 'DEV:ON', 'off': 'DEV:OFF'},
            channel_factory=factory,
        )
        self.assertEqual(tri.tooltip_text, 'DEV:ST,\nDEV:ON,\nDEV:OFF')
        factory.pv('DEV:ON').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        self.assertTrue(tri.write('on', 1))
        self.assertEqual(factory.pv('DEV:ON').puts, [1])

        with tri.applying_update():
            self.assertFalse(tri.write('on', 0))
        self.assertEqual(factory.pv('DEV:ON').puts, [1])

        tri.close()
        tri.close()  # idempotent
        for role in ('state', 'on', 'off'):
            self.assertTrue(tri.channel(role).closed)


if __name__ == '__main__':
    unittest.main()
