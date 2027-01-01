"""GTK 4 and EPICS property editor widgets and unified dispatch registry."""

from __future__ import annotations

from collections.abc import Callable, Sequence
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
    format_ref_summary,
    filter_reference_candidates,
    get_asset_filter,
    parse_css_classes,
)
from gtkdm.editor.inspector.icons import IconSelector  # noqa: E402
from gtkdm.editor.model.refs import CurrentRefStatus, ReferenceCandidate  # noqa: E402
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
    'ReferencePickerContext',
    'WidgetRefPicker',
    'create_editor',
    'find_display_search_dirs',
]

CODE_ENTRY_CSS_CLASS: str = 'code-entry'

CleanupFn = Callable[[], None]
EditorFactory = Callable[[Any, 'EditorCallbacks'], tuple[Gtk.Widget, CleanupFn]]


@dataclass(frozen=True)
class ReferencePickerContext:
    """Context callbacks injected into :class:`WidgetRefPicker` by :class:`PropertyInspector`.

    :param is_multi: ``True`` for multi-target lists (``HideSwitch``/``GtkSizeGroup``).
    :param target_type: Target GType name (e.g. ``'GtkWidget'``, ``'DisplayFrame'``).
    :param get_candidates: Callable returning eligible
        :class:`~gtkdm.editor.model.refs.ReferenceCandidate` entries in tree order.
    :param classify_current: Callable returning
        :class:`~gtkdm.editor.model.refs.CurrentRefStatus` entries for current refs.
    :param on_commit_single: Commit single-target pick (target UUID or ``None`` to clear).
        Returns an error message string if rejected, or ``None`` on success.
    :param on_commit_multi: Commit multi-target selection
        ``(target_uuids, preserved_dangling_ids)``. Returns an error message string
        if rejected, or ``None`` on success.
    :param on_popover_opened: Optional callback registering the active ``Gtk.Popover``.
    :param on_popover_closed: Optional callback unregistering the active ``Gtk.Popover``.
    :param on_hover_candidate: Optional callback highlighting a candidate UUID on canvas.
    """

    is_multi: bool
    target_type: str
    get_candidates: Callable[[], list[ReferenceCandidate]]
    classify_current: Callable[[], list[CurrentRefStatus]]
    on_commit_single: Callable[[str | None], str | None]
    on_commit_multi: Callable[[Sequence[str], Sequence[str]], str | None]
    on_popover_opened: Callable[[Gtk.Popover], None] | None = None
    on_popover_closed: Callable[[Gtk.Popover], None] | None = None
    on_hover_candidate: Callable[[str | None], None] | None = None


@dataclass(frozen=True)
class EditorCallbacks:
    """Callback bundle injected into editor factories by :class:`PropertyInspector`.

    :param on_commit: Commit a finalized value; returns an error message string if
        blocked by validation, or ``None`` when accepted.
    :param on_preview: Live-preview a continuous value (e.g. ``SpinButton``) on the
        canvas and schedule a debounced commit.
    :param on_revert: Return the current authoritative model value for Escape revert.
    :param on_flush: Immediately flush any pending debounced edit.
    :param ref_context: Optional :class:`ReferencePickerContext` for
        ``PropertyKind.WIDGET_REF`` editors.
    """

    on_commit: Callable[[Any], str | None]
    on_preview: Callable[[Any], None]
    on_revert: Callable[[], Any]
    on_flush: Callable[[], None]
    ref_context: ReferencePickerContext | None = None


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


