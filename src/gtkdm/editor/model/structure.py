"""Pure-Python structural-mutation catalog, eligibility checks, notebook helpers, and DnD planners.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
Reparent, Add Parent, Unwrap Container, Notebook Page authoring, and hierarchy
drop-zone logic run headlessly in Tier 1 unit tests.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
import re

from gtkdm.editor.model import (
    CONTAINER_SPECS,
    PANED_SLOT_NAMES,
    Document,
    Item,
    PlaceholderMode,
    SlotTarget,
    _new_uuid,
    _notebook_page_display_label,
    _occupied_paned_slots,
    _property_child,
    is_auxiliary_slot,
    is_container,
    is_content_slot,
    is_notebook_tab,
    sanitize_layout_for_target,
)

__all__ = [
    'ADD_PARENT_CATALOG',
    'ADD_PARENT_SPECS',
    'AddParentSpec',
    'DropZone',
    'ReparentPlan',
    'can_accept_into_row',
    'can_reparent_item',
    'can_unwrap_container',
    'can_wrap_item',
    'compute_drop_zone',
    'is_auxiliary_slot',
    'is_content_slot',
    'is_notebook_tab',
    'list_reparent_destinations',
    'make_notebook_page_item',
    'next_notebook_page_label',
    'notebook_page_child',
    'notebook_page_label',
    'notebook_page_tab',
    'notebook_pages',
    'promotable_children',
    'resolve_notebook_page_context',
    'resolve_tree_drop',
]

_PAGE_NUMBER_RE = re.compile(r'^Page\s+(\d+)$')


@dataclass(frozen=True)
class AddParentSpec:
    """Declarative specification for one **Add Parent** submenu container target.

    :param key: Action target parameter string (e.g. ``'GtkBox:vertical'``).
    :param label: Menu item label shown in the **Add Parent** submenu.
    :param object_class: GTK or GtkDM container class name to instantiate.
    :param section: Static menu section identifier (``'multi'`` or ``'single'``).
    :param properties: Initial scalar XML properties applied to the created container.
    """

    key: str
    label: str
    object_class: str
    section: str
    properties: dict[str, str] = field(default_factory=dict)


ADD_PARENT_CATALOG: tuple[AddParentSpec, ...] = (
    # Section 1: Multi-child containers
    AddParentSpec(key='GtkBox:horizontal', label='Box (Horizontal)', object_class='GtkBox', section='multi'),
    AddParentSpec(
        key='GtkBox:vertical',
        label='Box (Vertical)',
        object_class='GtkBox',
        section='multi',
        properties={'orientation': 'vertical'},
    ),
    AddParentSpec(key='GtkGrid', label='Grid', object_class='GtkGrid', section='multi'),
    AddParentSpec(key='Layout', label='Layout', object_class='Layout', section='multi'),
    AddParentSpec(key='GtkPaned', label='Paned', object_class='GtkPaned', section='multi'),
    AddParentSpec(key='GtkNotebook', label='Notebook', object_class='GtkNotebook', section='multi'),
    AddParentSpec(key='GtkOverlay', label='Overlay', object_class='GtkOverlay', section='multi'),
    AddParentSpec(key='GtkFixed', label='Fixed', object_class='GtkFixed', section='multi'),
    # Section 2: Single-child containers
    AddParentSpec(key='GtkFrame', label='Frame', object_class='GtkFrame', section='single'),
    AddParentSpec(key='GtkScrolledWindow', label='Scrolled Window', object_class='GtkScrolledWindow', section='single'),
    AddParentSpec(key='GtkExpander', label='Expander', object_class='GtkExpander', section='single'),
)

ADD_PARENT_SPECS: dict[str, AddParentSpec] = {spec.key: spec for spec in ADD_PARENT_CATALOG}


class DropZone(StrEnum):
    """Vertical drop zone within a hierarchy-tree row."""

    BEFORE = 'before'
    INTO = 'into'
    AFTER = 'after'


@dataclass(frozen=True)
class ReparentPlan:
    """Resolved destination for a hierarchy-tree drop or **Reparent to…** picker row.

    :param target_parent_uuid: Destination container item UUID (or ``GtkNotebook`` UUID
        when :attr:`wrap_in_new_notebook_page` is ``True``).
    :param index: Optional insertion index within ``target_parent.children``.
    :param child_name: Destination slot name (e.g. ``'start-child'``, ``'child'``, ``'overlay'``).
    :param is_property_child: Whether the destination slot is a ``<property>`` child.
    :param wrap_in_new_notebook_page: When ``True``, atomically wrap the moved widget
        in a newly created ``GtkNotebookPage`` appended to ``target_parent_uuid``.
    :param label: Human-readable label shown in the **Reparent to…** picker dialog.
    :param depth: Indentation depth for picker presentation.
    """

    target_parent_uuid: str
    index: int | None = None
    child_name: str | None = None
    is_property_child: bool = False
    wrap_in_new_notebook_page: bool = False
    label: str = ''
    depth: int = 0


def _resolve_item(doc: Document, item_or_uuid: Item | str) -> Item | None:
    """Return the :class:`Item` for either an ``Item`` instance or a UUID string."""
    if isinstance(item_or_uuid, str):
        return doc.get_item(item_or_uuid)
    return item_or_uuid


def _is_descendant_or_self(candidate: Item, root: Item) -> bool:
    """Return ``True`` if ``candidate`` is ``root`` or any descendant of ``root``."""
    cur: Item | None = candidate
    while cur is not None:
        if cur is root:
            return True
        cur = cur.parent
    return False


# --- Notebook Page Helpers ---


def notebook_pages(notebook: Item) -> list[Item]:
    """Return all direct ``GtkNotebookPage`` children of ``notebook`` in page order.

    :param notebook: ``GtkNotebook`` item.
    :returns: Ordered list of ``GtkNotebookPage`` child items.
    """
    return [child for child in notebook.children if child.object_class == 'GtkNotebookPage']


def notebook_page_child(page: Item) -> Item | None:
    """Return the ``<property name="child">`` content item of a ``GtkNotebookPage``.

    :param page: ``GtkNotebookPage`` item.
    :returns: Content child :class:`Item`, or ``None`` if empty.
    """
    return _property_child(page, 'child')


def notebook_page_tab(page: Item) -> Item | None:
    """Return the ``<property name="tab">`` widget item of a ``GtkNotebookPage``.

    :param page: ``GtkNotebookPage`` item.
    :returns: Tab widget :class:`Item`, or ``None`` if unset.
    """
    return _property_child(page, 'tab')


def notebook_page_label(page: Item, fallback_index: int | None = None) -> str:
    """Return the display label for a ``GtkNotebookPage``.

    Checks the ``tab`` ``GtkLabel``'s ``label`` property, then ``page.properties['tab-label']``,
    then ``page.id``, and finally ``f'Page {fallback_index}'``.

    :param page: ``GtkNotebookPage`` item.
    :param fallback_index: Optional 1-based page number fallback.
    :returns: Human-readable page label.
    """
    idx = fallback_index
    if idx is None:
        if page.parent is not None and page.parent.object_class == 'GtkNotebook':
            pages = notebook_pages(page.parent)
            idx = pages.index(page) + 1 if page in pages else 1
        else:
            idx = 1
    return _notebook_page_display_label(page, idx)


def next_notebook_page_label(notebook: Item) -> str:
    """Return the next unused 1-based ``'Page N'`` label for ``notebook``.

    :param notebook: ``GtkNotebook`` item.
    :returns: Lowest unused ``'Page N'`` string (starting at ``'Page 1'``).
    """
    used: set[int] = set()
    for idx, page in enumerate(notebook_pages(notebook), start=1):
        label = notebook_page_label(page, idx).strip()
        match = _PAGE_NUMBER_RE.match(label)
        if match:
            used.add(int(match.group(1)))
    n = 1
    while n in used:
        n += 1
    return f'Page {n}'


def make_notebook_page_item(
    tab_label: str,
    *,
    content_child: Item | None = None,
) -> Item:
    """Create a detached ``GtkNotebookPage`` with a ``GtkLabel`` tab and optional content child.

    :param tab_label: Visible tab label text placed on the child ``GtkLabel``.
    :param content_child: Optional detached content widget placed in ``<property name="child">``.
    :returns: Detached ``GtkNotebookPage`` :class:`Item` ready for insertion into a ``GtkNotebook``.
    """
    page = Item(uuid=_new_uuid(), object_class='GtkNotebookPage')
    if content_child is not None:
        content_child.parent = page
        content_child.child_name = 'child'
        content_child.is_property_child = True
        sanitize_layout_for_target(content_child, 'GtkNotebookPage')
        page.children.append(content_child)
    tab = Item(
        uuid=_new_uuid(),
        object_class='GtkLabel',
        parent=page,
        is_property_child=True,
        child_name='tab',
        properties={'label': tab_label},
    )
    page.children.append(tab)
    return page


def resolve_notebook_page_context(
    doc: Document,
    selected_uuid: str | None,
    slot_target: SlotTarget | None = None,
) -> tuple[Item | None, Item | None]:
    """Resolve ``(notebook_item, direct_page_item)`` for Add Page / Remove Page actions.

    Matches when selection is a ``GtkNotebook``, a ``GtkNotebookPage``, or a direct
    ``child`` / ``tab`` / placeholder of a ``GtkNotebookPage``.

    :param doc: Active display document.
    :param selected_uuid: Selected item UUID, or ``None`` if a placeholder is selected.
    :param slot_target: Optional selected placeholder :class:`SlotTarget`.
    :returns: Pair of ``(notebook_item, page_item)``, where either or both may be ``None``.
    """
    if slot_target is not None:
        parent = doc.get_item(slot_target.parent_uuid)
        if parent is not None and parent.object_class == 'GtkNotebookPage':
            nb = parent.parent if (parent.parent is not None and parent.parent.object_class == 'GtkNotebook') else None
            return (nb, parent)
        return (None, None)

    item = doc.get_item(selected_uuid) if selected_uuid else None
    if item is None:
        return (None, None)
    if item.object_class == 'GtkNotebook':
        return (item, None)
    if item.object_class == 'GtkNotebookPage':
        nb = item.parent if (item.parent is not None and item.parent.object_class == 'GtkNotebook') else None
        return (nb, item)
    if item.parent is not None and item.parent.object_class == 'GtkNotebookPage':
        page = item.parent
        nb = page.parent if (page.parent is not None and page.parent.object_class == 'GtkNotebook') else None
        return (nb, page)
    return (None, None)


# --- Node Eligibility & Promotion Rules ---


def can_reparent_item(doc: Document, item_or_uuid: Item | str) -> bool:
    """Return ``True`` if ``item_or_uuid`` may be reparented or reordered via drag/picker.

    Allows eligible content nodes and ``GtkNotebookPage`` items living under a
    ``GtkNotebook``. Blocks protected roots, top-level siblings, and auxiliary slots.

    :param doc: Active display document.
    :param item_or_uuid: Target :class:`Item` or its UUID.
    :returns: Whether Reparent is allowed.
    """
    item = _resolve_item(doc, item_or_uuid)
    if item is None or item.parent is None or doc.is_protected_root(item):
        return False
    if item.object_class == 'GtkNotebookPage':
        return item.parent.object_class == 'GtkNotebook'
    return is_content_slot(item)


def can_wrap_item(doc: Document, item_or_uuid: Item | str) -> bool:
    """Return ``True`` if ``item_or_uuid`` may be wrapped in a new container (**Add Parent**).

    Allows eligible content nodes only. Blocks ``GtkNotebookPage``, protected roots,
    top-level siblings, and auxiliary named slots.

    :param doc: Active display document.
    :param item_or_uuid: Target :class:`Item` or its UUID.
    :returns: Whether Add Parent is allowed.
    """
    item = _resolve_item(doc, item_or_uuid)
    if item is None or item.parent is None or doc.is_protected_root(item):
        return False
    return is_content_slot(item)


def promotable_children(container: Item) -> list[Item]:
    """Return content children of ``container`` that promote on **Unwrap Container**.

    For ``GtkNotebook``, extracts non-empty page ``child`` widgets in page order
    (omitting empty pages and ``tab`` wrappers). For all other containers, returns
    direct content-slot children in document order.

    :param container: Container :class:`Item` being unwrapped.
    :returns: Ordered list of promotable child items.
    """
    if container.object_class == 'GtkNotebook':
        promoted: list[Item] = []
        for page in notebook_pages(container):
            content = notebook_page_child(page)
            if content is not None:
                promoted.append(content)
        return promoted
    return [child for child in container.children if is_content_slot(child)]


def can_unwrap_container(doc: Document, item_or_uuid: Item | str) -> bool:
    """Return ``True`` if ``item_or_uuid`` may be removed with its children promoted.

    :param doc: Active display document.
    :param item_or_uuid: Target container :class:`Item` or its UUID.
    :returns: Whether **Unwrap Container** is allowed.
    """
    item = _resolve_item(doc, item_or_uuid)
    if item is None or item.parent is None or doc.is_protected_root(item):
        return False
    if not is_container(item.object_class) or item.object_class == 'GtkNotebookPage':
        return False
    if not is_content_slot(item):
        return False

    grandparent = item.parent
    if grandparent.object_class == 'GtkNotebook':
        return False
    gp_spec = CONTAINER_SPECS.get(grandparent.object_class)
    if gp_spec is None:
        return False

    promoted = promotable_children(item)
    if not promoted:
        return False

    if gp_spec.placeholder_mode is PlaceholderMode.PANED:
        occupied_other = {
            c.child_name
            for c in grandparent.children
            if c is not item and c.child_name in PANED_SLOT_NAMES
        }
        return len(occupied_other) + len(promoted) <= len(PANED_SLOT_NAMES)
    if gp_spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
        return len(promoted) == 1
    if gp_spec.max_children is not None:
        other_unnamed = sum(
            1 for c in grandparent.children if c is not item and c.child_name is None
        )
        return other_unnamed + len(promoted) <= gp_spec.max_children
    return True


# --- Hierarchy-Tree DnD & Reparent Picker Planners ---


def compute_drop_zone(rel_y: float, row_height: float, *, allow_into: bool) -> DropZone:
    """Map a row-relative vertical pointer position to ``before`` / ``into`` / ``after``.

    Uses 25% / 50% / 25% bands when ``allow_into`` is ``True``, and 50% / 50% otherwise.

    :param rel_y: Pointer vertical offset within the row widget.
    :param row_height: Total pixel height of the row widget.
    :param allow_into: Whether dropping *into* this row is permitted.
    :returns: Computed :class:`DropZone`.
    """
    if row_height <= 0:
        return DropZone.INTO if allow_into else DropZone.AFTER
    frac = max(0.0, min(1.0, rel_y / row_height))
    if allow_into:
        if frac < 0.25:
            return DropZone.BEFORE
        if frac > 0.75:
            return DropZone.AFTER
        return DropZone.INTO
    return DropZone.BEFORE if frac < 0.5 else DropZone.AFTER


def _free_paned_slot_excluding(paned: Item, excluded: Item | None) -> str | None:
    """Return the first free ``GtkPaned`` slot ignoring ``excluded``."""
    occupied = {
        c.child_name
        for c in paned.children
        if c is not excluded and c.child_name in PANED_SLOT_NAMES
    }
    return next((slot for slot in PANED_SLOT_NAMES if slot not in occupied), None)


def _plan_into_container(drag_item: Item, target: Item) -> ReparentPlan | None:
    """Return a :class:`ReparentPlan` for dropping ``drag_item`` inside ``target``, or ``None``."""
    if _is_descendant_or_self(target, drag_item):
        return None
    spec = CONTAINER_SPECS.get(target.object_class)
    if spec is None:
        return None

    if drag_item.object_class == 'GtkNotebookPage':
        if target.object_class != 'GtkNotebook':
            return None
        return ReparentPlan(target_parent_uuid=target.uuid, index=len(target.children))

    if target.object_class == 'GtkNotebook':
        return ReparentPlan(
            target_parent_uuid=target.uuid,
            wrap_in_new_notebook_page=True,
        )

    if spec.placeholder_mode is PlaceholderMode.PANED:
        if drag_item.parent is target:
            return None
        slot = _free_paned_slot_excluding(target, drag_item)
        if slot is None:
            return None
        return ReparentPlan(
            target_parent_uuid=target.uuid,
            child_name=slot,
            is_property_child=True,
        )

    if spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
        if drag_item.parent is target:
            return None
        if _property_child(target, 'child') is not None:
            return None
        return ReparentPlan(
            target_parent_uuid=target.uuid,
            child_name='child',
            is_property_child=True,
        )

    if drag_item.parent is target:
        return None
    if spec.max_children is not None:
        other_unnamed = sum(
            1 for c in target.children if c is not drag_item and c.child_name is None
        )
        if other_unnamed >= spec.max_children:
            return None

    preserve_overlay = (
        target.object_class == 'GtkOverlay'
        and drag_item.parent is not None
        and drag_item.parent.object_class == 'GtkOverlay'
        and drag_item.child_name == 'overlay'
        and not drag_item.is_property_child
    )
    return ReparentPlan(
        target_parent_uuid=target.uuid,
        child_name='overlay' if preserve_overlay else None,
        is_property_child=False,
    )


def can_accept_into_row(doc: Document, drag_uuid: str, target_uuid: str) -> bool:
    """Return ``True`` if dragging ``drag_uuid`` *into* ``target_uuid`` is valid.

    :param doc: Active display document.
    :param drag_uuid: UUID of the dragged item.
    :param target_uuid: UUID of the hovered row item.
    :returns: Whether the row accepts a middle-band ``DropZone.INTO`` drop.
    """
    drag_item = doc.get_item(drag_uuid)
    target = doc.get_item(target_uuid)
    if drag_item is None or target is None or not can_reparent_item(doc, drag_item):
        return False
    return _plan_into_container(drag_item, target) is not None


def _plan_sibling_insert(
    drag_item: Item,
    hover_item: Item,
    zone: DropZone,
) -> ReparentPlan | None:
    """Resolve a ``BEFORE`` or ``AFTER`` drop relative to ``hover_item`` inside its parent."""
    parent = hover_item.parent
    if parent is None or _is_descendant_or_self(parent, drag_item):
        return None
    spec = CONTAINER_SPECS.get(parent.object_class)
    if spec is None:
        return None

    # Only GtkNotebook accepts GtkNotebookPage siblings; regular widgets cannot drop beside pages
    if drag_item.object_class == 'GtkNotebookPage':
        if parent.object_class != 'GtkNotebook':
            return None
    elif parent.object_class == 'GtkNotebook':
        return None

    # Cannot drop before/after a named Paned or NotebookPage property slot unless same-kind reorder
    if spec.placeholder_mode in (PlaceholderMode.PANED, PlaceholderMode.PROPERTY_CHILD):
        return None

    hover_idx = parent.children.index(hover_item)
    raw_idx = hover_idx if zone is DropZone.BEFORE else hover_idx + 1

    if drag_item.parent is parent:
        old_idx = parent.children.index(drag_item)
        target_idx = raw_idx - 1 if old_idx < raw_idx else raw_idx
        if target_idx == old_idx:
            return None
        return ReparentPlan(
            target_parent_uuid=parent.uuid,
            index=target_idx,
            child_name=drag_item.child_name,
            is_property_child=drag_item.is_property_child,
        )

    if spec.max_children is not None:
        other_unnamed = sum(
            1 for c in parent.children if c is not drag_item and c.child_name is None
        )
        if other_unnamed >= spec.max_children:
            return None

    preserve_overlay = (
        parent.object_class == 'GtkOverlay'
        and drag_item.parent is not None
        and drag_item.parent.object_class == 'GtkOverlay'
        and drag_item.child_name == 'overlay'
        and not drag_item.is_property_child
    )
    return ReparentPlan(
        target_parent_uuid=parent.uuid,
        index=raw_idx,
        child_name='overlay' if preserve_overlay else None,
        is_property_child=False,
    )


def resolve_tree_drop(
    doc: Document,
    drag_uuid: str,
    hover_uuid: str,
    rel_y: float,
    row_height: float,
    *,
    active_page_uuid: str | None = None,
) -> tuple[DropZone, ReparentPlan] | None:
    """Resolve a hierarchy-tree drop gesture to ``(DropZone, ReparentPlan)`` or ``None``.

    When dropping a regular widget *into* a ``GtkNotebook``, fills the active page's
    empty ``child`` slot if empty; otherwise sets ``wrap_in_new_notebook_page=True``.

    :param doc: Active display document.
    :param drag_uuid: UUID of the dragged item.
    :param hover_uuid: UUID of the hovered row item.
    :param rel_y: Pointer vertical offset within the hovered row widget.
    :param row_height: Total pixel height of the hovered row widget.
    :param active_page_uuid: Optional currently active ``GtkNotebookPage`` UUID.
    :returns: ``(zone, plan)`` tuple, or ``None`` if the drop is invalid or a no-op.
    """
    drag_item = doc.get_item(drag_uuid)
    hover_item = doc.get_item(hover_uuid)
    if drag_item is None or hover_item is None or not can_reparent_item(doc, drag_item):
        return None
    if _is_descendant_or_self(hover_item, drag_item):
        return None

    into_plan = _plan_into_container(drag_item, hover_item)
    zone = compute_drop_zone(rel_y, row_height, allow_into=into_plan is not None)

    if zone is DropZone.INTO:
        if into_plan is None:
            return None
        if into_plan.wrap_in_new_notebook_page and hover_item.object_class == 'GtkNotebook':
            active_page = doc.get_item(active_page_uuid) if active_page_uuid else None
            if active_page is None or active_page.parent is not hover_item or active_page.object_class != 'GtkNotebookPage':
                pages = notebook_pages(hover_item)
                active_page = pages[0] if pages else None
            if active_page is not None and notebook_page_child(active_page) is None:
                return (
                    zone,
                    ReparentPlan(
                        target_parent_uuid=active_page.uuid,
                        child_name='child',
                        is_property_child=True,
                        wrap_in_new_notebook_page=False,
                    ),
                )
        return (zone, into_plan)

    sibling_plan = _plan_sibling_insert(drag_item, hover_item, zone)
    if sibling_plan is None:
        return None
    return (zone, sibling_plan)


def _format_picker_item(node: Item, suffix: str = '') -> str:
    """Format a concise picker label ``Class (id) — suffix``."""
    if node.object_class == 'GtkNotebookPage':
        ident = notebook_page_label(node)
        base = f'GtkNotebookPage ({ident})'
    elif node.id:
        base = f'{node.object_class} ({node.id})'
    else:
        base = node.object_class
    return f'{base} — {suffix}' if suffix else base


def list_reparent_destinations(doc: Document, item_uuid: str) -> list[ReparentPlan]:
    """Enumerate valid destination targets for the **Reparent to…** modal picker.

    Returns targets in document tree pre-order, excluding self, descendants (cycles),
    full containers, incompatible parents, and the current parent (except another
    unoccupied named slot on the same ``GtkPaned``).

    :param doc: Active display document.
    :param item_uuid: UUID of the item to reparent.
    :returns: Ordered list of eligible :class:`ReparentPlan` entries.
    """
    item = doc.get_item(item_uuid)
    if item is None or not can_reparent_item(doc, item):
        return []

    is_page = item.object_class == 'GtkNotebookPage'
    destinations: list[ReparentPlan] = []

    def _visit(node: Item, depth: int) -> None:
        if node is item:
            return
        spec = CONTAINER_SPECS.get(node.object_class)
        if spec is not None:
            if is_page:
                if node.object_class == 'GtkNotebook' and node is not item.parent:
                    destinations.append(
                        ReparentPlan(
                            target_parent_uuid=node.uuid,
                            label=_format_picker_item(node),
                            depth=depth,
                        )
                    )
            elif node.object_class == 'GtkNotebook':
                destinations.append(
                    ReparentPlan(
                        target_parent_uuid=node.uuid,
                        wrap_in_new_notebook_page=True,
                        label=_format_picker_item(node, 'New Page'),
                        depth=depth,
                    )
                )
            elif spec.placeholder_mode is PlaceholderMode.PANED:
                occupied = _occupied_paned_slots(node)
                for slot in PANED_SLOT_NAMES:
                    if slot not in occupied and not (node is item.parent and item.child_name == slot):
                        destinations.append(
                            ReparentPlan(
                                target_parent_uuid=node.uuid,
                                child_name=slot,
                                is_property_child=True,
                                label=_format_picker_item(node, slot),
                                depth=depth,
                            )
                        )
            elif spec.placeholder_mode is PlaceholderMode.PROPERTY_CHILD:
                if node is not item.parent and _property_child(node, 'child') is None:
                    destinations.append(
                        ReparentPlan(
                            target_parent_uuid=node.uuid,
                            child_name='child',
                            is_property_child=True,
                            label=_format_picker_item(node, 'child'),
                            depth=depth,
                        )
                    )
            elif node is not item.parent:
                has_cap = spec.max_children is None or sum(
                    1 for c in node.children if c.child_name is None
                ) < spec.max_children
                if has_cap:
                    destinations.append(
                        ReparentPlan(
                            target_parent_uuid=node.uuid,
                            label=_format_picker_item(node),
                            depth=depth,
                        )
                    )

        for child in node.children:
            _visit(child, depth + 1)

    for top in doc.objects:
        _visit(top, 0)

    return destinations
