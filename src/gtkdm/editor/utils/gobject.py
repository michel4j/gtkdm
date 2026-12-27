from __future__ import annotations

import functools
import re
from collections import defaultdict
from typing import Sequence

from gi.repository import GObject
from gtkdm.editor.widgets.window import ROOT_TYPES


@functools.lru_cache
def full_name(cls):
    """
    Generate a full class name, simplifying the module path.

    For example, 'gi.repository.Gtk' becomes 'Gtk'.

    :param cls: The class to get the name for.
    :return: The full name of the class.
    """
    module = cls.__module__
    if module == 'builtins':
        return cls.__qualname__     # avoid outputs like 'builtins.str'
    else:
        # Simplify module path, e.g., 'gi.repository.Gtk' -> 'Gtk'
        module = re.sub(r'^(.*\.)(\w+)$', r'\2', module)
    return module + '.' + cls.__qualname__


@functools.lru_cache
def get_class_properties(cls, original_class) -> dict:
    """
    Fetch and return a dictionary of editable properties for a GObject class.

    This function iterates through all properties of a GObject class, filtering
    for those that are editable, writable, not construct-only, not deprecated,
    and readable. It groups the properties by their owner type.

    :param cls: The GObject class to inspect.
    :param original_class: The original class being impersonated by cls
    :return: A dictionary of property objects, grouped by class name.
    """

    _name_translation = {}
    if original_class:
        _name_translation[full_name(cls)] = full_name(original_class)

    properties = defaultdict(list)

    # iterate through all properties and extract details, skipping properties that
    # are not editable, not writable, construct-only, deprecated, or not readable
    for spec in cls.list_properties():
        not_editable = (
                (not (spec.flags & GObject.ParamFlags.WRITABLE)) or
                (spec.flags & GObject.ParamFlags.CONSTRUCT_ONLY) or
                (spec.flags & GObject.ParamFlags.DEPRECATED) or
                (not (spec.flags & GObject.ParamFlags.READABLE))
        )
        if not_editable:
            continue

        value_type = spec.get_default_value().__class__
        other_type = spec.value_type
        group_name = full_name(spec.owner_type.pytype)
        default_value = spec.get_default_value()
        type_name = spec.__gtype__.name

        # This avoids having separate groups for interfaces like 'Atk.Component'.
        if re.match(r'.+([ai]ble)', group_name):
            group_name = full_name(cls)

        # Handle special cases for property types.
        if other_type.name in ['GStrv']:
            type_name = "GStringList"
            default_value = ""
            value_type = str

        group_name = _name_translation.get(group_name, group_name)
        properties[group_name].append({
            "nick": spec.name,
            "name": spec.name,
            "type_name": type_name,
            "value_type": value_type,
            "default": default_value,
            "spec": spec
        })

    return dict(properties)


def get_object_property(obj, info: dict):
    """
    Fetch and return a property value for a GObject instance.

    Safely retrieves a property's value. If the object is None or the
    property does not exist, it returns the default value from `info`.

    :param obj: The GObject instance.
    :param info: A dictionary containing property information, including 'name' and 'default'.
    :return: The value of the property.
    """

    if obj is None:
        return info.get("default")
    try:
        return obj.get_property(info['name'])
    except (AttributeError, TypeError) as e:
        return info.get("default")


def fetch_properties(obj, owner,  group: bool = False, layout: bool = False) -> list:
    """
    Fetch and return a list of editable properties for a GObject instance.

    This function prepares a list of `PropertyView` objects for a given GObject.
    It can return a flat list or a list grouped by the property's owner class.

    :param obj: The GObject instance.
    :param owner: Reference to the owner model.
    :param group: If True, group properties by their owner class.
    :param layout: If True, indicates these are layout properties.
    :return: A list of `PropertyView` objects.
    """

    if obj is None:
        return []

    # For root widgets, get the class differently since they are being impersonated within the editor.
    if isinstance(obj, ROOT_TYPES):
        original_class = obj.get_class()
    else:
        original_class = None
    properties = get_class_properties(obj.__class__, original_class=original_class)

    if not group:
        # Return a flat list of properties.
        return [
            PropertyView(
                target=obj, owner=owner, layout=layout,
                value=get_object_property(obj, item_info), **item_info
            )
            for group_items in properties.values()
            for item_info in group_items
        ]
    else:
        # Return a list of properties grouped by class.
        return [
            PropertyView(
                owner=owner, layout=layout, value=None,
                nick=group_name, target=None, name=group_name, type_name="",
                value_type=GroupTitle, default="", spec=None,
                children=[
                    PropertyView(
                        target=obj, layout=layout, owner=owner,
                        value=get_object_property(obj, item_info), **item_info
                    )
                    for item_info in group_items
                ]
            )
            for group_name, group_items in properties.items()
        ]


