from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import IntEnum, auto
from typing import Any

import gi

from gtkdm.editor.utils.gobject import PropertyView, GroupTitle
from gtkdm.editor.widgets.editors.epics import make_epics_text_editor, make_rgba_editor
from gtkdm.editor.widgets.editors.icons import IconSelector
from gtkdm.editor.widgets.window import Root

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Gio, GObject


class ColumnType(IntEnum):
    TEXT = auto()
    TOGGLE = auto()
    ICON = auto()
    FLOAT = auto()
    INT = auto()
    COLOR = auto()
    PROPERTY = auto()


def calc_digits(min_val: float, max_val: float, steps: int = 10) -> tuple[int, float]:
    """
    Calculate the number of decimal places, and increment for a range of values
    :param min_val: Maximum value
    :param max_val: Minimum value
    :param steps: Number of steps
    :return: Tuple of decimal places and increment
    """
    range_val = abs(max_val - min_val)
    increment = range_val / steps

    # Round the increment to a reasonable number of decimal places
    decimal_places = max(0, -math.floor(math.log10(increment)) + 1)
    increment = round(increment, decimal_places)

    return decimal_places, increment


def remove_controller_type(widget: Gtk.Widget, controller_class: Any, show: bool = False):
    lst = widget.observe_controllers()
    for cnt in lst:
        if isinstance(cnt, controller_class):
            if show:
                print("Removing", cnt, cnt.get_widget())
            widget.remove_controller(cnt)
    del lst


class ComboItem(GObject.Object):
    value = GObject.Property(type=object)
    name = GObject.Property(type=str)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)


class ComboFactory(Gtk.SignalListItemFactory):
    def __init__(self):
        super().__init__()
        self.connect("setup", self.on_setup)
        self.connect("bind", self.on_bind)

    @staticmethod
    def on_setup(factory, item):
        label = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
        item.set_child(label)

    @staticmethod
    def on_bind(factory, item):
        label = item.get_child()
        obj = item.get_item()
        label.set_text(obj.name)


class TableColumn(Gtk.ColumnViewColumn):
    def __init__(self, field='name'):
        super().__init__()
        self.field = field
        self.factory = Gtk.SignalListItemFactory()
        self.factory.connect('setup', self.on_setup)
        self.factory.connect('bind', self.on_bind)
        self.factory.connect('unbind', self.on_unbind)
        self.factory.connect('teardown', self.on_teardown)
        self.set_factory(self.factory)
        self.bindings = {}

    def on_setup(self, widget, item):
        self.setup_item(widget, item)

    def on_bind(self, widget, item):
        self.bind_item(widget, item)

    def on_unbind(self, widget, item):
        self.unbind_item(widget, item)

    def on_teardown(self, widget, item):
        self.destroy_item(widget, item)

    def setup_item(self, widget, item):
        pass

    def bind_item(self, widget, item):
        pass

    def unbind_item(self, widget, item):
        pass

    def destroy_item(self, widget, item):
        pass


@dataclass
class Column:
    title: str
    kind: Any
    field: str
    expand: bool = True
    editable: bool = True
    resizable: bool = False
    fixed_width: int = -1


class IconEntry(Gtk.Entry):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, "document-edit-symbolic")
        self.set_icon_activatable(Gtk.EntryIconPosition.SECONDARY, True)
        self.connect("icon-press", self.on_icon_pressed)
        self.filters = {}

    def on_icon_pressed(self, widget, icon_pos):
        # Create popover with icon chooser
        selector = IconSelector()
        selector.bind_property('selected', self, 'text', 0)
        selector.set_parent(self)
        selector.popup()


