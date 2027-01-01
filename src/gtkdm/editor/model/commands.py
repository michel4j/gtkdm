"""Undo/redo command stack for GtkDM Display Designer document mutations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from gtkdm.editor.model import Document, Item
    from gtkdm.editor.model.refs import RefSnapshot

__all__ = [
    'AddNotebookPageCommand',
    'AddWidgetCommand',
    'Command',
    'CommandStack',
    'InsertSubtreeCommand',
    'MoveLayoutChildCommand',
    'RemoveNotebookPageCommand',
    'RemoveWidgetCommand',
    'ReparentIntoNewNotebookPageCommand',
    'ReparentWidgetCommand',
    'ResizeRootCommand',
    'SetIdCommand',
    'SetMultiReferenceCommand',
    'SetPropertyCommand',
    'SetReferenceCommand',
    'SetStylesCommand',
    'UnwrapContainerCommand',
    'WrapWidgetCommand',
    'snap_coord',
]

_UNSET: Any = object()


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

    @property
    def undo_active_page(self) -> tuple[str, str | None] | None:
        """Optional ``(notebook_uuid, page_uuid)`` active-page hint after undo."""
        return None

    @property
    def redo_active_page(self) -> tuple[str, str | None] | None:
        """Optional ``(notebook_uuid, page_uuid)`` active-page hint after redo."""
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
        select_uuid: str | None = None,
    ) -> None:
        self.document = document
        self.item = item
        self.parent_uuid = parent_uuid
        self.index = index
        self.prev_selection_uuid = prev_selection_uuid
        self.select_uuid = select_uuid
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
        """Select ``select_uuid`` if provided, else the re-inserted subtree root item."""
        return self.select_uuid or self.item.uuid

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
        self._ref_snapshot: RefSnapshot | None = None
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
        """Remove the item, prune incoming refs to its subtree IDs, and record selection fallback."""
        from gtkdm.editor.model.refs import prune_incoming_refs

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

        removed_ids = [node.id for node in self.document._iter_subtree(removed) if node.id]
        self._ref_snapshot = prune_incoming_refs(self.document, removed_ids)

    def undo(self) -> None:
        """Re-insert the removed item subtree and restore pruned incoming references."""
        from gtkdm.editor.model.refs import restore_ref_snapshot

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
        if self._ref_snapshot:
            restore_ref_snapshot(self.document, self._ref_snapshot)


class ReparentWidgetCommand(Command):
    """Move an :class:`Item` from its current parent container to ``new_parent_uuid``.

    Snapshots and restores ``parent_uuid``, ``index``, ``child_name``,
    ``is_property_child``, and ``layout`` so cross-parent and slot moves undo
    losslessly.

    :param document: Target display document.
    :param item_uuid: UUID of the item to reparent.
    :param new_parent_uuid: Destination parent container UUID.
    :param new_layout: Optional explicit layout properties for the destination container.
    :param index: Optional insertion index within the destination container.
    :param child_name: Optional explicit destination slot name.
    :param is_property_child: Optional explicit ``<property>`` wrapper flag.
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        new_parent_uuid: str,
        new_layout: dict[str, str] | None = None,
        *,
        index: int | None = None,
        child_name: Any = _UNSET,
        is_property_child: bool | None = None,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.new_parent_uuid = new_parent_uuid
        self.new_layout = dict(new_layout) if new_layout is not None else None
        self.index = index
        self.child_name = child_name
        self.is_property_child = is_property_child
        self._old_parent_uuid: str | None = None
        self._old_index: int = -1
        self._old_child_name: str | None = None
        self._old_is_property_child: bool = False
        self._old_layout: dict[str, str] = {}
        self.description = f'Reparent {item_uuid}'

    @property
    def undo_select_uuid(self) -> str | None:
        """Keep the moved item selected after undo."""
        return self.item_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Keep the moved item selected after redo."""
        return self.item_uuid

    def execute(self) -> None:
        """Capture prior parent/slot/layout state and reparent the item."""
        item = self.document._require_item(self.item_uuid)
        if item.parent is None:
            raise ValueError(f'Cannot reparent top-level object {self.item_uuid!r}')
        old_parent = item.parent
        old_index = old_parent.children.index(item)
        old_child_name = item.child_name
        old_is_prop = item.is_property_child
        old_layout = dict(item.layout)

        kwargs: dict[str, Any] = {
            'layout': self.new_layout,
            'index': self.index,
        }
        if self.child_name is not _UNSET:
            kwargs['child_name'] = self.child_name
            kwargs['is_property_child'] = self.is_property_child

        self.document.reparent_item(self.item_uuid, self.new_parent_uuid, **kwargs)
        self._old_parent_uuid = old_parent.uuid
        self._old_index = old_index
        self._old_child_name = old_child_name
        self._old_is_property_child = old_is_prop
        self._old_layout = old_layout

    def undo(self) -> None:
        """Restore the item to its prior parent, index, slot metadata, and layout."""
        if self._old_parent_uuid is not None:
            self.document.reparent_item(
                self.item_uuid,
                self._old_parent_uuid,
                layout=self._old_layout,
                index=self._old_index,
                child_name=self._old_child_name,
                is_property_child=self._old_is_property_child,
            )


class ReparentIntoNewNotebookPageCommand(Command):
    """Atomically create a new ``GtkNotebookPage`` and reparent ``item_uuid`` into it.

    :param document: Target display document.
    :param item_uuid: UUID of the widget to move into the new page.
    :param notebook_uuid: Destination ``GtkNotebook`` UUID.
    :param page_index: Optional insertion index for the new page.
    :param prev_active_page_uuid: Active page UUID on the target notebook before execute.
    """

    def __init__(
        self,
        document: Document,
        item_uuid: str,
        notebook_uuid: str,
        *,
        page_index: int | None = None,
        prev_active_page_uuid: str | None = None,
    ) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.notebook_uuid = notebook_uuid
        self.page_index = page_index
        self.prev_active_page_uuid = prev_active_page_uuid
        self.created_page: Item | None = None
        self._old_parent_uuid: str | None = None
        self._old_index: int = -1
        self._old_child_name: str | None = None
        self._old_is_property_child: bool = False
        self._old_layout: dict[str, str] = {}
        self.description = f'Reparent {item_uuid} into new page'

    @property
    def undo_select_uuid(self) -> str | None:
        """Select the moved item after undo."""
        return self.item_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the moved item after execute/redo."""
        return self.item_uuid

    @property
    def undo_active_page(self) -> tuple[str, str | None] | None:
        """Restore prior active page on the destination notebook when undoing."""
        return (self.notebook_uuid, self.prev_active_page_uuid)

    @property
    def redo_active_page(self) -> tuple[str, str | None] | None:
        """Activate the created page on the destination notebook after execute/redo."""
        if self.created_page is None:
            return None
        return (self.notebook_uuid, self.created_page.uuid)

    def execute(self) -> None:
        """Create/insert the notebook page and reparent ``item_uuid`` into its ``child`` slot."""
        from gtkdm.editor.model.structure import make_notebook_page_item, next_notebook_page_label

        item = self.document._require_item(self.item_uuid)
        notebook = self.document._require_item(self.notebook_uuid, label='notebook')
        if notebook.object_class != 'GtkNotebook':
            raise ValueError(f'Expected GtkNotebook, got {notebook.object_class!r}')
        if item.parent is None:
            raise ValueError(f'Cannot reparent top-level object {self.item_uuid!r}')
        ancestor: Item | None = notebook
        while ancestor is not None:
            if ancestor is item:
                raise ValueError('Cannot reparent an item into itself or one of its descendants')
            ancestor = ancestor.parent

        old_parent = item.parent
        old_index = old_parent.children.index(item)
        old_child_name = item.child_name
        old_is_prop = item.is_property_child
        old_layout = dict(item.layout)

        if self.created_page is None:
            self.created_page = make_notebook_page_item(next_notebook_page_label(notebook))
        self.document.insert_existing_child(self.notebook_uuid, self.created_page, index=self.page_index)
        try:
            self.document.reparent_item(
                self.item_uuid,
                self.created_page.uuid,
                child_name='child',
                is_property_child=True,
            )
        except Exception:
            self.document.remove_item(self.created_page.uuid)
            raise

        self._old_parent_uuid = old_parent.uuid
        self._old_index = old_index
        self._old_child_name = old_child_name
        self._old_is_property_child = old_is_prop
        self._old_layout = old_layout

    def undo(self) -> None:
        """Restore the moved item to its prior parent/slot/layout and remove the created page."""
        if self._old_parent_uuid is not None:
            self.document.reparent_item(
                self.item_uuid,
                self._old_parent_uuid,
                layout=self._old_layout,
                index=self._old_index,
                child_name=self._old_child_name,
                is_property_child=self._old_is_property_child,
            )
        if self.created_page is not None and self.document.get_item(self.created_page.uuid) is not None:
            self.document.remove_item(self.created_page.uuid)


