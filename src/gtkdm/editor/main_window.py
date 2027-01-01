"""Main designer window for the in-process GtkDM GTK 4 Display Designer."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Gtk, GObject, Adw, Gdk, Gio, GLib

from gtkdm.editor.canvas import DesignCanvas
from gtkdm.editor.clipboard import GdkClipboardAdapter
from gtkdm.editor.inspector import MutationKind, PropertyInspector
from gtkdm.editor.model import (
    Document,
    Item,
    _new_uuid,
    is_free_positioned,
)
from gtkdm.editor.model.clipboard import (
    ClipboardPayloadError,
    ClipboardPort,
    InMemoryClipboard,
    TOP_LEVEL_SIBLING_CLASSES,
    deserialize_clipboard_xml,
    plan_paste,
    serialize_item_to_clipboard_xml,
)
from gtkdm.editor.model.commands import (
    AddNotebookPageCommand,
    AddWidgetCommand,
    Command,
    InsertSubtreeCommand,
    RemoveNotebookPageCommand,
    RemoveWidgetCommand,
    ReparentIntoNewNotebookPageCommand,
    ReparentWidgetCommand,
    UnwrapContainerCommand,
    WrapWidgetCommand,
)
from gtkdm.editor.model.refs import generate_auto_id
from gtkdm.editor.model.structure import (
    DropZone,
    ReparentPlan,
    can_reparent_item,
    can_unwrap_container,
    can_wrap_item,
    list_reparent_destinations,
    make_notebook_page_item,
    next_notebook_page_label,
    notebook_page_child,
    notebook_pages,
    resolve_notebook_page_context,
    resolve_tree_drop,
)
from gtkdm.editor.projection import ItemRow, ProjectionError, gtk_is_widget
from gtkdm.editor.widgets.editors import gallery
from gtkdm.editor.widgets.reparent_dialog import ReparentDialog
from gtkdm.editor.widgets import table
from gtkdm.theme import ThemeSwitcher

WINDOW_TITLE = 'GtkDM Display Designer'
RECENT_DISPLAY_SUFFIXES = frozenset({'.ui', '.blp'})


@Gtk.Template.from_file(str(Path(__file__).parent / "resources" / "app.ui"))
class MainWindow(Adw.ApplicationWindow):
    """Thin Libadwaita chrome coordinator for the GtkDM Display Designer.

    Owns sidebar/headerbar chrome (:class:`PropertyInspector`, widget hierarchy tree,
    widget palette, recent files) and delegates all canvas projection,
    selection, resize, drag, and context-menu mechanics to :attr:`design_canvas`.
    """

    __gtype_name__ = 'MainWindow'

    toast_overlay: Adw.ToastOverlay = Gtk.Template.Child()
    utility_stack: Gtk.Stack = Gtk.Template.Child()
    widgets_view: Gtk.StackPage = Gtk.Template.Child()
    canvas: Gtk.Fixed = Gtk.Template.Child()
    property_view: Gtk.ColumnView = Gtk.Template.Child()
    layout_view: Gtk.ColumnView = Gtk.Template.Child()
    gallery_view: Gtk.Box = Gtk.Template.Child()
    objects_view: Gtk.ColumnView = Gtk.Template.Child()
    menu_button: Gtk.MenuButton = Gtk.Template.Child()
    recent_menu: Gio.Menu = Gtk.Template.Child()
    context_menu: Gio.Menu = Gtk.Template.Child()
    object_id: Adw.EntryRow = Gtk.Template.Child()
    toggle_expand: Gtk.Button = Gtk.Template.Child()
    document: Document | None = None

    def __init__(
        self,
        *args,
        on_state_changed: Callable[[], None] | None = None,
        clipboard: ClipboardPort | None = None,
        **kwargs,
    ):
        kwargs.setdefault('title', WINDOW_TITLE)
        super().__init__(*args, **kwargs)
        self._on_state_changed = on_state_changed
        self.app = self.get_application()
        self.recent_manager = Gtk.RecentManager.get_default()
        self.recent_manager.connect('changed', self.on_recent_files_changed)
        self.on_recent_files_changed(self.recent_manager)

        popover = self.menu_button.get_popover()
        popover.add_child(ThemeSwitcher(), 'theme_switcher')
        popover.set_autohide(True)

        self.objects_expanded = True
        self._active_tree_popover: Gtk.Popover | None = None

        if clipboard is not None:
            self.clipboard: ClipboardPort = clipboard
        elif Gdk.Display.get_default() is not None:
            self.clipboard = GdkClipboardAdapter(self.get_clipboard())
        else:
            self.clipboard = InMemoryClipboard()
        self._clipboard_cancellable: Gio.Cancellable = Gio.Cancellable.new()
        self._clipboard_changed_id = self.clipboard.connect_changed(self._notify_state_changed)
        self.connect('notify::is-active', self._on_is_active_changed)
        self.connect('close-request', self._on_window_close_request)
        self.connect('destroy', self._on_window_teardown)

        self.design_canvas = DesignCanvas(
            self.canvas,
            self.context_menu,
            on_selection_changed=self._on_canvas_selection_changed,
            on_document_mutated=self._on_canvas_document_mutated,
            on_add_widget_requested=self._on_canvas_add_widget_requested,
        )
        self.inspector = PropertyInspector(
            self.property_view,
            self.layout_view,
            self.object_id,
            on_mutation=self._on_inspector_mutation,
            on_commit_command=lambda cmd, prefix: self._commit_command(cmd, error_prefix=prefix),
            on_hover_candidate=self.design_canvas.set_ref_hover,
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
        self.document_tree.enable_drag_and_drop(
            can_drag_uuid=self._can_drag_tree_uuid,
            resolve_drop=self._resolve_tree_drop,
            on_drop=self._on_tree_drop,
        )
        self._tree_secondary_click = Gtk.GestureClick()
        self._tree_secondary_click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._tree_secondary_click.set_button(Gdk.BUTTON_SECONDARY)
        self._tree_secondary_click.connect('pressed', self._on_tree_secondary_click)
        self.objects_view.add_controller(self._tree_secondary_click)
        self.palette = gallery.WidgetGallery()
        self.palette.connect('notify::selected', self.on_palette_widget_selected)
        self.gallery_view.append(self.palette)
        self.toggle_expand.connect('clicked', self.on_toggle_expand)

    @property
    def root(self) -> Gtk.Widget | None:
        """Return the projected root widget mounted on :attr:`design_canvas`, or ``None``."""
        return self.design_canvas.root

    @property
    def selected(self) -> Gtk.Widget | None:
        """Return the currently selected projected widget on :attr:`design_canvas`, or ``None``."""
        return self.design_canvas.selected_widget

    def on_toggle_expand(self, widget):
        """Expand or collapse all rows in :attr:`document_tree`.

        :param widget: Expand/collapse ``Gtk.Button``.
        """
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
        if item is None:
            return
        self.design_canvas.select_uuid(item.uuid)

    def show_toast(self, message: str, *, timeout: int = 3) -> Adw.Toast:
        """Display a non-blocking toast notification over the designer window.

        :param message: Text shown in the toast notification.
        :param timeout: Display duration in seconds.
        :returns: The presented ``Adw.Toast`` instance.
        """
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)
        return toast

    def open_tree_context_menu(self, x: float, y: float) -> Gtk.PopoverMenu:
        """Select the hierarchy-tree row at ``(x, y)`` (if any) and open ``context_menu``.

        :param x: Horizontal coordinate relative to :attr:`objects_view`.
        :param y: Vertical coordinate relative to :attr:`objects_view`.
        :returns: The opened ``Gtk.PopoverMenu``.
        """
        row = self.document_tree.pick_row_at(x, y)
        if row is not None:
            row_item = row.get_item()
            if row_item is not None:
                self.design_canvas.select_uuid(row_item.uuid)

        self._dismiss_active_tree_popover()
        popover = Gtk.PopoverMenu.new_from_model(self.context_menu)
        popover.add_css_class('popup-menu')
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(round(x)), int(round(y)), 10, 10
        popover.set_parent(self.objects_view)
        popover.set_pointing_to(rect)
        popover.connect('closed', self._on_tree_popover_closed)
        self._active_tree_popover = popover
        popover.popup()
        return popover

    def _dismiss_active_tree_popover(self) -> None:
        """Pop down and unparent any open hierarchy-tree context menu popover."""
        popover = self._active_tree_popover
        self._active_tree_popover = None
        if popover is not None:
            popover.popdown()
            if popover.get_parent() is not None:
                popover.unparent()

    @staticmethod
    def _unparent_closed_tree_popover(popover: Gtk.Popover) -> bool:
        """Unparent a closed hierarchy-tree ``Gtk.PopoverMenu`` after action dispatch."""
        if popover.get_parent() is not None:
            popover.unparent()
        return GLib.SOURCE_REMOVE

    def _on_tree_popover_closed(self, popover: Gtk.Popover) -> None:
        """Defer unparenting a closed hierarchy-tree menu so GTK 4 actions still dispatch."""
        if self._active_tree_popover is popover:
            self._active_tree_popover = None
        if popover.get_parent() is not None:
            GLib.idle_add(self._unparent_closed_tree_popover, popover, priority=GLib.PRIORITY_HIGH)

    def _on_tree_secondary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Handle secondary clicks on :attr:`objects_view` by selecting the row and opening the menu."""
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.open_tree_context_menu(x, y)

    def _refresh_document_tree(self) -> None:
        """Repopulate :attr:`document_tree` from all top-level ``Document.objects``."""
        self.document_tree.clear_items()
        if self.document is None:
            return
        for obj in self.document.objects:
            self.document_tree.add_item(ItemRow.from_item(obj))
        self.document_tree.select_uuid(self.design_canvas.selected_uuid)

    def _notify_state_changed(self) -> None:
        """Notify the optional state-change observer (e.g. ``Application.sync_actions``)."""
        if self._on_state_changed is not None:
            self._on_state_changed()

    def _on_is_active_changed(self, *_args) -> None:
        """Refresh action sensitivity on window focus-in (for Wayland clipboard offers)."""
        self._notify_state_changed()

    def _on_window_close_request(self, *_args) -> bool:
        """Cancel pending clipboard reads when the window is asked to close."""
        self._clipboard_cancellable.cancel()
        return False

    def _on_window_teardown(self, *_args) -> None:
        """Cancel pending clipboard reads and disconnect clipboard listeners on destroy."""
        self._clipboard_cancellable.cancel()
        handler_id = self._clipboard_changed_id
        self._clipboard_changed_id = None
        if handler_id is not None and hasattr(self.clipboard, 'disconnect'):
            self.clipboard.disconnect(handler_id)

    def _update_window_title(self) -> None:
        """Update the window title to reflect the active Display filename."""
        if self.document is None:
            self.set_title(WINDOW_TITLE)
        elif self.document.path is None:
            self.set_title(f'Untitled — {WINDOW_TITLE}')
        else:
            self.set_title(f'{self.document.path.name} — {WINDOW_TITLE}')

    def _register_recent(self, path: Path) -> None:
        """Register an opened or saved Display file with :attr:`recent_manager`.

        :param path: Filesystem path of the Display file.
        """
        self.recent_manager.add_item(path.resolve().as_uri())

    def _on_canvas_selection_changed(self, item: Item | None, obj: GObject.Object | None) -> None:
        """Synchronize :attr:`inspector`, tree selection, gallery switch, and actions."""
        if self.design_canvas.selected_placeholder is not None:
            self.utility_stack.set_visible_child(self.gallery_view)
        self.document_tree.select_uuid(self.design_canvas.selected_uuid)
        self.inspector.flush()
        if item is not None:
            current_obj = self.design_canvas.get_widget(item.uuid)
            if current_obj is not None:
                obj = current_obj
        self.inspector.clear()
        if item is None or obj is None or self.document is None:
            self._notify_state_changed()
            return
        self.inspector.inspect(self.document, item, obj)
        self._notify_state_changed()

    def _on_canvas_document_mutated(self) -> None:
        """Refresh :attr:`document_tree` and notify observers after canvas-initiated mutations."""
        self._refresh_document_tree()
        self._notify_state_changed()

    def _on_canvas_add_widget_requested(
        self,
        gtype_name: str,
        *,
        parent_uuid: str | None = None,
        layout: dict[str, str] | None = None,
        child_name: str | None = None,
        is_property_child: bool = False,
    ) -> Item | None:
        """Insert a widget requested from the canvas context selector."""
        return self.add_widget(
            gtype_name,
            parent_uuid=parent_uuid,
            layout=layout,
            child_name=child_name,
            is_property_child=is_property_child,
        )

    def new_design(self, root_class: str = 'GtkWindow', child_class: str = 'Layout') -> None:
        """Create and mount a new empty Display document."""
        self.inspector.clear()
        self.document = Document.new_empty(root_class=root_class, child_class=child_class)
        self.design_canvas.mount(self.document, select_uuid=self.document.root.children[0].uuid)
        self._refresh_document_tree()
        self._update_window_title()
        self._notify_state_changed()

    def load_design(self, filename):
        """Load a ``.ui`` or ``.blp`` Display file and mount it on the design canvas.

        :param filename: Path to the Display file to open.
        """
        self.inspector.clear()
        self.document = Document.from_file(filename)
        self.design_canvas.mount(self.document)
        self._refresh_document_tree()
        if self.document.path is not None:
            self._register_recent(self.document.path)
        self._update_window_title()
        self._notify_state_changed()

    def rebuild_canvas(
        self,
        select_uuid: str | None = None,
        *,
        active_pages: dict[str, str | None] | None = None,
    ) -> None:
        """Re-instantiate widgets from :attr:`document` after a structural mutation.

        :param select_uuid: Optional item UUID to select after rebuilding.
        :param active_pages: Optional mapping of ``notebook_uuid -> page_uuid`` overrides.
        """
        if self.document is None:
            return
        self.inspector.clear()
        self.design_canvas.rebuild(select_uuid=select_uuid, active_pages=active_pages)
        self._refresh_document_tree()

    def _commit_command(
        self,
        cmd: Command,
        *,
        select_uuid: str | None = None,
        error_prefix: str = 'Operation failed',
        active_pages: dict[str, str | None] | None = None,
    ) -> bool:
        """Transactionally execute ``cmd``, rebuild the canvas, and roll back on ``ProjectionError``.

        :param cmd: Reversible command to execute and commit.
        :param select_uuid: Optional explicit item UUID to select after success.
        :param error_prefix: Short prefix shown in the rollback toast on failure.
        :param active_pages: Optional ``notebook_uuid -> page_uuid`` override mapping.
        :returns: ``True`` if committed, ``False`` if rolled back.
        """
        doc = self.document
        if doc is None:
            return False
        bounds_snapshot = doc.snapshot_editor_bounds()
        try:
            cmd.execute()
        except (KeyError, ValueError) as err:
            doc.restore_editor_bounds(bounds_snapshot)
            self.show_toast(f'{error_prefix}: {err}')
            self._notify_state_changed()
            return False

        target_select = select_uuid if select_uuid is not None else cmd.redo_select_uuid
        resolved_pages = dict(active_pages) if active_pages else {}
        redo_page = cmd.redo_active_page
        if redo_page is not None:
            resolved_pages.setdefault(redo_page[0], redo_page[1])
        try:
            self.rebuild_canvas(
                select_uuid=target_select,
                active_pages=resolved_pages or None,
            )
        except ProjectionError as err:
            cmd.undo()
            doc.restore_editor_bounds(bounds_snapshot)
            cur_uid = self.design_canvas.selected_uuid
            cur_item = doc.get_item(cur_uid) if cur_uid else None
            cur_obj = self.design_canvas.get_widget(cur_uid) if cur_uid else None
            if cur_item is not None and cur_obj is not None:
                self.inspector.inspect(doc, cur_item, cur_obj)
            self.show_toast(f'{error_prefix}: {err}')
            self._notify_state_changed()
            return False

        doc.commands.record_executed(cmd)
        self._notify_state_changed()
        return True

    def _can_drag_tree_uuid(self, item_uuid: str) -> bool:
        """Return ``True`` when ``item_uuid`` is eligible to start a hierarchy-tree drag."""
        return self.document is not None and can_reparent_item(self.document, item_uuid)

    def _resolve_tree_drop(
        self,
        drag_uuid: str,
        hover_uuid: str,
        rel_y: float,
        row_height: float,
    ) -> tuple[DropZone, ReparentPlan] | None:
        """Resolve a hierarchy-tree drag hover against the active document and notebook page."""
        if self.document is None:
            return None
        active_page_uuid = self.design_canvas.get_active_page_uuid(hover_uuid)
        return resolve_tree_drop(
            self.document,
            drag_uuid,
            hover_uuid,
            rel_y,
            row_height,
            active_page_uuid=active_page_uuid,
        )

    def _on_tree_drop(self, drag_uuid: str, plan: ReparentPlan) -> bool:
        """Commit a hierarchy-tree drop via :meth:`reparent_item`."""
        return self.reparent_item(drag_uuid, plan)

    def reparent_item(self, item_uuid: str, plan: ReparentPlan) -> bool:
        """Flush Inspector edits and execute a :class:`ReparentPlan` transactionally.

        :param item_uuid: UUID of the item to move.
        :param plan: Resolved :class:`ReparentPlan` destination.
        :returns: ``True`` if the reparent succeeded and was recorded, ``False`` otherwise.
        """
        self.inspector.flush()
        doc = self.document
        if doc is None or not can_reparent_item(doc, item_uuid):
            return False
        if plan.wrap_in_new_notebook_page:
            prev_active = self.design_canvas.get_active_page_uuid(plan.target_parent_uuid)
            cmd: Command = ReparentIntoNewNotebookPageCommand(
                doc,
                item_uuid,
                plan.target_parent_uuid,
                page_index=plan.index,
                prev_active_page_uuid=prev_active,
            )
        else:
            cmd = ReparentWidgetCommand(
                doc,
                item_uuid,
                plan.target_parent_uuid,
                index=plan.index,
                child_name=plan.child_name,
                is_property_child=plan.is_property_child,
            )
        return self._commit_command(cmd, error_prefix='Cannot reparent widget')

    def open_reparent_dialog(self) -> ReparentDialog | None:
        """Flush Inspector edits and present the searchable **Reparent to…** modal dialog.

        :returns: The presented :class:`ReparentDialog`, or ``None`` if selection is ineligible.
        """
        self.inspector.flush()
        doc = self.document
        uid = self.design_canvas.selected_uuid
        if doc is None or not uid or not can_reparent_item(doc, uid):
            return None
        destinations = list_reparent_destinations(doc, uid)
        if not destinations:
            self.show_toast('No eligible destination containers available')
            return None
        dialog = ReparentDialog(
            destinations,
            on_confirm=lambda plan: self.reparent_item(uid, plan),
        )
        dialog.present(self)
        return dialog

    def add_parent_to_selected(self, target_spec: str) -> Item | None:
        """Flush Inspector edits and wrap the selected widget in ``target_spec``.

        :param target_spec: Key in :data:`~gtkdm.editor.model.structure.ADD_PARENT_SPECS`.
        :returns: Newly created parent :class:`Item`, or ``None`` if ineligible or rolled back.
        """
        self.inspector.flush()
        doc = self.document
        uid = self.design_canvas.selected_uuid
        if doc is None or not uid or not can_wrap_item(doc, uid):
            return None
        cmd = WrapWidgetCommand(doc, uid, target_spec)
        if not self._commit_command(cmd, error_prefix='Cannot wrap widget'):
            return None
        return cmd.new_parent

    def unwrap_selected_container(self) -> bool:
        """Flush Inspector edits and unwrap the selected container, promoting content children.

        :returns: ``True`` if unwrapped and committed, ``False`` otherwise.
        """
        self.inspector.flush()
        doc = self.document
        uid = self.design_canvas.selected_uuid
        if doc is None or not uid or not can_unwrap_container(doc, uid):
            return False
        cmd = UnwrapContainerCommand(doc, uid)
        return self._commit_command(cmd, error_prefix='Cannot unwrap container')

    def add_notebook_page(self) -> Item | None:
        """Flush Inspector edits and append a new empty ``GtkNotebookPage`` to the target notebook.

        :returns: Newly created ``GtkNotebookPage`` :class:`Item`, or ``None`` if ineligible.
        """
        self.inspector.flush()
        doc = self.document
        if doc is None:
            return None
        uid = self.design_canvas.selected_uuid
        slot_target = self.design_canvas.selected_slot_target
        nb_item, _page_item = resolve_notebook_page_context(doc, uid, slot_target)
        if nb_item is None:
            return None
        prev_active = self.design_canvas.get_active_page_uuid(nb_item.uuid)
        cmd = AddNotebookPageCommand(
            doc,
            nb_item.uuid,
            prev_selection_uuid=uid,
            prev_active_page_uuid=prev_active,
        )
        if not self._commit_command(cmd, error_prefix='Cannot add page'):
            return None
        return cmd.created_page

    def remove_notebook_page(self) -> bool:
        """Flush Inspector edits and remove the targeted or active ``GtkNotebookPage``.

        :returns: ``True`` if removed and committed, ``False`` otherwise.
        """
        self.inspector.flush()
        doc = self.document
        if doc is None:
            return False
        uid = self.design_canvas.selected_uuid
        slot_target = self.design_canvas.selected_slot_target
        nb_item, direct_page = resolve_notebook_page_context(doc, uid, slot_target)
        if nb_item is None:
            return False
        target_page = direct_page
        if target_page is None:
            active_uid = self.design_canvas.get_active_page_uuid(nb_item.uuid)
            target_page = doc.get_item(active_uid) if active_uid else None
        if target_page is None:
            return False
        cmd = RemoveNotebookPageCommand(doc, target_page.uuid)
        return self._commit_command(cmd, error_prefix='Cannot remove page')

    def select_widget(self, target: Gtk.Widget | None) -> None:
        """Delegate widget selection on the canvas to :attr:`design_canvas`.

        :param target: Projected widget or canvas surface to select.
        """
        self.design_canvas.select_widget(target)

    def _target_container_item(self) -> Item | None:
        """Resolve the container :class:`Item` that should receive a newly placed widget."""
        if self.document is None:
            return None
        return self.document.resolve_target_container(self.design_canvas.selected_uuid)

    def add_widget(
        self,
        object_class: str,
        *,
        parent_uuid: str | None = None,
        properties: dict[str, str] | None = None,
        layout: dict[str, str] | None = None,
        obj_id: str = '',
        child_name: str | None = None,
        is_property_child: bool = False,
    ) -> Item | None:
        """Insert ``object_class`` via :class:`AddWidgetCommand` and refresh the canvas."""
        if self.document is None:
            self.new_design()
        if parent_uuid is None and object_class in TOP_LEVEL_SIBLING_CLASSES:
            effective_id = obj_id
            if not effective_id and not gtk_is_widget(object_class):
                effective_id = generate_auto_id(object_class, self.document.existing_ids())
            item = Item(
                uuid=_new_uuid(),
                object_class=object_class,
                id=effective_id,
                properties=dict(properties or {}),
            )
            cmd = InsertSubtreeCommand(
                self.document,
                item,
                parent_uuid=None,
                description=f'Add {object_class}',
                prev_selection_uuid=self.design_canvas.selected_uuid,
            )
            if not self._commit_command(
                cmd,
                select_uuid=item.uuid,
                error_prefix=f'Cannot add {object_class}',
            ):
                return None
            if (
                self.design_canvas.projection is not None
                and self.design_canvas.projection.get_canvas_widget(item.uuid) is None
            ):
                self.utility_stack.set_visible_child(self.widgets_view.get_child())
            return item
        if parent_uuid is None:
            slot = self.design_canvas.selected_slot_target
            if slot is not None:
                parent_uuid = slot.parent_uuid
                if child_name is None and slot.child_name is not None:
                    child_name = slot.child_name
                    is_property_child = slot.is_property_child
                if layout is None and slot.grid_column is not None and slot.grid_row is not None:
                    layout = {
                        'column': str(slot.grid_column),
                        'row': str(slot.grid_row),
                    }
            else:
                target = self._target_container_item()
                if target is None:
                    return None
                parent_uuid = target.uuid
                if layout is None and target.object_class == 'GtkGrid':
                    col, row = self.document.next_unoccupied_grid_cell(target.uuid)
                    layout = {'column': str(col), 'row': str(row)}

        target_parent = self.document.get_item(parent_uuid)
        # Newly placed GtkNotebook auto-seeds Page 1 (empty child -> DesignPlaceholder on canvas)
        if object_class == 'GtkNotebook' and target_parent is not None and target_parent.object_class != 'GtkNotebook':
            nb_item = Item(
                uuid=_new_uuid(),
                object_class='GtkNotebook',
                id=obj_id,
                child_name=child_name,
                is_property_child=is_property_child,
                properties=dict(properties or {}),
                layout=dict(layout or {}),
            )
            page_item = make_notebook_page_item('Page 1')
            page_item.parent = nb_item
            nb_item.children.append(page_item)
            cmd: Command = InsertSubtreeCommand(
                self.document,
                nb_item,
                parent_uuid=parent_uuid,
                description='Add GtkNotebook',
                prev_selection_uuid=self.design_canvas.selected_uuid,
            )
            if not self._commit_command(cmd, select_uuid=nb_item.uuid, error_prefix='Cannot add GtkNotebook'):
                return None
            return nb_item

        # Placing a regular widget onto a GtkNotebook fills its empty active page, else creates a new page
        if (
            target_parent is not None
            and target_parent.object_class == 'GtkNotebook'
            and object_class != 'GtkNotebookPage'
        ):
            active_uid = self.design_canvas.get_active_page_uuid(target_parent.uuid)
            active_page = self.document.get_item(active_uid) if active_uid else None
            if (
                active_page is None
                or active_page.parent is not target_parent
                or active_page.object_class != 'GtkNotebookPage'
            ):
                pages = notebook_pages(target_parent)
                active_page = pages[0] if pages else None
            if active_page is not None and notebook_page_child(active_page) is None:
                if object_class == 'GtkNotebook':
                    inner_nb = Item(
                        uuid=_new_uuid(),
                        object_class='GtkNotebook',
                        id=obj_id,
                        child_name='child',
                        is_property_child=True,
                        properties=dict(properties or {}),
                    )
                    seed_page = make_notebook_page_item('Page 1')
                    seed_page.parent = inner_nb
                    inner_nb.children.append(seed_page)
                    fill_cmd = InsertSubtreeCommand(
                        self.document,
                        inner_nb,
                        parent_uuid=active_page.uuid,
                        description='Add GtkNotebook',
                        prev_selection_uuid=self.design_canvas.selected_uuid,
                    )
                    if not self._commit_command(
                        fill_cmd,
                        select_uuid=inner_nb.uuid,
                        error_prefix='Cannot add GtkNotebook',
                        active_pages={target_parent.uuid: active_page.uuid},
                    ):
                        return None
                    return inner_nb
                add_cmd = AddWidgetCommand(
                    self.document,
                    active_page.uuid,
                    object_class,
                    properties=properties,
                    layout=layout,
                    obj_id=obj_id,
                    child_name='child',
                    is_property_child=True,
                )
                self.document.commands.push(add_cmd)
                created = add_cmd.created_item
                self.rebuild_canvas(
                    select_uuid=created.uuid if created else None,
                    active_pages={target_parent.uuid: active_page.uuid},
                )
                self._notify_state_changed()
                return created
            inner = Item(
                uuid=_new_uuid(),
                object_class=object_class,
                id=obj_id,
                properties=dict(properties or {}),
            )
            if object_class == 'GtkNotebook':
                seed_page = make_notebook_page_item('Page 1')
                seed_page.parent = inner
                inner.children.append(seed_page)
            new_page = make_notebook_page_item(
                next_notebook_page_label(target_parent),
                content_child=inner,
            )
            insert_cmd = InsertSubtreeCommand(
                self.document,
                new_page,
                parent_uuid=target_parent.uuid,
                description=f'Add {object_class} in new page',
                prev_selection_uuid=self.design_canvas.selected_uuid,
                select_uuid=inner.uuid,
            )
            if not self._commit_command(
                insert_cmd,
                select_uuid=inner.uuid,
                error_prefix=f'Cannot add {object_class}',
                active_pages={target_parent.uuid: new_page.uuid},
            ):
                return None
            return inner

        add_cmd = AddWidgetCommand(
            self.document,
            parent_uuid,
            object_class,
            properties=properties,
            layout=layout,
            obj_id=obj_id,
            child_name=child_name,
            is_property_child=is_property_child,
        )
        self.document.commands.push(add_cmd)
        created = add_cmd.created_item
        self.rebuild_canvas(select_uuid=created.uuid if created else None)
        self._notify_state_changed()
        return created

    def reorder_selected(self, new_position: int) -> bool:
        """Move the currently selected widget to ``new_position`` among its unnamed siblings.

        :param new_position: Target 0-based sibling position.
        :returns: ``True`` if a reorder command was pushed, ``False`` otherwise.
        """
        if self.document is None:
            return False
        uid = self.design_canvas.selected_uuid
        if not uid:
            return False
        item = self.document.get_item(uid)
        if item is None or item.parent is None:
            return False
        target_index = self.document.target_child_index(uid, new_position)
        if target_index is None:
            return False
        self.document.commands.push(
            ReparentWidgetCommand(self.document, uid, item.parent.uuid, index=target_index)
        )
        self.rebuild_canvas(select_uuid=uid)
        self._notify_state_changed()
        return True

    def move_selected_up(self) -> bool:
        """Move the currently selected widget one slot earlier among its siblings."""
        if self.document is None:
            return False
        uid = self.design_canvas.selected_uuid
        info = self.document.child_order_info(uid) if uid else None
        if info is None:
            return False
        pos, _count = info
        return self.reorder_selected(pos - 1)

    def move_selected_down(self) -> bool:
        """Move the currently selected widget one slot later among its siblings."""
        if self.document is None:
            return False
        uid = self.design_canvas.selected_uuid
        info = self.document.child_order_info(uid) if uid else None
        if info is None:
            return False
        pos, _count = info
        return self.reorder_selected(pos + 1)

    def is_context_menu_open(self) -> bool:
        """Return ``True`` when the canvas or hierarchy-tree context menu popover is visible."""
        canvas_popover = self.design_canvas.active_popover
        if isinstance(canvas_popover, Gtk.PopoverMenu) and canvas_popover.get_visible():
            return True
        tree_popover = self._active_tree_popover
        if isinstance(tree_popover, Gtk.PopoverMenu) and tree_popover.get_visible():
            return True
        return False

    def is_text_input_focused(self) -> bool:
        """Return ``True`` when text input, a non-context popover, or a modal dialog should guard shortcuts.

        Always returns ``False`` while a canvas or hierarchy-tree context menu is open so
        context-menu activations are never blocked by stale Inspector focus.
        """
        if self.is_context_menu_open():
            return False
        if self.get_visible_dialog() is not None:
            return True
        if self.app is not None:
            active = self.app.get_active_window()
            if active is not None and active is not self:
                return True
        menu_popover = self.menu_button.get_popover()
        if menu_popover is not None and menu_popover.get_visible():
            return True
        canvas_popover = self.design_canvas.active_popover
        if (
            canvas_popover is not None
            and not isinstance(canvas_popover, Gtk.PopoverMenu)
            and canvas_popover.get_visible()
        ):
            return True
        if self.inspector.has_active_popover():
            return True
        cur = self.get_focus()
        while cur is not None:
            if isinstance(cur, (Gtk.Editable, Gtk.TextView)):
                return True
            if isinstance(cur, Gtk.Popover):
                # Allow context-menu GtkModelButton focus while its action dispatches
                # synchronously after Popover::closed.
                if not (isinstance(cur, Gtk.PopoverMenu) and cur.has_css_class('popup-menu')):
                    return True
            cur = cur.get_parent()
        return False

    def duplicate_selected(self) -> Item | None:
        """Flush Inspector edits and duplicate the selected widget, subtree, or top-level sibling.

        :returns: Newly inserted cloned root :class:`Item`, or ``None`` if ineligible.
        """
        self.inspector.flush()
        if self.document is None:
            return None
        uid = self.design_canvas.selected_uuid
        if not uid:
            return None
        item = self.document.get_item(uid)
        if item is None or self.document.is_protected_root(item):
            return None
        if item.parent is not None and not self.document.can_accept_child(item.parent.uuid):
            return None
        try:
            cloned, parent_uuid, index = self.document.prepare_duplicate(uid)
        except (KeyError, ValueError):
            return None
        cmd = InsertSubtreeCommand(
            self.document,
            cloned,
            parent_uuid=parent_uuid,
            index=index,
            description=f'Duplicate {cloned.object_class}',
            prev_selection_uuid=uid,
        )
        self.document.commands.push(cmd)
        self.rebuild_canvas(select_uuid=cloned.uuid)
        self._notify_state_changed()
        return cloned

    def _serialize_selected_for_clipboard(self) -> tuple[Item, str] | None:
        """Flush Inspector edits, validate selection, serialize XML, and write clipboard."""
        self.inspector.flush()
        if self.document is None:
            return None
        uid = self.design_canvas.selected_uuid
        item = self.document.get_item(uid) if uid else None
        if item is None or self.document.is_protected_root(item):
            return None
        payload = serialize_item_to_clipboard_xml(item)
        self.clipboard.write(payload)
        return (item, payload)

    def copy_selected(self) -> str | None:
        """Flush Inspector edits and copy the selected non-root widget or top-level sibling.

        Read-only operation: never pushes to :attr:`Document.commands`.

        :returns: Serialized canonical clipboard XML payload, or ``None`` if ineligible.
        """
        result = self._serialize_selected_for_clipboard()
        if result is None:
            return None
        _item, payload = result
        self._notify_state_changed()
        return payload

    def cut_selected(self) -> str | None:
        """Flush Inspector edits, copy the selected item, and remove it via ``RemoveWidgetCommand``.

        Blocks cutting protected root/window objects and ``GtkNotebookPage`` ``tab`` widgets.

        :returns: Serialized canonical clipboard XML payload, or ``None`` if ineligible.
        """
        self.inspector.flush()
        if self.document is None:
            return None
        uid = self.design_canvas.selected_uuid
        item = self.document.get_item(uid) if uid else None
        if item is None or not self.document.can_delete_item(item):
            return None
        result = self._serialize_selected_for_clipboard()
        if result is None:
            return None
        item, payload = result
        cmd = RemoveWidgetCommand(
            self.document,
            item.uuid,
            description=f'Cut {item.object_class}',
        )
        if not self._commit_command(cmd, error_prefix=f'Cannot cut {item.object_class}'):
            return None
        return payload

    def paste(self, *, on_complete: Callable[[Item | None], None] | None = None) -> None:
        """Asynchronously read the clipboard and paste its widget subtree into the document.

        Targets a selected ``DesignPlaceholder`` (:class:`SlotTarget`) first, otherwise
        resolves a target container via :meth:`Document.resolve_target_container` or inserts
        top-level sibling classes directly into :attr:`Document.objects`. Displays a
        non-blocking ``Adw.Toast`` with no mutation on :class:`ClipboardPayloadError`.

        :param on_complete: Optional callback receiving the inserted :class:`Item` or ``None``.
        """
        def _finish(result: Item | None = None) -> None:
            if on_complete is not None:
                on_complete(result)

        doc = self.document
        if doc is None:
            _finish()
            return

        selected_uuid = self.design_canvas.selected_uuid
        slot_target = self.design_canvas.selected_slot_target
        if slot_target is not None:
            target_item = doc.get_item(slot_target.parent_uuid)
        else:
            target_item = doc.resolve_target_container(selected_uuid)
        if target_item is not None and is_free_positioned(target_item.object_class):
            free_pos = self.design_canvas.consume_context_paste_point(target_item.uuid)
        else:
            self.design_canvas.clear_context_paste_point()
            free_pos = None
        cancellable = self._clipboard_cancellable

        def _on_clipboard_read(text: str | None, is_custom_mime: bool) -> None:
            if cancellable.is_cancelled() or self.document is not doc or text is None:
                _finish()
                return
            try:
                subtree = deserialize_clipboard_xml(text, is_custom_mime=is_custom_mime)
            except ClipboardPayloadError as err:
                self.show_toast(str(err))
                _finish()
                return
            if subtree is None:
                _finish()
                return
            bounds_snapshot = doc.snapshot_editor_bounds()
            active_page_uuid = (
                self.design_canvas.get_active_page_uuid(target_item.uuid)
                if target_item is not None and target_item.object_class == 'GtkNotebook'
                else None
            )
            try:
                cloned, parent_uuid, index = plan_paste(
                    doc,
                    subtree,
                    selected_uuid=selected_uuid,
                    slot_target=slot_target,
                    free_pos=free_pos,
                    active_page_uuid=active_page_uuid,
                )
            except ClipboardPayloadError as err:
                doc.restore_editor_bounds(bounds_snapshot)
                self.show_toast(str(err))
                _finish()
                return
            prev_sel = selected_uuid or (slot_target.parent_uuid if slot_target is not None else None)
            wrapped_inner = (
                notebook_page_child(cloned)
                if cloned.object_class == 'GtkNotebookPage' and subtree.object_class != 'GtkNotebookPage'
                else None
            )
            target_select = wrapped_inner.uuid if wrapped_inner is not None else cloned.uuid
            active_override: dict[str, str | None] | None = None
            if (
                parent_uuid is not None
                and cloned.object_class == 'GtkNotebookPage'
            ):
                active_override = {parent_uuid: cloned.uuid}
            cmd = InsertSubtreeCommand(
                doc,
                cloned,
                parent_uuid=parent_uuid,
                index=index,
                description=f'Paste {cloned.object_class}',
                prev_selection_uuid=prev_sel,
                select_uuid=target_select,
            )
            cmd.execute()
            try:
                self.rebuild_canvas(select_uuid=target_select, active_pages=active_override)
            except ProjectionError as err:
                cmd.undo()
                doc.restore_editor_bounds(bounds_snapshot)
                cur_uid = self.design_canvas.selected_uuid
                cur_item = doc.get_item(cur_uid) if cur_uid else None
                cur_obj = self.design_canvas.get_widget(cur_uid) if cur_uid else None
                if cur_item is not None and cur_obj is not None:
                    self.inspector.inspect(doc, cur_item, cur_obj)
                self.show_toast(f'Cannot paste widget: {err}')
                self._notify_state_changed()
                _finish()
                return
            doc.commands.record_executed(cmd)
            self._notify_state_changed()
            _finish(wrapped_inner if wrapped_inner is not None else cloned)

        self.clipboard.read_async(_on_clipboard_read, cancellable=cancellable)

    def delete_selected(self) -> bool:
        """Delete the selected non-root widget or top-level sibling via :class:`RemoveWidgetCommand`."""
        if self.document is None:
            return False
        uid = self.design_canvas.selected_uuid
        item = self.document.get_item(uid) if uid else None
        if item is None or not self.document.can_delete_item(item):
            return False
        cmd = RemoveWidgetCommand(self.document, uid)
        return self._commit_command(cmd, error_prefix=f'Cannot delete {item.object_class}')

    def move_selected_layout_child(self, x: float, y: float, snap: int = 8) -> bool:
        """Move the selected widget inside its ``Layout``/``GtkFixed`` parent via undoable command."""
        return self.design_canvas.move_selected_layout_child(x, y, snap=snap)

    def _resolve_command_selection(
        self,
        hint: str | None,
        prev_uuid: str | None,
        prev_parent_uuid: str | None,
    ) -> str | None:
        """Select ``hint`` if still registered in :attr:`document`, else fallback."""
        if self.document is not None and hint and self.document.get_item(hint) is not None:
            return hint
        return self._resolve_selection_fallback(prev_uuid, prev_parent_uuid)

    def undo(self) -> bool:
        """Flush pending inspector edits, undo the last command, and preserve or hint selection."""
        self.inspector.flush()
        if self.document is None or not self.document.commands.can_undo:
            return False
        prev_uuid, prev_parent_uuid = self._capture_selection_fallback()
        cmd = self.document.commands.undo()
        hint = cmd.undo_select_uuid if cmd is not None else None
        select_uid = self._resolve_command_selection(hint, prev_uuid, prev_parent_uuid)
        active_pages = (
            {cmd.undo_active_page[0]: cmd.undo_active_page[1]}
            if cmd is not None and cmd.undo_active_page is not None
            else None
        )
        self.rebuild_canvas(select_uuid=select_uid, active_pages=active_pages)
        self._notify_state_changed()
        return True

    def redo(self) -> bool:
        """Flush pending inspector edits, redo the last undone command, and preserve or hint selection."""
        self.inspector.flush()
        if self.document is None or not self.document.commands.can_redo:
            return False
        prev_uuid, prev_parent_uuid = self._capture_selection_fallback()
        cmd = self.document.commands.redo()
        hint = cmd.redo_select_uuid if cmd is not None else None
        select_uid = self._resolve_command_selection(hint, prev_uuid, prev_parent_uuid)
        active_pages = (
            {cmd.redo_active_page[0]: cmd.redo_active_page[1]}
            if cmd is not None and cmd.redo_active_page is not None
            else None
        )
        self.rebuild_canvas(select_uuid=select_uid, active_pages=active_pages)
        self._notify_state_changed()
        return True

    def _capture_selection_fallback(self) -> tuple[str | None, str | None]:
        """Capture ``(selected_uuid, parent_uuid)`` before undo/redo."""
        if self.document is None:
            return (None, None)
        uid = self.design_canvas.selected_uuid
        if uid is None and self.design_canvas.selected_slot_target is not None:
            return (None, self.design_canvas.selected_slot_target.parent_uuid)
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
            self.design_canvas.refresh_sibling_headers()
            self._refresh_document_tree()
        elif kind == MutationKind.REBUILD:
            select_uid = self.design_canvas.selected_uuid
            if select_uid is None and self.design_canvas.selected_slot_target is not None:
                select_uid = self.design_canvas.selected_slot_target.parent_uuid
            self.rebuild_canvas(select_uuid=select_uid)
        self._notify_state_changed()

    def on_palette_widget_selected(self, palette, _pspec) -> None:
        """Place the widget activated in the sidebar palette into the selected container."""
        spec = palette.props.selected
        if spec is not None:
            self.add_widget(spec.gtype_name)

    def save_design(self, filename: Path | None = None):
        """Save the current design to a file, update title, and register in recent files.

        :param filename: Path of file to save to.
        """
        self.inspector.flush()
        doc = self.document
        if doc is None:
            return
        path = doc.path if not filename else filename
        saved_path = doc.save_to_file(path)
        if self.design_canvas.projection is not None:
            self.design_canvas.projection.root._display_path = str(saved_path)
            for frame in self.design_canvas.projection.sibling_frames.values():
                frame._display_path = str(saved_path)
        self._register_recent(saved_path)
        self._update_window_title()
        self._notify_state_changed()

    def on_recent_files_changed(self, manager):
        """Rebuild :attr:`recent_menu` from ``application/x-designer`` and ``.ui``/``.blp`` entries.

        :param manager: ``Gtk.RecentManager`` instance.
        """
        self.recent_menu.remove_all()
        for recent in manager.get_items():
            try:
                filename, _host = GLib.filename_from_uri(recent.get_uri())
            except GLib.Error:
                continue
            file_path = Path(filename)
            is_designer_mime = recent.get_mime_type() == 'application/x-designer'
            is_display_suffix = file_path.suffix.lower() in RECENT_DISPLAY_SUFFIXES
            if not (is_designer_mime or is_display_suffix):
                continue
            if not file_path.exists():
                continue

            item = Gio.MenuItem()
            item.set_label(recent.get_display_name())
            item.set_action_and_target_value('app.open-recent', GLib.Variant('s', filename))
            self.recent_menu.append_item(item)
