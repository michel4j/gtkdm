"""Deep GTK 4 ``PropertyInspector`` view, introspection adapter, and undoable sync."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
import functools
import re
from typing import Any

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gsk, Gtk  # noqa: E402

from gtkdm.editor.inspector.core import (  # noqa: E402
    MutationKind,
    PropertyDescriptor,
    PropertyKind,
    SYNTHETIC_WIDGET_LIST_PARAM_TYPE,
    classify_property,
    flag_member_nick,
    is_excluded_property,
    serialize_property_value,
)
from gtkdm.editor.inspector.editors import (  # noqa: E402
    CleanupFn,
    EditorCallbacks,
    ReferencePickerContext,
    create_editor,
)
from gtkdm.editor.model import (  # noqa: E402
    DESIGN_ROOT_CSS_CLASS,
    Document,
    EDITOR_CSS_CLASSES,
    Item,
    MULTI_ID_REF_PROPERTIES,
    PlaceholderMode,
    SINGLE_ID_REF_PROPERTIES,
    get_container_spec,
    is_ordered_container,
    normalize_styles,
)
from gtkdm.editor.model.commands import (  # noqa: E402
    Command,
    ReparentWidgetCommand,
    SetIdCommand,
    SetMultiReferenceCommand,
    SetPropertyCommand,
    SetReferenceCommand,
    SetStylesCommand,
)
from gtkdm.editor.model.refs import (  # noqa: E402
    CurrentRefStatus,
    REF_PROPERTY_SPECS,
    ReferenceCandidate,
    classify_current_refs,
    list_reference_candidates,
)

__all__ = [
    'PropertyInspector',
    'PropertyRow',
    'full_name',
    'introspect_properties',
]

_SUPPORTED_LAYOUT_MANAGERS = (
    Gtk.FixedLayout,
    Gtk.GridLayout,
    Gtk.OverlayLayout,
)


@functools.lru_cache
def full_name(cls: type) -> str:
    """Return a concise display name for ``cls`` (e.g. ``'Gtk.Box'`` or ``'TextMonitor'``).

    :param cls: Python or GI class.
    :returns: Simplified module-qualified class name.
    """
    module = cls.__module__
    if module == 'builtins':
        return cls.__qualname__
    short_mod = re.sub(r'^(.*\.)(\w+)$', r'\2', module)
    return f'{short_mod}.{cls.__qualname__}'


def _short_class_name(cls: type | None) -> str:
    """Return the unqualified GType/Python class name."""
    if cls is None:
        return ''
    gtype = getattr(cls, '__gtype__', None)
    if gtype is not None and gtype.name:
        return str(gtype.name)
    return cls.__name__


class PropertyRow(GObject.Object):
    """Row model for ``PropertyInspector`` ``Gtk.ColumnView`` tables.

    Represents either a class group header (``is_group=True``) or an individual
    inspectable property with a reactive ``is_default`` GObject property.
    """

    is_default = GObject.Property(type=bool, default=True)

    def __init__(
        self,
        *,
        descriptor: PropertyDescriptor | None = None,
        is_group: bool = False,
        group_name: str = '',
        children: list[PropertyRow] | None = None,
        value: Any = None,
        enum_type: Any = None,
        flags_type: Any = None,
        is_default: bool = True,
        expanded: bool = False,
    ) -> None:
        super().__init__(is_default=is_default)
        self.descriptor = descriptor
        self.is_group = is_group
        self.group_name = group_name
        self.children: list[PropertyRow] = list(children or [])
        self.value = value
        self.enum_type = enum_type
        self.flags_type = flags_type
        self.expanded = expanded

    @property
    def display_label(self) -> str:
        """Return the text displayed in the property-name column."""
        if self.is_group:
            return self.group_name
        return self.descriptor.name if self.descriptor is not None else ''


_EDITOR_SLOT_GROUP = 'Editor'
_EDITOR_SLOT_PROPS = frozenset({'slots', 'columns', 'rows'})
_GRID_LAYOUT_REBUILD_PROPS = frozenset({'column', 'row', 'column-span', 'row-span'})


def _is_synthetic_editor_slot(descriptor: PropertyDescriptor) -> bool:
    """Return ``True`` if ``descriptor`` is an editor-only container slot control."""
    return (
        not descriptor.is_layout
        and descriptor.owner_class == _EDITOR_SLOT_GROUP
        and descriptor.name in _EDITOR_SLOT_PROPS
    )


def _make_editor_slot_group(document: Document, item: Item) -> PropertyRow | None:
    """Build a top ``Editor`` property group for linear/grid container slot counts."""
    spec = get_container_spec(item.object_class)
    if spec is None:
        return None

    if spec.placeholder_mode is PlaceholderMode.LINEAR:
        slots = document.get_linear_slots(item.uuid)
        min_slots = sum(1 for c in item.children if c.child_name is None)
        desc = PropertyDescriptor(
            name='slots',
            nick='Slots',
            kind=PropertyKind.SCALAR,
            param_type_name='GParamInt',
            value_type_name='gint',
            owner_class=_EDITOR_SLOT_GROUP,
            default=slots,
            minimum=min_slots,
            maximum=64,
            is_layout=False,
        )
        return PropertyRow(
            is_group=True,
            group_name=_EDITOR_SLOT_GROUP,
            children=[PropertyRow(descriptor=desc, value=slots, is_default=False)],
            expanded=True,
        )

    if spec.placeholder_mode is PlaceholderMode.GRID:
        cols, rows = document.get_grid_dimensions(item.uuid)
        occ_cols, occ_rows = document.grid_occupied_bounds(item.uuid)
        cols_desc = PropertyDescriptor(
            name='columns',
            nick='Columns',
            kind=PropertyKind.SCALAR,
            param_type_name='GParamInt',
            value_type_name='gint',
            owner_class=_EDITOR_SLOT_GROUP,
            default=cols,
            minimum=max(1, occ_cols),
            maximum=64,
            is_layout=False,
        )
        rows_desc = PropertyDescriptor(
            name='rows',
            nick='Rows',
            kind=PropertyKind.SCALAR,
            param_type_name='GParamInt',
            value_type_name='gint',
            owner_class=_EDITOR_SLOT_GROUP,
            default=rows,
            minimum=max(1, occ_rows),
            maximum=64,
            is_layout=False,
        )
        return PropertyRow(
            is_group=True,
            group_name=_EDITOR_SLOT_GROUP,
            children=[
                PropertyRow(descriptor=cols_desc, value=cols, is_default=False),
                PropertyRow(descriptor=rows_desc, value=rows, is_default=False),
            ],
            expanded=True,
        )

    return None


def _is_synthetic_position(item: Item, descriptor: PropertyDescriptor) -> bool:
    """Return ``True`` if ``descriptor`` is the synthetic child-order ``position`` row."""
    return (
        descriptor.is_layout
        and descriptor.name == 'position'
        and item.parent is not None
        and item.child_name is None
        and is_ordered_container(item.parent.object_class)
    )


def _make_child_position_row(document: Document, item: Item) -> PropertyRow | None:
    """Build a synthetic Layout-tab ``position`` row for children of ordered containers."""
    if item.parent is None or item.child_name is not None:
        return None
    if not is_ordered_container(item.parent.object_class):
        return None
    info = document.child_order_info(item.uuid)
    if info is None:
        return None
    pos, count = info
    descriptor = PropertyDescriptor(
        name='position',
        nick='Position',
        kind=PropertyKind.SCALAR,
        param_type_name='GParamInt',
        value_type_name='gint',
        owner_class=item.parent.object_class,
        default=0,
        minimum=0,
        maximum=max(0, count - 1),
        is_layout=True,
    )
    return PropertyRow(descriptor=descriptor, value=pos, is_default=True)


def _is_synthetic_size_group_widgets(item: Item, descriptor: PropertyDescriptor) -> bool:
    """Return ``True`` if ``descriptor`` is the synthetic ``GtkSizeGroup.widgets`` row."""
    return (
        not descriptor.is_layout
        and item.object_class == 'GtkSizeGroup'
        and descriptor.param_type_name == SYNTHETIC_WIDGET_LIST_PARAM_TYPE
        and descriptor.name == 'widgets'
    )


def _read_property_value(obj: Any, item: Item, descriptor: PropertyDescriptor) -> Any:
    """Safely read a property's current value without triggering broken GTK getters."""
    kind = descriptor.kind
    name = descriptor.name

    if _is_synthetic_position(item, descriptor):
        assert item.parent is not None
        siblings = [c for c in item.parent.children if c.child_name is None]
        return siblings.index(item) if item in siblings else 0

    if kind == PropertyKind.CSS_CLASSES:
        return [s for s in item.styles if s not in EDITOR_CSS_CLASSES]

    if kind == PropertyKind.WIDGET_REF:
        if _is_synthetic_size_group_widgets(item, descriptor):
            return list(item.size_group_widgets)
        if name in item.properties:
            return item.properties[name]
        alt_name = name.replace('-', '_')
        if alt_name in item.properties:
            return item.properties[alt_name]
        return ''

    if descriptor.param_type_name == 'GParamObject' and kind == PropertyKind.ASSET:
        return item.properties.get(name, '')

    if kind == PropertyKind.TRANSFORM:
        if hasattr(obj, 'get_transform'):
            xf = obj.get_transform()
            if xf is not None:
                return xf
        return item.layout.get(name, '')

    try:
        return obj.get_property(name)
    except (AttributeError, TypeError):
        return descriptor.default


