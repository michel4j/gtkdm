"""Pure-Python GTK 3 to GTK 4 ``.ui`` XML migration engine for GtkDM Displays.

Handles both legacy GtkDM class/property removals and renames as well as
GTK 3 → GTK 4 ``Gtk.Builder`` XML structural transforms without requiring an
external ``gtk4-builder-tool`` binary.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
import re
import xml.etree.ElementTree as ET

SCHEMA_LIB: str = 'gtkdm'
CURRENT_SCHEMA_VERSION: int = 3

_SCHEMA_VERSION_RE = re.compile(r'^(\d+)\.(\d+)$')


class UnsupportedSchemaVersionError(ValueError):
    """Raised when a Display declares a GtkDM schema version unsupported by this build."""


def format_schema_version(version: int) -> str:
    """Format an integer GtkDM schema version as a ``Gtk.Builder`` ``major.minor`` string.

    :param version: Non-negative integer schema version.
    :returns: ``Gtk.Builder``-compatible ``"<version>.0"`` string.
    :raises ValueError: If ``version`` is negative.
    """
    if isinstance(version, bool) or not isinstance(version, int) or version < 0:
        raise ValueError(f'Schema version must be a non-negative integer, got {version!r}')
    return f'{version}.0'


def parse_schema_version(raw: str) -> int:
    """Parse a ``<requires lib="gtkdm" version="..."/>`` version string into an integer.

    :param raw: Version attribute value in ``"<major>.0"`` format.
    :returns: Parsed integer schema version.
    :raises ValueError: If ``raw`` is not in ``"<major>.<minor>"`` numeric format.
    :raises UnsupportedSchemaVersionError: If ``raw`` specifies a non-zero minor version.
    """
    match = _SCHEMA_VERSION_RE.match((raw or '').strip())
    if not match:
        raise ValueError(f'Invalid GtkDM schema version {raw!r}; expected "<major>.<minor>"')
    major = int(match.group(1))
    minor = int(match.group(2))
    if minor != 0:
        raise UnsupportedSchemaVersionError(
            f'Unsupported GtkDM schema version {raw!r}; only "<major>.0" versions are supported'
        )
    return major


def get_schema_version(root: ET.Element) -> int:
    """Read the GtkDM schema version from an ``<interface>`` root element.

    Unversioned documents (no ``<requires lib="gtkdm" .../>`` tag) return ``0``.

    :param root: ``<interface>`` XML element.
    :returns: Integer schema version (``0`` if unversioned).
    :raises ValueError: If a ``gtkdm`` ``<requires>`` tag has a missing or malformed ``version``.
    :raises UnsupportedSchemaVersionError: If a ``gtkdm`` ``<requires>`` tag has a non-zero minor version.
    """
    versions: list[int] = []
    for req in root.findall('./requires'):
        if req.get('lib') == SCHEMA_LIB:
            raw = req.get('version')
            if raw is None:
                raise ValueError('GtkDM <requires> element is missing required "version" attribute')
            versions.append(parse_schema_version(raw))
    return max(versions) if versions else 0


def set_schema_version(root: ET.Element, version: int = CURRENT_SCHEMA_VERSION) -> bool:
    """Stamp ``<requires lib="gtkdm" version="<version>.0"/>`` on an ``<interface>`` element.

    Updates an existing ``gtkdm`` ``<requires>`` tag in place (removing duplicates)
    or inserts a new one immediately after existing ``<requires>`` tags.

    :param root: ``<interface>`` XML element.
    :param version: Integer schema version to record.
    :returns: ``True`` if the XML element tree was modified, ``False`` otherwise.
    """
    formatted = format_schema_version(version)
    existing = [req for req in root.findall('./requires') if req.get('lib') == SCHEMA_LIB]
    if existing:
        modified = False
        first = existing[0]
        if first.get('version') != formatted:
            first.set('version', formatted)
            modified = True
        for dup in existing[1:]:
            root.remove(dup)
            modified = True
        return modified

    insert_idx = 0
    for idx, child in enumerate(list(root)):
        if child.tag == 'requires':
            insert_idx = idx + 1
    req = ET.Element('requires', {'lib': SCHEMA_LIB, 'version': formatted})
    root.insert(insert_idx, req)
    return True

# Legacy GtkDM-specific class/property migrations (append-only for compatibility)
REMOVE: dict[str, dict[str, list[str]] | list[str]] = {
    'properties': {
        'DisplayFrame': ['shadow-type', 'label', 'shadow'],
        'Vessel': ['label-format'],
        'TextMonitor': ['color'],
        'ArrayMonitor': ['color'],
        'TextPanel': ['color'],
        'LineMonitor': ['color'],
        'TextEntryMonitor': ['color'],
    },
    'classes': [],
}

RENAME: dict[str, dict[str, dict[str, str]]] = {
    'classes': {},
    'properties': {},
}

V2_TO_V3_PROPERTY_RENAMES: dict[str, dict[str, str]] = {
    'TextMonitor': {'prec': 'precision', 'sci': 'scientific'},
    'ArrayMonitor': {'prec': 'precision', 'sci': 'scientific'},
    'TextPanel': {'prec': 'precision', 'sci': 'scientific'},
    'TextControl': {'prec': 'precision', 'sci': 'scientific'},
    'TextEntryMonitor': {
        'prec': 'precision',
        'sci': 'scientific',
        'tgt-channel': 'target-channel',
        'fbk-channel': 'feedback-channel',
    },
}

# GTK 3 properties removed in GTK 4 (keyed by normalized hyphenated name)
GTK3_REMOVED_GLOBAL_PROPS: set[str] = {
    'events',
    'double-buffered',
    'app-paintable',
    'no-show-all',
    'can-default',
    'has-default',
    'is-focus',
    'expand',
    'resize-mode',
}

GTK3_REMOVED_BY_CLASS: dict[str, set[str]] = {
    'GtkWindow': {
        'window-position',
        'type-hint',
        'skip-taskbar-hint',
        'skip-pager-hint',
        'has-resize-grip',
        'gravity',
        'icon-name',
        'urgency-hint',
        'accept-focus',
        'focus-on-map',
    },
    'GtkButton': {'always-show-image', 'relief', 'image-position', 'use-stock', 'receives-default'},
    'GtkToggleButton': {'always-show-image', 'relief', 'image-position', 'use-stock', 'receives-default', 'draw-indicator'},
    'GtkCheckButton': {'always-show-image', 'relief', 'image-position', 'use-stock', 'receives-default', 'draw-indicator'},
    'GtkFrame': {'shadow-type'},
    'GtkViewport': {'shadow-type'},
    'GtkEntry': {'shadow-type'},
    'GtkLabel': {'angle', 'track-visited-links', 'xpad', 'ypad'},
    'GtkImage': {'stock', 'icon-size'},
}

ALIGNMENT_PADDING_MAP: dict[str, str] = {
    'top-padding': 'margin-top',
    'bottom-padding': 'margin-bottom',
    'left-padding': 'margin-start',
    'right-padding': 'margin-end',
}

GRID_PACKING_MAP: dict[str, str] = {
    'left-attach': 'column',
    'top-attach': 'row',
    'width': 'column-span',
    'height': 'row-span',
}


def _norm(name: str) -> str:
    """Normalize a GTK property name from underscore to hyphen form."""
    return name.replace('_', '-')


def _is_truthy(text: str | None) -> bool:
    """Return ``True`` when a GtkBuilder boolean property string is truthy."""
    return (text or '').strip().lower() in {'true', '1', 'yes'}


def _get_prop(obj: ET.Element, norm_name: str) -> ET.Element | None:
    """Find a direct ``<property>`` child on ``obj`` matching ``norm_name``."""
    for prop in obj.findall('./property'):
        if _norm(prop.get('name', '')) == norm_name:
            return prop
    return None


def _ensure_prop(obj: ET.Element, name: str, value: str) -> bool:
    """Set ``<property name=name>value</property>`` on ``obj`` if absent.

    :returns: ``True`` if a new property element was added.
    """
    if _get_prop(obj, _norm(name)) is not None:
        return False
    prop = ET.Element('property', name=name)
    prop.text = value
    # Insert before <layout>, <style>, <child>, <signal>
    insert_idx = 0
    for idx, child in enumerate(list(obj)):
        if child.tag == 'property':
            insert_idx = idx + 1
    obj.insert(insert_idx, prop)
    return True


def _ensure_layout(obj: ET.Element) -> ET.Element:
    """Return existing ``<layout>`` child on ``obj`` or create and append one."""
    layout = obj.find('./layout')
    if layout is None:
        layout = ET.SubElement(obj, 'layout')
    return layout


def _set_layout_prop(obj: ET.Element, name: str, value: str) -> None:
    """Set a ``<property>`` inside ``obj``'s ``<layout>`` element."""
    layout = _ensure_layout(obj)
    for prop in layout.findall('./property'):
        if _norm(prop.get('name', '')) == _norm(name):
            prop.text = value
            return
    prop = ET.SubElement(layout, 'property', name=name)
    prop.text = value


