"""Tier 2 GTK3 tests and smoke matrix for all 11 PV-bound Controls."""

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


class TestSinglePVControls(GtkTestCase):
    """Verify behavior and bug fixes for all 8 single-PV Controls."""

    def tearDown(self) -> None:
        """Reset process-level Channel provider and destroy mounted windows."""
        reset_channel_factory()
        super().tearDown()

    def test_scale_control_write_guard_and_coercion(self) -> None:
        """ScaleControl blocks echo loops and coerces writes to integer PVs."""
        from gtkdm.widgets import ScaleControl

        factory = FakeChannelFactory()
        ctrl = ScaleControl(channel='DEV:SCALE', minimum=0.0, maximum=100.0, channel_factory=factory)
        self.assertFalse(ctrl.get_sensitive())
        self.mount_widget(ctrl)

        pv = factory.pv('DEV:SCALE')
        pv.emit_active(True, metadata=ChannelMetadata(data_type='short'))
        self.assertTrue(ctrl.get_sensitive())

        # PV update must not echo back via put()
        pv.emit_change(25)
        self.assertEqual(ctrl.adjustment.get_value(), 25.0)
        self.assertEqual(pv.puts, [])

        # User adjustment writes coerced int
        ctrl.adjustment.set_value(42.6)
        self.assertEqual(pv.puts, [43])

    def test_tweak_control_use_limits_and_coercion(self) -> None:
        """TweakControl wires use_limits to ctrl_limits and coerces writes."""
        from gtkdm.widgets import TweakControl

        factory = FakeChannelFactory()
        ctrl = TweakControl(
            channel='DEV:TWEAK',
            use_limits=True,
            channel_factory=factory,
        )
        self.assertFalse(ctrl.get_sensitive())
        self.mount_widget(ctrl)

        pv = factory.pv('DEV:TWEAK')
        pv.emit_active(
            True,
            metadata=ChannelMetadata(data_type='long', ctrl_limits=(-10.0, 50.0)),
        )
        self.assertEqual(ctrl.props.minimum, -10.0)
        self.assertEqual(ctrl.props.maximum, 50.0)
        self.assertEqual(pv.puts, [])

        ctrl.tweak.set_value(12.7)
        self.assertEqual(pv.puts, [13])

    def test_text_control_no_units_coercion_and_5s_restore(self) -> None:
        """TextControl omits units in editable entry, coerces writes, and cancels/runs 5s restore."""
        from gtkdm.widgets import TextControl

        factory = FakeChannelFactory()
        sched = FakeScheduler()
        ctrl = TextControl(
            channel='DEV:TXT',
            prec=2,
            restore=True,
            channel_factory=factory,
            scheduler=sched,
        )
        win = self.mount_widget(ctrl)

        pv = factory.pv('DEV:TXT')
        pv.emit_active(True, metadata=ChannelMetadata(data_type='double', units='mm', precision=2))
        pv.emit_change(3.5)
        self.assertEqual(ctrl.entry.get_text(), '3.50')

        # Valid activation writes float
        ctrl.entry.set_text('7.25')
        ctrl.entry.emit('activate')
        self.assertEqual(pv.puts, [7.25])

        # Focus-out schedules 5s restore back to latest PV value
        ctrl.entry.set_text('999')
        ctrl.on_focus_out(ctrl.entry, None)
        sched.advance(4999)
        self.assertEqual(ctrl.entry.get_text(), '999')
        sched.advance(1)
        self.assertEqual(ctrl.entry.get_text(), '3.50')

        # Focus-in cancels pending restore
        ctrl.entry.set_text('888')
        ctrl.on_focus_out(ctrl.entry, None)
        ctrl.disable_restore()
        sched.advance(6000)
        self.assertEqual(ctrl.entry.get_text(), '888')

        # Destroy cancels pending restore timer
        ctrl.on_focus_out(ctrl.entry, None)
        self.assertEqual(sched.pending_count, 1)
        win.destroy()
        self.pump_events()
        self.assertEqual(sched.pending_count, 0)

    def test_command_button_and_message_button_coercion_and_empty_string(self) -> None:
        """CommandButton writes 1; MessageButton coerces short/enum and allows empty string."""
        from gtkdm.widgets import CommandButton, MessageButton

        # CommandButton Glade placeholder when provider is NoOpChannel
        placeholder = CommandButton(channel='DEV:EMPTY')
        self.mount_widget(placeholder)
        self.assertEqual(placeholder.button.get_label(), '<label>')

        factory = FakeChannelFactory()
        cmd = CommandButton(channel='DEV:CMD', label='Go', channel_factory=factory)
        self.assertFalse(cmd.get_sensitive())
        self.mount_widget(cmd)
        factory.pv('DEV:CMD').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        cmd.button.emit('clicked')
        self.assertEqual(factory.pv('DEV:CMD').puts, [1])

        # MessageButton on enum PV
        msg_enum = MessageButton(
            channel='DEV:MODE',
            label='Set',
            value='2',
            channel_factory=factory,
        )
        self.mount_widget(msg_enum)
        factory.pv('DEV:MODE').emit_active(True, metadata=ChannelMetadata(data_type='enum'))
        msg_enum.button.emit('clicked')
        self.assertEqual(factory.pv('DEV:MODE').puts, [2])

        # MessageButton allowing empty string on string PV
        msg_str = MessageButton(
            channel='DEV:NOTE',
            label='Clear',
            value='',
            channel_factory=factory,
        )
        self.mount_widget(msg_str)
        factory.pv('DEV:NOTE').emit_active(True, metadata=ChannelMetadata(data_type='string'))
        msg_str.button.emit('clicked')
        self.assertEqual(factory.pv('DEV:NOTE').puts, [''])

    def test_choice_button_shrink_and_blank_label_indices(self) -> None:
        """ChoiceButton shrinks cleanly with no stale buttons and maps blank enum labels accurately."""
        from gtkdm.widgets import ChoiceButton

        factory = FakeChannelFactory()
        ctrl = ChoiceButton(channel='DEV:CHOICE', channel_factory=factory)
        self.mount_widget(ctrl)
        pv = factory.pv('DEV:CHOICE')

        # Initial 3 labels with blank middle entry (indices 0 and 2)
        pv.emit_active(
            True,
            metadata=ChannelMetadata(data_type='enum', enum_strs=('Off', '', 'High')),
        )
        self.assertEqual(len(ctrl.buttons), 2)
        self.assertEqual([b.get_label() for b in ctrl.buttons], ['Off', 'High'])

        # PV value 2 activates second button ('High') without echoing
        pv.emit_change(2)
        self.assertFalse(ctrl.buttons[0].get_active())
        self.assertTrue(ctrl.buttons[1].get_active())
        self.assertEqual(pv.puts, [])

        # Clicking first button ('Off') puts enum index 0
        ctrl.buttons[0].set_active(True)
        self.assertEqual(pv.puts, [0])

        # Shrink to 1 enum label -> stale buttons removed (no off-by-one)
        pv.emit_active(
            True,
            metadata=ChannelMetadata(data_type='enum', enum_strs=('Only',)),
        )
        self.assertEqual(len(ctrl.buttons), 1)
        self.assertEqual(ctrl.buttons[0].get_label(), 'Only')

    def test_choice_menu_populates_on_active_and_writes_index(self) -> None:
        """ChoiceMenu populates from ChannelMetadata on active(True) and guards echo loops."""
        from gtkdm.widgets import ChoiceMenu

        factory = FakeChannelFactory()
        ctrl = ChoiceMenu(channel='DEV:MENU', channel_factory=factory)
        self.mount_widget(ctrl)
        pv = factory.pv('DEV:MENU')

        pv.emit_active(
            True,
            metadata=ChannelMetadata(data_type='enum', enum_strs=('A', 'B', 'C')),
        )
        pv.emit_change(1)
        self.assertEqual(ctrl.box.get_active(), 1)
        self.assertEqual(pv.puts, [])

        ctrl.box.set_active(2)
        self.assertEqual(pv.puts, [2])

    def test_check_control_starts_insensitive_and_guards_writes(self) -> None:
        """CheckControl starts insensitive, strips .FIELD for .DESC, and toggles cleanly."""
        from gtkdm.widgets import CheckControl

        factory = FakeChannelFactory()
        ctrl = CheckControl(channel='DEV:CHK.VAL', channel_factory=factory)
        self.assertFalse(ctrl.get_sensitive())
        win = self.mount_widget(ctrl)

        pv = factory.pv('DEV:CHK.VAL')
        pv.emit_active(True, metadata=ChannelMetadata(data_type='short'))
        factory.pv('DEV:CHK.DESC').emit_active(True)
        factory.pv('DEV:CHK.DESC').emit_change('Enable Shutter')
        self.assertEqual(ctrl.props.label, 'Enable Shutter')

        pv.emit_change(1)
        self.assertTrue(ctrl.btn.get_active())
        self.assertEqual(pv.puts, [])

        ctrl.btn.set_active(False)
        self.assertEqual(pv.puts, [0])

        # Destroy closes .DESC channel
        win.destroy()
        self.pump_events()
        factory.pv('DEV:CHK.DESC').emit_change('After Destroy')
        self.assertEqual(ctrl.props.label, 'Enable Shutter')


