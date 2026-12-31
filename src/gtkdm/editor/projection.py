"""GTK 4 bridge adapters projecting pure-Python editor models onto live GTK widgets."""

from __future__ import annotations

from dataclasses import dataclass, field

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import GLib, GObject, Gtk  # noqa: E402

from gtkdm import widgets as _gtkdm_widgets  # noqa: E402, F401
from gtkdm.editor.model import (  # noqa: E402
    DESIGN_LAYOUT_CSS_CLASS,
    Document,
    Item,
    is_free_positioned,
)
from gtkdm.editor.widgets.mimic import MimicType  # noqa: E402
from gtkdm.editor.widgets.placeholder import DesignPlaceholder  # noqa: E402, F401
from gtkdm.editor.widgets.window import Root  # noqa: E402

__all__ = [
    'CanvasProjection',
    'ItemRow',
    'ProjectionError',
]

_INT_GTYPES = (
    GObject.TYPE_INT,
    GObject.TYPE_UINT,
    GObject.TYPE_INT64,
    GObject.TYPE_UINT64,
)
_FLOAT_GTYPES = (
    GObject.TYPE_FLOAT,
    GObject.TYPE_DOUBLE,
)


class ProjectionError(RuntimeError):
    """Raised when a :class:`~gtkdm.editor.model.Document` cannot be projected into ``Gtk.Builder``."""


def _sync_root_size_request(root_widget: Gtk.Widget, properties: dict[str, str]) -> None:
    """Sync positive ``default-width``/``default-height`` properties onto ``root_widget`` size request."""
    cur_w, cur_h = root_widget.get_size_request()
    req_w, req_h = cur_w, cur_h

    raw_w = properties.get('default-width')
    if raw_w is not None:
        try:
            parsed_w = int(raw_w)
            if parsed_w > 0:
                req_w = parsed_w
        except ValueError:
            pass

    raw_h = properties.get('default-height')
    if raw_h is not None:
        try:
            parsed_h = int(raw_h)
            if parsed_h > 0:
                req_h = parsed_h
        except ValueError:
            pass

    if (req_w, req_h) != (cur_w, cur_h):
        root_widget.set_size_request(req_w, req_h)


def _apply_root_scalar_properties(root_widget: Gtk.Widget, properties: dict[str, str]) -> None:
    """Apply writable scalar root properties onto the mimic ``Root`` widget."""
    for prop_name, raw_val in properties.items():
        pspec = root_widget.find_property(prop_name)
        if pspec is None or not (pspec.flags & GObject.ParamFlags.WRITABLE):
            continue
        vtype = pspec.value_type
        try:
            if vtype == GObject.TYPE_BOOLEAN:
                val: object = str(raw_val).strip().lower() in {'true', '1', 'yes'}
            elif vtype in _INT_GTYPES:
                val = int(raw_val)
            elif vtype in _FLOAT_GTYPES:
                val = float(raw_val)
            elif vtype == GObject.TYPE_STRING:
                val = str(raw_val)
            else:
                continue
            root_widget.set_property(prop_name, val)
        except (TypeError, ValueError):
            continue
    _sync_root_size_request(root_widget, properties)


def _apply_design_layout_classes(item: Item, builder: Gtk.Builder) -> None:
    """Apply :data:`DESIGN_LAYOUT_CSS_CLASS` to projected free-positioned containers."""
    if is_free_positioned(item.object_class):
        widget = builder.get_object(item.uuid)
        if isinstance(widget, Gtk.Widget):
            widget.add_css_class(DESIGN_LAYOUT_CSS_CLASS)
    for child in item.children:
        _apply_design_layout_classes(child, builder)


def _collect_sibling_ids(item: Item, mapping: dict[str, str]) -> None:
    """Record ``node.uuid -> node.id or node.uuid`` for a ``CANVAS_SIBLING`` subtree."""
    mapping[item.uuid] = item.id or item.uuid
    for child in item.children:
        _collect_sibling_ids(child, mapping)


