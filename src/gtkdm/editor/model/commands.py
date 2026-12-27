"""Undo/redo command stack for GtkDM Display Designer document mutations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gtkdm.editor.model import Document, Item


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


class CommandStack:
    """Bounded undo/redo history stack executing :class:`Command` instances."""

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

    def push(self, command: Command) -> None:
        """Execute ``command`` and record it on the undo stack, clearing redo history."""
        command.execute()
        self._undo.append(command)
        if len(self._undo) > self._max_depth:
            self._undo.pop(0)
        self._redo.clear()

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
    """Insert a new child widget :class:`Item` into a parent container."""

    def __init__(
        self,
        document: Document,
        parent_uuid: str,
        object_class: str,
        *,
        properties: dict[str, str] | None = None,
        layout: dict[str, str] | None = None,
        obj_id: str = '',
    ) -> None:
        self.document = document
        self.parent_uuid = parent_uuid
        self.object_class = object_class
        self.properties = dict(properties or {})
        self.layout = dict(layout or {})
        self.obj_id = obj_id
        self.created_item: Item | None = None
        self.description = f'Add {object_class}'

    def execute(self) -> None:
        if self.created_item is None:
            self.created_item = self.document.add_child(
                self.parent_uuid,
                self.object_class,
                properties=self.properties,
                layout=self.layout,
                obj_id=self.obj_id,
            )
        else:
            self.document.insert_existing_child(self.parent_uuid, self.created_item)

    def undo(self) -> None:
        if self.created_item is not None:
            self.document.remove_item(self.created_item.uuid)


class RemoveWidgetCommand(Command):
    """Remove an existing non-root widget :class:`Item` from its parent container."""

    def __init__(self, document: Document, item_uuid: str) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self._removed_item: Item | None = None
        self._parent_uuid: str | None = None
        self._index: int = -1
        self.description = f'Remove {item_uuid}'

    def execute(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None or item.parent is None:
            return
        self._removed_item = item
        self._parent_uuid = item.parent.uuid
        self._index = item.parent.children.index(item)
        self.document.remove_item(self.item_uuid)

    def undo(self) -> None:
        if self._removed_item is not None and self._parent_uuid is not None:
            self.document.insert_existing_child(
                self._parent_uuid,
                self._removed_item,
                index=self._index,
            )


class ReparentWidgetCommand(Command):
    """Move an :class:`Item` from its current parent container to ``new_parent_uuid``."""

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        new_parent_uuid: str,
        new_layout: dict[str, str] | None = None,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.new_parent_uuid = new_parent_uuid
        self.new_layout = dict(new_layout) if new_layout is not None else None
        self._old_parent_uuid: str | None = None
        self._old_index: int = -1
        self._old_layout: dict[str, str] = {}
        self.description = f'Reparent {item_uuid}'

    def execute(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None or item.parent is None:
            return
        self._old_parent_uuid = item.parent.uuid
        self._old_index = item.parent.children.index(item)
        self._old_layout = dict(item.layout)
        self.document.reparent_item(self.item_uuid, self.new_parent_uuid, layout=self.new_layout)

    def undo(self) -> None:
        if self._old_parent_uuid is not None:
            self.document.reparent_item(
                self.item_uuid,
                self._old_parent_uuid,
                layout=self._old_layout,
                index=self._old_index,
            )


class SetPropertyCommand(Command):
    """Set or clear a regular or layout property on an :class:`Item`."""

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
        self._old_value: Any = None
        self.description = f'Set {prop_name}'

    def execute(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None:
            return
        target = item.layout if self.is_layout else item.properties
        self._had_old = self.prop_name in target
        self._old_value = target.get(self.prop_name)
        if self.new_value is None:
            target.pop(self.prop_name, None)
        else:
            target[self.prop_name] = str(self.new_value)

    def undo(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None:
            return
        target = item.layout if self.is_layout else item.properties
        if self._had_old:
            target[self.prop_name] = self._old_value
        else:
            target.pop(self.prop_name, None)


class MoveLayoutChildCommand(Command):
    """Move a widget inside a ``Layout`` / ``GtkFixed`` container with optional grid snapping."""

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
        self.new_x = snap_coord(new_x, snap)
        self.new_y = snap_coord(new_y, snap)
        self._old_transform: str | None = None
        self._had_transform = False
        self.description = f'Move {item_uuid} to ({self.new_x}, {self.new_y})'

    def execute(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None:
            return
        self._had_transform = 'transform' in item.layout
        self._old_transform = item.layout.get('transform')
        self.document.move_layout_child(self.item_uuid, self.new_x, self.new_y)

    def undo(self) -> None:
        item = self.document.get_item(self.item_uuid)
        if item is None:
            return
        if self._had_transform and self._old_transform is not None:
            item.layout['transform'] = self._old_transform
        else:
            item.layout.pop('transform', None)
