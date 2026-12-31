"""Undo/redo command stack for GtkDM Display Designer document mutations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gtkdm.editor.model import Document, Item

__all__ = [
    'AddWidgetCommand',
    'Command',
    'CommandStack',
    'InsertSubtreeCommand',
    'MoveLayoutChildCommand',
    'RemoveWidgetCommand',
    'ReparentWidgetCommand',
    'ResizeRootCommand',
    'SetIdCommand',
    'SetPropertyCommand',
    'SetStylesCommand',
    'snap_coord',
]


def snap_coord(value: float, grid: int = 8) -> int:
    """Snap a pixel coordinate to the nearest multiple of ``grid``.

    :param value: Raw pixel coordinate.
    :param grid: Grid spacing in pixels (values ``<= 1`` disable snapping).
    :returns: Snapped integer pixel coordinate (clamped to ``>= 0``).
    """
    if grid <= 1:
        return max(0, int(round(value)))
    return max(0, int(round(value / grid) * grid))


class Command(ABC):
    """Abstract reversible mutation operating on a :class:`~gtkdm.editor.model.Document`."""

    description: str = ''

    @abstractmethod
    def execute(self) -> None:
        """Apply this mutation to the document."""

    @abstractmethod
    def undo(self) -> None:
        """Reverse this mutation on the document."""

    @property
    def undo_select_uuid(self) -> str | None:
        """Optional item UUID to select after undoing this command."""
        return None

    @property
    def redo_select_uuid(self) -> str | None:
        """Optional item UUID to select after redoing this command."""
        return None


class CommandStack:
    """Bounded undo/redo history stack executing :class:`Command` instances.

    :param max_depth: Maximum number of undoable commands retained.
    """

    def __init__(self, max_depth: int = 100) -> None:
        self._undo: list[Command] = []
        self._redo: list[Command] = []
        self._max_depth = max_depth

    @property
    def can_undo(self) -> bool:
        """Return ``True`` if at least one command can be undone."""
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        """Return ``True`` if at least one command can be redone."""
        return bool(self._redo)

    def record_executed(self, command: Command) -> None:
        """Record an already-executed ``command`` on the undo stack and clear redo history.

        Intended for transactional callers that execute a command, validate a derived
        projection, and either roll back via ``command.undo()`` or commit history here.

        :param command: Already-executed reversible command to append.
        """
        self._undo.append(command)
        if len(self._undo) > self._max_depth:
            self._undo.pop(0)
        self._redo.clear()

    def push(self, command: Command) -> None:
        """Execute ``command`` and record it on the undo stack, clearing redo history.

        If ``command.execute()`` raises, both undo and redo stacks remain untouched.

        :param command: Reversible command to execute and push.
        """
        command.execute()
        self.record_executed(command)

    def undo(self) -> Command | None:
        """Undo the most recent command and move it to the redo stack.

        :returns: The undone :class:`Command`, or ``None`` if the stack is empty.
        """
        if not self._undo:
            return None
        cmd = self._undo.pop()
        cmd.undo()
        self._redo.append(cmd)
        return cmd

    def redo(self) -> Command | None:
        """Re-execute the most recently undone command.

        :returns: The redone :class:`Command`, or ``None`` if nothing to redo.
        """
        if not self._redo:
            return None
        cmd = self._redo.pop()
        cmd.execute()
        self._undo.append(cmd)
        return cmd

    def clear(self) -> None:
        """Clear both undo and redo stacks."""
        self._undo.clear()
        self._redo.clear()


class AddWidgetCommand(Command):
    """Insert a new child widget :class:`Item` into a parent container.

    :param document: Target display document.
    :param parent_uuid: Parent container UUID.
    :param object_class: Widget class name to create.
    :param properties: Optional initial scalar properties.
    :param layout: Optional initial layout properties.
    :param obj_id: Optional XML ``id`` attribute.
    """

    def __init__(
        self,
        document: Document,
        parent_uuid: str,
        object_class: str,
        *,
        properties: dict[str, str] | None = None,
        layout: dict[str, str] | None = None,
        obj_id: str = '',
        child_name: str | None = None,
        is_property_child: bool = False,
    ) -> None:
        self.document = document
        self.parent_uuid = parent_uuid
        self.object_class = object_class
        self.properties = dict(properties or {})
        self.layout = dict(layout or {})
        self.obj_id = obj_id
        self.child_name = child_name
        self.is_property_child = is_property_child
        self.created_item: Item | None = None
        self.description = f'Add {object_class}'

    def execute(self) -> None:
        """Create the child item on first execution or re-insert it on redo."""
        if self.created_item is None:
            self.created_item = self.document.add_child(
                self.parent_uuid,
                self.object_class,
                properties=self.properties,
                layout=self.layout,
                obj_id=self.obj_id,
                child_name=self.child_name,
                is_property_child=self.is_property_child,
            )
        else:
            self.document.insert_existing_child(self.parent_uuid, self.created_item)

    def undo(self) -> None:
        """Remove the previously added child item from the document."""
        if self.created_item is not None:
            self.document.remove_item(self.created_item.uuid)


class InsertSubtreeCommand(Command):
    """Atomically insert a detached :class:`Item` subtree into a container or top-level list.

    Supports both child insertion (``parent_uuid`` set) and non-root top-level sibling
    insertion into :attr:`Document.objects` (``parent_uuid=None``). Undo removes the
    inserted subtree root; redo re-inserts the exact same :class:`Item` instance at the
    recorded position.

    :param document: Target display document.
    :param item: Detached :class:`Item` subtree to insert.
    :param parent_uuid: Destination container UUID, or ``None`` for top-level sibling insertion.
    :param index: Optional insertion index within ``parent.children`` or ``document.objects``.
    :param description: Optional human-readable command description.
    :param prev_selection_uuid: Optional UUID to prefer selecting after undo.
    """

    def __init__(
        self,
        document: Document,
        item: Item,
        parent_uuid: str | None = None,
        *,
        index: int | None = None,
        description: str = '',
        prev_selection_uuid: str | None = None,
    ) -> None:
        self.document = document
        self.item = item
        self.parent_uuid = parent_uuid
        self.index = index
        self.prev_selection_uuid = prev_selection_uuid
        self._actual_index: int | None = index
        self.description = description or f'Insert {item.object_class}'

    @property
    def undo_select_uuid(self) -> str | None:
        """Prefer ``prev_selection_uuid`` if present, else ``parent_uuid``, else ``document.root.uuid``."""
        if self.prev_selection_uuid and self.document.get_item(self.prev_selection_uuid) is not None:
            return self.prev_selection_uuid
        if self.parent_uuid and self.document.get_item(self.parent_uuid) is not None:
            return self.parent_uuid
        if self.document.objects:
            return self.document.root.uuid
        return None

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the re-inserted subtree root item after redo."""
        return self.item.uuid

    def execute(self) -> None:
        """Insert :attr:`item` at its container or top-level position and record the actual index."""
        if self.parent_uuid is None:
            self.document.insert_top_level(self.item, index=self._actual_index)
            self._actual_index = self.document.objects.index(self.item)
        else:
            self.document.insert_existing_child(self.parent_uuid, self.item, index=self._actual_index)
            parent = self.document._require_item(self.parent_uuid, label='parent')
            self._actual_index = parent.children.index(self.item)

    def undo(self) -> None:
        """Remove :attr:`item` from its container or top-level list, saving its index for redo."""
        if self.parent_uuid is None:
            _removed, old_index = self.document.remove_top_level(self.item.uuid)
            self._actual_index = old_index
        else:
            _removed, _parent, old_index = self.document.remove_item(self.item.uuid)
            self._actual_index = old_index


