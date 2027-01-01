"""Pure-Python core for the GtkDM Display Designer :class:`PropertyInspector`.

This module intentionally has zero ``gi``, GTK, Adwaita, or EPICS imports so
classification, XML serialization, numeric clamping, CSS parsing, asset filter
resolution, and icon categorization run headlessly in Tier 1 unit tests.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import math
import re
from typing import Any

from gtkdm.editor.model.refs import WIDGET_REF_PROPERTIES, CurrentRefStatus, ReferenceCandidate

__all__ = [
    'ADJUSTMENT_LOWER_LIMIT',
    'ADJUSTMENT_UPPER_LIMIT',
    'ASSET_PROPERTY_FILTERS',
    'BOUNDED_PARAM_TYPES',
    'COLOR_SEQ_PROPERTIES',
    'EXCLUDED_CLASS_PROPERTIES',
    'EXCLUDED_EDITOR_PROPERTIES',
    'EXCLUDED_OBJECT_PROPERTIES',
    'FLOAT_PARAM_TYPES',
    'ICON_SPECS',
    'INT_PARAM_TYPES',
    'MACRO_PROPERTIES',
    'MutationKind',
    'PV_PROPERTIES',
    'PropertyDescriptor',
    'PropertyKind',
    'SYNTHETIC_WIDGET_LIST_PARAM_TYPE',
    'WIDGET_REF_PROPERTIES',
    'calc_digits',
    'categorize_icons',
    'clamp_adjustment_bounds',
    'classify_property',
    'filter_reference_candidates',
    'flag_member_nick',
    'format_css_classes',
    'format_ref_summary',
    'get_asset_filter',
    'is_excluded_property',
    'parse_css_classes',
    'serialize_property_value',
]

SYNTHETIC_WIDGET_LIST_PARAM_TYPE: str = 'SyntheticWidgetList'

ADJUSTMENT_LOWER_LIMIT: float = -1e9
ADJUSTMENT_UPPER_LIMIT: float = 1e9
_MAX_EXACT_SPAN: float = 1e6

INT_PARAM_TYPES: frozenset[str] = frozenset({
    'GParamInt',
    'GParamUInt',
    'GParamLong',
    'GParamULong',
    'GParamInt64',
    'GParamUInt64',
})

FLOAT_PARAM_TYPES: frozenset[str] = frozenset({
    'GParamFloat',
    'GParamDouble',
})

BOUNDED_PARAM_TYPES: frozenset[str] = INT_PARAM_TYPES | FLOAT_PARAM_TYPES

PV_PROPERTIES: frozenset[str] = frozenset({
    'channel',
    'target-channel',
    'feedback-channel',
    'state-channel',
    'on-channel',
    'off-channel',
})

MACRO_PROPERTIES: frozenset[str] = frozenset({'macros'})
COLOR_SEQ_PROPERTIES: frozenset[str] = frozenset({'colors'})

EXCLUDED_EDITOR_PROPERTIES: frozenset[str] = frozenset({
    'template',
    'type-name',
    'properties',
})

EXCLUDED_OBJECT_PROPERTIES: frozenset[str] = frozenset({
    'child',
    'start-child',
    'end-child',
    'label-widget',
    'titlebar',
    'layout-manager',
    'cursor',
    'application',
    'display',
    'transient-for',
    'default-widget',
    'focus-widget',
    'extra-menu',
    'content',
    'visible-child',
    'input-interceptor',
})

# Class-specific exclusions for properties broken or duplicated in the editor.
# On GTK 4.24.2, GtkNotebookPage::tab-label desyncs with set_tab_label_text() and
# breaks nb.get_tab_label(), and GtkNotebookPage::position duplicates the synthetic
# Layout-tab position row.
EXCLUDED_CLASS_PROPERTIES: dict[str, frozenset[str]] = {
    'GtkNotebookPage': frozenset({'tab-label', 'position'}),
}

ASSET_PROPERTY_FILTERS: dict[tuple[str, str] | str, tuple[str, tuple[str, ...]]] = {
    ('Symbol', 'file'): ('Symbol Files', ('*.sym',)),
    ('DisplayMenuItem', 'file'): ('Display Files', ('*.ui', '*.blp')),
    ('Plot', 'specs'): ('Plot Specifications', ('*.plot', '*.yml', '*.yaml')),
    ('Diagram', 'pixbuf'): ('Image Files', ('*.svg', '*.png', '*.jpg', '*.jpeg', '*.gif', '*.webp')),
    'display': ('Display Files', ('*.ui', '*.blp')),
    'file': ('Display or Symbol Files', ('*.ui', '*.sym', '*.blp')),
    'specs': ('Plot Specifications', ('*.plot', '*.yml', '*.yaml')),
    'pixbuf': ('Image Files', ('*.svg', '*.png', '*.jpg', '*.jpeg', '*.gif', '*.webp')),
}

_STRING_ASSET_PROPS: frozenset[str] = frozenset({'display', 'file', 'specs', 'pixbuf'})

_CSS_SPLIT_RE = re.compile(r'[\s,]+')

# Icon categories extracted from the Freedesktop Icon Naming Specification.
ICON_SPECS: dict[str, list[str]] = {
    'actions': [
        'address-book-new', 'application-exit', 'appointment-new', 'call-start', 'call-stop', 'contact-new',
        'document-new', 'document-open', 'document-open-recent', 'document-page-setup', 'document-print',
        'document-print-preview', 'document-properties', 'document-revert', 'document-save', 'document-save-as',
        'document-send', 'edit-clear', 'edit-copy', 'edit-cut', 'edit-delete', 'edit-find', 'edit-find-replace',
        'edit-paste', 'edit-redo', 'edit-select-all', 'edit-undo', 'folder-new', 'format-indent-less',
        'format-indent-more', 'format-justify-center', 'format-justify-fill', 'format-justify-left',
        'format-justify-right', 'format-text-direction-ltr', 'format-text-direction-rtl', 'format-text-bold',
        'format-text-italic', 'format-text-underline', 'format-text-strikethrough', 'go-bottom', 'go-down',
        'go-first', 'go-home', 'go-jump', 'go-last', 'go-next', 'go-previous', 'go-top', 'go-up', 'help-about',
        'help-contents', 'help-faq', 'insert-image', 'insert-link', 'insert-object', 'insert-text', 'list-add',
        'list-remove', 'mail-forward', 'mail-mark-important', 'mail-mark-junk', 'mail-mark-notjunk',
        'mail-mark-read', 'mail-mark-unread', 'mail-message-new', 'mail-reply-all', 'mail-reply-sender',
        'mail-send', 'mail-send-receive', 'media-eject', 'media-playback-pause', 'media-playback-start',
        'media-playback-stop', 'media-record', 'media-seek-backward', 'media-seek-forward',
        'media-skip-backward', 'media-skip-forward', 'object-flip-horizontal', 'object-flip-vertical',
        'object-rotate-left', 'object-rotate-right', 'process-stop', 'system-lock-screen', 'system-log-out',
        'system-run', 'system-search', 'system-reboot', 'system-shutdown', 'tools-check-spelling',
        'view-fullscreen', 'view-refresh', 'view-restore', 'view-sort-ascending', 'view-sort-descending',
        'window-close', 'window-new', 'zoom-fit-best', 'zoom-in', 'zoom-original', 'zoom-out',
    ],
    'applications': [
        'accessories-calculator', 'accessories-character-map', 'accessories-dictionary', 'accessories-text-editor',
        'help-browser', 'multimedia-volume-control', 'preferences-desktop-accessibility',
        'preferences-desktop-font', 'preferences-desktop-keyboard', 'preferences-desktop-locale',
        'preferences-desktop-multimedia', 'preferences-desktop-screensaver', 'preferences-desktop-theme',
        'preferences-desktop-wallpaper', 'system-file-manager', 'system-software-install',
        'system-software-update', 'utilities-system-monitor', 'utilities-terminal',
        'applications-accessories', 'applications-development', 'applications-engineering',
        'applications-games', 'applications-graphics', 'applications-internet', 'applications-multimedia',
        'applications-office', 'applications-other', 'applications-science', 'applications-system',
        'applications-utilities', 'preferences-desktop', 'preferences-desktop-peripherals',
        'preferences-desktop-personal', 'preferences-other', 'preferences-system',
        'preferences-system-network', 'system-help',
    ],
    'devices': [
        'audio-card', 'audio-input-microphone', 'battery', 'camera-photo', 'camera-video', 'camera-web',
        'computer', 'drive-harddisk', 'drive-optical', 'drive-removable-media', 'input-gaming',
        'input-keyboard', 'input-mouse', 'input-tablet', 'media-flash', 'media-floppy', 'media-optical',
        'media-tape', 'modem', 'multimedia-player', 'network-wired', 'network-wireless', 'pda', 'phone',
        'printer', 'scanner', 'video-display',
    ],
    'emotes': [
        'face-angel', 'face-angry', 'face-cool', 'face-crying', 'face-devilish', 'face-embarrassed', 'face-kiss',
        'face-laugh', 'face-monkey', 'face-plain', 'face-raspberry', 'face-sad', 'face-sick', 'face-smile',
        'face-smile-big', 'face-smirk', 'face-surprise', 'face-tired', 'face-uncertain', 'face-wink',
        'face-worried',
    ],
    'content': [
        'application-x-executable', 'audio-x-generic', 'font-x-generic', 'image-x-generic',
        'package-x-generic', 'text-html', 'text-x-generic', 'text-x-generic-template', 'text-x-script',
        'video-x-generic', 'x-office-address-book', 'x-office-calendar', 'x-office-document',
        'x-office-presentation', 'x-office-spreadsheet', 'folder', 'folder-remote', 'network-server',
        'network-workgroup', 'start-here', 'user-bookmarks', 'user-desktop', 'user-home', 'user-trash',
        'emblem-default', 'emblem-documents', 'emblem-downloads', 'emblem-favorite', 'emblem-important',
        'emblem-mail', 'emblem-photos', 'emblem-readonly', 'emblem-shared', 'emblem-symbolic-link',
        'emblem-synchronized', 'emblem-system', 'emblem-unreadable',
    ],
    'status': [
        'appointment-missed', 'appointment-soon', 'audio-volume-high', 'audio-volume-low', 'audio-volume-medium',
        'audio-volume-muted', 'battery-caution', 'battery-low', 'dialog-error', 'dialog-information',
        'dialog-password', 'dialog-question', 'dialog-warning', 'folder-drag-accept', 'folder-open',
        'folder-visiting', 'image-loading', 'image-missing', 'mail-attachment', 'mail-unread', 'mail-read',
        'mail-replied', 'mail-signed', 'mail-signed-verified', 'media-playlist-repeat', 'media-playlist-shuffle',
        'network-error', 'network-idle', 'network-offline', 'network-receive', 'network-transmit',
        'network-transmit-receive', 'printer-error', 'printer-printing', 'security-high', 'security-medium',
        'security-low', 'software-update-available', 'software-update-urgent', 'sync-error',
        'sync-synchronizing', 'task-due', 'task-past-due', 'user-available', 'user-away', 'user-idle',
        'user-offline', 'user-trash-full', 'weather-clear', 'weather-clear-night', 'weather-few-clouds',
        'weather-few-clouds-night', 'weather-fog', 'weather-overcast', 'weather-severe-alert', 'weather-showers',
        'weather-showers-scattered', 'weather-snow', 'weather-storm',
    ],
}

_ICON_SPECS_REGEX: dict[str, re.Pattern[str]] = {
    category: re.compile(r'|'.join(rf'(.*?{token}.*?)' for token in tokens))
    for category, tokens in ICON_SPECS.items()
}


class PropertyKind(StrEnum):
    """Canonical classification of an inspectable GObject or layout property."""

    SCALAR = 'scalar'
    ENUM = 'enum'
    FLAGS = 'flags'
    RGBA = 'rgba'
    TRANSFORM = 'transform'
    CSS_CLASSES = 'css-classes'
    ICON = 'icon'
    PV = 'pv'
    MACRO = 'macro'
    COLOR_SEQ = 'color-seq'
    ASSET = 'asset'
    WIDGET_REF = 'widget-ref'
    READONLY = 'readonly'


class MutationKind(StrEnum):
    """Notification category emitted by :class:`PropertyInspector` after a command commits."""

    IN_PLACE = 'in-place'
    TREE = 'tree'
    REBUILD = 'rebuild'


@dataclass(frozen=True)
class PropertyDescriptor:
    """Pure-Python metadata describing a single introspected property.

    :param name: Canonical hyphenated GObject property name.
    :param nick: Display label for the property.
    :param kind: Classified :class:`PropertyKind`.
    :param param_type_name: ``GParamSpec`` GType name (e.g. ``'GParamString'``).
    :param value_type_name: Value GType name (e.g. ``'gchararray'``, ``'GdkRGBA'``).
    :param owner_class: Canonical owner class name (e.g. ``'Symbol'``, ``'GtkButton'``).
    :param default: Default value from the ``GParamSpec`` (or canonical nick for enums).
    :param minimum: Numeric lower bound, if applicable.
    :param maximum: Numeric upper bound, if applicable.
    :param is_layout: ``True`` when the property belongs to a ``Gtk.LayoutChild``.
    """

    name: str
    nick: str
    kind: PropertyKind
    param_type_name: str
    value_type_name: str
    owner_class: str = ''
    default: Any = None
    minimum: float | None = None
    maximum: float | None = None
    is_layout: bool = False


def is_excluded_property(
    prop_name: str,
    param_type_name: str,
    is_root_mimic: bool = False,
    owner_class: str = '',
) -> bool:
    """Return ``True`` if a property should be hidden from the inspector.

    :param prop_name: Hyphenated GObject property name.
    :param param_type_name: ``GParamSpec`` GType name.
    :param is_root_mimic: ``True`` when inspecting a ``Root`` mimic.
    :param owner_class: Short class name owning or displaying the property.
    :returns: ``True`` when excluded.
    """
    norm = prop_name.replace('_', '-')
    if is_root_mimic and norm in EXCLUDED_EDITOR_PROPERTIES:
        return True
    if param_type_name == 'GParamObject' and norm in EXCLUDED_OBJECT_PROPERTIES:
        return True
    class_excluded = EXCLUDED_CLASS_PROPERTIES.get(owner_class)
    if class_excluded is not None and norm in class_excluded:
        return True
    return False


def classify_property(
    prop_name: str,
    param_type_name: str,
    value_type_name: str,
    owner_class: str = '',
) -> PropertyKind:
    """Classify a property into its canonical :class:`PropertyKind`.

    :param prop_name: Canonical hyphenated property name.
    :param param_type_name: ``GParamSpec`` GType name.
    :param value_type_name: Underlying value GType name.
    :param owner_class: Canonical owner class name.
    :returns: Matching :class:`PropertyKind`.
    """
    name = prop_name.replace('_', '-')

    if value_type_name == 'GStrv' or name == 'css-classes':
        return PropertyKind.CSS_CLASSES
    if value_type_name == 'GdkRGBA':
        return PropertyKind.RGBA
    if value_type_name == 'GskTransform':
        return PropertyKind.TRANSFORM
    if param_type_name == 'GParamEnum':
        return PropertyKind.ENUM
    if param_type_name == 'GParamFlags':
        return PropertyKind.FLAGS

    if param_type_name == SYNTHETIC_WIDGET_LIST_PARAM_TYPE:
        return PropertyKind.WIDGET_REF

    if param_type_name == 'GParamObject':
        if name == 'pixbuf' and (owner_class == 'Diagram' or value_type_name == 'GdkPixbuf'):
            return PropertyKind.ASSET
        if name in WIDGET_REF_PROPERTIES:
            return PropertyKind.WIDGET_REF
        return PropertyKind.READONLY

    if param_type_name == 'GParamString':
        if name in PV_PROPERTIES:
            return PropertyKind.PV
        if name in MACRO_PROPERTIES:
            return PropertyKind.MACRO
        if name in COLOR_SEQ_PROPERTIES:
            return PropertyKind.COLOR_SEQ
        if name in _STRING_ASSET_PROPS:
            return PropertyKind.ASSET
        if name in WIDGET_REF_PROPERTIES:
            return PropertyKind.WIDGET_REF
        if 'icon-name' in name:
            return PropertyKind.ICON
        return PropertyKind.SCALAR

    if param_type_name in BOUNDED_PARAM_TYPES or param_type_name in {'GParamBoolean', 'GParamUnichar'}:
        return PropertyKind.SCALAR

    return PropertyKind.READONLY


def get_asset_filter(owner_class: str, prop_name: str) -> tuple[str, tuple[str, ...]]:
    """Return ``(label, glob_patterns)`` for an asset property.

    Looks up ``(owner_class, prop_name)`` first, falling back to ``prop_name``
    and finally ``('All Files', ('*',))``.

    :param owner_class: Canonical owner class name (e.g. ``'Symbol'``).
    :param prop_name: Canonical hyphenated property name.
    :returns: Tuple of human-readable filter label and filename glob patterns.
    """
    norm_prop = prop_name.replace('_', '-')
    short_owner = owner_class.rsplit('.', 1)[-1] if owner_class else ''
    if (short_owner, norm_prop) in ASSET_PROPERTY_FILTERS:
        return ASSET_PROPERTY_FILTERS[(short_owner, norm_prop)]
    if norm_prop in ASSET_PROPERTY_FILTERS:
        return ASSET_PROPERTY_FILTERS[norm_prop]
    return ('All Files', ('*',))


def calc_digits(min_val: float, max_val: float, steps: int = 10) -> tuple[int, float]:
    """Calculate SpinButton decimal places and step increment for a numeric range.

    Safely falls back to ``(2, 0.1)`` when the span is non-finite, zero, or
    exceeds ``1e6`` (preventing ``OverflowError`` on unbounded ``GParamDouble``
    properties).

    :param min_val: Lower bound.
    :param max_val: Upper bound.
    :param steps: Desired number of steps across the range.
    :returns: ``(digits, step_increment)`` tuple.
    """
    if not (math.isfinite(min_val) and math.isfinite(max_val)):
        return (2, 0.1)
    try:
        span = abs(max_val - min_val)
    except OverflowError:
        return (2, 0.1)
    if not math.isfinite(span) or span == 0.0 or span > _MAX_EXACT_SPAN:
        return (2, 0.1)
    increment = span / max(1, steps)
    if increment <= 0.0 or not math.isfinite(increment):
        return (2, 0.1)
    decimal_places = max(0, -math.floor(math.log10(increment)) + 1)
    increment = round(increment, decimal_places)
    return decimal_places, increment


def clamp_adjustment_bounds(min_val: float, max_val: float) -> tuple[float, float]:
    """Clamp numeric ``GParamSpec`` bounds to finite GTK ``Adjustment`` limits.

    :param min_val: Raw lower bound.
    :param max_val: Raw upper bound.
    :returns: ``(lower, upper)`` clamped within ``[-1e9, 1e9]``.
    """
    lower = ADJUSTMENT_LOWER_LIMIT if (not math.isfinite(min_val) or min_val < ADJUSTMENT_LOWER_LIMIT) else float(min_val)
    upper = ADJUSTMENT_UPPER_LIMIT if (not math.isfinite(max_val) or max_val > ADJUSTMENT_UPPER_LIMIT) else float(max_val)
    if lower > upper:
        return (ADJUSTMENT_LOWER_LIMIT, ADJUSTMENT_UPPER_LIMIT)
    return (lower, upper)


def parse_css_classes(text: str) -> list[str]:
    """Split comma- and/or whitespace-separated CSS class input into raw tokens.

    :param text: Raw entry text.
    :returns: Non-empty CSS class tokens in input order.
    """
    return [tok for tok in _CSS_SPLIT_RE.split(text.strip()) if tok]


def format_css_classes(styles: Sequence[str]) -> str:
    """Format a sequence of CSS class names for display in ``ListEntry``.

    :param styles: Ordered CSS class names.
    :returns: Comma-space separated string.
    """
    return ', '.join(styles)


def format_ref_summary(
    statuses: Sequence[CurrentRefStatus],
    *,
    is_multi: bool = False,
) -> tuple[str, str, bool]:
    """Format inline reference picker summary button text, tooltip, and warning flag.

    :param statuses: Ordered :class:`~gtkdm.editor.model.refs.CurrentRefStatus` entries.
    :param is_multi: ``True`` for multi-target lists (``HideSwitch``/``GtkSizeGroup``).
    :returns: Tuple of ``(label, tooltip, has_warning)``.
    """
    if not statuses:
        return ('(none)', '', False)

    if not is_multi:
        item = statuses[0]
        if item.status == 'valid':
            tooltip = f'{item.xml_id} ({item.target_class})' if item.target_class else item.xml_id
            return (item.xml_id, tooltip, False)
        if item.status == 'dangling':
            return (f'{item.xml_id} (missing)', f"Missing target '{item.xml_id}'", True)
        detail = f' ({item.target_class})' if item.target_class else ''
        return (
            f'{item.xml_id} (incompatible)',
            f"Incompatible target '{item.xml_id}'{detail}",
            True,
        )

    valid = [s for s in statuses if s.status == 'valid']
    dangling = [s for s in statuses if s.status == 'dangling']
    incompatible = [s for s in statuses if s.status == 'incompatible']
    has_warning = bool(dangling or incompatible)

    if not has_warning:
        label = ', '.join(s.xml_id for s in valid) if len(valid) <= 2 else f'{len(valid)} widgets'
        tooltip = ', '.join(
            f'{s.xml_id} ({s.target_class})' if s.target_class else s.xml_id
            for s in valid
        )
        return (label, tooltip, False)

    issue_parts: list[str] = []
    if dangling:
        issue_parts.append(f'{len(dangling)} missing')
    if incompatible:
        issue_parts.append(f'{len(incompatible)} incompatible')
    issue_text = ', '.join(issue_parts)

    if not valid:
        label = issue_text
    else:
        base = ', '.join(s.xml_id for s in valid) if len(valid) <= 2 else f'{len(valid)} widgets'
        label = f'{base} ({issue_text})'

    tooltip_lines: list[str] = []
    if valid:
        names = ', '.join(
            f'{s.xml_id} ({s.target_class})' if s.target_class else s.xml_id
            for s in valid
        )
        tooltip_lines.append(f'Valid: {names}')
    if dangling:
        tooltip_lines.append(f"Missing: {', '.join(s.xml_id for s in dangling)}")
    if incompatible:
        names = ', '.join(
            f'{s.xml_id} ({s.target_class})' if s.target_class else s.xml_id
            for s in incompatible
        )
        tooltip_lines.append(f'Incompatible: {names}')
    return (label, '\n'.join(tooltip_lines), True)


def filter_reference_candidates(
    candidates: Sequence[ReferenceCandidate],
    query: str,
) -> list[ReferenceCandidate]:
    """Filter reference candidates by case-insensitive substring match.

    Matches against ``xml_id``, ``object_class``, and ``hint``. Blank queries
    return all candidates in their original order.

    :param candidates: Ordered :class:`~gtkdm.editor.model.refs.ReferenceCandidate` entries.
    :param query: Search query string from the picker popover entry.
    :returns: Filtered list preserving input order.
    """
    needle = query.strip().lower()
    if not needle:
        return list(candidates)
    return [
        cand
        for cand in candidates
        if needle in cand.xml_id.lower()
        or needle in cand.object_class.lower()
        or needle in cand.hint.lower()
    ]


def categorize_icons(names: Sequence[str]) -> dict[str, list[str]]:
    """Group icon names into Freedesktop categories, placing unmatched icons in ``'other'``.

    :param names: Iterable of icon names from an icon theme.
    :returns: Mapping of category name to list of matched icon names.
    """
    categories: dict[str, list[str]] = defaultdict(list)
    for name in names:
        for category, regex in _ICON_SPECS_REGEX.items():
            if regex.match(name):
                categories[category].append(name)
                break
        else:
            categories['other'].append(name)
    return dict(categories)


def _extract_enum_nick(value: Any) -> str | None:
    """Extract canonical enum nick string from an enum member or string."""
    if value is None:
        return None
    if hasattr(value, 'value_nick'):
        return str(value.value_nick)
    if isinstance(value, str):
        return value.strip() or None
    return str(value)


def flag_member_nick(member: Any) -> str:
    """Return the canonical hyphenated nick for a ``GFlags`` enum member.

    :param member: ``GFlags`` member object.
    :returns: Canonical hyphenated flag nick.
    """
    nick = getattr(member, 'first_value_nick', None) or getattr(member, 'value_nick', None)
    if nick:
        return str(nick)
    return str(member.name).replace('_', '-').lower()


def _extract_flags_nicks(value: Any) -> list[str]:
    """Normalize a flags value (sequence of nicks, ``|``-string, or 0) to nick list."""
    if value is None or value == 0 or value == '':
        return []
    if isinstance(value, str):
        return [tok.strip() for tok in value.split('|') if tok.strip()]
    if isinstance(value, Sequence):
        return [str(tok).strip() for tok in value if str(tok).strip()]
    if hasattr(value, 'value_nicks'):
        return list(value.value_nicks)
    return []


def serialize_property_value(descriptor: PropertyDescriptor, value: Any) -> str | None:
    """Serialize ``value`` into canonical GTK 4 ``.ui`` XML text, or ``None`` to omit.

    Returning ``None`` signals that the ``<property>`` element should be removed
    from ``Item.properties`` or ``Item.layout``.

    :param descriptor: Metadata describing the property's type, bounds, and default.
    :param value: Python or GObject value to serialize.
    :returns: Canonical XML string, or ``None`` if equal to default / omitted.
    """
    kind = descriptor.kind
    ptype = descriptor.param_type_name

    if kind in (PropertyKind.CSS_CLASSES, PropertyKind.READONLY):
        return None

    if ptype == 'GParamBoolean':
        bval = bool(value)
        if descriptor.default is not None and bval == bool(descriptor.default):
            return None
        return 'true' if bval else 'false'

    if ptype in INT_PARAM_TYPES:
        if value is None:
            return None
        ival = int(round(float(value)))
        if descriptor.minimum is not None and math.isfinite(descriptor.minimum):
            ival = max(int(descriptor.minimum), ival)
        if descriptor.maximum is not None and math.isfinite(descriptor.maximum):
            ival = min(int(descriptor.maximum), ival)
        if descriptor.default is not None and ival == int(descriptor.default):
            return None
        return str(ival)

    if ptype in FLOAT_PARAM_TYPES:
        if value is None:
            return None
        fval = float(value)
        if not math.isfinite(fval):
            return None
        if descriptor.minimum is not None and math.isfinite(descriptor.minimum):
            fval = max(float(descriptor.minimum), fval)
        if descriptor.maximum is not None and math.isfinite(descriptor.maximum):
            fval = min(float(descriptor.maximum), fval)
        if descriptor.default is not None and math.isfinite(float(descriptor.default)):
            if math.isclose(fval, float(descriptor.default), rel_tol=1e-9, abs_tol=1e-12):
                return None
        return f'{fval:g}'

    if ptype == 'GParamUnichar':
        if value is None or value == 0 or value == '' or value == '\x00':
            return None
        ch = chr(value) if isinstance(value, int) else str(value)[0]
        if ch == '\x00':
            return None
        default_ch = chr(descriptor.default) if isinstance(descriptor.default, int) and descriptor.default > 0 else descriptor.default
        if default_ch is not None and ch == default_ch:
            return None
        return ch

    if kind == PropertyKind.ENUM:
        nick = _extract_enum_nick(value)
        if not nick:
            return None
        default_nick = _extract_enum_nick(descriptor.default)
        if default_nick is not None and nick == default_nick:
            return None
        return nick

    if kind == PropertyKind.FLAGS:
        nicks = _extract_flags_nicks(value)
        default_nicks = _extract_flags_nicks(descriptor.default)
        if nicks == default_nicks:
            return None
        if not nicks:
            return '0'
        return '|'.join(nicks)

    if kind == PropertyKind.RGBA:
        if value is None:
            return None
        text = value.to_string() if hasattr(value, 'to_string') else str(value)
        if not text:
            return None
        default_text = descriptor.default.to_string() if hasattr(descriptor.default, 'to_string') else descriptor.default
        if default_text is not None and text == default_text:
            return None
        return text

    if kind == PropertyKind.TRANSFORM:
        if value is None:
            return None
        text = value.to_string() if hasattr(value, 'to_string') else str(value).strip()
        if not text or text == 'none':
            return None
        return text

    if ptype == 'GParamObject':
        if value is None:
            return None
        text = str(value).strip()
        return text if text else None

    # GParamString (scalar, PV, MACRO, COLOR_SEQ, ASSET, ICON, WIDGET_REF)
    if value is None:
        return None
    text = str(value)
    if descriptor.default is None and text == '':
        return None
    if descriptor.default is not None and text == str(descriptor.default):
        return None
    return text
