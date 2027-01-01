"""Minimal ``Gtk.ColumnView`` tree-table wrapper for the Display Designer widget hierarchy."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gtk  # noqa: E402

from gtkdm.editor.model.structure import DropZone, ReparentPlan  # noqa: E402

__all__ = [
    'AUTO_EXPAND_DELAY_MS',
    'Column',
    'DROP_CSS_CLASSES',
    'Table',
    'TableColumn',
    'TreeColumn',
    'TreeDragPayload',
    'WidgetLabel',
    'WidgetTreeColumn',
    'toggle_expand',
]

AUTO_EXPAND_DELAY_MS: int = 500
DROP_CSS_CLASSES: dict[DropZone, str] = {
    DropZone.BEFORE: 'drop-before',
    DropZone.INTO: 'drop-into',
    DropZone.AFTER: 'drop-after',
}


class TreeDragPayload(GObject.Object):
    """Internal GObject drag payload carrying a hierarchy-tree item UUID.

    Using a custom GObject subtype causes ``Gtk.DropTarget`` to automatically
    reject external plain-text or foreign drags.

    :param item_uuid: Internal ``__<hex>`` item UUID being dragged.
    """

    __gtype_name__ = 'GtkdmTreeDragPayload'

    def __init__(self, item_uuid: str = '') -> None:
        super().__init__()
        self.uuid: str = item_uuid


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
        self.drag_source: Gtk.DragSource | None = None
        self.drop_target: Gtk.DropTarget | None = None
        self._active_drag_uuid: str | None = None
        self._drop_indicator: tuple[Gtk.Widget, str] | None = None
        self._auto_expand_source_id: int | None = None
        self._auto_expand_row: Gtk.TreeListRow | None = None
        self._dnd_can_drag: Callable[[str], bool] | None = None
        self._dnd_resolve_drop: Callable[[str, str, float, float], tuple[DropZone, ReparentPlan] | None] | None = None
        self._dnd_on_drop: Callable[[str, ReparentPlan], bool] | None = None
        self.view.connect('destroy', self._on_view_destroy)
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
        """Remove all items from the table and clear any active DnD indicator/timer."""
        self._clear_drop_indicator()
        self._cancel_auto_expand()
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

    def _is_expander_hit(self, x: float, y: float) -> bool:
        """Return ``True`` if ``(x, y)`` hits a ``Gtk.TreeExpander`` disclosure arrow."""
        cur = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while cur is not None and cur is not self.view:
            if cur.get_css_name() == 'expander':
                return True
            if isinstance(cur, Gtk.TreeExpander):
                return False
            cur = cur.get_parent()
        return False

    def pick_row_widget_at(self, x: float, y: float) -> tuple[Gtk.TreeListRow, Gtk.Widget] | None:
        """Hit-test :attr:`view` at ``(x, y)`` and return ``(TreeListRow, row_widget)``.

        Walks up from ``view.pick(x, y, Gtk.PickFlags.DEFAULT)`` to find both the
        bound ``Gtk.TreeListRow`` and the enclosing ``GtkColumnViewRowWidget``
        (``css_name == 'row'``) so drop zones and CSS indicators operate across the
        entire row width.

        :param x: View-relative horizontal coordinate.
        :param y: View-relative vertical coordinate.
        :returns: Tuple of ``(row, row_widget)``, or ``None`` if no row lies under ``(x, y)``.
        """
        cur = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        found_row: Gtk.TreeListRow | None = None
        row_widget: Gtk.Widget | None = None
        while cur is not None and cur is not self.view:
            if found_row is None:
                if isinstance(cur, Gtk.TreeExpander):
                    found_row = cur.get_list_row()
                else:
                    css_name = cur.get_css_name()
                    if css_name == 'cell':
                        child = cur.get_first_child()
                        if isinstance(child, Gtk.TreeExpander):
                            found_row = child.get_list_row()
                    elif css_name == 'row':
                        cell = cur.get_first_child()
                        if cell is not None:
                            child = cell.get_first_child()
                            if isinstance(child, Gtk.TreeExpander):
                                found_row = child.get_list_row()
            if cur.get_css_name() == 'row' and row_widget is None:
                row_widget = cur
            if found_row is not None and row_widget is not None:
                return (found_row, row_widget)
            cur = cur.get_parent()
        if found_row is not None and row_widget is not None:
            return (found_row, row_widget)
        return None

    def pick_row_at(self, x: float, y: float) -> Gtk.TreeListRow | None:
        """Hit-test :attr:`view` at ``(x, y)`` and return the enclosing ``Gtk.TreeListRow``.

        :param x: View-relative horizontal coordinate.
        :param y: View-relative vertical coordinate.
        :returns: Matching ``Gtk.TreeListRow``, or ``None`` if no row lies under ``(x, y)``.
        """
        hit = self.pick_row_widget_at(x, y)
        return hit[0] if hit is not None else None

    # --- View-level Drag-and-Drop (GTK 4.24.2 ColumnView pattern) ---

    def _on_view_destroy(self, *_args: Any) -> None:
        """Cancel pending auto-expand timers and clear drop state on view destruction."""
        self._cancel_auto_expand()
        self._clear_drop_indicator()
        self._active_drag_uuid = None

    def _clear_drop_indicator(self) -> None:
        """Remove any active drop-zone CSS class from the tracked hovered row widget."""
        if self._drop_indicator is not None:
            widget, css_class = self._drop_indicator
            self._drop_indicator = None
            widget.remove_css_class(css_class)

    def _set_drop_indicator(self, row_widget: Gtk.Widget, zone: DropZone) -> None:
        """Apply the CSS indicator class for ``zone`` onto ``row_widget``."""
        target_cls = DROP_CSS_CLASSES[zone]
        if self._drop_indicator == (row_widget, target_cls):
            return
        self._clear_drop_indicator()
        row_widget.add_css_class(target_cls)
        self._drop_indicator = (row_widget, target_cls)

    def _cancel_auto_expand(self) -> None:
        """Cancel any scheduled auto-expand timeout source."""
        if self._auto_expand_source_id is not None:
            GLib.source_remove(self._auto_expand_source_id)
            self._auto_expand_source_id = None
        self._auto_expand_row = None

    def _schedule_auto_expand(self, row: Gtk.TreeListRow) -> None:
        """Schedule a single view-level timeout to expand a collapsed expandable row."""
        if not row.is_expandable() or row.get_expanded():
            self._cancel_auto_expand()
            return
        if self._auto_expand_row is row and self._auto_expand_source_id is not None:
            return
        self._cancel_auto_expand()
        self._auto_expand_row = row

        def _on_timeout() -> bool:
            self._auto_expand_source_id = None
            target = self._auto_expand_row
            self._auto_expand_row = None
            if target is not None and target.is_expandable() and not target.get_expanded():
                target.set_expanded(True)
            return GLib.SOURCE_REMOVE

        self._auto_expand_source_id = GLib.timeout_add(AUTO_EXPAND_DELAY_MS, _on_timeout)

    def _compute_row_rel_y(self, row_widget: Gtk.Widget, x: float, y: float) -> tuple[float, float]:
        """Return ``(rel_y, row_height)`` for a view-relative pointer coordinate."""
        height = float(row_widget.get_height())
        pt = Graphene.Point()
        pt.init(float(x), float(y))
        ok, out_pt = self.view.compute_point(row_widget, pt)
        if ok:
            return (float(out_pt.y), height)
        return (height * 0.5, height)

    def enable_drag_and_drop(
        self,
        *,
        can_drag_uuid: Callable[[str], bool],
        resolve_drop: Callable[[str, str, float, float], tuple[DropZone, ReparentPlan] | None],
        on_drop: Callable[[str, ReparentPlan], bool],
    ) -> None:
        """Attach single view-level ``DragSource`` and ``DropTarget`` onto :attr:`view`.

        Avoids recycled-cell handler leaks, unstable ``id(cell)`` wrappers, and
        ``TreeExpander`` (``halign=START``) dead zones. Leaves ``SingleSelection``
        and secondary-click context menus unconflicted (button 1, BUBBLE phase).

        :param can_drag_uuid: Predicate deciding whether an item UUID may be dragged.
        :param resolve_drop: Resolver mapping ``(drag_uuid, hover_uuid, rel_y, row_height)``
            to ``(DropZone, ReparentPlan)`` or ``None``.
        :param on_drop: Commit handler invoked in ``DropTarget::drop`` with
            ``(drag_uuid, plan)``.
        """
        if self.drag_source is not None:
            self.view.remove_controller(self.drag_source)
        if self.drop_target is not None:
            self.view.remove_controller(self.drop_target)

        self._dnd_can_drag = can_drag_uuid
        self._dnd_resolve_drop = resolve_drop
        self._dnd_on_drop = on_drop

        drag_source = Gtk.DragSource()
        drag_source.set_actions(Gdk.DragAction.MOVE)
        drag_source.set_button(Gdk.BUTTON_PRIMARY)
        drag_source.set_propagation_phase(Gtk.PropagationPhase.BUBBLE)
        drag_source.connect('prepare', self._on_dnd_prepare)
        drag_source.connect('drag-end', self._on_dnd_end)
        drag_source.connect('drag-cancel', self._on_dnd_cancel)
        self.view.add_controller(drag_source)
        self.drag_source = drag_source

        drop_target = Gtk.DropTarget.new(TreeDragPayload.__gtype__, Gdk.DragAction.MOVE)
        drop_target.connect('accept', self._on_dnd_accept)
        drop_target.connect('motion', self._on_dnd_motion)
        drop_target.connect('leave', self._on_dnd_leave)
        drop_target.connect('drop', self._on_dnd_drop)
        self.view.add_controller(drop_target)
        self.drop_target = drop_target

    def _on_dnd_prepare(
        self,
        _source: Gtk.DragSource,
        x: float,
        y: float,
    ) -> Gdk.ContentProvider | None:
        """Start a MOVE drag with :class:`TreeDragPayload` when clicking a draggable row."""
        self._active_drag_uuid = None
        if self._is_expander_hit(x, y):
            return None
        hit = self.pick_row_widget_at(x, y)
        if hit is None:
            return None
        row, _row_widget = hit
        item = row.get_item()
        uuid = getattr(item, 'uuid', None) if item is not None else None
        if not uuid or (self._dnd_can_drag is not None and not self._dnd_can_drag(uuid)):
            return None
        self._active_drag_uuid = uuid
        payload = TreeDragPayload(uuid)
        value = GObject.Value(TreeDragPayload.__gtype__, payload)
        return Gdk.ContentProvider.new_for_value(value)

    def _on_dnd_accept(self, _target: Gtk.DropTarget, drop: Gdk.Drop | None) -> bool:
        """Accept only internal :class:`TreeDragPayload` drags."""
        if self._active_drag_uuid is not None:
            return True
        if drop is not None:
            formats = drop.get_formats()
            if formats is not None and formats.contain_gtype(TreeDragPayload.__gtype__):
                return True
        return False

    def _on_dnd_motion(
        self,
        _target: Gtk.DropTarget,
        x: float,
        y: float,
    ) -> Gdk.DragAction:
        """Update row drop indicator CSS and auto-expand timer during drag hover."""
        drag_uuid = self._active_drag_uuid
        if not drag_uuid or self._dnd_resolve_drop is None:
            self._clear_drop_indicator()
            self._cancel_auto_expand()
            return Gdk.DragAction(0)

        hit = self.pick_row_widget_at(x, y)
        if hit is None:
            self._clear_drop_indicator()
            self._cancel_auto_expand()
            return Gdk.DragAction(0)

        row, row_widget = hit
        row_item = row.get_item()
        hover_uuid = getattr(row_item, 'uuid', None) if row_item is not None else None
        if not hover_uuid:
            self._clear_drop_indicator()
            self._cancel_auto_expand()
            return Gdk.DragAction(0)

        rel_y, row_height = self._compute_row_rel_y(row_widget, x, y)
        resolved = self._dnd_resolve_drop(drag_uuid, hover_uuid, rel_y, row_height)
        if resolved is None:
            self._clear_drop_indicator()
            self._cancel_auto_expand()
            return Gdk.DragAction(0)

        zone, _plan = resolved
        self._set_drop_indicator(row_widget, zone)
        if zone is DropZone.INTO:
            self._schedule_auto_expand(row)
        else:
            self._cancel_auto_expand()
        return Gdk.DragAction.MOVE

    def _on_dnd_leave(self, _target: Gtk.DropTarget) -> None:
        """Clear drop indicator CSS and cancel auto-expand timer when leaving the view."""
        self._clear_drop_indicator()
        self._cancel_auto_expand()

    def _on_dnd_drop(
        self,
        _target: Gtk.DropTarget,
        value: Any,
        x: float,
        y: float,
    ) -> bool:
        """Execute ``on_drop`` inside ``drop`` (never ``drag-end``) and clear drag state."""
        self._clear_drop_indicator()
        self._cancel_auto_expand()
        drag_uuid = value.uuid if isinstance(value, TreeDragPayload) else self._active_drag_uuid
        self._active_drag_uuid = None
        if not drag_uuid or self._dnd_resolve_drop is None or self._dnd_on_drop is None:
            return False

        hit = self.pick_row_widget_at(x, y)
        if hit is None:
            return False
        row, row_widget = hit
        row_item = row.get_item()
        hover_uuid = getattr(row_item, 'uuid', None) if row_item is not None else None
        if not hover_uuid:
            return False

        rel_y, row_height = self._compute_row_rel_y(row_widget, x, y)
        resolved = self._dnd_resolve_drop(drag_uuid, hover_uuid, rel_y, row_height)
        if resolved is None:
            return False
        _zone, plan = resolved
        return bool(self._dnd_on_drop(drag_uuid, plan))

    def _on_dnd_end(self, *_args: Any) -> None:
        """Clean up drag indicator, timer, and active UUID when drag finishes."""
        self._clear_drop_indicator()
        self._cancel_auto_expand()
        self._active_drag_uuid = None

    def _on_dnd_cancel(self, *_args: Any) -> bool:
        """Clean up drag state when a drag is cancelled."""
        self._clear_drop_indicator()
        self._cancel_auto_expand()
        self._active_drag_uuid = None
        return False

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
