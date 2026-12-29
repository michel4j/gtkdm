"""Editor-only placeholder widget rendered for unoccupied container slots on the canvas."""

from __future__ import annotations

import gi

gi.require_version('Gtk', '4.0')

from gi.repository import GObject, Gtk  # noqa: E402

from gtkdm.editor.model import (  # noqa: E402
    DESIGN_PLACEHOLDER_CLASS,
    DESIGN_PLACEHOLDER_CSS_CLASS,
    PlaceholderMode,
    SlotTarget,
)

__all__ = ['DesignPlaceholder']

_PANED_SHORT_LABELS: dict[str, str] = {
    'start-child': 'start',
    'end-child': 'end',
}


class DesignPlaceholder(Gtk.Box):
    """Editor-only canvas widget representing an unoccupied container slot.

    Instantiated exclusively via ``Document.to_canvas_xml()`` and never emitted
    during canonical ``.ui``/``.blp`` export.
    """

    __gtype_name__ = DESIGN_PLACEHOLDER_CLASS

    parent_uuid = GObject.Property(type=str, default='')
    slot_kind = GObject.Property(type=str, default='')
    slot_name = GObject.Property(type=str, default='')
    grid_column = GObject.Property(type=int, default=-1)
    grid_row = GObject.Property(type=int, default=-1)

    def __init__(self, **kwargs) -> None:
        kwargs.setdefault('orientation', Gtk.Orientation.VERTICAL)
        kwargs.setdefault('halign', Gtk.Align.FILL)
        kwargs.setdefault('valign', Gtk.Align.FILL)
        kwargs.setdefault('hexpand', True)
        kwargs.setdefault('vexpand', True)
        super().__init__(**kwargs)

        self.set_size_request(16, 16)
        self.add_css_class(DESIGN_PLACEHOLDER_CSS_CLASS)

        self._label = Gtk.Label(
            halign=Gtk.Align.CENTER,
            valign=Gtk.Align.CENTER,
            hexpand=True,
            vexpand=True,
        )
        self._label.add_css_class('design-placeholder-label')
        self._label.set_visible(False)
        self.append(self._label)

        for prop in ('slot-kind', 'slot-name', 'grid-column', 'grid-row'):
            self.connect(f'notify::{prop}', self._sync_hint_label)
        self._sync_hint_label()

    def _sync_hint_label(self, *_args) -> None:
        """Update the subtle slot hint caption from current placeholder properties."""
        kind = self.props.slot_kind
        hint = ''
        if kind == PlaceholderMode.PANED.value:
            hint = _PANED_SHORT_LABELS.get(self.props.slot_name, self.props.slot_name)
        elif kind == PlaceholderMode.GRID.value and self.props.grid_column >= 0 and self.props.grid_row >= 0:
            hint = f'{self.props.grid_column}, {self.props.grid_row}'
        self._label.set_text(hint)
        self._label.set_visible(bool(hint))

    def to_slot_target(self) -> SlotTarget:
        """Convert this placeholder's GObject properties into a pure-Python :class:`SlotTarget`.

        :returns: :class:`~gtkdm.editor.model.SlotTarget` describing the target parent and slot.
        """
        try:
            kind = PlaceholderMode(self.props.slot_kind)
        except ValueError:
            kind = PlaceholderMode.NONE

        child_name = self.props.slot_name or None
        is_prop = kind is PlaceholderMode.PANED and child_name is not None
        grid_col = self.props.grid_column if self.props.grid_column >= 0 else None
        grid_row = self.props.grid_row if self.props.grid_row >= 0 else None
        return SlotTarget(
            parent_uuid=self.props.parent_uuid,
            slot_kind=kind,
            child_name=child_name,
            is_property_child=is_prop,
            grid_column=grid_col,
            grid_row=grid_row,
        )
