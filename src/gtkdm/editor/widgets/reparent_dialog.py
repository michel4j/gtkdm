"""Centered modal ``Adw.Dialog`` searchable destination picker for **Reparent to…**."""

from __future__ import annotations

from collections.abc import Callable, Sequence

import gi

gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gtk', '4.0')
from gi.repository import Adw, Gdk, Gtk  # noqa: E402

from gtkdm.editor.model.structure import ReparentPlan  # noqa: E402

__all__ = ['ReparentDialog']


class _DestinationRow(Gtk.ListBoxRow):
    """List row binding one :class:`ReparentPlan` destination entry."""

    def __init__(self, plan: ReparentPlan) -> None:
        super().__init__()
        self.plan = plan
        label = Gtk.Label(
            label=plan.label,
            xalign=0.0,
            margin_start=8 + plan.depth * 14,
            margin_end=8,
            margin_top=6,
            margin_bottom=6,
        )
        self.set_child(label)


class ReparentDialog(Adw.Dialog):
    """Modal searchable dialog letting the user pick a destination container/slot.

    Supports live case-insensitive substring filtering via :attr:`search_entry`,
    keyboard navigation (Up/Down to move selection, Enter to confirm, Escape to
    close), and double-click/row-activation confirmation.

    :param destinations: Ordered eligible :class:`ReparentPlan` entries in tree order.
    :param on_confirm: Callback invoked with the chosen :class:`ReparentPlan`.
    :param title: Dialog header title (default ``'Reparent to…'``).
    """

    __gtype_name__ = 'GtkdmReparentDialog'

    def __init__(
        self,
        destinations: Sequence[ReparentPlan],
        *,
        on_confirm: Callable[[ReparentPlan], None],
        title: str = 'Reparent to…',
    ) -> None:
        super().__init__(
            title=title,
            content_width=420,
            content_height=460,
        )
        self._destinations: list[ReparentPlan] = list(destinations)
        self._on_confirm = on_confirm
        self._rows: list[_DestinationRow] = []

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)

        cancel_btn = Gtk.Button(label='Cancel')
        cancel_btn.connect('clicked', lambda *_args: self.close())
        header.pack_start(cancel_btn)

        self.confirm_button = Gtk.Button(label='Reparent')
        self.confirm_button.add_css_class('suggested-action')
        self.confirm_button.set_sensitive(False)
        self.confirm_button.connect('clicked', lambda *_args: self.confirm_selected())
        header.pack_end(self.confirm_button)

        toolbar.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        content.set_margin_start(12)
        content.set_margin_end(12)
        content.set_margin_top(6)
        content.set_margin_bottom(12)

        self.search_entry = Gtk.SearchEntry(placeholder_text='Filter containers…')
        self.search_entry.connect('changed', self._on_search_changed)
        self.search_entry.connect('activate', lambda *_args: self.confirm_selected())

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect('key-pressed', self._on_key_pressed)
        self.search_entry.add_controller(key_ctrl)
        content.append(self.search_entry)

        scroller = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        scroller.add_css_class('frame')
        self.list_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        self.list_box.set_activate_on_single_click(False)
        self.list_box.connect('row-selected', self._on_row_selected)
        self.list_box.connect('row-activated', lambda _lb, row: self._confirm_row(row))
        scroller.set_child(self.list_box)
        content.append(scroller)

        toolbar.set_content(content)
        self.set_child(toolbar)
        self.set_focus(self.search_entry)

        self._populate_rows()
        self.connect('map', lambda *_args: self.search_entry.grab_focus())

    def _populate_rows(self) -> None:
        """Rebuild :attr:`list_box` rows from :attr:`_destinations`."""
        self._rows.clear()
        for plan in self._destinations:
            row = _DestinationRow(plan)
            self._rows.append(row)
            self.list_box.append(row)
        self._select_first_visible()

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        """Filter rows by case-insensitive substring match against :attr:`search_entry`."""
        needle = self.search_entry.get_text().strip().lower()
        for row in self._rows:
            row.set_visible(not needle or needle in row.plan.label.lower())
        selected = self.list_box.get_selected_row()
        if selected is None or not selected.get_visible():
            self._select_first_visible()

    def _visible_rows(self) -> list[_DestinationRow]:
        """Return currently visible :class:`_DestinationRow` instances in order."""
        return [row for row in self._rows if row.get_visible()]

    def get_visible_plans(self) -> list[ReparentPlan]:
        """Return the :class:`ReparentPlan` entries currently visible after filtering.

        :returns: Filtered ordered list of destination plans.
        """
        return [row.plan for row in self._visible_rows()]

    def _select_first_visible(self) -> None:
        """Select the first visible destination row, or clear selection if none."""
        visible = self._visible_rows()
        if visible:
            self.list_box.select_row(visible[0])
            self.confirm_button.set_sensitive(True)
        else:
            self.list_box.unselect_all()
            self.confirm_button.set_sensitive(False)

    def _move_selection(self, delta: int) -> None:
        """Move selection among visible rows by ``delta``."""
        visible = self._visible_rows()
        if not visible:
            return
        cur = self.list_box.get_selected_row()
        if cur in visible:
            idx = visible.index(cur)
            next_idx = max(0, min(len(visible) - 1, idx + delta))
        else:
            next_idx = 0
        self.list_box.select_row(visible[next_idx])

    def _on_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        """Handle Up/Down navigation, Enter confirmation, and Escape dismissal."""
        if keyval == Gdk.KEY_Down:
            self._move_selection(1)
            return True
        if keyval == Gdk.KEY_Up:
            self._move_selection(-1)
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            self.confirm_selected()
            return True
        if keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def _on_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        """Keep the confirm button synchronized with row selection state."""
        self.confirm_button.set_sensitive(row is not None and row.get_visible())

    def _confirm_row(self, row: Gtk.ListBoxRow | None) -> bool:
        """Close the dialog and invoke :attr:`_on_confirm` for ``row``."""
        if not isinstance(row, _DestinationRow) or not row.get_visible():
            return False
        plan = row.plan
        self.close()
        self._on_confirm(plan)
        return True

    def confirm_selected(self) -> bool:
        """Confirm the currently selected visible destination row.

        :returns: ``True`` if a destination was confirmed, ``False`` otherwise.
        """
        return self._confirm_row(self.list_box.get_selected_row())
