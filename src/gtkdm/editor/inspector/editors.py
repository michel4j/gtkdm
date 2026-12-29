"""GTK 4 and EPICS property editor widgets and unified dispatch registry."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GObject, Gtk, Pango  # noqa: E402

from gtkdm import colors as gtkdm_colors  # noqa: E402
from gtkdm.editor.inspector.core import (  # noqa: E402
    FLOAT_PARAM_TYPES,
    INT_PARAM_TYPES,
    PropertyKind,
    calc_digits,
    clamp_adjustment_bounds,
    flag_member_nick,
    format_css_classes,
    get_asset_filter,
    parse_css_classes,
)
from gtkdm.editor.inspector.icons import IconSelector  # noqa: E402
from gtkdm.loader import default_search_paths, parse_macro_spec  # noqa: E402

__all__ = [
    'AssetPathEntry',
    'CODE_ENTRY_CSS_CLASS',
    'ColorSequenceEntry',
    'ComboFactory',
    'ComboItem',
    'EDITOR_REGISTRY',
    'EditorCallbacks',
    'IconEntry',
    'ListEntry',
    'MacroEntry',
    'PVEntry',
    'WidgetRefEntry',
    'create_editor',
    'find_display_search_dirs',
]

CODE_ENTRY_CSS_CLASS: str = 'code-entry'

CleanupFn = Callable[[], None]
EditorFactory = Callable[[Any, 'EditorCallbacks'], tuple[Gtk.Widget, CleanupFn]]


@dataclass(frozen=True)
class EditorCallbacks:
    """Callback bundle injected into editor factories by :class:`PropertyInspector`.

    :param on_commit: Commit a finalized value; returns an error message string if
        blocked by validation, or ``None`` when accepted.
    :param on_preview: Live-preview a continuous value (e.g. ``SpinButton``) on the
        canvas and schedule a debounced commit.
    :param on_revert: Return the current authoritative model value for Escape revert.
    :param on_flush: Immediately flush any pending debounced edit.
    """

    on_commit: Callable[[Any], str | None]
    on_preview: Callable[[Any], None]
    on_revert: Callable[[], Any]
    on_flush: Callable[[], None]


def find_display_search_dirs() -> list[Path]:
    """Return existing directories from ``GTKDM_DISPLAY_PATH`` plus CWD."""
    return [Path(entry) for entry in default_search_paths() if Path(entry).is_dir()]


def _remove_controller_type(widget: Gtk.Widget, controller_class: type) -> None:
    """Remove all event controllers of ``controller_class`` from ``widget``."""
    controllers = widget.observe_controllers()
    for ctrl in list(controllers):
        if isinstance(ctrl, controller_class):
            widget.remove_controller(ctrl)


def _wire_text_commit(
    entry: Gtk.Entry,
    callbacks: EditorCallbacks,
    *,
    transform: Callable[[str], Any] | None = None,
    format_revert: Callable[[Any], str] | None = None,
    clear_error_on_change: bool = True,
) -> CleanupFn:
    """Attach Enter, focus-out, Escape-revert, and blocking-error UX to ``entry``.

    :param entry: Target ``Gtk.Entry`` widget.
    :param callbacks: Inspector commit/revert callbacks.
    :param transform: Optional converter from entry text to committed value.
    :param format_revert: Optional formatter turning ``on_revert()`` into entry text.
    :param clear_error_on_change: Clear ``.error`` CSS class on next text edit.
    :returns: Cleanup callable disconnecting all signals and controllers.
    """
    base_tooltip = entry.get_tooltip_text()
    handler_ids: list[int] = []

    def _apply_commit() -> None:
        raw = entry.get_text()
        payload = transform(raw) if transform is not None else raw
        err = callbacks.on_commit(payload)
        if err:
            entry.add_css_class('error')
            entry.set_tooltip_text(err)
        elif clear_error_on_change:
            entry.remove_css_class('error')
            entry.set_tooltip_text(base_tooltip)

    def _on_activate(_entry: Gtk.Entry) -> None:
        _apply_commit()

    def _on_focus_leave(_ctrl: Gtk.EventControllerFocus) -> None:
        _apply_commit()

    def _on_key_pressed(
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        if keyval == Gdk.KEY_Escape:
            current = callbacks.on_revert()
            text = format_revert(current) if format_revert is not None else ('' if current is None else str(current))
            entry.set_text(text)
            if clear_error_on_change:
                entry.remove_css_class('error')
                entry.set_tooltip_text(base_tooltip)
            return True
        return False

    def _on_changed(_entry: Gtk.Entry) -> None:
        if entry.has_css_class('error'):
            entry.remove_css_class('error')
            entry.set_tooltip_text(base_tooltip)

    handler_ids.append(entry.connect('activate', _on_activate))
    if clear_error_on_change:
        handler_ids.append(entry.connect('changed', _on_changed))

    focus_ctrl = Gtk.EventControllerFocus()
    focus_hid = focus_ctrl.connect('leave', _on_focus_leave)
    entry.add_controller(focus_ctrl)

    key_ctrl = Gtk.EventControllerKey()
    key_hid = key_ctrl.connect('key-pressed', _on_key_pressed)
    entry.add_controller(key_ctrl)

    def _cleanup() -> None:
        for hid in handler_ids:
            if GObject.signal_handler_is_connected(entry, hid):
                entry.disconnect(hid)
        if GObject.signal_handler_is_connected(focus_ctrl, focus_hid):
            focus_ctrl.disconnect(focus_hid)
        if GObject.signal_handler_is_connected(key_ctrl, key_hid):
            key_ctrl.disconnect(key_hid)
        entry.remove_controller(focus_ctrl)
        entry.remove_controller(key_ctrl)

    return _cleanup


class ComboItem(GObject.Object):
    """Row item for ``Gtk.DropDown`` enum editors storing canonical member and nick."""

    member = GObject.Property(type=object)
    nick = GObject.Property(type=str, default='')

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)


class ComboFactory(Gtk.SignalListItemFactory):
    """List item factory rendering :class:`ComboItem` nicks in a ``Gtk.DropDown``."""

    def __init__(self) -> None:
        super().__init__()
        self.connect('setup', self.on_setup)
        self.connect('bind', self.on_bind)

    @staticmethod
    def on_setup(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Create label child for dropdown row."""
        item.set_child(Gtk.Label(hexpand=True, halign=Gtk.Align.START))

    @staticmethod
    def on_bind(_factory: Gtk.SignalListItemFactory, item: Gtk.ListItem) -> None:
        """Bind :class:`ComboItem` nick to the dropdown row label."""
        label = item.get_child()
        obj = item.get_item()
        if label is not None and obj is not None:
            label.set_text(obj.nick)


