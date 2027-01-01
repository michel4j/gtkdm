"""Tier 2 GTK3 regression and smoke tests for all 11 PV-bound Monitors."""

from __future__ import annotations

import unittest

from gtkdm.binding import FakeScheduler
from gtkdm.channels import (
    Alarm,
    ChannelMetadata,
    FakeChannelFactory,
    NoOpChannel,
    reset_channel_factory,
)
from tests.gtk.harness import GtkTestCase


class TestMonitorRegressions(GtkTestCase):
    """Verify key behavioral regressions across migrated Monitor widgets."""

    def tearDown(self) -> None:
        """Reset process-level Channel provider and destroy mounted windows."""
        reset_channel_factory()
        super().tearDown()

    def test_text_monitor_throttle_show_units_and_pango_escape(self) -> None:
        """TextMonitor honors show_units, escapes Pango markup, and throttles trailing-edge."""
        from gtkdm.widgets import TextMonitor

        factory = FakeChannelFactory()
        sched = FakeScheduler()
        mon = TextMonitor(
            channel='DEV:VAL',
            show_units=False,
            precision=2,
            channel_factory=factory,
            scheduler=sched,
        )
        self.mount_widget(mon)

        pv = factory.pv('DEV:VAL')
        pv.emit_active(True, metadata=ChannelMetadata(data_type='double', units='mA', precision=2))
        pv.emit_change(1.234)
        pv.emit_change(2.345)
        pv.emit_change(3.456)
        self.assertEqual(mon.label.get_text(), '1.23')

        sched.advance(250)
        self.assertEqual(mon.label.get_text(), '3.46')
        self.assertNotIn('mA', mon.label.get_text())

        # Scientific format on TextMonitor
        mon_sci = TextMonitor(
            channel='DEV:SCI',
            show_units=False,
            precision=1,
            scientific=True,
            channel_factory=factory,
            scheduler=sched,
        )
        self.mount_widget(mon_sci)
        pv_sci = factory.pv('DEV:SCI')
        pv_sci.emit_active(True, metadata=ChannelMetadata(data_type='double', precision=2))
        pv_sci.emit_change(1234.5)
        self.assertEqual(mon_sci.label.get_text(), '1.2e+03')

        # Markup escaping for strings with < and &
        mon_str = TextMonitor(
            channel='DEV:STR',
            channel_factory=factory,
            scheduler=sched,
        )
        self.mount_widget(mon_str)
        pv_str = factory.pv('DEV:STR')
        pv_str.emit_active(True, metadata=ChannelMetadata(data_type='string'))
        pv_str.emit_change('A < B & C', char_value='A < B & C')
        self.assertEqual(mon_str.label.get_text(), 'A < B & C')

    def test_array_monitor_indexes_waveform(self) -> None:
        """ArrayMonitor extracts the configured index from array PV values."""
        from gtkdm.widgets import ArrayMonitor

        factory = FakeChannelFactory()
        sched = FakeScheduler()
        mon = ArrayMonitor(
            channel='DEV:WF',
            index=2,
            show_units=False,
            precision=1,
            channel_factory=factory,
            scheduler=sched,
        )
        self.mount_widget(mon)

        pv = factory.pv('DEV:WF')
        pv.emit_active(True, metadata=ChannelMetadata(data_type='double', count=4, precision=1))
        pv.emit_change([10.0, 20.0, 30.5, 40.0])
        self.assertEqual(mon.label.get_text(), '30.5')

    def test_text_panel_desc_field_strip_and_show_units(self) -> None:
        """TextPanel strips .FIELD before subscribing to .DESC and honors show_units."""
        from gtkdm.widgets import TextPanel

        factory = FakeChannelFactory()
        sched = FakeScheduler()
        panel = TextPanel(
            channel='DEV:TEMP.RBV',
            show_units=True,
            precision=1,
            channel_factory=factory,
            scheduler=sched,
        )
        win = self.mount_widget(panel)

        factory.pv('DEV:TEMP.RBV').emit_active(
            True,
            metadata=ChannelMetadata(data_type='float', units='K', precision=1),
        )
        factory.pv('DEV:TEMP.RBV').emit_change(77.3)
        factory.pv('DEV:TEMP.RBV').emit_change(78.0)
        factory.pv('DEV:TEMP.RBV').emit_change(79.4)
        factory.pv('DEV:TEMP.DESC').emit_active(True)
        factory.pv('DEV:TEMP.DESC').emit_change('Cryo Temp')

        self.assertEqual(panel.props.label, 'Cryo Temp')
        self.assertEqual(panel.value_label.get_text(), '77.3 K')
        sched.advance(250)
        self.assertEqual(panel.value_label.get_text(), '79.4 K')

        # Destroy closes both primary and .DESC channels and cancels pending throttle
        factory.pv('DEV:TEMP.RBV').emit_change(80.1)
        win.destroy()
        self.pump_events()
        self.assertEqual(sched.pending_count, 0)
        factory.pv('DEV:TEMP.DESC').emit_change('After Destroy')
        self.assertEqual(panel.props.label, 'Cryo Temp')

    def test_vessel_has_no_ready_collision(self) -> None:
        """Vessel geometry readiness is never overwritten by PV connect/disconnect."""
        from gtkdm.widgets import Vessel

        factory = FakeChannelFactory()
        vessel = Vessel(
            channel='DEV:LVL',
            kind='rectangle',
            scale=2.0,
            offset=5.0,
            animate=True,
            channel_factory=factory,
        )
        win = self.mount_widget(vessel)
        self.assertTrue(vessel.ready)

        pv = factory.pv('DEV:LVL')
        pv.emit_active(True)
        self.assertTrue(vessel.ready)
        self.assertIsNotNone(vessel._animate_source)
        self.assertTrue(vessel.animate_surface())
        pv.emit_change(15.0)
        self.assertEqual(vessel.value, 20.0)

        pv.emit_active(False)
        self.assertTrue(vessel.ready)
        self.assertIsNone(vessel._animate_source)

        pv.emit_active(True)
        self.assertIsNotNone(vessel._animate_source)
        win.destroy()
        self.pump_events()
        self.assertIsNone(vessel._animate_source)

    def test_message_log_noop_safe_and_alarm_tags(self) -> None:
        """MessageLog defaults to NoOpChannel safely and applies Alarm tags under FakeChannel."""
        from gtkdm.widgets import MessageLog

        # Bare default (Glade-safe NoOpChannel)
        noop_log = MessageLog(channel='DEV:MSG')
        self.mount_widget(noop_log)
        self.assertIsInstance(noop_log.binding.channel, NoOpChannel)

        # FakeChannel with alarm tags
        factory = FakeChannelFactory()
        log = MessageLog(
            channel='DEV:MSG',
            alarm=True,
            show_time=False,
            channel_factory=factory,
        )
        self.mount_widget(log)
        pv = factory.pv('DEV:MSG')
        pv.emit_active(True)
        pv.emit_alarm(Alarm.MAJOR)
        pv.emit_change('Fault detected')

        self.assertIs(log.active_tag, log.tags[Alarm.MAJOR])
        start, end = log.buffer.get_bounds()
        self.assertIn('Fault detected', log.buffer.get_text(start, end, False))

    def test_gauge_reads_limits_and_units_from_channel_metadata(self) -> None:
        """Gauge populates alarm_limits and units_label from ChannelMetadata on active(True)."""
        from gtkdm.widgets import Gauge

        factory = FakeChannelFactory()
        gauge = Gauge(channel='DEV:CUR', levels=True, channel_factory=factory)
        self.mount_widget(gauge)

        meta = ChannelMetadata(
            data_type='double',
            units='A',
            alarm_limits=(1.0, 2.0, 8.0, 9.0),
        )
        factory.pv('DEV:CUR').emit_active(True, metadata=meta)
        factory.pv('DEV:CUR').emit_change(5.0)

        self.assertEqual(gauge.units_label, 'A')
        self.assertEqual(gauge.alarm_limits, (1.0, 2.0, 8.0, 9.0))
        self.assertEqual(gauge.value, 5.0)

    def test_shape_desc_subscription_respects_labelled_property(self) -> None:
        """Shape subscribes to .DESC only when labelled=True and label is empty."""
        from gtkdm.widgets import Shape

        factory = FakeChannelFactory()
        unlabelled = Shape(channel='DEV:SHP1', labelled=False, channel_factory=factory)
        self.mount_widget(unlabelled)
        factory.pv('DEV:SHP1.DESC').emit_active(True)
        factory.pv('DEV:SHP1.DESC').emit_change('Should Ignore')
        self.assertEqual(unlabelled.props.label, '')

        labelled = Shape(channel='DEV:SHP2', labelled=True, channel_factory=factory)
        self.mount_widget(labelled)
        factory.pv('DEV:SHP2.DESC').emit_active(True)
        factory.pv('DEV:SHP2.DESC').emit_change('Valve 2')
        self.assertEqual(labelled.props.label, 'Valve 2')

        preset = Shape(
            channel='DEV:SHP3',
            labelled=True,
            label='Preset',
            channel_factory=factory,
        )
        self.mount_widget(preset)
        factory.pv('DEV:SHP3.DESC').emit_active(True)
        factory.pv('DEV:SHP3.DESC').emit_change('Should Not Override')
        self.assertEqual(preset.props.label, 'Preset')