class WrapWidgetCommand(Command):
    """Wrap an eligible content widget in a newly created container (**Add Parent**).

    :param document: Target display document.
    :param item_uuid: UUID of the content widget to wrap.
    :param target_spec: Key in :data:`~gtkdm.editor.model.structure.ADD_PARENT_SPECS`.
    """

    def __init__(self, document: Document, item_uuid: str, target_spec: str) -> None:
        from gtkdm.editor.model.structure import ADD_PARENT_SPECS

        if target_spec not in ADD_PARENT_SPECS:
            raise ValueError(f'Unknown Add Parent target: {target_spec!r}')
        self.document = document
        self.item_uuid = item_uuid
        self.target_spec = target_spec
        self._spec = ADD_PARENT_SPECS[target_spec]
        self.new_parent: Item | None = None
        self._notebook_page: Item | None = None
        self._old_parent_uuid: str | None = None
        self._old_index: int = -1
        self._old_child_name: str | None = None
        self._old_is_property_child: bool = False
        self._old_layout: dict[str, str] = {}
        self.description = f'Wrap in {self._spec.label}'

    @property
    def undo_select_uuid(self) -> str | None:
        """Select the original wrapped widget after undo."""
        return self.item_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the newly created parent container after execute/redo."""
        return self.new_parent.uuid if self.new_parent is not None else None

    def execute(self) -> None:
        """Insert the new container at ``item``'s slot/layout and move ``item`` inside it."""
        from gtkdm.editor.model import Item, _new_uuid, sanitize_layout_for_target
        from gtkdm.editor.model.structure import can_wrap_item, make_notebook_page_item

        item = self.document._require_item(self.item_uuid)
        if not can_wrap_item(self.document, item):
            raise ValueError(f'Cannot wrap item {self.item_uuid!r} in a new container')
        assert item.parent is not None
        old_parent = item.parent
        old_index = old_parent.children.index(item)
        old_child_name = item.child_name
        old_is_prop = item.is_property_child
        old_layout = dict(item.layout)

        if self.new_parent is None:
            self.new_parent = Item(
                uuid=_new_uuid(),
                object_class=self._spec.object_class,
                properties=dict(self._spec.properties),
            )
            if self._spec.object_class == 'GtkNotebook':
                self._notebook_page = make_notebook_page_item('Page 1')
                self._notebook_page.parent = self.new_parent
                self.new_parent.children.append(self._notebook_page)

        wrapper = self.new_parent
        wrapper.parent = old_parent
        wrapper.child_name = old_child_name
        wrapper.is_property_child = old_is_prop
        wrapper.layout = dict(old_layout)

        old_parent.children[old_index] = wrapper
        self.document._register_subtree(wrapper)
        self.document._init_editor_slots_for_subtree(wrapper)

        # Place wrapped item inside the new container with spec §3.2 defaults
        if self._spec.object_class == 'GtkNotebook':
            assert self._notebook_page is not None
            item.parent = self._notebook_page
            item.child_name = 'child'
            item.is_property_child = True
            sanitize_layout_for_target(item, 'GtkNotebookPage')
            self._notebook_page.children.insert(0, item)
        elif self._spec.object_class == 'GtkPaned':
            item.parent = wrapper
            item.child_name = 'start-child'
            item.is_property_child = True
            item.layout.clear()
            wrapper.children.append(item)
        elif self._spec.object_class == 'GtkGrid':
            item.parent = wrapper
            item.child_name = None
            item.is_property_child = False
            item.layout = {'column': '0', 'row': '0'}
            wrapper.children.append(item)
        elif self._spec.object_class in ('Layout', 'GtkFixed'):
            item.parent = wrapper
            item.child_name = None
            item.is_property_child = False
            item.layout = {'transform': 'translate(0, 0)'}
            wrapper.children.append(item)
        else:
            item.parent = wrapper
            item.child_name = None
            item.is_property_child = False
            item.layout.clear()
            wrapper.children.append(item)

        self.document._sync_parent_editor_bounds(wrapper)
        self._old_parent_uuid = old_parent.uuid
        self._old_index = old_index
        self._old_child_name = old_child_name
        self._old_is_property_child = old_is_prop
        self._old_layout = old_layout

    def undo(self) -> None:
        """Restore the original widget to its prior slot and remove the wrapper container."""
        if self.new_parent is None or self._old_parent_uuid is None:
            return
        item = self.document._require_item(self.item_uuid)
        old_parent = self.document._require_item(self._old_parent_uuid, label='parent')
        wrapper = self.new_parent

        # Detach item before unregistering wrapper subtree so item stays registered
        if self._spec.object_class == 'GtkNotebook' and self._notebook_page is not None:
            if item in self._notebook_page.children:
                self._notebook_page.children.remove(item)
        elif item in wrapper.children:
            wrapper.children.remove(item)

        self.document._unregister_subtree(wrapper)
        wrapper.parent = None
        wrapper.child_name = None
        wrapper.is_property_child = False
        wrapper.layout.clear()

        item.parent = old_parent
        item.child_name = self._old_child_name
        item.is_property_child = self._old_is_property_child
        item.layout = dict(self._old_layout)
        old_parent.children[self._old_index] = item
        self.document._sync_parent_editor_bounds(old_parent)


