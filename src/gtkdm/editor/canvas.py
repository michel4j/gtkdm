"""Deep design-canvas controller owning projection, root resize, selection, drag, and menus."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')

from gi.repository import Gdk, Gio, Graphene, Gtk  # noqa: E402

from gtkdm.editor.model import (  # noqa: E402
    DESIGN_CANVAS_CSS_CLASS,
    Document,
    Item,
    SELECTED_CSS_CLASS,
    is_free_positioned,
)
from gtkdm.editor.model.commands import (  # noqa: E402
    MoveLayoutChildCommand,
    ResizeRootCommand,
    snap_coord,
)
from gtkdm.editor.projection import CanvasProjection  # noqa: E402
from gtkdm.editor.widgets.editors import gallery  # noqa: E402
from gtkdm.editor.widgets.window import Root, RootManager  # noqa: E402

__all__ = ['DesignCanvas']

_DEFAULT_ROOT_X = 20
_DEFAULT_ROOT_Y = 20
_DRAG_MOVE_THRESHOLD = 2.0


class DesignCanvas:
    """Controller wrapping the template ``Gtk.Fixed`` surface and widget context menu.

    Owns :class:`~gtkdm.editor.projection.CanvasProjection` lifecycle, a single-instance
    :class:`~gtkdm.editor.widgets.window.RootManager`, recursive widget selection/context-menu/drag
    gestures, and canvas-level empty-space click and :class:`WidgetSelector` insertion.

    :param canvas: Template ``Gtk.Fixed`` widget hosting the projected Display root.
    :param context_menu: ``Gio.Menu`` model displayed on widget secondary-click.
    :param on_selection_changed: Optional callback invoked as ``(item, widget)`` when selection changes.
    :param on_document_mutated: Optional callback invoked after canvas-initiated commands commit.
    :param on_add_widget_requested: Optional callback invoked as
        ``(gtype_name, *, parent_uuid=None, layout=None)`` when inserting from ``WidgetSelector``.
    :param snap: Default grid spacing in pixels for moves, resizes, and context-menu placement.
    """

    def __init__(
        self,
        canvas: Gtk.Fixed,
        context_menu: Gio.Menu,
        *,
        on_selection_changed: Callable[[Item | None, Gtk.Widget | None], None] | None = None,
        on_document_mutated: Callable[[], None] | None = None,
        on_add_widget_requested: Callable[..., Any] | None = None,
        snap: int = 8,
    ) -> None:
        self.canvas = canvas
        self.context_menu = context_menu
        self._on_selection_changed = on_selection_changed
        self._on_document_mutated = on_document_mutated
        self._on_add_widget_requested = on_add_widget_requested
        self.snap = snap

        self._document: Document | None = None
        self._projection: CanvasProjection | None = None
        self._root: Gtk.Widget | None = None
        self._selected_widget: Gtk.Widget | None = None
        self._active_popover: Gtk.Popover | None = None

        # Single-instance RootManager and canvas-level click gestures (never re-attached on rebuild)
        self.root_manager = RootManager(
            self.canvas,
            on_resize_commit=self._on_root_resize_commit,
        )
        self._attach_click_gesture(
            self.canvas,
            Gdk.BUTTON_PRIMARY,
            self._on_canvas_primary_click,
            Gtk.PropagationPhase.BUBBLE,
        )
        self._attach_click_gesture(
            self.canvas,
            Gdk.BUTTON_SECONDARY,
            self._on_canvas_secondary_click,
            Gtk.PropagationPhase.BUBBLE,
        )

    @property
    def document(self) -> Document | None:
        """Return the currently mounted :class:`~gtkdm.editor.model.Document`, or ``None``."""
        return self._document

    @property
    def projection(self) -> CanvasProjection | None:
        """Return the active :class:`~gtkdm.editor.projection.CanvasProjection`, or ``None``."""
        return self._projection

    @property
    def root(self) -> Gtk.Widget | None:
        """Return the projected root widget mounted on :attr:`canvas`, or ``None``."""
        return self._root

    @property
    def selected_widget(self) -> Gtk.Widget | None:
        """Return the currently selected projected widget, or ``None``."""
        return self._selected_widget

    @property
    def selected_uuid(self) -> str | None:
        """Return the internal UUID of the currently selected widget, or ``None``."""
        if self._selected_widget is None:
            return None
        return self._selected_widget.get_buildable_id()

    @property
    def selected_item(self) -> Item | None:
        """Return the :class:`~gtkdm.editor.model.Item` for the current selection, or ``None``."""
        uid = self.selected_uuid
        if self._document is None or not uid:
            return None
        return self._document.get_item(uid)

    @property
    def active_popover(self) -> Gtk.Popover | None:
        """Return the currently active canvas or widget popover, or ``None``."""
        return self._active_popover

    def get_widget(self, item_uuid: str) -> Gtk.Widget | None:
        """Look up a projected widget in the active projection by ``item_uuid``.

        :param item_uuid: Internal ``__<hex>`` item UUID.
        :returns: Projected widget/object, or ``None`` if not projected.
        """
        if self._projection is None:
            return None
        return self._projection.get_widget(item_uuid)

    def mount(self, document: Document, select_uuid: str | None = None) -> None:
        """Mount ``document`` onto :attr:`canvas`, replacing any prior projection.

        :param document: Display document to project and render.
        :param select_uuid: Optional item UUID to select immediately after mounting.
        """
        self._document = document
        self.rebuild(select_uuid=select_uuid)

    def rebuild(self, select_uuid: str | None = None) -> None:
        """Re-project :attr:`document` onto :attr:`canvas` after a structural mutation.

        :param select_uuid: Optional item UUID to select after rebuilding.
        """
        if self._document is None:
            return

        had_selection = self._selected_widget is not None
        self._unmount_root()

        self._projection = CanvasProjection.from_document(self._document)
        self._root = self._projection.root
        self._connect_widget_gestures(self._root)
        self.canvas.put(self._root, _DEFAULT_ROOT_X, _DEFAULT_ROOT_Y)
        self._root.set_halign(Gtk.Align.CENTER)
        self._root.set_valign(Gtk.Align.CENTER)

        selected = False
        if select_uuid:
            selected = self.select_uuid(select_uuid)
        if not selected and had_selection:
            self._notify_selection_changed(None, None)

    def clear_selection(self) -> None:
        """Clear the active widget selection and notify ``on_selection_changed``."""
        if self._selected_widget is None:
            return
        self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
        self._selected_widget = None
        self._notify_selection_changed(None, None)

    def select_uuid(self, item_uuid: str | None) -> bool:
        """Select the projected widget corresponding to ``item_uuid``.

        :param item_uuid: Internal ``__<hex>`` item UUID, or ``None`` to clear selection.
        :returns: ``True`` if a projected widget was selected, ``False`` otherwise.
        """
        if not item_uuid:
            self.clear_selection()
            return False
        widget = self.get_widget(item_uuid)
        if not isinstance(widget, Gtk.Widget):
            return False
        self.select_widget(widget)
        return self._selected_widget is widget

    def select_widget(self, target: Gtk.Widget | None) -> None:
        """Highlight ``target`` (or its nearest document-item ancestor) and notify listeners.

        Selecting ``None`` or the canvas surface clears the current selection.

        :param target: Projected widget or canvas surface to select.
        """
        if target is None or target is self.canvas or target.has_css_class(DESIGN_CANVAS_CSS_CLASS):
            self.clear_selection()
            return

        resolved_widget, resolved_item = self._resolve_selectable_widget(target)
        if resolved_widget is None or resolved_item is None:
            self.clear_selection()
            return

        if resolved_widget is self._selected_widget:
            return

        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)

        self._selected_widget = resolved_widget
        self._selected_widget.add_css_class(SELECTED_CSS_CLASS)
        self._notify_selection_changed(resolved_item, resolved_widget)

    def move_selected_layout_child(
        self,
        x: float,
        y: float,
        snap: int | None = None,
    ) -> bool:
        """Move the selected widget inside its free-positioned parent via ``MoveLayoutChildCommand``.

        :param x: Raw target horizontal coordinate.
        :param y: Raw target vertical coordinate.
        :param snap: Optional grid spacing override (defaults to :attr:`snap`).
        :returns: ``True`` if a move command was pushed, ``False`` if ineligible or no-op.
        """
        if self._document is None or self._selected_widget is None:
            return False
        uid = self._selected_widget.get_buildable_id()
        item = self._document.get_item(uid) if uid else None
        if item is None or item.parent is None or not is_free_positioned(item.parent.object_class):
            return False

        effective_snap = self.snap if snap is None else snap
        snapped_x = snap_coord(x, effective_snap)
        snapped_y = snap_coord(y, effective_snap)
        if item.layout.get('transform') == f'translate({snapped_x}, {snapped_y})':
            return False

        self._document.commands.push(
            MoveLayoutChildCommand(self._document, uid, x, y, snap=effective_snap)
        )
        self.rebuild(select_uuid=uid)
        self._notify_document_mutated()
        return True

    def resize_root(
        self,
        width: float,
        height: float,
        *,
        snap: int | None = None,
    ) -> bool:
        """Commit an undoable :class:`ResizeRootCommand` on :attr:`document`.

        Skips no-op resizes whose snapped dimensions match the current root properties.

        :param width: Raw target width in pixels.
        :param height: Raw target height in pixels.
        :param snap: Optional grid spacing override (defaults to :attr:`snap`).
        :returns: ``True`` if a resize command was pushed, ``False`` if no-op or unmounted.
        """
        if self._document is None:
            return False

        effective_snap = self.snap if snap is None else snap
        snapped_w = snap_coord(width, effective_snap)
        snapped_h = snap_coord(height, effective_snap)
        if snapped_w <= 0 or snapped_h <= 0:
            return False

        root_props = self._document.root.properties
        if (
            root_props.get('default-width') == str(snapped_w)
            and root_props.get('default-height') == str(snapped_h)
        ):
            return False

        prev_uuid = self.selected_uuid
        self._document.commands.push(
            ResizeRootCommand(self._document, width, height, snap=effective_snap)
        )
        self.rebuild(select_uuid=prev_uuid)
        self._notify_document_mutated()
        return True

    def open_widget_selector(self, x: float, y: float) -> gallery.WidgetSelector:
        """Open a wired :class:`WidgetSelector` popover on :attr:`canvas` at ``(x, y)``.

        :param x: Canvas-relative horizontal coordinate.
        :param y: Canvas-relative vertical coordinate.
        :returns: The opened :class:`WidgetSelector` popover.
        """
        self._dismiss_active_popover()
        selector = gallery.WidgetSelector(
            xpos=x,
            ypos=y,
            on_widget_selected=self._on_selector_widget_chosen,
        )
        self._present_popover(selector, self.canvas, x, y)
        return selector

    def open_widget_context_menu(self, target: Gtk.Widget, x: float, y: float) -> Gtk.PopoverMenu:
        """Select ``target`` and open the widget context menu at ``(x, y)``.

        :param target: Projected widget that received the secondary click.
        :param x: Widget-relative horizontal coordinate.
        :param y: Widget-relative vertical coordinate.
        :returns: The opened ``Gtk.PopoverMenu``.
        """
        self.select_widget(target)
        self._dismiss_active_popover()
        popover = Gtk.PopoverMenu.new_from_model(self.context_menu)
        popover.add_css_class('popup-menu')
        self._present_popover(popover, target, x, y)
        return popover

    # --- Internal Helpers ---

    def _unmount_root(self) -> None:
        """Remove the currently projected root widget and dismiss any open popover."""
        self._dismiss_active_popover()
        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
            self._selected_widget = None
        if self._root is not None:
            self.canvas.remove(self._root)
            self._root = None
        self._projection = None

    def _resolve_selectable_widget(self, target: Gtk.Widget) -> tuple[Gtk.Widget | None, Item | None]:
        """Walk up from ``target`` to the nearest projected widget backed by a document :class:`Item`."""
        if self._document is None:
            return (None, None)
        cur: Gtk.Widget | None = target
        while cur is not None:
            if cur is self.canvas or cur.has_css_class(DESIGN_CANVAS_CSS_CLASS):
                return (None, None)
            uid = cur.get_buildable_id() if hasattr(cur, 'get_buildable_id') else None
            if uid:
                item = self._document.get_item(uid)
                if item is not None:
                    return (cur, item)
            cur = cur.get_parent()
        return (None, None)

    def _present_popover(self, popover: Gtk.Popover, parent: Gtk.Widget, x: float, y: float) -> None:
        """Attach, position, track, and show ``popover`` on ``parent`` with cleanup on close."""
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(round(x)), int(round(y)), 10, 10
        popover.set_parent(parent)
        popover.set_pointing_to(rect)
        popover.connect('closed', self._on_popover_closed)
        self._active_popover = popover
        popover.popup()

    def _dismiss_active_popover(self) -> None:
        """Pop down and unparent any tracked popover."""
        popover = self._active_popover
        self._active_popover = None
        if popover is not None:
            popover.popdown()
            if popover.get_parent() is not None:
                popover.unparent()

    def _on_popover_closed(self, popover: Gtk.Popover) -> None:
        """Unparent a closed popover so it does not leak as a stray child."""
        if self._active_popover is popover:
            self._active_popover = None
        if popover.get_parent() is not None:
            popover.unparent()

    def _notify_selection_changed(self, item: Item | None, widget: Gtk.Widget | None) -> None:
        """Forward selection updates to ``on_selection_changed`` if registered."""
        if self._on_selection_changed is not None:
            self._on_selection_changed(item, widget)

    def _notify_document_mutated(self) -> None:
        """Forward committed canvas mutations to ``on_document_mutated`` if registered."""
        if self._on_document_mutated is not None:
            self._on_document_mutated()

    @staticmethod
    def _attach_click_gesture(
        widget: Gtk.Widget,
        button: int,
        handler: Callable[..., Any],
        propagation: Gtk.PropagationPhase,
    ) -> Gtk.GestureClick:
        """Attach a ``Gtk.GestureClick`` controller for ``button`` onto ``widget``."""
        controller = Gtk.GestureClick()
        controller.set_propagation_phase(propagation)
        controller.set_button(button)
        widget.add_controller(controller)
        controller.connect('pressed', handler)
        return controller

    def _connect_widget_gestures(self, widget: Gtk.Widget) -> None:
        """Attach selection, context-menu, and free-positioned drag gestures recursively."""
        self._attach_click_gesture(
            widget,
            Gdk.BUTTON_SECONDARY,
            self._on_widget_secondary_click,
            Gtk.PropagationPhase.BUBBLE,
        )
        self._attach_click_gesture(
            widget,
            Gdk.BUTTON_PRIMARY,
            self._on_widget_primary_click,
            Gtk.PropagationPhase.BUBBLE,
        )

        uid = widget.get_buildable_id() if hasattr(widget, 'get_buildable_id') else None
        item = self._document.get_item(uid) if (self._document and uid) else None
        if item is not None and item.parent is not None and is_free_positioned(item.parent.object_class):
            drag = Gtk.GestureDrag()
            drag.set_button(Gdk.BUTTON_PRIMARY)
            state = {'start_x': 0.0, 'start_y': 0.0}

            def _on_drag_begin(_g: Gtk.GestureDrag, _x: float, _y: float) -> None:
                state['start_x'], state['start_y'] = Document.parse_translate(
                    item.layout.get('transform')
                )

            def _on_drag_end(_g: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
                if abs(offset_x) >= _DRAG_MOVE_THRESHOLD or abs(offset_y) >= _DRAG_MOVE_THRESHOLD:
                    self.select_widget(widget)
                    self.move_selected_layout_child(
                        state['start_x'] + offset_x,
                        state['start_y'] + offset_y,
                    )

            drag.connect('drag-begin', _on_drag_begin)
            drag.connect('drag-end', _on_drag_end)
            widget.add_controller(drag)

        for child in widget.observe_children():
            self._connect_widget_gestures(child)

    def _on_canvas_primary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        _x: float,
        _y: float,
    ) -> None:
        """Deselect the active widget when clicking empty canvas space."""
        self.clear_selection()
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_canvas_secondary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Open the wired :class:`WidgetSelector` on canvas secondary-click."""
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.open_widget_selector(x, y)

    def _on_widget_primary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        _x: float,
        _y: float,
    ) -> None:
        """Select the clicked widget (or its parent on Ctrl+click when already selected)."""
        event = gesture.get_current_event()
        target = gesture.get_widget()
        ctrl = bool(event and (event.get_modifier_state() & Gdk.ModifierType.CONTROL_MASK))
        if ctrl and target is self._selected_widget:
            self.select_widget(target.get_parent())
        else:
            self.select_widget(target)
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_widget_secondary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Select the clicked widget and open its context menu."""
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        target = gesture.get_widget()
        self.open_widget_context_menu(target, x, y)

    def _on_root_resize_commit(self, _root_widget: Root, width: int, height: int) -> None:
        """Commit root resize dimensions emitted by :attr:`root_manager`."""
        self.resize_root(width, height)

    def _on_selector_widget_chosen(
        self,
        spec: gallery.WidgetSpec,
        canvas_x: float,
        canvas_y: float,
    ) -> None:
        """Forward a :class:`WidgetSelector` choice to ``on_add_widget_requested``."""
        if self._on_add_widget_requested is None:
            return

        parent_uuid: str | None = None
        layout: dict[str, str] | None = None
        if self._document is not None:
            target = self._document.resolve_target_container(self.selected_uuid)
            if target is not None:
                parent_uuid = target.uuid
                if is_free_positioned(target.object_class):
                    rel_x, rel_y = canvas_x, canvas_y
                    target_widget = self.get_widget(target.uuid)
                    if isinstance(target_widget, Gtk.Widget):
                        pt = Graphene.Point()
                        pt.init(canvas_x, canvas_y)
                        ok, out_pt = self.canvas.compute_point(target_widget, pt)
                        if ok:
                            rel_x, rel_y = out_pt.x, out_pt.y
                    sx = snap_coord(rel_x, self.snap)
                    sy = snap_coord(rel_y, self.snap)
                    layout = {'transform': f'translate({sx}, {sy})'}

        self._on_add_widget_requested(
            spec.gtype_name,
            parent_uuid=parent_uuid,
            layout=layout,
        )
