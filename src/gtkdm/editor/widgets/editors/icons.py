import re
from typing import Optional

from gi.repository import GObject, Gio, Gtk, Gdk
from gtkdm.editor.widgets.editors.iconspec import categorize_icons


def get_icon_store():
    store = Gio.ListStore(item_type=IconSpec)
    theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
    grouped_icons = categorize_icons(theme.get_icon_names())

    for context, icon_names in grouped_icons.items():
        for name in icon_names:
            store.append(IconSpec(icon_name=name, context=context, symbolic=name.endswith('-symbolic')))

    return store


class IconSpec(GObject.GObject):
    icon_name = GObject.Property(type=str)
    context = GObject.Property(type=str)
    symbolic = GObject.Property(type=bool, default=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class IconFilter(Gtk.Filter):
    context = GObject.Property(type=str, default='')
    search = GObject.Property(type=str, default='')
    symbolic = GObject.Property(type=bool, default=False)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connect('notify::context', self.on_update)
        self.connect('notify::search', self.on_update)
        self.connect('notify::symbolic', self.on_update)

    def on_update(self, *args, **kwargs):
        self.emit('changed', Gtk.FilterChange.DIFFERENT)

    def do_match(self, item: Optional[IconSpec] = None) -> bool:
        if item:
            return (
                ((self.symbolic and item.icon_name.endswith('-symbolic')) or not self.symbolic) and
                ((self.context and self.context == item.context) or not self.context) and
                ((self.search and any([token in item.icon_name for token in self.search.split()])) or not self.search)
            )
        else:
            return True


class IconSelector(Gtk.Popover):
    store = get_icon_store()
    selected = GObject.Property(type=str)

    def __init__(self, entry=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_css_class('popup-selector')
        self.set_autohide(True)
        self.filter = IconFilter()
        self.filtered_store = Gtk.FilterListModel(model=self.store, filter=self.filter)
        self.model = Gtk.SingleSelection.new(self.filtered_store)
        self.icon_view = Gtk.GridView(
            model=self.model, hexpand=True, vexpand=True, valign=Gtk.Align.FILL,
            single_click_activate=True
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
        self.searchbar.connect('search-changed', self.on_icon_search)

        self.toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, homogeneous=True)
        self.toolbar.add_css_class('linked')
        self.toolbar.add_css_class('tools')
        data = {
            'actions': 'insert-image-symbolic',
            'applications': 'applications-graphics-symbolic',
            'devices': 'battery-good-charging-symbolic',
            'emotes': 'face-cool-symbolic',
            'content': 'x-office-calendar-symbolic',
            'status': 'appointment-soon',
            'other': 'auth-fingerprint-symbolic'
        }
        group = None
        for context, icon_name in data.items():
            btn = Gtk.ToggleButton(icon_name=icon_name, has_frame=False)
            btn.connect('toggled', self.on_filter_context, context)
            if group is None:
                group = btn
                btn.set_active(True)
            else:
                btn.set_group(group)
            btn.set_tooltip_text(context.title())
            self.toolbar.append(btn)

        btn = Gtk.ToggleButton(icon_name='x-office-presentation-symbolic', active=True, has_frame=False)
        btn.set_tooltip_text('Symbolic')
        btn.connect(
            'toggled',
            lambda widget:  widget.set_icon_name('x-office-presentation' + ('-symbolic' if widget.get_active() else ''))
        )
        btn.bind_property('active', self.filter, 'symbolic', GObject.BindingFlags.SYNC_CREATE)
        self.toolbar.append(btn)

        main_view = Gtk.ScrolledWindow()
        main_view.set_child(self.icon_view)

        box.append(self.searchbar)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(main_view)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        box.append(self.toolbar)

        self.set_child(box)
        self.icon_view.connect('activate', self.on_select)

    def on_filter_context(self, btn, context):
        self.filter.set_property('context', context)

    def on_icon_search(self, bar):
        self.filter.set_property('search', bar.get_text())

    @staticmethod
    def on_setup(factory, item):
        icon = Gtk.Image(icon_size=Gtk.IconSize.NORMAL, width_request=28, height_request=28)
        item.set_child(icon)

    @staticmethod
    def on_bind(factory, item):
        icon = item.get_child()
        obj = item.get_item()
        icon.props.icon_name = obj.icon_name
        icon.set_tooltip_text(obj.icon_name)

    def on_select(self, view, index):
        selected = self.model.get_selected_item()
        if selected is not None:
            self.props.selected = selected.icon_name
        self.popdown()

