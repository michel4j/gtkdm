from __future__ import annotations

from collections.abc import Callable
from enum import IntEnum, auto
import logging

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GObject, Adw, Gdk
from gtkdm.editor.model import DESIGN_ROOT_CSS_CLASS, ROOT_WINDOW_CSS_CLASS

log = logging.getLogger('gtkdm.editor')


class Root(Adw.Bin):
    """
    A Gtk4 Widget that mimics a top-level window's properties but exists as a child widget.
    It can be added to standard containers (Overlay, Fixed, Box).
    """
    __gtype_name__ = "Root"

    type_name = GObject.Property(type=str, default="")
    template = GObject.Property(type=bool, default=False)

    def __init__(self, **kwargs):
        self._storage = {}
        self._content_ready = False
        super().__init__(**kwargs)
        self.add_css_class(ROOT_WINDOW_CSS_CLASS)
        self.add_css_class(DESIGN_ROOT_CSS_CLASS)

        # --- UI Construction ---
        self._internal = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._internal.add_css_class('internal-container')
        self._header = Gtk.CenterBox(orientation=Gtk.Orientation.HORIZONTAL)
        self._header.add_css_class("root-window-header")

        # Title Label
        self._title_label = Gtk.Label(label='')
        self._title_label.add_css_class("root-window-title")
        self._title_label.set_hexpand(True)  # Push controls to the right
        self._title_label.set_halign(Gtk.Align.CENTER)  # Center title like a real window

        # Close Button (Mimic window controls)
        self._close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        self._close_btn.add_css_class("flat")  # Make it blend in
        self._header.set_center_widget(self._title_label)
        self._header.set_end_widget(self._close_btn)

        # Content Area
        self._content = Adw.Bin()
        self._content.add_css_class("root-window-content")
        self._content.add_css_class("gtkdm")
        self._content.set_vexpand(True)
        self._content.set_hexpand(True)

        # Add to internal
        self._internal.append(self._header)
        self._internal.append(self._content)

        # Set window contents
        self.set_child(self._internal)

        # Window Mimicry
        # Header drag controller for moving the window
        self.drag_controller_move = Gtk.GestureDrag()
        self.drag_controller_move.connect("drag-update", self.on_drag_update)
        self._header.add_controller(self.drag_controller_move)

        # Header click controller for window layer stacking
        self.click_controller = Gtk.GestureClick()
        self.click_controller.connect("pressed", self.on_header_clicked)
        self._header.add_controller(self.click_controller)

        # Detect title changes
        self.connect('realize', self.on_realize)
        self.connect('notify::deletable', self.on_notify)

        self.set_size_request(300, 200)

    def on_realize(self, widget):
        self.bind_property('title', self._title_label, 'label', GObject.BindingFlags.BIDIRECTIONAL)
        self.bind_property('decorated', self._header, 'visible', GObject.BindingFlags.DEFAULT)
        self.bind_property('deletable', self._close_btn, 'visible', GObject.BindingFlags.DEFAULT)
        return True

    def on_notify(self, widget, param):
        return True

    def set_default_size(self, width, height):
        self.props.default_width = width
        self.props.default_height = height

    def set_decorated(self, decorated):
        self.props.decorated = decorated

    # --- Mimic Gtk.Window Child Management ---
    def set_child(self, child: Gtk.Widget = None) -> None:
        """
        Replaces the current child with the new widget.
        """
        if not self._content_ready:
            super().set_child(child)
            self._content_ready = True
        else:
            self._content.set_child(child)

    def get_child(self) -> Gtk.Widget:
        return self._content.get_child()

    # --- Interaction Logic ---
    def on_drag_update(self, _gesture, offset_x, offset_y):
        parent = self.get_parent()
        if isinstance(parent, Gtk.Fixed):
            bounds, alloc = self.compute_bounds(parent)
            if bounds:
                new_x = alloc.get_x() + offset_x
                new_y = alloc.get_y() + offset_y
                parent.move(self, new_x, new_y)

    def on_header_clicked(self, _gesture, _n_press, _x, _y):
        """
        Handles click on the header and brings the window to the front.
        """
        self.bring_to_front()

    def bring_to_front(self):
        """
        Utility function to move the window to the front of the Gtk.Fixed stack.
        """
        parent = self.get_parent()
        if isinstance(parent, Gtk.Fixed):
            last_sibling = parent.get_last_child()
            self.insert_after(parent, last_sibling)

    def get_class(self):
        if self.type_name:
            gtype = GObject.type_from_name(self.type_name)
            return gtype.pytype
        return None

    def do_add_child(self, _builder, child, _type_):
        log.debug(f'Root Adding child to window: {child.__class__} -> {_type_}')
        self.set_child(child)