def _format_coord(value: float) -> str:
    """Format a translated coordinate cleanly as an integer when integral."""
    rounded = round(value)
    if abs(value - rounded) < 1e-9:
        return str(int(rounded))
    return f'{value:g}'


class UnwrapContainerCommand(Command):
    """Remove a container and promote its content children into its grandparent (**Unwrap Container**).

    Drops auxiliary named children (e.g. ``GtkFrame`` ``label``) and ``GtkNotebookPage``
    wrappers along with the removed container, restoring them intact on undo.

    :param document: Target display document.
    :param container_uuid: UUID of the container to unwrap.
    """

    def __init__(self, document: Document, container_uuid: str) -> None:
        self.document = document
        self.container_uuid = container_uuid
        self._container: Item | None = None
        self._grandparent_uuid: str | None = None
        self._container_index: int = -1
        self._container_child_name: str | None = None
        self._container_is_property_child: bool = False
        self._container_layout: dict[str, str] = {}
        self._orig_container_children: list[Item] = []
        self._promoted_snapshots: list[tuple[Item, Item, int, str | None, bool, dict[str, str]]] = []
        self._ref_snapshot: RefSnapshot | None = None
        self.description = f'Unwrap {container_uuid}'

    @property
    def undo_select_uuid(self) -> str | None:
        """Select the restored container after undo."""
        return self.container_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the first promoted child after execute/redo."""
        if self._promoted_snapshots:
            return self._promoted_snapshots[0][0].uuid
        return None

    def execute(self) -> None:
        """Promote content children into the grandparent and drop the container subtree."""
        from gtkdm.editor.model import (
            PANED_SLOT_NAMES,
            _parse_nonneg_int,
            is_free_positioned,
            sanitize_layout_for_target,
        )
        from gtkdm.editor.model.refs import prune_incoming_refs
        from gtkdm.editor.model.structure import can_unwrap_container, promotable_children

        container = self.document._require_item(self.container_uuid)
        if not can_unwrap_container(self.document, container):
            raise ValueError(f'Cannot unwrap container {self.container_uuid!r}')
        assert container.parent is not None
        grandparent = container.parent
        gp_class = grandparent.object_class
        container_index = grandparent.children.index(container)
        container_child_name = container.child_name
        container_is_prop = container.is_property_child
        container_layout = dict(container.layout)
        orig_children = list(container.children)
        promoted = promotable_children(container)

        snapshots: list[tuple[Item, Item, int, str | None, bool, dict[str, str]]] = []
        for child in promoted:
            assert child.parent is not None
            snapshots.append((
                child,
                child.parent,
                child.parent.children.index(child),
                child.child_name,
                child.is_property_child,
                dict(child.layout),
            ))

        # Detach promoted children from their original parent while keeping them registered
        for child, orig_parent, _idx, _cname, _is_prop, _layout in snapshots:
            orig_parent.children.remove(child)

        # Remove container and unregister container + dropped auxiliary/page wrappers
        grandparent.children.pop(container_index)
        container.parent = None
        self.document._unregister_subtree(container)

        # Place promoted children into grandparent according to §2.4 rules
        insert_pos = container_index
        if is_free_positioned(gp_class):
            px, py = self.document.parse_translate(container_layout.get('transform'))
            src_free = is_free_positioned(container.object_class)
            for idx, child in enumerate(promoted):
                cx, cy = self.document.parse_translate(child.layout.get('transform')) if src_free else (0.0, 0.0)
                sanitize_layout_for_target(child, gp_class)
                if src_free:
                    tx, ty = px + cx, py + cy
                elif idx == 0:
                    tx, ty = px, py
                else:
                    tx, ty = self.document.next_free_position(
                        grandparent.uuid,
                        {'transform': f'translate({_format_coord(px)}, {_format_coord(py)})'},
                    )
                child.parent = grandparent
                child.child_name = None
                child.is_property_child = False
                child.layout = {'transform': f'translate({_format_coord(tx)}, {_format_coord(ty)})'}
                grandparent.children.insert(insert_pos, child)
                insert_pos += 1
        elif gp_class == 'GtkGrid':
            pcol = _parse_nonneg_int(container_layout.get('column'), 0)
            prow = _parse_nonneg_int(container_layout.get('row'), 0)
            src_grid = container.object_class == 'GtkGrid'
            for idx, child in enumerate(promoted):
                if idx == 0 and len(promoted) == 1:
                    col_span = max(1, _parse_nonneg_int(container_layout.get('column-span'), 1))
                    row_span = max(1, _parse_nonneg_int(container_layout.get('row-span'), 1))
                    col, row = pcol, prow
                elif idx == 0:
                    col_span = max(1, _parse_nonneg_int(child.layout.get('column-span'), 1)) if src_grid else 1
                    row_span = max(1, _parse_nonneg_int(child.layout.get('row-span'), 1)) if src_grid else 1
                    col, row = pcol, prow
                else:
                    col_span = max(1, _parse_nonneg_int(child.layout.get('column-span'), 1)) if src_grid else 1
                    row_span = max(1, _parse_nonneg_int(child.layout.get('row-span'), 1)) if src_grid else 1
                    col, row = self.document.next_unoccupied_grid_footprint(
                        grandparent.uuid,
                        col_span=col_span,
                        row_span=row_span,
                    )
                sanitize_layout_for_target(child, gp_class)
                child.layout = {'column': str(col), 'row': str(row)}
                if col_span > 1:
                    child.layout['column-span'] = str(col_span)
                if row_span > 1:
                    child.layout['row-span'] = str(row_span)
                child.parent = grandparent
                child.child_name = None
                child.is_property_child = False
                grandparent.children.insert(insert_pos, child)
                insert_pos += 1
        elif gp_class == 'GtkPaned':
            if len(promoted) == 1:
                child = promoted[0]
                slot = container_child_name if container_child_name in PANED_SLOT_NAMES else self.document.first_free_paned_slot(grandparent.uuid)
                child.parent = grandparent
                child.child_name = slot
                child.is_property_child = True
                child.layout.clear()
                grandparent.children.insert(insert_pos, child)
            else:
                for child, slot in zip(promoted, PANED_SLOT_NAMES, strict=True):
                    child.parent = grandparent
                    child.child_name = slot
                    child.is_property_child = True
                    child.layout.clear()
                    grandparent.children.insert(insert_pos, child)
                    insert_pos += 1
        elif gp_class == 'GtkNotebookPage':
            child = promoted[0]
            child.parent = grandparent
            child.child_name = 'child'
            child.is_property_child = True
            child.layout.clear()
            grandparent.children.insert(insert_pos, child)
        else:
            keep_overlay = container.object_class == 'GtkOverlay' and gp_class == 'GtkOverlay'
            inherit_overlay = (
                gp_class == 'GtkOverlay'
                and container_child_name == 'overlay'
                and not container_is_prop
            )
            inherit_prop_child = container_is_prop and container_child_name == 'child'
            for child in promoted:
                child.parent = grandparent
                if inherit_overlay:
                    child.child_name = 'overlay'
                    child.is_property_child = False
                elif inherit_prop_child:
                    child.child_name = 'child'
                    child.is_property_child = True
                else:
                    preserve_ov = keep_overlay and child.child_name == 'overlay' and not child.is_property_child
                    child.child_name = 'overlay' if preserve_ov else None
                    child.is_property_child = False
                child.layout.clear()
                grandparent.children.insert(insert_pos, child)
                insert_pos += 1

        self.document._sync_parent_editor_bounds(grandparent)
        dropped_ids = [node.id for node in self.document._iter_subtree(container) if node.id]
        self._ref_snapshot = prune_incoming_refs(self.document, dropped_ids)
        self._container = container
        self._grandparent_uuid = grandparent.uuid
        self._container_index = container_index
        self._container_child_name = container_child_name
        self._container_is_property_child = container_is_prop
        self._container_layout = container_layout
        self._orig_container_children = orig_children
        self._promoted_snapshots = snapshots

    def undo(self) -> None:
        """Remove promoted children, restore container/wrappers, and restore pruned incoming refs."""
        from gtkdm.editor.model.refs import restore_ref_snapshot

        if self._container is None or self._grandparent_uuid is None:
            return
        grandparent = self.document._require_item(self._grandparent_uuid, label='grandparent')
        container = self._container

        for child, _orig_parent, _idx, _cname, _is_prop, _layout in self._promoted_snapshots:
            if child in grandparent.children:
                grandparent.children.remove(child)

        # Restore promoted children back into their original parents in ascending index order
        by_parent: dict[str, list[tuple[Item, Item, int, str | None, bool, dict[str, str]]]] = {}
        for snap in self._promoted_snapshots:
            by_parent.setdefault(snap[1].uuid, []).append(snap)
        for group in by_parent.values():
            for child, orig_parent, orig_idx, orig_cname, orig_is_prop, orig_layout in sorted(
                group, key=lambda s: s[2]
            ):
                child.parent = orig_parent
                child.child_name = orig_cname
                child.is_property_child = orig_is_prop
                child.layout = dict(orig_layout)
                pos = max(0, min(orig_idx, len(orig_parent.children)))
                orig_parent.children.insert(pos, child)

        container.children = list(self._orig_container_children)
        container.parent = grandparent
        container.child_name = self._container_child_name
        container.is_property_child = self._container_is_property_child
        container.layout = dict(self._container_layout)
        pos = max(0, min(self._container_index, len(grandparent.children)))
        grandparent.children.insert(pos, container)
        for node in self.document._iter_subtree(container):
            self.document.registry[node.uuid] = node
        self.document._sync_parent_editor_bounds(grandparent)
        if self._ref_snapshot:
            restore_ref_snapshot(self.document, self._ref_snapshot)


class AddNotebookPageCommand(Command):
    """Append a new empty ``GtkNotebookPage`` with a ``'Page N'`` ``GtkLabel`` tab.

    :param document: Target display document.
    :param notebook_uuid: Target ``GtkNotebook`` UUID.
    :param prev_selection_uuid: Prior selection UUID to restore on undo.
    :param prev_active_page_uuid: Prior active page UUID to restore on undo.
    """

    def __init__(
        self,
        document: Document,
        notebook_uuid: str,
        *,
        prev_selection_uuid: str | None = None,
        prev_active_page_uuid: str | None = None,
    ) -> None:
        self.document = document
        self.notebook_uuid = notebook_uuid
        self.prev_selection_uuid = prev_selection_uuid
        self.prev_active_page_uuid = prev_active_page_uuid
        self.created_page: Item | None = None
        self.description = 'Add Notebook Page'

    @property
    def undo_select_uuid(self) -> str | None:
        """Restore prior selection (or notebook) after undo."""
        if self.prev_selection_uuid and self.document.get_item(self.prev_selection_uuid) is not None:
            return self.prev_selection_uuid
        return self.notebook_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the newly created ``GtkNotebookPage`` after execute/redo."""
        return self.created_page.uuid if self.created_page is not None else self.notebook_uuid

    @property
    def undo_active_page(self) -> tuple[str, str | None] | None:
        """Restore the previously active notebook page on undo."""
        return (self.notebook_uuid, self.prev_active_page_uuid)

    @property
    def redo_active_page(self) -> tuple[str, str | None] | None:
        """Activate the newly added notebook page on execute/redo."""
        if self.created_page is None:
            return None
        return (self.notebook_uuid, self.created_page.uuid)

    def execute(self) -> None:
        """Append the new page on first execute or re-insert the same page on redo."""
        from gtkdm.editor.model.structure import make_notebook_page_item, next_notebook_page_label

        notebook = self.document._require_item(self.notebook_uuid, label='notebook')
        if notebook.object_class != 'GtkNotebook':
            raise ValueError(f'Expected GtkNotebook, got {notebook.object_class!r}')
        if self.created_page is None:
            self.created_page = make_notebook_page_item(next_notebook_page_label(notebook))
        self.document.insert_existing_child(self.notebook_uuid, self.created_page)

    def undo(self) -> None:
        """Remove the created ``GtkNotebookPage``."""
        if self.created_page is not None and self.document.get_item(self.created_page.uuid) is not None:
            self.document.remove_item(self.created_page.uuid)


