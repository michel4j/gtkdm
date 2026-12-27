"""EPICS-specific property editor widgets for the GtkDM Display Designer."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
from gi.repository import Gdk, Gio, GObject, Gtk  # noqa: E402

from gtkdm import colors as gtkdm_colors  # noqa: E402
from gtkdm.utils import parse_macro_spec  # noqa: E402

PV_PROPERTIES: set[str] = {
    'channel',
    'tgt-channel',
    'fbk-channel',
    'state-channel',
    'on-channel',
    'off-channel',
}

MACRO_PROPERTIES: set[str] = {'macros'}
COLOR_SEQ_PROPERTIES: set[str] = {'colors'}
WIDGET_REF_PROPERTIES: set[str] = {'widgets', 'menu', 'frame'}

ASSET_PROPERTY_FILTERS: dict[str, tuple[str, tuple[str, ...]]] = {
    'display': ('Display Files', ('*.ui', '*.blp')),
    'file': ('Display or Symbol Files', ('*.ui', '*.sym', '*.blp')),
    'specs': ('Plot Specifications', ('*.plot', '*.yml', '*.yaml')),
}


def find_display_search_dirs() -> list[Path]:
    """Return existing directories from ``GTKDM_DISPLAY_PATH`` plus CWD."""
    raw = [os.getcwd(), *os.environ.get('GTKDM_DISPLAY_PATH', '').split(os.pathsep)]
    dirs: list[Path] = []
    seen: set[str] = set()
    for entry in raw:
        if entry and entry not in seen:
            p = Path(entry)
            if p.is_dir():
                seen.add(entry)
                dirs.append(p)
    return dirs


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
        self.add_css_class('monospace')
        self.set_tooltip_text('EPICS Process Variable name (supports {macro} placeholders)')


class MacroEntry(Gtk.Entry):
    """Monospace entry for ``key=value,...`` Macro specs with live validation."""

    def __init__(self, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            text=text,
            placeholder_text='P=SIM1,R=DEV1',
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class('monospace')
        self.connect('changed', self._validate)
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


class ColorSequenceEntry(Gtk.Box):
    """Editor for GtkDM :class:`ColorSequence` strings with live color swatches."""

    text = GObject.Property(type=str, default='')

    def __init__(self, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=4,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.entry = Gtk.Entry(text=text, hexpand=True, placeholder_text='GOR')
        self.entry.add_css_class('monospace')
        self.swatches = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2, valign=Gtk.Align.CENTER)
        self.append(self.entry)
        self.append(self.swatches)

        self.bind_property(
            'text',
            self.entry,
            'text',
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        self.props.text = text
        self.entry.connect('changed', self._refresh_swatches)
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

            def _draw(_area, cr, w, h, col=rgba):
                cr.set_source_rgba(col.red, col.green, col.blue, col.alpha)
                cr.rectangle(0, 0, w, h)
                cr.fill()

            chip.set_draw_func(_draw)
            chip.set_tooltip_text(f'{ch}: {hex_col}')
            self.swatches.append(chip)


class AssetPathEntry(Gtk.Box):
    """Asset path editor with a ``Gtk.FileDialog`` picker searching ``GTKDM_DISPLAY_PATH``."""

    text = GObject.Property(type=str, default='')

    def __init__(self, prop_name: str, text: str = '', **kwargs: Any) -> None:
        super().__init__(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=4,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self._prop_name = prop_name
        self.entry = Gtk.Entry(text=text, hexpand=True)
        self.browse_btn = Gtk.Button(icon_name='document-open-symbolic', tooltip_text='Browse asset')
        self.browse_btn.add_css_class('flat')
        self.browse_btn.connect('clicked', self._on_browse)
        self.append(self.entry)
        self.append(self.browse_btn)

        self.bind_property(
            'text',
            self.entry,
            'text',
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        self.props.text = text

    def _on_browse(self, *_args: Any) -> None:
        """Open a ``Gtk.FileDialog`` filtered for this asset property."""
        label, patterns = ASSET_PROPERTY_FILTERS.get(self._prop_name, ('All Files', ('*',)))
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
            for base in search_dirs:
                try:
                    self.props.text = str(chosen.relative_to(base))
                    return
                except ValueError:
                    continue
            self.props.text = str(chosen)

        parent = self.get_root()
        dialog.open(parent if isinstance(parent, Gtk.Window) else None, None, _on_selected)


class WidgetRefEntry(Gtk.Entry):
    """Entry for referencing sibling widget IDs (``widgets``, ``menu``, ``frame``)."""

    def __init__(self, prop_name: str, text: str = '', **kwargs: Any) -> None:
        hint = 'id1, id2' if prop_name == 'widgets' else f'target {prop_name} widget id'
        super().__init__(
            text=text,
            placeholder_text=hint,
            hexpand=True,
            halign=Gtk.Align.FILL,
            **kwargs,
        )
        self.add_css_class('monospace')
        self.set_tooltip_text(f'Widget ID reference ({hint})')


def make_epics_text_editor(data: Any) -> Gtk.Widget | None:
    """Return a specialized EPICS editor widget for ``data`` if applicable, else ``None``."""
    name = (data.name or '').replace('_', '-')
    value = '' if data.value is None else str(data.value)

    if name in PV_PROPERTIES:
        widget = PVEntry(text=value)
        data.bind_to(widget, 'text')
        return widget
    if name in MACRO_PROPERTIES:
        widget = MacroEntry(text=value)
        data.bind_to(widget, 'text')
        return widget
    if name in COLOR_SEQ_PROPERTIES:
        widget = ColorSequenceEntry(text=value)
        data.bind_to(widget, 'text')
        return widget
    if name in ASSET_PROPERTY_FILTERS:
        widget = AssetPathEntry(name, text=value)
        data.bind_to(widget, 'text')
        return widget
    if name in WIDGET_REF_PROPERTIES:
        widget = WidgetRefEntry(name, text=value)
        data.bind_to(widget, 'text')
        return widget
    return None


def make_rgba_editor(data: Any) -> Gtk.Widget:
    """Create a GTK 4 ``Gtk.ColorDialogButton`` bound to a ``Gdk.RGBA`` property."""
    btn = Gtk.ColorDialogButton(dialog=Gtk.ColorDialog(), halign=Gtk.Align.START)
    rgba = data.value if isinstance(data.value, Gdk.RGBA) else Gdk.RGBA()
    btn.set_rgba(rgba)

    def _on_rgba(widget: Gtk.ColorDialogButton, _pspec: Any) -> None:
        new_rgba = widget.get_rgba()
        if data.target is not None:
            data.target.set_property(data.name, new_rgba)
        data.update_property(new_rgba.to_string())

    btn.connect('notify::rgba', _on_rgba)
    return btn