# A set of CSS classes that should not be user-editable.
HIDDEN_STYLES = {'design-selected'}


def save_property(binding, value, user_data):
    """
    A callback function to save a property value when it changes.

    This function is intended to be used as a callback for GObject property
    bindings. When the bound property changes, this function updates the
    underlying GObject's property using the `PropertyView`'s `update_property`
    method.

    :param binding: The GObject binding.
    :param value: The target object of the binding.
    :param user_data: The `PropertyView` instance associated with the binding.
    """
    if isinstance(user_data, PropertyView):
        user_data.update_property(value)


class PropertyView(GObject.Object):
    """
    A GObject wrapper for a property that can be displayed in a property editor.

    This class holds all the necessary information about a property, including its
    name, type, value, and default value. It also provides methods for binding
    the property to a widget for editing.
    """
    owner = GObject.Property(type=object)
    layout = GObject.Property(type=bool, default=False)
    name = GObject.Property(type=str)
    nick = GObject.Property(type=str)
    target = GObject.Property(type=object)
    value_type = GObject.Property(type=object)
    type_name = GObject.Property(type=str)
    spec = GObject.Property(type=object)
    value = GObject.Property()
    default = GObject.Property(type=object)
    children = GObject.Property(type=object)

    def __init__(self, *args, children: Sequence[PropertyView] = (), **kwargs):
        super().__init__(*args, children=children, **kwargs)

    def update_property(self, value):
        """
        Update the underlying GObject's property with a new value.
        """
        # Special handling for 'css-classes'.
        if self.name == 'css-classes':
            self.owner.styles = value
            self.owner.styles = list(set(value) - HIDDEN_STYLES)
            return
        
        # Determine if this is a layout or regular property.
        props = self.owner.layout if self.layout else self.owner.properties
        
        # If the value is not the default, store it. Otherwise, remove it.
        if value != self.default:
            props[self.name] = str(value)
        else:
            props.pop(self.name, None)

    def get_value(self):
        """
        Get the current value of the property from the target object.
        """
        if self.target:
            return self.target.get_property(self.name)
        else:
            return self.default

    def bind_to(
            self, widget, prop_name, flags=GObject.BindingFlags.BIDIRECTIONAL,
            transform_to=None, transform_from=None,
        ):
        """
        Bind a property to a widget property.

        This creates a binding from this property (source) to a widget's
        property (target).

        :param widget: The widget to bind to.
        :param prop_name: The name of the property on the widget to bind.
        :param transform_from: A function to convert the widget value to the target value.
        :param transform_to: A function to convert the target value to the widget value.
        :param flags: GObject binding flags.
        """
        if self.target:
            self.target.bind_property(
                self.name, widget, prop_name, flags, transform_to, transform_from, self
            )
            self.target.bind_property(
                self.name, self, "value", GObject.BindingFlags.DEFAULT, save_property, None, self
            )

    def bind_from(
            self, widget, prop_name, flags=GObject.BindingFlags.BIDIRECTIONAL,
            transform_to=None, transform_from=None,
        ):
        """
        Bind a property to a widget property in the opposite direction.

        This creates a binding from a widget's property (source) to this
        property (target).

        :param widget: The widget to bind from.
        :param prop_name: The name of the property on the widget to bind.
        :param transform_from: A function to convert the widget value to the target value.
        :param transform_to: A function to convert the target value to the widget value.
        :param flags: GObject binding flags.
        """
        if self.target:
            widget.bind_property(
                prop_name, self.target, self.name, flags, transform_from, transform_to, self
            )


class GroupTitle:
    """
    A marker class used to identify group titles in the property editor.
    """
    ...
