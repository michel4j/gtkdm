"""Deep design-canvas controller owning projection, root resize, selection, drag, and menus."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Graphene', '1.0')
gi.require_version('Gsk', '4.0')

from gi.repository import Gdk, Gio, GLib, GObject, Graphene, Gsk, Gtk  # noqa: E402

from gtkdm.editor.model import (  # noqa: E402
    DESIGN_CANVAS_CSS_CLASS,
    DRAGGING_CSS_CLASS,
    Document,
    Item,
    REF_HOVER_CSS_CLASS,
    SELECTED_CSS_CLASS,
    SlotTarget,
    is_free_positioned,
)
from gtkdm.editor.model.clipboard import TOP_LEVEL_SIBLING_CLASSES  # noqa: E402
from gtkdm.editor.model.commands import (  # noqa: E402
    MoveLayoutChildCommand,
    ResizeRootCommand,
    snap_coord,
)
from gtkdm.editor.projection import CanvasProjection  # noqa: E402
from gtkdm.editor.widgets.editors import gallery  # noqa: E402
from gtkdm.editor.widgets.placeholder import DesignPlaceholder  # noqa: E402
from gtkdm.editor.widgets.window import Root, RootManager, SiblingFrame  # noqa: E402

__all__ = ['DesignCanvas']

_DEFAULT_ROOT_X = 20
_DEFAULT_ROOT_Y = 20
_SIBLING_GAP = 24
_DRAG_MOVE_THRESHOLD = 2.0


@dataclass
class _DragState:
    """In-flight drag preview state for a free-positioned child widget."""

    widget: Gtk.Widget
    item: Item
    start_x: float
    start_y: float
    orig_transform: Gsk.Transform | None = None
    last_preview: tuple[int, int] | None = None
    preview_active: bool = False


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
        on_selection_changed: Callable[[Item | None, GObject.Object | None], None] | None = None,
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
        self._sibling_frames: dict[str, SiblingFrame] = {}
        self._sibling_positions: dict[str, tuple[float, float]] = {}
        self._active_notebook_pages: dict[str, tuple[str, int]] = {}
        self._selected_widget: Gtk.Widget | None = None
        self._selected_placeholder: DesignPlaceholder | None = None
        self._selected_non_widget_uuid: str | None = None
        self._ref_hover_widget: Gtk.Widget | None = None
        self._pending_selector_slot: SlotTarget | None = None
        self._pending_context_click: tuple[Gtk.Widget, float, float] | None = None
        self._context_click_gen: int = 0
        self._active_popover: Gtk.Popover | None = None
        self._drag_target: _DragState | None = None
        self._press_pos: tuple[float, float] | None = None
        self._dragged: bool = False
        self._cycle_leaf: Gtk.Widget | None = None
        self._cycle_index: int | None = None

        # Single-instance RootManager and canvas-level CAPTURE gestures (never re-attached on rebuild)
        self.root_manager = RootManager(
            self.canvas,
            on_resize_commit=self._on_root_resize_commit,
        )
        self._primary_click = self._attach_click_gesture(
            self.canvas,
            Gdk.BUTTON_PRIMARY,
            self._on_canvas_primary_press,
            Gtk.PropagationPhase.CAPTURE,
        )
        self._primary_click.connect('released', self._on_canvas_primary_release)
        self._secondary_click = self._attach_click_gesture(
            self.canvas,
            Gdk.BUTTON_SECONDARY,
            self._on_canvas_secondary_click,
            Gtk.PropagationPhase.CAPTURE,
        )
        self._child_drag = Gtk.GestureDrag()
        self._child_drag.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._child_drag.set_button(Gdk.BUTTON_PRIMARY)
        self._child_drag.connect('drag-begin', self._on_child_drag_begin)
        self._child_drag.connect('drag-update', self._on_child_drag_update)
        self._child_drag.connect('drag-end', self._on_child_drag_end)
        self._child_drag.connect('cancel', self._on_child_drag_cancel)
        self.canvas.add_controller(self._child_drag)
        self._child_drag.group(self._primary_click)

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
    def sibling_frames(self) -> dict[str, SiblingFrame]:
        """Return a shallow copy of currently mounted top-level :class:`SiblingFrame`s."""
        return dict(self._sibling_frames)

    def refresh_sibling_headers(self) -> None:
        """Update header labels of all mounted :class:`SiblingFrame`s from the active document."""
        if self._document is None:
            return
        for uid, frame in self._sibling_frames.items():
            item = self._document.get_item(uid)
            if item is not None:
                frame.update_header(item.id)

    def _resolve_widget_uuid(self, widget: Gtk.Widget) -> str | None:
        """Resolve ``widget`` (including :class:`SiblingFrame` and sibling descendants) to its UUID."""
        if self._projection is not None:
            return self._projection.resolve_item_uuid(widget)
        if isinstance(widget, SiblingFrame):
            return widget.item_uuid
        return widget.get_buildable_id() if hasattr(widget, 'get_buildable_id') else None

    @property
    def selected_widget(self) -> Gtk.Widget | None:
        """Return the currently selected projected widget or placeholder, or ``None``."""
        return self._selected_widget

    @property
    def selected_placeholder(self) -> DesignPlaceholder | None:
        """Return the currently selected :class:`DesignPlaceholder`, or ``None``."""
        return self._selected_placeholder

    @property
    def selected_slot_target(self) -> SlotTarget | None:
        """Return the :class:`SlotTarget` of the selected placeholder, or ``None``."""
        if self._selected_placeholder is None:
            return None
        return self._selected_placeholder.to_slot_target()

    @property
    def selected_uuid(self) -> str | None:
        """Return the internal UUID of the currently selected document item, or ``None``."""
        if self._selected_placeholder is not None:
            return None
        if self._selected_non_widget_uuid is not None:
            return self._selected_non_widget_uuid
        if self._selected_widget is None:
            return None
        return self._resolve_widget_uuid(self._selected_widget)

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

    def get_widget(self, item_uuid: str) -> GObject.Object | None:
        """Look up a projected object in the active projection by ``item_uuid``.

        :param item_uuid: Internal ``__<hex>`` item UUID.
        :returns: Projected widget/object, or ``None`` if not projected.
        """
        if self._projection is None:
            return None
        return self._projection.get_widget(item_uuid)

    def get_active_page_uuid(self, notebook_uuid: str) -> str | None:
        """Return the currently active ``GtkNotebookPage`` UUID for ``notebook_uuid``, if known.

        :param notebook_uuid: ``GtkNotebook`` item UUID.
        :returns: Active ``GtkNotebookPage`` item UUID, or ``None`` if unavailable.
        """
        if self._document is None:
            return None
        nb_item = self._document.get_item(notebook_uuid)
        if nb_item is None or nb_item.object_class != 'GtkNotebook':
            return None
        pages = [c for c in nb_item.children if c.object_class == 'GtkNotebookPage']
        if not pages:
            return None
        live = self.get_widget(notebook_uuid)
        if isinstance(live, Gtk.Notebook):
            cur_idx = live.get_current_page()
            if 0 <= cur_idx < len(pages):
                return pages[cur_idx].uuid
        tracked = self._active_notebook_pages.get(notebook_uuid)
        if tracked is not None:
            tracked_uuid, tracked_idx = tracked
            if any(p.uuid == tracked_uuid for p in pages):
                return tracked_uuid
            return pages[max(0, min(tracked_idx, len(pages) - 1))].uuid
        return pages[0].uuid

    def set_active_page_uuid(self, notebook_uuid: str, page_uuid: str | None) -> None:
        """Record and apply ``page_uuid`` as the active page for ``notebook_uuid``.

        :param notebook_uuid: ``GtkNotebook`` item UUID.
        :param page_uuid: ``GtkNotebookPage`` item UUID to activate, or ``None`` to clear.
        """
        if page_uuid is None:
            self._active_notebook_pages.pop(notebook_uuid, None)
            return
        if self._document is None:
            self._active_notebook_pages[notebook_uuid] = (page_uuid, 0)
            return
        nb_item = self._document.get_item(notebook_uuid)
        if nb_item is None or nb_item.object_class != 'GtkNotebook':
            return
        pages = [c for c in nb_item.children if c.object_class == 'GtkNotebookPage']
        idx = next((i for i, p in enumerate(pages) if p.uuid == page_uuid), None)
        if idx is None:
            return
        self._active_notebook_pages[notebook_uuid] = (page_uuid, idx)
        live = self.get_widget(notebook_uuid)
        if isinstance(live, Gtk.Notebook) and idx < live.get_n_pages():
            live.set_current_page(idx)

    def _snapshot_active_notebook_pages(self) -> None:
        """Capture current active page UUID and index for every live ``Gtk.Notebook``."""
        if self._document is None or self._projection is None:
            return
        seen: set[str] = set()
        for item in list(self._document.registry.values()):
            if item.object_class != 'GtkNotebook':
                continue
            seen.add(item.uuid)
            pages = [c for c in item.children if c.object_class == 'GtkNotebookPage']
            if not pages:
                self._active_notebook_pages.pop(item.uuid, None)
                continue
            live = self._projection.get_widget(item.uuid)
            if isinstance(live, Gtk.Notebook):
                cur_idx = live.get_current_page()
                if 0 <= cur_idx < len(pages):
                    self._active_notebook_pages[item.uuid] = (pages[cur_idx].uuid, cur_idx)
        self._active_notebook_pages = {
            uid: state for uid, state in self._active_notebook_pages.items() if uid in seen
        }

    def _restore_active_notebook_pages(self) -> None:
        """Re-apply tracked active page indices onto newly projected ``Gtk.Notebook`` widgets."""
        if self._document is None or self._projection is None:
            return
        for nb_uuid, (page_uuid, saved_idx) in list(self._active_notebook_pages.items()):
            nb_item = self._document.get_item(nb_uuid)
            if nb_item is None or nb_item.object_class != 'GtkNotebook':
                self._active_notebook_pages.pop(nb_uuid, None)
                continue
            pages = [c for c in nb_item.children if c.object_class == 'GtkNotebookPage']
            if not pages:
                self._active_notebook_pages.pop(nb_uuid, None)
                continue
            target_idx = next((i for i, p in enumerate(pages) if p.uuid == page_uuid), None)
            if target_idx is None:
                target_idx = max(0, min(saved_idx, len(pages) - 1))
            self._active_notebook_pages[nb_uuid] = (pages[target_idx].uuid, target_idx)
            live = self._projection.get_widget(nb_uuid)
            if isinstance(live, Gtk.Notebook) and target_idx < live.get_n_pages():
                live.set_current_page(target_idx)

    def _reveal_item_in_notebooks(self, item_uuid: str | None) -> None:
        """Switch every enclosing ``GtkNotebook`` (outermost first) to reveal ``item_uuid``."""
        if self._document is None or not item_uuid:
            return
        item = self._document.get_item(item_uuid)
        if item is None:
            return
        pairs: list[tuple[str, str]] = []
        cur: Item | None = item
        while cur is not None:
            if (
                cur.object_class == 'GtkNotebookPage'
                and cur.parent is not None
                and cur.parent.object_class == 'GtkNotebook'
            ):
                pairs.append((cur.parent.uuid, cur.uuid))
            cur = cur.parent
        for nb_uuid, page_uuid in reversed(pairs):
            self.set_active_page_uuid(nb_uuid, page_uuid)

    def mount(self, document: Document, select_uuid: str | None = None) -> None:
        """Mount ``document`` onto :attr:`canvas`, replacing any prior projection.

        :param document: Display document to project and render.
        :param select_uuid: Optional item UUID to select immediately after mounting.
        """
        self.set_ref_hover(None)
        self._sibling_positions.clear()
        self._active_notebook_pages.clear()
        self._document = document
        self.rebuild(select_uuid=select_uuid)

    def rebuild(
        self,
        select_uuid: str | None = None,
        *,
        active_pages: dict[str, str | None] | None = None,
    ) -> None:
        """Re-project :attr:`document` onto :attr:`canvas` after a structural mutation.

        :param select_uuid: Optional item UUID to select after rebuilding.
        :param active_pages: Optional mapping of ``notebook_uuid -> page_uuid`` overrides
            to activate on the rebuilt projection.
        """
        if self._document is None:
            return

        had_selection = (
            self._selected_widget is not None or self._selected_non_widget_uuid is not None
        )
        # Build the new projection before tearing down the live canvas so a
        # ProjectionError leaves the existing widget tree and selection intact.
        new_projection = CanvasProjection.from_document(self._document)
        self._snapshot_active_notebook_pages()
        if active_pages:
            for nb_uuid, page_uuid in active_pages.items():
                if page_uuid is None:
                    self._active_notebook_pages.pop(nb_uuid, None)
                else:
                    self._active_notebook_pages[nb_uuid] = (page_uuid, 0)
        for uid, frame in self._sibling_frames.items():
            if frame.user_position is not None:
                self._sibling_positions[uid] = frame.user_position
        self._sibling_positions = {
            uid: pos
            for uid, pos in self._sibling_positions.items()
            if uid in new_projection.sibling_frames
        }
        self._unmount_root()

        self._projection = new_projection
        self._root = new_projection.root
        self._restore_active_notebook_pages()
        self.canvas.put(self._root, _DEFAULT_ROOT_X, _DEFAULT_ROOT_Y)
        self._root.set_halign(Gtk.Align.CENTER)
        self._root.set_valign(Gtk.Align.CENTER)

        _min_sz, nat_sz = self._root.get_preferred_size()
        _req_w, req_h = self._root.get_size_request()
        root_h = max(nat_sz.height, req_h, 200)
        shelf_y = float(_DEFAULT_ROOT_Y + root_h + _SIBLING_GAP)
        next_x = float(_DEFAULT_ROOT_X)
        for uid, frame in new_projection.sibling_frames.items():
            saved_pos = self._sibling_positions.get(uid)
            if saved_pos is not None:
                sx, sy = saved_pos
                frame._user_position = (sx, sy)
            else:
                sx, sy = next_x, shelf_y
                _f_min, f_nat = frame.get_preferred_size()
                f_req_w, _f_req_h = frame.get_size_request()
                next_x += max(f_nat.width, f_req_w, 160) + _SIBLING_GAP
            self.canvas.put(frame, sx, sy)
            self._sibling_frames[uid] = frame

        selected = False
        if select_uuid:
            selected = self.select_uuid(select_uuid)
        if not selected and had_selection:
            self._notify_selection_changed(None, None)

    def set_ref_hover(self, item_uuid: str | None) -> None:
        """Apply or clear transient :data:`REF_HOVER_CSS_CLASS` on ``item_uuid``'s canvas widget.

        Resolves via :meth:`CanvasProjection.get_canvas_widget`, covering both
        tree widgets and :class:`SiblingFrame` wrappers while acting as a clean
        no-op for non-widget objects or ``None``.

        :param item_uuid: Internal ``__<hex>`` item UUID to highlight, or ``None`` to clear.
        """
        target = (
            self._projection.get_canvas_widget(item_uuid)
            if (item_uuid and self._projection is not None)
            else None
        )
        if target is self._ref_hover_widget:
            return
        if self._ref_hover_widget is not None:
            self._ref_hover_widget.remove_css_class(REF_HOVER_CSS_CLASS)
            self._ref_hover_widget = None
        if target is not None:
            target.add_css_class(REF_HOVER_CSS_CLASS)
            self._ref_hover_widget = target

    def clear_selection(self) -> None:
        """Clear the active widget selection, reset click-cycling, and notify ``on_selection_changed``."""
        self.set_ref_hover(None)
        self._reset_cycle()
        self._apply_clear_selection()

    def _bring_enclosing_sibling_frame_to_front(self, widget: Gtk.Widget) -> None:
        """Raise the :class:`SiblingFrame` owning ``widget``, if any."""
        cur: Gtk.Widget | None = widget
        while cur is not None and cur is not self.canvas:
            if isinstance(cur, SiblingFrame):
                cur.bring_to_front()
                return
            cur = cur.get_parent()

    def select_uuid(self, item_uuid: str | None) -> bool:
        """Select the projected widget or non-widget ``GObject`` for ``item_uuid``.

        :param item_uuid: Internal ``__<hex>`` item UUID, or ``None`` to clear selection.
        :returns: ``True`` if a projected object was selected, ``False`` otherwise.
        """
        if not item_uuid:
            self.clear_selection()
            return False
        self._reveal_item_in_notebooks(item_uuid)
        canvas_widget = (
            self._projection.get_canvas_widget(item_uuid)
            if self._projection is not None
            else None
        )
        if canvas_widget is not None:
            self.select_widget(canvas_widget)
            if self._selected_widget is canvas_widget:
                self._bring_enclosing_sibling_frame_to_front(canvas_widget)
                return True
            return False
        obj = self.get_widget(item_uuid)
        if obj is not None and self._document is not None:
            item = self._document.get_item(item_uuid)
            if item is not None:
                self._apply_non_widget_selection(item, obj)
                return True
        return False

    def select_widget(self, target: Gtk.Widget | None) -> None:
        """Highlight ``target`` (or its nearest document-item ancestor) and notify listeners.

        Selecting ``None`` or the canvas surface clears the current selection.
        Any direct/external selection resets click-cycling state.

        :param target: Projected widget or canvas surface to select.
        """
        self._reset_cycle()
        if target is None or target is self.canvas or target.has_css_class(DESIGN_CANVAS_CSS_CLASS):
            self._apply_clear_selection()
            return

        resolved_widget, resolved_item = self._resolve_selectable_widget(target)
        if resolved_widget is None or resolved_item is None:
            self._apply_clear_selection()
            return

        self._apply_selection(resolved_widget, resolved_item)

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
        uid = self.selected_uuid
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

    def open_widget_selector(
        self,
        x: float,
        y: float,
        *,
        slot_target: SlotTarget | None = None,
    ) -> gallery.WidgetSelector:
        """Open a wired :class:`WidgetSelector` popover on :attr:`canvas` at ``(x, y)``.

        :param x: Canvas-relative horizontal coordinate.
        :param y: Canvas-relative vertical coordinate.
        :param slot_target: Optional placeholder :class:`SlotTarget` to insert into directly.
        :returns: The opened :class:`WidgetSelector` popover.
        """
        self._dismiss_active_popover()
        self._pending_selector_slot = slot_target
        selector = gallery.WidgetSelector(
            xpos=x,
            ypos=y,
            on_widget_selected=self._on_selector_widget_chosen,
        )
        self._present_popover(selector, self.canvas, x, y)
        return selector

    def pick_widget(self, x: float, y: float) -> Gtk.Widget | None:
        """Hit-test :attr:`canvas` at ``(x, y)``, including insensitive widgets.

        :param x: Canvas-relative horizontal coordinate.
        :param y: Canvas-relative vertical coordinate.
        :returns: Deepest visible widget at ``(x, y)``, or ``None``.
        """
        return self.canvas.pick(x, y, Gtk.PickFlags.INSENSITIVE)

    def open_canvas_context_menu(
        self,
        x: float,
        y: float,
        *,
        target_widget: Gtk.Widget | None = None,
    ) -> Gtk.PopoverMenu:
        """Open the context menu on :attr:`canvas` at canvas coordinates ``(x, y)``.

        Records ``(target_widget or self.canvas, x, y)`` until the popover finishes
        closing so a subsequent context-menu ``Paste`` can place free-positioned
        widgets at the right-click coordinates.

        :param x: Canvas-relative horizontal coordinate.
        :param y: Canvas-relative vertical coordinate.
        :param target_widget: Optional widget that received the secondary click.
        :returns: The opened ``Gtk.PopoverMenu``.
        """
        self._dismiss_active_popover()
        self._context_click_gen += 1
        self._pending_context_click = (
            self.canvas if target_widget is None else target_widget,
            float(x),
            float(y),
        )
        popover = Gtk.PopoverMenu.new_from_model(self.context_menu)
        popover.add_css_class('popup-menu')
        self._present_popover(popover, self.canvas, x, y)
        return popover

    def open_widget_context_menu(self, target: Gtk.Widget, x: float, y: float) -> Gtk.PopoverMenu:
        """Select ``target`` and open the widget context menu at ``(x, y)``.

        Parents the menu to :attr:`canvas` so menu items remain sensitive even when
        ``target`` itself is insensitive at edit time.

        :param target: Projected widget that received the secondary click.
        :param x: Widget-relative horizontal coordinate.
        :param y: Widget-relative vertical coordinate.
        :returns: The opened ``Gtk.PopoverMenu``.
        """
        if target is not self._selected_widget:
            self.select_widget(target)
        cx, cy = x, y
        if target is not self.canvas:
            pt = Graphene.Point()
            pt.init(x, y)
            ok, out_pt = target.compute_point(self.canvas, pt)
            if ok:
                cx, cy = out_pt.x, out_pt.y
        return self.open_canvas_context_menu(cx, cy, target_widget=target)

    def clear_context_paste_point(self) -> None:
        """Clear any pending canvas right-click paste coordinates."""
        self._pending_context_click = None
        self._context_click_gen += 1

    def consume_context_paste_point(self, target_uuid: str) -> tuple[float, float] | None:
        """Consume any pending canvas right-click coordinates relative to ``target_uuid``.

        Always clears the recorded click point so it can be used at most once.

        :param target_uuid: Destination container item UUID.
        :returns: Container-relative ``(x, y)`` tuple, or ``None`` if unavailable.
        """
        pending = self._pending_context_click
        self.clear_context_paste_point()
        if pending is None or not target_uuid:
            return None
        _clicked_widget, cx, cy = pending
        target_widget = self.get_widget(target_uuid)
        if not isinstance(target_widget, Gtk.Widget):
            return None
        pt = Graphene.Point()
        pt.init(cx, cy)
        ok, out_pt = self.canvas.compute_point(target_widget, pt)
        if not ok:
            return None
        return (float(out_pt.x), float(out_pt.y))

    # --- Internal Helpers ---

    def _unmount_root(self) -> None:
        """Remove the currently projected root widget and dismiss any open popover."""
        self.set_ref_hover(None)
        self._reset_cycle()
        if self._drag_target is not None:
            self._end_drag_preview(self._drag_target, restore=True)
            self._drag_target = None
        self._press_pos = None
        self._dragged = False
        self._dismiss_active_popover()
        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
            self._selected_widget = None
        self._selected_placeholder = None
        self._selected_non_widget_uuid = None
        for frame in self._sibling_frames.values():
            if frame.get_parent() is self.canvas:
                self.canvas.remove(frame)
        self._sibling_frames.clear()
        if self._root is not None:
            self.canvas.remove(self._root)
            self._root = None
        self._projection = None

    def _reset_cycle(self) -> None:
        """Reset successive-click ancestor cycling state."""
        self._cycle_leaf = None
        self._cycle_index = None

    def _apply_clear_selection(self) -> None:
        """Clear selection state and notify listeners without altering cycle state."""
        if (
            self._selected_widget is None
            and self._selected_placeholder is None
            and self._selected_non_widget_uuid is None
        ):
            return
        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
            self._selected_widget = None
        self._selected_placeholder = None
        self._selected_non_widget_uuid = None
        self._notify_selection_changed(None, None)

    def _apply_selection(self, widget: Gtk.Widget, item: Item) -> None:
        """Apply selection styling and notify listeners without altering cycle state."""
        if widget is self._selected_widget:
            return
        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
        self._selected_non_widget_uuid = None
        self._selected_widget = widget
        self._selected_widget.add_css_class(SELECTED_CSS_CLASS)
        if isinstance(widget, DesignPlaceholder):
            self._selected_placeholder = widget
            self._reveal_item_in_notebooks(item.uuid)
            parent_widget = self.get_widget(item.uuid)
            self._notify_selection_changed(item, parent_widget if isinstance(parent_widget, Gtk.Widget) else None)
        else:
            self._selected_placeholder = None
            self._reveal_item_in_notebooks(item.uuid)
            live_obj = self.get_widget(item.uuid)
            self._notify_selection_changed(item, live_obj if live_obj is not None else widget)

    def _apply_non_widget_selection(self, item: Item, obj: GObject.Object) -> None:
        """Track a selected non-widget sibling ``GObject`` and notify listeners."""
        self._reset_cycle()
        if self._selected_non_widget_uuid == item.uuid:
            return
        if self._selected_widget is not None:
            self._selected_widget.remove_css_class(SELECTED_CSS_CLASS)
            self._selected_widget = None
        self._selected_placeholder = None
        self._selected_non_widget_uuid = item.uuid
        self._notify_selection_changed(item, obj)

    def _collect_selectable_ancestors(self, target: Gtk.Widget) -> list[tuple[Gtk.Widget, Item]]:
        """Collect selectable placeholder and document-backed ``Gtk.Widget`` ancestors from ``target``."""
        if self._document is None:
            return []
        chain: list[tuple[Gtk.Widget, Item]] = []
        seen_uuids: set[str] = set()
        cur: Gtk.Widget | None = target
        while cur is not None:
            if cur is self.canvas or cur.has_css_class(DESIGN_CANVAS_CSS_CLASS):
                break
            if isinstance(cur, DesignPlaceholder):
                parent_item = self._document.get_item(cur.props.parent_uuid)
                if parent_item is not None:
                    chain.append((cur, parent_item))
            else:
                uid = self._resolve_widget_uuid(cur)
                if uid and uid not in seen_uuids:
                    item = self._document.get_item(uid)
                    if item is not None:
                        seen_uuids.add(uid)
                        resolved = self._sibling_frames.get(uid, cur)
                        chain.append((resolved, item))
            cur = cur.get_parent()
        return chain

    def _resolve_selectable_widget(self, target: Gtk.Widget) -> tuple[Gtk.Widget | None, Item | None]:
        """Walk up from ``target`` to the nearest projected widget backed by a document :class:`Item`."""
        chain = self._collect_selectable_ancestors(target)
        return chain[0] if chain else (None, None)

    def _present_popover(self, popover: Gtk.Popover, parent: Gtk.Widget, x: float, y: float) -> None:
        """Attach, position, track, and show ``popover`` on ``parent`` with cleanup on close."""
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(round(x)), int(round(y)), 10, 10
        popover.set_parent(parent)
        popover.set_pointing_to(rect)
        popover.connect('closed', self._on_popover_closed)
        self._active_popover = popover
        popover.popup()

    def _clear_context_click_if_stale(self, gen: int) -> bool:
        """Clear pending context-menu click coords when no newer menu replaced them."""
        if self._context_click_gen == gen:
            self._pending_context_click = None
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _unparent_closed_popover(popover: Gtk.Popover) -> bool:
        """Unparent a closed ``Gtk.PopoverMenu`` after its action finishes dispatching."""
        if popover.get_parent() is not None:
            popover.unparent()
        return GLib.SOURCE_REMOVE

    def _dismiss_active_popover(self) -> None:
        """Pop down and unparent any tracked popover and clear pending context coords."""
        popover = self._active_popover
        self._active_popover = None
        self._pending_selector_slot = None
        self._pending_context_click = None
        self._context_click_gen += 1
        if popover is not None:
            popover.popdown()
            if popover.get_parent() is not None:
                popover.unparent()

    def _on_popover_closed(self, popover: Gtk.Popover) -> None:
        """Clean up a closed popover, deferring ``Gtk.PopoverMenu`` teardown until after action dispatch."""
        is_menu = isinstance(popover, Gtk.PopoverMenu)
        if self._active_popover is popover:
            self._active_popover = None
            self._pending_selector_slot = None
            if is_menu:
                # In GTK 4, GtkModelButton emits Popover::closed before dispatching
                # GAction activation; defer clearing/unparenting past the current frame
                # so action handlers still see the parent chain and pending click coords.
                gen = self._context_click_gen
                GLib.idle_add(self._clear_context_click_if_stale, gen, priority=GLib.PRIORITY_HIGH)
            else:
                self._pending_context_click = None
                self._context_click_gen += 1
        if popover.get_parent() is not None:
            if is_menu:
                GLib.idle_add(self._unparent_closed_popover, popover, priority=GLib.PRIORITY_HIGH)
            else:
                popover.unparent()

    def _notify_selection_changed(self, item: Item | None, widget: GObject.Object | None) -> None:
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

    def _is_root_resize_hit(self, x: float, y: float) -> bool:
        """Return ``True`` if ``(x, y)`` lies on a :attr:`root_manager` resize edge."""
        for child in self.root_manager.get_children_top_to_bottom():
            if self.root_manager.check_edge_hit(x, y, child) != RootManager.ResizeMode.NONE:
                return True
        return False

    def _find_header_owner(self, widget: Gtk.Widget) -> Gtk.Widget | None:
        """Return the ``Root`` or :class:`SiblingFrame` owning the header under ``widget``, if any."""
        cur: Gtk.Widget | None = widget
        while cur is not None and cur is not self.canvas:
            if cur.has_css_class('root-window-header'):
                return self._root
            if cur.has_css_class('sibling-frame-header'):
                parent = cur.get_parent()
                while parent is not None and parent is not self.canvas:
                    if isinstance(parent, SiblingFrame):
                        return parent
                    parent = parent.get_parent()
                return None
            if cur is self._root or isinstance(cur, SiblingFrame):
                return None
            cur = cur.get_parent()
        return None

    @staticmethod
    def _is_in_popover(widget: Gtk.Widget) -> bool:
        """Return ``True`` if ``widget`` is a ``Gtk.Popover`` or a descendant of one."""
        cur: Gtk.Widget | None = widget
        while cur is not None:
            if isinstance(cur, Gtk.Popover):
                return True
            cur = cur.get_parent()
        return False

    @staticmethod
    def _is_descendant_of(widget: Gtk.Widget, ancestor: Gtk.Widget) -> bool:
        """Return ``True`` if ``widget`` is ``ancestor`` or a descendant of ``ancestor``."""
        cur: Gtk.Widget | None = widget
        while cur is not None:
            if cur is ancestor:
                return True
            cur = cur.get_parent()
        return False

    def _record_notebook_page_index(self, notebook: Gtk.Notebook, page_idx: int) -> None:
        """Update :attr:`_active_notebook_pages` for ``notebook`` when switching tabs."""
        nb_uuid = self._resolve_widget_uuid(notebook)
        if not nb_uuid or self._document is None:
            return
        nb_item = self._document.get_item(nb_uuid)
        if nb_item is None or nb_item.object_class != 'GtkNotebook':
            return
        pages = [c for c in nb_item.children if c.object_class == 'GtkNotebookPage']
        if 0 <= page_idx < len(pages):
            self._active_notebook_pages[nb_uuid] = (pages[page_idx].uuid, page_idx)

    def _switch_notebook_tab_if_clicked(self, picked: Gtk.Widget) -> bool:
        """Switch a ``Gtk.Notebook`` page when ``picked`` lies inside one of its tabs.

        Falls back to matching the clicked ``tab`` gizmo's sibling index when
        ``notebook.get_tab_label()`` returns ``None`` (legacy ``tab-label``-only
        ``.ui`` files where GTK creates an internal label not exposed by
        ``get_tab_label()``).
        """
        tab_gizmo: Gtk.Widget | None = None
        notebook: Gtk.Notebook | None = None
        cur: Gtk.Widget | None = picked
        while cur is not None and cur is not self.canvas:
            css_name = cur.get_css_name()
            if css_name == 'stack':
                return False
            if css_name == 'tab' and tab_gizmo is None:
                tab_gizmo = cur
            if isinstance(cur, Gtk.Notebook):
                notebook = cur
                break
            cur = cur.get_parent()

        if notebook is None or tab_gizmo is None:
            return False

        for page_idx in range(notebook.get_n_pages()):
            page = notebook.get_nth_page(page_idx)
            tab_label = notebook.get_tab_label(page)
            if tab_label is not None and self._is_descendant_of(tab_label, tab_gizmo):
                notebook.set_current_page(page_idx)
                self._record_notebook_page_index(notebook, page_idx)
                return True

        # Fallback for legacy tab-label-only / default tabs where get_tab_label() is None
        tabs_container = tab_gizmo.get_parent()
        if tabs_container is not None:
            tab_idx = 0
            sibling = tabs_container.get_first_child()
            while sibling is not None:
                if sibling.get_css_name() == 'tab':
                    if sibling is tab_gizmo:
                        if tab_idx < notebook.get_n_pages():
                            notebook.set_current_page(tab_idx)
                            self._record_notebook_page_index(notebook, tab_idx)
                            return True
                        break
                    tab_idx += 1
                sibling = sibling.get_next_sibling()
        return False

    def _cycle_selection_at(self, x: float, y: float, *, reverse: bool = False) -> None:
        """Advance (or reverse) successive-click ancestor selection at canvas coordinates ``(x, y)``."""
        picked = self.pick_widget(x, y)
        if picked is not None and self._is_in_popover(picked):
            return

        if picked is None or picked is self.canvas or picked.has_css_class(DESIGN_CANVAS_CSS_CLASS):
            self.clear_selection()
            return

        self._switch_notebook_tab_if_clicked(picked)

        chain = self._collect_selectable_ancestors(picked)
        if not chain:
            self.clear_selection()
            return

        leaf_widget = chain[0][0]
        cycle_len = len(chain) + 1  # [leaf, ..., root, None]

        if self._cycle_leaf is not leaf_widget or self._cycle_index is None:
            next_idx = 0
        else:
            step = -1 if reverse else 1
            next_idx = (self._cycle_index + step) % cycle_len

        self._cycle_leaf = leaf_widget
        self._cycle_index = next_idx

        if next_idx < len(chain):
            widget, item = chain[next_idx]
            self._apply_selection(widget, item)
        else:
            self._apply_clear_selection()

    def _on_canvas_primary_press(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Claim non-header/non-resize clicks in CAPTURE phase so live widgets do not activate."""
        self._dragged = False
        if self._is_root_resize_hit(x, y):
            self._press_pos = None
            return

        picked = self.pick_widget(x, y)
        if picked is not None and self._is_in_popover(picked):
            self._press_pos = None
            return

        if picked is not None:
            header_owner = self._find_header_owner(picked)
            if header_owner is not None:
                self._press_pos = None
                self.select_widget(header_owner)
                return

        self._press_pos = (x, y)
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _on_canvas_primary_release(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Advance click-cycling selection on mouse release when the press was not a drag."""
        press_pos = self._press_pos
        self._press_pos = None
        if press_pos is None:
            return

        px, py = press_pos
        if (
            self._dragged
            or abs(x - px) >= _DRAG_MOVE_THRESHOLD
            or abs(y - py) >= _DRAG_MOVE_THRESHOLD
        ):
            self._dragged = False
            return

        event = gesture.get_current_event()
        reverse = bool(event and (event.get_modifier_state() & Gdk.ModifierType.SHIFT_MASK))
        self._cycle_selection_at(x, y, reverse=reverse)

    def _on_canvas_secondary_click(
        self,
        gesture: Gtk.GestureClick,
        _count: int,
        x: float,
        y: float,
    ) -> None:
        """Select target (widget, placeholder, or empty canvas) and open ``context_menu``."""
        picked = self.pick_widget(x, y)
        if picked is not None and self._is_in_popover(picked):
            return

        if picked is None or picked is self.canvas or picked.has_css_class(DESIGN_CANVAS_CSS_CLASS):
            self.clear_selection()
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.open_canvas_context_menu(x, y)
            return

        chain = self._collect_selectable_ancestors(picked)
        if not chain:
            self.clear_selection()
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.open_canvas_context_menu(x, y)
            return

        chain_widgets = [w for w, _item in chain]
        if self._selected_widget is not None and self._selected_widget in chain_widgets:
            idx = chain_widgets.index(self._selected_widget)
            target_widget, target_item = chain[idx]
        else:
            target_widget, target_item = chain[0]

        if isinstance(target_widget, DesignPlaceholder):
            self._apply_selection(target_widget, target_item)
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)
            self.open_canvas_context_menu(x, y)
            return

        wx, wy = 0.0, 0.0
        pt = Graphene.Point()
        pt.init(x, y)
        ok, out_pt = self.canvas.compute_point(target_widget, pt)
        if ok:
            wx, wy = out_pt.x, out_pt.y

        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self.open_widget_context_menu(target_widget, wx, wy)

    def _on_child_drag_begin(
        self,
        _gesture: Gtk.GestureDrag,
        start_x: float,
        start_y: float,
    ) -> None:
        """Capture the selected (or deepest) free-positioned ancestor under ``(start_x, start_y)``."""
        self._drag_target = None
        self._dragged = False
        if self._document is None or self._is_root_resize_hit(start_x, start_y):
            return

        picked = self.pick_widget(start_x, start_y)
        if picked is None or self._is_in_popover(picked) or self._find_header_owner(picked) is not None:
            return

        chain = self._collect_selectable_ancestors(picked)
        free_ancestors = [
            (widget, item)
            for widget, item in chain
            if not isinstance(widget, DesignPlaceholder)
            and item.parent is not None
            and is_free_positioned(item.parent.object_class)
        ]
        if not free_ancestors:
            return

        chosen: tuple[Gtk.Widget, Item] = free_ancestors[0]
        if self._selected_widget is not None:
            for widget, item in free_ancestors:
                if widget is self._selected_widget:
                    chosen = (widget, item)
                    break

        chosen_widget, chosen_item = chosen
        tx, ty = Document.parse_translate(chosen_item.layout.get('transform'))
        parent = chosen_widget.get_parent()
        orig_transform = (
            parent.get_child_transform(chosen_widget)
            if isinstance(parent, Gtk.Fixed)
            else None
        )
        self._drag_target = _DragState(
            widget=chosen_widget,
            item=chosen_item,
            start_x=tx,
            start_y=ty,
            orig_transform=orig_transform,
        )

    def _on_child_drag_update(
        self,
        _gesture: Gtk.GestureDrag,
        offset_x: float,
        offset_y: float,
    ) -> None:
        """Update live snapped position and outline feedback during a child drag."""
        if not self._dragged:
            if abs(offset_x) < _DRAG_MOVE_THRESHOLD and abs(offset_y) < _DRAG_MOVE_THRESHOLD:
                return
            self._dragged = True

        drag_state = self._drag_target
        if drag_state is None:
            return

        if not drag_state.preview_active:
            drag_state.widget.add_css_class(DRAGGING_CSS_CLASS)
            drag_state.preview_active = True

        preview_x = snap_coord(drag_state.start_x + offset_x, self.snap)
        preview_y = snap_coord(drag_state.start_y + offset_y, self.snap)
        if drag_state.last_preview != (preview_x, preview_y):
            parent = drag_state.widget.get_parent()
            if isinstance(parent, Gtk.Fixed):
                parent.move(drag_state.widget, preview_x, preview_y)
            drag_state.last_preview = (preview_x, preview_y)

    def _on_child_drag_end(
        self,
        _gesture: Gtk.GestureDrag,
        offset_x: float,
        offset_y: float,
    ) -> None:
        """Commit ``MoveLayoutChildCommand`` when a captured child drag exceeds threshold."""
        drag_state = self._drag_target
        self._drag_target = None
        moved_past_threshold = (
            self._dragged
            or abs(offset_x) >= _DRAG_MOVE_THRESHOLD
            or abs(offset_y) >= _DRAG_MOVE_THRESHOLD
        )
        if not moved_past_threshold:
            if drag_state is not None:
                self._end_drag_preview(drag_state, restore=True)
            return

        self._dragged = True
        if drag_state is not None:
            self._end_drag_preview(drag_state, restore=False)
            self.select_widget(drag_state.widget)
            committed = self.move_selected_layout_child(
                drag_state.start_x + offset_x,
                drag_state.start_y + offset_y,
            )
            if not committed:
                self._restore_drag_transform(drag_state)

    def _on_child_drag_cancel(
        self,
        _gesture: Gtk.GestureDrag,
        _sequence: Gdk.EventSequence | None,
    ) -> None:
        """Revert any active drag preview if the gesture is cancelled."""
        drag_state = self._drag_target
        self._drag_target = None
        self._dragged = False
        if drag_state is not None:
            self._end_drag_preview(drag_state, restore=True)

    @staticmethod
    def _restore_drag_transform(drag_state: _DragState) -> None:
        """Restore the pre-drag ``Gtk.Fixed`` child transform after a cancelled or no-op drag."""
        parent = drag_state.widget.get_parent()
        if isinstance(parent, Gtk.Fixed):
            parent.set_child_transform(drag_state.widget, drag_state.orig_transform)

    def _end_drag_preview(self, drag_state: _DragState, *, restore: bool) -> None:
        """Remove drag-preview styling and optionally restore the widget's original transform."""
        if drag_state.preview_active:
            drag_state.widget.remove_css_class(DRAGGING_CSS_CLASS)
            drag_state.preview_active = False
        if restore and drag_state.last_preview is not None:
            self._restore_drag_transform(drag_state)
            drag_state.last_preview = None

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

        slot_target = self._pending_selector_slot or self.selected_slot_target
        self._pending_selector_slot = None

        if spec.gtype_name in TOP_LEVEL_SIBLING_CLASSES:
            created = self._on_add_widget_requested(spec.gtype_name, parent_uuid=None, layout=None)
            if created is not None:
                drop_x = float(snap_coord(canvas_x, self.snap))
                drop_y = float(snap_coord(canvas_y, self.snap))
                frame = self._sibling_frames.get(created.uuid)
                if frame is not None:
                    self._sibling_positions[created.uuid] = (drop_x, drop_y)
                    frame._user_position = (drop_x, drop_y)
                    self.canvas.move(frame, drop_x, drop_y)
            return

        parent_uuid: str | None = None
        layout: dict[str, str] | None = None
        child_name: str | None = None
        is_property_child: bool = False

        if slot_target is not None:
            parent_uuid = slot_target.parent_uuid
            child_name = slot_target.child_name
            is_property_child = slot_target.is_property_child
            if slot_target.grid_column is not None and slot_target.grid_row is not None:
                layout = {
                    'column': str(slot_target.grid_column),
                    'row': str(slot_target.grid_row),
                }
        elif self._document is not None:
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
                elif target.object_class == 'GtkGrid':
                    col, row = self._document.next_unoccupied_grid_cell(target.uuid)
                    layout = {'column': str(col), 'row': str(row)}

        kwargs: dict[str, Any] = {
            'parent_uuid': parent_uuid,
            'layout': layout,
        }
        if child_name is not None or is_property_child:
            kwargs['child_name'] = child_name
            kwargs['is_property_child'] = is_property_child
        self._on_add_widget_requested(spec.gtype_name, **kwargs)