class RemoveWidgetCommand(Command):
    """Remove an existing non-root widget or top-level sibling :class:`Item`.

    Supports both child items (removed from ``parent.children``) and non-root top-level
    siblings in :attr:`Document.objects`. Undo restores the exact removed subtree at its
    original position and hints re-selecting the restored item; redo hints selecting its
    parent (for children) or previous top-level sibling / ``Document.root``.

    :param document: Target display document.
    :param item_uuid: UUID of the item to remove.
    :param description: Optional human-readable command description (defaults to
        ``f'Remove {item.object_class}'``).
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        *,
        description: str | None = None,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self._removed_item: Item | None = None
        self._parent_uuid: str | None = None
        self._index: int = -1
        self._is_top_level: bool = False
        self._fallback_select_uuid: str | None = None
        item = document.get_item(item_uuid)
        default_desc = f'Remove {item.object_class}' if item is not None else f'Remove {item_uuid}'
        self.description = description if description is not None else default_desc

    @property
    def undo_select_uuid(self) -> str | None:
        """Select the restored item after undoing this removal."""
        return self.item_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the parent container or fallback top-level sibling/root after redo."""
        if not self._is_top_level:
            return self._parent_uuid
        return self._fallback_select_uuid

    def execute(self) -> None:
        """Remove the item and record its parent or top-level index and selection fallback."""
        item = self.document._require_item(self.item_uuid)
        if item.parent is None:
            removed, index = self.document.remove_top_level(self.item_uuid)
            self._is_top_level = True
            self._removed_item = removed
            self._parent_uuid = None
            self._index = index
            if index > 0 and index - 1 < len(self.document.objects):
                self._fallback_select_uuid = self.document.objects[index - 1].uuid
            elif self.document.objects:
                self._fallback_select_uuid = self.document.root.uuid
            else:
                self._fallback_select_uuid = None
        else:
            removed, parent, index = self.document.remove_item(self.item_uuid)
            self._is_top_level = False
            self._removed_item = removed
            self._parent_uuid = parent.uuid
            self._index = index
            self._fallback_select_uuid = parent.uuid

    def undo(self) -> None:
        """Re-insert the removed item subtree at its original parent or top-level index."""
        if self._removed_item is None:
            return
        if self._is_top_level:
            self.document.insert_top_level(self._removed_item, index=self._index)
        elif self._parent_uuid is not None:
            self.document.insert_existing_child(
                self._parent_uuid,
                self._removed_item,
                index=self._index,
            )


