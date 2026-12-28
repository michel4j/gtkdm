"""Lazy, display-safe icon browser popover for the GtkDM PropertyInspector."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from weakref import WeakKeyDictionary

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GObject, Gtk  # noqa: E402

from gtkdm.editor.inspector.core import categorize_icons  # noqa: E402

__all__ = [
    'IconFilter',
    'IconSelector',
    'IconSpec',
    'get_icon_store',
]

_ICON_STORES: WeakKeyDictionary[Gdk.Display, Gio.ListStore] = WeakKeyDictionary()


class IconSpec(GObject.GObject):
    """Row model representing a single themed icon in :class:`IconSelector`."""

    icon_name = GObject.Property(type=str, default='')
    context = GObject.Property(type=str, default='')
    symbolic = GObject.Property(type=bool, default=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)


def get_icon_store(display: Gdk.Display | None = None) -> Gio.ListStore:
    """Return a cached ``Gio.ListStore`` of :class:`IconSpec` items for ``display``.

    When ``display`` is ``None`` (e.g. headless environments without an active
    display server), degrades safely to an empty ``Gio.ListStore(item_type=IconSpec)``
    without touching ``Gdk.Display.get_default()``.

    :param display: Active ``Gdk.Display``, or ``None``.
    :returns: ``Gio.ListStore`` containing :class:`IconSpec` entries.
    """
    if display is None:
        return Gio.ListStore(item_type=IconSpec)
    cached = _ICON_STORES.get(display)
    if cached is not None:
        return cached

    store = Gio.ListStore(item_type=IconSpec)
    theme = Gtk.IconTheme.get_for_display(display)
    grouped_icons = categorize_icons(theme.get_icon_names())
    for context, icon_names in grouped_icons.items():
        for name in icon_names:
            store.append(IconSpec(icon_name=name, context=context, symbolic=name.endswith('-symbolic')))
    _ICON_STORES[display] = store
    return store


class IconFilter(Gtk.Filter):
    """Composite GTK filter matching icon category, search tokens, and symbolic flag."""

    context = GObject.Property(type=str, default='')
    search = GObject.Property(type=str, default='')
    symbolic = GObject.Property(type=bool, default=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.connect('notify::context', self._on_update)
        self.connect('notify::search', self._on_update)
        self.connect('notify::symbolic', self._on_update)

    def _on_update(self, *_args: Any) -> None:
        """Emit filter change notification when any filter criterion updates."""
        self.emit('changed', Gtk.FilterChange.DIFFERENT)

    def do_match(self, item: IconSpec | None = None) -> bool:
        """Return ``True`` if ``item`` matches active context, search, and symbolic criteria."""
        if item is None:
            return True
        if self.symbolic and not item.icon_name.endswith('-symbolic'):
            return False
        if self.context and self.context != item.context:
            return False
        if self.search and not any(token in item.icon_name for token in self.search.split()):
            return False
        return True


class IconSelector(Gtk.Popover):
    """Searchable, lazily populated GTK 4 icon-picker popover.

    Never queries ``Gdk.Display`` at import time; populates and caches its
    icon store per display on instantiation and auto-unparents when closed.

    :param display: Optional ``Gdk.Display`` override; defaults to ``Gdk.Display.get_default()``.
    :param on_select: Optional callback invoked with the chosen icon name.
    """

    selected = GObject.Property(type=str, default='')

    def __init__(
        self,
        *,
        display: Gdk.Display | None = None,
        on_select: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self._on_select_cb = on_select
        self.add_css_class('popup-selector')
        self.set_autohide(True)

        resolved_display = display if display is not None else Gdk.Display.get_default()
        self.store = get_icon_store(resolved_display)
        self.filter = IconFilter(symbolic=True)
        self.filtered_store = Gtk.FilterListModel(model=self.store, filter=self.filter)
        self.model = Gtk.SingleSelection.new(self.filtered_store)
        self.icon_view = Gtk.GridView(
            model=self.model,
            hexpand=True,
            vexpand=True,
            valign=Gtk.Align.FILL,
            single_click_activate=True,
        )
        self.factory = Gtk.SignalListItemFactory()
        self.factory.connect('setup', self.on_setup)
        self.factory.connect('bind', self.on_bind)
        self.icon_view.set_factory(self.factory)
        self.set_size_request(280, 350)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        self.searchbar = Gtk.SearchEntry(hexpand=True, vexpand=False)
        self.searchbar.add_css_class('searchbar')
        self.searchbar.add_css_class('search')
        self.searchbar.connect('search-changed', self._on_icon_search)

        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        self.toolbar.add_css_class('linked')
        self.toolbar.add_css_class('tools')
        contexts = {
            'actions': 'insert-image-symbolic',
            'applications': 'applications-graphics-symbolic',
            'devices': 'battery-good-charging-symbolic',
            'emotes': 'face-cool-symbolic',
            'content': 'x-office-calendar-symbolic',
            'status': 'appointment-soon',
            'other': 'auth-fingerprint-symbolic',
        }
        group: Gtk.ToggleButton | None = None
        for context, icon_name in contexts.items():
            btn = Gtk.ToggleButton(icon_name=icon_name, has_frame=False)
            btn.connect('toggled', self._on_filter_context, context)
            if group is None:
                group = btn
                btn.set_active(True)
            else:
                btn.set_group(group)
            btn.set_tooltip_text(context.title())
            self.toolbar.append(btn)

        sym_btn = Gtk.ToggleButton(
            icon_name='x-office-presentation-symbolic',
            active=True,
            has_frame=False,
        )
        sym_btn.set_tooltip_text('Symbolic')
        sym_btn.connect('toggled', self._on_symbolic_toggled)
        self.toolbar.append(sym_btn)

        main_view = Gtk.ScrolledWindow()
        main_view.set_child(self.icon_view)

        box.append(self.searchbar)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(main_view)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(self.toolbar)

        self.set_child(box)
        self.icon_view.connect('activate', self._on_activate)
        self.connect('closed', self._on_closed)

    def _on_filter_context(self, btn: Gtk.ToggleButton, context: str) -> None:
        """Update active icon category filter when a context button activates."""
        if btn.get_active():
            self.filter.set_property('context', context)

    def _on_symbolic_toggled(self, btn: Gtk.ToggleButton) -> None:
        """Synchronize the symbolic filter toggle without ``GObject.Binding``."""
        active = btn.get_active()
        btn.set_icon_name('x-office-presentation-symbolic' if active else 'x-office-presentation')
        self.filter.set_property('symbolic', active)

    def _on_icon_search(self, bar: Gtk.SearchEntry) -> None:
        """Update icon search filter text."""
        self.filter.set_property('search', bar.get_text())

    @staticmethod
    def on_setup(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Create the ``Gtk.Image`` cell for an icon tile."""
        icon = Gtk.Image(icon_size=Gtk.IconSize.NORMAL, width_request=28, height_request=28)
        item.set_child(icon)

    @staticmethod
    def on_bind(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Populate an icon tile with its ``IconSpec`` name and tooltip."""
        icon = item.get_child()
        obj = item.get_item()
        if icon is not None and obj is not None:
            icon.props.icon_name = obj.icon_name
            icon.set_tooltip_text(obj.icon_name)

    def _on_activate(self, _view: Gtk.GridView, _index: int) -> None:
        """Emit the selected icon name and close the popover."""
        selected = self.model.get_selected_item()
        if selected is not None:
            self.props.selected = selected.icon_name
            if self._on_select_cb is not None:
                self._on_select_cb(selected.icon_name)
        self.popdown()

    def _on_closed(self, *_args: Any) -> None:
        """Unparent the popover automatically when closed."""
        if self.get_parent() is not None:
            self.unparent()
