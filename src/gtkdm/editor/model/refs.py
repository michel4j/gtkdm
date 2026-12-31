"""Pure-Python ID-reference catalog, subtree cloning, and reference remapping.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
cloning, collision suffixing, and cross-widget reference remapping run headlessly
in Tier 1 unit tests and share one registry with the property inspector.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gtkdm.editor.model import Item

__all__ = [
    'MULTI_ID_REF_PROPERTIES',
    'SINGLE_ID_REF_PROPERTIES',
    'WIDGET_REF_PROPERTIES',
    'clone_subtree',
    'resolve_ids_and_remap',
]

SINGLE_ID_REF_PROPERTIES: frozenset[str] = frozenset({
    'menu',
    'frame',
    'mnemonic-widget',
    'adjustment',
    'hadjustment',
    'vadjustment',
    'group',
    'popover',
    'buffer',
    'stack',
})

MULTI_ID_REF_PROPERTIES: frozenset[str] = frozenset({
    'widgets',
})

WIDGET_REF_PROPERTIES: frozenset[str] = SINGLE_ID_REF_PROPERTIES | MULTI_ID_REF_PROPERTIES

_NUMERIC_SUFFIX_RE = re.compile(r'^(?P<base>.+?)_(?P<num>\d+)$')


def _iter_subtree(item: Item) -> Iterator[Item]:
    """Yield ``item`` and all descendants in pre-order."""
    yield item
    for child in item.children:
        yield from _iter_subtree(child)


def _next_available_id(xml_id: str, taken: set[str]) -> str:
    """Return a non-colliding XML ``id`` derived from ``xml_id`` not present in ``taken``."""
    match = _NUMERIC_SUFFIX_RE.match(xml_id)
    if match is not None:
        base = match.group('base')
        num = int(match.group('num')) + 1
    else:
        base = xml_id
        num = 1
    candidate = f'{base}_{num}'
    while candidate in taken:
        num += 1
        candidate = f'{base}_{num}'
    return candidate


def clone_subtree(item: Item, *, clear_root_slot: bool = True) -> Item:
    """Deep-clone an :class:`~gtkdm.editor.model.Item` subtree with fresh internal UUIDs.

    Copies all mutable dictionaries and lists, re-links ``parent`` pointers across the
    cloned hierarchy, and leaves the cloned root detached (``parent=None``).

    :param item: Source subtree root to clone.
    :param clear_root_slot: When ``True``, reset ``child_name`` and ``is_property_child``
        on the cloned root node while preserving slot metadata on descendants.
    :returns: Detached deep clone with fresh ``__<hex>`` UUID on every node.
    """
    from gtkdm.editor.model import _new_uuid

    def _clone_node(node: Item, *, parent: Item | None, is_root: bool) -> Item:
        cloned = type(node)(
            uuid=_new_uuid(),
            object_class=node.object_class,
            id=node.id,
            parent=parent,
            is_property_child=False if (is_root and clear_root_slot) else node.is_property_child,
            child_name=None if (is_root and clear_root_slot) else node.child_name,
            properties=dict(node.properties),
            property_attrs={k: dict(v) for k, v in node.property_attrs.items()},
            layout=dict(node.layout),
            styles=list(node.styles),
            signals=[dict(sig) for sig in node.signals],
        )
        cloned.children = [
            _clone_node(child, parent=cloned, is_root=False)
            for child in node.children
        ]
        return cloned

    return _clone_node(item, parent=None, is_root=True)


def resolve_ids_and_remap(
    subtree: Item,
    existing_ids: Collection[str],
    *,
    clear_dangling_external: bool = False,
) -> dict[str, str]:
    """Resolve colliding XML ``id`` attributes inside ``subtree`` and remap internal refs.

    Empty ``id``s remain empty. Non-empty ``id``s that do not collide with ``existing_ids``
    or earlier nodes in ``subtree`` are preserved verbatim. Colliding ``id``s match
    ``^(?P<base>.+?)_(?P<num>\\d+)$`` to increment ``<num>``, or append ``_1``, skipping
    any ID already taken.

    Internal references pointing to renamed nodes are updated across
    :data:`SINGLE_ID_REF_PROPERTIES` (normalized with ``name.replace('_', '-')``),
    comma-separated :data:`MULTI_ID_REF_PROPERTIES`, and ``<signal object="...">`` entries.
    Valid external references are left untouched; when ``clear_dangling_external`` is
    ``True``, dangling single-ID references missing from both ``existing_ids`` and
    ``subtree`` are removed.

    :param subtree: Cloned subtree root mutated in place.
    :param existing_ids: Non-empty XML ``id``s already occupied in the destination document.
    :param clear_dangling_external: If ``True``, clear dangling single-ID external refs.
    :returns: Mapping of ``{old_id: new_id}`` for every renamed node in ``subtree``.
    """
    taken: set[str] = {xml_id for xml_id in existing_ids if xml_id}
    rename_map: dict[str, str] = {}

    for node in _iter_subtree(subtree):
        old_id = node.id
        if not old_id:
            continue
        if old_id in taken:
            new_id = _next_available_id(old_id, taken)
            node.id = new_id
            rename_map[old_id] = new_id
            taken.add(new_id)
        else:
            taken.add(old_id)

    for node in _iter_subtree(subtree):
        for prop_name, raw_val in list(node.properties.items()):
            norm = prop_name.replace('_', '-')
            if norm in SINGLE_ID_REF_PROPERTIES:
                ref = raw_val.strip()
                if ref in rename_map:
                    node.properties[prop_name] = rename_map[ref]
                elif clear_dangling_external and ref and ref not in taken:
                    node.properties.pop(prop_name, None)
                    node.property_attrs.pop(prop_name, None)
            elif norm in MULTI_ID_REF_PROPERTIES:
                tokens = [tok.strip() for tok in raw_val.split(',') if tok.strip()]
                new_tokens = [rename_map.get(tok, tok) for tok in tokens]
                if new_tokens != tokens:
                    node.properties[prop_name] = ', '.join(new_tokens)

        for sig in node.signals:
            obj_ref = sig.get('object')
            if obj_ref and obj_ref in rename_map:
                sig['object'] = rename_map[obj_ref]

    return rename_map