class TestMultiPVControls(GtkTestCase):
    """Verify behavior and bug fixes for all 3 multi-PV Controls."""

    def tearDown(self) -> None:
        """Reset process-level Channel provider and destroy mounted windows."""
        reset_channel_factory()
        super().tearDown()

    def test_text_entry_monitor_dual_active_copy_alarm_and_restore(self) -> None:
        """TextEntryMonitor refreshes feedback metadata, copies target/feedback independently, and restores."""
        from gtkdm.widgets import TextEntryMonitor

        factory = FakeChannelFactory()
        sched = FakeScheduler()
        copied: list[str] = []
        ctrl = TextEntryMonitor(
            tgt_channel='DEV:SP',
            fbk_channel='DEV:RBV',
            alarm=True,
            prec=1,
            show_units=True,
            channel_factory=factory,
            scheduler=sched,
            copy_text=copied.append,
        )
        self.mount_widget(ctrl)

        sp = factory.pv('DEV:SP')
        rbv = factory.pv('DEV:RBV')
        sp.emit_active(True, metadata=ChannelMetadata(data_type='double', units='V', precision=1))
        rbv.emit_active(True, metadata=ChannelMetadata(data_type='double', units='V', precision=1))

        sp.emit_change(12.0)
        rbv.emit_change(11.9)
        self.assertEqual(ctrl.entries['target'].get_text(), '12.0')
        self.assertEqual(ctrl.entries['feedback'].get_text(), '11.9 V')

        # Independent alarm styling on feedback entry
        rbv.emit_alarm(Alarm.MINOR)
        self.assertTrue(ctrl.entries['feedback'].get_style_context().has_class('gtkdm-warning'))
        self.assertFalse(ctrl.entries['target'].get_style_context().has_class('gtkdm-warning'))

        # Independent middle-click copy on target and feedback
        ctrl.entries['target'].emit('button-press-event', self.make_button_press(2))
        ctrl.entries['feedback'].emit('button-press-event', self.make_button_press(2))
        self.assertEqual(copied, ['DEV:SP', 'DEV:RBV'])

        # Target write + 5s focus-out restore
        ctrl.entries['target'].set_text('15.5')
        ctrl.entries['target'].emit('activate')
        self.assertEqual(sp.puts, [15.5])

        ctrl.entries['target'].set_text('99.9')
        ctrl.on_focus_out(ctrl.entries['target'], None)
        sched.advance(5000)
        self.assertEqual(ctrl.entries['target'].get_text(), '12.0')

    def test_on_off_button_non_blocking_put_and_state_classes(self) -> None:
        """OnOffButton updates label/CSS from state PV and writes non-blocking command PV."""
        from gtkdm.widgets import OnOffButton

        factory = FakeChannelFactory()
        ctrl = OnOffButton(
            state_channel='DEV:ST',
            on_channel='DEV:ON',
            off_channel='DEV:OFF',
            on_value=1,
            off_value=0,
            on_state_value=1,
            off_state_value=0,
            on_label='Open',
            off_label='Close',
            channel_factory=factory,
        )
        win = self.mount_widget(ctrl)

        factory.pv('DEV:ST').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        factory.pv('DEV:ON').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        factory.pv('DEV:OFF').emit_active(True, metadata=ChannelMetadata(data_type='int'))

        # State == 0 (off) -> button shows 'Open' and clicks write DEV:ON = 1
        factory.pv('DEV:ST').emit_change(0)
        self.assertEqual(ctrl.button.get_label(), 'Open')
        self.assertTrue(ctrl.get_style_context().has_class('off-btn'))
        ctrl.button.emit('clicked')
        self.assertEqual(factory.pv('DEV:ON').puts, [1])

        # Destroy closes all 3 channels
        win.destroy()
        self.pump_events()
        for role in ('state', 'on', 'off'):
            self.assertTrue(ctrl.binding.channel(role).closed)

    def test_on_off_switch_echo_driven_toggle(self) -> None:
        """OnOffSwitch defers visual state until state PV echoes back."""
        from gtkdm.widgets import OnOffSwitch

        factory = FakeChannelFactory()
        ctrl = OnOffSwitch(
            state_channel='DEV:SW_ST',
            on_channel='DEV:SW_ON',
            off_channel='DEV:SW_OFF',
            channel_factory=factory,
        )
        win = self.mount_widget(ctrl)

        factory.pv('DEV:SW_ST').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        factory.pv('DEV:SW_ON').emit_active(True, metadata=ChannelMetadata(data_type='int'))
        factory.pv('DEV:SW_OFF').emit_active(True, metadata=ChannelMetadata(data_type='int'))

        # state-set returns True (suppresses immediate flip) and writes on_channel
        handled = ctrl.on_switch_change(ctrl.button, True)
        self.assertTrue(handled)
        self.assertEqual(factory.pv('DEV:SW_ON').puts, [1])
        self.assertFalse(ctrl.button.get_state())

        # Echo from state PV updates switch state without re-writing
        factory.pv('DEV:SW_ST').emit_change(1)
        self.assertTrue(ctrl.button.get_state())
        self.assertEqual(factory.pv('DEV:SW_ON').puts, [1])

        win.destroy()
        self.pump_events()
        for role in ('state', 'on', 'off'):
            self.assertTrue(ctrl.binding.channel(role).closed)


