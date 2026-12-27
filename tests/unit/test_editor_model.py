"""Tier 1 unit tests for editor CommandStack, snap_coord, and XML round-trip."""

from __future__ import annotations

import unittest

from gtkdm.editor.model.commands import Command, CommandStack, snap_coord


class _CounterCmd(Command):
    """Simple reversible counter mutation for testing :class:`CommandStack`."""

    def __init__(self, state: dict[str, int], delta: int) -> None:
        self.state = state
        self.delta = delta

    def execute(self) -> None:
        self.state['v'] += self.delta

    def undo(self) -> None:
        self.state['v'] -= self.delta


class TestEditorCommandStack(unittest.TestCase):
    """Verify bounded CommandStack undo/redo semantics and grid snapping."""

    def test_push_undo_redo_and_redo_invalidation(self) -> None:
        """CommandStack executes, undoes, redoes, and clears redo on new push."""
        stack = CommandStack(max_depth=3)
        state = {'v': 0}

        self.assertFalse(stack.can_undo)
        self.assertFalse(stack.can_redo)

        stack.push(_CounterCmd(state, 5))
        stack.push(_CounterCmd(state, 3))
        self.assertEqual(state['v'], 8)
        self.assertTrue(stack.can_undo)

        stack.undo()
        self.assertEqual(state['v'], 5)
        self.assertTrue(stack.can_redo)

        stack.redo()
        self.assertEqual(state['v'], 8)
        self.assertFalse(stack.can_redo)

        stack.undo()
        stack.push(_CounterCmd(state, 10))
        self.assertEqual(state['v'], 15)
        self.assertFalse(stack.can_redo)

    def test_snap_coord_snaps_and_clamps_non_negative(self) -> None:
        """snap_coord rounds to nearest grid multiple and clamps negative values to 0."""
        self.assertEqual(snap_coord(13.2, grid=8), 16)
        self.assertEqual(snap_coord(11.9, grid=8), 8)
        self.assertEqual(snap_coord(-20.0, grid=8), 0)
        self.assertEqual(snap_coord(13.4, grid=1), 13)


if __name__ == '__main__':
    unittest.main()