class RemoveNotebookPageCommand(Command):
    """Remove a ``GtkNotebookPage`` from its parent ``GtkNotebook``.

    :param document: Target display document.
    :param page_uuid: UUID of the ``GtkNotebookPage`` to remove.
    """

    def __init__(self, document: Document, page_uuid: str) -> None:
        self.document = document
        self.page_uuid = page_uuid
        self._notebook_uuid: str | None = None
        self._removed_page: Item | None = None
        self._index: int = -1
        self._neighbor_page_uuid: str | None = None
        self._ref_snapshot: RefSnapshot | None = None
        self.description = 'Remove Notebook Page'

    @property
    def undo_select_uuid(self) -> str | None:
        """Re-select the restored ``GtkNotebookPage`` after undo."""
        return self.page_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Select the clamped neighbor page (or parent ``GtkNotebook``) after redo."""
        return self._neighbor_page_uuid or self._notebook_uuid

    @property
    def undo_active_page(self) -> tuple[str, str | None] | None:
        """Activate the restored page on undo."""
        if self._notebook_uuid is None:
            return None
        return (self._notebook_uuid, self.page_uuid)

    @property
    def redo_active_page(self) -> tuple[str, str | None] | None:
        """Activate the clamped neighbor page (or ``None`` if 0 pages remain) on redo."""
        if self._notebook_uuid is None:
            return None
        return (self._notebook_uuid, self._neighbor_page_uuid)

    def execute(self) -> None:
        """Remove the page, prune incoming refs to its subtree IDs, and record neighbor UUID."""
        from gtkdm.editor.model.refs import prune_incoming_refs
        from gtkdm.editor.model.structure import notebook_pages

        page = self.document._require_item(self.page_uuid)
        if page.object_class != 'GtkNotebookPage' or page.parent is None:
            raise ValueError(f'Item {self.page_uuid!r} is not a parented GtkNotebookPage')
        notebook = page.parent
        removed, parent, idx = self.document.remove_item(self.page_uuid)
        removed_ids = [node.id for node in self.document._iter_subtree(removed) if node.id]
        self._ref_snapshot = prune_incoming_refs(self.document, removed_ids)
        remaining = notebook_pages(notebook)
        if remaining:
            page_pos = min(idx, len(remaining) - 1)
            self._neighbor_page_uuid = remaining[page_pos].uuid
        else:
            self._neighbor_page_uuid = None
        self._notebook_uuid = parent.uuid
        self._removed_page = removed
        self._index = idx

    def undo(self) -> None:
        """Re-insert the removed ``GtkNotebookPage`` and restore pruned incoming references."""
        from gtkdm.editor.model.refs import restore_ref_snapshot

        if self._removed_page is not None and self._notebook_uuid is not None:
            self.document.insert_existing_child(
                self._notebook_uuid,
                self._removed_page,
                index=self._index,
            )
            if self._ref_snapshot:
                restore_ref_snapshot(self.document, self._ref_snapshot)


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


def _find_matching_prop_key(item: Item, norm_prop: str) -> str | None:
    """Return the existing key in ``item.properties`` matching ``norm_prop``."""
    for key in item.properties:
        if key.replace('_', '-') == norm_prop:
            return key
    return None


def _tree_preorder_index(document: Document) -> dict[str, int]:
    """Map every item UUID in ``document.objects`` to its pre-order traversal index."""
    order: dict[str, int] = {}
    idx = 0
    for top in document.objects:
        for node in document._iter_subtree(top):
            order[node.uuid] = idx
            idx += 1
    return order


class SetReferenceCommand(Command):
    """Atomically set or clear a single-ID object/widget reference property.

    When ``target_uuid`` points to an unnamed item (``id == ''``), assigns a
    Blueprint-valid ID via :func:`~gtkdm.editor.model.refs.generate_auto_id` in
    the same undo step. Undo restores prior property presence, value, and
    ``property_attrs`` and clears any auto-assigned target ID. Redo reuses the
    exact same assigned ID deterministically.

    :param document: Target display document.
    :param source_uuid: UUID of the item owning the reference property.
    :param prop_name: Reference property name (hyphen or underscore spelling).
    :param target_uuid: Target item UUID, or ``None`` to clear the reference.
    """

    def __init__(
        self,
        document: Document,
        source_uuid: str,
        prop_name: str,
        target_uuid: str | None,
    ) -> None:
        self.document = document
        self.source_uuid = source_uuid
        self.prop_name = prop_name
        self.target_uuid = target_uuid
        self._prop_key: str = prop_name
        self._had_old: bool = False
        self._old_value: str | None = None
        self._old_attrs: dict[str, str] | None = None
        self._assigned_target_uuid: str | None = None
        self._assigned_target_id: str | None = None
        self._initialized: bool = False
        self.description = f'Set {prop_name}'

    @property
    def auto_assigned_any(self) -> bool:
        """Return ``True`` if this command assigned an auto-ID to its target."""
        return self._assigned_target_id is not None

    @property
    def undo_select_uuid(self) -> str | None:
        """Keep the source item selected after undo."""
        return self.source_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Keep the source item selected after execute/redo."""
        return self.source_uuid

    @property
    def is_noop(self) -> bool:
        """Return ``True`` when effective target is unchanged and no auto-ID is needed."""
        source = self.document.get_item(self.source_uuid)
        if source is None:
            return False
        norm = self.prop_name.replace('_', '-')
        existing_key = _find_matching_prop_key(source, norm)
        if self.target_uuid is None:
            return existing_key is None
        target = self.document.get_item(self.target_uuid)
        if target is None or not target.id or existing_key is None:
            return False
        return source.properties[existing_key].strip() == target.id

    def execute(self) -> None:
        """Snapshot prior state, auto-assign target ID if needed, and update the reference."""
        from gtkdm.editor.model.refs import generate_auto_id

        source = self.document._require_item(self.source_uuid, label='source')
        norm = self.prop_name.replace('_', '-')
        if not self._initialized:
            existing_key = _find_matching_prop_key(source, norm)
            self._prop_key = existing_key if existing_key is not None else self.prop_name
            self._had_old = self._prop_key in source.properties
            self._old_value = source.properties.get(self._prop_key)
            self._old_attrs = (
                dict(source.property_attrs[self._prop_key])
                if self._prop_key in source.property_attrs
                else None
            )
            self._initialized = True

        if self.target_uuid is None:
            self.document.set_property(self.source_uuid, self._prop_key, None)
            return

        target = self.document._require_item(self.target_uuid, label='target')
        if self._assigned_target_id is not None and self._assigned_target_uuid == target.uuid:
            target_id = self._assigned_target_id
            if target.id != target_id:
                self.document.set_id(target.uuid, target_id)
        elif not target.id:
            assigned = generate_auto_id(target.object_class, self.document.existing_ids())
            self.document.set_id(target.uuid, assigned)
            self._assigned_target_uuid = target.uuid
            self._assigned_target_id = assigned
            target_id = assigned
        else:
            target_id = target.id

        self.document.set_property(self.source_uuid, self._prop_key, target_id)

    def undo(self) -> None:
        """Restore prior property presence/value/attrs and clear any auto-assigned target ID."""
        if self._had_old:
            self.document.set_property(
                self.source_uuid,
                self._prop_key,
                self._old_value,
                attrs=self._old_attrs,
            )
        else:
            self.document.set_property(self.source_uuid, self._prop_key, None)
        if self._assigned_target_uuid is not None and self._assigned_target_id is not None:
            target = self.document.get_item(self._assigned_target_uuid)
            if target is not None and target.id == self._assigned_target_id:
                self.document.set_id(target.uuid, '')