class SiblingFrame(Adw.Bin):
    """Draggable design-canvas container wrapping a top-level sibling ``Gtk.Widget``.

    Hosts non-root top-level widgets such as ``DisplayMenu``, ``GtkPopover``,
    ``GtkPopoverMenu``, secondary windows, or standalone widgets on the ``Gtk.Fixed``
    design canvas without altering ``RootManager`` resize targeting.

    :param item_uuid: Internal ``__<hex>`` UUID of the wrapped top-level :class:`Item`.
    :param object_class: GType class name of the wrapped sibling object.
    :param item_id: Optional user-facing XML ``id`` displayed in the frame header.
    """

    __gtype_name__ = 'GtkdmEditorSiblingFrame'

    def __init__(
        self,
        item_uuid: str,
        object_class: str,
        item_id: str = '',
        **kwargs,
    ) -> None:
        self.item_uuid: str = item_uuid
        self.object_class: str = object_class
        self.item_id: str = item_id
        self._user_position: tuple[float, float] | None = None
        self._content_ready: bool = False
        super().__init__(**kwargs)
        self.add_css_class('sibling-frame')

        self._internal = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._internal.add_css_class('internal-container')

        self._header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._header.add_css_class('sibling-frame-header')

        self._id_label = Gtk.Label(halign=Gtk.Align.START, css_classes=['name-label'])
        self._class_label = Gtk.Label(halign=Gtk.Align.START, css_classes=['type-label'])
        self._header.append(self._id_label)
        self._header.append(self._class_label)

        self._content = Adw.Bin(hexpand=True, vexpand=True)
        self._content.add_css_class('sibling-frame-content')
        self._content.add_css_class('gtkdm')

        self._empty_hint = Gtk.Label(
            label=f'Empty {object_class}',
            css_classes=['dim-label', 'sibling-frame-empty'],
        )

        self._internal.append(self._header)
        self._internal.append(self._content)

        super().set_child(self._internal)
        self._content_ready = True
        self._content.set_child(self._empty_hint)
        self.update_header(item_id)

        self.drag_controller_move = Gtk.GestureDrag()
        self.drag_controller_move.connect('drag-update', self.on_drag_update)
        self._header.add_controller(self.drag_controller_move)

        self.click_controller = Gtk.GestureClick()
        self.click_controller.connect('pressed', self.on_header_clicked)
        self._header.add_controller(self.click_controller)

        self.set_size_request(140, -1)

    @property
    def user_position(self) -> tuple[float, float] | None:
        """Return the last user-dragged ``(x, y)`` position on the canvas, if any."""
        return self._user_position

    def update_header(self, item_id: str) -> None:
        """Refresh header labels to display ``item_id`` alongside :attr:`object_class`.

        :param item_id: Updated XML ``id`` string (empty hides the ID label).
        """
        self.item_id = item_id
        self._id_label.set_text(item_id)
        self._id_label.set_visible(bool(item_id))
        self._class_label.set_text(self.object_class)

    def set_child(self, child: Gtk.Widget | None = None) -> None:
        """Replace the content widget inside the frame, showing the empty hint for ``None``.

        :param child: Widget to display inside the frame body, or ``None``.
        """
        if not self._content_ready:
            super().set_child(child)
            self._content_ready = True
        else:
            self._content.set_child(child if child is not None else self._empty_hint)

    def get_child(self) -> Gtk.Widget | None:
        """Return the content widget inside the frame body, or ``None`` if empty."""
        current = self._content.get_child()
        return None if current is self._empty_hint else current

    def on_drag_update(self, _gesture: Gtk.GestureDrag, offset_x: float, offset_y: float) -> None:
        """Drag this sibling frame across its parent ``Gtk.Fixed`` canvas."""
        parent = self.get_parent()
        if isinstance(parent, Gtk.Fixed):
            bounds, alloc = self.compute_bounds(parent)
            if bounds:
                new_x = max(0.0, alloc.get_x() + offset_x)
                new_y = max(0.0, alloc.get_y() + offset_y)
                parent.move(self, new_x, new_y)
                self._user_position = (float(new_x), float(new_y))

    def on_header_clicked(self, _gesture: Gtk.GestureClick, _n_press: int, _x: float, _y: float) -> None:
        """Raise this sibling frame to the front when its header bar is clicked."""
        self.bring_to_front()

    def bring_to_front(self) -> None:
        """Move this sibling frame to the top of the parent ``Gtk.Fixed`` Z-order."""
        parent = self.get_parent()
        if isinstance(parent, Gtk.Fixed):
            last_sibling = parent.get_last_child()
            if last_sibling is not None and last_sibling is not self:
                self.insert_after(parent, last_sibling)