class ReparentWidgetCommand(Command):
    """Move an :class:`Item` from its current parent container to ``new_parent_uuid``.

    :param document: Target display document.
    :param item_uuid: UUID of the item to reparent.
    :param new_parent_uuid: Destination parent container UUID.
    :param new_layout: Optional explicit layout properties for the destination container.
    :param index: Optional insertion index within the destination container.
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        new_parent_uuid: str,
        new_layout: dict[str, str] | None = None,
        *,
        index: int | None = None,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.new_parent_uuid = new_parent_uuid
        self.new_layout = dict(new_layout) if new_layout is not None else None
        self.index = index
        self._old_parent_uuid: str | None = None
        self._old_index: int = -1
        self._old_layout: dict[str, str] = {}
        self.description = f'Reparent {item_uuid}'

    def execute(self) -> None:
        """Capture prior parent/layout state and reparent the item."""
        item = self.document._require_item(self.item_uuid)
        if item.parent is None:
            raise ValueError(f'Cannot reparent top-level object {self.item_uuid!r}')
        old_parent = item.parent
        old_index = old_parent.children.index(item)
        old_layout = dict(item.layout)

        self.document.reparent_item(
            self.item_uuid,
            self.new_parent_uuid,
            layout=self.new_layout,
            index=self.index,
        )
        self._old_parent_uuid = old_parent.uuid
        self._old_index = old_index
        self._old_layout = old_layout

    def undo(self) -> None:
        """Restore the item to its prior parent, index, and layout dictionary."""
        if self._old_parent_uuid is not None:
            self.document.reparent_item(
                self.item_uuid,
                self._old_parent_uuid,
                layout=self._old_layout,
                index=self._old_index,
            )


class SetPropertyCommand(Command):
    """Set or clear a regular or layout property on an :class:`Item`.

    :param document: Target display document.
    :param item_uuid: Target item UUID.
    :param prop_name: Property name to update or clear.
    :param new_value: New property value, or ``None`` to remove the property.
    :param is_layout: If ``True``, modify ``item.layout`` instead of ``item.properties``.
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        prop_name: str,
        new_value: Any,
        *,
        is_layout: bool = False,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.prop_name = prop_name
        self.new_value = new_value
        self.is_layout = is_layout
        self._had_old = False
        self._old_value: str | None = None
        self._old_attrs: dict[str, str] | None = None
        self.description = f'Set {prop_name}'

    def execute(self) -> None:
        """Record the prior property value/attributes and apply the update via ``Document``."""
        item = self.document._require_item(self.item_uuid)
        target = item.layout if self.is_layout else item.properties
        self._had_old = self.prop_name in target
        self._old_value = target.get(self.prop_name)
        if not self.is_layout and self.prop_name in item.property_attrs:
            self._old_attrs = dict(item.property_attrs[self.prop_name])
        else:
            self._old_attrs = None

        value = None if self.new_value is None else str(self.new_value)
        self.document.set_property(
            self.item_uuid,
            self.prop_name,
            value,
            is_layout=self.is_layout,
        )

    def undo(self) -> None:
        """Restore the prior property value and any preserved scalar XML attributes."""
        if self._had_old:
            self.document.set_property(
                self.item_uuid,
                self.prop_name,
                self._old_value,
                is_layout=self.is_layout,
                attrs=self._old_attrs,
            )
        else:
            self.document.set_property(
                self.item_uuid,
                self.prop_name,
                None,
                is_layout=self.is_layout,
            )


class SetIdCommand(Command):
    """Set or clear the user-facing XML ``id`` attribute of an :class:`Item`.

    :param document: Target display document.
    :param item_uuid: Target item UUID.
    :param new_id: New XML ``id`` (empty string clears the ID).
    """

    def __init__(self, document: Document, item_uuid: str, new_id: str) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.new_id = new_id
        self._old_id: str = ''
        self.description = f'Set id to {new_id!r}'

    def execute(self) -> None:
        """Capture the previous XML ``id`` and apply ``new_id`` via :meth:`Document.set_id`."""
        item = self.document._require_item(self.item_uuid)
        old_id = item.id
        self.document.set_id(self.item_uuid, self.new_id)
        self._old_id = old_id

    def undo(self) -> None:
        """Restore the previous XML ``id``."""
        self.document.set_id(self.item_uuid, self._old_id)


