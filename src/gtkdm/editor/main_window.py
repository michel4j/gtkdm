from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from gi.repository import Gtk, GObject, Adw, Gio, Gdk, GLib

from gtkdm.editor.model import Document, Item
from gtkdm.editor.widgets.editors import gallery
from gtkdm.editor.widgets import table
from gtkdm.editor.utils.gobject import fetch_properties
from gtkdm.editor.widgets.theme_switcher import ThemeSwitcher
from gtkdm.editor.widgets.window import RootManager


class CustomBoxLayoutChild(Gtk.LayoutChild):
    __gtype_name__ = 'CustomBoxLayoutChild'

    position = GObject.Property(type=int, default=0, nick='Position')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.connect('notify::position', self.on_position_changed)

    def on_position_changed(self, *args):
        """ If the position is not zero, reorder the child to the new position users 1-based indexing"""

        manager = self.get_layout_manager()
        box = manager.get_widget()
        widget = self.get_child_widget()
        children = box.observe_children()
        size = len(children)
        index = self.position % size

        cur_index = 0
        for i, child in enumerate(children):
            if child == widget:
                cur_index = i
                break

        # place before index
        target = children[index].get_prev_sibling() if index < cur_index else children[index]

        if widget != target:
            box.reorder_child_after(widget, target)
            print('Position changed', index, target)
        manager.layout_changed()


class CustomBoxLayout(Gtk.BoxLayout):
    __gtype_name__ = 'CustomBoxLayout'

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.children = {}

    def do_create_layout_child(self, widget, for_child):
        layout_child = CustomBoxLayoutChild(child_widget=for_child, layout_manager=self)
        self.children[for_child] = layout_child
        return layout_child

    def get_layout_child(self, child):
        if child not in self.children:
            self.do_create_layout_child(None, child)
        return self.children[child]


