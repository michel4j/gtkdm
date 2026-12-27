"""Shared GTK 4 table and form helpers for GtkDM charting and editor UIs."""

from __future__ import annotations

import contextlib
import re
import unicodedata
from collections import namedtuple
from enum import Enum, EnumMeta
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GObject, Gtk  # noqa: E402

Column = namedtuple('Column', ['title', 'type', 'text', 'expand', 'editable', 'min_width'])
Column.__new__.__defaults__ = (None,) * len(Column._fields)


class ColumnType(Enum):
    """Supported column value types for :class:`Table`."""

    TEXT, TOGGLE, ICON, FLOAT, INT, COLOR = range(6)


DATA_TYPES = {
    ColumnType.TEXT: str,
    ColumnType.TOGGLE: bool,
    ColumnType.ICON: str,
    ColumnType.INT: int,
    ColumnType.FLOAT: float,
    ColumnType.COLOR: str,
}


class TableRow(GObject.Object):
    """GObject row item wrapping a mutable ``dict`` for :class:`Gtk.ColumnView`."""

    __gtype_name__ = 'GtkDMTableRow'

    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__()
        self.data = dict(data)


def _rgba_to_hex(rgba: Gdk.RGBA) -> str:
    """Convert a ``Gdk.RGBA`` into a ``#rrggbb`` hex color string."""
    r = max(0, min(255, round(rgba.red * 255)))
    g = max(0, min(255, round(rgba.green * 255)))
    b = max(0, min(255, round(rgba.blue * 255)))
    return f'#{r:02x}{g:02x}{b:02x}'


class Table(GObject.GObject):
    """GTK 4 ``Gtk.ColumnView`` + ``Gio.ListStore`` table controller.

    Provides declarative ``Columns`` definitions with editable text, numeric,
    toggle, icon, and color cells shared between Strip Chart configuration and
    editor inspectors.
    """

    Columns: dict[str, Column] = {
        'a': Column(title='A', type=ColumnType.TEXT, text='{}', expand=True, editable=False),
        'b': Column(title='B', type=ColumnType.TOGGLE, text='{:0.3f}', expand=False, editable=False),
    }
    Icons: dict[str, tuple[str, str]] = {}
    tooltips = None
    parent = 'a'
    flat = True
    single_click = False
    select_multiple = False
    sortable = False

    __gsignals__ = {
        'row-changed': (GObject.SignalFlags.RUN_FIRST, None, (object,)),
    }

    def __init__(self, view: Gtk.ColumnView, model: Gio.ListStore | None = None, colormap=None) -> None:
        super().__init__()
        self.keys = tuple(self.Columns.keys())
        self.types = tuple(DATA_TYPES[c.type] for c in self.Columns.values())
        self.store = model if model is not None else Gio.ListStore.new(TableRow)
        self.selection = (
            Gtk.MultiSelection.new(self.store)
            if self.select_multiple
            else Gtk.SingleSelection.new(self.store)
        )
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
        elif spec.type == ColumnType.ICON:
            widget = Gtk.Image()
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
                self.emit('row-changed', row.data)

            handlers.append(widget.connect('toggled', _on_toggled))
        elif spec.type == ColumnType.COLOR:
            rgba = Gdk.RGBA()
            if val:
                rgba.parse(str(val))
            widget.set_rgba(rgba)

            def _on_color(btn: Gtk.ColorDialogButton, _pspec: Any) -> None:
                row.data[key] = _rgba_to_hex(btn.get_rgba())
                self.emit('row-changed', row.data)

            handlers.append(widget.connect('notify::rgba', _on_color))
        elif spec.type == ColumnType.ICON:
            widget.set_from_icon_name(str(val or ''))
        elif spec.editable:
            fmt = spec.text or '{}'
            text = '' if val is None else fmt.format(val)
            widget.set_text(text)

            def _commit(entry: Gtk.Entry, *_args: Any) -> None:
                raw = entry.get_text()
                try:
                    if spec.type == ColumnType.FLOAT:
                        row.data[key] = float(raw)
                    elif spec.type == ColumnType.INT:
                        row.data[key] = int(raw)
                    else:
                        row.data[key] = raw
                    self.emit('row-changed', row.data)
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

    def add_item(self, item: dict[str, Any], add_parent: bool = True) -> TableRow:
        """Append a single dictionary row to the table.

        :param item: Mapping of column keys to row values.
        :param add_parent: Retained for API compatibility.
        :returns: Appended :class:`TableRow` instance.
        """
        row_data = {key: item.get(key) for key in self.keys}
        row = TableRow(row_data)
        self.store.append(row)
        return row

    def add_items(self, items: list[dict[str, Any]]) -> int:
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
        """Remove the currently selected row (single-selection mode).

        :returns: ``True`` if a row was removed, ``False`` otherwise.
        """
        if isinstance(self.selection, Gtk.SingleSelection):
            pos = self.selection.get_selected()
            if pos != Gtk.INVALID_LIST_POSITION and pos < self.store.get_n_items():
                self.store.remove(pos)
                return True
        return False