class PVEntry(Gtk.Entry):
    """Monospace entry for EPICS PV names supporting ``{macro}`` placeholders."""

    def __init__(self, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            text=text,
            placeholder_text='{P}:PV_NAME',
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class(CODE_ENTRY_CSS_CLASS)
        self.set_tooltip_text('EPICS Process Variable name (supports {macro} placeholders)')


class MacroEntry(Gtk.Entry):
    """Monospace entry for ``key=value,...`` Macro specs with non-blocking validation."""

    def __init__(self, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            text=text,
            placeholder_text='P=SIM1,R=DEV1',
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class(CODE_ENTRY_CSS_CLASS)
        self._validate_hid = self.connect('changed', self._validate)
        self._validate()

    def _validate(self, *_args: Any) -> None:
        """Highlight malformed macro specs and update tooltip with parsed pairs."""
        raw = self.get_text().strip()
        if not raw:
            self.remove_css_class('error')
            self.set_tooltip_text('Comma-separated key=value Macro pairs')
            return
        try:
            parsed = parse_macro_spec(raw)
        except Exception:
            parsed = {}
        if not parsed:
            self.add_css_class('error')
            self.set_tooltip_text('Invalid macro syntax (expected key=value,...)')
        else:
            self.remove_css_class('error')
            summary = ', '.join(f'{k}={v}' for k, v in sorted(parsed.items()))
            self.set_tooltip_text(f'Macros: {summary}')

    def disconnect_signals(self) -> None:
        """Disconnect internal validation signal handlers."""
        if GObject.signal_handler_is_connected(self, self._validate_hid):
            self.disconnect(self._validate_hid)


class ColorSequenceEntry(Gtk.Box):
    """Editor for GtkDM :class:`ColorSequence` strings with live color swatches."""

    def __init__(self, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=4,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.entry = Gtk.Entry(text=text, hexpand=True, placeholder_text='GOR')
        self.entry.add_css_class(CODE_ENTRY_CSS_CLASS)
        self.swatches = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, valign=Gtk.Align.CENTER)
        self.append(self.entry)
        self.append(self.swatches)
        self._swatch_hid = self.entry.connect('changed', self._refresh_swatches)
        self._refresh_swatches()

    def _refresh_swatches(self, *_args: Any) -> None:
        """Rebuild color swatch chips matching each letter in the sequence."""
        while (child := self.swatches.get_first_child()) is not None:
            self.swatches.remove(child)
        for ch in self.entry.get_text():
            hex_col = gtkdm_colors.TANGO.get(ch)
            if not hex_col:
                continue
            chip = Gtk.DrawingArea()
            chip.set_content_width(12)
            chip.set_content_height(12)
            rgba = Gdk.RGBA()
            rgba.parse(hex_col)

            def _draw(_area: Any, cr: Any, w: int, h: int, col: Gdk.RGBA = rgba) -> None:
                cr.set_source_rgba(col.red, col.green, col.blue, col.alpha)
                cr.rectangle(0, 0, w, h)
                cr.fill()

            chip.set_draw_func(_draw)
            chip.set_tooltip_text(f'{ch}: {hex_col}')
            self.swatches.append(chip)

    def disconnect_signals(self) -> None:
        """Disconnect internal swatch-refresh signal handlers."""
        if GObject.signal_handler_is_connected(self.entry, self._swatch_hid):
            self.entry.disconnect(self._swatch_hid)


class AssetPathEntry(Gtk.Box):
    """Asset path editor with a ``Gtk.FileDialog`` picker searching ``GTKDM_DISPLAY_PATH``."""

    def __init__(
        self,
        prop_name: str,
        text: str = '',
        *,
        owner_class: str = '',
        on_pick: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=4,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self._prop_name = prop_name
        self._owner_class = owner_class
        self._on_pick = on_pick
        self.entry = Gtk.Entry(text=text, hexpand=True)
        self.browse_btn = Gtk.Button(icon_name='document-open-symbolic', tooltip_text='Browse asset')
        self.browse_btn.add_css_class('flat')
        self._browse_hid = self.browse_btn.connect('clicked', self._on_browse)
        self.append(self.entry)
        self.append(self.browse_btn)

    def _on_browse(self, *_args: Any) -> None:
        """Open a ``Gtk.FileDialog`` filtered for ``(owner_class, prop_name)``."""
        label, patterns = get_asset_filter(self._owner_class, self._prop_name)
        dialog = Gtk.FileDialog(title=f'Select {label}')
        flt = Gtk.FileFilter()
        flt.set_name(label)
        for pat in patterns:
            flt.add_pattern(pat)
        store = Gio.ListStore.new(Gtk.FileFilter)
        store.append(flt)
        dialog.set_filters(store)

        search_dirs = find_display_search_dirs()
        if search_dirs:
            dialog.set_initial_folder(Gio.File.new_for_path(str(search_dirs[0])))

        def _on_selected(dlg: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
            try:
                gfile = dlg.open_finish(result)
            except Exception:
                return
            if gfile is None or not gfile.get_path():
                return
            chosen = Path(gfile.get_path())
            rel_text = str(chosen)
            for base in search_dirs:
                try:
                    rel_text = str(chosen.relative_to(base))
                    break
                except ValueError:
                    continue
            self.entry.set_text(rel_text)
            if self._on_pick is not None:
                self._on_pick(rel_text)

        parent = self.get_root()
        dialog.open(parent if isinstance(parent, Gtk.Window) else None, None, _on_selected)

    def disconnect_signals(self) -> None:
        """Disconnect internal browse-button signal handlers."""
        if GObject.signal_handler_is_connected(self.browse_btn, self._browse_hid):
            self.browse_btn.disconnect(self._browse_hid)


class WidgetRefEntry(Gtk.Entry):
    """Entry for referencing sibling widget IDs (``widgets``, ``menu``, ``frame``, etc.)."""

    def __init__(self, prop_name: str, text: str = '', **kwargs: Any) -> None:
        hint = 'id1, id2' if prop_name == 'widgets' else f'target {prop_name} widget id'
        super().__init__(
            text=text,
            placeholder_text=hint,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class(CODE_ENTRY_CSS_CLASS)
        self.set_tooltip_text(f'Widget ID reference ({hint})')


class ListEntry(Gtk.Entry):
    """Plain text entry for editing comma- or whitespace-separated CSS style classes."""

    def __init__(self, styles: list[str] | tuple[str, ...] = (), **kwargs: Any) -> None:
        super().__init__(
            text=format_css_classes(styles),
            placeholder_text='class-a, class-b',
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )


class IconEntry(Gtk.Entry):
    """Icon-name entry with a lazy :class:`IconSelector` popover trigger."""

    def __init__(
        self,
        text: str = '',
        *,
        on_pick: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            text=text,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self._on_pick = on_pick
        self.active_popover: IconSelector | None = None
        self.set_icon_from_icon_name(Gtk.EntryIconPosition.SECONDARY, 'document-edit-symbolic')
        self.set_icon_activatable(Gtk.EntryIconPosition.SECONDARY, True)
        self._icon_hid = self.connect('icon-press', self._on_icon_pressed)

    def _on_icon_pressed(self, _widget: Gtk.Entry, _icon_pos: Gtk.EntryIconPosition) -> None:
        """Open a lazily initialized :class:`IconSelector` popover."""
        self.close_popover()
        selector = IconSelector(
            display=self.get_display(),
            on_select=self._on_icon_chosen,
        )
        selector.set_parent(self)
        self.active_popover = selector
        selector.popup()

    def _on_icon_chosen(self, icon_name: str) -> None:
        """Apply chosen icon name and fire discrete commit callback."""
        self.set_text(icon_name)
        if self._on_pick is not None:
            self._on_pick(icon_name)

    def close_popover(self) -> None:
        """Pop down and unparent any active :class:`IconSelector` popover."""
        pop = self.active_popover
        self.active_popover = None
        if pop is not None:
            pop.popdown()
            if pop.get_parent() is not None:
                pop.unparent()

    def disconnect_signals(self) -> None:
        """Close any active popover and disconnect internal icon-press handlers."""
        self.close_popover()
        if GObject.signal_handler_is_connected(self, self._icon_hid):
            self.disconnect(self._icon_hid)


def _make_scalar_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a scalar editor (``Switch``, ``SpinButton``, or ``Entry``)."""
    desc = row.descriptor
    ptype = desc.param_type_name

    if ptype == 'GParamBoolean':
        switch = Gtk.Switch(hexpand=False, halign=Gtk.Align.START, active=bool(row.value))

        def _on_active(w: Gtk.Switch, _pspec: Any) -> None:
            callbacks.on_commit(w.get_active())

        hid = switch.connect('notify::active', _on_active)

        def _cleanup() -> None:
            if GObject.signal_handler_is_connected(switch, hid):
                switch.disconnect(hid)

        return switch, _cleanup

    if ptype in INT_PARAM_TYPES or ptype in FLOAT_PARAM_TYPES:
        raw_min = desc.minimum if desc.minimum is not None else -1e9
        raw_max = desc.maximum if desc.maximum is not None else 1e9
        lower, upper = clamp_adjustment_bounds(raw_min, raw_max)
        if ptype in INT_PARAM_TYPES:
            digits, step = 0, 1.0
        else:
            digits, step = calc_digits(raw_min, raw_max, 10)
        init_val = float(row.value) if row.value is not None else 0.0
        init_val = max(lower, min(upper, init_val))
        adj = Gtk.Adjustment(
            value=init_val,
            lower=lower,
            upper=upper,
            step_increment=step,
            page_increment=step * 10,
            page_size=0,
        )
        spin = Gtk.SpinButton(adjustment=adj, hexpand=True, halign=Gtk.Align.FILL, digits=digits)
        _remove_controller_type(spin, Gtk.EventControllerScroll)

        def _current_val() -> int | float:
            return int(round(spin.get_value())) if ptype in INT_PARAM_TYPES else float(spin.get_value())

        def _on_val_changed(_w: Gtk.SpinButton) -> None:
            callbacks.on_preview(_current_val())

        def _on_activate(_w: Gtk.SpinButton) -> None:
            callbacks.on_flush()

        def _on_focus_leave(_ctrl: Gtk.EventControllerFocus) -> None:
            callbacks.on_flush()

        val_hid = spin.connect('value-changed', _on_val_changed)
        act_hid = spin.connect('activate', _on_activate)
        focus_ctrl = Gtk.EventControllerFocus()
        focus_hid = focus_ctrl.connect('leave', _on_focus_leave)
        spin.add_controller(focus_ctrl)

        def _cleanup() -> None:
            callbacks.on_flush()
            for hid in (val_hid, act_hid):
                if GObject.signal_handler_is_connected(spin, hid):
                    spin.disconnect(hid)
            if GObject.signal_handler_is_connected(focus_ctrl, focus_hid):
                focus_ctrl.disconnect(focus_hid)
            spin.remove_controller(focus_ctrl)

        return spin, _cleanup

    if ptype == 'GParamUnichar':
        init_ch = ''
        if isinstance(row.value, int) and row.value > 0:
            init_ch = chr(row.value)
        elif isinstance(row.value, str) and row.value and row.value != '\x00':
            init_ch = row.value[0]
        entry = Gtk.Entry(text=init_ch, max_length=1, hexpand=True, halign=Gtk.Align.FILL)
        cleanup = _wire_text_commit(entry, callbacks)
        return entry, cleanup

    # Default scalar: GParamString
    init_text = '' if row.value is None else str(row.value)
    entry = Gtk.Entry(text=init_text, hexpand=True, halign=Gtk.Align.FILL)
    cleanup = _wire_text_commit(entry, callbacks)
    return entry, cleanup


def _make_enum_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a 0-based ``Gtk.DropDown`` enum editor with unconditional signal hookup."""
    model = Gio.ListStore(item_type=ComboItem)
    enum_type = row.enum_type
    selected_idx = Gtk.INVALID_LIST_POSITION
    cur_val = row.value
    cur_nick = getattr(cur_val, 'value_nick', None)

    if enum_type is not None:
        for idx, member in enumerate(enum_type):
            nick = getattr(member, 'value_nick', member.name.replace('_', '-').lower())
            model.append(ComboItem(member=member, nick=nick))
            if cur_val == member or (cur_nick is not None and cur_nick == nick):
                selected_idx = idx
            elif isinstance(cur_val, int) and getattr(member, 'value', None) == cur_val:
                selected_idx = idx
            elif isinstance(cur_val, str) and cur_val == nick:
                selected_idx = idx

    dropdown = Gtk.DropDown(model=model, factory=ComboFactory(), hexpand=True)
    dropdown.set_selected(selected_idx)

    def _on_selected(w: Gtk.DropDown, _pspec: Any) -> None:
        item = w.get_selected_item()
        if item is not None:
            callbacks.on_commit(item.member)

    hid = dropdown.connect('notify::selected-item', _on_selected)

    def _cleanup() -> None:
        if GObject.signal_handler_is_connected(dropdown, hid):
            dropdown.disconnect(hid)

    return dropdown, _cleanup


def _make_flags_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a ``Gtk.MenuButton`` + ``Gtk.Popover`` checkbox editor for ``GParamFlags``."""
    flags_type = row.flags_type
    cur_int = int(row.value) if row.value is not None else 0

    members: list[tuple[Any, str, int]] = []
    if flags_type is not None:
        for member in flags_type:
            val = int(member)
            if val == 0:
                continue
            members.append((member, flag_member_nick(member), val))

    active_nicks = [nick for _m, nick, val in members if (cur_int & val) == val]
    btn = Gtk.MenuButton(
        label='|'.join(active_nicks) if active_nicks else '(none)',
        hexpand=True,
        halign=Gtk.Align.FILL,
    )
    popover = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    box.set_margin_top(6)
    box.set_margin_bottom(6)
    box.set_margin_start(8)
    box.set_margin_end(8)
    popover.set_child(box)
    btn.set_popover(popover)

    checks: list[tuple[Gtk.CheckButton, str, int, int]] = []

    def _on_toggled(_chk: Gtk.CheckButton) -> None:
        chosen = [nick for chk, nick, _val, _hid in checks if chk.get_active()]
        btn.set_label('|'.join(chosen) if chosen else '(none)')
        callbacks.on_commit(chosen)

    for _member, nick, val in members:
        chk = Gtk.CheckButton(label=nick, active=((cur_int & val) == val))
        hid = chk.connect('toggled', _on_toggled)
        checks.append((chk, nick, val, hid))
        box.append(chk)

    def _cleanup() -> None:
        for chk, _nick, _val, hid in checks:
            if GObject.signal_handler_is_connected(chk, hid):
                chk.disconnect(hid)
        popover.popdown()
        btn.set_popover(None)
        if popover.get_parent() is not None:
            popover.unparent()

    return btn, _cleanup


def _make_rgba_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a ``Gtk.ColorDialogButton`` editor for ``Gdk.RGBA`` properties."""
    btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(), halign=Gtk.Align.START)
    rgba = row.value if isinstance(row.value, Gdk.RGBA) else Gdk.RGBA()
    btn.set_rgba(rgba)

    def _on_rgba(w: Gtk.ColorDialogButton, _pspec: Any) -> None:
        callbacks.on_commit(w.get_rgba())

    hid = btn.connect('notify::rgba', _on_rgba)

    def _cleanup() -> None:
        if GObject.signal_handler_is_connected(btn, hid):
            btn.disconnect(hid)

    return btn, _cleanup


def _make_transform_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a ``Gtk.Entry`` editor for ``Gsk.Transform`` layout properties."""
    init_text = ''
    if row.value is not None:
        init_text = row.value.to_string() if hasattr(row.value, 'to_string') else str(row.value)
        if init_text == 'none':
            init_text = ''
    entry = Gtk.Entry(
        text=init_text,
        placeholder_text='translate(0, 0)',
        hexpand=True,
        halign=Gtk.Align.FILL,
    )
    entry.add_css_class(CODE_ENTRY_CSS_CLASS)
    cleanup = _wire_text_commit(entry, callbacks)
    return entry, cleanup


def _make_css_classes_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a :class:`ListEntry` editor for CSS style classes."""
    styles = list(row.value) if row.value else []
    entry = ListEntry(styles=styles)
    cleanup = _wire_text_commit(
        entry,
        callbacks,
        transform=parse_css_classes,
        format_revert=lambda val: format_css_classes(val or []),
    )
    return entry, cleanup


def _make_icon_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create an :class:`IconEntry` editor with lazy :class:`IconSelector` popover."""
    init_text = '' if row.value is None else str(row.value)
    entry = IconEntry(text=init_text, on_pick=lambda name: callbacks.on_commit(name))
    text_cleanup = _wire_text_commit(entry, callbacks)

    def _cleanup() -> None:
        entry.disconnect_signals()
        text_cleanup()

    return entry, _cleanup


def _make_pv_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a :class:`PVEntry` editor."""
    entry = PVEntry(text='' if row.value is None else str(row.value))
    cleanup = _wire_text_commit(entry, callbacks)
    return entry, cleanup


def _make_macro_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a :class:`MacroEntry` editor (non-blocking validation)."""
    entry = MacroEntry(text='' if row.value is None else str(row.value))
    text_cleanup = _wire_text_commit(entry, callbacks, clear_error_on_change=False)

    def _cleanup() -> None:
        entry.disconnect_signals()
        text_cleanup()

    return entry, _cleanup


def _make_color_seq_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a :class:`ColorSequenceEntry` editor."""
    widget = ColorSequenceEntry(text='' if row.value is None else str(row.value))
    text_cleanup = _wire_text_commit(widget.entry, callbacks)

    def _cleanup() -> None:
        widget.disconnect_signals()
        text_cleanup()

    return widget, _cleanup


def _make_asset_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create an :class:`AssetPathEntry` editor with per-``(owner_class, prop_name)`` filters."""
    desc = row.descriptor
    widget = AssetPathEntry(
        desc.name,
        text='' if row.value is None else str(row.value),
        owner_class=desc.owner_class,
        on_pick=lambda path_str: callbacks.on_commit(path_str),
    )
    text_cleanup = _wire_text_commit(widget.entry, callbacks)

    def _cleanup() -> None:
        widget.disconnect_signals()
        text_cleanup()

    return widget, _cleanup


def _make_widget_ref_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a :class:`WidgetRefEntry` editor."""
    entry = WidgetRefEntry(row.descriptor.name, text='' if row.value is None else str(row.value))
    cleanup = _wire_text_commit(entry, callbacks)
    return entry, cleanup


def _make_readonly_editor(row: Any, _callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Create a dimmed, ellipsized read-only ``Gtk.Label`` fallback."""
    text = '' if row.value is None else str(row.value)
    label = Gtk.Label(
        label=text,
        hexpand=True,
        halign=Gtk.Align.START,
        ellipsize=Pango.EllipsizeMode.END,
        css_classes=['dim-label'],
    )
    return label, (lambda: None)


EDITOR_REGISTRY: dict[PropertyKind, EditorFactory] = {
    PropertyKind.SCALAR: _make_scalar_editor,
    PropertyKind.ENUM: _make_enum_editor,
    PropertyKind.FLAGS: _make_flags_editor,
    PropertyKind.RGBA: _make_rgba_editor,
    PropertyKind.TRANSFORM: _make_transform_editor,
    PropertyKind.CSS_CLASSES: _make_css_classes_editor,
    PropertyKind.ICON: _make_icon_editor,
    PropertyKind.PV: _make_pv_editor,
    PropertyKind.MACRO: _make_macro_editor,
    PropertyKind.COLOR_SEQ: _make_color_seq_editor,
    PropertyKind.ASSET: _make_asset_editor,
    PropertyKind.WIDGET_REF: _make_widget_ref_editor,
    PropertyKind.READONLY: _make_readonly_editor,
}


def create_editor(row: Any, callbacks: EditorCallbacks) -> tuple[Gtk.Widget, CleanupFn]:
    """Dispatch and instantiate the editor widget and cleanup handle for ``row``.

    :param row: :class:`~gtkdm.editor.inspector.view.PropertyRow` describing the property.
    :param callbacks: Commit/preview/revert callbacks bound by :class:`PropertyInspector`.
    :returns: Tuple of ``(editor_widget, cleanup_callable)``.
    """
    factory = EDITOR_REGISTRY.get(row.descriptor.kind, _make_readonly_editor)
    return factory(row, callbacks)
