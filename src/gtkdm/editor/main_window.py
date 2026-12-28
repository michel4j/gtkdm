"""Main designer window for the in-process GtkDM GTK 4 Display Designer."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from gi.repository import Gtk, GObject, Adw, Gio, Gdk, GLib

from gtkdm.editor.inspector import MutationKind, PropertyInspector
from gtkdm.editor.model import (
    DESIGN_CANVAS_CSS_CLASS,
    DESIGN_ROOT_CSS_CLASS,
    Document,
    Item,
    SELECTED_CSS_CLASS,
    is_free_positioned,
)
from gtkdm.editor.model.commands import (
    AddWidgetCommand,
    MoveLayoutChildCommand,
    RemoveWidgetCommand,
)
from gtkdm.editor.projection import CanvasProjection, ItemRow
from gtkdm.editor.widgets.editors import gallery
from gtkdm.editor.widgets import table
from gtkdm.editor.widgets.theme_switcher import ThemeSwitcher
from gtkdm.editor.widgets.window import RootManager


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
    _projection: CanvasProjection | None = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs, title='UI Designer')
        self.app = self.get_application()
        self.recent_manager = Gtk.RecentManager.get_default()
        self.recent_manager.connect('changed', self.on_recent_files_changed)
        self.on_recent_files_changed(self.recent_manager)

        popover = self.menu_button.get_popover()
        popover.add_child(ThemeSwitcher(), 'theme_switcher')

        self.selected = None
        self._projection = None
        self.objects_expanded = True
        self.had_selection = False
        self.saw_selection = False
        popover.set_autohide(True)

        self.inspector = PropertyInspector(
            self.property_view,
            self.layout_view,
            self.object_id,
            on_mutation=self._on_inspector_mutation,
        )
        self.document_tree = table.Table(
            self.objects_view,
            item_type=ItemRow,
            selectable=True,
            headers=False,
            selection_func=self.on_widget_selected,
            columns={
                'name': table.Column(title='Widget Hierarchy', kind=table.WidgetTreeColumn, field='object_class', expand=True),
            }
        )
        self.palette = gallery.WidgetGallery()
        self.palette.connect('notify::selected', self.on_palette_widget_selected)
        self.gallery_view.append(self.palette)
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
        """Select the canvas widget corresponding to a clicked hierarchy-tree row.

        :param table: Source widget-hierarchy :class:`~gtkdm.editor.widgets.table.Table`.
        :param model: Active ``Gtk.SelectionModel``.
        :param row: Selected ``Gtk.TreeListRow``, or ``None``.
        :param item: Selected :class:`~gtkdm.editor.projection.ItemRow` snapshot.
        """
        if self._projection is None or item is None:
            return
        widget = self._projection.get_widget(item.uuid)
        if widget is None or not isinstance(widget, Gtk.Widget):
            return
        self.select_widget(widget)

    def _refresh_document_tree(self) -> None:
        """Repopulate :attr:`document_tree` from all top-level ``Document.objects``."""
        self.document_tree.clear_items()
        if self.document is None:
            return
        for obj in self.document.objects:
            self.document_tree.add_item(ItemRow.from_item(obj))

    def _mount_document_root(self, select_uuid: str | None = None) -> None:
        """Rebuild the canvas projection and object tree from :attr:`document`."""
        if self.root is not None:
            self.canvas.remove(self.root)
            self.root = None
            self.selected = None
            self.inspector.clear()

        self._projection = CanvasProjection.from_document(self.document)
        self.root = self._projection.root
        self.connect_gestures(self.root)
        self.desktop = RootManager(self.canvas)
        self.canvas.put(self.root, 20, 20)
        self.root.set_halign(Gtk.Align.CENTER)
        self.root.set_valign(Gtk.Align.CENTER)
        self._refresh_document_tree()
        if select_uuid:
            widget = self._projection.get_widget(select_uuid)
            if isinstance(widget, Gtk.Widget):
                self.select_widget(widget)

    def new_design(self, root_class: str = 'GtkWindow', child_class: str = 'Layout') -> None:
        """Create and mount a new empty Display document."""
        self.document = Document.new_empty(root_class=root_class, child_class=child_class)
        self._mount_document_root(select_uuid=self.document.root.children[0].uuid)

    def load_design(self, filename):
        """Load a ``.ui`` or ``.blp`` Display file and mount it on the design canvas.

        :param filename: Path to the Display file to open.
        """
        self.document = Document.from_file(filename)
        self._mount_document_root()

    def rebuild_canvas(self, select_uuid: str | None = None) -> None:
        """Re-instantiate widgets from :attr:`document` after a structural mutation."""
        if self.document is None:
            return
        self._mount_document_root(select_uuid=select_uuid)

    def _target_container_item(self) -> Item | None:
        """Resolve the container :class:`Item` that should receive a newly placed widget."""
        if self.document is None:
            return None
        selected_uuid = self.selected.get_buildable_id() if self.selected is not None else None
        return self.document.resolve_target_container(selected_uuid)

    def add_widget(
        self,
        object_class: str,
        *,
        parent_uuid: str | None = None,
        properties: dict[str, str] | None = None,
        layout: dict[str, str] | None = None,
        obj_id: str = '',
    ) -> Item | None:
        """Insert ``object_class`` via :class:`AddWidgetCommand` and refresh the canvas."""
        if self.document is None:
            self.new_design()
        if parent_uuid is None:
            target = self._target_container_item()
            if target is None:
                return None
            parent_uuid = target.uuid
        cmd = AddWidgetCommand(
            self.document,
            parent_uuid,
            object_class,
            properties=properties,
            layout=layout,
            obj_id=obj_id,
        )
        self.document.commands.push(cmd)
        created = cmd.created_item
        self.rebuild_canvas(select_uuid=created.uuid if created else None)
        return created

    def delete_selected(self) -> bool:
        """Delete the currently selected non-root widget via :class:`RemoveWidgetCommand`."""
        if self.document is None or self.selected is None:
            return False
        uid = self.selected.get_buildable_id()
        item = self.document.get_item(uid)
        if item is None or item.parent is None:
            return False
        parent_uuid = item.parent.uuid
        self.document.commands.push(RemoveWidgetCommand(self.document, uid))
        self.rebuild_canvas(select_uuid=parent_uuid)
        return True

    def move_selected_layout_child(self, x: float, y: float, snap: int = 8) -> bool:
        """Move the selected widget inside its ``Layout``/``GtkFixed`` parent via undoable command."""
        if self.document is None or self.selected is None:
            return False
        uid = self.selected.get_buildable_id()
        item = self.document.get_item(uid)
        if item is None or item.parent is None or not is_free_positioned(item.parent.object_class):
            return False
        self.document.commands.push(MoveLayoutChildCommand(self.document, uid, x, y, snap=snap))
        self.rebuild_canvas(select_uuid=uid)
        return True

    def undo(self) -> bool:
        """Flush pending inspector edits, undo the last command, and preserve selection."""
        self.inspector.flush()
        if self.document is None or not self.document.commands.can_undo:
            return False
        prev_uuid, prev_parent_uuid = self._capture_selection_fallback()
        self.document.commands.undo()
        self.rebuild_canvas(select_uuid=self._resolve_selection_fallback(prev_uuid, prev_parent_uuid))
        return True

    def redo(self) -> bool:
        """Flush pending inspector edits, redo the last undone command, and preserve selection."""
        self.inspector.flush()
        if self.document is None or not self.document.commands.can_redo:
            return False
        prev_uuid, prev_parent_uuid = self._capture_selection_fallback()
        self.document.commands.redo()
        self.rebuild_canvas(select_uuid=self._resolve_selection_fallback(prev_uuid, prev_parent_uuid))
        return True

    def _capture_selection_fallback(self) -> tuple[str | None, str | None]:
        """Capture ``(selected_uuid, parent_uuid)`` before undo/redo."""
        if self.document is None or self.selected is None:
            return (None, None)
        uid = self.selected.get_buildable_id()
        item = self.document.get_item(uid) if uid else None
        parent_uid = item.parent.uuid if (item is not None and item.parent is not None) else None
        return (uid, parent_uid)

    def _resolve_selection_fallback(
        self,
        prev_uuid: str | None,
        prev_parent_uuid: str | None,
    ) -> str | None:
        """Select ``prev_uuid`` if still present, else ``prev_parent_uuid``, else ``None``."""
        if self.document is None:
            return None
        if prev_uuid and self.document.get_item(prev_uuid) is not None:
            return prev_uuid
        if prev_parent_uuid and self.document.get_item(prev_parent_uuid) is not None:
            return prev_parent_uuid
        return None

    def _on_inspector_mutation(self, kind: MutationKind) -> None:
        """React to committed inspector mutations via :class:`MutationKind`."""
        if kind == MutationKind.TREE:
            self._refresh_document_tree()
        elif kind == MutationKind.REBUILD:
            uid = self.selected.get_buildable_id() if self.selected is not None else None
            self.rebuild_canvas(select_uuid=uid)

    def on_palette_widget_selected(self, palette, _pspec) -> None:
        """Place the widget activated in the sidebar palette into the selected container."""
        spec = palette.props.selected
        if spec is not None:
            self.add_widget(spec.gtype_name)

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
        self.inspector.flush()
        doc = self.document
        path = doc.path if not filename else filename
        doc.save_to_file(path)

    def connect_gestures(self, widget):
        """Attach selection, context-menu, and free-position drag gestures recursively.

        :param widget: Root or descendant GTK widget on the design canvas.
        """
        self.add_mouse_gestures(widget, Gdk.BUTTON_SECONDARY, self.on_context_menu, Gtk.PropagationPhase.BUBBLE)
        self.add_mouse_gestures(widget, Gdk.BUTTON_PRIMARY, self.on_select_gesture, Gtk.PropagationPhase.BUBBLE)

        # Attach drag-to-move gesture for children inside free-positioned containers
        uid = widget.get_buildable_id() if hasattr(widget, 'get_buildable_id') else None
        item = self.document.get_item(uid) if (self.document and uid) else None
        if item is not None and item.parent is not None and is_free_positioned(item.parent.object_class):
            drag = Gtk.GestureDrag()
            drag.set_button(Gdk.BUTTON_PRIMARY)
            state = {'start_x': 0.0, 'start_y': 0.0}

            def _on_drag_begin(_g, _x, _y):
                state['start_x'], state['start_y'] = Document.parse_translate(item.layout.get('transform'))

            def _on_drag_end(_g, offset_x, offset_y):
                if abs(offset_x) >= 2 or abs(offset_y) >= 2:
                    self.select_widget(widget)
                    self.move_selected_layout_child(state['start_x'] + offset_x, state['start_y'] + offset_y)

            drag.connect('drag-begin', _on_drag_begin)
            drag.connect('drag-end', _on_drag_end)
            widget.add_controller(drag)

        for child in widget.observe_children():
            self.connect_gestures(child)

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

    def select_widget(self, target: Gtk.Widget):
        """Highlight ``target`` on the canvas and populate the property/layout inspector.

        :param target: Canvas widget to select.
        """
        if not target:
            return None

        if self.selected:
            self.inspector.flush()
            self.selected.remove_css_class(SELECTED_CSS_CLASS)
            self.inspector.clear()
            self.selected = None

        unique_id = target.get_buildable_id()
        item = self.document.get_item(unique_id) if self.document else None

        if target.has_css_class(DESIGN_CANVAS_CSS_CLASS):
            return None
        elif not item:
            return self.select_widget(target.get_parent())

        self.selected = target
        self.selected.add_css_class(SELECTED_CSS_CLASS)

        parent = None if self.selected.has_css_class(DESIGN_ROOT_CSS_CLASS) else self.selected.get_parent()
        self.template_toggle.set_visible(parent == self.canvas)

        self.inspector.inspect(self.document, item, target)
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