def _migrate_requires(root: ET.Element) -> bool:
    """Update ``<requires>`` tags for GTK 4 and drop Glade-only ``gtkdmplugin``."""
    modified = False
    for req in list(root.findall('./requires')):
        lib = req.get('lib', '')
        ver = req.get('version', '')
        if lib == 'gtk+':
            req.set('lib', 'gtk')
            req.set('version', '4.0')
            modified = True
        elif lib == 'gtk' and not ver.startswith('4.'):
            req.set('version', '4.0')
            modified = True
        elif lib == 'gtkdmplugin':
            root.remove(req)
            modified = True
    return modified


def _migrate_notebook_children(notebook: ET.Element) -> bool:
    """Convert GTK 3 ``GtkNotebook`` page + ``<child type="tab">`` pairs to ``GtkNotebookPage``."""
    children = list(notebook.findall('./child'))
    if not any(c.get('type') == 'tab' or c.find('./packing') is not None for c in children):
        return False

    modified = False
    new_children: list[ET.Element] = []
    i = 0
    while i < len(children):
        child = children[i]
        if child.get('type') == 'tab':
            i += 1
            continue
        page_obj = child.find('./object')
        if page_obj is None:
            i += 1
            modified = True
            continue

        tab_obj = None
        if i + 1 < len(children) and children[i + 1].get('type') == 'tab':
            tab_obj = children[i + 1].find('./object')
            i += 2
        else:
            i += 1

        wrapper = ET.Element('child')
        page = ET.SubElement(wrapper, 'object', {'class': 'GtkNotebookPage'})
        child_prop = ET.SubElement(page, 'property', {'name': 'child'})
        child_prop.append(page_obj)
        if tab_obj is not None:
            tab_prop = ET.SubElement(page, 'property', {'name': 'tab'})
            tab_prop.append(tab_obj)
        new_children.append(wrapper)
        modified = True

    if modified:
        for child in children:
            notebook.remove(child)
        for wrapper in new_children:
            notebook.append(wrapper)
    return modified


