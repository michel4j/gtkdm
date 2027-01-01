"""Curated GtkDM + core GTK 4 widget palette for the Display Designer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Optional

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Gio, GObject, Gtk  # noqa: E402

from gtkdm import widgets as gtkdm_widgets  # noqa: E402

GTKDM_PALETTE: dict[str, list[str]] = {
    'display': [
        'Layout',
        'DisplayFrame',
        'TextLabel',
        'DateLabel',
        'Diagram',
        'HideSwitch',
    ],
    'monitor': [
        'TextMonitor',
        'ArrayMonitor',
        'TextPanel',
        'MessageLog',
        'LineMonitor',
        'Byte',
        'Indicator',
        'Gauge',
        'Symbol',
        'Vessel',
        'Shape',
        'Plot',
    ],
    'control': [
        'TextControl',
        'TextEntryMonitor',
        'ScaleControl',
        'TweakControl',
        'CheckControl',
        'CommandButton',
        'OnOffButton',
        'OnOffSwitch',
        'MessageButton',
        'ShellButton',
        'ChoiceButton',
        'ChoiceMenu',
        'DisplayButton',
        'MenuButton',
        'DisplayMenu',
        'DisplayMenuItem',
        'ShellMenuItem',
    ],
}

CORE_GTK_PALETTE: list[str] = [
    'Box',
    'Grid',
    'Fixed',
    'Frame',
    'Notebook',
    'Paned',
    'ScrolledWindow',
    'Overlay',
    'Label',
    'Button',
    'Separator',
    'Window',
    'SizeGroup',
    'Adjustment',
    'TextBuffer',
]


class WidgetSpec(GObject.GObject):
    """Metadata entry representing one placeable widget in the editor palette."""

    name = GObject.Property(type=str)
    gtype_name = GObject.Property(type=str)
    cls = GObject.Property(type=object)
    context = GObject.Property(type=str)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def __str__(self) -> str:
        return f'{self.name} ({self.context})'


def get_widget_store() -> Gio.ListStore:
    """Build the curated ``Gio.ListStore`` of all 35 GtkDM widgets and core GTK 4 containers.

    :returns: ``Gio.ListStore`` of :class:`WidgetSpec` items.
    """
    store = Gio.ListStore(item_type=WidgetSpec)

    for category, names in GTKDM_PALETTE.items():
        for name in names:
            cls = getattr(gtkdm_widgets, name)
            store.append(
                WidgetSpec(
                    name=name,
                    gtype_name=cls.__gtype__.name,
                    cls=cls,
                    context=category,
                )
            )

    for name in CORE_GTK_PALETTE:
        cls = getattr(Gtk, name)
        store.append(
            WidgetSpec(
                name=f'Gtk.{name}',
                gtype_name=cls.__gtype__.name,
                cls=cls,
                context='gtk',
            )
        )

    return store


class WidgetFilter(Gtk.Filter):
    """Category and case-insensitive search filter for :class:`WidgetGallery`."""

    context = GObject.Property(type=str, default='monitor')
    search = GObject.Property(type=str, default='')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connect('notify::context', self.on_update)
        self.connect('notify::search', self.on_update)

    def on_update(self, *_args, **_kwargs) -> None:
        """Emit filter change when category or search query updates."""
        self.emit('changed', Gtk.FilterChange.DIFFERENT)

    def do_match(self, item: Optional[WidgetSpec] = None) -> bool:
        """Return ``True`` if ``item`` matches the active search query or category tab."""
        if item is None:
            return True
        if self.search:
            q = self.search.lower()
            return q in item.name.lower() or q in item.gtype_name.lower()
        return self.context == item.context


class WidgetGallery(Gtk.Box):
    """Sidebar palette listing GtkDM Display/Monitor/Control widgets and core GTK 4 containers."""

    selected = GObject.Property(type=object)

    def __init__(self, entry=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_orientation(Gtk.Orientation.VERTICAL)
        self.store = get_widget_store()
        self.filter = WidgetFilter()
        self.filtered_store = Gtk.FilterListModel(model=self.store, filter=self.filter)
        self.model = Gtk.SingleSelection.new(self.filtered_store)
        self.icon_view = Gtk.GridView(
            model=self.model,
            hexpand=True,
            vexpand=True,
            valign=Gtk.Align.FILL,
            single_click_activate=True,
            max_columns=2,
        )
        self.factory = Gtk.SignalListItemFactory()
        self.factory.connect('setup', self.on_setup)
        self.factory.connect('bind', self.on_bind)
        self.icon_view.set_factory(self.factory)
        self.set_size_request(200, 300)

        self.searchbar = Gtk.SearchEntry(hexpand=True, vexpand=False)
        self.searchbar.add_css_class('searchbar')
        self.searchbar.add_css_class('search')
        self.searchbar.connect('search-changed', self.on_icon_search)

        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        self.toolbar.add_css_class('linked')
        self.toolbar.add_css_class('tools')
        tabs = (
            ('display', 'Display / Layout', 'view-grid-symbolic'),
            ('monitor', 'Monitors', 'format-text-rich-symbolic'),
            ('control', 'Controls', 'checkbox-checked-symbolic'),
            ('gtk', 'Core GTK 4', 'applications-system-symbolic'),
        )
        group = None
        for context, tooltip, icon_name in tabs:
            btn = Gtk.ToggleButton(icon_name=icon_name, has_frame=False)
            btn.connect('toggled', self.on_filter_context, context)
            if group is None:
                group = btn
                btn.set_active(True)
            else:
                btn.set_group(group)
            btn.set_tooltip_text(tooltip)
            self.toolbar.append(btn)

        main_view = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        main_view.set_child(self.icon_view)

        self.append(self.searchbar)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        self.append(main_view)
        self.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        self.append(self.toolbar)
        self.icon_view.connect('activate', self.on_select)

    def on_filter_context(self, btn: Gtk.ToggleButton, context: str) -> None:
        """Switch active palette category when a tab toggle activates."""
        if btn.get_active():
            self.filter.set_property('context', context)

    def on_icon_search(self, bar: Gtk.SearchEntry) -> None:
        """Update search filter text from the palette search entry."""
        self.filter.set_property('search', bar.get_text())

    @staticmethod
    def on_setup(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Create the label widget for a palette grid cell."""
        label = Gtk.Label(xalign=0.0, halign=Gtk.Align.FILL)
        label.set_margin_start(4)
        label.set_margin_end(4)
        label.set_margin_top(2)
        label.set_margin_bottom(2)
        item.set_child(label)

    @staticmethod
    def on_bind(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Bind a :class:`WidgetSpec` name to the palette cell label."""
        label = item.get_child()
        obj: WidgetSpec = item.get_item()
        label.set_text(obj.name)

    def get_selected(self) -> WidgetSpec | None:
        """Return the currently selected :class:`WidgetSpec`, or ``None``."""
        return self.model.get_selected_item()

    def on_select(self, _view: Gtk.GridView, _index: int) -> None:
        """Update :attr:`selected` when a widget is activated in the palette."""
        selected = self.get_selected()
        if selected is not None:
            self.props.selected = selected


class WidgetSelector(Gtk.Popover):
    """Context-menu popover embedding :class:`WidgetGallery` for quick widget insertion.

    :param entry: Optional legacy entry argument forwarded to :class:`WidgetGallery`.
    :param on_widget_selected: Optional callback invoked as
        ``on_widget_selected(spec, xpos, ypos)`` when a widget is activated.
    """

    xpos = GObject.Property(type=float)
    ypos = GObject.Property(type=float)

    def __init__(
        self,
        entry=None,
        *args,
        on_widget_selected: Callable[[WidgetSpec, float, float], None] | None = None,
        **kwargs,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._on_widget_selected = on_widget_selected
        self.add_css_class('popup-selector')
        self.set_autohide(True)
        self.gallery = WidgetGallery(entry=entry)
        self.gallery.icon_view.connect('activate', self.on_select)
        self.set_child(self.gallery)

    def on_select(self, _view: Gtk.GridView, index: int) -> None:
        """Dismiss the popover and notify ``on_widget_selected`` for the chosen widget."""
        spec = self.gallery.model.get_item(index)
        if spec is None:
            spec = self.gallery.get_selected()
        self.popdown()
        if spec is not None and self._on_widget_selected is not None:
            self._on_widget_selected(spec, float(self.props.xpos), float(self.props.ypos))
