"""GTK 4 table and form helpers for the Strip Chart configuration dialog."""

from __future__ import annotations

from collections import namedtuple
from collections.abc import Sequence
from enum import Enum
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GObject, Gtk  # noqa: E402

from . import colors

Column = namedtuple('Column', ['title', 'type', 'text', 'expand', 'editable', 'min_width'])
Column.__new__.__defaults__ = (None,) * len(Column._fields)


class ColumnType(Enum):
    """Supported column value types for :class:`Table`."""

    TEXT, TOGGLE, FLOAT, COLOR = range(4)


class TableRow(GObject.Object):
    """GObject row item wrapping a mutable ``dict`` for :class:`Gtk.ColumnView`."""

    __gtype_name__ = 'GtkDMTableRow'

    def __init__(self, data: dict[str, Any]) -> None:
        """Initialize a row item copying ``data``."""
        super().__init__()
        self.data = dict(data)


class Table:
    """GTK 4 ``Gtk.ColumnView`` + ``Gio.ListStore`` table controller for Strip Chart."""

    Columns: dict[str, Column] = {}

    def __init__(self, view: Gtk.ColumnView) -> None:
        """Bind declarative :attr:`Columns` to ``view`` with single-row selection.

        :param view: Target ``Gtk.ColumnView`` widget.
        """
        self.keys = tuple(self.Columns.keys())
        self.store = Gio.ListStore.new(TableRow)
        self.selection = Gtk.SingleSelection.new(self.store)
        self.view = view
        self.view.set_model(self.selection)
        self.view.set_show_column_separators(True)
        self.view.set_show_row_separators(True)
        self._color_dialog = Gtk.ColorDialog()
        self._build_columns()

    def _build_columns(self) -> None:
        """Create and append ``Gtk.ColumnViewColumn`` instances for :attr:`Columns`."""
        for key, col_spec in self.Columns.items():
            factory = Gtk.SignalListItemFactory()
            factory.connect('setup', self._on_setup_cell, key, col_spec)
            factory.connect('bind', self._on_bind_cell, key, col_spec)
            factory.connect('unbind', self._on_unbind_cell)

            col = Gtk.ColumnViewColumn(title=col_spec.title or '', factory=factory)
            col.set_expand(bool(col_spec.expand))
            col.set_resizable(True)
            if col_spec.min_width:
                col.set_fixed_width(int(col_spec.min_width))
            self.view.append_column(col)

    def _on_setup_cell(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
        key: str,
        spec: Column,
    ) -> None:
        """Construct the cell widget for ``spec.type``."""
        if spec.type == ColumnType.TOGGLE:
            widget = Gtk.CheckButton(halign=Gtk.Align.CENTER)
        elif spec.type == ColumnType.COLOR:
            widget = Gtk.ColorDialogButton(dialog=self._color_dialog)
        elif spec.editable:
            widget = Gtk.Entry(has_frame=False, hexpand=True)
        else:
            widget = Gtk.Label(xalign=0.0, hexpand=True)
        list_item.set_child(widget)

    def _on_bind_cell(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
        key: str,
        spec: Column,
    ) -> None:
        """Bind a :class:`TableRow` value into the cell widget."""
        row: TableRow = list_item.get_item()
        widget = list_item.get_child()
        val = row.data.get(key)
        handlers: list[int] = []

        if spec.type == ColumnType.TOGGLE:
            widget.set_active(bool(val))

            def _on_toggled(btn: Gtk.CheckButton) -> None:
                row.data[key] = btn.get_active()

            handlers.append(widget.connect('toggled', _on_toggled))
        elif spec.type == ColumnType.COLOR:
            rgba = Gdk.RGBA()
            if val:
                rgba.parse(str(val))
            widget.set_rgba(rgba)

            def _on_color(btn: Gtk.ColorDialogButton, _pspec: Any) -> None:
                chosen = btn.get_rgba()
                row.data[key] = colors.rgb_to_hex(chosen.red, chosen.green, chosen.blue)

            handlers.append(widget.connect('notify::rgba', _on_color))
        elif spec.editable:
            fmt = spec.text or '{}'
            text = '' if val is None else fmt.format(val)
            widget.set_text(text)

            def _commit(entry: Gtk.Entry, *_args: Any) -> None:
                raw = entry.get_text()
                try:
                    if spec.type == ColumnType.FLOAT:
                        row.data[key] = float(raw)
                    else:
                        row.data[key] = raw
                except ValueError:
                    pass

            handlers.append(widget.connect('changed', _commit))
        else:
            fmt = spec.text or '{}'
            widget.set_text('' if val is None else fmt.format(val))

        list_item._gtkdm_handlers = (widget, handlers)

    def _on_unbind_cell(
        self,
        _factory: Gtk.SignalListItemFactory,
        list_item: Gtk.ListItem,
    ) -> None:
        """Disconnect signal handlers before cell recycling."""
        info = getattr(list_item, '_gtkdm_handlers', None)
        if info is not None:
            widget, handlers = info
            for hid in handlers:
                widget.disconnect(hid)
            list_item._gtkdm_handlers = None

    def size(self) -> int:
        """Return the number of rows currently stored in the table."""
        return self.store.get_n_items()

    def clear(self) -> None:
        """Remove all rows from the table."""
        self.store.remove_all()

    def add_item(self, item: dict[str, Any]) -> TableRow:
        """Append a single dictionary row to the table.

        :param item: Mapping of column keys to row values.
        :returns: Appended :class:`TableRow` instance.
        """
        row_data = {key: item.get(key) for key in self.keys}
        row = TableRow(row_data)
        self.store.append(row)
        return row

    def add_items(self, items: Sequence[dict[str, Any]]) -> int:
        """Append multiple dictionary rows to the table.

        :param items: Sequence of row dictionaries.
        :returns: Number of rows added.
        """
        for item in items:
            self.add_item(item)
        return len(items)

    def get_items(self) -> list[dict[str, Any]]:
        """Return all rows as a list of dictionaries."""
        return [
            dict(self.store.get_item(i).data)
            for i in range(self.store.get_n_items())
        ]

    def remove_selected(self) -> bool:
        """Remove the currently selected row.

        :returns: ``True`` if a row was removed, ``False`` otherwise.
        """
        pos = self.selection.get_selected()
        if pos != Gtk.INVALID_LIST_POSITION and pos < self.store.get_n_items():
            self.store.remove(pos)
            return True
        return False