class Validator:
    """Input validators and formatters used by :class:`FormField`."""

    class Clip:
        """Base numeric/type converter clamping values to ``[lo, hi]``."""

        def __init__(self, conv, lo=None, hi=None, default=None, fmt='{}'):
            self.lo = lo
            self.hi = hi
            self.conv = conv
            self.default = default
            self.fmt = fmt

        def clean(self, val):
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

        def format(self, val):
            clean_val = self.clean(val)
            return '' if clean_val is None else self.fmt.format(clean_val)

    class Float(Clip):
        """Floating-point validator with optional bounds and format string."""

        def __init__(self, lo=None, hi=None, default=None, fmt='{:0.3f}'):
            super().__init__(float, lo=lo, hi=hi, default=default, fmt=fmt)

    class Int(Clip):
        """Integer validator with optional bounds and format string."""

        def __init__(self, lo=None, hi=None, default=None, fmt='{:d}'):
            super().__init__(int, lo=lo, hi=hi, default=default, fmt=fmt)

    class String:
        """String validator with optional length limit and whitespace cleanup."""

        def __init__(self, length=None, default=''):
            self.length = length
            self.default = default

        def clean(self, val):
            val = '' if val is None else str(val)
            if self.length is not None:
                val = val[:self.length]
            return val

        def format(self, val):
            return self.clean(val)

    class Slug(String):
        """Slug string validator normalizing text to lowercase hyphenated ASCII."""

        def clean(self, val):
            val = super().clean(val)
            val = unicodedata.normalize('NFKD', val).encode('ascii', 'ignore').decode('ascii')
            val = re.sub(r'[^\w\s-]', '', val).strip().lower()
            return re.sub(r'[-\s]+', '-', val)

    class Enum:
        """Enum validator supporting value or member-name modes."""

        def __init__(self, enum_cls: EnumMeta, default=None, mode='value'):
            self.conv = enum_cls
            self.default = default
            self.mode = mode

        def clean(self, val):
            if isinstance(val, self.conv):
                return val
            try:
                if self.mode == 'value':
                    return self.conv(int(val))
                return self.conv[str(val)]
            except (TypeError, ValueError, KeyError):
                return self.default

        def format(self, val):
            clean_value = self.clean(val)
            if self.mode == 'value':
                return clean_value.value
            return clean_value.name

    class Bool:
        """Boolean validator."""

        def __init__(self, default=False):
            self.default = default

        def clean(self, val):
            try:
                return bool(val)
            except (TypeError, ValueError):
                return self.default

        def format(self, value):
            return '{}'.format(int(self.clean(value)))

    class Value:
        """Generic conversion validator."""

        def __init__(self, conv, default=None):
            self.conv = conv
            self.default = default

        def clean(self, val):
            try:
                return self.conv(val)
            except (TypeError, ValueError):
                return self.default

        def format(self, value):
            return '{}'.format(self.clean(value))

    class Pass(Clip):
        """Pass-through validator performing no conversion."""

        def __init__(self):
            super().__init__(lambda v: v)

        def clean(self, val):
            return val

        def format(self, value):
            return '{}'.format(value)


class FieldType(Enum):
    """Widget interaction categories recognized by :class:`FormField`."""

    ENTRY, VALUE, TOGGLE, TEXT, CHOICES = range(5)


