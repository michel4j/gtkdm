"""Thin GTK 3 bridge connecting :mod:`gtkdm.binding` to GTK widgets.

Keeps all GTK, GDK, and GLib dependencies out of the pure-Python
:mod:`gtkdm.binding` module while providing a single reusable wiring point
(:func:`attach_widget`) for Monitors and Controls.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

import gi

gi.require_version('Gtk', '3.0')
gi.require_version('Gdk', '3.0')
from gi.repository import Gdk, GLib  # noqa: E402

from .binding import MultiPVBinding, PVBinding  # noqa: E402
from .channels import Alarm  # noqa: E402


class GLibScheduler:
    """Production :class:`gtkdm.binding.Scheduler` backed by ``GLib.timeout_add``."""

    def schedule_once(self, delay_ms: int, fn: Callable[[], None]) -> int:
        """Schedule ``fn`` to run once on the GLib main loop after ``delay_ms``.

        :param delay_ms: Delay in milliseconds.
        :param fn: Zero-argument callback to execute.
        :returns: GLib source ID usable with :meth:`cancel`.
        """
        def _run() -> bool:
            fn()
            return False

        return int(GLib.timeout_add(max(0, int(delay_ms)), _run))

    def cancel(self, handle: Any) -> None:
        """Remove the GLib timer source if still active.

        :param handle: GLib source ID returned by :meth:`schedule_once`.
        """
        if handle is not None:
            GLib.source_remove(int(handle))


def apply_alarm_classes(target: Any, alarm: Alarm) -> None:
    """Update ``gtkdm-warning`` / ``gtkdm-critical`` CSS classes on ``target``.

    :param target: GTK widget whose style context should be updated.
    :param alarm: Current :class:`Alarm` severity.
    """
    ctx = target.get_style_context()
    if alarm == Alarm.MAJOR:
        ctx.remove_class('gtkdm-warning')
        ctx.add_class('gtkdm-critical')
    elif alarm == Alarm.MINOR:
        ctx.add_class('gtkdm-warning')
        ctx.remove_class('gtkdm-critical')
    else:
        ctx.remove_class('gtkdm-warning')
        ctx.remove_class('gtkdm-critical')
    target.queue_draw()


def _default_copy_text(widget: Any) -> Callable[[str], None]:
    """Build the default primary-selection clipboard writer for ``widget``."""
    def _copy(text: str) -> None:
        clipboard = widget.get_clipboard(Gdk.SELECTION_PRIMARY)
        if clipboard is not None:
            clipboard.set_text(text, -1)

    return _copy


def _wire_tooltip_and_copy(
    target: Any,
    tooltip: str,
    copy_text: Callable[[str], None],
) -> None:
    """Attach tooltip text and middle-click copy handler once to ``target``."""
    if not tooltip:
        return
    copy_value = tooltip.replace('\n', '')
    target.set_tooltip_text(tooltip)
    target.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)

    def _on_button_press(_w: Any, event: Any) -> bool:
        if getattr(event, 'button', None) == Gdk.BUTTON_MIDDLE:
            copy_text(copy_value)
        return False

    target.connect('button-press-event', _on_button_press)


def attach_widget(
    widget: Any,
    binding: PVBinding | MultiPVBinding,
    *,
    is_control: bool = False,
    alarm_enabled: bool = True,
    alarm_target: Any = None,
    tooltip_targets: Sequence[tuple[Any, str]] | None = None,
    copy_text: Callable[[str], None] | None = None,
) -> None:
    """Wire a GTK ``widget`` to ``binding`` for active/alarm CSS, sensitivity, copy, and teardown.

    :param widget: Primary GTK widget owning ``binding``.
    :param binding: :class:`PVBinding` or :class:`MultiPVBinding` instance.
    :param is_control: When ``True``, starts ``widget`` insensitive and toggles
        sensitivity with connection state.
    :param alarm_enabled: When ``True``, applies ``gtkdm-warning``/``gtkdm-critical``
        CSS classes on ``alarm_target or widget``.
    :param alarm_target: Optional child widget receiving alarm CSS classes instead of ``widget``.
    :param tooltip_targets: Optional sequence of ``(sub_widget, tooltip_text)`` pairs
        for independent tooltip and middle-click copy wiring; defaults to
        ``[(widget, binding.tooltip_text)]``.
    :param copy_text: Optional injectable clipboard sink; defaults to writing to
        ``Gdk.SELECTION_PRIMARY``.
    """
    binding.ensure_scheduler(GLibScheduler())

    if is_control:
        widget.set_sensitive(False)

    def _on_active(connected: bool) -> None:
        ctx = widget.get_style_context()
        if connected:
            ctx.remove_class('gtkdm-inactive')
        else:
            ctx.add_class('gtkdm-inactive')
        if is_control:
            widget.set_sensitive(connected)
        widget.queue_draw()

    binding.add_active_listener(_on_active)

    if alarm_enabled:
        target = widget if alarm_target is None else alarm_target
        binding.add_alarm_listener(lambda alarm: apply_alarm_classes(target, alarm))

    targets = (
        [(widget, binding.tooltip_text)]
        if tooltip_targets is None
        else list(tooltip_targets)
    )
    for sub_widget, text in targets:
        sink = _default_copy_text(sub_widget) if copy_text is None else copy_text
        _wire_tooltip_and_copy(sub_widget, text, sink)

    widget.connect('destroy', lambda _w: binding.close())
