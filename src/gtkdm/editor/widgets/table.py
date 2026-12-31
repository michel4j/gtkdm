"""Minimal ``Gtk.ColumnView`` tree-table wrapper for the Display Designer widget hierarchy."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gio, GObject, Gtk  # noqa: E402

__all__ = [
    'Column',
    'Table',
    'TableColumn',
    'TreeColumn',
    'WidgetLabel',
    'WidgetTreeColumn',
    'toggle_expand',
]


class TableColumn(Gtk.ColumnViewColumn):
    """Base ``Gtk.ColumnViewColumn`` wired to a ``Gtk.SignalListItemFactory``."""

    def __init__(self, field: str = 'name') -> None:
        super().__init__()
        self.field = field
        self.factory = Gtk.SignalListItemFactory()
        self.factory.connect('setup', self.on_setup)
        self.factory.connect('bind', self.on_bind)
        self.factory.connect('unbind', self.on_unbind)
        self.factory.connect('teardown', self.on_teardown)
        self.set_factory(self.factory)

    def on_setup(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Delegate factory ``setup`` signal to :meth:`setup_item`."""
        self.setup_item(widget, item)

    def on_bind(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Delegate factory ``bind`` signal to :meth:`bind_item`."""
        self.bind_item(widget, item)

    def on_unbind(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Delegate factory ``unbind`` signal to :meth:`unbind_item`."""
        self.unbind_item(widget, item)

    def on_teardown(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Delegate factory ``teardown`` signal to :meth:`destroy_item`."""
        self.destroy_item(widget, item)

    def setup_item(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Create child widgets for ``item``."""

    def bind_item(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Populate child widgets for ``item``."""

    def unbind_item(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Tear down per-row state when ``item`` is recycled."""

    def destroy_item(self, widget: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Clean up child widgets when ``item`` is destroyed."""


@dataclass
class Column:
    """Declarative column specification for :class:`Table`.

    :param title: Header title text.
    :param kind: :class:`TableColumn` subclass to instantiate.
    :param field: GObject property name read from each row item.
    :param expand: Whether the column expands horizontally.
    :param fixed_width: Optional fixed pixel width (``-1`` for automatic).
    """

    title: str
    kind: type[TableColumn]
    field: str
    expand: bool = True
    fixed_width: int = -1


class TreeColumn(TableColumn):
    """Expandable tree-list column displaying a text field inside ``Gtk.TreeExpander``."""

    DEPTH_INDENT = True
    ICON_INDENT = False

    def setup_item(self, widget: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        """Create a ``Gtk.TreeExpander`` containing a left-aligned ``Gtk.Label``."""
        label = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
        expander = Gtk.TreeExpander(
            indent_for_depth=self.DEPTH_INDENT,
            indent_for_icon=self.ICON_INDENT,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        expander.set_child(label)
        cell.set_child(expander)

    def bind_item(self, widget: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        """Bind row text and tree-expander state."""
        row = cell.get_item()
        item = row.get_item()
        expander = cell.get_child()
        label = expander.get_child()
        expander.set_list_row(row)
        text = str(item.get_property(self.field))
        label.set_text(text)


class WidgetLabel(Gtk.Box):
    """Two-part hierarchy label displaying optional XML ``id`` alongside widget class."""

    __gtype_name__ = 'WidgetLabel'
    type = GObject.Property(type=str, nick='Type')
    name = GObject.Property(type=str, default='', nick='Name')

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.set_orientation(Gtk.Orientation.HORIZONTAL)
        self.set_spacing(3)
        self.type_label = Gtk.Label(hexpand=False, halign=Gtk.Align.START, css_classes=['type-label'])
        self.name_label = Gtk.Label(hexpand=False, halign=Gtk.Align.START, css_classes=['name-label'])
        self.append(self.name_label)
        self.append(self.type_label)
        self.bind_property('type', self.type_label, 'label', GObject.BindingFlags.DEFAULT)
        self.bind_property('name', self.name_label, 'label', GObject.BindingFlags.DEFAULT)
        self.bind_property(
            'name',
            self.name_label,
            'visible',
            GObject.BindingFlags.DEFAULT,
            lambda _binding, val: bool(val),
            None,
            None,
        )


class WidgetTreeColumn(TreeColumn):
    """Hierarchy tree column rendering each :class:`~gtkdm.editor.projection.ItemRow`."""

    DEPTH_INDENT = True
    ICON_INDENT = False

    def setup_item(self, widget: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        """Create a ``Gtk.TreeExpander`` containing a :class:`WidgetLabel`."""
        label = WidgetLabel()
        expander = Gtk.TreeExpander(
            indent_for_depth=self.DEPTH_INDENT,
            indent_for_icon=self.ICON_INDENT,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        expander.set_child(label)
        cell.set_child(expander)

    def bind_item(self, widget: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        """Populate :class:`WidgetLabel` from the bound ``ItemRow``."""
        row = cell.get_item()
        item = row.get_item()
        expander = cell.get_child()
        label = expander.get_child()
        expander.set_list_row(row)
        widget_type = item.object_class
        widget_name = ''
        if item.id and not item.id.startswith('__'):
            widget_name = item.id
        label.set_properties(type=widget_type, name=widget_name)


class Table(GObject.Object):
    """Tree-structured ``Gtk.ColumnView`` controller for the Display hierarchy panel.

    :param view: Target ``Gtk.ColumnView`` widget.
    :param item_type: GObject row class stored in ``Gio.ListStore``.
    :param columns: Mapping of column keys to :class:`Column` definitions.
    :param reorder: Whether columns can be reordered.
    :param selectable: Whether rows use ``Gtk.SingleSelection`` instead of ``Gtk.NoSelection``.
    :param headers: Whether the column header row is visible.
    :param selection_func: Optional callback invoked when the selected row changes.
    """

    def __init__(
        self,
        view: Gtk.ColumnView,
        *,
        item_type: type[GObject.Object],
        columns: Mapping[str, Column],
        reorder: bool = False,
        selectable: bool = False,
        headers: bool = True,
        selection_func: Callable[..., Any] | None = None,
    ) -> None:
        super().__init__()
        self.item_type = item_type
        self.selection_func = selection_func
        self.headers = headers
        self.raw_store = Gio.ListStore.new(self.item_type)
        self.columns = dict(columns)
        self.store = Gtk.TreeListModel.new(
            self.raw_store, passthrough=False, autoexpand=True, create_func=self.add_node
        )
        self._suppress_selection_signal = False
        if selectable:
            self.model = Gtk.SingleSelection(
                model=self.store,
                autoselect=False,
                can_unselect=True,
            )
            self.model.connect('selection-changed', self.on_selection_changed)
        else:
            self.model = Gtk.NoSelection(model=self.store)
        self.view = view
        self.view.set_properties(reorderable=reorder)
        self.view.set_model(self.model)
        if not self.headers:
            header_row = self.view.get_first_child()
            if header_row is not None:
                header_row.set_visible(False)

        for col in self.columns.values():
            column = col.kind(col.field)
            if self.headers:
                column.set_title(col.title)
            column.set_expand(col.expand)
            column.set_fixed_width(col.fixed_width)
            self.view.append_column(column)

    def add_node(self, item: Any) -> Gio.ListStore | None:
        """Return a child ``Gio.ListStore`` for ``item.children``, or ``None`` if leaf."""
        if item and item.children:
            store = Gio.ListStore.new(self.item_type)
            for child in item.children:
                store.append(child)
            return store
        return None

    def clear_items(self) -> None:
        """Remove all items from the table."""
        self.raw_store.remove_all()

    def add_item(self, item: Any) -> None:
        """Append a top-level item to the table model."""
        self.raw_store.append(item)

    def on_selection_changed(self, selection: Gtk.SingleSelection, *_args: Any) -> None:
        """Forward row selection events to :attr:`selection_func`."""
        if self._suppress_selection_signal:
            return
        row = selection.get_selected_item()
        if row and self.selection_func:
            item = row.get_item()
            self.selection_func(self, self.model, row, item)

    def select_uuid(self, uuid: str | None) -> bool:
        """Select the visible row whose item has ``item.uuid == uuid`` without firing callbacks.

        :param uuid: Target internal ``__<hex>`` UUID, or ``None`` to clear selection.
        :returns: ``True`` if a matching row was selected, ``False`` if cleared or not found.
        """
        if not isinstance(self.model, Gtk.SingleSelection):
            return False
        self._suppress_selection_signal = True
        try:
            if not uuid:
                self.model.set_selected(Gtk.INVALID_LIST_POSITION)
                return False
            for idx in range(self.store.get_n_items()):
                row = self.store.get_item(idx)
                item = row.get_item() if row is not None else None
                if item is not None and getattr(item, 'uuid', None) == uuid:
                    self.model.set_selected(idx)
                    return True
            self.model.set_selected(Gtk.INVALID_LIST_POSITION)
            return False
        finally:
            self._suppress_selection_signal = False

    def pick_row_at(self, x: float, y: float) -> Gtk.TreeListRow | None:
        """Hit-test :attr:`view` at ``(x, y)`` and return the enclosing ``Gtk.TreeListRow``.

        Walks up from ``view.pick(x, y, Gtk.PickFlags.DEFAULT)`` to a
        ``Gtk.TreeExpander`` (falling back to checking the first child of a hit
        ``cell``/``row`` widget so blank trailing space in a row still matches).

        :param x: View-relative horizontal coordinate.
        :param y: View-relative vertical coordinate.
        :returns: Matching ``Gtk.TreeListRow``, or ``None`` if no row lies under ``(x, y)``.
        """
        cur = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while cur is not None and cur is not self.view:
            if isinstance(cur, Gtk.TreeExpander):
                return cur.get_list_row()
            css_name = cur.get_css_name()
            if css_name == 'cell':
                child = cur.get_first_child()
                if isinstance(child, Gtk.TreeExpander):
                    return child.get_list_row()
            elif css_name == 'row':
                cell = cur.get_first_child()
                if cell is not None:
                    child = cell.get_first_child()
                    if isinstance(child, Gtk.TreeExpander):
                        return child.get_list_row()
            cur = cur.get_parent()
        return None

    def toggle_all(self, expand: bool = True) -> None:
        """Expand or collapse all tree rows in the table.

        :param expand: ``True`` to expand all rows, ``False`` to collapse.
        """
        for row in self.store:
            toggle_expand(row, expand)


def toggle_expand(row: Gtk.TreeListRow, expand: bool) -> None:
    """Recursively expand or collapse ``row`` and its descendant tree rows.

    :param row: ``Gtk.TreeListRow`` instance.
    :param expand: ``True`` to expand, ``False`` to collapse.
    """
    if isinstance(row, Gtk.TreeListRow) and row.is_expandable():
        row.set_expanded(expand)
        children = row.get_children()
        if children:
            for child in children:
                toggle_expand(child, expand)
