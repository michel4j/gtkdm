"""Pure-Python ID-reference catalog, subtree cloning, and reference remapping.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
cloning, collision suffixing, and cross-widget reference remapping run headlessly
in Tier 1 unit tests and share one registry with the property inspector.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Sequence
from dataclasses import dataclass
import re
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from gtkdm.editor.model import Document, Item

__all__ = [
    'CurrentRefStatus',
    'MULTI_ID_REF_PROPERTIES',
    'REF_PROPERTY_SPECS',
    'RefPropertySpec',
    'RefSnapshot',
    'ReferenceCandidate',
    'SINGLE_ID_REF_PROPERTIES',
    'WIDGET_REF_PROPERTIES',
    'classify_current_refs',
    'clone_subtree',
    'generate_auto_id',
    'has_incoming_refs',
    'list_reference_candidates',
    'prune_incoming_refs',
    'resolve_ids_and_remap',
    'restore_ref_snapshot',
    'rewrite_incoming_refs',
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
_GTK_ADW_PREFIX_RE = re.compile(r'^(?:Gtk|Adw)(?=[A-Z])')
_ACRONYM_BOUNDARY_RE = re.compile(r'([A-Z]+)([A-Z][a-z])')
_CAMEL_BOUNDARY_RE = re.compile(r'([a-z0-9])([A-Z])')
_NON_ID_CHARS_RE = re.compile(r'[^a-z0-9_]+')

_TOP_LEVEL_POPOVER_CLASSES: frozenset[str] = frozenset({
    'DisplayMenu',
    'GtkPopover',
    'GtkPopoverMenu',
})
_SINGLE_OWNER_POPOVER_PROPS: frozenset[str] = frozenset({'menu', 'popover'})
_HINT_PROPERTIES: tuple[str, ...] = ('label', 'title', 'channel', 'target-channel', 'text', 'icon-name')
_HINT_MAX_CHARS: int = 32


@dataclass(frozen=True)
class RefPropertySpec:
    """Metadata describing an object/widget reference property.

    :param prop_name: Canonical hyphenated property name.
    :param is_multi: ``True`` for multi-target ID lists (e.g. ``widgets``).
    :param target_type: Default target GType name when not overridden by caller metadata.
    :param owner_class: Optional owning class name for class-specific overrides.
    :param is_synthetic: ``True`` for non-GParamSpec properties such as ``GtkSizeGroup.widgets``.
    """

    prop_name: str
    is_multi: bool
    target_type: str
    owner_class: str = ''
    is_synthetic: bool = False


REF_PROPERTY_SPECS: dict[tuple[str, str] | str, RefPropertySpec] = {
    ('HideSwitch', 'widgets'): RefPropertySpec('widgets', True, 'GtkWidget', 'HideSwitch', False),
    ('GtkSizeGroup', 'widgets'): RefPropertySpec('widgets', True, 'GtkWidget', 'GtkSizeGroup', True),
    'widgets': RefPropertySpec('widgets', True, 'GtkWidget'),
    'menu': RefPropertySpec('menu', False, 'GtkPopover'),
    'frame': RefPropertySpec('frame', False, 'DisplayFrame'),
    'mnemonic-widget': RefPropertySpec('mnemonic-widget', False, 'GtkWidget'),
    'adjustment': RefPropertySpec('adjustment', False, 'GtkAdjustment'),
    'hadjustment': RefPropertySpec('hadjustment', False, 'GtkAdjustment'),
    'vadjustment': RefPropertySpec('vadjustment', False, 'GtkAdjustment'),
    'group': RefPropertySpec('group', False, 'GtkCheckButton'),
    'popover': RefPropertySpec('popover', False, 'GtkPopover'),
    'buffer': RefPropertySpec('buffer', False, 'GtkTextBuffer'),
    'stack': RefPropertySpec('stack', False, 'GtkStack'),
}


@dataclass(frozen=True)
class ReferenceCandidate:
    """Eligible target item returned by :func:`list_reference_candidates`.

    :param uuid: Target item's immutable internal ``__<hex>`` UUID.
    :param object_class: Target item's GTK or GtkDM GType class name.
    :param xml_id: Target item's current XML ``id`` (empty string if unnamed).
    :param depth: Zero-based nesting depth in the document tree for indentation.
    :param hint: Collapsed, truncated preview string from label/title/channel/text/icon-name.
    """

    uuid: str
    object_class: str
    xml_id: str
    depth: int
    hint: str


@dataclass(frozen=True)
class CurrentRefStatus:
    """Classification of one currently referenced XML ``id`` token.

    :param xml_id: Trimmed XML ``id`` stored on the source item.
    :param status: One of ``'valid'``, ``'dangling'``, or ``'incompatible'``.
    :param target_uuid: Matched target item UUID when present in the document, else ``None``.
    :param target_class: Matched target item ``object_class`` when present, else ``None``.
    """

    xml_id: str
    status: Literal['valid', 'dangling', 'incompatible']
    target_uuid: str | None = None
    target_class: str | None = None


def generate_auto_id(object_class: str, existing_ids: Collection[str]) -> str:
    """Generate a Blueprint-valid non-colliding ``snake_case_{n}`` XML ``id``.

    Strips a leading ``Gtk`` or ``Adw`` prefix when followed by an uppercase letter,
    converts ``CamelCase`` (including acronyms) to ``snake_case``, and appends the
    lowest unused positive integer starting at ``1``.

    :param object_class: GTK or GtkDM GType class name (e.g. ``'GtkSizeGroup'``).
    :param existing_ids: XML ``id`` values already occupied in the target document.
    :returns: Non-colliding identifier matching ``[a-z][a-z0-9_]*``.
    """
    stripped = _GTK_ADW_PREFIX_RE.sub('', object_class)
    snake = _ACRONYM_BOUNDARY_RE.sub(r'\1_\2', stripped)
    snake = _CAMEL_BOUNDARY_RE.sub(r'\1_\2', snake).lower()
    snake = _NON_ID_CHARS_RE.sub('_', snake).strip('_')
    if not snake:
        snake = 'object'
    elif not ('a' <= snake[0] <= 'z'):
        snake = f'obj_{snake}'

    taken = {eid for eid in existing_ids if eid}
    num = 1
    while f'{snake}_{num}' in taken:
        num += 1
    return f'{snake}_{num}'


def _resolve_ref_spec(owner_class: str, prop_name: str) -> RefPropertySpec | None:
    """Look up :class:`RefPropertySpec` by ``(owner_class, norm_prop)`` then ``norm_prop``."""
    norm = prop_name.replace('_', '-')
    return REF_PROPERTY_SPECS.get((owner_class, norm)) or REF_PROPERTY_SPECS.get(norm)


def _find_prop_key(item: Item, norm_prop: str) -> str | None:
    """Return the existing key in ``item.properties`` matching ``norm_prop``."""
    for key in item.properties:
        if key.replace('_', '-') == norm_prop:
            return key
    return None


def _get_trimmed_prop(item: Item, norm_prop: str) -> str:
    """Return trimmed value of the property matching ``norm_prop``, or ``''``."""
    key = _find_prop_key(item, norm_prop)
    if key is None:
        return ''
    return item.properties[key].strip()


def _extract_hint(item: Item) -> str:
    """Extract a whitespace-collapsed, 32-char-truncated preview hint for ``item``."""
    for prop in _HINT_PROPERTIES:
        raw = _get_trimmed_prop(item, prop)
        if not raw:
            continue
        collapsed = ' '.join(raw.split())
        if collapsed:
            if len(collapsed) > _HINT_MAX_CHARS:
                return f'{collapsed[:_HINT_MAX_CHARS - 1]}…'
            return collapsed
    return ''


def _is_base_eligible(
    doc: Document,
    source: Item,
    candidate: Item,
    norm_prop: str,
    target_type: str,
    *,
    is_compatible: Callable[[str, str], bool],
    source_ancestors: set[str],
) -> bool:
    """Evaluate shared target-eligibility rules excluding ownership and cycle checks."""
    from gtkdm.editor.model import DESIGN_PLACEHOLDER_CLASS, WINDOW_CLASSES

    if candidate is source:
        return False
    if candidate.object_class == DESIGN_PLACEHOLDER_CLASS:
        return False
    if candidate.object_class in WINDOW_CLASSES:
        return False
    if not is_compatible(candidate.object_class, target_type):
        return False
    if norm_prop in MULTI_ID_REF_PROPERTIES and doc.is_protected_root(candidate):
        return False
    if (
        target_type == 'GtkWidget'
        and candidate.parent is None
        and candidate.object_class in _TOP_LEVEL_POPOVER_CLASSES
    ):
        return False
    if source.object_class == 'HideSwitch' and norm_prop == 'widgets' and candidate.uuid in source_ancestors:
        return False
    return True


def _ancestor_uuids(item: Item) -> set[str]:
    """Return UUIDs of all strict ancestors of ``item``."""
    ancestors: set[str] = set()
    cur = item.parent
    while cur is not None:
        ancestors.add(cur.uuid)
        cur = cur.parent
    return ancestors


def _resolve_target_type(owner_class: str, norm_prop: str, target_type: str | None) -> str:
    """Resolve effective target GType name from explicit override or :data:`REF_PROPERTY_SPECS`."""
    if target_type is not None:
        return target_type
    spec = _resolve_ref_spec(owner_class, norm_prop)
    if spec is None:
        raise ValueError(f'Unknown reference property: {norm_prop!r}')
    return spec.target_type


def list_reference_candidates(
    doc: Document,
    source_uuid: str,
    prop_name: str,
    *,
    is_compatible: Callable[[str, str], bool],
    target_type: str | None = None,
) -> list[ReferenceCandidate]:
    """Enumerate eligible reference targets in document tree pre-order.

    Enforces GType compatibility (via the required keyword-only ``is_compatible``
    predicate), self/placeholder/window exclusions, protected-root exclusion for
    multi-ref ``widgets`` lists, top-level popover shell exclusion on generic
    ``GtkWidget`` refs, ``HideSwitch`` ancestor exclusion, single-owner ``menu``/
    ``popover`` filtering, and transitive ``group`` cycle exclusion.

    :param doc: Display document to search.
    :param source_uuid: UUID of the item owning the reference property.
    :param prop_name: Reference property name (hyphen or underscore spelling).
    :param is_compatible: Required predicate ``(candidate_class, target_type) -> bool``.
    :param target_type: Optional explicit target GType overriding :data:`REF_PROPERTY_SPECS`.
    :returns: Tree-ordered list of :class:`ReferenceCandidate` entries.
    :raises KeyError: If ``source_uuid`` is not registered in ``doc``.
    :raises ValueError: If ``target_type`` is ``None`` and ``prop_name`` has no registry spec.
    """
    source = doc._require_item(source_uuid)
    norm = prop_name.replace('_', '-')
    resolved_target_type = _resolve_target_type(source.object_class, norm, target_type)
    source_ancestors = _ancestor_uuids(source) if (source.object_class == 'HideSwitch' and norm == 'widgets') else set()

    claimed_popovers: set[str] = set()
    source_current_popover = ''
    if norm in _SINGLE_OWNER_POPOVER_PROPS:
        source_current_popover = _get_trimmed_prop(source, norm)
        for other in doc.registry.values():
            if other is source:
                continue
            for key, raw_val in other.properties.items():
                if key.replace('_', '-') in _SINGLE_OWNER_POPOVER_PROPS:
                    ref = raw_val.strip()
                    if ref:
                        claimed_popovers.add(ref)

    group_map: dict[str, str] = {}
    if norm == 'group':
        for node in doc.registry.values():
            if node.id:
                target_ref = _get_trimmed_prop(node, 'group')
                if target_ref:
                    group_map[node.id] = target_ref

    def _group_reaches_source(candidate: Item) -> bool:
        cur_ref = _get_trimmed_prop(candidate, 'group')
        seen: set[str] = set()
        while cur_ref and cur_ref not in seen:
            if source.id and cur_ref == source.id:
                return True
            if doc.get_item_by_id(cur_ref) is source:
                return True
            seen.add(cur_ref)
            cur_ref = group_map.get(cur_ref, '')
        return False

    candidates: list[ReferenceCandidate] = []

    def _walk(node: Item, depth: int) -> None:
        if _is_base_eligible(
            doc,
            source,
            node,
            norm,
            resolved_target_type,
            is_compatible=is_compatible,
            source_ancestors=source_ancestors,
        ):
            excluded = False
            if (
                norm in _SINGLE_OWNER_POPOVER_PROPS
                and node.id
                and node.id in claimed_popovers
                and node.id != source_current_popover
            ):
                excluded = True
            elif norm == 'group' and _group_reaches_source(node):
                excluded = True
            if not excluded:
                candidates.append(
                    ReferenceCandidate(
                        uuid=node.uuid,
                        object_class=node.object_class,
                        xml_id=node.id,
                        depth=depth,
                        hint=_extract_hint(node),
                    )
                )
        for child in node.children:
            _walk(child, depth + 1)

    for top in doc.objects:
        _walk(top, 0)
    return candidates


def classify_current_refs(
    doc: Document,
    source_uuid: str,
    prop_name: str,
    *,
    is_compatible: Callable[[str, str], bool],
    target_type: str | None = None,
) -> list[CurrentRefStatus]:
    """Classify every currently referenced XML ``id`` on ``source_uuid`` for ``prop_name``.

    :param doc: Display document containing ``source_uuid``.
    :param source_uuid: UUID of the item owning the reference property.
    :param prop_name: Reference property name (hyphen or underscore spelling).
    :param is_compatible: Required predicate ``(candidate_class, target_type) -> bool``.
    :param target_type: Optional explicit target GType overriding :data:`REF_PROPERTY_SPECS`.
    :returns: Ordered list of :class:`CurrentRefStatus` entries for each referenced ID token.
    :raises KeyError: If ``source_uuid`` is not registered in ``doc``.
    :raises ValueError: If ``target_type`` is ``None`` and ``prop_name`` has no registry spec.
    """
    source = doc._require_item(source_uuid)
    norm = prop_name.replace('_', '-')
    resolved_target_type = _resolve_target_type(source.object_class, norm, target_type)
    source_ancestors = _ancestor_uuids(source) if (source.object_class == 'HideSwitch' and norm == 'widgets') else set()

    if source.object_class == 'GtkSizeGroup' and norm == 'widgets':
        tokens = _dedup_preserve_order(list(source.size_group_widgets))
    elif norm in MULTI_ID_REF_PROPERTIES:
        raw = _get_trimmed_prop(source, norm)
        tokens = _dedup_preserve_order(raw.split(',')) if raw else []
    else:
        raw = _get_trimmed_prop(source, norm)
        tokens = [raw] if raw else []

    statuses: list[CurrentRefStatus] = []
    for xml_id in tokens:
        target = doc.get_item_by_id(xml_id)
        if target is None:
            statuses.append(CurrentRefStatus(xml_id=xml_id, status='dangling'))
        elif _is_base_eligible(
            doc,
            source,
            target,
            norm,
            resolved_target_type,
            is_compatible=is_compatible,
            source_ancestors=source_ancestors,
        ):
            statuses.append(
                CurrentRefStatus(
                    xml_id=xml_id,
                    status='valid',
                    target_uuid=target.uuid,
                    target_class=target.object_class,
                )
            )
        else:
            statuses.append(
                CurrentRefStatus(
                    xml_id=xml_id,
                    status='incompatible',
                    target_uuid=target.uuid,
                    target_class=target.object_class,
                )
            )
    return statuses


@dataclass(frozen=True)
class RefSnapshot:
    """Lossless snapshot of incoming-reference edits for atomic undo.

    :param properties: Tuples of ``(item_uuid, prop_key, had_prop, old_value, old_attrs)``.
    :param size_group_widgets: Tuples of ``(item_uuid, old_widget_id_list)``.
    :param signals: Tuples of ``(item_uuid, signal_index, had_object_attr, old_object_value)``.
    """

    properties: tuple[tuple[str, str, bool, str | None, dict[str, str] | None], ...] = ()
    size_group_widgets: tuple[tuple[str, list[str]], ...] = ()
    signals: tuple[tuple[str, int, bool, str | None], ...] = ()

    def __bool__(self) -> bool:
        """Return ``True`` when at least one reference entry was mutated."""
        return bool(self.properties or self.size_group_widgets or self.signals)


def has_incoming_refs(doc: Document, target_ids: Collection[str]) -> bool:
    """Return ``True`` if any item in ``doc`` references any ID in ``target_ids``.

    Checks :data:`SINGLE_ID_REF_PROPERTIES`, :data:`MULTI_ID_REF_PROPERTIES`,
    ``size_group_widgets``, and ``<signal object="...">``.

    :param doc: Display document to scan.
    :param target_ids: Non-empty XML ``id`` strings to search for.
    :returns: ``True`` if at least one reference matches.
    """
    targets = {tid for tid in target_ids if tid}
    if not targets:
        return False
    for item in doc.registry.values():
        for prop_name, raw_val in item.properties.items():
            norm = prop_name.replace('_', '-')
            if norm in SINGLE_ID_REF_PROPERTIES:
                if raw_val.strip() in targets:
                    return True
            elif norm in MULTI_ID_REF_PROPERTIES:
                if any(tok.strip() in targets for tok in raw_val.split(',') if tok.strip()):
                    return True
        if any(wid.strip() in targets for wid in item.size_group_widgets if wid.strip()):
            return True
        if any(sig.get('object') in targets for sig in item.signals):
            return True
    return False


def rewrite_incoming_refs(doc: Document, old_id: str, new_id: str) -> RefSnapshot:
    """Rewrite all incoming references from ``old_id`` to ``new_id`` across ``doc``.

    Matches property keys via ``replace('_', '-')`` while preserving original key
    spelling. Deduplicates multi-ID lists and ``size_group_widgets`` in order.
    Updates ``sig['object']`` on matching ``<signal>`` entries.

    :param doc: Display document mutated in place.
    :param old_id: Previous XML ``id`` to replace.
    :param new_id: Replacement XML ``id``.
    :returns: Lossless :class:`RefSnapshot` for :func:`restore_ref_snapshot`.
    """
    if not old_id or not new_id or old_id == new_id:
        return RefSnapshot()

    prop_snaps: list[tuple[str, str, bool, str | None, dict[str, str] | None]] = []
    sg_snaps: list[tuple[str, list[str]]] = []
    sig_snaps: list[tuple[str, int, bool, str | None]] = []

    for item in doc.registry.values():
        for prop_name, raw_val in list(item.properties.items()):
            norm = prop_name.replace('_', '-')
            if norm in SINGLE_ID_REF_PROPERTIES:
                if raw_val.strip() == old_id:
                    old_attrs = dict(item.property_attrs[prop_name]) if prop_name in item.property_attrs else None
                    prop_snaps.append((item.uuid, prop_name, True, raw_val, old_attrs))
                    item.properties[prop_name] = new_id
            elif norm in MULTI_ID_REF_PROPERTIES:
                tokens = [tok.strip() for tok in raw_val.split(',') if tok.strip()]
                if old_id in tokens:
                    old_attrs = dict(item.property_attrs[prop_name]) if prop_name in item.property_attrs else None
                    prop_snaps.append((item.uuid, prop_name, True, raw_val, old_attrs))
                    new_tokens = _dedup_preserve_order([new_id if tok == old_id else tok for tok in tokens])
                    item.properties[prop_name] = ', '.join(new_tokens)

        if any(wid.strip() == old_id for wid in item.size_group_widgets):
            sg_snaps.append((item.uuid, list(item.size_group_widgets)))
            item.size_group_widgets = _dedup_preserve_order(
                [new_id if wid.strip() == old_id else wid for wid in item.size_group_widgets]
            )

        for sig_idx, sig in enumerate(item.signals):
            if sig.get('object') == old_id:
                sig_snaps.append((item.uuid, sig_idx, True, sig['object']))
                sig['object'] = new_id

    return RefSnapshot(
        properties=tuple(prop_snaps),
        size_group_widgets=tuple(sg_snaps),
        signals=tuple(sig_snaps),
    )


def prune_incoming_refs(doc: Document, removed_ids: Collection[str]) -> RefSnapshot:
    """Remove all incoming references to IDs in ``removed_ids`` across ``doc``.

    Matches property keys via ``replace('_', '-')`` while preserving original key
    spelling. Pops emptied single-ID and multi-ID properties (along with their
    ``property_attrs``), filters ``size_group_widgets``, and pops only the
    ``'object'`` attribute on matching ``<signal>`` entries so handler bindings
    remain intact.

    :param doc: Display document mutated in place.
    :param removed_ids: XML ``id`` strings whose incoming references should be removed.
    :returns: Lossless :class:`RefSnapshot` for :func:`restore_ref_snapshot`.
    """
    targets = {rid for rid in removed_ids if rid}
    if not targets:
        return RefSnapshot()

    prop_snaps: list[tuple[str, str, bool, str | None, dict[str, str] | None]] = []
    sg_snaps: list[tuple[str, list[str]]] = []
    sig_snaps: list[tuple[str, int, bool, str | None]] = []

    for item in doc.registry.values():
        for prop_name, raw_val in list(item.properties.items()):
            norm = prop_name.replace('_', '-')
            if norm in SINGLE_ID_REF_PROPERTIES:
                if raw_val.strip() in targets:
                    old_attrs = dict(item.property_attrs[prop_name]) if prop_name in item.property_attrs else None
                    prop_snaps.append((item.uuid, prop_name, True, raw_val, old_attrs))
                    item.properties.pop(prop_name, None)
                    item.property_attrs.pop(prop_name, None)
            elif norm in MULTI_ID_REF_PROPERTIES:
                tokens = [tok.strip() for tok in raw_val.split(',') if tok.strip()]
                if any(tok in targets for tok in tokens):
                    old_attrs = dict(item.property_attrs[prop_name]) if prop_name in item.property_attrs else None
                    prop_snaps.append((item.uuid, prop_name, True, raw_val, old_attrs))
                    new_tokens = _dedup_preserve_order([tok for tok in tokens if tok not in targets])
                    if new_tokens:
                        item.properties[prop_name] = ', '.join(new_tokens)
                    else:
                        item.properties.pop(prop_name, None)
                        item.property_attrs.pop(prop_name, None)

        if any(wid.strip() in targets for wid in item.size_group_widgets):
            sg_snaps.append((item.uuid, list(item.size_group_widgets)))
            item.size_group_widgets = _dedup_preserve_order(
                [wid for wid in item.size_group_widgets if wid.strip() not in targets]
            )

        for sig_idx, sig in enumerate(item.signals):
            if sig.get('object') in targets:
                sig_snaps.append((item.uuid, sig_idx, True, sig['object']))
                sig.pop('object', None)

    return RefSnapshot(
        properties=tuple(prop_snaps),
        size_group_widgets=tuple(sg_snaps),
        signals=tuple(sig_snaps),
    )


def restore_ref_snapshot(doc: Document, snapshot: RefSnapshot) -> None:
    """Restore incoming references recorded in ``snapshot`` onto ``doc``.

    :param doc: Display document mutated in place.
    :param snapshot: Snapshot returned by :func:`rewrite_incoming_refs` or :func:`prune_incoming_refs`.
    """
    for item_uuid, prop_key, had_prop, old_val, old_attrs in snapshot.properties:
        item = doc.get_item(item_uuid)
        if item is None:
            continue
        if had_prop and old_val is not None:
            item.properties[prop_key] = old_val
            if old_attrs is not None:
                item.property_attrs[prop_key] = dict(old_attrs)
            else:
                item.property_attrs.pop(prop_key, None)
        else:
            item.properties.pop(prop_key, None)
            item.property_attrs.pop(prop_key, None)

    for item_uuid, old_list in snapshot.size_group_widgets:
        item = doc.get_item(item_uuid)
        if item is None:
            continue
        item.size_group_widgets = list(old_list)

    for item_uuid, sig_idx, had_obj, old_obj in snapshot.signals:
        item = doc.get_item(item_uuid)
        if item is None or sig_idx >= len(item.signals):
            continue
        if had_obj and old_obj is not None:
            item.signals[sig_idx]['object'] = old_obj
        else:
            item.signals[sig_idx].pop('object', None)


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


def _dedup_preserve_order(tokens: Sequence[str]) -> list[str]:
    """Return stripped non-empty tokens deduplicated in first-seen order."""
    result: list[str] = []
    seen: set[str] = set()
    for raw in tokens:
        tok = raw.strip()
        if not tok or tok in seen:
            continue
        seen.add(tok)
        result.append(tok)
    return result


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
            size_group_widgets=list(node.size_group_widgets),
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
    comma-separated :data:`MULTI_ID_REF_PROPERTIES` (deduplicated in order),
    ``size_group_widgets`` (deduplicated in order), and ``<signal object="...">`` entries.
    Valid external references are left untouched; when ``clear_dangling_external`` is
    ``True``, dangling external refs missing from both ``existing_ids`` and ``subtree``
    are removed from single-ID refs, ``size_group_widgets``, and multi-ID refs (popping
    emptied multi-ID properties and their ``property_attrs``).

    :param subtree: Cloned subtree root mutated in place.
    :param existing_ids: Non-empty XML ``id``s already occupied in the destination document.
    :param clear_dangling_external: If ``True``, clear dangling external refs.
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
                mapped = [rename_map.get(tok, tok) for tok in tokens]
                if clear_dangling_external:
                    mapped = [tok for tok in mapped if tok in taken]
                new_tokens = _dedup_preserve_order(mapped)
                if clear_dangling_external and not new_tokens:
                    node.properties.pop(prop_name, None)
                    node.property_attrs.pop(prop_name, None)
                elif new_tokens != tokens:
                    node.properties[prop_name] = ', '.join(new_tokens)

        if node.size_group_widgets:
            mapped_sg = [rename_map.get(tok.strip(), tok.strip()) for tok in node.size_group_widgets if tok.strip()]
            if clear_dangling_external:
                mapped_sg = [tok for tok in mapped_sg if tok in taken]
            new_sg = _dedup_preserve_order(mapped_sg)
            if new_sg != node.size_group_widgets:
                node.size_group_widgets = new_sg

        for sig in node.signals:
            obj_ref = sig.get('object')
            if obj_ref and obj_ref in rename_map:
                sig['object'] = rename_map[obj_ref]

    return rename_map