@Gtk.Template.from_file(str(Path(__file__).parent / "resources" / "app.ui"))
class MainWindow(Adw.ApplicationWindow):
    __gtype_name__ = 'MainWindow'

    canvas: Gtk.Fixed = Gtk.Template.Child()
    property_view: Gtk.ColumnView = Gtk.Template.Child()
    layout_view: Gtk.ColumnView = Gtk.Template.Child()
    signals_view: Gtk.ColumnView = Gtk.Template.Child()
    gallery_view: Gtk.Box = Gtk.Template.Child()
    objects_view: Gtk.ColumnView = Gtk.Template.Child()
    menu_button: Gtk.MenuButton = Gtk.Template.Child()
    recent_menu: Gio.Menu = Gtk.Template.Child()
    context_menu: Gio.Menu = Gtk.Template.Child()
    template_toggle: Gtk.ToggleButton = Gtk.Template.Child()
    object_id: Adw.EntryRow = Gtk.Template.Child()
    toggle_expand: Gtk.Button = Gtk.Template.Child()
    selected: Gtk.Widget | None = None
    document: Document | None = None
    root: Gtk.Widget | None = None
    desktop: RootManager | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs, title='UI Designer')
        self.app = self.get_application()
        self.recent_manager = Gtk.RecentManager.get_default()
        self.recent_manager.connect('changed', self.on_recent_files_changed)
        self.on_recent_files_changed(self.recent_manager)

        popover = self.menu_button.get_popover()
        popover.add_child(ThemeSwitcher(), 'theme_switcher')

        self.selected = None
        self.objects_expanded = True
        self.had_selection = False
        self.saw_selection = False
        popover.set_autohide(True)

        self.property_table = table.Table(self.property_view, headers=False)
        self.layout_table = table.Table(self.layout_view, headers=False)
        self.signals_table = table.Table(self.signals_view)
        self.document_tree = table.Table(
            self.objects_view,
            item_type=Item,
            selectable=True,
            headers=False,
            selection_func=self.on_widget_selected,
            columns={
                'name': table.Column(title='Widget Hierarchy', kind=table.WidgetTreeColumn, field='object_class', expand=True),
            }
        )
        self.gallery_view.append(gallery.WidgetGallery())
        self.template_toggle.connect('toggled', self.on_template_toggle)
        self.toggle_expand.connect('clicked', self.on_toggle_expand)

    def on_template_toggle(self, widget):
        if widget.get_active():
            widget.set_icon_name('folder-templates-symbolic')
            self.object_id.set_title('Type Name')
            self.root.props.template = True
        else:
            widget.set_icon_name('folder-documents-symbolic')
            self.object_id.set_title('Object ID')
            self.root.props.template = False

    def on_toggle_expand(self, widget):
        self.objects_expanded = not self.objects_expanded
        self.document_tree.toggle_all(expand=self.objects_expanded)
        icon_name = {
            True: 'chevrons-in-vertical-symbolic',
            False: 'chevrons-out-vertical-symbolic',
        }.get(self.objects_expanded)
        widget.set_icon_name(icon_name)

    def on_widget_selected(self, table, model, row, item):
        widget = self.document.get_widget(item.uuid)
        self.select_widget(widget)

    def load_design(self, filename):
        if self.root is not None:
            self.canvas.remove(self.root)
            self.root = None
            self.selected = None
        self.document = Document()
        self.document.load_from_file(filename)

        self.root = self.document.get_root()
        self.document_tree.clear_items()
        self.connect_gestures(self.root)
        self.desktop = RootManager(self.canvas)
        self.canvas.put(self.root, 20, 20)
        self.root.set_halign(Gtk.Align.CENTER)
        self.root.set_valign(Gtk.Align.CENTER)
        self.document_tree.add_item(self.document.get_model())

    def foreach_child(self, widget, callback):
        if widget:
            callback(widget)
            for child in widget.observe_children():
                self.foreach_child(child, callback)

    def save_design(self, filename: Path):
        """
        Save the current design to a file
        :param filename: Path of file to save to
        """

        doc = self.document
        path = doc.path if not filename else filename
        doc.restore_top_level()
        doc.save_to_file(path)

    def connect_gestures(self, widget):
        #self.add_mouse_gestures(widget, Gdk.BUTTON_PRIMARY, self.on_select_capture, Gtk.PropagationPhase.CAPTURE)
        self.add_mouse_gestures(widget, Gdk.BUTTON_SECONDARY, self.on_context_menu, Gtk.PropagationPhase.BUBBLE)
        self.add_mouse_gestures(widget, Gdk.BUTTON_PRIMARY, self.on_select_gesture, Gtk.PropagationPhase.BUBBLE)

        for widget in widget.observe_children():
            self.connect_gestures(widget)

    def fetch_signal_ids(self, obj):
        """
        Get a list of all signal names supported by the object

        :param obj: type (GObject.GType) - Instance or interface type.
        :returns: list of strings
        """

        try:
            parent_type = GObject.type_parent(obj)
            parent_signals = self.fetch_signal_ids(parent_type)

        except RuntimeError:
            parent_signals = []

        return GObject.signal_list_ids(obj) + parent_signals

    def fetch_signals(self, obj) -> dict:
        """
        Fetch and return a dictionary of signal properties for a GObject instance
        :param obj: GObject
        :return: dictionary
        """

        signals = defaultdict(list)
        for signal_id in self.fetch_signal_ids(obj):
            spec = GObject.signal_query(signal_id)

            group_name = spec.itype.name
            signals[group_name].append({
                "nick": spec.signal_name,
                "flags": spec.signal_flags,
                "param_types": spec.param_types,
                "signal": spec,
                "group": group_name,
                "name": spec.signal_name,
            })

        return signals

    @staticmethod
    def add_properties(table_: table.Table, properties: list):
        """
        Add properties to a property table, optionally showing groups
        :param table_: Property Table
        :param properties:  list of properties, or dictionary of properties keys are groups and entries are lists of property dictionaries
        """

        for item in properties:
            table_.add_item(item)

    def select_widget(self, target: Gtk.Widget):
        if not target:
            return None

        if self.selected:
            self.selected.remove_css_class('design-selected')
            self.property_table.clear_items()
            self.layout_table.clear_items()
            self.selected = None

        unique_id = target.get_buildable_id()
        item = self.document.get_item(unique_id)

        if target.has_css_class('design-canvas'):
            return None
        elif not item:
            return self.select_widget(target.get_parent())

        self.selected = target
        self.selected.add_css_class('design-selected')

        if self.selected.has_css_class('design-root'):
            parent = None
        else:
            parent = self.selected.get_parent()
        layout_child = None

        if parent:
            parent_layout_manager = parent.get_layout_manager()

            if parent_layout_manager.__class__.__name__ == 'BoxLayout':
                parent.set_layout_manager(
                    CustomBoxLayout(
                        orientation=parent_layout_manager.get_property("orientation"),
                        spacing=parent_layout_manager.get_property("spacing"),
                        homogeneous=parent_layout_manager.get_property("homogeneous"),
                        baseline_position=parent_layout_manager.get_property("baseline-position"),
                        baseline_child=parent_layout_manager.get_property("baseline-child"),
                    )
                )
                parent_layout_manager = parent.get_layout_manager()

            if parent_layout_manager and parent_layout_manager.__class__.__name__ not in ['BinLayout']:
                layout_child = parent_layout_manager.get_layout_child(target)

        if parent == self.canvas:
            self.template_toggle.set_visible(True)
        else:
            self.template_toggle.set_visible(False)

        properties = fetch_properties(target, item, group=True)
        layout_properties = fetch_properties(layout_child, item, layout=True)

        self.add_properties(self.property_table, properties)
        self.add_properties(self.layout_table, layout_properties)
        return None

    @staticmethod
    def add_mouse_gestures(widget, button, handler, propagation, *data):
        controller = Gtk.GestureClick()
        controller.set_propagation_phase(propagation)
        controller.set_button(button)

        widget.add_controller(controller)
        controller.connect('pressed', handler, *data)

    def on_recent_files_changed(self, manager):
        self.recent_menu.remove_all()
        for recent in manager.get_items():
            if recent.get_mime_type() not in ["application/x-designer"]:
                continue

            filename, host = GLib.filename_from_uri(recent.get_uri())
            if not Path(filename).exists():
                continue

            item = Gio.MenuItem()
            item.set_label(recent.get_display_name())
            item.set_action_and_target_value("app.open-recent", GLib.Variant("s", filename))
            self.recent_menu.append_item(item)

    def on_select_gesture(self, gesture, count, x, y):
        event = gesture.get_current_event()
        this = gesture.get_widget()
        ctrl = (event.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK)
        if ctrl and this == self.selected:
            self.select_widget(self.selected.get_parent())
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        else:
            self.select_widget(this)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def on_context_menu(self, gesture, count, x, y):
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        target = gesture.get_widget()
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = x, y, 10, 10
        if target is self.canvas:
            context_menu = gallery.WidgetSelector(xpos=x, ypos=y)
            context_menu.set_parent(target)
            context_menu.set_pointing_to(rect)
            context_menu.popup()
        else:
            context_menu = Gtk.PopoverMenu.new_from_model(self.context_menu)
            context_menu.add_css_class('popup-menu')
            context_menu.set_parent(target)
            context_menu.set_pointing_to(rect)
            context_menu.popup()

        return False