class FormField(GObject.GObject):
    """Specification and controller for a single GTK 4 form input field."""

    FIELD_TYPES = {
        Gtk.Switch: FieldType.TOGGLE,
        Gtk.CheckButton: FieldType.TOGGLE,
        Gtk.ToggleButton: FieldType.TOGGLE,
        Gtk.TextView: FieldType.TEXT,
        Gtk.SpinButton: FieldType.VALUE,
        Gtk.Scale: FieldType.VALUE,
        Gtk.DropDown: FieldType.CHOICES,
        Gtk.Entry: FieldType.ENTRY,
    }

    __gsignals__ = {
        'changed': (GObject.SignalFlags.RUN_FIRST, None, (object,))
    }

    def __init__(self, name: str, widget: Gtk.Widget, validator=None) -> None:
        super().__init__()
        self.name = name
        self.widget = widget
        self.validator = validator if validator is not None else Validator.Pass()
        self.type = None
        for cls, kind in self.FIELD_TYPES.items():
            if isinstance(widget, cls):
                self.type = kind
                break
        self._paused = False
        self.monitor = self.start_monitor()

    def set_validator(self, converter) -> None:
        """Replace the validator used by this field."""
        self.validator = converter

    def set_value(self, value: Any) -> None:
        """Validate and update the GUI widget value."""
        if self.type == FieldType.ENTRY:
            self.widget.set_text(self.validator.format(value))
        elif self.type == FieldType.TOGGLE:
            self.widget.set_active(self.validator.clean(value))
        elif self.type == FieldType.CHOICES:
            self.widget.set_selected(int(self.validator.clean(value)))
        elif self.type == FieldType.VALUE:
            self.widget.set_value(self.validator.clean(value))
        elif self.type == FieldType.TEXT:
            buf = self.widget.get_buffer()
            buf.set_text(self.validator.clean(value))

    def get_value(self) -> Any:
        """Read and return the validated value from the GUI widget."""
        value = None
        if self.type == FieldType.ENTRY:
            value = self.widget.get_text()
        elif self.type == FieldType.TOGGLE:
            value = self.widget.get_active()
        elif self.type == FieldType.CHOICES:
            value = self.widget.get_selected()
        elif self.type == FieldType.VALUE:
            value = self.widget.get_value()
        elif self.type == FieldType.TEXT:
            buf = self.widget.get_buffer()
            start, end = buf.get_bounds()
            value = buf.get_text(start, end, False)
        return self.validator.clean(value)

    def default(self) -> Any:
        """Return the validator's default value, if defined."""
        return getattr(self.validator, 'default', None)

    def start_monitor(self):
        """Connect widget change signals to :meth:`send_change`."""
        if self.type == FieldType.ENTRY:
            return self.widget.connect('activate', self.send_change)
        if self.type == FieldType.TOGGLE:
            sig = 'notify::active' if isinstance(self.widget, Gtk.Switch) else 'toggled'
            return self.widget.connect(sig, self.send_change)
        if self.type == FieldType.CHOICES:
            return self.widget.connect('notify::selected', self.send_change)
        if self.type == FieldType.VALUE:
            return self.widget.connect('value-changed', self.send_change)
        if self.type == FieldType.TEXT:
            ctrl = Gtk.EventControllerFocus()
            ctrl.connect('leave', self.send_change)
            self.widget.add_controller(ctrl)
            return None
        return None

    @contextlib.contextmanager
    def monitor_paused(self):
        """Context manager suppressing change notifications during programmatic updates."""
        prev = self._paused
        self._paused = True
        try:
            if self.monitor:
                with self.widget.handler_block(self.monitor):
                    yield
            else:
                yield
        finally:
            self._paused = prev

    def send_change(self, *_args) -> None:
        """Emit ``changed`` with the cleaned widget value."""
        if not self._paused:
            self.emit('changed', self.get_value())


class Form:
    """Controller managing a collection of :class:`FormField` instances."""

    def __init__(self, fields=(), disabled=()) -> None:
        self.fields = {field.name: field for field in fields}
        self.disabled = disabled
        for name, field in self.fields.items():
            if name in self.disabled:
                field.widget.set_sensitive(False)
            field.connect('changed', self.monitor_changes, name)

    def set_values(self, signal: bool = False, **kwargs) -> None:
        """Populate form fields from keyword arguments."""
        for name, value in kwargs.items():
            if name not in self.fields:
                continue
            if signal:
                self.fields[name].set_value(value)
            else:
                with self.fields[name].monitor_paused():
                    self.fields[name].set_value(value)

    def get_values(self) -> dict[str, Any]:
        """Return a dictionary of all validated field values."""
        return {name: field.get_value() for name, field in self.fields.items()}

    def get_defaults(self) -> dict[str, Any]:
        """Return a dictionary of default field values."""
        return {name: field.default() for name, field in self.fields.items()}

    def monitor_changes(self, field: FormField, name: str, value: Any) -> None:
        """Run optional ``clean_<name>`` hook when a field value changes."""
        cleaned_data = self.get_values()
        clean_func_name = f'clean_{name}'
        if hasattr(self, clean_func_name):
            clean_func = getattr(self, clean_func_name)
            values = clean_func(value, cleaned_data)
            self.set_values(**values, signal=False)
