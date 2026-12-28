from __future__ import annotations

from functools import lru_cache

import gi
gi.require_version('Gtk', '4.0')
from gi.repository import Gtk, GObject


_BOUNDED_PARAM_TYPES = frozenset({
    'GParamInt',
    'GParamUInt',
    'GParamLong',
    'GParamULong',
    'GParamInt64',
    'GParamUInt64',
    'GParamFloat',
    'GParamDouble',
})


def _create_property_descriptor(pspec) -> GObject.Property:
    """Create a ``GObject.Property`` descriptor mirroring ``pspec``.

    Forwards ``pspec.value_type.pytype`` (materializing lazy GI enums via
    ``get_default_value()``) and numeric ``minimum``/``maximum`` bounds so
    mimicked ``GtkWindow`` properties such as ``gravity``, ``default-width``,
    and ``default-height`` retain their real types and ranges.

    :param pspec: Source ``GParamSpec``.
    :returns: Configured ``GObject.Property`` descriptor.
    """
    p_name = pspec.name
    p_default = pspec.get_default_value()

    def getter(self):
        return self._property_storage.get(p_name, p_default)

    def setter(self, value):
        self._property_storage[p_name] = value

    # Remove STATIC flags so GObject doesn't assume the string pointers are static C-strings
    flags = pspec.flags & ~(
        GObject.ParamFlags.STATIC_NAME
        | GObject.ParamFlags.STATIC_NICK
        | GObject.ParamFlags.STATIC_BLURB
    )

    prop_type = pspec.value_type.pytype or pspec.value_type
    kwargs: dict = {
        'type': prop_type,
        'default': p_default,
        'flags': flags,
        'nick': str(pspec.nick),
        'blurb': str(pspec.blurb),
        'getter': getter,
        'setter': setter,
    }
    if pspec.__gtype__.name in _BOUNDED_PARAM_TYPES:
        if hasattr(pspec, 'minimum'):
            kwargs['minimum'] = pspec.minimum
        if hasattr(pspec, 'maximum'):
            kwargs['maximum'] = pspec.maximum

    return GObject.Property(**kwargs)


class MimicType(type(GObject.Object)):
    def __new__(cls, name, bases, attrs):
        if not bases:
            return super().__new__(cls, name, bases, attrs)

        target = bases[0]
        real_bases = bases[1:]

        # Introspection: Filter existing properties
        known_prop_names = set()
        for base in real_bases:
            if hasattr(base, '__gtype__'):
                known_prop_names.update(p.name for p in GObject.list_properties(base))

        target_props = GObject.list_properties(target)

        # Setup Storage Initialization
        original_init = attrs.get('__init__')

        def wrapped_init(self, *args, **kwargs):
            self._property_storage = {}
            if original_init:
                original_init(self, *args, **kwargs)
            else:
                super(type(self), self).__init__(*args, **kwargs)

        attrs['__init__'] = wrapped_init

        # Generate Properties
        for pspec in target_props:
            if pspec.name in known_prop_names:
                continue

            try:
                prop = _create_property_descriptor(pspec)
                py_attr_name = pspec.name.replace('-', '_')
                attrs[py_attr_name] = prop
            except TypeError:
                continue

        # Set the GType name ---
        attrs['__gtype_name__'] = name

        return super().__new__(cls, name, real_bases, attrs)

    @staticmethod
    @lru_cache
    def create(name, target_gtype, base_gtype=Gtk.Widget, extra_attrs=None):
        """
        Factory wrapper to create the class dynamically.
        """
        if extra_attrs is None:
            extra_attrs = {}

        try:
            existing = GObject.type_from_name(name)
            if existing != GObject.TYPE_INVALID and existing.pytype is not None:
                return existing.pytype
        except RuntimeError:
            pass

        return MimicType(name, (target_gtype, base_gtype), extra_attrs)
