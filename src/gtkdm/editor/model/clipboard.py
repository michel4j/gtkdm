"""Pure-Python clipboard transport seam, XML subtree codec, and paste planner.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
serialization, schema migration, validation, target resolution, and placement
run headlessly in Tier 1 unit tests behind :class:`ClipboardPort`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model import (
    CONTAINER_SPECS,
    CURRENT_SCHEMA_VERSION,
    DESIGN_PLACEHOLDER_CLASS,
    PANED_SLOT_NAMES,
    SCHEMA_LIB,
    WINDOW_CLASSES,
    Document,
    DocumentParseError,
    Item,
    PlaceholderMode,
    SlotTarget,
    UnsupportedSchemaVersionError,
    _XmlEmitMode,
    _build_interface_element,
    _emit_item_xml,
    _format_xml_tree,
    _parse_nonneg_int,
    _parse_object_element,
    clone_subtree,
    format_schema_version,
    get_schema_version,
    is_container,
    is_free_positioned,
    is_ordered_container,
    migrate_tree,
    normalize_styles,
    resolve_ids_and_remap,
    sanitize_layout_for_target,
)
from gtkdm.editor.model.commands import snap_coord
from gtkdm.editor.model.refs import _iter_subtree
from gtkdm.editor.model.structure import (
    make_notebook_page_item,
    next_notebook_page_label,
    notebook_page_child,
    notebook_pages,
)

__all__ = [
    'ClipboardPayloadError',
    'ClipboardPort',
    'GTKDM_WIDGET_MIME',
    'InMemoryClipboard',
    'TOP_LEVEL_SIBLING_CLASSES',
    'deserialize_clipboard_xml',
    'plan_paste',
    'sanitize_layout_for_target',
    'serialize_item_to_clipboard_xml',
]

GTKDM_WIDGET_MIME: str = 'application/x-gtkdm-widget+xml'

TOP_LEVEL_SIBLING_CLASSES: frozenset[str] = frozenset({
    'DisplayMenu',
    'GtkPopover',
    'GtkPopoverMenu',
    'GtkAdjustment',
    'GtkSizeGroup',
    'GtkTextBuffer',
    'GtkEntryBuffer',
    'GtkFileFilter',
    'GtkStringList',
    'GtkNoSelection',
    'GtkSingleSelection',
    'GtkMultiSelection',
})



class ClipboardPayloadError(ValueError):
    """Raised when a recognized clipboard payload cannot be parsed, validated, or placed."""


class ClipboardPort(Protocol):
    """Abstract clipboard transport seam decoupling editor logic from ``Gdk.Clipboard``."""

    def write(self, xml_payload: str) -> None:
        """Write ``xml_payload`` to the clipboard as custom MIME and plain text."""
        ...

    def read_async(
        self,
        callback: Callable[[str | None, bool], None],
        cancellable: Any = None,
    ) -> None:
        """Read clipboard text asynchronously, calling ``callback(text, is_custom_mime)``."""
        ...

    def has_pasteable_format(self) -> bool:
        """Return ``True`` if the clipboard advertises custom XML or plain text."""
        ...

    def connect_changed(self, callback: Callable[[], None]) -> Any:
        """Subscribe ``callback`` to clipboard ownership/format change notifications."""
        ...


class InMemoryClipboard:
    """Synchronous in-memory :class:`ClipboardPort` fake for headless unit and GTK tests."""

    def __init__(self) -> None:
        self._custom_xml: str | None = None
        self._plain_text: str | None = None
        self._listeners: dict[int, Callable[[], None]] = {}
        self._next_id: int = 1

    def _emit_changed(self) -> None:
        """Invoke all registered change listeners synchronously."""
        for listener in list(self._listeners.values()):
            listener()

    def write(self, xml_payload: str) -> None:
        """Store ``xml_payload`` as both custom GtkDM MIME and plain-text fallback.

        :param xml_payload: Canonical ``<interface>`` XML payload text.
        """
        self._custom_xml = xml_payload
        self._plain_text = xml_payload
        self._emit_changed()

    def read_async(
        self,
        callback: Callable[[str | None, bool], None],
        cancellable: Any = None,
    ) -> None:
        """Deliver stored clipboard content synchronously to ``callback``.

        :param callback: Receiver invoked with ``(text, is_custom_mime)`` or ``(None, False)``.
        :param cancellable: Optional cancellation handle exposing ``is_cancelled()``.
        """
        if cancellable is not None and getattr(cancellable, 'is_cancelled', lambda: False)():
            callback(None, False)
            return
        if self._custom_xml is not None:
            callback(self._custom_xml, True)
            return
        if self._plain_text is not None:
            callback(self._plain_text, False)
            return
        callback(None, False)

    def has_pasteable_format(self) -> bool:
        """Return ``True`` when custom XML or plain text is currently stored."""
        return self._custom_xml is not None or self._plain_text is not None

    def connect_changed(self, callback: Callable[[], None]) -> int:
        """Register ``callback`` for change events and return an integer handler ID.

        :param callback: Zero-argument change listener.
        :returns: Handler ID accepted by :meth:`disconnect`.
        """
        handler_id = self._next_id
        self._next_id += 1
        self._listeners[handler_id] = callback
        return handler_id

    def disconnect(self, handler_id: int) -> None:
        """Remove a previously registered change listener.

        :param handler_id: Identifier returned by :meth:`connect_changed`.
        """
        self._listeners.pop(handler_id, None)

    def set_plain_text(self, text: str) -> None:
        """Simulate external plain-text clipboard content (without custom MIME).

        :param text: Plain text payload to expose.
        """
        self._custom_xml = None
        self._plain_text = text
        self._emit_changed()

    def set_custom_xml(self, xml: str, *, plain_fallback: str | None = None) -> None:
        """Simulate custom GtkDM MIME content with optional plain-text fallback.

        :param xml: Custom MIME XML payload.
        :param plain_fallback: Optional separate plain-text value (defaults to ``xml``).
        """
        self._custom_xml = xml
        self._plain_text = xml if plain_fallback is None else plain_fallback
        self._emit_changed()

    def set_foreign(self) -> None:
        """Simulate non-text, non-GtkDM clipboard data (e.g. an image)."""
        self._custom_xml = None
        self._plain_text = None
        self._emit_changed()

    def clear(self) -> None:
        """Clear all stored clipboard content."""
        self._custom_xml = None
        self._plain_text = None
        self._emit_changed()


def serialize_item_to_clipboard_xml(item: Item) -> str:
    """Serialize an :class:`Item` subtree into a canonical ``<interface>`` clipboard envelope.

    Emits ``<requires lib="gtk" version="4.0"/>`` and the current GtkDM schema version,
    preserves all properties, ``property_attrs``, ``{macro}`` tokens, ``<style>``,
    ``<layout>``, nested children, and ``<signal>`` entries, and drops source-parent
    ``child_name`` and ``is_property_child`` on the copied root object.

    :param item: Source :class:`Item` subtree root to serialize.
    :returns: Formatted UTF-8 ``<interface>`` XML payload.
    """
    requires = {
        'gtk': '4.0',
        SCHEMA_LIB: format_schema_version(CURRENT_SCHEMA_VERSION),
    }
    interface = _build_interface_element(requires)
    _emit_item_xml(interface, item, mode=_XmlEmitMode.CANONICAL)
    tree = ElementTree.ElementTree(interface)
    ElementTree.indent(tree, space='  ')
    return _format_xml_tree(tree)


def deserialize_clipboard_xml(text: str, *, is_custom_mime: bool) -> Item | None:
    """Parse, migrate, validate, and sanitize clipboard XML text into a detached :class:`Item`.

    Accepts canonical ``<interface>`` envelopes containing exactly one non-window
    ``<object>``, plus bare ``<object>`` snippets when ``is_custom_mime`` is ``False``.
    Returns ``None`` for silent no-ops (empty/unrelated/raw ``.blp`` plain text).

    :param text: Raw clipboard text decoded as UTF-8.
    :param is_custom_mime: ``True`` if read from :data:`GTKDM_WIDGET_MIME`, else plain text.
    :returns: Sanitized detached :class:`Item` subtree, or ``None`` for ignored plain text.
    :raises ClipboardPayloadError: If a recognized or custom-MIME payload is invalid or rejected.
    """
    if not text or not text.strip():
        if is_custom_mime:
            raise ClipboardPayloadError('Clipboard payload is empty')
        return None

    try:
        root_el = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        if is_custom_mime:
            raise ClipboardPayloadError(f'Malformed clipboard XML: {exc}') from exc
        return None

    if root_el.tag == 'template':
        raise ClipboardPayloadError('<template> elements cannot be pasted')

    if root_el.tag == 'object':
        if is_custom_mime:
            raise ClipboardPayloadError('Expected <interface> clipboard envelope, got <object>')
        interface_el = ElementTree.Element('interface')
        interface_el.append(root_el)
    elif root_el.tag == 'interface':
        interface_el = root_el
    else:
        if is_custom_mime:
            raise ClipboardPayloadError(
                f'Expected <interface> clipboard envelope, got <{root_el.tag}>'
            )
        return None

    if interface_el.find('.//template') is not None:
        raise ClipboardPayloadError('<template> elements cannot be pasted')

    obj_elements = interface_el.findall('./object')
    if len(obj_elements) != 1:
        raise ClipboardPayloadError(
            f'Expected exactly one top-level <object> in clipboard payload, found {len(obj_elements)}'
        )

    try:
        source_version = get_schema_version(interface_el)
    except UnsupportedSchemaVersionError as exc:
        raise ClipboardPayloadError(str(exc)) from exc
    except ValueError as exc:
        raise ClipboardPayloadError(str(exc)) from exc

    if source_version > CURRENT_SCHEMA_VERSION:
        raise ClipboardPayloadError(
            f'Clipboard payload schema version {source_version} is newer than '
            f'supported version {CURRENT_SCHEMA_VERSION}'
        )

    if source_version < CURRENT_SCHEMA_VERSION:
        migrate_tree(ElementTree.ElementTree(interface_el), target_version=CURRENT_SCHEMA_VERSION)

    obj_elements = interface_el.findall('./object')
    if len(obj_elements) != 1:
        raise ClipboardPayloadError(
            f'Expected exactly one top-level <object> after migration, found {len(obj_elements)}'
        )

    try:
        item = _parse_object_element(obj_elements[0])
    except DocumentParseError as exc:
        raise ClipboardPayloadError(str(exc)) from exc

    if item.object_class in WINDOW_CLASSES:
        raise ClipboardPayloadError(f'Cannot paste window class {item.object_class!r}')

    item.child_name = None
    item.is_property_child = False

    for node in _iter_subtree(item):
        if node.object_class == DESIGN_PLACEHOLDER_CLASS:
            raise ClipboardPayloadError('Cannot paste DesignPlaceholder widgets')
        node.styles = normalize_styles(node.styles)

    return item


def plan_paste(
    doc: Document,
    subtree: Item,
    *,
    selected_uuid: str | None = None,
    slot_target: SlotTarget | None = None,
    free_pos: tuple[float, float] | None = None,
    clear_dangling_external: bool = True,
    active_page_uuid: str | None = None,
) -> tuple[Item, str | None, int | None]:
    """Clone ``subtree``, resolve IDs/refs, pick destination, and compute placement.

    :param doc: Destination :class:`Document`.
    :param subtree: Detached source :class:`Item` subtree to paste.
    :param selected_uuid: Currently selected item UUID in ``doc``, if any.
    :param slot_target: Selected :class:`SlotTarget` placeholder, if any.
    :param free_pos: Optional container-relative ``(x, y)`` pointer coordinate for
        free-positioned targets (snapped to 8px grid).
    :param clear_dangling_external: When ``True``, clear dangling single-ID external refs.
    :param active_page_uuid: Optional currently active ``GtkNotebookPage`` UUID when
        targeting a ``GtkNotebook``.
    :returns: Tuple of ``(cloned_item, parent_uuid_or_none, insertion_index_or_none)``.
    :raises ClipboardPayloadError: If no eligible container or target slot has capacity.
    """
    cloned = clone_subtree(subtree, clear_root_slot=True)
    resolve_ids_and_remap(
        cloned,
        doc.existing_ids(),
        clear_dangling_external=clear_dangling_external,
    )

    selected_item = doc.get_item(selected_uuid) if selected_uuid else None

    # Strict GtkNotebookPage paste restriction: only GtkNotebook or sibling GtkNotebookPage
    if cloned.object_class == 'GtkNotebookPage':
        if slot_target is not None:
            raise ClipboardPayloadError('GtkNotebookPage can only be pasted into a GtkNotebook')
        if selected_item is not None and selected_item.object_class == 'GtkNotebook':
            sanitize_layout_for_target(cloned, 'GtkNotebook')
            return (cloned, selected_item.uuid, None)
        if (
            selected_item is not None
            and selected_item.object_class == 'GtkNotebookPage'
            and selected_item.parent is not None
            and selected_item.parent.object_class == 'GtkNotebook'
        ):
            sanitize_layout_for_target(cloned, 'GtkNotebook')
            return (cloned, selected_item.parent.uuid, selected_item.parent.children.index(selected_item) + 1)
        raise ClipboardPayloadError('GtkNotebookPage can only be pasted into a GtkNotebook')

    is_selected_sibling_top_level = (
        selected_item is not None
        and selected_item.parent is None
        and not doc.is_protected_root(selected_item)
    )
    if (
        cloned.object_class in TOP_LEVEL_SIBLING_CLASSES
        or (
            is_selected_sibling_top_level
            and selected_item is not None
            and not is_container(cloned.object_class)
            and selected_item.object_class == cloned.object_class
        )
    ):
        top_index = (
            doc.objects.index(selected_item) + 1
            if is_selected_sibling_top_level and selected_item is not None
            else None
        )
        sanitize_layout_for_target(cloned, None)
        return (cloned, None, top_index)

    if slot_target is not None:
        target = doc.get_item(slot_target.parent_uuid)
        if target is None or not doc.can_accept_child(target.uuid):
            raise ClipboardPayloadError('Target slot has no remaining capacity')
        if slot_target.child_name is not None:
            if slot_target.slot_kind is PlaceholderMode.PANED:
                occupied_slots = {
                    child.child_name
                    for child in target.children
                    if child.child_name in PANED_SLOT_NAMES
                }
                if slot_target.child_name in occupied_slots:
                    raise ClipboardPayloadError(
                        f'Target slot {slot_target.child_name!r} is already occupied'
                    )
            cloned.child_name = slot_target.child_name
            cloned.is_property_child = slot_target.is_property_child
    else:
        target = doc.resolve_target_container(selected_uuid)
        if target is None:
            raise ClipboardPayloadError('No container has remaining capacity')

    spec = CONTAINER_SPECS.get(target.object_class)
    index: int | None = None

    # Regular widget targeted at GtkNotebook: fill empty active page, else wrap in new page
    if target.object_class == 'GtkNotebook':
        active_page = doc.get_item(active_page_uuid) if active_page_uuid else None
        if (
            active_page is None
            or active_page.parent is not target
            or active_page.object_class != 'GtkNotebookPage'
        ):
            pages = notebook_pages(target)
            active_page = pages[0] if pages else None
        if active_page is not None and notebook_page_child(active_page) is None:
            sanitize_layout_for_target(cloned, 'GtkNotebookPage')
            cloned.child_name = 'child'
            cloned.is_property_child = True
            return (cloned, active_page.uuid, None)
        page_item = make_notebook_page_item(next_notebook_page_label(target), content_child=cloned)
        return (page_item, target.uuid, None)

    sanitize_layout_for_target(cloned, target.object_class)

    if spec is not None and spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
        cloned.child_name = 'child'
        cloned.is_property_child = True
        return (cloned, target.uuid, None)

    if is_free_positioned(target.object_class):
        if free_pos is not None:
            sx = snap_coord(free_pos[0], 8)
            sy = snap_coord(free_pos[1], 8)
        else:
            sx, sy = doc.next_free_position(target.uuid, cloned.layout)
        cloned.layout['transform'] = f'translate({sx}, {sy})'
    elif target.object_class == 'GtkGrid':
        col_span = max(1, _parse_nonneg_int(cloned.layout.get('column-span'), 1))
        row_span = max(1, _parse_nonneg_int(cloned.layout.get('row-span'), 1))
        if (
            slot_target is not None
            and slot_target.grid_column is not None
            and slot_target.grid_row is not None
        ):
            col, row = slot_target.grid_column, slot_target.grid_row
            occupied = doc.grid_occupied_cells(target.uuid)
            if (col, row) in occupied:
                raise ClipboardPayloadError(f'Grid slot ({col}, {row}) is already occupied')
            overlaps = any(
                (cc, rr) in occupied
                for rr in range(row, row + row_span)
                for cc in range(col, col + col_span)
            )
            if overlaps:
                col_span, row_span = 1, 1
            cur_cols, cur_rows = doc.get_grid_dimensions(target.uuid)
            req_cols = col + col_span
            req_rows = row + row_span
            if req_cols > cur_cols or req_rows > cur_rows:
                doc.set_grid_dimensions(
                    target.uuid,
                    columns=max(cur_cols, req_cols),
                    rows=max(cur_rows, req_rows),
                )
        else:
            col, row = doc.next_unoccupied_grid_footprint(
                target.uuid,
                col_span=col_span,
                row_span=row_span,
            )
        cloned.layout['column'] = str(col)
        cloned.layout['row'] = str(row)
        if col_span > 1:
            cloned.layout['column-span'] = str(col_span)
        else:
            cloned.layout.pop('column-span', None)
        if row_span > 1:
            cloned.layout['row-span'] = str(row_span)
        else:
            cloned.layout.pop('row-span', None)
    elif spec is not None and spec.placeholder_mode is PlaceholderMode.PANED:
        if cloned.child_name is None:
            free_slot = doc.first_free_paned_slot(target.uuid)
            if free_slot is None:
                raise ClipboardPayloadError('No container has remaining capacity')
            cloned.child_name = free_slot
            cloned.is_property_child = True
    elif is_ordered_container(target.object_class):
        if (
            slot_target is None
            and selected_item is not None
            and selected_item.parent is target
            and selected_item.child_name is None
        ):
            index = target.children.index(selected_item) + 1

    return (cloned, target.uuid, index)