class ListEntry(Gtk.Entry):
    list = GObject.Property(type=GObject.TYPE_STRV, nick='List', flags=GObject.ParamFlags.READWRITE)

    def __init__(self, hidden=(), *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.hidden = hidden
        self.bind_property(
            'text', self, 'list', GObject.BindingFlags.BIDIRECTIONAL,
            self.text_to_list,
            self.list_to_text,
            None
        )

    def list_to_text(self, binding, data):
        items = [item for item in data if item not in self.hidden]
        return ", ".join(items)

    def text_to_list(self, entry, data):
        tokens = [token for token in re.split(r'\s*,\s*', data.strip()) if token not in self.hidden]
        return tokens + self.hidden


class TextColumn(TableColumn):
    def setup_item(self, widget, item):
        label = Gtk.Label()
        label.set_halign(Gtk.Align.START)
        label.set_hexpand(True)
        item.set_child(label)

    def bind_item(self, widget, cell):
        row = cell.get_item()
        item = row.get_item()
        label = cell.get_child()
        text = str(item.get_property(self.field))
        label.set_text(text)


class PropertyNameColumn(TextColumn):
    """
    A Column View column which renders a property name in the Property editor
    """

    @staticmethod
    def set_default_style(widget, data: PropertyView):
        if data.default != data.get_value():
            widget.remove_css_class('default')
        else:
            widget.add_css_class('default')
        return False

    def bind_item(self, widget, cell):
        row = cell.get_item()
        item = row.get_item()
        label = cell.get_child()
        text = str(item.get_property(self.field))
        if item.value_type == GroupTitle:
            label.add_css_class('group-title')
        else:
            self.set_default_style(label, item)
            item.bind_to(label, 'css-classes', transform_to=_get_default_css, flags=GObject.BindingFlags.DEFAULT)
        label.set_text(text)


class TreeColumn(TableColumn):
    DEPTH_INDENT = True
    ICON_INDENT = False

    def setup_item(self, widget, cell):
        label = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
        expander = Gtk.TreeExpander(
            indent_for_depth=self.DEPTH_INDENT,
            indent_for_icon=self.ICON_INDENT,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        expander.set_child(label)
        cell.set_child(expander)

    def bind_item(self, widget, cell):
        row = cell.get_item()
        item = row.get_item()
        expander = cell.get_child()
        label = expander.get_child()
        expander.set_list_row(row)
        text = str(item.get_property(self.field))
        label.set_text(text)


class WidgetLabel(Gtk.Box):
    __gtype_name__ = "WidgetLabel"
    type = GObject.Property(type=str, nick='Type')
    name = GObject.Property(type=str, default='', nick='Name')

    def __init__(self, **kwargs):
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
            lambda y, x: bool(x),
            None,
            None,
        )


class WidgetTreeColumn(TreeColumn):
    DEPTH_INDENT = True
    ICON_INDENT = False

    def setup_item(self, widget, cell):
        label = WidgetLabel()
        expander = Gtk.TreeExpander(
            indent_for_depth=self.DEPTH_INDENT,
            indent_for_icon=self.ICON_INDENT,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        expander.set_child(label)
        cell.set_child(expander)

    def bind_item(self, widget, cell):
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


def _get_default_css(_binding, value, data: PropertyView):
    return ['default'] if value == data.default else []


class PropertyTreeColumn(TreeColumn):
    DEPTH_INDENT = False

    def bind_item(self, widget, cell):
        row = cell.get_item()
        item = row.get_item()
        expander = cell.get_child()
        label = expander.get_child()
        expander.set_list_row(row)

        text = str(item.get_property(self.field))

        if item.value_type == GroupTitle:
            label.add_css_class('group-title')
        else:
            self.set_default_style(label, item)
            item.bind_to(label, 'css-classes', transform_to=_get_default_css, flags=GObject.BindingFlags.DEFAULT)
        label.set_text(text)

    @staticmethod
    def set_default_style(widget, data: PropertyView):
        if data.default != data.get_value():
            widget.remove_css_class('default')
        else:
            widget.add_css_class('default')
        return False


def enum_to_object(dropdown, param, data):
    selected = dropdown.get_selected_item()
    if data.target:
        data.target.set_property(data.name, selected.value)
        data.update_property(selected.value)
    return True


def make_bool_child(data) -> Gtk.Widget:
    widget = Gtk.Switch(hexpand=True, halign=Gtk.Align.START, active=data.value)
    data.bind_to(widget, 'active')
    return widget


def make_number_child(data) -> Gtk.Widget:
    digits, incr = (0, 1) if data.value_type == int else calc_digits(data.spec.maximum, data.spec.minimum, 10)
    adj = Gtk.Adjustment(
        value=data.value or 0.0,
        lower=data.spec.minimum,
        upper=data.spec.maximum,
        step_increment=incr,
        page_increment=incr,
        page_size=0,
    )
    widget = Gtk.SpinButton(adjustment=adj, hexpand=True, halign=Gtk.Align.FILL, digits=digits)
    remove_controller_type(widget, Gtk.EventControllerScroll)
    data.bind_to(widget, 'value')
    return widget


def make_text_child(data) -> Gtk.Widget:
    epics_widget = make_epics_text_editor(data)
    if epics_widget is not None:
        return epics_widget
    if 'icon-name' in data.name:
        widget_type = IconEntry
    else:
        widget_type = Gtk.Entry

    value = "" if data.value is None else data.value
    widget = widget_type(hexpand=True, halign=Gtk.Align.FILL, text=value)
    data.bind_to(widget, 'text')
    return widget


def make_list_child(data) -> Gtk.Widget:
    widget = ListEntry(hidden=["design-selected"], hexpand=True, halign=Gtk.Align.FILL)
    widget.set_property('list', data.value)
    data.bind_to(widget, 'list')
    return widget


def make_enum_child(data) -> Gtk.Widget:
    model = Gio.ListStore(item_type=ComboItem)
    selected = -1
    widget = Gtk.DropDown(model=model, factory=ComboFactory(), hexpand=True)
    for member in data.value_type:
        model.append(ComboItem(value=member.value, name=member.name.replace('_', '-').lower()))
        if data.value == member.value:
            selected = member.value
    if selected != -1:
        widget.set_selected(selected)
        widget.connect('notify::selected-item', enum_to_object, data)
    return widget


class PropertyValueColumn(TableColumn):

    def setup_item(self, widget, item):
        pass

    def bind_item(self, widget, cell):
        row = cell.get_item()
        data = row.get_item()

        if data.value_type == GroupTitle:
            child = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
            cell.set_child(child)
        else:
            if data.value_type == bool:
                child = make_bool_child(data)
            elif data.value_type in [int, float]:
                child = make_number_child(data)
            elif data.type_name in ['GStringList']:
                child = make_list_child(data)
            elif data.type_name in ['GParamString'] or data.value_type in [str]:
                child = make_text_child(data)
            elif data.type_name in ['GdkRGBA'] or data.name == 'color':
                child = make_rgba_editor(data)
            elif data.type_name in ['GParamEnum'] or hasattr(data.value_type, '__enum_values__'):
                child = make_enum_child(data)
            else:
                child = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
                child.set_text(str(data.get_property(self.field)))

        cell.set_child(child)

    def unbind_item(self, widget, cell):
        pass


class Table(GObject.Object):

    COLUMNS = {
        'name': Column(title='Property', kind=PropertyTreeColumn, field='nick', expand=False),
        'value': Column(title='Value', kind=PropertyValueColumn, field='default'),
    }

    def __init__(
            self,
            view: Gtk.ColumnView,
            reorder: bool = False,
            item_type: Any = PropertyView,
            selectable=False,
            columns=None,
            headers=True,
            selection_func=None,
    ):
        super().__init__()
        self.item_type = item_type
        self.selection_func = selection_func
        self.headers = headers
        self.raw_store = Gio.ListStore.new(self.item_type)
        self.columns = columns if columns is not None else self.COLUMNS
        self.store = Gtk.TreeListModel.new(
            self.raw_store, passthrough=False, autoexpand=True, create_func=self.add_node
        )
        if selectable:
            self.model = Gtk.SingleSelection(model=self.store)
            self.model.connect('selection-changed', self.on_selection_changed)
        else:
            self.model = Gtk.NoSelection(model=self.store)
        self.view = view
        self.view.set_properties(reorderable=reorder)
        self.view.set_model(self.model)
        if not self.headers:
            header_row: Gtk.ListItemWidget = self.view.get_first_child()
            header_row.set_visible(False)

        for name, col in self.columns.items():
            column = col.kind(col.field)
            if self.headers:
                column.set_title(col.title)
            column.set_expand(col.expand)
            column.set_fixed_width(col.fixed_width)
            self.view.append_column(column)

    def add_node(self, item):
        if item and item.children:
            store = Gio.ListStore.new(self.item_type)
            for child in item.children:
                store.append(child)
            return store
        return None

    def add_columns(self, columns):
        for name, col in columns.items():
            column = col.kind(col.field)
            column.set_title(col.title)
            column.set_expand(col.expand)
            column.set_fixed_width(col.fixed_width)
            self.view.append_column(column)

    def set_column_title(self, name: str, title: str):
        """
        Set the title of the column
        :param name: Column name
        :param title: New title
        """

    def clear_items(self):
        """
        Remove all items from the table
        """
        self.raw_store.remove_all()

    def add_item(self, item):
        """
        Add an item to the model
        :param item: a dict
        :return: a tuple of Gtk.TreePath objects for (parent, child), parent path is None for flat trees
        """
        self.raw_store.append(item)

    def on_selection_changed(self, selection, *args):
        row = selection.get_selected_item()
        if row and self.selection_func:
            item = row.get_item()
            self.selection_func(self, self.model, row, item)

    def toggle_all(self, expand: bool = True):
        """
        Expand all items in the table
        :param expand: Expand all children otherwise collapse
        """

        for row in self.store:
            toggle_expand(row, expand)


def toggle_expand(row: Gtk.TreeListRow, expand: bool):
    """
    Recursively toggle expandable items in the table
    :param row: Gtk.TreeListRow instance
    :param expand: Whether to expand children otherwise collapse
    """

    if isinstance(row, Gtk.TreeListRow) and row.is_expandable():
        row.set_expanded(expand)
        children = row.get_children()
        if children:
            for child in children:
                toggle_expand(child, expand)