def _migrate_packing(parent_obj: ET.Element) -> bool:
    """Convert GTK 3 ``<packing>`` blocks on children of ``parent_obj`` to GTK 4 equivalents."""
    parent_class = parent_obj.get('class', '')
    modified = False

    if parent_class == 'GtkNotebook':
        return _migrate_notebook_children(parent_obj)

    orientation_prop = _get_prop(parent_obj, 'orientation')
    is_vertical = (orientation_prop is not None and (orientation_prop.text or '').strip() == 'vertical')

    for child in list(parent_obj.findall('./child')):
        # Strip Glade <placeholder/> children
        if child.find('./placeholder') is not None and child.find('./object') is None:
            parent_obj.remove(child)
            modified = True
            continue

        packing = child.find('./packing')
        if packing is None:
            continue

        child_obj = child.find('./object')
        props = {
            _norm(p.get('name', '')): (p.text or '').strip()
            for p in packing.findall('./property')
        }

        if child_obj is not None:
            if parent_class == 'GtkBox':
                if _is_truthy(props.get('expand')):
                    _ensure_prop(child_obj, 'vexpand' if is_vertical else 'hexpand', 'True')
                padding = props.get('padding')
                if padding and padding != '0':
                    if is_vertical:
                        _ensure_prop(child_obj, 'margin-top', padding)
                        _ensure_prop(child_obj, 'margin-bottom', padding)
                    else:
                        _ensure_prop(child_obj, 'margin-start', padding)
                        _ensure_prop(child_obj, 'margin-end', padding)
            elif parent_class == 'GtkGrid':
                for old_key, new_key in GRID_PACKING_MAP.items():
                    if old_key in props:
                        _set_layout_prop(child_obj, new_key, props[old_key])
            elif parent_class in {'Layout', 'GtkFixed'}:
                x = props.get('x', '0')
                y = props.get('y', '0')
                if x != '0' or y != '0':
                    _set_layout_prop(child_obj, 'transform', f'translate({x}, {y})')
            elif parent_class == 'GtkHeaderBar':
                if props.get('pack-type') == 'end':
                    child.set('type', 'end')

        child.remove(packing)
        modified = True

    return modified


