from enum import IntEnum, auto

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, GObject, Adw, Gdk
from gtkdm.editor.model import DESIGN_ROOT_CSS_CLASS, ROOT_WIDGET_CSS_CLASS, ROOT_WINDOW_CSS_CLASS
from gtkdm.editor.utils import log


class RootWidget(Adw.Bin):
    __gtype_name__ = "RootWidget"
    type_name = GObject.Property(type=str, default="")
    template = GObject.Property(type=bool, default=False)
    properties = GObject.Property(type=object)
    default_width = GObject.Property(type=int, minimum=-1, maximum=10000, default=300, nick='Default Width')
    default_height = GObject.Property(type=int, minimum=-1, maximum=10000, default=200, nick='Default Width')

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.add_css_class(ROOT_WIDGET_CSS_CLASS)
        self.add_css_class(DESIGN_ROOT_CSS_CLASS)

    def get_class(self):
        if self.type_name:
            gtype = GObject.type_from_name(self.type_name)
            return gtype.pytype
        return None

    def do_add_child(self, _builder, child, _type_):
        log.debug(f'Adding child to window: {child.__class__} -> {_type_}')
        self.set_child(child)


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


class RootManager:

    class ResizeMode(IntEnum):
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

    def __init__(self, canvas: Gtk.Fixed):
        """
        Manages windows within a Gtk.Fixed container.
        :param canvas: Gtk Fixed Widget
        """

        self.canvas = canvas
        self.motion_ctrl = Gtk.EventControllerMotion()
        self.motion_ctrl.connect("motion", self.on_motion)
        self.canvas.add_controller(self.motion_ctrl)

        # Drag Controller: Handles the actual resize operation
        self.drag_ctrl = Gtk.GestureDrag()
        self.drag_ctrl.connect("drag-begin", self.on_drag_begin)
        self.drag_ctrl.connect("drag-update", self.on_drag_update)
        self.canvas.add_controller(self.drag_ctrl)

        # State
        self.target_window = None  # The window currently being hovered/resized
        self.resize_mode = self.ResizeMode.NONE

        # Temporary storage for calculation
        self._initial_rect = None  # (x, y, w, h)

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

    def on_drag_update(self, gesture, offset_x, offset_y):
        if not self.target_window or self.resize_mode == self.ResizeMode.NONE:
            return

        init_x, init_y, init_width, init_height = self._initial_rect
        mode = self.resize_mode

        # Calculate new geometry
        new_x, new_y, new_width, new_height = init_x, init_y, init_width, init_height

        # Update Dimensions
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

        # Enforce Minimums
        min_width = self.target_window.props.default_width
        min_height = self.target_window.props.default_height

        if min_width and new_width < min_width:
            # If we hit min width on left side, we must stop moving x
            if mode in (self.ResizeMode.WEST, self.ResizeMode.NORTH_WEST, self.ResizeMode.SOUTH_WEST):
                new_x = init_x + (init_width - min_width)
            new_width = min_width

        if min_height and new_height < min_height:
            # If we hit min height on top side, we must stop moving y
            if mode in (self.ResizeMode.NORTH, self.ResizeMode.NORTH_EAST, self.ResizeMode.NORTH_WEST):
                new_y = init_y + (init_height - min_height)
            new_height = min_height

        # Apply
        self.target_window.set_size_request(int(new_width), int(new_height))
        self.canvas.move(self.target_window, int(new_x), int(new_y))


ROOT_TYPES = (RootWidget, Root, RootManager)
