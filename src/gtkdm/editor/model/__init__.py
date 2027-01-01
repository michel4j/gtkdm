"""Pure-Python Display Document, Item tree, container specs, and ``.ui``/``.blp`` I/O.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
editor data-model invariants and command-engine tests run in pure Python.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from enum import Enum, StrEnum, auto
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid
import xml.etree.ElementTree as ElementTree

from gtkdm.editor.model.commands import CommandStack, snap_coord
from gtkdm.editor.model.refs import (
    MULTI_ID_REF_PROPERTIES,
    SINGLE_ID_REF_PROPERTIES,
    WIDGET_REF_PROPERTIES,
    _dedup_preserve_order,
    clone_subtree,
    resolve_ids_and_remap,
)
from gtkdm.migrations import (
    CURRENT_SCHEMA_VERSION,
    SCHEMA_LIB,
    UnsupportedSchemaVersionError,
    format_schema_version,
    get_schema_version,
    migrate_tree,
)

__all__ = [
    'BlueprintError',
    'CONTAINER_SPECS',
    'CURRENT_SCHEMA_VERSION',
    'ContainerSpec',
    'DEFAULT_GRID_COLUMNS',
    'DEFAULT_GRID_ROWS',
    'DEFAULT_LINEAR_SLOTS',
    'DESIGN_CANVAS_CSS_CLASS',
    'DESIGN_LAYOUT_CSS_CLASS',
    'DESIGN_PLACEHOLDER_CLASS',
    'DESIGN_PLACEHOLDER_CSS_CLASS',
    'DESIGN_ROOT_CSS_CLASS',
    'DRAGGING_CSS_CLASS',
    'Document',
    'DocumentParseError',
    'DocumentValidationError',
    'EDITOR_CSS_CLASSES',
    'EMPTY_NOTEBOOK_CSS_CLASS',
    'Item',
    'MULTI_ID_REF_PROPERTIES',
    'PANED_SLOT_NAMES',
    'PlaceholderMode',
    'REF_HOVER_CSS_CLASS',
    'ROOT_WIDGET_CSS_CLASS',
    'ROOT_WINDOW_CSS_CLASS',
    'SCHEMA_LIB',
    'SELECTED_CSS_CLASS',
    'SINGLE_ID_REF_PROPERTIES',
    'SlotTarget',
    'UnsupportedSchemaVersionError',
    'WIDGET_REF_PROPERTIES',
    'WINDOW_CLASSES',
    'clone_subtree',
    'get_container_spec',
    'is_auxiliary_slot',
    'is_container',
    'is_content_slot',
    'is_free_positioned',
    'is_notebook_tab',
    'is_ordered_container',
    'normalize_styles',
    'resolve_ids_and_remap',
    'sanitize_layout_for_target',
]

SELECTED_CSS_CLASS: str = 'design-selected'
DRAGGING_CSS_CLASS: str = 'design-dragging'
DESIGN_ROOT_CSS_CLASS: str = 'design-root'
ROOT_WINDOW_CSS_CLASS: str = 'root-window'
ROOT_WIDGET_CSS_CLASS: str = 'root-widget'
DESIGN_CANVAS_CSS_CLASS: str = 'design-canvas'
DESIGN_LAYOUT_CSS_CLASS: str = 'design-layout'
DESIGN_PLACEHOLDER_CSS_CLASS: str = 'design-placeholder'
DESIGN_PLACEHOLDER_CLASS: str = 'DesignPlaceholder'
EMPTY_NOTEBOOK_CSS_CLASS: str = 'design-empty-notebook'
REF_HOVER_CSS_CLASS: str = 'design-ref-hover'

DEFAULT_LINEAR_SLOTS: int = 3
DEFAULT_GRID_ROWS: int = 3
DEFAULT_GRID_COLUMNS: int = 3
PANED_SLOT_NAMES: tuple[str, str] = ('start-child', 'end-child')

_GRID_LAYOUT_KEYS: frozenset[str] = frozenset({'column', 'row', 'column-span', 'row-span'})
_UNSET: object = object()

EDITOR_CSS_CLASSES: frozenset[str] = frozenset({
    SELECTED_CSS_CLASS,
    DRAGGING_CSS_CLASS,
    DESIGN_ROOT_CSS_CLASS,
    ROOT_WINDOW_CSS_CLASS,
    ROOT_WIDGET_CSS_CLASS,
    DESIGN_CANVAS_CSS_CLASS,
    DESIGN_LAYOUT_CSS_CLASS,
    DESIGN_PLACEHOLDER_CSS_CLASS,
    EMPTY_NOTEBOOK_CSS_CLASS,
    REF_HOVER_CSS_CLASS,
})


def normalize_styles(styles: Sequence[str]) -> list[str]:
    """Strip, filter out empties and :data:`EDITOR_CSS_CLASSES`, and deduplicate in order.

    :param styles: Incoming CSS class names.
    :returns: Normalized, insertion-order-preserving list of user CSS classes.
    """
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in styles:
        token = str(raw).strip()
        if not token or token in EDITOR_CSS_CLASSES or token in seen:
            continue
        seen.add(token)
        normalized.append(token)
    return normalized

_BlueprintRunner = Callable[[Sequence[str], bytes | None], bytes]

WINDOW_CLASSES: frozenset[str] = frozenset({
    'GtkWindow',
    'GtkApplicationWindow',
    'AdwWindow',
    'AdwApplicationWindow',
})
_WINDOW_CLASSES = WINDOW_CLASSES


class DocumentParseError(ValueError):
    """Raised when GTK 4 ``.ui`` XML cannot be parsed as a valid GtkDM Display."""


class DocumentValidationError(ValueError):
    """Raised when a :class:`Document` fails canonical save-time validation."""


class BlueprintError(RuntimeError):
    """Raised when ``blueprint-compiler`` is missing or fails during ``.blp`` I/O."""


class PlaceholderMode(StrEnum):
    """Editor placeholder synthesis mode for a registered container widget class."""

    NONE = 'none'
    SINGLE = 'single'
    PANED = 'paned'
    LINEAR = 'linear'
    GRID = 'grid'
    PROPERTY_CHILD = 'property-child'


@dataclass(frozen=True)
class SlotTarget:
    """Identifies a specific unoccupied container slot targeted for widget insertion.

    :param parent_uuid: Parent container's internal ``__<hex>`` UUID.
    :param slot_kind: Container :class:`PlaceholderMode` owning this slot.
    :param child_name: Named slot identifier (e.g. ``'start-child'`` or ``'end-child'``).
    :param is_property_child: Whether the slot wraps its child in ``<property name="...">``.
    :param grid_column: 0-based ``GtkGrid`` column index, if applicable.
    :param grid_row: 0-based ``GtkGrid`` row index, if applicable.
    """

    parent_uuid: str
    slot_kind: PlaceholderMode
    child_name: str | None = None
    is_property_child: bool = False
    grid_column: int | None = None
    grid_row: int | None = None


@dataclass(frozen=True)
class ContainerSpec:
    """Layout and child-capacity metadata for a GTK/GtkDM container widget class.

    :param free_positioned: Whether children are placed via ``Layout``/``GtkFixed`` coordinates.
    :param max_children: Maximum number of unnamed children, or ``None`` if unbounded.
    :param ordered: Whether child order in ``parent.children`` governs layout/presentation order.
    :param placeholder_mode: Editor-only placeholder synthesis strategy for unoccupied slots.
    """

    free_positioned: bool = False
    max_children: int | None = None
    ordered: bool = False
    placeholder_mode: PlaceholderMode = PlaceholderMode.NONE


CONTAINER_SPECS: dict[str, ContainerSpec] = {
    # Free-positioned multi-child containers
    'Layout': ContainerSpec(free_positioned=True, max_children=None, placeholder_mode=PlaceholderMode.NONE),
    'GtkFixed': ContainerSpec(free_positioned=True, max_children=None, placeholder_mode=PlaceholderMode.NONE),
    # Layout-managed multi-child containers
    'GtkBox': ContainerSpec(free_positioned=False, max_children=None, ordered=True, placeholder_mode=PlaceholderMode.LINEAR),
    'GtkGrid': ContainerSpec(free_positioned=False, max_children=None, placeholder_mode=PlaceholderMode.GRID),
    'GtkNotebook': ContainerSpec(free_positioned=False, max_children=None, ordered=True, placeholder_mode=PlaceholderMode.NONE),
    'GtkOverlay': ContainerSpec(free_positioned=False, max_children=None, ordered=True, placeholder_mode=PlaceholderMode.NONE),
    'DisplayMenu': ContainerSpec(free_positioned=False, max_children=None, ordered=True, placeholder_mode=PlaceholderMode.NONE),
    'GtkPopover': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.NONE),
    # Two-child containers
    'GtkPaned': ContainerSpec(free_positioned=False, max_children=2, placeholder_mode=PlaceholderMode.PANED),
    # Single-child containers
    'GtkWindow': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkApplicationWindow': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'AdwWindow': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'AdwApplicationWindow': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkFrame': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkScrolledWindow': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkExpander': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkViewport': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
    'GtkNotebookPage': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.PROPERTY_CHILD),
    'AdwBin': ContainerSpec(free_positioned=False, max_children=1, placeholder_mode=PlaceholderMode.SINGLE),
}


def get_container_spec(object_class: str) -> ContainerSpec | None:
    """Return the :class:`ContainerSpec` for ``object_class``, or ``None`` if not a container.

    :param object_class: GTK or GtkDM GType class name.
    :returns: Matching :class:`ContainerSpec`, or ``None``.
    """
    return CONTAINER_SPECS.get(object_class)


def is_container(object_class: str) -> bool:
    """Return ``True`` if ``object_class`` is a registered container class.

    :param object_class: GTK or GtkDM GType class name.
    :returns: Whether ``object_class`` accepts child widgets.
    """
    return object_class in CONTAINER_SPECS


def is_free_positioned(object_class: str) -> bool:
    """Return ``True`` if ``object_class`` supports free ``(x, y)`` child placement.

    :param object_class: GTK or GtkDM GType class name.
    :returns: Whether children use ``translate(x, y)`` layout transforms.
    """
    spec = CONTAINER_SPECS.get(object_class)
    return bool(spec and spec.free_positioned)


def is_ordered_container(object_class: str) -> bool:
    """Return ``True`` if ``object_class`` is an ordered multi-child container.

    :param object_class: GTK or GtkDM GType class name.
    :returns: Whether unnamed child order in ``parent.children`` governs layout order.
    """
    spec = CONTAINER_SPECS.get(object_class)
    return bool(spec and spec.ordered)


def is_notebook_tab(item: Item) -> bool:
    """Return ``True`` if ``item`` is a ``GtkNotebookPage`` ``<property name="tab">`` widget.

    :param item: Item node to inspect.
    :returns: Whether ``item`` serves as a notebook page tab widget.
    """
    return (
        item.parent is not None
        and item.parent.object_class == 'GtkNotebookPage'
        and item.is_property_child
        and item.child_name == 'tab'
    )


def is_content_slot(item: Item) -> bool:
    """Return ``True`` if ``item`` occupies a promotable/reparentable content slot.

    Covers unnamed ``<child>`` entries, ``GtkPaned`` ``start-child``/``end-child``
    property slots, ``<property name="child">`` content slots (including
    ``GtkNotebookPage``), and ``GtkOverlay`` ``<child type="overlay">``. Excludes
    top-level objects, ``GtkNotebookPage`` wrappers, and auxiliary named slots.

    :param item: Item node to inspect.
    :returns: Whether ``item`` occupies a content slot.
    """
    if item.parent is None or item.object_class == 'GtkNotebookPage':
        return False
    if item.child_name is None:
        return not item.is_property_child
    if (
        item.parent.object_class == 'GtkPaned'
        and item.is_property_child
        and item.child_name in PANED_SLOT_NAMES
    ):
        return True
    if item.is_property_child and item.child_name == 'child':
        return True
    if (
        item.parent.object_class == 'GtkOverlay'
        and not item.is_property_child
        and item.child_name == 'overlay'
    ):
        return True
    return False


def is_auxiliary_slot(item: Item) -> bool:
    """Return ``True`` if ``item`` occupies a non-content auxiliary named slot.

    Examples include ``<child type="label">``, ``<property name="label-widget">``,
    ``<child type="titlebar">``, and ``GtkNotebookPage`` ``<property name="tab">``.

    :param item: Item node to inspect.
    :returns: Whether ``item`` is an auxiliary slot child.
    """
    return (
        item.parent is not None
        and item.object_class != 'GtkNotebookPage'
        and not is_content_slot(item)
    )


def sanitize_layout_for_target(item: Item, target_parent_class: str | None) -> None:
    """Strip ``<layout>`` keys on ``item`` that are incompatible with ``target_parent_class``.

    Free-positioned targets (``Layout``, ``GtkFixed``) keep only ``'transform'``.
    ``GtkGrid`` keeps only ``'column'``, ``'row'``, ``'column-span'``, and ``'row-span'``.
    All other containers and top-level objects (``None``) clear ``item.layout``.
    Only ``item.layout`` is modified; descendant layouts are preserved.

    :param item: Detached or moved root :class:`Item` whose parent kind changed.
    :param target_parent_class: Destination container class name, or ``None`` for top-level.
    """
    if target_parent_class is None:
        item.layout.clear()
        return
    if is_free_positioned(target_parent_class):
        if 'transform' in item.layout:
            transform = item.layout['transform']
            item.layout.clear()
            item.layout['transform'] = transform
        else:
            item.layout.clear()
        return
    if target_parent_class == 'GtkGrid':
        for key in list(item.layout):
            if key not in _GRID_LAYOUT_KEYS:
                item.layout.pop(key, None)
        return
    item.layout.clear()


def _new_uuid() -> str:
    """Generate a new immutable internal ``__<hex>`` registry UUID."""
    return f'__{uuid.uuid4().hex}'


def _default_blueprint_runner(args: Sequence[str], input_bytes: bytes | None = None) -> bytes:
    """Invoke the system ``blueprint-compiler`` CLI and return stdout bytes."""
    completed = subprocess.run(
        ['blueprint-compiler', *args],
        input=input_bytes,
        capture_output=True,
        check=True,
    )
    return completed.stdout


def _invoke_blueprint(
    args: Sequence[str],
    *,
    input_bytes: bytes | None = None,
    runner: _BlueprintRunner | None = None,
) -> bytes:
    """Run ``blueprint-compiler`` via ``runner`` and translate CLI errors to :class:`BlueprintError`."""
    active_runner = _default_blueprint_runner if runner is None else runner
    try:
        return active_runner(args, input_bytes)
    except FileNotFoundError as exc:
        raise BlueprintError(
            'blueprint-compiler was not found on PATH; install blueprint-compiler to use .blp files.'
        ) from exc
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or b'').decode('utf-8', errors='replace').strip()
        detail = stderr or f'exit status {exc.returncode}'
        raise BlueprintError(f'blueprint-compiler failed: {detail}') from exc


def _unnamed_child_count(parent: Item) -> int:
    """Count unnamed children (``child.child_name is None``) of ``parent``."""
    return sum(1 for child in parent.children if child.child_name is None)


def _property_child(parent: Item, prop_name: str) -> Item | None:
    """Return the direct ``<property name="...">`` child of ``parent``, or ``None``."""
    for child in parent.children:
        if child.is_property_child and child.child_name == prop_name:
            return child
    return None


def _notebook_page_display_label(page: Item, fallback_index: int = 1) -> str:
    """Derive a user-readable label for a ``GtkNotebookPage`` item."""
    tab = _property_child(page, 'tab')
    if tab is not None:
        tab_text = tab.properties.get('label', '').strip()
        if tab_text:
            return tab_text
    prop_label = page.properties.get('tab-label', '').strip()
    if prop_label:
        return prop_label
    if page.id:
        return page.id
    return f'Page {fallback_index}'


def _occupied_paned_slots(parent: Item) -> set[str]:
    """Return the set of occupied ``GtkPaned`` named child slots on ``parent``."""
    return {child.child_name for child in parent.children if child.child_name in PANED_SLOT_NAMES}


def _parse_nonneg_int(raw: str | None, default: int) -> int:
    """Parse a non-negative integer layout attribute, falling back to ``default``."""
    if raw is None:
        return default
    try:
        parsed = int(raw)
        return parsed if parsed >= 0 else default
    except ValueError:
        return default


def _grid_occupied_cells(parent: Item) -> set[tuple[int, int]]:
    """Compute occupied ``(col, row)`` cells for unnamed children of a ``GtkGrid``."""
    occupied: set[tuple[int, int]] = set()
    for child in parent.children:
        if child.child_name is not None:
            continue
        col = _parse_nonneg_int(child.layout.get('column'), 0)
        row = _parse_nonneg_int(child.layout.get('row'), 0)
        col_span = max(1, _parse_nonneg_int(child.layout.get('column-span'), 1))
        row_span = max(1, _parse_nonneg_int(child.layout.get('row-span'), 1))
        for c in range(col, col + col_span):
            for r in range(row, row + row_span):
                occupied.add((c, r))
    return occupied


def _grid_occupied_bounds(parent: Item) -> tuple[int, int]:
    """Return ``(columns, rows)`` bounding box of occupied cells, or ``(0, 0)`` if empty."""
    occupied = _grid_occupied_cells(parent)
    if not occupied:
        return (0, 0)
    max_col = max(c for c, _r in occupied)
    max_row = max(r for _c, r in occupied)
    return (max_col + 1, max_row + 1)


def _has_container_capacity(item: Item) -> bool:
    """Return ``True`` if ``item`` is a registered container with remaining child capacity."""
    spec = CONTAINER_SPECS.get(item.object_class)
    if spec is None:
        return False
    if spec.placeholder_mode is PlaceholderMode.PANED:
        return len(_occupied_paned_slots(item)) < len(PANED_SLOT_NAMES)
    if spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
        return _property_child(item, 'child') is None
    if spec.max_children is None:
        return True
    return _unnamed_child_count(item) < spec.max_children


def _parse_object_element(
    element: ElementTree.Element,
    *,
    parent: Item | None = None,
    is_property_child: bool = False,
    child_name: str | None = None,
) -> Item:
    """Recursively parse an ``<object>`` element into an :class:`Item` subtree."""
    object_class = element.get('class')
    if not object_class:
        raise DocumentParseError('<object> element is missing required "class" attribute')

    item = Item(
        uuid=_new_uuid(),
        object_class=object_class,
        id=element.get('id') or '',
        parent=parent,
        is_property_child=is_property_child,
        child_name=child_name,
    )

    for sub in element:
        if sub.tag == 'property':
            nested_obj = sub.find('./object')
            prop_name = sub.get('name')
            if nested_obj is not None:
                child_item = _parse_object_element(
                    nested_obj,
                    parent=item,
                    is_property_child=True,
                    child_name=prop_name,
                )
                item.children.append(child_item)
            elif prop_name is not None:
                item.properties[prop_name] = '' if sub.text is None else sub.text
                extra_attrs = {k: v for k, v in sub.attrib.items() if k != 'name'}
                if extra_attrs:
                    item.property_attrs[prop_name] = extra_attrs
        elif sub.tag == 'child':
            child_obj = sub.find('./object')
            if child_obj is not None:
                child_item = _parse_object_element(
                    child_obj,
                    parent=item,
                    is_property_child=False,
                    child_name=sub.get('type'),
                )
                item.children.append(child_item)
        elif sub.tag == 'layout':
            for lprop in sub.findall('./property'):
                lname = lprop.get('name')
                if lname is not None:
                    item.layout[lname] = '' if lprop.text is None else lprop.text
        elif sub.tag == 'style':
            for cls_el in sub.findall('./class'):
                cls_name = cls_el.get('name')
                if cls_name:
                    item.styles.append(cls_name)
        elif sub.tag == 'signal':
            item.signals.append(dict(sub.attrib))
        elif sub.tag == 'widgets':
            raw_ids: list[str] = list(item.size_group_widgets)
            for widget_el in sub.findall('./widget'):
                wname = widget_el.get('name')
                if wname is not None:
                    raw_ids.append(wname)
            item.size_group_widgets = _dedup_preserve_order(raw_ids)

    return item


class _XmlEmitMode(Enum):
    """Serialization mode for :func:`_emit_item_xml`."""

    CANONICAL = auto()
    CANVAS_DESCENDANT = auto()
    CANVAS_SIBLING = auto()


def _emit_children_xml(
    obj_el: ElementTree.Element,
    children: Sequence[Item],
    *,
    mode: _XmlEmitMode,
    skip_named: bool = False,
    doc: Document | None = None,
    canvas_id_map: dict[str, str] | None = None,
    id_to_item: dict[str, Item] | None = None,
    is_widget: Callable[[str], bool] | None = None,
) -> None:
    """Serialize ``children`` under ``obj_el`` preserving property/child wrapper tags."""
    for child in children:
        if skip_named and child.child_name:
            continue
        if child.is_property_child:
            wrapper_attrs = {'name': child.child_name} if child.child_name else {}
            wrapper_el = ElementTree.SubElement(obj_el, 'property', wrapper_attrs)
        else:
            wrapper_attrs = {'type': child.child_name} if child.child_name else {}
            wrapper_el = ElementTree.SubElement(obj_el, 'child', wrapper_attrs)
        _emit_item_xml(
            wrapper_el,
            child,
            mode=mode,
            doc=doc,
            canvas_id_map=canvas_id_map,
            id_to_item=id_to_item,
            is_widget=is_widget,
        )


def _emit_placeholder_xml(
    parent_el: ElementTree.Element,
    *,
    parent_uuid: str,
    slot_kind: PlaceholderMode,
    child_name: str | None = None,
    is_property_child: bool = False,
    grid_column: int | None = None,
    grid_row: int | None = None,
) -> None:
    """Emit one editor-only ``DesignPlaceholder`` child under ``parent_el``."""
    if is_property_child:
        wrapper_attrs = {'name': child_name} if child_name else {}
        wrapper_el = ElementTree.SubElement(parent_el, 'property', wrapper_attrs)
    else:
        wrapper_attrs = {'type': child_name} if child_name else {}
        wrapper_el = ElementTree.SubElement(parent_el, 'child', wrapper_attrs)

    ph_el = ElementTree.SubElement(wrapper_el, 'object', {'class': DESIGN_PLACEHOLDER_CLASS})
    ElementTree.SubElement(ph_el, 'property', {'name': 'parent-uuid'}).text = parent_uuid
    ElementTree.SubElement(ph_el, 'property', {'name': 'slot-kind'}).text = slot_kind.value
    if child_name:
        ElementTree.SubElement(ph_el, 'property', {'name': 'slot-name'}).text = child_name
    if grid_column is not None:
        ElementTree.SubElement(ph_el, 'property', {'name': 'grid-column'}).text = str(grid_column)
    if grid_row is not None:
        ElementTree.SubElement(ph_el, 'property', {'name': 'grid-row'}).text = str(grid_row)

    style_el = ElementTree.SubElement(ph_el, 'style')
    ElementTree.SubElement(style_el, 'class', {'name': DESIGN_PLACEHOLDER_CSS_CLASS})

    if grid_column is not None and grid_row is not None:
        layout_el = ElementTree.SubElement(ph_el, 'layout')
        ElementTree.SubElement(layout_el, 'property', {'name': 'column'}).text = str(grid_column)
        ElementTree.SubElement(layout_el, 'property', {'name': 'row'}).text = str(grid_row)


def _emit_container_placeholders_xml(
    obj_el: ElementTree.Element,
    item: Item,
    doc: Document | None,
) -> None:
    """Emit editor-only placeholders for unoccupied slots of ``item`` on canvas export.

    For :attr:`PlaceholderMode.PROPERTY_CHILD` (``GtkNotebookPage``), emits a
    ``<property name="child">`` ``DesignPlaceholder`` whenever no ``child`` item is
    present. In GTK 4.24.2, a ``GtkNotebookPage`` missing ``<property name="child">``
    crashes ``Gtk.Builder`` with ``SIGSEGV``; projecting a placeholder prevents this
    while leaving canonical ``to_xml()`` untouched.
    """
    spec = CONTAINER_SPECS.get(item.object_class)
    if spec is None or spec.placeholder_mode is PlaceholderMode.NONE:
        return

    mode = spec.placeholder_mode
    if mode is PlaceholderMode.SINGLE:
        if _unnamed_child_count(item) == 0:
            _emit_placeholder_xml(obj_el, parent_uuid=item.uuid, slot_kind=mode)
    elif mode is PlaceholderMode.PROPERTY_CHILD:
        if _property_child(item, 'child') is None:
            _emit_placeholder_xml(
                obj_el,
                parent_uuid=item.uuid,
                slot_kind=mode,
                child_name='child',
                is_property_child=True,
            )
    elif mode is PlaceholderMode.PANED:
        occupied = _occupied_paned_slots(item)
        for slot_name in PANED_SLOT_NAMES:
            if slot_name not in occupied:
                _emit_placeholder_xml(
                    obj_el,
                    parent_uuid=item.uuid,
                    slot_kind=mode,
                    child_name=slot_name,
                    is_property_child=True,
                )
    elif mode is PlaceholderMode.LINEAR:
        total_slots = (
            doc.get_linear_slots(item.uuid)
            if doc is not None
            else max(DEFAULT_LINEAR_SLOTS, _unnamed_child_count(item))
        )
        trailing = max(0, total_slots - _unnamed_child_count(item))
        for _ in range(trailing):
            _emit_placeholder_xml(obj_el, parent_uuid=item.uuid, slot_kind=mode)
    elif mode is PlaceholderMode.GRID:
        if doc is not None:
            cols, rows = doc.get_grid_dimensions(item.uuid)
        else:
            occ_cols, occ_rows = _grid_occupied_bounds(item)
            cols = occ_cols or DEFAULT_GRID_COLUMNS
            rows = occ_rows or DEFAULT_GRID_ROWS
        occupied = _grid_occupied_cells(item)
        for r in range(rows):
            for c in range(cols):
                if (c, r) not in occupied:
                    _emit_placeholder_xml(
                        obj_el,
                        parent_uuid=item.uuid,
                        slot_kind=mode,
                        grid_column=c,
                        grid_row=r,
                    )


def _emit_style_and_layout_xml(obj_el: ElementTree.Element, item: Item) -> None:
    """Serialize optional ``<style>`` and ``<layout>`` blocks under ``obj_el``."""
    if item.styles:
        style_el = ElementTree.SubElement(obj_el, 'style')
        for cls_name in item.styles:
            ElementTree.SubElement(style_el, 'class', {'name': cls_name})
    if item.layout:
        layout_el = ElementTree.SubElement(obj_el, 'layout')
        for prop_name, value in item.layout.items():
            lprop_el = ElementTree.SubElement(layout_el, 'property', {'name': prop_name})
            lprop_el.text = value


def _emit_canvas_root_xml(
    parent_el: ElementTree.Element,
    item: Item,
    root_class: str,
    *,
    doc: Document | None = None,
    canvas_id_map: dict[str, str] | None = None,
    id_to_item: dict[str, Item] | None = None,
    is_widget: Callable[[str], bool] | None = None,
) -> None:
    """Serialize :attr:`Document.root` as a mimic canvas root without mutating ``item``."""
    obj_el = ElementTree.SubElement(parent_el, 'object', {'class': root_class, 'id': item.uuid})
    prop_el = ElementTree.SubElement(obj_el, 'property', {'name': 'type_name'})
    prop_el.text = item.object_class
    _emit_style_and_layout_xml(obj_el, item)
    _emit_children_xml(
        obj_el,
        item.children,
        mode=_XmlEmitMode.CANVAS_DESCENDANT,
        skip_named=True,
        doc=doc,
        canvas_id_map=canvas_id_map,
        id_to_item=id_to_item,
        is_widget=is_widget,
    )
    _emit_container_placeholders_xml(obj_el, item, doc)


def _emit_item_xml(
    parent_el: ElementTree.Element,
    item: Item,
    *,
    mode: _XmlEmitMode = _XmlEmitMode.CANONICAL,
    doc: Document | None = None,
    canvas_id_map: dict[str, str] | None = None,
    id_to_item: dict[str, Item] | None = None,
    is_widget: Callable[[str], bool] | None = None,
) -> None:
    """Serialize ``item`` under ``parent_el`` in canonical XML order."""
    if mode is _XmlEmitMode.CANVAS_DESCENDANT:
        attrs: dict[str, str] = {'class': item.object_class, 'id': item.uuid}
    elif mode is _XmlEmitMode.CANVAS_SIBLING:
        attrs = {'class': item.object_class, 'id': item.id or item.uuid}
    else:
        attrs = {'class': item.object_class}
        if item.id:
            attrs['id'] = item.id

    obj_el = ElementTree.SubElement(parent_el, 'object', attrs)

    # 1. Scalar <property> elements
    for prop_name, value in item.properties.items():
        if (
            mode is not _XmlEmitMode.CANONICAL
            and canvas_id_map is not None
            and prop_name.replace('_', '-') in SINGLE_ID_REF_PROPERTIES
        ):
            ref = value.strip()
            if not ref or (item.id and ref == item.id) or ref not in canvas_id_map:
                continue
            prop_attrs = {'name': prop_name}
            extra = item.property_attrs.get(prop_name)
            if extra:
                prop_attrs.update(extra)
            prop_el = ElementTree.SubElement(obj_el, 'property', prop_attrs)
            prop_el.text = canvas_id_map[ref]
            continue

        prop_attrs = {'name': prop_name}
        extra = item.property_attrs.get(prop_name)
        if extra:
            prop_attrs.update(extra)
        prop_el = ElementTree.SubElement(obj_el, 'property', prop_attrs)
        prop_el.text = value

    # 1b. Canonical <widgets> block (GtkSizeGroup), emitted immediately after <property>
    if item.size_group_widgets:
        if mode is _XmlEmitMode.CANONICAL:
            emitted_widget_ids = _dedup_preserve_order(item.size_group_widgets)
        else:
            emitted_widget_ids = []
            seen_mapped: set[str] = set()
            for raw_wid in item.size_group_widgets:
                ref = str(raw_wid).strip()
                if not ref:
                    continue
                if item.id and ref == item.id:
                    continue
                if canvas_id_map is not None:
                    if ref not in canvas_id_map:
                        continue
                    if is_widget is not None and id_to_item is not None:
                        target_item = id_to_item.get(ref)
                        if target_item is not None and not is_widget(target_item.object_class):
                            continue
                    mapped = canvas_id_map[ref]
                else:
                    mapped = ref
                if mapped not in seen_mapped:
                    seen_mapped.add(mapped)
                    emitted_widget_ids.append(mapped)
        if emitted_widget_ids:
            widgets_el = ElementTree.SubElement(obj_el, 'widgets')
            for wid in emitted_widget_ids:
                ElementTree.SubElement(widgets_el, 'widget', {'name': wid})

    # 2. <style> and 3. <layout>
    _emit_style_and_layout_xml(obj_el, item)

    # 4. Children in item.children order
    _emit_children_xml(
        obj_el,
        item.children,
        mode=mode,
        doc=doc,
        canvas_id_map=canvas_id_map,
        id_to_item=id_to_item,
        is_widget=is_widget,
    )

    # 4b. Editor-only placeholders (canvas projection only, never canonical export)
    if mode is not _XmlEmitMode.CANONICAL:
        _emit_container_placeholders_xml(obj_el, item, doc)

    # 5. <signal> elements (omitted on canvas export)
    if mode is _XmlEmitMode.CANONICAL:
        for sig in item.signals:
            ElementTree.SubElement(obj_el, 'signal', dict(sig))


def _build_interface_element(requires: dict[str, str]) -> ElementTree.Element:
    """Create an ``<interface>`` element populated with ``<requires>`` children."""
    interface = ElementTree.Element('interface')
    for lib, version in requires.items():
        ElementTree.SubElement(interface, 'requires', {'lib': lib, 'version': version})
    return interface


def _format_xml_tree(tree: ElementTree.ElementTree) -> str:
    """Format an indented XML tree with the canonical UTF-8 XML declaration."""
    body = ElementTree.tostring(
        tree.getroot(),
        encoding='unicode',
        method='xml',
        xml_declaration=False,
        short_empty_elements=True,
    )
    return f'<?xml version="1.0" encoding="UTF-8"?>\n{body}\n'


def _insert_child_at(parent: Item, item: Item, index: int | None) -> None:
    """Insert ``item`` into ``parent.children`` at clamped ``index`` (or append)."""
    if index is None or index < 0 or index >= len(parent.children):
        parent.children.append(item)
    else:
        parent.children.insert(index, item)


@dataclass
class Item:
    """Pure-Python node representing an ``<object>`` element in a Display tree.

    :param uuid: Immutable internal ``__<hex>`` registry identifier.
    :param object_class: GTK or GtkDM GType class name.
    :param id: User-facing XML ``id`` attribute (empty string if unset).
    :param parent: Parent :class:`Item`, or ``None`` for top-level objects.
    :param is_property_child: ``True`` if wrapped in ``<property name="...">``.
    :param child_name: Property name or ``<child type="...">`` slot name.
    :param properties: Scalar XML properties (``{macro}`` tokens preserved verbatim).
    :param property_attrs: Non-``name`` XML attributes on scalar properties.
    :param layout: ``<layout><property>`` key-value entries.
    :param styles: CSS style class names from ``<style><class>``.
    :param signals: Raw ``<signal>`` attribute dicts preserved on save.
    :param size_group_widgets: Ordered member widget XML IDs from ``GtkSizeGroup`` ``<widgets>``.
    :param children: Ordered list of child :class:`Item` nodes.
    """

    uuid: str
    object_class: str
    id: str = ''
    parent: Item | None = field(default=None, repr=False, compare=False)
    is_property_child: bool = False
    child_name: str | None = None
    properties: dict[str, str] = field(default_factory=dict)
    property_attrs: dict[str, dict[str, str]] = field(default_factory=dict)
    layout: dict[str, str] = field(default_factory=dict)
    styles: list[str] = field(default_factory=list)
    signals: list[dict[str, str]] = field(default_factory=list)
    size_group_widgets: list[str] = field(default_factory=list)
    children: list[Item] = field(default_factory=list)


class Document:
    """Pure-Python Display document owning top-level objects, registry, I/O, and undo stack.

    :param objects: Initial top-level :class:`Item` objects in XML order.
    :param requires: Mapping of ``<requires lib="..." version="..."/>`` entries.
    :param path: Filesystem path associated with this document, if any.
    :param schema_version: Active GtkDM schema version stamped on save.
    :param source_schema_version: Schema version parsed from input before any on-load migration.
    :param migrated: ``True`` if an older or unversioned document was migrated on load.
    """

    def __init__(
        self,
        *,
        objects: list[Item] | None = None,
        requires: dict[str, str] | None = None,
        path: Path | None = None,
        schema_version: int = CURRENT_SCHEMA_VERSION,
        source_schema_version: int | None = None,
        migrated: bool = False,
    ) -> None:
        formatted_version = format_schema_version(schema_version)
        self.schema_version: int = schema_version
        self.source_schema_version: int = (
            schema_version if source_schema_version is None else source_schema_version
        )
        self.migrated: bool = migrated
        self.requires: dict[str, str] = dict(requires) if requires is not None else {}
        self.requires[SCHEMA_LIB] = formatted_version
        self.objects: list[Item] = []
        self.registry: dict[str, Item] = {}
        self.path: Path | None = Path(path).resolve() if path is not None else None
        self.commands: CommandStack = CommandStack()
        self._editor_slots: dict[str, int] = {}
        self._editor_grid_dims: dict[str, tuple[int, int]] = {}

        if objects:
            for obj in objects:
                self._validate_subtree_for_register(obj)
                self.objects.append(obj)
                self._register_subtree(obj)
                self._init_editor_slots_for_subtree(obj)

    @property
    def root(self) -> Item:
        """Primary Display root :class:`Item` (window class when multi-root, else ``objects[0]``)."""
        if not self.objects:
            raise ValueError('Document contains no top-level objects')
        if len(self.objects) > 1:
            for obj in self.objects:
                if obj.object_class in _WINDOW_CLASSES:
                    return obj
        return self.objects[0]

    @classmethod
    def new_empty(cls, root_class: str = 'GtkWindow', child_class: str = 'Layout') -> Document:
        """Create a new empty GTK 4 Display document containing a root window and container.

        :param root_class: Top-level window class (default ``'GtkWindow'``).
        :param child_class: Initial container class inside the window (default ``'Layout'``).
        :returns: Newly constructed pure-Python :class:`Document`.
        """
        root_item = Item(
            uuid=_new_uuid(),
            object_class=root_class,
            id='',
            properties={
                'title': 'New Display',
                'default-width': '600',
                'default-height': '400',
            },
        )
        child_item = Item(
            uuid=_new_uuid(),
            object_class=child_class,
            id='layout1',
            parent=root_item,
        )
        root_item.children.append(child_item)
        return cls(objects=[root_item], requires={'gtk': '4.0'})

    @classmethod
    def from_xml_string(cls, data: str) -> Document:
        """Parse a ``.ui`` XML string into a validated :class:`Document`, migrating older schemas in memory.

        Unversioned or older documents (``source_schema_version < CURRENT_SCHEMA_VERSION``)
        are migrated in memory via :func:`~gtkdm.migrations.migrate_tree` and stamped with
        :data:`CURRENT_SCHEMA_VERSION` on save. Documents declaring a newer schema version
        raise :class:`UnsupportedSchemaVersionError`.

        :param data: GtkBuilder ``.ui`` XML text.
        :returns: Parsed (and if needed, migrated) :class:`Document`.
        :raises DocumentParseError: If XML is malformed, not ``<interface>``, uses ``<template>``,
            has a malformed GtkDM schema version, or has no objects.
        :raises UnsupportedSchemaVersionError: If the document's GtkDM schema version is newer than
            :data:`CURRENT_SCHEMA_VERSION`.
        :raises ValueError: If duplicate non-empty XML ``id`` values are present.
        """
        try:
            root_el = ElementTree.fromstring(data)
        except ElementTree.ParseError as exc:
            raise DocumentParseError(f'Malformed XML: {exc}') from exc

        if root_el.tag != 'interface':
            raise DocumentParseError(f'Expected <interface> root element, got <{root_el.tag}>')

        if root_el.find('.//template') is not None:
            raise DocumentParseError('<template> elements are not supported in GtkDM Displays')

        if not root_el.findall('./object'):
            raise DocumentParseError('<interface> contains no top-level <object> elements')

        try:
            source_version = get_schema_version(root_el)
        except UnsupportedSchemaVersionError:
            raise
        except ValueError as exc:
            raise DocumentParseError(str(exc)) from exc

        if source_version > CURRENT_SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f'Document schema version {source_version} is newer than supported version {CURRENT_SCHEMA_VERSION}'
            )

        migrated = False
        if source_version < CURRENT_SCHEMA_VERSION:
            migrate_tree(ElementTree.ElementTree(root_el), target_version=CURRENT_SCHEMA_VERSION)
            migrated = True

        requires: dict[str, str] = {}
        for req in root_el.findall('./requires'):
            lib = req.get('lib')
            version = req.get('version')
            if lib is not None and version is not None:
                requires[lib] = version

        obj_elements = root_el.findall('./object')
        if not obj_elements:
            raise DocumentParseError('<interface> contains no top-level <object> elements')

        objects = [_parse_object_element(el) for el in obj_elements]
        return cls(
            objects=objects,
            requires=requires,
            schema_version=CURRENT_SCHEMA_VERSION,
            source_schema_version=source_version,
            migrated=migrated,
        )

    @classmethod
    def from_file(
        cls,
        path: Path | str,
        *,
        blueprint_runner: _BlueprintRunner | None = None,
    ) -> Document:
        """Load a Display from a ``.ui`` XML or ``.blp`` Blueprint file.

        :param path: Path to the ``.ui`` or ``.blp`` Display file.
        :param blueprint_runner: Optional callable overriding ``blueprint-compiler`` execution.
        :returns: Parsed :class:`Document` with :attr:`path` set to the resolved path.
        :raises FileNotFoundError: If ``path`` does not exist.
        :raises BlueprintError: If ``blueprint-compiler`` is missing or fails for a ``.blp`` file.
        :raises DocumentParseError: If the loaded XML is invalid.
        """
        resolved = Path(path).resolve()
        if not resolved.exists():
            raise FileNotFoundError(f'Display file not found: {resolved}')

        if resolved.suffix.lower() == '.blp':
            xml_bytes = _invoke_blueprint(['compile', str(resolved)], runner=blueprint_runner)
            xml_text = xml_bytes.decode('utf-8')
        else:
            xml_text = resolved.read_text(encoding='utf-8')

        doc = cls.from_xml_string(xml_text)
        doc.path = resolved
        return doc

    def _iter_subtree(self, item: Item):
        """Yield ``item`` and all descendants in pre-order."""
        yield item
        for child in item.children:
            yield from self._iter_subtree(child)

    def _validate_subtree_for_register(self, item: Item) -> None:
        """Validate UUID and non-empty XML ``id`` uniqueness before registering ``item``."""
        seen_uuids: set[str] = set()
        seen_ids: set[str] = set()
        existing_ids = {node.id for node in self.registry.values() if node.id}

        for node in self._iter_subtree(item):
            if node.uuid in self.registry or node.uuid in seen_uuids:
                raise ValueError(f'Duplicate item UUID: {node.uuid!r}')
            seen_uuids.add(node.uuid)
            if node.id:
                if node.id in existing_ids or node.id in seen_ids:
                    raise ValueError(f'Duplicate XML id: {node.id!r}')
                seen_ids.add(node.id)

    def _register_subtree(self, item: Item) -> None:
        """Register ``item`` and all descendants in :attr:`registry`."""
        for node in self._iter_subtree(item):
            self.registry[node.uuid] = node

    def _unregister_subtree(self, item: Item) -> None:
        """Remove ``item`` and all descendants from :attr:`registry`."""
        for node in self._iter_subtree(item):
            self.registry.pop(node.uuid, None)

    def _init_editor_slots_for_subtree(self, item: Item) -> None:
        """Initialize transient editor slot counts for ``LINEAR`` and ``GRID`` items in ``item``."""
        for node in self._iter_subtree(item):
            spec = CONTAINER_SPECS.get(node.object_class)
            if spec is None:
                continue
            if spec.placeholder_mode is PlaceholderMode.LINEAR and node.uuid not in self._editor_slots:
                count = _unnamed_child_count(node)
                self._editor_slots[node.uuid] = count if count > 0 else DEFAULT_LINEAR_SLOTS
            elif spec.placeholder_mode is PlaceholderMode.GRID and node.uuid not in self._editor_grid_dims:
                occ_cols, occ_rows = _grid_occupied_bounds(node)
                if occ_cols > 0 and occ_rows > 0:
                    self._editor_grid_dims[node.uuid] = (occ_cols, occ_rows)
                else:
                    self._editor_grid_dims[node.uuid] = (DEFAULT_GRID_COLUMNS, DEFAULT_GRID_ROWS)

    def _sync_parent_editor_bounds(self, parent: Item) -> None:
        """Auto-expand transient slot counts on ``parent`` when children exceed configured bounds."""
        spec = CONTAINER_SPECS.get(parent.object_class)
        if spec is None:
            return
        if spec.placeholder_mode is PlaceholderMode.LINEAR:
            count = _unnamed_child_count(parent)
            cur = self._editor_slots.get(parent.uuid, DEFAULT_LINEAR_SLOTS)
            if count > cur:
                self._editor_slots[parent.uuid] = count
        elif spec.placeholder_mode is PlaceholderMode.GRID:
            occ_cols, occ_rows = _grid_occupied_bounds(parent)
            cur_cols, cur_rows = self._editor_grid_dims.get(
                parent.uuid, (DEFAULT_GRID_COLUMNS, DEFAULT_GRID_ROWS)
            )
            if occ_cols > cur_cols or occ_rows > cur_rows:
                self._editor_grid_dims[parent.uuid] = (max(cur_cols, occ_cols), max(cur_rows, occ_rows))

    def snapshot_editor_bounds(self) -> tuple[dict[str, int], dict[str, tuple[int, int]]]:
        """Return a snapshot of transient linear-slot and grid-dimension bounds.

        :returns: Pair of ``(linear_slots, grid_dims)`` copies suitable for
            :meth:`restore_editor_bounds`.
        """
        return (dict(self._editor_slots), dict(self._editor_grid_dims))

    def restore_editor_bounds(
        self,
        snapshot: tuple[dict[str, int], dict[str, tuple[int, int]]],
    ) -> None:
        """Restore transient linear-slot and grid-dimension bounds from ``snapshot``.

        :param snapshot: Snapshot previously returned by :meth:`snapshot_editor_bounds`.
        """
        saved_slots, saved_grid_dims = snapshot
        self._editor_slots = dict(saved_slots)
        self._editor_grid_dims = dict(saved_grid_dims)

    def get_linear_slots(self, item_uuid: str) -> int:
        """Return configured editor slot count for a linear container (e.g. ``GtkBox``).

        :param item_uuid: Container item UUID.
        :returns: Effective slot count (at least the current unnamed child count).
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        count = _unnamed_child_count(item)
        if item_uuid not in self._editor_slots:
            self._editor_slots[item_uuid] = count if count > 0 else DEFAULT_LINEAR_SLOTS
        elif count > self._editor_slots[item_uuid]:
            self._editor_slots[item_uuid] = count
        return self._editor_slots[item_uuid]

    def set_linear_slots(self, item_uuid: str, slots: int) -> int:
        """Update transient editor slot count for a linear container, clamped to occupied children.

        :param item_uuid: Container item UUID.
        :param slots: Desired slot count.
        :returns: Clamped slot count stored for ``item_uuid``.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        min_slots = _unnamed_child_count(item)
        clamped = max(min_slots, max(0, int(slots)))
        self._editor_slots[item_uuid] = clamped
        return clamped

    def grid_occupied_cells(self, item_uuid: str) -> set[tuple[int, int]]:
        """Return the set of occupied ``(col, row)`` cells for a ``GtkGrid`` container.

        :param item_uuid: Grid container UUID.
        :returns: Set of ``(column, row)`` pairs covered by unnamed children and their spans.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        return _grid_occupied_cells(item)

    def grid_occupied_bounds(self, item_uuid: str) -> tuple[int, int]:
        """Return ``(columns, rows)`` bounding box of occupied cells, or ``(0, 0)`` if empty.

        :param item_uuid: Grid container UUID.
        :returns: Tuple of ``(min_columns, min_rows)``.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        return _grid_occupied_bounds(item)

    def get_grid_dimensions(self, item_uuid: str) -> tuple[int, int]:
        """Return configured editor ``(columns, rows)`` for a ``GtkGrid`` container.

        :param item_uuid: Grid container UUID.
        :returns: Tuple of ``(columns, rows)`` encompassing all occupied cells.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        occ_cols, occ_rows = _grid_occupied_bounds(item)
        if item_uuid not in self._editor_grid_dims:
            if occ_cols > 0 and occ_rows > 0:
                self._editor_grid_dims[item_uuid] = (occ_cols, occ_rows)
            else:
                self._editor_grid_dims[item_uuid] = (DEFAULT_GRID_COLUMNS, DEFAULT_GRID_ROWS)
        else:
            cfg_cols, cfg_rows = self._editor_grid_dims[item_uuid]
            if occ_cols > cfg_cols or occ_rows > cfg_rows:
                self._editor_grid_dims[item_uuid] = (max(cfg_cols, occ_cols), max(cfg_rows, occ_rows))
        return self._editor_grid_dims[item_uuid]

    def set_grid_dimensions(
        self,
        item_uuid: str,
        *,
        columns: int | None = None,
        rows: int | None = None,
    ) -> tuple[int, int]:
        """Update transient editor ``(columns, rows)`` for a ``GtkGrid``, clamped to occupied bounds.

        :param item_uuid: Grid container UUID.
        :param columns: Optional desired column count.
        :param rows: Optional desired row count.
        :returns: Clamped ``(columns, rows)`` tuple stored for ``item_uuid``.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        cur_cols, cur_rows = self.get_grid_dimensions(item_uuid)
        occ_cols, occ_rows = self.grid_occupied_bounds(item_uuid)
        new_cols = cur_cols if columns is None else max(1, occ_cols, int(columns))
        new_rows = cur_rows if rows is None else max(1, occ_rows, int(rows))
        self._editor_grid_dims[item_uuid] = (new_cols, new_rows)
        return (new_cols, new_rows)

    def next_unoccupied_grid_cell(self, item_uuid: str) -> tuple[int, int]:
        """Return the first unoccupied ``(column, row)`` cell in row-major order, expanding ``rows`` if full.

        :param item_uuid: Grid container UUID.
        :returns: Unoccupied ``(column, row)`` coordinates.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        return self.next_unoccupied_grid_footprint(item_uuid, col_span=1, row_span=1)

    def next_unoccupied_grid_footprint(
        self,
        grid_uuid: str,
        col_span: int = 1,
        row_span: int = 1,
    ) -> tuple[int, int]:
        """Return the first row-major ``(column, row)`` fitting ``col_span × row_span``.

        Expands ``columns`` if ``col_span`` exceeds the current column count, and expands
        ``rows`` if the footprint overflows or no current row has room.

        :param grid_uuid: Grid container UUID.
        :param col_span: Horizontal span in cells (clamped to ``>= 1``).
        :param row_span: Vertical span in cells (clamped to ``>= 1``).
        :returns: Unoccupied top-left ``(column, row)`` coordinates.
        :raises KeyError: If ``grid_uuid`` is unknown.
        """
        cs = max(1, int(col_span))
        rs = max(1, int(row_span))
        cols, rows = self.get_grid_dimensions(grid_uuid)
        if cs > cols:
            cols = cs
            self.set_grid_dimensions(grid_uuid, columns=cols)
        occupied = self.grid_occupied_cells(grid_uuid)
        for r in range(rows):
            for c in range(cols - cs + 1):
                if all(
                    (cc, rr) not in occupied
                    for rr in range(r, r + rs)
                    for cc in range(c, c + cs)
                ):
                    if r + rs > rows:
                        self.set_grid_dimensions(grid_uuid, rows=r + rs)
                    return (c, r)
        self.set_grid_dimensions(grid_uuid, rows=rows + rs)
        return (0, rows)

    def next_free_position(
        self,
        parent_uuid: str,
        source_layout: dict[str, str],
        *,
        snap: int = 8,
        step: int = 16,
    ) -> tuple[int, int]:
        """Compute a snapped, non-colliding ``(x, y)`` position inside a free-positioned parent.

        Starts at snapped ``(x + step, y + step)`` when ``'transform'`` is present in
        ``source_layout``, otherwise ``(0, 0)``. Steps by ``(+step, +step)`` while any
        unnamed sibling occupies that exact snapped coordinate.

        :param parent_uuid: Free-positioned container UUID.
        :param source_layout: Layout dictionary of the source item being duplicated/pasted.
        :param snap: Grid spacing in pixels.
        :param step: Collision-stepping offset in pixels per iteration.
        :returns: Snapped unoccupied ``(x, y)`` coordinate pair.
        :raises KeyError: If ``parent_uuid`` is unknown.
        """
        parent = self._require_item(parent_uuid, label='parent')
        effective_step = max(1, int(step))
        if 'transform' in source_layout:
            raw_x, raw_y = self.parse_translate(source_layout.get('transform'))
            sx = snap_coord(raw_x + effective_step, snap)
            sy = snap_coord(raw_y + effective_step, snap)
        else:
            sx, sy = (0, 0)

        occupied: set[tuple[int, int]] = set()
        for sibling in parent.children:
            if sibling.child_name is not None:
                continue
            if 'transform' in sibling.layout:
                ox, oy = self.parse_translate(sibling.layout.get('transform'))
            else:
                ox, oy = (0.0, 0.0)
            occupied.add((snap_coord(ox, snap), snap_coord(oy, snap)))

        while (sx, sy) in occupied:
            sx = snap_coord(sx + effective_step, snap)
            sy = snap_coord(sy + effective_step, snap)
        return (sx, sy)

    def first_free_paned_slot(self, parent_uuid: str) -> str | None:
        """Return the first unoccupied ``GtkPaned`` slot name, or ``None`` if full.

        :param parent_uuid: ``GtkPaned`` container UUID.
        :returns: ``'start-child'``, ``'end-child'``, or ``None``.
        :raises KeyError: If ``parent_uuid`` is unknown.
        """
        parent = self._require_item(parent_uuid, label='parent')
        occupied = _occupied_paned_slots(parent)
        for slot in PANED_SLOT_NAMES:
            if slot not in occupied:
                return slot
        return None

    def _check_container_accepts_child(
        self,
        parent: Item,
        *,
        incoming_child_name: str | None = None,
        incoming_class: str | None = None,
        moving_item: Item | None = None,
    ) -> None:
        """Verify ``parent`` is a registered container compatible with and having capacity for the child."""
        spec = CONTAINER_SPECS.get(parent.object_class)
        if spec is None:
            raise ValueError(f'{parent.object_class!r} is not a registered container')
        if parent.object_class == 'GtkNotebook' and incoming_class is not None and incoming_class != 'GtkNotebookPage':
            raise ValueError(
                f'GtkNotebook accepts only GtkNotebookPage children, got {incoming_class!r}'
            )
        if incoming_class == 'GtkNotebookPage' and parent.object_class != 'GtkNotebook':
            raise ValueError(
                f'GtkNotebookPage can only be placed inside GtkNotebook, got {parent.object_class!r}'
            )
        if spec.placeholder_mode is PlaceholderMode.PANED:
            occupied = {
                c.child_name
                for c in parent.children
                if c is not moving_item and c.child_name in PANED_SLOT_NAMES
            }
            if incoming_child_name in PANED_SLOT_NAMES:
                if incoming_child_name in occupied:
                    raise ValueError(
                        f'Container {parent.object_class!r} slot {incoming_child_name!r} is already occupied'
                    )
            elif incoming_child_name is None and len(occupied) >= len(PANED_SLOT_NAMES):
                raise ValueError(
                    f'Container {parent.object_class!r} is at capacity ({len(PANED_SLOT_NAMES)})'
                )
            return
        if spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
            if incoming_child_name in (None, 'child'):
                has_other_child = any(
                    c is not moving_item and c.is_property_child and c.child_name == 'child'
                    for c in parent.children
                )
                if has_other_child:
                    raise ValueError(
                        f'Container {parent.object_class!r} slot \'child\' is already occupied'
                    )
            return
        if incoming_child_name is None and spec.max_children is not None:
            other_unnamed = sum(
                1 for c in parent.children if c is not moving_item and c.child_name is None
            )
            if other_unnamed >= spec.max_children:
                raise ValueError(
                    f'Container {parent.object_class!r} is at capacity ({spec.max_children})'
                )

    def _require_item(self, item_uuid: str, *, label: str = 'item') -> Item:
        """Return the registered :class:`Item` for ``item_uuid`` or raise :class:`KeyError`."""
        item = self.registry.get(item_uuid)
        if item is None:
            raise KeyError(f'Unknown {label} UUID: {item_uuid!r}')
        return item

    def get_item(self, item_uuid: str) -> Item | None:
        """Return the :class:`Item` registered under ``item_uuid``, or ``None``.

        :param item_uuid: Internal ``__<hex>`` UUID key.
        :returns: Matching :class:`Item` or ``None``.
        """
        return self.registry.get(item_uuid)

    def get_item_by_id(self, xml_id: str) -> Item | None:
        """Return the :class:`Item` with non-empty XML ``id`` equal to ``xml_id``, or ``None``.

        :param xml_id: User-facing XML ``id`` attribute.
        :returns: Matching :class:`Item` or ``None``.
        """
        if not xml_id:
            return None
        for item in self.registry.values():
            if item.id == xml_id:
                return item
        return None

    def existing_ids(self) -> set[str]:
        """Return the set of all non-empty XML ``id`` attributes registered in this document.

        :returns: Set of occupied XML ``id`` strings.
        """
        return {node.id for node in self.registry.values() if node.id}

    def is_protected_root(self, item: Item) -> bool:
        """Return ``True`` if ``item`` is :attr:`root` or belongs to :data:`WINDOW_CLASSES`.

        :param item: Item node to check.
        :returns: Whether ``item`` must not be copied, cut, duplicated, or deleted.
        """
        if item.object_class in WINDOW_CLASSES:
            return True
        if not self.objects:
            return False
        return item is self.root

    def can_delete_item(self, item: Item) -> bool:
        """Return ``True`` if ``item`` may be deleted or cut from this document.

        Blocks protected root/window objects and ``GtkNotebookPage`` ``tab`` widgets
        so every notebook page retains an editable, click-switchable tab widget.

        :param item: Item node to check.
        :returns: Whether Delete and Cut are permitted for ``item``.
        """
        return not self.is_protected_root(item) and not is_notebook_tab(item)

    def validate_for_save(self) -> None:
        """Validate canonical save-time invariants before emitting ``.ui``/``.blp`` XML.

        Blocks saving if any ``GtkNotebookPage`` lacks a ``<property name="child">``
        widget, which crashes GTK 4's ``Gtk.Builder`` with ``SIGSEGV``.

        :raises DocumentValidationError: If any ``GtkNotebookPage`` has no content widget.
        """
        for top in self.objects:
            for node in self._iter_subtree(top):
                if node.object_class == 'GtkNotebookPage' and _property_child(node, 'child') is None:
                    fallback_idx = 1
                    if node.parent is not None and node.parent.object_class == 'GtkNotebook':
                        pages = [c for c in node.parent.children if c.object_class == 'GtkNotebookPage']
                        if node in pages:
                            fallback_idx = pages.index(node) + 1
                    label = _notebook_page_display_label(node, fallback_idx)
                    raise DocumentValidationError(
                        f"Notebook page '{label}' has no content widget"
                    )

    def can_accept_child(self, parent_uuid: str) -> bool:
        """Return ``True`` if ``parent_uuid`` is a registered container with remaining capacity.

        :param parent_uuid: Candidate parent container UUID.
        :returns: ``True`` when the item exists and can accept another child.
        """
        item = self.registry.get(parent_uuid)
        if item is None:
            return False
        return _has_container_capacity(item)

    def validate_id(self, new_id: str, *, exclude_item: Item | None = None) -> None:
        """Validate XML ``id`` format and uniqueness without mutating the document.

        :param new_id: Candidate XML ``id`` (empty string is always valid).
        :param exclude_item: Optional item allowed to already hold ``new_id``.
        :raises ValueError: If ``new_id`` contains whitespace or commas, or is already used by another item.
        """
        if not new_id:
            return
        if any(ch.isspace() for ch in new_id) or ',' in new_id:
            raise ValueError(f'Invalid XML id {new_id!r}: whitespace and commas are not allowed')
        existing = self.get_item_by_id(new_id)
        if existing is not None and existing is not exclude_item:
            raise ValueError(f'Duplicate XML id: {new_id!r}')

    def set_id(self, item_uuid: str, new_id: str) -> None:
        """Update the user-facing XML ``id`` of ``item_uuid``, enforcing format and uniqueness.

        :param item_uuid: Target item's internal UUID.
        :param new_id: New XML ``id`` (empty string clears the ID).
        :raises KeyError: If ``item_uuid`` is not registered.
        :raises ValueError: If ``new_id`` contains whitespace or commas, or is already used by another item.
        """
        item = self._require_item(item_uuid)
        self.validate_id(new_id, exclude_item=item)
        item.id = new_id

    def set_size_group_widgets(self, item_uuid: str, widget_ids: Sequence[str]) -> list[str]:
        """Replace ``size_group_widgets`` on ``item_uuid`` with a normalized ordered list.

        Strips whitespace per token, drops empty strings, and deduplicates while preserving
        first-seen order.

        :param item_uuid: Target item's internal UUID.
        :param widget_ids: Incoming member widget XML ``id`` strings.
        :returns: Normalized copy stored on ``item.size_group_widgets``.
        :raises KeyError: If ``item_uuid`` is not registered.
        """
        item = self._require_item(item_uuid)
        normalized = _dedup_preserve_order(widget_ids)
        item.size_group_widgets = normalized
        return list(normalized)

    def set_styles(self, item_uuid: str, styles: Sequence[str]) -> list[str]:
        """Replace the CSS style classes of ``item_uuid`` with a normalized list.

        Strips whitespace per token, drops empty strings and any class in
        :data:`EDITOR_CSS_CLASSES`, and deduplicates while preserving first-seen order.

        :param item_uuid: Target item's internal UUID.
        :param styles: Incoming CSS class names.
        :returns: Normalized list assigned to ``item.styles``.
        :raises KeyError: If ``item_uuid`` is not registered.
        """
        item = self._require_item(item_uuid)
        normalized = normalize_styles(styles)
        item.styles = normalized
        return list(normalized)

    def resolve_target_container(self, selected_uuid: str | None = None) -> Item | None:
        """Resolve the container :class:`Item` that should receive a newly placed widget.

        Walks up from ``selected_uuid`` to the nearest registered container with remaining
        unnamed-child capacity; if none is found, falls back to the first eligible container
        in pre-order traversal of :attr:`root` and its unnamed children.

        :param selected_uuid: Currently selected item UUID, or ``None``.
        :returns: Eligible target container :class:`Item`, or ``None`` if no container has capacity.
        """
        if selected_uuid is not None:
            cur = self.registry.get(selected_uuid)
            while cur is not None:
                if _has_container_capacity(cur):
                    return cur
                cur = cur.parent

        if not self.objects:
            return None

        def _preorder_unnamed(node: Item) -> Item | None:
            if _has_container_capacity(node):
                return node
            for child in node.children:
                if child.child_name is None:
                    found = _preorder_unnamed(child)
                    if found is not None:
                        return found
            return None

        return _preorder_unnamed(self.root)

    def add_child(
        self,
        parent_uuid: str,
        object_class: str,
        *,
        properties: dict[str, str] | None = None,
        layout: dict[str, str] | None = None,
        obj_id: str = '',
        child_name: str | None = None,
        is_property_child: bool = False,
    ) -> Item:
        """Create and append a new child :class:`Item` under ``parent_uuid``.

        :param parent_uuid: Target parent container UUID.
        :param object_class: GTK or GtkDM class name for the new child.
        :param properties: Optional initial scalar properties.
        :param layout: Optional initial layout properties.
        :param obj_id: Optional XML ``id`` (must be unique if non-empty).
        :param child_name: Optional named child/property slot (e.g. ``'start-child'``).
        :param is_property_child: Whether the child is wrapped in ``<property name="...">``.
        :returns: Newly created and registered :class:`Item`.
        :raises KeyError: If ``parent_uuid`` is unknown.
        :raises ValueError: If parent is not a container, is at capacity, or ``obj_id`` duplicates an existing ID.
        """
        parent = self._require_item(parent_uuid, label='parent')
        spec = CONTAINER_SPECS.get(parent.object_class)
        resolved_child_name = child_name
        resolved_is_prop = is_property_child
        if spec is not None and spec.placeholder_mode is PlaceholderMode.PANED:
            if resolved_child_name is None:
                occupied = _occupied_paned_slots(parent)
                for slot in PANED_SLOT_NAMES:
                    if slot not in occupied:
                        resolved_child_name = slot
                        break
            if resolved_child_name in PANED_SLOT_NAMES:
                resolved_is_prop = True
        elif spec is not None and spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
            if resolved_child_name is None:
                resolved_child_name = 'child'
                resolved_is_prop = True

        self._check_container_accepts_child(
            parent,
            incoming_child_name=resolved_child_name,
            incoming_class=object_class,
        )
        if obj_id and self.get_item_by_id(obj_id) is not None:
            raise ValueError(f'Duplicate XML id: {obj_id!r}')

        item = Item(
            uuid=_new_uuid(),
            object_class=object_class,
            id=obj_id,
            parent=parent,
            is_property_child=resolved_is_prop,
            child_name=resolved_child_name,
            properties=dict(properties or {}),
            layout=dict(layout or {}),
        )
        parent.children.append(item)
        self.registry[item.uuid] = item
        self._init_editor_slots_for_subtree(item)
        self._sync_parent_editor_bounds(parent)
        return item

    def insert_existing_child(self, parent_uuid: str, item: Item, index: int | None = None) -> None:
        """Attach an unparented :class:`Item` subtree under ``parent_uuid``.

        :param parent_uuid: Target parent container UUID.
        :param item: Detached :class:`Item` subtree to attach.
        :param index: Optional insertion index within ``parent.children``.
        :raises KeyError: If ``parent_uuid`` is unknown.
        :raises ValueError: If ``item`` is already parented, has duplicate UUID/ID, or parent rejects child.
        """
        parent = self._require_item(parent_uuid, label='parent')
        if item.parent is not None:
            raise ValueError(f'Item {item.uuid!r} is already attached to a parent')
        self._check_container_accepts_child(
            parent,
            incoming_child_name=item.child_name,
            incoming_class=item.object_class,
        )
        self._validate_subtree_for_register(item)

        item.parent = parent
        _insert_child_at(parent, item, index)
        self._register_subtree(item)
        self._init_editor_slots_for_subtree(item)
        self._sync_parent_editor_bounds(parent)

    def remove_item(self, item_uuid: str) -> tuple[Item, Item, int]:
        """Remove a non-top-level :class:`Item` subtree and unregister all its descendants.

        :param item_uuid: UUID of the item to remove.
        :returns: Tuple of ``(removed_item, old_parent, old_index)``.
        :raises KeyError: If ``item_uuid`` is unknown.
        :raises ValueError: If ``item_uuid`` refers to a top-level object.
        """
        item = self._require_item(item_uuid)
        if item.parent is None:
            raise ValueError(f'Cannot remove top-level object {item_uuid!r}')

        old_parent = item.parent
        old_index = old_parent.children.index(item)
        old_parent.children.pop(old_index)
        item.parent = None
        self._unregister_subtree(item)
        return (item, old_parent, old_index)

    def insert_top_level(self, item: Item, index: int | None = None) -> None:
        """Insert a detached non-window :class:`Item` subtree into :attr:`objects`.

        :param item: Detached non-window :class:`Item` subtree to insert.
        :param index: Target index in :attr:`objects`, or ``None`` to insert before :attr:`root`.
        :raises ValueError: If ``item`` is parented, is a window class, or has duplicate UUID/ID.
        """
        if item.parent is not None:
            raise ValueError(f'Item {item.uuid!r} is already attached to a parent')
        if item.object_class in WINDOW_CLASSES:
            raise ValueError(f'Cannot insert window class {item.object_class!r} as top-level sibling')
        self._validate_subtree_for_register(item)

        if index is None:
            pos = self.objects.index(self.root) if self.objects else 0
        else:
            pos = max(0, min(int(index), len(self.objects)))
        self.objects.insert(pos, item)
        self._register_subtree(item)
        self._init_editor_slots_for_subtree(item)

    def remove_top_level(self, item_uuid: str) -> tuple[Item, int]:
        """Remove a non-root, non-window top-level :class:`Item` from :attr:`objects`.

        :param item_uuid: UUID of the top-level sibling object to remove.
        :returns: Tuple of ``(removed_item, old_index)``.
        :raises KeyError: If ``item_uuid`` is unknown.
        :raises ValueError: If ``item_uuid`` is not top-level, is :attr:`root`, or is a window class.
        """
        item = self._require_item(item_uuid)
        if item.parent is not None:
            raise ValueError(f'Item {item_uuid!r} is not a top-level object')
        if self.is_protected_root(item):
            raise ValueError(f'Cannot remove protected root object {item_uuid!r}')
        old_index = self.objects.index(item)
        self.objects.pop(old_index)
        self._unregister_subtree(item)
        return (item, old_index)

    def prepare_duplicate(self, item_uuid: str) -> tuple[Item, str | None, int | None]:
        """Clone ``item_uuid``, resolve colliding IDs/refs, and compute sibling placement.

        Strictly targets ``source.parent`` (or :attr:`objects` for non-root top-level
        siblings) and never walks up to an ancestor container.

        :param item_uuid: UUID of the item to duplicate.
        :returns: Tuple of ``(cloned_item, parent_uuid_or_none, insertion_index_or_none)``.
        :raises KeyError: If ``item_uuid`` is unknown.
        :raises ValueError: If ``item_uuid`` is protected or its parent container is full.
        """
        source = self._require_item(item_uuid)
        if self.is_protected_root(source):
            raise ValueError(f'Cannot duplicate protected root object {item_uuid!r}')
        if is_auxiliary_slot(source):
            raise ValueError(f'Cannot duplicate auxiliary slot object {item_uuid!r}')

        cloned = clone_subtree(source, clear_root_slot=True)
        resolve_ids_and_remap(cloned, self.existing_ids(), clear_dangling_external=False)

        if source.parent is None:
            return (cloned, None, self.objects.index(source) + 1)

        parent = source.parent
        if not self.can_accept_child(parent.uuid):
            raise ValueError(f'Container {parent.object_class!r} is at capacity')

        spec = CONTAINER_SPECS.get(parent.object_class)
        index: int | None = None
        if is_free_positioned(parent.object_class):
            nx, ny = self.next_free_position(parent.uuid, source.layout)
            cloned.layout['transform'] = f'translate({nx}, {ny})'
        elif parent.object_class == 'GtkGrid':
            col_span = max(1, _parse_nonneg_int(source.layout.get('column-span'), 1))
            row_span = max(1, _parse_nonneg_int(source.layout.get('row-span'), 1))
            col, row = self.next_unoccupied_grid_footprint(
                parent.uuid,
                col_span=col_span,
                row_span=row_span,
            )
            cloned.layout['column'] = str(col)
            cloned.layout['row'] = str(row)
        elif spec is not None and spec.placeholder_mode is PlaceholderMode.PANED:
            slot = self.first_free_paned_slot(parent.uuid)
            if slot is None:
                raise ValueError(f'Container {parent.object_class!r} is at capacity')
            cloned.child_name = slot
            cloned.is_property_child = True
        elif is_ordered_container(parent.object_class):
            index = parent.children.index(source) + 1

        return (cloned, parent.uuid, index)

    def reparent_item(
        self,
        item_uuid: str,
        new_parent_uuid: str,
        *,
        layout: dict[str, str] | None = None,
        index: int | None = None,
        child_name: Any = _UNSET,
        is_property_child: bool | None = None,
    ) -> None:
        """Move ``item_uuid`` from its current parent to ``new_parent_uuid``.

        Rewrites ``child_name`` and ``is_property_child`` to match the destination
        slot, enforces the strict ``GtkNotebook`` <-> ``GtkNotebookPage`` invariant,
        validates ``GtkPaned`` slot occupancy even on same-parent moves, and
        sanitizes/auto-places ``item.layout`` on cross-parent moves unless explicit
        ``layout`` is provided.

        :param item_uuid: UUID of the item to move.
        :param new_parent_uuid: UUID of the destination container.
        :param layout: Optional explicit replacement layout dictionary.
        :param index: Optional insertion index within the destination container.
        :param child_name: Optional explicit destination slot name (``None`` for unnamed).
        :param is_property_child: Optional explicit ``<property>`` wrapper flag.
        :raises KeyError: If ``item_uuid`` or ``new_parent_uuid`` is unknown.
        :raises ValueError: On top-level/auxiliary move, cycle, incompatibility, or capacity overflow.
        """
        item = self._require_item(item_uuid)
        new_parent = self._require_item(new_parent_uuid, label='parent')
        if item.parent is None:
            raise ValueError(f'Cannot reparent top-level object {item_uuid!r}')
        if is_auxiliary_slot(item):
            raise ValueError(f'Cannot reparent auxiliary slot object {item_uuid!r}')

        # Cycle check: new_parent cannot be item or any descendant of item
        ancestor: Item | None = new_parent
        while ancestor is not None:
            if ancestor is item:
                raise ValueError('Cannot reparent an item into itself or one of its descendants')
            ancestor = ancestor.parent

        old_parent = item.parent
        same_parent = new_parent is old_parent
        target_spec = CONTAINER_SPECS.get(new_parent.object_class)
        if target_spec is None:
            raise ValueError(f'{new_parent.object_class!r} is not a registered container')

        # Resolve destination slot metadata
        if child_name is not _UNSET:
            resolved_child_name: str | None = child_name
            if is_property_child is not None:
                resolved_is_prop = bool(is_property_child)
            elif target_spec.placeholder_mode is PlaceholderMode.PANED and resolved_child_name in PANED_SLOT_NAMES:
                resolved_is_prop = True
            elif target_spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD and resolved_child_name == 'child':
                resolved_is_prop = True
            else:
                resolved_is_prop = False
        elif target_spec.placeholder_mode is PlaceholderMode.PANED:
            if same_parent and item.child_name in PANED_SLOT_NAMES:
                resolved_child_name = item.child_name
            else:
                occupied_other = {
                    c.child_name
                    for c in new_parent.children
                    if c is not item and c.child_name in PANED_SLOT_NAMES
                }
                resolved_child_name = next(
                    (slot for slot in PANED_SLOT_NAMES if slot not in occupied_other),
                    None,
                )
            resolved_is_prop = True
        elif target_spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
            resolved_child_name = 'child'
            resolved_is_prop = True
        elif (
            new_parent.object_class == 'GtkOverlay'
            and old_parent.object_class == 'GtkOverlay'
            and item.child_name == 'overlay'
            and not item.is_property_child
        ):
            resolved_child_name = 'overlay'
            resolved_is_prop = False
        else:
            resolved_child_name = None
            resolved_is_prop = False

        self._check_container_accepts_child(
            new_parent,
            incoming_child_name=resolved_child_name,
            incoming_class=item.object_class,
            moving_item=item,
        )

        old_parent.children.remove(item)
        item.parent = new_parent
        item.child_name = resolved_child_name
        item.is_property_child = resolved_is_prop

        if layout is not None:
            item.layout = dict(layout)
        elif not same_parent:
            sanitize_layout_for_target(item, new_parent.object_class)
            if is_free_positioned(new_parent.object_class):
                nx, ny = self.next_free_position(new_parent.uuid, item.layout)
                item.layout = {'transform': f'translate({nx}, {ny})'}
            elif new_parent.object_class == 'GtkGrid':
                col_span = max(1, _parse_nonneg_int(item.layout.get('column-span'), 1))
                row_span = max(1, _parse_nonneg_int(item.layout.get('row-span'), 1))
                col, row = self.next_unoccupied_grid_footprint(
                    new_parent.uuid,
                    col_span=col_span,
                    row_span=row_span,
                )
                item.layout['column'] = str(col)
                item.layout['row'] = str(row)
                if col_span > 1:
                    item.layout['column-span'] = str(col_span)
                else:
                    item.layout.pop('column-span', None)
                if row_span > 1:
                    item.layout['row-span'] = str(row_span)
                else:
                    item.layout.pop('row-span', None)

        _insert_child_at(new_parent, item, index)
        self._sync_parent_editor_bounds(new_parent)

    def child_order_info(self, item_uuid: str) -> tuple[int, int] | None:
        """Return ``(position, count)`` among unnamed siblings, or ``None`` if not reorderable.

        Only non-top-level unnamed children (``child_name is None``) inside a registered
        multi-child container have a reorderable sibling position.

        :param item_uuid: UUID of the child item to inspect.
        :returns: ``(position, sibling_count)`` tuple, or ``None`` if not eligible.
        """
        item = self.registry.get(item_uuid)
        if item is None or item.parent is None or item.child_name is not None:
            return None
        spec = CONTAINER_SPECS.get(item.parent.object_class)
        if spec is None or spec.max_children == 1:
            return None
        siblings = [c for c in item.parent.children if c.child_name is None]
        if item not in siblings:
            return None
        return (siblings.index(item), len(siblings))

    def target_child_index(self, item_uuid: str, new_position: int) -> int | None:
        """Map a desired unnamed-sibling ``new_position`` to a ``parent.children`` index.

        Returns ``None`` if ``item_uuid`` is not reorderable or ``new_position`` equals
        its current sibling position after clamping to ``[0, count - 1]``.

        :param item_uuid: UUID of the child item to move.
        :param new_position: Desired 0-based index among unnamed siblings.
        :returns: Target ``parent.children`` index for :meth:`reparent_item`, or ``None`` if no-op.
        """
        info = self.child_order_info(item_uuid)
        if info is None:
            return None
        cur_pos, count = info
        if count <= 1:
            return None
        clamped = max(0, min(int(new_position), count - 1))
        if clamped == cur_pos:
            return None
        item = self.registry[item_uuid]
        assert item.parent is not None
        siblings = [c for c in item.parent.children if c.child_name is None]
        return item.parent.children.index(siblings[clamped])

    @staticmethod
    def parse_translate(transform: str | None) -> tuple[float, float]:
        """Parse a ``translate(x, y)`` GskTransform string into ``(x, y)`` floats.

        :param transform: Transform string, or ``None``.
        :returns: ``(x, y)`` coordinate pair, defaulting to ``(0.0, 0.0)``.
        """
        if not transform:
            return (0.0, 0.0)
        match = re.search(
            r'translate\(\s*([+-]?\d+(?:\.\d+)?)\s*,\s*([+-]?\d+(?:\.\d+)?)\s*\)',
            transform,
        )
        if not match:
            return (0.0, 0.0)
        return (float(match.group(1)), float(match.group(2)))

    def move_layout_child(
        self,
        item_uuid: str,
        x: float,
        y: float,
        *,
        snap: int = 8,
    ) -> str:
        """Update ``item_uuid``'s ``translate(x, y)`` layout transform inside a free-positioned parent.

        :param item_uuid: UUID of the child item to position.
        :param x: Target horizontal pixel coordinate.
        :param y: Target vertical pixel coordinate.
        :param snap: Grid spacing in pixels (values ``<= 1`` disable snapping).
        :returns: The formatted ``translate(x, y)`` string written to ``item.layout['transform']``.
        :raises KeyError: If ``item_uuid`` is unknown.
        :raises ValueError: If ``item`` has no parent or its parent is not free-positioned.
        """
        item = self._require_item(item_uuid)
        if item.parent is None or not is_free_positioned(item.parent.object_class):
            parent_cls = item.parent.object_class if item.parent is not None else None
            raise ValueError(
                f'Cannot move item inside non-free-positioned parent {parent_cls!r}'
            )
        sx = snap_coord(x, snap)
        sy = snap_coord(y, snap)
        transform = f'translate({sx}, {sy})'
        item.layout['transform'] = transform
        return transform

    def set_property(
        self,
        item_uuid: str,
        prop_name: str,
        value: str | None,
        *,
        is_layout: bool = False,
        attrs: dict[str, str] | None = None,
    ) -> None:
        """Set or remove a scalar or layout property on ``item_uuid``.

        :param item_uuid: Target item UUID.
        :param prop_name: Property name.
        :param value: New string value, or ``None`` to remove the property (and prune ``property_attrs``).
        :param is_layout: If ``True``, edit ``item.layout`` instead of ``item.properties``.
        :param attrs: Optional replacement XML attribute dict for scalar properties.
        :raises KeyError: If ``item_uuid`` is unknown.
        """
        item = self._require_item(item_uuid)
        target = item.layout if is_layout else item.properties
        if value is None:
            target.pop(prop_name, None)
            if not is_layout:
                item.property_attrs.pop(prop_name, None)
        else:
            target[prop_name] = str(value)
            if not is_layout and attrs is not None:
                if attrs:
                    item.property_attrs[prop_name] = dict(attrs)
                else:
                    item.property_attrs.pop(prop_name, None)
        if is_layout and item.parent is not None:
            self._sync_parent_editor_bounds(item.parent)

    def to_xml(self) -> ElementTree.ElementTree:
        """Serialize this document into a canonical 2-space indented :class:`ElementTree.ElementTree`.

        Validates save-time invariants (including requiring every ``GtkNotebookPage``
        to have a content ``child``) before serializing.

        :returns: Canonical GTK 4 ``<interface>`` XML tree stamped with the current GtkDM schema version.
        :raises DocumentValidationError: If any ``GtkNotebookPage`` lacks a content widget.
        """
        self.validate_for_save()
        requires = dict(self.requires)
        requires[SCHEMA_LIB] = format_schema_version(self.schema_version)
        interface = _build_interface_element(requires)
        for obj in self.objects:
            _emit_item_xml(interface, obj, mode=_XmlEmitMode.CANONICAL)
        tree = ElementTree.ElementTree(interface)
        ElementTree.indent(tree, space='  ')
        return tree

    def to_xml_string(self) -> str:
        """Serialize this document to canonical UTF-8 GTK 4 ``.ui`` XML text.

        :returns: Formatted XML string with ``<?xml version="1.0" encoding="UTF-8"?>`` and trailing newline.
        """
        return _format_xml_tree(self.to_xml())

    def to_canvas_xml(
        self,
        root_class: str,
        *,
        is_widget: Callable[[str], bool] | None = None,
    ) -> str:
        """Export side-effect-free XML tailored for ``Gtk.Builder`` design-canvas preview.

        Substitutes :attr:`root`'s class with ``root_class``, emits ``type_name`` as the only
        root property, strips named children on :attr:`root`, assigns UUIDs to :attr:`root` and
        its descendants, retains sibling top-level objects with ``id=item.id or item.uuid``,
        omits dangling/self single-ID references, filters ``<widgets>`` entries that are
        dangling, self-referential, or non-widget (when ``is_widget`` is supplied), and omits
        all ``<signal>`` elements without mutating this document.

        :param root_class: Mimic GType class name for the preview root (e.g. ``'MimicGtkWindow'``).
        :param is_widget: Optional predicate returning ``True`` when a class name derives from ``GtkWidget``.
        :returns: Canvas-ready XML string.
        """
        interface = _build_interface_element(self.requires)
        primary_root = self.root
        valid_canvas_ids: dict[str, str] = {}
        id_to_item: dict[str, Item] = {}
        for obj in self.objects:
            if obj is primary_root:
                for node in self._iter_subtree(obj):
                    if node.id:
                        valid_canvas_ids[node.id] = node.uuid
                        id_to_item[node.id] = node
            else:
                for node in self._iter_subtree(obj):
                    if node.id:
                        valid_canvas_ids[node.id] = node.id
                        id_to_item[node.id] = node
        for obj in self.objects:
            if obj is primary_root:
                _emit_canvas_root_xml(
                    interface,
                    obj,
                    root_class,
                    doc=self,
                    canvas_id_map=valid_canvas_ids,
                    id_to_item=id_to_item,
                    is_widget=is_widget,
                )
            else:
                _emit_item_xml(
                    interface,
                    obj,
                    mode=_XmlEmitMode.CANVAS_SIBLING,
                    doc=self,
                    canvas_id_map=valid_canvas_ids,
                    id_to_item=id_to_item,
                    is_widget=is_widget,
                )

        tree = ElementTree.ElementTree(interface)
        ElementTree.indent(tree, space='  ')
        return _format_xml_tree(tree)

    def save_to_file(
        self,
        path: Path | str | None = None,
        *,
        blueprint_runner: _BlueprintRunner | None = None,
    ) -> Path:
        """Atomically write this document to a ``.ui`` XML or ``.blp`` Blueprint file.

        :param path: Destination file path, or ``None`` to use :attr:`path`.
        :param blueprint_runner: Optional callable overriding ``blueprint-compiler`` execution.
        :returns: Resolved destination :class:`Path`.
        :raises ValueError: If both ``path`` and :attr:`path` are ``None``.
        :raises BlueprintError: If ``blueprint-compiler`` is missing or fails when saving ``.blp``.
        """
        target = Path(path) if path is not None else self.path
        if target is None:
            raise ValueError('No destination path specified and Document.path is None')
        dest = target.resolve()

        xml_bytes = self.to_xml_string().encode('utf-8')
        if dest.suffix.lower() == '.blp':
            payload = _invoke_blueprint(
                ['decompile', '/dev/stdin'],
                input_bytes=xml_bytes,
                runner=blueprint_runner,
            )
        else:
            payload = xml_bytes

        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f'.{dest.name}.', suffix='.tmp', dir=dest.parent)
        try:
            with os.fdopen(fd, 'wb') as handle:
                handle.write(payload)
            os.replace(tmp_name, dest)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        self.path = dest
        return dest