def _migrate_object_properties(obj: ET.Element) -> bool:
    """Migrate removed/renamed GTK 3 and GtkDM properties on a single ``<object>``."""
    obj_class = obj.get('class', '')
    modified = False

    # Legacy class-specific renames
    rename_map = RENAME['properties'].get(obj_class, {})
    legacy_remove = {_norm(p) for p in REMOVE['properties'].get(obj_class, [])}
    gtk3_remove = GTK3_REMOVED_BY_CLASS.get(obj_class, set())

    for prop in list(obj.findall('./property')):
        raw_name = prop.get('name', '')
        norm_name = _norm(raw_name)
        text = prop.text

        if raw_name in rename_map:
            prop.set('name', rename_map[raw_name])
            modified = True
            continue

        if norm_name in legacy_remove or norm_name in gtk3_remove or norm_name in GTK3_REMOVED_GLOBAL_PROPS:
            obj.remove(prop)
            modified = True
            continue

        if norm_name == 'visible' and _is_truthy(text):
            obj.remove(prop)
            modified = True
            continue

        if norm_name == 'border-width':
            val = (text or '').strip()
            obj.remove(prop)
            if val and val != '0':
                for edge in ('margin-top', 'margin-bottom', 'margin-start', 'margin-end'):
                    _ensure_prop(obj, edge, val)
            modified = True
            continue

        if norm_name == 'margin-left':
            prop.set('name', 'margin-start')
            modified = True
            continue

        if norm_name == 'margin-right':
            prop.set('name', 'margin-end')
            modified = True
            continue

        if obj_class == 'GtkScrolledWindow' and norm_name == 'shadow-type':
            val = (text or '').strip().lower()
            prop.set('name', 'has-frame')
            prop.text = 'False' if val == 'none' else 'True'
            modified = True
            continue

    return modified


def _align_from_float(value: str | None) -> str:
    """Map a GTK 3 ``GtkAlignment`` float alignment (0..1) to a GTK 4 ``GtkAlign`` name."""
    try:
        num = float((value or '').strip())
    except ValueError:
        return 'center'
    if num <= 0.0:
        return 'start'
    if num >= 1.0:
        return 'end'
    return 'center'


def _add_margin(obj: ET.Element, name: str, delta: str) -> None:
    """Add integer ``delta`` to ``obj``'s margin property ``name`` (or set it if absent)."""
    val = delta.strip()
    if not val or val == '0':
        return
    existing = _get_prop(obj, _norm(name))
    if existing is None:
        _ensure_prop(obj, name, val)
        return
    try:
        existing.text = str(int((existing.text or '0').strip()) + int(val))
    except ValueError:
        pass


