import gi

gi.require_version('Gtk', '4.0')
from gi.repository import Gtk

from gtkdm.editor.model import DESIGN_PLACEHOLDER_CSS_CLASS


class Placeholder(Gtk.Widget):
    __gtype_name__ = 'Placeholder'

    """
    A placeholder widget that can be seamlessly replaced by another widget 
    in its parent container.
    """

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.add_css_class(DESIGN_PLACEHOLDER_CSS_CLASS)
        self.set_can_focus(False)
        self.set_focusable(False)
        self.set_halign(Gtk.Align.FILL)
        self.set_valign(Gtk.Align.FILL)
        self.set_hexpand(True)
        self.set_vexpand(True)

    def replace_with(self, new_widget):
        """
        Replaces this Placeholder with the new_widget in the parent container.

        :param new_widget: The Gtk.Widget to replace the placeholder.
        """
        parent = self.get_parent()

        if not parent:
            return

        if hasattr(parent, 'set_child'):
            parent.set_child(new_widget)
        elif isinstance(parent, Gtk.Box):
            self.set_visible(False)
            parent.insert_child_after(new_widget, self)
            parent.remove(self)
        elif isinstance(parent, Gtk.Grid):
            # Find the position in Gtk.Grid
            layout_manager = parent.get_layout_manager()
            layout_child = layout_manager.get_layout_child(self)
            self.set_visible(False)
            parent.attach(
                new_widget, layout_child.get_column(), layout_child.get_row(), layout_child.get_column_span(),
                layout_child.get_row_span()
            )
            parent.remove(self)

        # Add more container types (e.g., Gtk.Stack, Gtk.Paned) as needed.
        else:
            return

        new_widget.set_visible(True)