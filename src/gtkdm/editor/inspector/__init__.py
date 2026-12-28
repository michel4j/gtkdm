"""Deep PropertyInspector package for the GtkDM Display Designer.

Pure-Python metadata, classification, and serialization helpers are re-exported
directly without importing ``gi`` or GTK. :class:`PropertyInspector` is loaded
lazily on attribute access so headless Tier 1 tests never require a display.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from gtkdm.editor.inspector.core import (
    ADJUSTMENT_LOWER_LIMIT,
    ADJUSTMENT_UPPER_LIMIT,
    ASSET_PROPERTY_FILTERS,
    COLOR_SEQ_PROPERTIES,
    EXCLUDED_EDITOR_PROPERTIES,
    EXCLUDED_OBJECT_PROPERTIES,
    ICON_SPECS,
    MACRO_PROPERTIES,
    PV_PROPERTIES,
    WIDGET_REF_PROPERTIES,
    MutationKind,
    PropertyDescriptor,
    PropertyKind,
    calc_digits,
    categorize_icons,
    clamp_adjustment_bounds,
    classify_property,
    format_css_classes,
    get_asset_filter,
    is_excluded_property,
    parse_css_classes,
    serialize_property_value,
)

if TYPE_CHECKING:
    from gtkdm.editor.inspector.view import PropertyInspector

__all__ = [
    'ADJUSTMENT_LOWER_LIMIT',
    'ADJUSTMENT_UPPER_LIMIT',
    'ASSET_PROPERTY_FILTERS',
    'COLOR_SEQ_PROPERTIES',
    'EXCLUDED_EDITOR_PROPERTIES',
    'EXCLUDED_OBJECT_PROPERTIES',
    'ICON_SPECS',
    'MACRO_PROPERTIES',
    'MutationKind',
    'PV_PROPERTIES',
    'PropertyDescriptor',
    'PropertyInspector',
    'PropertyKind',
    'WIDGET_REF_PROPERTIES',
    'calc_digits',
    'categorize_icons',
    'clamp_adjustment_bounds',
    'classify_property',
    'format_css_classes',
    'get_asset_filter',
    'is_excluded_property',
    'parse_css_classes',
    'serialize_property_value',
]


def __getattr__(name: str) -> Any:
    """Lazily expose GTK-backed :class:`PropertyInspector` without eager ``gi`` imports."""
    if name == 'PropertyInspector':
        from gtkdm.editor.inspector.view import PropertyInspector

        return PropertyInspector
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