class RootManager:
    """Manages edge-resize gestures for :class:`Root` windows inside a ``Gtk.Fixed`` canvas."""

    class ResizeMode(IntEnum):
        """Active edge or corner handle during a root-window resize drag."""

        NONE = auto()
        NORTH = auto()
        NORTH_EAST = auto()
        EAST = auto()
        SOUTH_EAST = auto()
        SOUTH = auto()
        SOUTH_WEST = auto()
        WEST = auto()
        NORTH_WEST = auto()

    RESIZE_MARGIN = 10
    MIN_WIDTH = 120
    MIN_HEIGHT = 80

    def __init__(
        self,
        canvas: Gtk.Fixed,
        *,
        on_resize_commit: Callable[[Root, int, int], None] | None = None,
    ) -> None:
        """Attach single-instance resize controllers to ``canvas``.

        :param canvas: ``Gtk.Fixed`` canvas hosting projected :class:`Root` widgets.
        :param on_resize_commit: Optional callback invoked on ``drag-end`` with
            ``(root_widget, width, height)`` when dimensions changed.
        """
        self.canvas = canvas
        self._on_resize_commit = on_resize_commit
        self.motion_ctrl = Gtk.EventControllerMotion()
        self.motion_ctrl.connect("motion", self.on_motion)
        self.canvas.add_controller(self.motion_ctrl)

        # Drag Controller: Handles the actual resize operation
        self.drag_ctrl = Gtk.GestureDrag()
        self.drag_ctrl.connect("drag-begin", self.on_drag_begin)
        self.drag_ctrl.connect("drag-update", self.on_drag_update)
        self.drag_ctrl.connect("drag-end", self.on_drag_end)
        self.canvas.add_controller(self.drag_ctrl)

        # State
        self.target_window: Root | None = None  # The window currently being hovered/resized
        self.resize_mode = self.ResizeMode.NONE

        # Temporary storage for calculation
        self._initial_rect: tuple[int, int, int, int] | None = None  # (x, y, w, h)

    def get_children_top_to_bottom(self):
        """Returns list of children in reverse Z-order (Topmost first)."""
        children = []
        child = self.canvas.get_last_child()  # Last child is top-most in Gtk.Fixed
        while child:
            if child.get_visible() and isinstance(child, Root):
                children.append(child)
            child = child.get_prev_sibling()
        return children

    def check_edge_hit(self, x, y, child):
        """
        Checks if (x,y) hits the resize border of the child.
        Returns the RESIZE_MODE or self.ResizeMode.NONE.
        """

        if not child.get_property('resizable'):
            return self.ResizeMode.NONE

        alloc = child.get_allocation()
        cx, cy, width, height = alloc.x, alloc.y, alloc.width, alloc.height
        edge_size = self.RESIZE_MARGIN

        # Define the "Hit Box" (Includes area slightly outside and slightly inside)
        # We check if mouse is within (x - m) to (x + w + m)
        in_outer_x = (cx - edge_size <= x <= cx + width + edge_size)
        in_outer_y = (cy - edge_size <= y <= cy + height + edge_size)

        if not (in_outer_x and in_outer_y):
            return self.ResizeMode.NONE

        # Logic: We are in the "halo". Now determine which edge.
        # We explicitly exclude the "deep center" to allow normal clicking inside the window
        # unless we are strictly on the border.

        on_left = x < cx
        on_right = x >= cx + width
        on_top = y < cy
        on_bottom = y >= cy + height

        # Corner Priority
        if on_top and on_left:
            return self.ResizeMode.NORTH_WEST
        if on_top and on_right:
            return self.ResizeMode.NORTH_EAST
        if on_bottom and on_left:
            return self.ResizeMode.SOUTH_WEST
        if on_bottom and on_right:
            return self.ResizeMode.SOUTH_EAST

        # Edge Priority
        if on_top:
            return self.ResizeMode.NORTH
        if on_bottom:
            return self.ResizeMode.SOUTH
        if on_left:
            return self.ResizeMode.WEST
        if on_right:
            return self.ResizeMode.EAST

        return self.ResizeMode.NONE

    def set_cursor(self, mode):
        cursor_name = {
            self.ResizeMode.NORTH: "n-resize", self.ResizeMode.NORTH_EAST: "ne-resize",
            self.ResizeMode.EAST: "e-resize", self.ResizeMode.SOUTH_EAST: "se-resize",
            self.ResizeMode.SOUTH: "s-resize", self.ResizeMode.SOUTH_WEST: "sw-resize",
            self.ResizeMode.WEST: "w-resize", self.ResizeMode.NORTH_WEST: "nw-resize",
            self.ResizeMode.NONE: "default"
        }.get(mode, "default")

        cursor = Gdk.Cursor.new_from_name(cursor_name)
        self.canvas.set_cursor(cursor)

    # --- Event Handlers ---

    def on_motion(self, controller, x, y):
        # If we are currently dragging, do nothing (cursor handled by drag logic)
        if self.drag_ctrl.get_current_sequence():
            return

        # Iterate Top-to-Bottom
        found_mode = self.ResizeMode.NONE

        for child in self.get_children_top_to_bottom():
            mode = self.check_edge_hit(x, y, child)
            if mode != self.ResizeMode.NONE:
                found_mode = mode
                break  # Stop at the top-most window

        self.set_cursor(found_mode)

    def on_drag_begin(self, gesture, start_x, start_y):
        # Identify which window we are grabbing
        self.target_window = None
        self.resize_mode = self.ResizeMode.NONE

        for child in self.get_children_top_to_bottom():
            mode = self.check_edge_hit(start_x, start_y, child)
            if mode != self.ResizeMode.NONE:
                self.target_window = child
                self.resize_mode = mode

                # Store initial geometry
                alloc = child.get_allocation()
                self._initial_rect = (alloc.x, alloc.y, alloc.width, alloc.height)

                # Resizing usually raises the window
                child.bring_to_front()
                break

        if self.resize_mode == self.ResizeMode.NONE:
            gesture.set_state(Gtk.EventSequenceState.DENIED)
        else:
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def _compute_resize_geometry(self, offset_x: float, offset_y: float) -> tuple[int, int, int, int]:
        """Compute clamped ``(x, y, width, height)`` for the active drag offset."""
        assert self._initial_rect is not None
        init_x, init_y, init_width, init_height = self._initial_rect
        mode = self.resize_mode

        new_x: float = init_x
        new_y: float = init_y
        new_width: float = init_width
        new_height: float = init_height

        if mode in (self.ResizeMode.EAST, self.ResizeMode.NORTH_EAST, self.ResizeMode.SOUTH_EAST):
            new_width = init_width + offset_x
        if mode in (self.ResizeMode.SOUTH, self.ResizeMode.SOUTH_EAST, self.ResizeMode.SOUTH_WEST):
            new_height = init_height + offset_y
        if mode in (self.ResizeMode.WEST, self.ResizeMode.NORTH_WEST, self.ResizeMode.SOUTH_WEST):
            new_width = init_width - offset_x
            new_x = init_x + offset_x
        if mode in (self.ResizeMode.NORTH, self.ResizeMode.NORTH_EAST, self.ResizeMode.NORTH_WEST):
            new_height = init_height - offset_y
            new_y = init_y + offset_y

        # Enforce fixed minimum floor so users can shrink below prior default size
        min_width = self.MIN_WIDTH
        min_height = self.MIN_HEIGHT

        if new_width < min_width:
            if mode in (self.ResizeMode.WEST, self.ResizeMode.NORTH_WEST, self.ResizeMode.SOUTH_WEST):
                new_x = init_x + (init_width - min_width)
            new_width = min_width

        if new_height < min_height:
            if mode in (self.ResizeMode.NORTH, self.ResizeMode.NORTH_EAST, self.ResizeMode.NORTH_WEST):
                new_y = init_y + (init_height - min_height)
            new_height = min_height

        return (int(round(new_x)), int(round(new_y)), int(round(new_width)), int(round(new_height)))

    def on_drag_update(self, gesture, offset_x: float, offset_y: float) -> None:
        """Apply live visual size and position updates while dragging a resize edge."""
        if not self.target_window or self.resize_mode == self.ResizeMode.NONE or self._initial_rect is None:
            return

        new_x, new_y, new_width, new_height = self._compute_resize_geometry(offset_x, offset_y)
        self.target_window.set_size_request(new_width, new_height)
        self.canvas.move(self.target_window, new_x, new_y)

    def on_drag_end(self, gesture, offset_x: float, offset_y: float) -> None:
        """Finalize a resize drag and invoke ``on_resize_commit`` if dimensions changed."""
        target = self.target_window
        initial = self._initial_rect
        mode = self.resize_mode
        if target is None or initial is None or mode == self.ResizeMode.NONE:
            self.target_window = None
            self.resize_mode = self.ResizeMode.NONE
            self._initial_rect = None
            return

        _new_x, _new_y, new_width, new_height = self._compute_resize_geometry(offset_x, offset_y)
        init_width, init_height = initial[2], initial[3]

        self.target_window = None
        self.resize_mode = self.ResizeMode.NONE
        self._initial_rect = None

        if (new_width, new_height) != (init_width, init_height) and self._on_resize_commit is not None:
            self._on_resize_commit(target, new_width, new_height)