def _unwrap_alignments(root: ET.Element) -> bool:
    """Replace removed GTK 3 ``GtkAlignment`` wrappers with their child widget.

    Transfers padding, margins, alignment, expand flags, and ``<layout>``
    constraints from each ``GtkAlignment`` onto its wrapped child object.
    """
    modified = False
    # Walk parents bottom-up so nested GtkAlignment widgets unwrap cleanly.
    nodes = list(root.iter())
    for parent in reversed(nodes):
        for idx, elem in enumerate(list(parent)):
            if elem.tag != 'object' or elem.get('class') != 'GtkAlignment':
                continue
            inner_child = elem.find('./child')
            inner_obj = inner_child.find('./object') if inner_child is not None else None
            if inner_obj is None:
                parent.remove(elem)
                modified = True
                continue

            props = {
                _norm(p.get('name', '')): (p.text or '').strip()
                for p in elem.findall('./property')
            }

            for pad_prop, margin_prop in ALIGNMENT_PADDING_MAP.items():
                if pad_prop in props:
                    _add_margin(inner_obj, margin_prop, props[pad_prop])

            for margin_prop in ('margin-top', 'margin-bottom', 'margin-start', 'margin-end'):
                if margin_prop in props:
                    _add_margin(inner_obj, margin_prop, props[margin_prop])

            for passthrough in ('halign', 'valign', 'hexpand', 'vexpand'):
                if passthrough in props:
                    _ensure_prop(inner_obj, passthrough, props[passthrough])

            if 'xscale' in props:
                try:
                    if float(props['xscale']) == 0.0:
                        _ensure_prop(inner_obj, 'halign', _align_from_float(props.get('xalign', '0.5')))
                except ValueError:
                    pass

            if 'yscale' in props:
                try:
                    if float(props['yscale']) == 0.0:
                        _ensure_prop(inner_obj, 'valign', _align_from_float(props.get('yalign', '0.5')))
                except ValueError:
                    pass

            layout = elem.find('./layout')
            if layout is not None and inner_obj.find('./layout') is None:
                inner_obj.append(layout)

            parent.remove(elem)
            parent.insert(idx, inner_obj)
            modified = True

    return modified


def _migrate_v0_to_v1(tree: ET.ElementTree) -> bool:
    """Migrate an unversioned (schema v0) ``.ui`` ``ElementTree`` in place to GTK 4 schema v1."""
    root = tree.getroot()
    modified = False

    if _migrate_requires(root):
        modified = True

    # Legacy class renames
    for obj_type, to_rename in RENAME['classes'].items():
        for obj in root.findall(f".//object[@class='{obj_type}']"):
            obj_class = obj.attrib['class']
            if obj_class in to_rename:
                obj.attrib['class'] = to_rename[obj_class]
                modified = True

    # Migrate properties & packing on every <object>
    for obj in list(root.iter('object')):
        if _migrate_object_properties(obj):
            modified = True
        if _migrate_packing(obj):
            modified = True

    if _unwrap_alignments(root):
        modified = True

    return modified


def _migrate_v1_to_v2(tree: ET.ElementTree) -> bool:
    """Strip legacy GTK 3 ``can-focus`` properties that block descendant focus in GTK 4.

    In GTK 3 (Glade), ``can-focus`` controlled per-widget keyboard focusability
    and was serialized as ``False`` on containers. In GTK 4, ``can-focus``
    defaults to ``True`` and setting it ``False`` on any ancestor blocks focus
    and editing on all descendant widgets such as ``GtkEntry``.
    """
    root = tree.getroot()
    modified = False
    for obj in root.iter('object'):
        for prop in list(obj.findall('./property')):
            if _norm(prop.get('name', '')) == 'can-focus':
                obj.remove(prop)
                modified = True
    return modified