def _compute_is_default(item: Item, descriptor: PropertyDescriptor) -> bool:
    """Compute ``is_default`` strictly from model presence."""
    if descriptor.kind == PropertyKind.CSS_CLASSES:
        return not item.styles
    if _is_synthetic_size_group_widgets(item, descriptor):
        return not item.size_group_widgets
    if descriptor.kind == PropertyKind.WIDGET_REF:
        alt_name = descriptor.name.replace('-', '_')
        return descriptor.name not in item.properties and alt_name not in item.properties
    if descriptor.is_layout:
        return descriptor.name not in item.layout
    return descriptor.name not in item.properties


def introspect_properties(
    obj: Any,
    item: Item,
    *,
    group: bool = False,
    is_layout: bool = False,
    original_class: type | None = None,
) -> list[PropertyRow]:
    """Introspect editable properties of ``obj`` into :class:`PropertyRow` trees.

    Uses duck-typed ``obj.get_class()`` (plus optional ``original_class``) to
    attribute mimic/root classes without importing ``widgets/window.py``. Groups
    are ordered most-derived class first (MRO order) with interfaces folded into
    the concrete class, and properties sorted alphabetically within each group.

    :param obj: Live GTK widget or ``Gtk.LayoutChild`` instance, or ``None``.
    :param item: Corresponding pure-Python :class:`~gtkdm.editor.model.Item`.
    :param group: If ``True``, wrap properties under class-group header rows.
    :param is_layout: If ``True``, introspect as ``Gtk.LayoutChild`` properties.
    :param original_class: Optional explicit class override for mimic widgets.
    :returns: List of :class:`PropertyRow` instances.
    """
    if obj is None:
        return []

    has_get_class = callable(getattr(obj, 'get_class', None))
    if original_class is None and has_get_class:
        original_class = obj.get_class()

    cls = obj.__class__
    is_root_mimic = original_class is not None or has_get_class
    concrete_group_name = full_name(original_class) if original_class is not None else full_name(cls)
    concrete_owner_short = _short_class_name(original_class or cls)

    # Build MRO priority map (most-derived first)
    mro_order: dict[str, int] = {}
    for idx, base in enumerate(cls.__mro__):
        gname = concrete_group_name if base is cls else full_name(base)
        if gname not in mro_order:
            mro_order[gname] = idx

    grouped_rows: dict[str, list[PropertyRow]] = defaultdict(list)

    for spec in cls.list_properties():
        flags = spec.flags
        param_type_name = spec.__gtype__.name
        is_write_only_ref = (
            param_type_name == 'GParamObject'
            and spec.name in SINGLE_ID_REF_PROPERTIES
        )
        if (
            not (flags & GObject.ParamFlags.WRITABLE)
            or (not (flags & GObject.ParamFlags.READABLE) and not is_write_only_ref)
            or (flags & GObject.ParamFlags.CONSTRUCT_ONLY)
            or (flags & GObject.ParamFlags.DEPRECATED)
        ):
            continue

        if is_excluded_property(
            spec.name,
            param_type_name,
            is_root_mimic=is_root_mimic,
            owner_class=concrete_owner_short,
        ):
            continue

        # Materialize lazy GI enum/flags wrappers before reading value_type.pytype
        default_val = spec.get_default_value()
        value_gtype = spec.value_type
        value_type_name = value_gtype.name
        pytype = value_gtype.pytype

        if GObject.type_is_a(spec.owner_type, GObject.TYPE_INTERFACE):
            group_name = concrete_group_name
            owner_short = concrete_owner_short
        else:
            owner_pytype = spec.owner_type.pytype
            if owner_pytype is cls or owner_pytype is None:
                group_name = concrete_group_name
                owner_short = concrete_owner_short
            else:
                group_name = full_name(owner_pytype)
                owner_short = _short_class_name(owner_pytype)

        kind = classify_property(spec.name, param_type_name, value_type_name, owner_short)

        descriptor = PropertyDescriptor(
            name=spec.name,
            nick=str(spec.nick or spec.name),
            kind=kind,
            param_type_name=param_type_name,
            value_type_name=value_type_name,
            owner_class=owner_short,
            default=default_val,
            minimum=getattr(spec, 'minimum', None),
            maximum=getattr(spec, 'maximum', None),
            is_layout=is_layout,
        )

        row = PropertyRow(
            descriptor=descriptor,
            value=_read_property_value(obj, item, descriptor),
            enum_type=pytype if kind == PropertyKind.ENUM else None,
            flags_type=pytype if kind == PropertyKind.FLAGS else None,
            is_default=_compute_is_default(item, descriptor),
        )
        grouped_rows[group_name].append(row)

    if not is_layout and item.object_class == 'GtkSizeGroup':
        sg_desc = PropertyDescriptor(
            name='widgets',
            nick='Widgets',
            kind=PropertyKind.WIDGET_REF,
            param_type_name=SYNTHETIC_WIDGET_LIST_PARAM_TYPE,
            value_type_name='GtkWidget',
            owner_class='GtkSizeGroup',
            default='',
            is_layout=False,
        )
        sg_row = PropertyRow(
            descriptor=sg_desc,
            value=list(item.size_group_widgets),
            is_default=not item.size_group_widgets,
        )
        grouped_rows['Gtk.SizeGroup'].append(sg_row)

    ordered_groups = sorted(
        grouped_rows.keys(),
        key=lambda g: (mro_order.get(g, 10_000), g),
    )

    if not group:
        flat: list[PropertyRow] = []
        for gname in ordered_groups:
            flat.extend(sorted(grouped_rows[gname], key=lambda r: r.descriptor.name))
        return flat

    result: list[PropertyRow] = []
    for idx, gname in enumerate(ordered_groups):
        children = sorted(grouped_rows[gname], key=lambda r: r.descriptor.name)
        result.append(
            PropertyRow(
                is_group=True,
                group_name=gname,
                children=children,
                expanded=(idx == 0),
            )
        )
    return result


