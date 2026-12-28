"""GtkDM in-process GTK 4 Display Designer package (lazy GTK entrypoint)."""

from __future__ import annotations

from typing import Any

__all__ = ['Application']


def __getattr__(name: str) -> Any:
    """Lazily resolve GTK-coupled symbols such as :class:`~gtkdm.editor.app.Application`.

    :param name: Requested attribute name on :mod:`gtkdm.editor`.
    :returns: The resolved attribute.
    :raises AttributeError: If ``name`` is not exported by :mod:`gtkdm.editor`.
    """
    if name == 'Application':
        from gtkdm.editor.app import Application

        return Application
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