class Validator:
    """Input validators and formatters used by :class:`FormField`."""

    class Clip:
        """Base numeric converter clamping values to ``[lo, hi]``."""

        def __init__(self, conv, lo=None, hi=None, default=None, fmt: str = '{}') -> None:
            """Initialize a clamping converter.

            :param conv: Callable converting raw input to the target numeric type.
            :param lo: Optional inclusive lower bound.
            :param hi: Optional inclusive upper bound.
            :param default: Fallback value returned when conversion fails.
            :param fmt: Format string used by :meth:`format`.
            """
            self.lo = lo
            self.hi = hi
            self.conv = conv
            self.default = default
            self.fmt = fmt

        def clean(self, val: Any) -> Any:
            """Convert and clamp ``val``, falling back to ``default`` on error."""
            try:
                val = self.conv(val)
            except (TypeError, ValueError):
                val = self.default

            if val is not None:
                if self.lo is not None:
                    val = max(self.lo, val)
                if self.hi is not None:
                    val = min(self.hi, val)
            return val

        def format(self, val: Any) -> str:
            """Clean and format ``val`` for text entry display."""
            clean_val = self.clean(val)
            return '' if clean_val is None else self.fmt.format(clean_val)

    class Float(Clip):
        """Floating-point validator with optional bounds and format string."""

        def __init__(self, lo=None, hi=None, default=None, fmt: str = '{:0.3f}') -> None:
            """Initialize a floating-point validator."""
            super().__init__(float, lo=lo, hi=hi, default=default, fmt=fmt)

    class Int(Clip):
        """Integer validator with optional bounds and format string."""

        def __init__(self, lo=None, hi=None, default=None, fmt: str = '{:d}') -> None:
            """Initialize an integer validator."""
            super().__init__(int, lo=lo, hi=hi, default=default, fmt=fmt)

    class Bool:
        """Boolean validator."""

        def __init__(self, default: bool = False) -> None:
            """Initialize a boolean validator.

            :param default: Fallback boolean value on conversion failure.
            """
            self.default = default

        def clean(self, val: Any) -> bool:
            """Convert ``val`` to ``bool``, falling back to ``default`` on error."""
            try:
                return bool(val)
            except (TypeError, ValueError):
                return self.default

        def format(self, value: Any) -> str:
            """Format cleaned boolean as ``"0"`` or ``"1"``."""
            return f'{int(self.clean(value))}'


class FieldType(Enum):
    """Widget interaction categories recognized by :class:`FormField`."""

    ENTRY, VALUE, TOGGLE = range(3)


class FormField:
    """Specification and controller for a single GTK 4 form input field."""

    FIELD_TYPES = {
        Gtk.Switch: FieldType.TOGGLE,
        Gtk.CheckButton: FieldType.TOGGLE,
        Gtk.ToggleButton: FieldType.TOGGLE,
        Gtk.SpinButton: FieldType.VALUE,
        Gtk.Entry: FieldType.ENTRY,
    }

    def __init__(self, name: str, widget: Gtk.Widget, validator: Validator.Clip | Validator.Bool) -> None:
        """Bind ``widget`` under ``name`` using ``validator``.

        :param name: Field key in the owning :class:`Form`.
        :param widget: GTK 4 input widget (``Entry``, ``SpinButton``, or toggle).
        :param validator: Validator converting and formatting field values.
        """
        self.name = name
        self.widget = widget
        self.validator = validator
        self.type: FieldType | None = None
        for cls, kind in self.FIELD_TYPES.items():
            if isinstance(widget, cls):
                self.type = kind
                break

    def set_value(self, value: Any) -> None:
        """Validate and update the GUI widget value."""
        if self.type == FieldType.ENTRY:
            self.widget.set_text(self.validator.format(value))
        elif self.type == FieldType.TOGGLE:
            self.widget.set_active(self.validator.clean(value))
        elif self.type == FieldType.VALUE:
            self.widget.set_value(self.validator.clean(value))

    def get_value(self) -> Any:
        """Read and return the validated value from the GUI widget."""
        value = None
        if self.type == FieldType.ENTRY:
            value = self.widget.get_text()
        elif self.type == FieldType.TOGGLE:
            value = self.widget.get_active()
        elif self.type == FieldType.VALUE:
            value = self.widget.get_value()
        return self.validator.clean(value)


class Form:
    """Controller managing a collection of :class:`FormField` instances."""

    def __init__(self, fields: Sequence[FormField] = ()) -> None:
        """Register ``fields`` by name."""
        self.fields = {field.name: field for field in fields}

    def set_values(self, **kwargs: Any) -> None:
        """Populate form fields from keyword arguments."""
        for name, value in kwargs.items():
            if name in self.fields:
                self.fields[name].set_value(value)

    def get_values(self) -> dict[str, Any]:
        """Return a dictionary of all validated field values."""
        return {name: field.get_value() for name, field in self.fields.items()}