class WidgetRefPicker(Gtk.Box):
    """Inline object/widget reference picker with a lazy non-modal searchable tree popover.

    Renders a ``.linked`` row containing ``[summary button | clear button]``. When
    ``ref_context`` is ``None`` (standalone usage), gracefully displays the provided
    value and supports clearing via ``on_clear`` without crashing.

    :param prop_name: Reference property name (e.g. ``'frame'``, ``'widgets'``).
    :param value: Initial raw reference value (string or sequence of XML IDs).
    :param ref_context: Optional :class:`ReferencePickerContext` supplied by
        :class:`PropertyInspector`.
    :param on_clear: Optional fallback callback invoked when clearing without ``ref_context``.
    """

    def __init__(
        self,
        prop_name: str,
        value: str | Sequence[str] = '',
        *,
        ref_context: ReferencePickerContext | None = None,
        on_clear: Callable[[], str | None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=0,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class('linked')
        self.prop_name = prop_name
        self.ref_context = ref_context
        self._on_clear = on_clear
        self._fallback_value: str | Sequence[str] = value
        self._destroyed: bool = False
        self.active_popover: Gtk.Popover | None = None
        self._popover_cleanup: Callable[[], None] | None = None
        self._closing_popover: bool = False
        self._hovered_uuid: str | None = None

        self.summary_btn = Gtk.Button(hexpand=True, halign=Gtk.Align.FILL)
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.warning_icon = Gtk.Image.new_from_icon_name('dialog-warning-symbolic')
        self.warning_icon.set_visible(False)
        self.summary_label = Gtk.Label(
            hexpand=True,
            halign=Gtk.Align.START,
            ellipsize=Pango.EllipsizeMode.END,
        )
        self.arrow_icon = Gtk.Image.new_from_icon_name('pan-down-symbolic')
        btn_box.append(self.warning_icon)
        btn_box.append(self.summary_label)
        btn_box.append(self.arrow_icon)
        self.summary_btn.set_child(btn_box)

        self.clear_btn = Gtk.Button(
            icon_name='edit-clear-symbolic',
            tooltip_text='Clear reference',
            sensitive=False,
        )
        self.append(self.summary_btn)
        self.append(self.clear_btn)

        self._summary_hid = self.summary_btn.connect('clicked', self._on_summary_clicked)
        self._clear_hid = self.clear_btn.connect('clicked', self._on_clear_clicked)
        self._unmap_hid = self.connect('unmap', self._on_detached)
        self._root_hid = self.connect('notify::root', self._on_root_changed)
        self.refresh_summary()

    def _on_detached(self, *_args: Any) -> None:
        """Close any open popover immediately when the picker is unmapped."""
        self.close_popover()

    def _on_root_changed(self, *_args: Any) -> None:
        """Close any open popover when detached from its host window."""
        if self.get_root() is None:
            self.close_popover()

    def _is_multi(self) -> bool:
        """Return ``True`` when editing a multi-target reference list."""
        if self.ref_context is not None:
            return self.ref_context.is_multi
        return self.prop_name.replace('_', '-') == 'widgets'

    def _target_type(self) -> str:
        """Return target GType label for empty-state messaging."""
        if self.ref_context is not None:
            return self.ref_context.target_type
        return 'GtkWidget'

    def _current_statuses(self) -> list[CurrentRefStatus]:
        """Return current reference statuses from ``ref_context`` or fallback value."""
        if self.ref_context is not None:
            return self.ref_context.classify_current()
        raw = self._fallback_value
        if isinstance(raw, str):
            tokens = [tok.strip() for tok in raw.split(',') if tok.strip()] if self._is_multi() else ([raw.strip()] if raw.strip() else [])
        else:
            tokens = [str(tok).strip() for tok in raw if str(tok).strip()]
        return [CurrentRefStatus(xml_id=tok, status='valid') for tok in tokens]

    def _emit_hover(self, item_uuid: str | None) -> None:
        """Update tracked hover UUID and notify ``ref_context.on_hover_candidate``."""
        self._hovered_uuid = item_uuid
        if self.ref_context is not None and self.ref_context.on_hover_candidate is not None:
            self.ref_context.on_hover_candidate(item_uuid)

    def refresh_summary(self) -> None:
        """Synchronize summary label, warning badge, tooltip, and clear button state."""
        if self._destroyed:
            return
        statuses = self._current_statuses()
        label, tooltip, has_warning = format_ref_summary(statuses, is_multi=self._is_multi())
        self.summary_label.set_text(label)
        if not statuses:
            self.summary_label.add_css_class('dim-label')
            self.summary_label.remove_css_class(CODE_ENTRY_CSS_CLASS)
        else:
            self.summary_label.remove_css_class('dim-label')
            self.summary_label.add_css_class(CODE_ENTRY_CSS_CLASS)
        self.warning_icon.set_visible(has_warning)
        if has_warning:
            self.summary_btn.add_css_class('warning')
        else:
            self.summary_btn.remove_css_class('warning')
        self.summary_btn.set_tooltip_text(tooltip or None)
        self.clear_btn.set_sensitive(bool(statuses))

    def _on_summary_clicked(self, _btn: Gtk.Button) -> None:
        """Toggle the lazy non-modal searchable picker popover."""
        if self.active_popover is not None and self.active_popover.get_visible():
            self.close_popover()
            return
        self.open_popover()

    def _on_clear_clicked(self, _btn: Gtk.Button) -> None:
        """Clear the current reference(s) immediately and refresh the inline summary."""
        self.close_popover()
        if self.ref_context is not None:
            if self.ref_context.is_multi:
                self.ref_context.on_commit_multi((), ())
            else:
                self.ref_context.on_commit_single(None)
        else:
            self._fallback_value = [] if self._is_multi() else ''
            if self._on_clear is not None:
                self._on_clear()
        self.refresh_summary()

    def open_popover(self) -> Gtk.Popover:
        """Lazily build, attach, register, and show the searchable tree picker popover."""
        self.close_popover()

        ctx = self.ref_context
        is_multi = self._is_multi()
        target_type = self._target_type()
        candidates = ctx.get_candidates() if ctx is not None else []
        statuses = self._current_statuses()

        current_bound_uuid: str | None = None
        if not is_multi and statuses and statuses[0].status == 'valid':
            current_bound_uuid = statuses[0].target_uuid

        warning_statuses = [s for s in statuses if s.status != 'valid'] if is_multi else []
        initial_uuids = {
            s.target_uuid
            for s in statuses
            if s.status == 'valid' and s.target_uuid is not None
        }
        initial_warning_ids = {s.xml_id for s in warning_statuses}
        staged_uuids: set[str] = set(initial_uuids)
        staged_warning_ids: set[str] = set(initial_warning_ids)

        popover = Gtk.Popover()
        popover.set_autohide(True)
        popover.add_css_class('popup-selector')
        popover.set_position(Gtk.PositionType.LEFT)
        popover.set_size_request(280, -1)
        popover.set_parent(self.summary_btn)

        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        search_entry = Gtk.SearchEntry(hexpand=True, placeholder_text='Search widgets…')
        search_entry.add_css_class('searchbar')
        root_box.append(search_entry)
        root_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        scrolled = Gtk.ScrolledWindow(
            hscrollbar_policy=Gtk.PolicyType.NEVER,
            vscrollbar_policy=Gtk.PolicyType.AUTOMATIC,
            max_content_height=300,
            propagate_natural_height=True,
            vexpand=True,
        )
        list_box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        list_box.set_activate_on_single_click(not is_multi)
        scrolled.set_child(list_box)
        root_box.append(scrolled)

        apply_btn: Gtk.Button | None = None
        cancel_btn: Gtk.Button | None = None
        if is_multi:
            root_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
            footer = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                spacing=6,
                halign=Gtk.Align.END,
            )
            footer.add_css_class('tools')
            cancel_btn = Gtk.Button(label='Cancel')
            apply_btn = Gtk.Button(label='Apply', sensitive=False)
            apply_btn.add_css_class('suggested-action')
            footer.append(cancel_btn)
            footer.append(apply_btn)
            root_box.append(footer)

        popover.set_child(root_box)

        row_meta: dict[Gtk.ListBoxRow, tuple[str | None, Gtk.CheckButton | None]] = {}
        row_cleanups: list[Callable[[], None]] = []
        popover_cleanups: list[Callable[[], None]] = []

        def _disconnect_rows() -> None:
            for fn in row_cleanups:
                fn()
            row_cleanups.clear()
            row_meta.clear()

        def _update_apply_sensitivity() -> None:
            if apply_btn is not None:
                dirty = (staged_uuids != initial_uuids) or (staged_warning_ids != initial_warning_ids)
                apply_btn.set_sensitive(dirty)

        def _selectable_rows() -> list[Gtk.ListBoxRow]:
            rows: list[Gtk.ListBoxRow] = []
            child = list_box.get_first_child()
            while child is not None:
                if isinstance(child, Gtk.ListBoxRow) and child.get_selectable():
                    rows.append(child)
                child = child.get_next_sibling()
            return rows

        def _attach_row_hover(row: Gtk.ListBoxRow, hover_uuid: str | None) -> None:
            motion = Gtk.EventControllerMotion()

            def _on_enter(_ctrl: Any, _x: float, _y: float, u: str | None = hover_uuid) -> None:
                self._emit_hover(u)

            def _on_leave(_ctrl: Any, u: str | None = hover_uuid) -> None:
                if u is None or self._hovered_uuid == u:
                    self._emit_hover(None)

            m_enter_hid = motion.connect('enter', _on_enter)
            m_leave_hid = motion.connect('leave', _on_leave)
            row.add_controller(motion)

            focus_ctrl = Gtk.EventControllerFocus()

            def _on_focus_enter(_ctrl: Any, u: str | None = hover_uuid) -> None:
                self._emit_hover(u)

            def _on_focus_leave(_ctrl: Any, u: str | None = hover_uuid) -> None:
                if u is None or self._hovered_uuid == u:
                    self._emit_hover(None)

            f_enter_hid = focus_ctrl.connect('enter', _on_focus_enter)
            f_leave_hid = focus_ctrl.connect('leave', _on_focus_leave)
            row.add_controller(focus_ctrl)

            def _cleanup() -> None:
                for obj, hid in (
                    (motion, m_enter_hid),
                    (motion, m_leave_hid),
                    (focus_ctrl, f_enter_hid),
                    (focus_ctrl, f_leave_hid),
                ):
                    if GObject.signal_handler_is_connected(obj, hid):
                        obj.disconnect(hid)
                row.remove_controller(motion)
                row.remove_controller(focus_ctrl)

            row_cleanups.append(_cleanup)

        def _commit_single_uuid(target_uuid: str | None) -> None:
            self.close_popover()
            if ctx is not None:
                if target_uuid == current_bound_uuid:
                    return
                ctx.on_commit_single(target_uuid)
            self.refresh_summary()

        def _commit_multi_selection() -> None:
            dirty = (staged_uuids != initial_uuids) or (staged_warning_ids != initial_warning_ids)
            if not dirty:
                self.close_popover()
                return
            chosen_uuids = [c.uuid for c in candidates if c.uuid in staged_uuids]
            preserved_ids = [s.xml_id for s in warning_statuses if s.xml_id in staged_warning_ids]
            self.close_popover()
            if ctx is not None:
                ctx.on_commit_multi(chosen_uuids, preserved_ids)
            self.refresh_summary()

        def _make_empty_row(message: str) -> Gtk.ListBoxRow:
            row = Gtk.ListBoxRow(selectable=False, activatable=False)
            lbl = Gtk.Label(
                label=message,
                halign=Gtk.Align.CENTER,
                margin_top=12,
                margin_bottom=12,
                margin_start=12,
                margin_end=12,
            )
            lbl.add_css_class('dim-label')
            row.set_child(lbl)
            return row

        def _populate_list(query: str) -> None:
            _disconnect_rows()
            while (child := list_box.get_first_child()) is not None:
                list_box.remove(child)

            needle = query.strip().lower()
            is_searching = bool(needle)

            filtered_warnings = [
                s for s in warning_statuses
                if not needle or needle in s.xml_id.lower()
            ]
            if is_multi and filtered_warnings:
                header_row = Gtk.ListBoxRow(selectable=False, activatable=False)
                header_lbl = Gtk.Label(
                    label='Missing targets',
                    xalign=0.0,
                    margin_top=6,
                    margin_bottom=2,
                    margin_start=8,
                    margin_end=8,
                )
                header_lbl.add_css_class('dim-label')
                header_lbl.add_css_class('caption')
                header_row.set_child(header_lbl)
                list_box.append(header_row)

                for status in filtered_warnings:
                    w_row = Gtk.ListBoxRow(selectable=True, activatable=True)
                    w_row.add_css_class('warning')
                    box = Gtk.Box(
                        orientation=Gtk.Orientation.HORIZONTAL,
                        spacing=6,
                        margin_top=3,
                        margin_bottom=3,
                        margin_start=8,
                        margin_end=8,
                    )
                    chk = Gtk.CheckButton(active=(status.xml_id in staged_warning_ids))

                    def _on_warn_toggled(cb: Gtk.CheckButton, wid: str = status.xml_id) -> None:
                        if cb.get_active():
                            staged_warning_ids.add(wid)
                        else:
                            staged_warning_ids.discard(wid)
                        _update_apply_sensitivity()

                    chk_hid = chk.connect('toggled', _on_warn_toggled)

                    def _cleanup_warn_chk(c: Gtk.CheckButton = chk, h: int = chk_hid) -> None:
                        if GObject.signal_handler_is_connected(c, h):
                            c.disconnect(h)

                    row_cleanups.append(_cleanup_warn_chk)

                    warn_img = Gtk.Image.new_from_icon_name('dialog-warning-symbolic')
                    id_lbl = Gtk.Label(label=status.xml_id, xalign=0.0)
                    id_lbl.add_css_class(CODE_ENTRY_CSS_CLASS)
                    suffix_text = (
                        '(missing)'
                        if status.status == 'dangling'
                        else f'({status.target_class} incompatible)' if status.target_class else '(incompatible)'
                    )
                    suffix_lbl = Gtk.Label(label=suffix_text, xalign=0.0, hexpand=True)
                    suffix_lbl.add_css_class('dim-label')
                    box.append(chk)
                    box.append(warn_img)
                    box.append(id_lbl)
                    box.append(suffix_lbl)
                    w_row.set_child(box)
                    _attach_row_hover(w_row, None)
                    row_meta[w_row] = (None, chk)
                    list_box.append(w_row)

            filtered = filter_reference_candidates(candidates, query)
            for cand in filtered:
                row = Gtk.ListBoxRow(selectable=True, activatable=True)
                indent = 8 if is_searching else (8 + cand.depth * 14)
                box = Gtk.Box(
                    orientation=Gtk.Orientation.HORIZONTAL,
                    spacing=6,
                    margin_top=3,
                    margin_bottom=3,
                    margin_start=indent,
                    margin_end=8,
                )
                chk_widget: Gtk.CheckButton | None = None
                if is_multi:
                    chk_widget = Gtk.CheckButton(active=(cand.uuid in staged_uuids))

                    def _on_cand_toggled(cb: Gtk.CheckButton, u: str = cand.uuid) -> None:
                        if cb.get_active():
                            staged_uuids.add(u)
                        else:
                            staged_uuids.discard(u)
                        _update_apply_sensitivity()

                    chk_hid = chk_widget.connect('toggled', _on_cand_toggled)

                    def _cleanup_cand_chk(c: Gtk.CheckButton = chk_widget, h: int = chk_hid) -> None:
                        if GObject.signal_handler_is_connected(c, h):
                            c.disconnect(h)

                    row_cleanups.append(_cleanup_cand_chk)
                    box.append(chk_widget)

                if cand.xml_id:
                    primary = Gtk.Label(label=cand.xml_id, xalign=0.0)
                    primary.add_css_class(CODE_ENTRY_CSS_CLASS)
                    secondary = Gtk.Label(label=cand.object_class, xalign=0.0)
                    secondary.add_css_class('dim-label')
                else:
                    primary = Gtk.Label(label=cand.object_class, xalign=0.0)
                    secondary = Gtk.Label(label='(auto-ID)', xalign=0.0)
                    secondary.add_css_class('dim-label')
                box.append(primary)
                box.append(secondary)

                if cand.hint:
                    hint_lbl = Gtk.Label(
                        label=cand.hint,
                        xalign=0.0,
                        ellipsize=Pango.EllipsizeMode.END,
                        hexpand=True,
                    )
                    hint_lbl.add_css_class('dim-label')
                    box.append(hint_lbl)
                else:
                    spacer = Gtk.Box(hexpand=True)
                    box.append(spacer)

                if not is_multi and cand.uuid == current_bound_uuid:
                    check_img = Gtk.Image.new_from_icon_name('object-select-symbolic')
                    box.append(check_img)

                row.set_child(box)
                _attach_row_hover(row, cand.uuid)
                row_meta[row] = (cand.uuid, chk_widget)
                list_box.append(row)

            if not filtered and not filtered_warnings:
                if not candidates and not warning_statuses:
                    list_box.append(_make_empty_row(f'No compatible {target_type} in display'))
                else:
                    list_box.append(_make_empty_row('No matching items'))

        def _move_selection(delta: int) -> bool:
            rows = _selectable_rows()
            if not rows:
                return True
            selected = list_box.get_selected_row()
            if selected in rows:
                idx = rows.index(selected)
                next_idx = max(0, min(len(rows) - 1, idx + delta))
            else:
                next_idx = 0 if delta > 0 else len(rows) - 1
            target_row = rows[next_idx]
            list_box.select_row(target_row)
            return True

        def _on_search_changed(entry: Gtk.SearchEntry) -> None:
            _populate_list(entry.get_text())

        def _on_stop_search(_entry: Gtk.SearchEntry) -> None:
            if search_entry.get_text():
                search_entry.set_text('')
            else:
                self.close_popover()

        def _on_row_selected(_lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
            if row is None:
                self._emit_hover(None)
                return
            meta = row_meta.get(row)
            self._emit_hover(meta[0] if meta is not None else None)

        def _on_row_activated(_lb: Gtk.ListBox, row: Gtk.ListBoxRow) -> None:
            meta = row_meta.get(row)
            if meta is None:
                return
            cand_uuid, chk_widget = meta
            if is_multi:
                if chk_widget is not None:
                    chk_widget.set_active(not chk_widget.get_active())
            elif cand_uuid is not None:
                _commit_single_uuid(cand_uuid)

        search_key_ctrl = Gtk.EventControllerKey()
        search_key_ctrl.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def _on_search_key_pressed(
            _ctrl: Gtk.EventControllerKey,
            keyval: int,
            _keycode: int,
            state: Gdk.ModifierType,
        ) -> bool:
            if keyval == Gdk.KEY_Escape:
                if search_entry.get_text():
                    search_entry.set_text('')
                else:
                    self.close_popover()
                return True
            if keyval == Gdk.KEY_Down:
                return _move_selection(1)
            if keyval == Gdk.KEY_Up:
                return _move_selection(-1)
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if is_multi and (state & Gdk.ModifierType.CONTROL_MASK):
                    _commit_multi_selection()
                    return True
                selected = list_box.get_selected_row()
                if is_multi:
                    if selected is not None:
                        _on_row_activated(list_box, selected)
                    return True
                if selected is None:
                    rows = _selectable_rows()
                    selected = rows[0] if rows else None
                if selected is not None:
                    meta = row_meta.get(selected)
                    if meta is not None and meta[0] is not None:
                        _commit_single_uuid(meta[0])
                        return True
                return True
            return False

        pop_key_ctrl = Gtk.EventControllerKey()

        def _on_pop_key_pressed(
            _ctrl: Gtk.EventControllerKey,
            keyval: int,
            _keycode: int,
            state: Gdk.ModifierType,
        ) -> bool:
            if keyval == Gdk.KEY_Escape:
                self.close_popover()
                return True
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if is_multi and (state & Gdk.ModifierType.CONTROL_MASK):
                    _commit_multi_selection()
                    return True
                if not is_multi:
                    selected = list_box.get_selected_row()
                    if selected is not None:
                        meta = row_meta.get(selected)
                        if meta is not None and meta[0] is not None:
                            _commit_single_uuid(meta[0])
                            return True
            if keyval == Gdk.KEY_space and is_multi:
                root = popover.get_root()
                focus = root.get_focus() if isinstance(root, Gtk.Window) else None
                if focus is None or (focus is not search_entry and not focus.is_ancestor(search_entry)):
                    selected = list_box.get_selected_row()
                    meta = row_meta.get(selected) if selected is not None else None
                    if meta is not None and meta[1] is not None:
                        meta[1].set_active(not meta[1].get_active())
                        return True
            return False

        s_changed_hid = search_entry.connect('changed', _on_search_changed)
        s_stop_hid = search_entry.connect('stop-search', _on_stop_search)
        s_key_hid = search_key_ctrl.connect('key-pressed', _on_search_key_pressed)
        search_entry.add_controller(search_key_ctrl)

        lb_sel_hid = list_box.connect('row-selected', _on_row_selected)
        lb_act_hid = list_box.connect('row-activated', _on_row_activated)
        p_key_hid = pop_key_ctrl.connect('key-pressed', _on_pop_key_pressed)
        popover.add_controller(pop_key_ctrl)

        cancel_hid: int | None = None
        apply_hid: int | None = None
        if cancel_btn is not None:
            cancel_hid = cancel_btn.connect('clicked', lambda _b: self.close_popover())
        if apply_btn is not None:
            apply_hid = apply_btn.connect('clicked', lambda _b: _commit_multi_selection())

        closed_hid = popover.connect('closed', lambda _p: self.close_popover())

        def _cleanup_popover() -> None:
            _disconnect_rows()
            pairs: list[tuple[Any, int]] = [
                (search_entry, s_changed_hid),
                (search_entry, s_stop_hid),
                (search_key_ctrl, s_key_hid),
                (list_box, lb_sel_hid),
                (list_box, lb_act_hid),
                (pop_key_ctrl, p_key_hid),
                (popover, closed_hid),
            ]
            if cancel_btn is not None and cancel_hid is not None:
                pairs.append((cancel_btn, cancel_hid))
            if apply_btn is not None and apply_hid is not None:
                pairs.append((apply_btn, apply_hid))
            for obj, hid in pairs:
                if GObject.signal_handler_is_connected(obj, hid):
                    obj.disconnect(hid)
            search_entry.remove_controller(search_key_ctrl)
            popover.remove_controller(pop_key_ctrl)

        popover_cleanups.append(_cleanup_popover)

        def _run_popover_cleanup() -> None:
            for fn in popover_cleanups:
                fn()
            popover_cleanups.clear()

        self._popover_cleanup = _run_popover_cleanup
        self.active_popover = popover
        if ctx is not None and ctx.on_popover_opened is not None:
            ctx.on_popover_opened(popover)

        _populate_list('')
        popover.popup()
        search_entry.grab_focus()
        return popover

    def close_popover(self) -> None:
        """Pop down before unparenting any open picker popover, disconnecting signals and clearing hover."""
        if self._closing_popover:
            return
        pop = self.active_popover
        cleanup = self._popover_cleanup
        self.active_popover = None
        self._popover_cleanup = None
        if pop is None and cleanup is None:
            self._emit_hover(None)
            return
        self._closing_popover = True
        try:
            self._emit_hover(None)
            if cleanup is not None:
                cleanup()
            if pop is not None:
                pop.popdown()
                if pop.get_parent() is not None:
                    pop.unparent()
                if self.ref_context is not None and self.ref_context.on_popover_closed is not None:
                    self.ref_context.on_popover_closed(pop)
        finally:
            self._closing_popover = False

    def disconnect_signals(self) -> None:
        """Close any open popover and disconnect all inline button signal handlers."""
        self._destroyed = True
        self.close_popover()
        for obj, hid in (
            (self.summary_btn, self._summary_hid),
            (self.clear_btn, self._clear_hid),
            (self, self._unmap_hid),
            (self, self._root_hid),
        ):
            if GObject.signal_handler_is_connected(obj, hid):
                obj.disconnect(hid)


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
    """Create a :class:`WidgetRefPicker` editor with optional :class:`ReferencePickerContext`."""
    raw_val = '' if row.value is None else row.value
    picker = WidgetRefPicker(
        row.descriptor.name,
        raw_val,
        ref_context=callbacks.ref_context,
        on_clear=lambda: callbacks.on_commit(''),
    )

    def _cleanup() -> None:
        picker.disconnect_signals()

    return picker, _cleanup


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
