"""GTK 4 bridge adapters projecting pure-Python editor models onto live GTK widgets."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import functools
from pathlib import Path

import gi

gi.require_version('Adw', '1')
gi.require_version('Gtk', '4.0')

from gi.repository import Adw, GLib, GObject, Gtk  # noqa: E402

from gtkdm import widgets as _gtkdm_widgets  # noqa: E402, F401
from gtkdm.editor.model import (  # noqa: E402
    DESIGN_LAYOUT_CSS_CLASS,
    EMPTY_NOTEBOOK_CSS_CLASS,
    Document,
    Item,
    is_free_positioned,
)
from gtkdm.editor.widgets.mimic import MimicType  # noqa: E402
from gtkdm.editor.widgets.placeholder import DesignPlaceholder  # noqa: E402, F401
from gtkdm.editor.widgets.window import Root, SiblingFrame  # noqa: E402

__all__ = [
    'CanvasProjection',
    'ItemRow',
    'ProjectionError',
    'gtk_is_compatible',
    'gtk_is_widget',
]

_type_builder: Gtk.Builder | None = None


def _get_type_builder() -> Gtk.Builder:
    """Return the lazily initialized ``Gtk.Builder`` used for GType lookups."""
    global _type_builder
    if _type_builder is None:
        _type_builder = Gtk.Builder.new()
    return _type_builder


@functools.lru_cache(maxsize=None)
def gtk_is_compatible(candidate_class: str, target_type: str) -> bool:
    """Return whether ``candidate_class`` is a GType subtype of ``target_type``.

    Uses ``Gtk.Builder.get_type_from_name()`` rather than ``GObject.type_from_name()``
    because the latter raises ``RuntimeError`` on lazy unregistered GTK/Adw classes.

    :param candidate_class: GType or widget class name to test.
    :param target_type: Required base GType or interface name.
    :returns: ``True`` if both types resolve and ``candidate_class`` derives from
        ``target_type``, ``False`` otherwise.
    """
    if not candidate_class or not target_type:
        return False
    builder = _get_type_builder()
    cand_gtype = builder.get_type_from_name(candidate_class)
    target_gtype = builder.get_type_from_name(target_type)
    if cand_gtype == GObject.TYPE_INVALID or target_gtype == GObject.TYPE_INVALID:
        return False
    return bool(GObject.type_is_a(cand_gtype, target_gtype))


def gtk_is_widget(candidate_class: str) -> bool:
    """Return whether ``candidate_class`` is a GType subtype of ``GtkWidget``.

    :param candidate_class: GType or widget class name to test.
    :returns: ``True`` if ``candidate_class`` derives from ``GtkWidget``.
    """
    return gtk_is_compatible(candidate_class, 'GtkWidget')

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


def _apply_design_layout_classes(item: Item, get_obj: Callable[[str], GObject.Object | None]) -> None:
    """Apply :data:`DESIGN_LAYOUT_CSS_CLASS` to projected free-positioned containers."""
    if is_free_positioned(item.object_class):
        widget = get_obj(item.uuid)
        if isinstance(widget, Gtk.Widget):
            widget.add_css_class(DESIGN_LAYOUT_CSS_CLASS)
    for child in item.children:
        _apply_design_layout_classes(child, get_obj)


def _apply_notebook_projection_fixes(
    item: Item,
    get_obj: Callable[[str], GObject.Object | None],
) -> None:
    """Apply editor-only ``GtkNotebook`` / ``GtkNotebookPage`` post-build fixes.

    Adds :data:`EMPTY_NOTEBOOK_CSS_CLASS` to 0-page ``GtkNotebook`` widgets so they
    remain clickable on the canvas. Applies ``tab-expand`` and ``tab-fill`` onto
    ``Gtk.NotebookPage`` objects via ``set_property()`` because GTK 4.24.2's
    ``Gtk.Builder`` silently drops both properties when parsed from XML.
    """
    if item.object_class == 'GtkNotebook':
        nb = get_obj(item.uuid)
        if isinstance(nb, Gtk.Notebook) and nb.get_n_pages() == 0:
            nb.add_css_class(EMPTY_NOTEBOOK_CSS_CLASS)
    elif item.object_class == 'GtkNotebookPage':
        page = get_obj(item.uuid)
        if isinstance(page, Gtk.NotebookPage):
            for prop_name in ('tab-expand', 'tab-fill'):
                raw = item.properties.get(prop_name)
                if raw is not None:
                    bval = str(raw).strip().lower() in {'true', '1', 'yes'}
                    try:
                        page.set_property(prop_name, bval)
                    except (TypeError, ValueError):
                        pass
    for child in item.children:
        _apply_notebook_projection_fixes(child, get_obj)


def _collect_sibling_ids(
    item: Item,
    mapping: dict[str, str],
    reverse: dict[str, str],
) -> None:
    """Record ``uuid <-> builder_id`` mappings for a ``CANVAS_SIBLING`` subtree."""
    builder_id = item.id or item.uuid
    mapping[item.uuid] = builder_id
    reverse[builder_id] = item.uuid
    for child in item.children:
        _collect_sibling_ids(child, mapping, reverse)


def _sync_sibling_content_size(content: Gtk.Widget, properties: dict[str, str]) -> None:
    """Sync positive ``width-request``/``height-request`` properties onto ``content``."""
    cur_w, cur_h = content.get_size_request()
    req_w, req_h = cur_w, cur_h

    raw_w = properties.get('width-request')
    if raw_w is not None:
        try:
            parsed_w = int(raw_w)
            if parsed_w > 0:
                req_w = parsed_w
        except ValueError:
            pass

    raw_h = properties.get('height-request')
    if raw_h is not None:
        try:
            parsed_h = int(raw_h)
            if parsed_h > 0:
                req_h = parsed_h
        except ValueError:
            pass

    if (req_w, req_h) != (cur_w, cur_h):
        content.set_size_request(req_w, req_h)


def _wrap_sibling_widget(
    item: Item,
    obj: GObject.Object,
    display_path: Path | None,
) -> SiblingFrame | None:
    """Wrap a non-root top-level ``Gtk.Widget`` inside a :class:`SiblingFrame`, if displayable."""
    if not isinstance(obj, Gtk.Widget):
        return None

    frame = SiblingFrame(item.uuid, item.object_class, item.id)
    if display_path is not None:
        frame._display_path = str(display_path)

    if isinstance(obj, Gtk.Popover):
        if not isinstance(obj, Gtk.PopoverMenu):
            child = obj.get_child()
            if child is not None:
                obj.set_child(None)
                frame.set_child(child)
        _sync_sibling_content_size(frame._content, item.properties)
        return frame

    if isinstance(obj, Gtk.Window):
        if isinstance(obj, (Adw.Window, Adw.ApplicationWindow)):
            child = obj.get_content()
            if child is not None:
                obj.set_content(None)
                frame.set_child(child)
        else:
            child = obj.get_child()
            if child is not None:
                obj.set_child(None)
                frame.set_child(child)
        _sync_sibling_content_size(frame._content, item.properties)
        return frame

    if obj.get_parent() is None:
        frame.set_child(obj)
        return frame

    return None


@dataclass
class CanvasProjection:
    """Side-effect-free GTK 4 widget tree projection built from a :class:`Document`.

    :param builder: ``Gtk.Builder`` instance owning the projected widget tree.
    :param root: Root mimic widget corresponding to :attr:`Document.root`.
    :param sibling_ids: Fallback mapping from internal item UUID to ``Gtk.Builder`` ID
        for non-root sibling objects and descendants emitted in ``CANVAS_SIBLING`` mode.
    :param builder_id_to_uuid: Reverse mapping from ``Gtk.Builder`` ID to internal item UUID
        for non-root sibling objects and their descendants.
    :param sibling_frames: Mapping from top-level sibling item UUID to its canvas
        :class:`SiblingFrame` wrapper.
    """

    builder: Gtk.Builder
    root: Gtk.Widget
    sibling_ids: dict[str, str] = field(default_factory=dict)
    builder_id_to_uuid: dict[str, str] = field(default_factory=dict)
    sibling_frames: dict[str, SiblingFrame] = field(default_factory=dict)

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

    def get_canvas_widget(self, item_uuid: str) -> Gtk.Widget | None:
        """Return the widget mounted on the design canvas for ``item_uuid``, if any.

        Returns the enclosing :class:`SiblingFrame` for wrapped top-level siblings,
        otherwise the projected ``Gtk.Widget`` (or ``None`` for non-widget objects).

        :param item_uuid: Internal ``__<hex>`` item UUID.
        :returns: Canvas widget representing ``item_uuid``, or ``None``.
        """
        frame = self.sibling_frames.get(item_uuid)
        if frame is not None:
            return frame
        obj = self.get_widget(item_uuid)
        return obj if isinstance(obj, Gtk.Widget) else None

    def resolve_item_uuid(self, widget: Gtk.Widget) -> str | None:
        """Resolve a live canvas widget or :class:`SiblingFrame` back to its item UUID.

        :param widget: Projected widget or :class:`SiblingFrame`.
        :returns: Internal ``__<hex>`` item UUID, or ``None`` if unmapped.
        """
        if isinstance(widget, SiblingFrame):
            return widget.item_uuid
        bid = widget.get_buildable_id() if hasattr(widget, 'get_buildable_id') else None
        if not bid:
            return None
        return self.builder_id_to_uuid.get(bid, bid)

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

        canvas_xml = document.to_canvas_xml(mimic_name, is_widget=gtk_is_widget)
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
        sibling_ids: dict[str, str] = {}
        builder_id_to_uuid: dict[str, str] = {}
        for obj in document.objects:
            if obj is not root_item:
                _collect_sibling_ids(obj, sibling_ids, builder_id_to_uuid)

        projection = cls(
            builder=builder,
            root=root_widget,
            sibling_ids=sibling_ids,
            builder_id_to_uuid=builder_id_to_uuid,
        )
        for obj in document.objects:
            _apply_design_layout_classes(obj, projection.get_widget)
            _apply_notebook_projection_fixes(obj, projection.get_widget)
            if obj is not root_item:
                live_obj = projection.get_widget(obj.uuid)
                if live_obj is not None:
                    frame = _wrap_sibling_widget(obj, live_obj, document.path)
                    if frame is not None:
                        projection.sibling_frames[obj.uuid] = frame
        return projection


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