class _InspectorTable:
    """Internal two-column ``Gtk.ColumnView`` manager with deterministic cell teardown."""

    def __init__(
        self,
        view: Gtk.ColumnView,
        *,
        name_cleanups: dict[Gtk.ListItem, CleanupFn],
        cell_cleanups: dict[Gtk.ListItem, CleanupFn],
        make_callbacks: Callable[[PropertyRow], EditorCallbacks],
        syncing_ctx: Callable[[], Any],
    ) -> None:
        self.view = view
        self._name_cleanups = name_cleanups
        self._cell_cleanups = cell_cleanups
        self._make_callbacks = make_callbacks
        self._syncing_ctx = syncing_ctx

        self.raw_store = Gio.ListStore.new(PropertyRow)
        self.tree_model = Gtk.TreeListModel.new(
            self.raw_store,
            passthrough=False,
            autoexpand=False,
            create_func=self._create_children,
        )
        self.selection = Gtk.NoSelection(model=self.tree_model)
        self.view.set_model(self.selection)
        self.view.set_reorderable(False)

        header = self.view.get_first_child()
        if header is not None:
            header.set_visible(False)

        # Clear any pre-existing columns on the ColumnView before appending ours
        existing = list(self.view.get_columns())
        for col in existing:
            self.view.remove_column(col)

        name_factory = Gtk.SignalListItemFactory()
        name_factory.connect('setup', self._on_name_setup)
        name_factory.connect('bind', self._on_name_bind)
        name_factory.connect('unbind', self._on_name_unbind)
        name_factory.connect('teardown', self._on_name_teardown)
        name_col = Gtk.ColumnViewColumn(title='Property', factory=name_factory)
        name_col.set_expand(False)
        self.view.append_column(name_col)

        val_factory = Gtk.SignalListItemFactory()
        val_factory.connect('setup', self._on_val_setup)
        val_factory.connect('bind', self._on_val_bind)
        val_factory.connect('unbind', self._on_val_unbind)
        val_factory.connect('teardown', self._on_val_teardown)
        val_col = Gtk.ColumnViewColumn(title='Value', factory=val_factory)
        val_col.set_expand(True)
        self.view.append_column(val_col)

    @staticmethod
    def _create_children(row: PropertyRow) -> Gio.ListStore | None:
        """Provide child ``Gio.ListStore`` for group header rows."""
        if row and row.children:
            store = Gio.ListStore.new(PropertyRow)
            for child in row.children:
                store.append(child)
            return store
        return None

    def set_rows(self, rows: list[PropertyRow]) -> None:
        """Replace all rows in this table and apply default group expansion."""
        self.raw_store.remove_all()
        for row in rows:
            self.raw_store.append(row)
        for idx, row in enumerate(rows):
            if row.is_group and row.expanded:
                tree_row = self.tree_model.get_child_row(idx)
                if tree_row is not None:
                    tree_row.set_expanded(True)

    def clear(self) -> None:
        """Remove all rows from this table (triggering ``unbind`` on active cells)."""
        self.raw_store.remove_all()

    # -- Name column lifecycle --

    @staticmethod
    def _on_name_setup(_factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        label = Gtk.Label(hexpand=True, halign=Gtk.Align.START)
        expander = Gtk.TreeExpander(
            indent_for_depth=False,
            indent_for_icon=False,
            halign=Gtk.Align.START,
            valign=Gtk.Align.CENTER,
        )
        expander.set_child(label)
        cell.set_child(expander)

    def _on_name_bind(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_name_cleanup(cell)
        tree_row = cell.get_item()
        row: PropertyRow = tree_row.get_item()
        expander: Gtk.TreeExpander = cell.get_child()
        label: Gtk.Label = expander.get_child()
        expander.set_list_row(tree_row)
        label.set_text(row.display_label)

        # Reset classes unconditionally so recycled cells never carry stale styles
        label.remove_css_class('group-title')
        label.remove_css_class('default')

        if row.is_group:
            label.add_css_class('group-title')
            return

        if row.is_default:
            label.add_css_class('default')

        def _on_default_changed(r: PropertyRow, _pspec: Any) -> None:
            if r.is_default:
                label.add_css_class('default')
            else:
                label.remove_css_class('default')

        hid = row.connect('notify::is-default', _on_default_changed)

        def _cleanup() -> None:
            if GObject.signal_handler_is_connected(row, hid):
                row.disconnect(hid)
            label.remove_css_class('group-title')
            label.remove_css_class('default')

        self._name_cleanups[cell] = _cleanup

    def _on_name_unbind(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_name_cleanup(cell)

    def _on_name_teardown(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_name_cleanup(cell)

    def _run_name_cleanup(self, cell: Gtk.ListItem) -> None:
        cleanup = self._name_cleanups.pop(cell, None)
        if cleanup is not None:
            cleanup()

    # -- Value column lifecycle --

    @staticmethod
    def _on_val_setup(_factory: Gtk.SignalListItemFactory, _cell: Gtk.ListItem) -> None:
        """No-op: value cells host heterogeneous editors created on ``bind``."""

    def _on_val_bind(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_cell_cleanup(cell)
        tree_row = cell.get_item()
        row: PropertyRow = tree_row.get_item()

        if row.is_group:
            cell.set_child(Gtk.Label(hexpand=True, halign=Gtk.Align.START))
            return

        with self._syncing_ctx():
            callbacks = self._make_callbacks(row)
            widget, editor_cleanup = create_editor(row, callbacks)
            cell.set_child(widget)

        def _cleanup() -> None:
            editor_cleanup()
            with self._syncing_ctx():
                cell.set_child(None)

        self._cell_cleanups[cell] = _cleanup

    def _on_val_unbind(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_cell_cleanup(cell)

    def _on_val_teardown(self, _factory: Gtk.SignalListItemFactory, cell: Gtk.ListItem) -> None:
        self._run_cell_cleanup(cell)

    def _run_cell_cleanup(self, cell: Gtk.ListItem) -> None:
        cleanup = self._cell_cleanups.pop(cell, None)
        if cleanup is not None:
            cleanup()


class PropertyInspector:
    """Deep inspector controller owning property/layout ``ColumnView`` tables and ``object_id``.

    Routes 100% of property, layout, CSS style, and XML ID edits through
    ``Document.commands`` with zero ``GObject.Binding``s and deterministic
    per-cell cleanup on ``ColumnView`` recycling.

    :param property_view: ``Gtk.ColumnView`` displaying widget properties.
    :param layout_view: ``Gtk.ColumnView`` displaying layout-child properties.
    :param object_id: ``Adw.EntryRow`` editing the selected item's XML ``id``.
    :param on_mutation: Optional callback invoked with a :class:`MutationKind`
        after each committed command.
    :param on_commit_command: Optional transactional command runner invoked as
        ``on_commit_command(cmd, error_prefix) -> bool`` for rebuild-triggering edits.
    :param on_hover_candidate: Optional callback invoked as
        ``on_hover_candidate(item_uuid | None)`` to highlight reference targets.
    :param debounce_ms: Idle debounce interval (ms) for ``Gtk.SpinButton`` edits.
    """

    def __init__(
        self,
        property_view: Gtk.ColumnView,
        layout_view: Gtk.ColumnView,
        object_id: Adw.EntryRow,
        *,
        on_mutation: Callable[[MutationKind], None] | None = None,
        on_commit_command: Callable[[Command, str], bool] | None = None,
        on_hover_candidate: Callable[[str | None], None] | None = None,
        debounce_ms: int = 400,
    ) -> None:
        self.property_view = property_view
        self.layout_view = layout_view
        self.object_id = object_id
        self._on_mutation = on_mutation
        self._on_commit_command = on_commit_command
        self._on_hover_candidate = on_hover_candidate
        self._debounce_ms = max(0, int(debounce_ms))
        self.active_popover: Gtk.Popover | None = None

        self._document: Document | None = None
        self._item: Item | None = None
        self._widget: GObject.Object | None = None
        self._layout_child: Gtk.LayoutChild | None = None
        self._sync_depth: int = 0
        self._pending_debounce: tuple[int, tuple[bool, str], Callable[[], None]] | None = None

        self._name_cleanups: dict[Gtk.ListItem, CleanupFn] = {}
        self._cell_cleanups: dict[Gtk.ListItem, CleanupFn] = {}

        self._property_table = _InspectorTable(
            property_view,
            name_cleanups=self._name_cleanups,
            cell_cleanups=self._cell_cleanups,
            make_callbacks=self._make_row_callbacks,
            syncing_ctx=self._syncing,
        )
        self._layout_table = _InspectorTable(
            layout_view,
            name_cleanups=self._name_cleanups,
            cell_cleanups=self._cell_cleanups,
            make_callbacks=self._make_row_callbacks,
            syncing_ctx=self._syncing,
        )

        # Configure object_id EntryRow
        self.object_id.set_show_apply_button(True)
        self.object_id.set_sensitive(False)
        self.object_id.connect('apply', self._on_object_id_apply)
        self.object_id.connect('changed', self._on_object_id_changed)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect('key-pressed', self._on_object_id_key_pressed)
        self.object_id.add_controller(key_ctrl)

    def _is_syncing(self) -> bool:
        """Return ``True`` while programmatic UI population is in progress."""
        return self._sync_depth > 0

    @contextmanager
    def _syncing(self) -> Iterator[None]:
        """Suppress commit callbacks during programmatic UI updates."""
        self._sync_depth += 1
        try:
            yield
        finally:
            self._sync_depth -= 1

    def _cancel_debounce(self) -> None:
        """Cancel any active debounce timer without committing."""
        if self._pending_debounce is not None:
            source_id, _row_key, _thunk = self._pending_debounce
            self._pending_debounce = None
            GLib.source_remove(source_id)

    def flush(self) -> None:
        """Cancel any active ``SpinButton`` debounce timer and commit immediately."""
        if self._pending_debounce is not None:
            source_id, _row_key, thunk = self._pending_debounce
            self._pending_debounce = None
            GLib.source_remove(source_id)
            thunk()

    def has_active_popover(self) -> bool:
        """Return ``True`` when a tracked inspector popover is currently visible."""
        return self.active_popover is not None and bool(self.active_popover.get_visible())

    def close_active_popover(self) -> None:
        """Pop down and unparent any tracked inspector popover and clear ref hover."""
        popover = self.active_popover
        self.active_popover = None
        if self._on_hover_candidate is not None:
            self._on_hover_candidate(None)
        if popover is not None:
            popover.popdown()
            if popover.get_parent() is not None:
                popover.unparent()

    def clear(self) -> None:
        """Cancel pending timers without committing, tear down cells, and disable ``object_id``."""
        self.close_active_popover()
        self._cancel_debounce()
        with self._syncing():
            self._document = None
            self._item = None
            self._widget = None
            self._layout_child = None
            self._property_table.clear()
            self._layout_table.clear()
            # Ensure any remaining tracked cleanups are drained deterministically
            for cleanup in list(self._cell_cleanups.values()):
                cleanup()
            self._cell_cleanups.clear()
            for cleanup in list(self._name_cleanups.values()):
                cleanup()
            self._name_cleanups.clear()
            root = self.object_id.get_root()
            focus = root.get_focus() if root is not None else None
            if focus is not None and (focus is self.object_id or focus.is_ancestor(self.object_id)):
                root.set_focus(None)
            self.object_id.set_text('')
            self.object_id.remove_css_class('error')
            self.object_id.set_tooltip_text(None)
            self.object_id.set_sensitive(False)

    def inspect(
        self,
        document: Document,
        item: Item,
        widget: GObject.Object,
        *,
        layout_child: Gtk.LayoutChild | None = None,
    ) -> None:
        """Inspect ``(document, item, widget)`` and populate both tables and ``object_id``.

        Resolves ``layout_child`` internally for native ``FixedLayout``,
        ``GridLayout``, and ``OverlayLayout`` parents unless explicitly provided.

        :param document: Active display :class:`~gtkdm.editor.model.Document`.
        :param item: Selected :class:`~gtkdm.editor.model.Item`.
        :param widget: Live GTK widget or non-widget ``GObject`` representing ``item``.
        :param layout_child: Optional explicit ``Gtk.LayoutChild`` override.
        """
        self.flush()
        resolved_lc = layout_child
        if (
            resolved_lc is None
            and isinstance(widget, Gtk.Widget)
            and not widget.has_css_class(DESIGN_ROOT_CSS_CLASS)
        ):
            parent = widget.get_parent()
            if parent is not None:
                lm = parent.get_layout_manager()
                if isinstance(lm, _SUPPORTED_LAYOUT_MANAGERS):
                    resolved_lc = lm.get_layout_child(widget)

        with self._syncing():
            self._document = document
            self._item = item
            self._widget = widget
            self._layout_child = resolved_lc

            self.object_id.remove_css_class('error')
            self.object_id.set_tooltip_text(None)
            self.object_id.set_text(item.id)
            self.object_id.set_sensitive(True)

            prop_rows = introspect_properties(widget, item, group=True, is_layout=False)
            editor_group = _make_editor_slot_group(document, item)
            if editor_group is not None:
                prop_rows = [editor_group, *prop_rows]
            layout_rows = introspect_properties(resolved_lc, item, group=False, is_layout=True)
            pos_row = _make_child_position_row(document, item)
            if pos_row is not None:
                layout_rows = [pos_row, *layout_rows]
            self._property_table.set_rows(prop_rows)
            self._layout_table.set_rows(layout_rows)

    def refresh(self) -> None:
        """Re-sync displayed rows and ``object_id`` from the current selection."""
        if self._document is None or self._item is None or self._widget is None:
            return
        self.inspect(
            self._document,
            self._item,
            self._widget,
            layout_child=self._layout_child,
        )

    def _emit_mutation(self, kind: MutationKind) -> None:
        """Notify the host window of a committed mutation."""
        if self._on_mutation is not None:
            self._on_mutation(kind)

    # -- object_id lifecycle --

    def _on_object_id_apply(self, row: Adw.EntryRow) -> None:
        """Commit ``object_id`` via :class:`SetIdCommand`, blocking invalid/duplicate IDs with ``.error``."""
        if self._is_syncing() or self._document is None or self._item is None:
            return
        new_id = row.get_text().strip()
        if new_id == self._item.id:
            row.remove_css_class('error')
            row.set_tooltip_text(None)
            return
        if new_id:
            if any(ch.isspace() for ch in new_id) or ',' in new_id:
                row.add_css_class('error')
                row.set_tooltip_text(
                    f'Invalid XML id {new_id!r}: whitespace and commas are not allowed'
                )
                return
            existing = self._document.get_item_by_id(new_id)
            if existing is not None and existing is not self._item:
                row.add_css_class('error')
                row.set_tooltip_text(f'Duplicate XML id: {new_id!r}')
                return
        from gtkdm.editor.model.refs import has_incoming_refs

        old_id = self._item.id
        was_top_level = self._item.parent is None
        ids_to_check = [old_id] if old_id else ([new_id] if new_id else [])
        will_affect_refs = bool(ids_to_check) and has_incoming_refs(self._document, ids_to_check)
        cmd = SetIdCommand(self._document, self._item.uuid, new_id)
        if (was_top_level or will_affect_refs) and self._on_commit_command is not None:
            row.remove_css_class('error')
            row.set_tooltip_text(None)
            self._on_commit_command(cmd, 'Cannot rename object')
            return
        try:
            self._document.commands.push(cmd)
        except ValueError as exc:
            row.add_css_class('error')
            row.set_tooltip_text(str(exc))
            return
        row.remove_css_class('error')
        row.set_tooltip_text(None)
        if cmd.refs_affected or was_top_level:
            self._emit_mutation(MutationKind.REBUILD)
        else:
            self._emit_mutation(MutationKind.TREE)

    def _on_object_id_changed(self, row: Adw.EntryRow) -> None:
        """Clear validation error styling as soon as the user edits ``object_id``."""
        if row.has_css_class('error'):
            row.remove_css_class('error')
            row.set_tooltip_text(None)

    def _on_object_id_key_pressed(
        self,
        _ctrl: Gtk.EventControllerKey,
        keyval: int,
        _keycode: int,
        _state: Gdk.ModifierType,
    ) -> bool:
        """Revert ``object_id`` to the current model ID on Escape."""
        if keyval == Gdk.KEY_Escape and self._item is not None:
            with self._syncing():
                self.object_id.set_text(self._item.id)
                self.object_id.remove_css_class('error')
                self.object_id.set_tooltip_text(None)
            return True
        return False

    # -- Property commit / preview / revert --

    def _make_ref_context(self, row: PropertyRow) -> ReferencePickerContext | None:
        """Build a :class:`ReferencePickerContext` for a ``PropertyKind.WIDGET_REF`` row."""
        desc = row.descriptor
        if desc is None or desc.kind != PropertyKind.WIDGET_REF:
            return None
        norm_prop = desc.name.replace('_', '-')
        is_multi = norm_prop in MULTI_ID_REF_PROPERTIES

        owner_class = self._item.object_class if self._item is not None else desc.owner_class
        if desc.param_type_name == 'GParamObject':
            target_type = desc.value_type_name
        else:
            spec = REF_PROPERTY_SPECS.get((owner_class, norm_prop)) or REF_PROPERTY_SPECS.get(norm_prop)
            target_type = spec.target_type if spec is not None else desc.value_type_name

        def _get_candidates() -> list[ReferenceCandidate]:
            if self._document is None or self._item is None:
                return []
            from gtkdm.editor.projection import gtk_is_compatible

            return list_reference_candidates(
                self._document,
                self._item.uuid,
                desc.name,
                is_compatible=gtk_is_compatible,
                target_type=target_type,
            )

        def _classify_current() -> list[CurrentRefStatus]:
            if self._document is None or self._item is None:
                return []
            from gtkdm.editor.projection import gtk_is_compatible

            return classify_current_refs(
                self._document,
                self._item.uuid,
                desc.name,
                is_compatible=gtk_is_compatible,
                target_type=target_type,
            )

        def _on_commit_single(target_uuid: str | None) -> str | None:
            if self._is_syncing() or self._document is None or self._item is None:
                return None
            doc = self._document
            item = self._item
            cmd = SetReferenceCommand(doc, item.uuid, desc.name, target_uuid)
            if cmd.is_noop:
                return None
            if self._on_commit_command is not None:
                if not self._on_commit_command(cmd, f'Cannot set {desc.name}'):
                    return None
                row.value = _read_property_value(self._widget, item, desc)
                row.props.is_default = _compute_is_default(item, desc)
                return None
            doc.commands.push(cmd)
            row.value = _read_property_value(self._widget, item, desc)
            row.props.is_default = _compute_is_default(item, desc)
            self._emit_mutation(MutationKind.REBUILD)
            return None

        def _on_commit_multi(
            target_uuids: Sequence[str],
            preserved_dangling_ids: Sequence[str],
        ) -> str | None:
            if self._is_syncing() or self._document is None or self._item is None:
                return None
            doc = self._document
            item = self._item
            cmd = SetMultiReferenceCommand(
                doc,
                item.uuid,
                desc.name,
                target_uuids,
                preserved_dangling_ids=preserved_dangling_ids,
            )
            if cmd.is_noop:
                return None
            is_sg = _is_synthetic_size_group_widgets(item, desc)
            if is_sg:
                if self._on_commit_command is not None:
                    if not self._on_commit_command(cmd, f'Cannot set {desc.name}'):
                        return None
                    row.value = list(item.size_group_widgets)
                    row.props.is_default = not item.size_group_widgets
                    return None
                doc.commands.push(cmd)
                row.value = list(item.size_group_widgets)
                row.props.is_default = not item.size_group_widgets
                self._emit_mutation(MutationKind.REBUILD)
                return None
            doc.commands.push(cmd)
            new_val = _read_property_value(self._widget, item, desc)
            row.value = new_val
            row.props.is_default = _compute_is_default(item, desc)
            if self._widget is not None:
                try:
                    self._widget.set_property(desc.name, new_val)
                except (AttributeError, TypeError):
                    pass
            self._emit_mutation(MutationKind.TREE if cmd.auto_assigned_any else MutationKind.IN_PLACE)
            return None

        def _on_popover_opened(popover: Gtk.Popover) -> None:
            if self.active_popover is not None and self.active_popover is not popover:
                self.close_active_popover()
            self.active_popover = popover

        def _on_popover_closed(popover: Gtk.Popover) -> None:
            if self.active_popover is popover:
                self.active_popover = None
            if self._on_hover_candidate is not None:
                self._on_hover_candidate(None)

        def _on_hover_candidate(item_uuid: str | None) -> None:
            if self._on_hover_candidate is not None:
                self._on_hover_candidate(item_uuid)

        return ReferencePickerContext(
            is_multi=is_multi,
            target_type=target_type,
            get_candidates=_get_candidates,
            classify_current=_classify_current,
            on_commit_single=_on_commit_single,
            on_commit_multi=_on_commit_multi,
            on_popover_opened=_on_popover_opened,
            on_popover_closed=_on_popover_closed,
            on_hover_candidate=_on_hover_candidate,
        )

    def _make_row_callbacks(self, row: PropertyRow) -> EditorCallbacks:
        """Build commit/preview/revert callbacks scoped to ``row``."""

        def _on_commit(value: Any) -> str | None:
            if self._is_syncing():
                return None
            return self._commit_row(row, value)

        def _on_preview(value: Any) -> None:
            if self._is_syncing():
                return
            self._preview_row(row, value)

        def _on_revert() -> Any:
            if self._item is None or row.descriptor is None:
                return row.value
            if _is_synthetic_editor_slot(row.descriptor) and self._document is not None:
                if row.descriptor.name == 'slots':
                    return self._document.get_linear_slots(self._item.uuid)
                cols, rows = self._document.get_grid_dimensions(self._item.uuid)
                return cols if row.descriptor.name == 'columns' else rows
            target = self._layout_child if row.descriptor.is_layout else self._widget
            return _read_property_value(target, self._item, row.descriptor)

        def _on_flush() -> None:
            if self._is_syncing():
                return
            self.flush()

        return EditorCallbacks(
            on_commit=_on_commit,
            on_preview=_on_preview,
            on_revert=_on_revert,
            on_flush=_on_flush,
            ref_context=self._make_ref_context(row),
        )

    def _preview_row(self, row: PropertyRow, value: Any) -> None:
        """Apply immediate live canvas preview for ``SpinButton`` and schedule debounced commit."""
        if self._document is None or self._item is None or row.descriptor is None:
            return
        desc = row.descriptor
        target = self._layout_child if desc.is_layout else self._widget
        if (
            target is not None
            and not _is_synthetic_position(self._item, desc)
            and not _is_synthetic_editor_slot(desc)
        ):
            try:
                target.set_property(desc.name, value)
            except (AttributeError, TypeError):
                pass
        row.value = value

        row_key = (desc.is_layout, desc.name)
        if self._pending_debounce is not None and self._pending_debounce[1] != row_key:
            self.flush()
        else:
            self._cancel_debounce()

        def _commit_pending() -> None:
            self._commit_row(row, value)

        if self._debounce_ms == 0:
            _commit_pending()
            return

        def _on_timer() -> bool:
            self._pending_debounce = None
            _commit_pending()
            return GLib.SOURCE_REMOVE

        source_id = GLib.timeout_add(self._debounce_ms, _on_timer)
        self._pending_debounce = (source_id, row_key, _commit_pending)

    def _commit_row(self, row: PropertyRow, value: Any) -> str | None:
        """Validate, serialize, push undoable command, and live-patch the canvas widget."""
        if self._document is None or self._item is None or row.descriptor is None:
            return None

        desc = row.descriptor
        item = self._item
        doc = self._document
        target = self._layout_child if desc.is_layout else self._widget

        # 0a. Synthetic Editor slot/grid counts → transient non-undoable Document state + canvas rebuild
        if _is_synthetic_editor_slot(desc):
            int_val = int(round(float(value)))
            if desc.name == 'slots':
                old_val = doc.get_linear_slots(item.uuid)
                clamped = doc.set_linear_slots(item.uuid, int_val)
                row.value = clamped
                if clamped != old_val:
                    self._emit_mutation(MutationKind.REBUILD)
            elif desc.name == 'columns':
                old_cols, _old_rows = doc.get_grid_dimensions(item.uuid)
                new_cols, _new_rows = doc.set_grid_dimensions(item.uuid, columns=int_val)
                row.value = new_cols
                if new_cols != old_cols:
                    self._emit_mutation(MutationKind.REBUILD)
            elif desc.name == 'rows':
                _old_cols, old_rows = doc.get_grid_dimensions(item.uuid)
                _new_cols, new_rows = doc.set_grid_dimensions(item.uuid, rows=int_val)
                row.value = new_rows
                if new_rows != old_rows:
                    self._emit_mutation(MutationKind.REBUILD)
            return None

        # 0. Synthetic child-order position → ReparentWidgetCommand (never stored in item.layout)
        if _is_synthetic_position(item, desc):
            assert item.parent is not None
            target_index = doc.target_child_index(item.uuid, int(value))
            if target_index is None:
                return None
            doc.commands.push(
                ReparentWidgetCommand(doc, item.uuid, item.parent.uuid, index=target_index)
            )
            info = doc.child_order_info(item.uuid)
            row.value = info[0] if info is not None else int(value)
            row.props.is_default = True
            self._emit_mutation(MutationKind.REBUILD)
            return None

        if _is_synthetic_size_group_widgets(item, desc):
            return None

        # 1. CSS classes → SetStylesCommand
        if desc.kind == PropertyKind.CSS_CLASSES:
            normalized = normalize_styles(value if value is not None else ())
            old_styles = list(item.styles)
            if normalized == old_styles:
                return None
            doc.commands.push(SetStylesCommand(doc, item.uuid, normalized))
            if isinstance(self._widget, Gtk.Widget):
                for cls_name in old_styles:
                    if cls_name not in EDITOR_CSS_CLASSES and cls_name not in normalized:
                        self._widget.remove_css_class(cls_name)
                for cls_name in normalized:
                    self._widget.add_css_class(cls_name)
            row.value = list(item.styles)
            row.props.is_default = not item.styles
            self._emit_mutation(MutationKind.IN_PLACE)
            return None

        # 2. GskTransform → blocking validation via Gsk.Transform.parse()
        parsed_transform: Gsk.Transform | None = None
        if desc.kind == PropertyKind.TRANSFORM:
            raw_text = '' if value is None else (value.to_string() if hasattr(value, 'to_string') else str(value)).strip()
            if raw_text and raw_text != 'none':
                ok, parsed = Gsk.Transform.parse(raw_text)
                if not ok:
                    return f'Invalid GskTransform: {raw_text!r}'
                parsed_transform = parsed
                serialized = serialize_property_value(desc, parsed_transform)
            else:
                parsed_transform = None
                serialized = None
        else:
            serialized = serialize_property_value(desc, value)

        # No-op check against current model dict
        store_dict = item.layout if desc.is_layout else item.properties
        had_prop = desc.name in store_dict
        current_val = store_dict.get(desc.name)
        if serialized is None and not had_prop:
            return None
        if serialized is not None and had_prop and current_val == serialized:
            return None

        is_object_ref = (
            desc.param_type_name == 'GParamObject'
            and desc.kind in (PropertyKind.WIDGET_REF, PropertyKind.ASSET)
        )
        cmd = SetPropertyCommand(doc, item.uuid, desc.name, serialized, is_layout=desc.is_layout)
        if is_object_ref and self._on_commit_command is not None:
            if not self._on_commit_command(cmd, f'Cannot set {desc.name}'):
                return None
            row.value = serialized or ''
            row.props.is_default = serialized is None
            return None

        doc.commands.push(cmd)
        row.props.is_default = serialized is None

        # 3. Object-ref / Diagram::pixbuf / GtkGrid cell placement → full canvas rebuild
        if is_object_ref:
            row.value = serialized or ''
            self._emit_mutation(MutationKind.REBUILD)
            return None
        if (
            desc.is_layout
            and desc.name in _GRID_LAYOUT_REBUILD_PROPS
            and item.parent is not None
            and item.parent.object_class == 'GtkGrid'
        ):
            row.value = desc.default if serialized is None else value
            self._emit_mutation(MutationKind.REBUILD)
            return None

        # 4. In-place live widget patching
        if target is not None:
            if desc.kind == PropertyKind.TRANSFORM:
                if hasattr(target, 'set_transform'):
                    target.set_transform(parsed_transform)
                row.value = parsed_transform
            elif desc.kind == PropertyKind.FLAGS and row.flags_type is not None:
                flags_val = 0
                nicks = set(value) if isinstance(value, (list, tuple, set)) else set()
                for member in row.flags_type:
                    if flag_member_nick(member) in nicks:
                        flags_val |= int(member)
                try:
                    target.set_property(desc.name, row.flags_type(flags_val))
                except (AttributeError, TypeError):
                    pass
                row.value = flags_val
            else:
                live_val = desc.default if serialized is None else value
                if desc.param_type_name == 'GParamUnichar' and isinstance(live_val, str):
                    live_val = ord(live_val[0]) if live_val else 0
                try:
                    target.set_property(desc.name, live_val)
                except (AttributeError, TypeError):
                    pass
                row.value = live_val

        self._emit_mutation(MutationKind.IN_PLACE)
        return None