class SetStylesCommand(Command):
    """Replace the CSS style classes of an :class:`Item` via :meth:`Document.set_styles`.

    :param document: Target display document.
    :param item_uuid: Target item UUID.
    :param styles: Desired CSS class names (normalized by ``Document.set_styles``).
    """

    def __init__(self, document: Document, item_uuid: str, styles: Sequence[str]) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.styles: list[str] = list(styles)
        self._old_styles: list[str] = []
        self.description = f'Set styles on {item_uuid}'

    def execute(self) -> None:
        """Snapshot the prior styles list and apply ``styles`` via ``Document.set_styles``."""
        item = self.document._require_item(self.item_uuid)
        old_styles = list(item.styles)
        self.document.set_styles(self.item_uuid, self.styles)
        self._old_styles = old_styles

    def undo(self) -> None:
        """Restore the exact prior styles list in its original order."""
        self.document.set_styles(self.item_uuid, self._old_styles)


class MoveLayoutChildCommand(Command):
    """Move a widget inside a free-positioned container with optional grid snapping.

    :param document: Target display document.
    :param item_uuid: UUID of the child item to move.
    :param new_x: Raw target horizontal coordinate.
    :param new_y: Raw target vertical coordinate.
    :param snap: Grid spacing in pixels (values ``<= 1`` disable snapping).
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        new_x: float,
        new_y: float,
        *,
        snap: int = 8,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.snap = snap
        self.new_x = snap_coord(new_x, snap)
        self.new_y = snap_coord(new_y, snap)
        self._old_transform: str | None = None
        self._had_transform = False
        self.description = f'Move {item_uuid} to ({self.new_x}, {self.new_y})'

    def execute(self) -> None:
        """Record the previous transform and apply the snapped coordinates."""
        item = self.document._require_item(self.item_uuid)
        had_transform = 'transform' in item.layout
        old_transform = item.layout.get('transform')
        self.document.move_layout_child(self.item_uuid, self.new_x, self.new_y, snap=self.snap)
        self._had_transform = had_transform
        self._old_transform = old_transform

    def undo(self) -> None:
        """Restore the prior layout transform or remove it if previously unset."""
        value = self._old_transform if self._had_transform else None
        self.document.set_property(self.item_uuid, 'transform', value, is_layout=True)


class ResizeRootCommand(Command):
    """Atomically resize the root window's ``default-width`` and ``default-height``.

    :param document: Target display document.
    :param width: Raw target width in pixels.
    :param height: Raw target height in pixels.
    :param snap: Grid spacing in pixels (values ``<= 1`` disable snapping).
    :raises ValueError: If ``width`` or ``height`` is not positive after snapping.
    """

    def __init__(
        self,
        document: Document,
        width: float,
        height: float,
        *,
        snap: int = 8,
    ) -> None:
        self.document = document
        self.snap = snap
        self.new_width = snap_coord(width, snap)
        self.new_height = snap_coord(height, snap)
        if width <= 0 or height <= 0 or self.new_width <= 0 or self.new_height <= 0:
            raise ValueError(f'Root dimensions must be positive, got ({width}, {height})')
        self._had_old_width = False
        self._old_width: str | None = None
        self._old_width_attrs: dict[str, str] | None = None
        self._had_old_height = False
        self._old_height: str | None = None
        self._old_height_attrs: dict[str, str] | None = None
        self.description = f'Resize root to {self.new_width}x{self.new_height}'

    def execute(self) -> None:
        """Snapshot prior root size properties and apply ``new_width`` and ``new_height``."""
        root = self.document.root
        self._had_old_width = 'default-width' in root.properties
        self._old_width = root.properties.get('default-width')
        self._old_width_attrs = (
            dict(root.property_attrs['default-width'])
            if 'default-width' in root.property_attrs
            else None
        )
        self._had_old_height = 'default-height' in root.properties
        self._old_height = root.properties.get('default-height')
        self._old_height_attrs = (
            dict(root.property_attrs['default-height'])
            if 'default-height' in root.property_attrs
            else None
        )

        self.document.set_property(root.uuid, 'default-width', str(self.new_width))
        self.document.set_property(root.uuid, 'default-height', str(self.new_height))

    def undo(self) -> None:
        """Restore prior ``default-width`` and ``default-height`` presence, values, and attributes."""
        root = self.document.root
        if self._had_old_width:
            self.document.set_property(
                root.uuid,
                'default-width',
                self._old_width,
                attrs=self._old_width_attrs,
            )
        else:
            self.document.set_property(root.uuid, 'default-width', None)

        if self._had_old_height:
            self.document.set_property(
                root.uuid,
                'default-height',
                self._old_height,
                attrs=self._old_height_attrs,
            )
        else:
            self.document.set_property(root.uuid, 'default-height', None)