class TestControlSmokeMatrix(GtkTestCase):
    """Realize and destroy all 11 Controls under NoOpChannel and FakeChannelFactory."""

    def test_all_eleven_controls_realize_and_destroy_cleanly(self) -> None:
        """Every PV-bound Control realizes cleanly and closes its channels on destroy."""
        from gtkdm.widgets import (
            CheckControl,
            ChoiceButton,
            ChoiceMenu,
            CommandButton,
            MessageButton,
            OnOffButton,
            OnOffSwitch,
            ScaleControl,
            TextControl,
            TextEntryMonitor,
            TweakControl,
        )

        single_controls = [
            ScaleControl,
            TweakControl,
            TextControl,
            CommandButton,
            MessageButton,
            ChoiceButton,
            ChoiceMenu,
            CheckControl,
        ]
        multi_specs = [
            (TextEntryMonitor, {'tgt_channel': 'DEV:TEM_SP', 'fbk_channel': 'DEV:TEM_RBV'}),
            (
                OnOffButton,
                {'state_channel': 'DEV:OB_ST', 'on_channel': 'DEV:OB_ON', 'off_channel': 'DEV:OB_OFF'},
            ),
            (
                OnOffSwitch,
                {'state_channel': 'DEV:OS_ST', 'on_channel': 'DEV:OS_ON', 'off_channel': 'DEV:OS_OFF'},
            ),
        ]

        # 1. Glade-safe NoOpChannel default
        reset_channel_factory()
        for cls in single_controls:
            with self.subTest(adapter='NoOpChannel', widget=cls.__name__):
                widget = cls(channel=f'DEV:{cls.__name__.upper()}')
                win = self.mount_widget(widget)
                self.assertIsInstance(widget.binding.channel, NoOpChannel)
                win.destroy()
                self.pump_events()
        for cls, kwargs in multi_specs:
            with self.subTest(adapter='NoOpChannel', widget=cls.__name__):
                widget = cls(**kwargs)
                win = self.mount_widget(widget)
                self.assertIsNotNone(widget.binding)
                win.destroy()
                self.pump_events()

        # 2. FakeChannelFactory with destroy teardown
        factory = FakeChannelFactory()
        for cls in single_controls:
            pv_name = f'FAKE:{cls.__name__.upper()}'
            with self.subTest(adapter='FakeChannelFactory', widget=cls.__name__):
                widget = cls(channel=pv_name, channel_factory=factory)
                win = self.mount_widget(widget)
                factory.pv(pv_name).emit_active(True)
                win.destroy()
                self.pump_events()
                self.assertTrue(widget.binding.channel.closed)
        for cls, kwargs in multi_specs:
            with self.subTest(adapter='FakeChannelFactory', widget=cls.__name__):
                widget = cls(channel_factory=factory, **kwargs)
                win = self.mount_widget(widget)
                win.destroy()
                self.pump_events()
                roles = (
                    ('target', 'feedback')
                    if cls is TextEntryMonitor
                    else ('state', 'on', 'off')
                )
                for role in roles:
                    self.assertTrue(widget.binding.channel(role).closed)


if __name__ == '__main__':
    unittest.main()