def _migrate_v2_to_v3(tree: ET.ElementTree) -> bool:
    """Rename obscure numeric and channel properties to explicit canonical names.

    Renames ``prec`` → ``precision`` and ``sci`` → ``scientific`` on
    ``TextMonitor``, ``ArrayMonitor``, ``TextPanel``, ``TextControl``, and
    ``TextEntryMonitor``, plus ``tgt-channel`` → ``target-channel`` and
    ``fbk-channel`` → ``feedback-channel`` on ``TextEntryMonitor``. When the
    new property is already present on the same ``<object>``, the existing new
    property wins and the legacy property is dropped.

    :param tree: Parsed GtkBuilder XML ``ElementTree``.
    :returns: ``True`` if any property element was renamed or removed.
    """
    root = tree.getroot()
    modified = False
    for obj in root.iter('object'):
        renames = V2_TO_V3_PROPERTY_RENAMES.get(obj.get('class', ''))
        if not renames:
            continue
        for prop in list(obj.findall('./property')):
            norm_name = _norm(prop.get('name', ''))
            new_name = renames.get(norm_name)
            if new_name is None:
                continue
            if _get_prop(obj, new_name) is not None:
                obj.remove(prop)
            else:
                prop.set('name', new_name)
            modified = True
    return modified


# Ordered step migrations: key ``v`` migrates schema version ``v`` -> ``v + 1``.
SCHEMA_MIGRATIONS: dict[int, Callable[[ET.ElementTree], bool]] = {
    0: _migrate_v0_to_v1,
    1: _migrate_v1_to_v2,
    2: _migrate_v2_to_v3,
}


def migrate_tree(
    tree: ET.ElementTree,
    *,
    target_version: int = CURRENT_SCHEMA_VERSION,
    migrations: Mapping[int, Callable[[ET.ElementTree], bool]] | None = None,
) -> bool:
    """Migrate a parsed ``.ui`` ``ElementTree`` in place up to ``target_version``.

    Applies registered schema migration steps sequentially from the document's
    current version to ``target_version`` and stamps ``<requires lib="gtkdm" version="..."/>``.
    Preserves ``{macro}`` placeholders in ``<property>`` text verbatim.

    :param tree: Parsed GtkBuilder XML ``ElementTree``.
    :param target_version: Target integer schema version (defaults to :data:`CURRENT_SCHEMA_VERSION`).
    :param migrations: Optional override mapping of ``from_version -> step(tree) -> bool``.
    :returns: ``True`` if any changes were made, ``False`` otherwise.
    :raises UnsupportedSchemaVersionError: If the document's schema version exceeds ``target_version``.
    """
    root = tree.getroot()
    current = get_schema_version(root)
    if current > target_version:
        raise UnsupportedSchemaVersionError(
            f'Document schema version {current} is newer than supported version {target_version}'
        )
    if current == target_version:
        return False

    steps = SCHEMA_MIGRATIONS if migrations is None else migrations
    modified = False
    while current < target_version:
        step = steps.get(current)
        if step is not None and step(tree):
            modified = True
        current += 1

    if set_schema_version(root, target_version):
        modified = True

    return modified


def migrate_xml(
    xml_text: str,
    *,
    target_version: int = CURRENT_SCHEMA_VERSION,
    migrations: Mapping[int, Callable[[ET.ElementTree], bool]] | None = None,
) -> tuple[str, bool]:
    """Migrate a ``.ui`` XML string up to ``target_version``.

    :param xml_text: Input ``.ui`` XML document string.
    :param target_version: Target integer schema version (defaults to :data:`CURRENT_SCHEMA_VERSION`).
    :param migrations: Optional override mapping of ``from_version -> step(tree) -> bool``.
    :returns: Tuple of ``(migrated_xml_string, was_modified)``.
    :raises UnsupportedSchemaVersionError: If the document's schema version exceeds ``target_version``.
    """
    root = ET.fromstring(xml_text)
    tree = ET.ElementTree(root)
    modified = migrate_tree(tree, target_version=target_version, migrations=migrations)
    ET.indent(tree, space='  ')
    output = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding='unicode') + '\n'
    return output, modified