class TestMonitorSmokeMatrix(GtkTestCase):
    """Realize and destroy all 11 Monitors under NoOpChannel and FakeChannelFactory."""

    def test_all_eleven_monitors_realize_and_destroy_cleanly(self) -> None:
        """Every PV-bound Monitor realizes cleanly and closes its Channel on destroy."""
        from gtkdm.widgets import (
            ArrayMonitor,
            Byte,
            Gauge,
            Indicator,
            LineMonitor,
            MessageLog,
            Shape,
            Symbol,
            TextMonitor,
            TextPanel,
            Vessel,
        )

        monitor_classes = [
            TextMonitor,
            ArrayMonitor,
            TextPanel,
            LineMonitor,
            Byte,
            Indicator,
            Gauge,
            Symbol,
            Vessel,
            Shape,
            MessageLog,
        ]

        # 1. Glade-safe NoOpChannel default
        reset_channel_factory()
        for cls in monitor_classes:
            with self.subTest(adapter='NoOpChannel', widget=cls.__name__):
                widget = cls(channel=f'DEV:{cls.__name__.upper()}')
                win = self.mount_widget(widget)
                self.assertIsInstance(widget.binding.channel, NoOpChannel)
                win.destroy()
                self.pump_events()

        # 2. FakeChannelFactory with active + destroy teardown
        factory = FakeChannelFactory()
        for cls in monitor_classes:
            pv_name = f'FAKE:{cls.__name__.upper()}'
            with self.subTest(adapter='FakeChannelFactory', widget=cls.__name__):
                widget = cls(channel=pv_name, channel_factory=factory)
                win = self.mount_widget(widget)
                factory.pv(pv_name).emit_active(True)
                win.destroy()
                self.pump_events()
                self.assertTrue(widget.binding.channel.closed)

    def test_cairo_monitors_draw_cleanly_under_gtk4(self) -> None:
        """All 7 Cairo-drawn Monitor widgets execute do_draw cleanly under GTK 4."""
        import cairo
        from gtkdm.widgets import Byte, Gauge, Indicator, LineMonitor, Shape, Symbol, Vessel

        factory = FakeChannelFactory()
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 120, 100)
        cr = cairo.Context(surf)
        cases = [
            LineMonitor(channel='P:L', arrow=True, channel_factory=factory),
            Byte(channel='P:B', labels='A,B,C,D', channel_factory=factory),
            Indicator(channel='P:I', label='OK', channel_factory=factory),
            Gauge(channel='P:G', levels=True, label='Beam Current', channel_factory=factory),
            Symbol(channel='P:S', channel_factory=factory),
            Vessel(channel='P:V', kind='rectangle', channel_factory=factory),
            Vessel(channel='P:VC', kind='column', channel_factory=factory),
            Shape(channel='P:SH', filled=True, labelled=True, label='S', channel_factory=factory),
        ]
        for widget in cases:
            with self.subTest(widget=widget.__class__.__name__):
                widget.set_size_request(120, 100)
                win = self.mount_widget(widget)
                widget.do_draw(cr)
                win.destroy()
                self.pump_events()

    def test_line_monitor_uses_colors_and_guards_empty_colors(self) -> None:
        """LineMonitor resolves stroke color from ``colors`` and falls back when empty."""
        import cairo
        from gi.repository import GObject
        from gtkdm import widgets as gtkdm_widgets
        from gtkdm.widgets import ColorSequence, LineMonitor

        # No widget with a ``colors`` property should expose a ``color`` GObject property,
        # and no widget should expose legacy renamed property names.
        deprecated_props = {'prec', 'sci', 'tgt-channel', 'fbk-channel'}
        for name in dir(gtkdm_widgets):
            obj = getattr(gtkdm_widgets, name)
            if isinstance(obj, type) and issubclass(obj, GObject.GObject) and obj.__module__ == 'gtkdm.widgets':
                prop_names = {p.name for p in GObject.list_properties(obj)}
                if 'colors' in prop_names:
                    self.assertNotIn('color', prop_names, msg=name)
                self.assertEqual(prop_names & deprecated_props, set(), msg=name)

        factory = FakeChannelFactory()
        line = LineMonitor(channel='P:L', colors='RG', channel_factory=factory)
        win = self.mount_widget(line)
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 60, 40)
        cr = cairo.Context(surf)

        expected_r = ColorSequence('RG')(0)
        expected_g = ColorSequence('RG')(1)
        self.assertEqual(line._color.to_string(), expected_r.to_string())
        line.do_draw(cr)

        factory.pv('P:L').emit_change(1)
        self.assertEqual(line._color.to_string(), expected_g.to_string())
        line.do_draw(cr)

        # Updating colors in-place (e.g., from the editor) refreshes the palette.
        line.props.colors = 'B'
        self.assertEqual(line._color.to_string(), ColorSequence('B')(0).to_string())
        line.do_draw(cr)

        # Empty colors falls back to widget foreground color without crashing.
        line.props.colors = ''
        self.assertIsNone(line._color)
        line.do_draw(cr)
        factory.pv('P:L').emit_change(0)
        self.assertIsNone(line._color)
        line.do_draw(cr)

        win.destroy()
        self.pump_events()


if __name__ == '__main__':
    unittest.main()