class SetMultiReferenceCommand(Command):
    """Atomically update a multi-ID widget reference list (``GtkSizeGroup`` or ``HideSwitch``).

    Preserves existing order for kept items (including ``preserved_dangling_ids``)
    and appends newly added targets in document tree pre-order. Assigns auto-IDs
    to unnamed targets atomically, restores prior state losslessly on undo, and
    reuses assigned IDs deterministically on redo.

    :param document: Target display document.
    :param source_uuid: UUID of the item owning the reference list.
    :param prop_name: Reference property name (typically ``'widgets'``).
    :param target_uuids: Selected valid target item UUIDs.
    :param preserved_dangling_ids: Pre-existing dangling XML ``id`` strings to retain.
    """

    def __init__(
        self,
        document: Document,
        source_uuid: str,
        prop_name: str,
        target_uuids: Sequence[str],
        *,
        preserved_dangling_ids: Sequence[str] = (),
    ) -> None:
        self.document = document
        self.source_uuid = source_uuid
        self.prop_name = prop_name
        self.target_uuids: list[str] = list(dict.fromkeys(target_uuids))
        self.preserved_dangling_ids: list[str] = [
            tok for tok in dict.fromkeys(s.strip() for s in preserved_dangling_ids) if tok
        ]
        self._is_size_group: bool = False
        self._prop_key: str = prop_name
        self._had_old: bool = False
        self._old_value: str | None = None
        self._old_attrs: dict[str, str] | None = None
        self._old_size_group_widgets: list[str] = []
        self._assigned_ids: dict[str, str] = {}
        self._ordered_added_uuids: list[str] = []
        self._initialized: bool = False
        self.description = f'Set {prop_name}'

    @property
    def auto_assigned_any(self) -> bool:
        """Return ``True`` if this command assigned an auto-ID to any target."""
        return bool(self._assigned_ids)

    @property
    def undo_select_uuid(self) -> str | None:
        """Keep the source item selected after undo."""
        return self.source_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Keep the source item selected after execute/redo."""
        return self.source_uuid

    def _compute_plan(self, source: Item) -> tuple[bool, list[str], list[str], list[Item]]:
        """Compute ``(is_size_group, current_ids, kept_and_dangling, added_items)``."""
        norm = self.prop_name.replace('_', '-')
        is_sg = source.object_class == 'GtkSizeGroup' and norm == 'widgets'
        if is_sg:
            current_ids = [w.strip() for w in source.size_group_widgets if w.strip()]
        else:
            existing_key = _find_matching_prop_key(source, norm)
            raw = source.properties.get(existing_key, '') if existing_key is not None else ''
            current_ids = [t.strip() for t in raw.split(',') if t.strip()]

        dangling_set = set(self.preserved_dangling_ids)
        target_items: list[Item] = []
        target_ids_with_name: set[str] = set()
        for tuuid in self.target_uuids:
            item = self.document._require_item(tuuid, label='target')
            target_items.append(item)
            if item.id:
                target_ids_with_name.add(item.id)

        kept_ids: list[str] = []
        seen: set[str] = set()
        for cid in current_ids:
            if (cid in target_ids_with_name or cid in dangling_set) and cid not in seen:
                kept_ids.append(cid)
                seen.add(cid)
        for did in self.preserved_dangling_ids:
            if did not in seen:
                kept_ids.append(did)
                seen.add(did)

        order = _tree_preorder_index(self.document)
        added_items = [item for item in target_items if not item.id or item.id not in seen]
        added_items.sort(key=lambda it: order.get(it.uuid, len(order)))
        return (is_sg, current_ids, kept_ids, added_items)

    @property
    def is_noop(self) -> bool:
        """Return ``True`` when the effective ID list is unchanged and no auto-ID is needed."""
        source = self.document.get_item(self.source_uuid)
        if source is None:
            return False
        norm = self.prop_name.replace('_', '-')
        try:
            is_sg, current_ids, kept_ids, added_items = self._compute_plan(source)
        except KeyError:
            return False
        if any(not item.id for item in added_items):
            return False
        new_ids = list(kept_ids)
        seen = set(new_ids)
        for item in added_items:
            if item.id not in seen:
                new_ids.append(item.id)
                seen.add(item.id)
        if is_sg:
            return new_ids == source.size_group_widgets
        existing_key = _find_matching_prop_key(source, norm)
        if not new_ids:
            return existing_key is None
        if existing_key is None:
            return False
        return source.properties[existing_key] == ', '.join(new_ids)

    def execute(self) -> None:
        """Snapshot prior state, auto-assign IDs to unnamed targets, and store canonical list."""
        from gtkdm.editor.model.refs import generate_auto_id

        source = self.document._require_item(self.source_uuid, label='source')
        norm = self.prop_name.replace('_', '-')
        is_sg, _current_ids, kept_ids, added_items = self._compute_plan(source)

        if not self._initialized:
            self._is_size_group = is_sg
            if is_sg:
                self._old_size_group_widgets = list(source.size_group_widgets)
            else:
                existing_key = _find_matching_prop_key(source, norm)
                self._prop_key = existing_key if existing_key is not None else self.prop_name
                self._had_old = self._prop_key in source.properties
                self._old_value = source.properties.get(self._prop_key)
                self._old_attrs = (
                    dict(source.property_attrs[self._prop_key])
                    if self._prop_key in source.property_attrs
                    else None
                )
            self._ordered_added_uuids = [item.uuid for item in added_items]
            self._initialized = True

        taken = self.document.existing_ids()
        new_ids = list(kept_ids)
        seen = set(new_ids)
        for tuuid in self._ordered_added_uuids:
            target = self.document._require_item(tuuid, label='target')
            if tuuid in self._assigned_ids:
                assigned = self._assigned_ids[tuuid]
                if target.id != assigned:
                    self.document.set_id(target.uuid, assigned)
                taken.add(assigned)
                tid = assigned
            elif not target.id:
                assigned = generate_auto_id(target.object_class, taken)
                self.document.set_id(target.uuid, assigned)
                self._assigned_ids[tuuid] = assigned
                taken.add(assigned)
                tid = assigned
            else:
                tid = target.id
            if tid not in seen:
                new_ids.append(tid)
                seen.add(tid)

        if self._is_size_group:
            self.document.set_size_group_widgets(self.source_uuid, new_ids)
        elif new_ids:
            self.document.set_property(self.source_uuid, self._prop_key, ', '.join(new_ids))
        else:
            self.document.set_property(self.source_uuid, self._prop_key, None)

    def undo(self) -> None:
        """Restore prior reference list/attrs and clear all auto-assigned target IDs."""
        if self._is_size_group:
            self.document.set_size_group_widgets(self.source_uuid, self._old_size_group_widgets)
        elif self._had_old:
            self.document.set_property(
                self.source_uuid,
                self._prop_key,
                self._old_value,
                attrs=self._old_attrs,
            )
        else:
            self.document.set_property(self.source_uuid, self._prop_key, None)

        for tuuid, assigned in self._assigned_ids.items():
            target = self.document.get_item(tuuid)
            if target is not None and target.id == assigned:
                self.document.set_id(tuuid, '')


class SetIdCommand(Command):
    """Set or clear the user-facing XML ``id`` attribute with atomic reference integrity.

    Non-empty renames rewrite incoming references; clearing (``''``) prunes incoming
    references; naming a previously unnamed item skips rewrite and sets
    :attr:`refs_affected` if an existing reference already mentions ``new_id``.

    :param document: Target display document.
    :param item_uuid: Target item UUID.
    :param new_id: New XML ``id`` (empty string clears the ID).
    """

    def __init__(self, document: Document, item_uuid: str, new_id: str) -> None:
        self.document = document
        self.item_uuid = item_uuid
        self.new_id = new_id
        self._old_id: str = ''
        self._ref_snapshot: RefSnapshot | None = None
        self.refs_affected: bool = False
        self.description = f'Set id to {new_id!r}'

    @property
    def undo_select_uuid(self) -> str | None:
        """Keep the edited item selected after undo."""
        return self.item_uuid

    @property
    def redo_select_uuid(self) -> str | None:
        """Keep the edited item selected after execute/redo."""
        return self.item_uuid

    def execute(self) -> None:
        """Capture prior ID, update ``item.id``, and atomically rewrite/prune incoming refs."""
        from gtkdm.editor.model.refs import (
            has_incoming_refs,
            prune_incoming_refs,
            rewrite_incoming_refs,
        )

        item = self.document._require_item(self.item_uuid)
        old_id = item.id
        self.document.set_id(self.item_uuid, self.new_id)
        self._old_id = old_id

        if old_id and not self.new_id:
            self._ref_snapshot = prune_incoming_refs(self.document, [old_id])
            self.refs_affected = bool(self._ref_snapshot)
        elif old_id and self.new_id and old_id != self.new_id:
            self._ref_snapshot = rewrite_incoming_refs(self.document, old_id, self.new_id)
            self.refs_affected = bool(self._ref_snapshot)
        elif not old_id and self.new_id:
            self._ref_snapshot = None
            self.refs_affected = has_incoming_refs(self.document, [self.new_id])
        else:
            self._ref_snapshot = None
            self.refs_affected = False

    def undo(self) -> None:
        """Restore the previous XML ``id`` and any rewritten or pruned incoming references."""
        from gtkdm.editor.model.refs import restore_ref_snapshot

        self.document.set_id(self.item_uuid, self._old_id)
        if self._ref_snapshot:
            restore_ref_snapshot(self.document, self._ref_snapshot)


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