@dataclass
class CanvasProjection:
    """Side-effect-free GTK 4 widget tree projection built from a :class:`Document`.

    :param builder: ``Gtk.Builder`` instance owning the projected widget tree.
    :param root: Root mimic widget corresponding to :attr:`Document.root`.
    :param sibling_ids: Fallback mapping from internal item UUID to ``Gtk.Builder`` ID
        for non-root sibling objects and descendants emitted in ``CANVAS_SIBLING`` mode.
    """

    builder: Gtk.Builder
    root: Gtk.Widget
    sibling_ids: dict[str, str] = field(default_factory=dict)

    def get_widget(self, item_uuid: str) -> GObject.Object | None:
        """Look up a projected object in :attr:`builder` by its item UUID.

        Falls back to :attr:`sibling_ids` for non-root sibling objects and their
        descendants emitted with ``id=item.id or item.uuid``.

        :param item_uuid: Internal ``__<hex>`` item UUID.
        :returns: Projected widget/object, or ``None`` if not found.
        """
        obj = self.builder.get_object(item_uuid)
        if obj is not None:
            return obj
        alias = self.sibling_ids.get(item_uuid)
        if alias is not None:
            return self.builder.get_object(alias)
        return None

    @classmethod
    def from_document(cls, document: Document) -> CanvasProjection:
        """Instantiate a fresh :class:`CanvasProjection` without mutating ``document``.

        :param document: Pure-Python Display document to project.
        :returns: Projected :class:`CanvasProjection`.
        :raises ProjectionError: If mimic creation, ``Gtk.Builder`` parsing, or root lookup fails.
        """
        root_item = document.root
        mimic_name = f'Mimic{root_item.object_class}'
        try:
            MimicType.create(mimic_name, root_item.object_class, Root)
        except (TypeError, ValueError, RuntimeError, GLib.Error) as exc:
            raise ProjectionError(
                f'Failed to register mimic type {mimic_name!r} for {root_item.object_class!r}: {exc}'
            ) from exc

        canvas_xml = document.to_canvas_xml(mimic_name)
        builder = Gtk.Builder.new()
        try:
            ok = builder.add_from_string(canvas_xml)
        except GLib.Error as exc:
            raise ProjectionError(f'Gtk.Builder failed to parse canvas XML: {exc}') from exc

        if not ok:
            raise ProjectionError('Gtk.Builder.add_from_string() returned False')

        root_widget = builder.get_object(root_item.uuid)
        if root_widget is None:
            raise ProjectionError(
                f'Gtk.Builder did not produce root object for UUID {root_item.uuid!r}'
            )

        if document.path is not None:
            root_widget._display_path = str(document.path)

        _apply_root_scalar_properties(root_widget, root_item.properties)
        _apply_design_layout_classes(root_item, builder)
        sibling_ids: dict[str, str] = {}
        for obj in document.objects:
            if obj is not root_item:
                _collect_sibling_ids(obj, sibling_ids)
        return cls(builder=builder, root=root_widget, sibling_ids=sibling_ids)


class ItemRow(GObject.Object):
    """Read-only ``GObject.Object`` snapshot adapter wrapping an :class:`Item` for ``table.Table``.

    :param item: Underlying pure-Python :class:`Item`.
    :param children: Pre-wrapped child :class:`ItemRow` snapshots.
    """

    __gtype_name__ = 'GtkdmEditorItemRow'

    def __init__(self, item: Item, children: list[ItemRow] | None = None) -> None:
        super().__init__()
        self.item: Item = item
        self.uuid: str = item.uuid
        self.object_class: str = item.object_class
        self.id: str = item.id
        self.children: list[ItemRow] = list(children) if children is not None else []

    @classmethod
    def from_item(cls, item: Item) -> ItemRow:
        """Eagerly wrap ``item`` and its entire descendant subtree into :class:`ItemRow` snapshots.

        :param item: Pure-Python :class:`Item` root of the subtree to wrap.
        :returns: Root :class:`ItemRow` snapshot.
        """
        return cls(
            item=item,
            children=[cls.from_item(child) for child in item.children],
        )
