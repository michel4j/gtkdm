"""Thin GTK 4 ``Gdk.Clipboard`` adapter implementing :class:`ClipboardPort`."""

from __future__ import annotations

from collections.abc import Callable
import logging

import gi

gi.require_version('Gdk', '4.0')

from gi.repository import Gdk, Gio, GLib  # noqa: E402

from gtkdm.editor.model.clipboard import GTKDM_WIDGET_MIME  # noqa: E402

__all__ = ['GdkClipboardAdapter', 'PASTE_MIME_TYPES']

_LOG = logging.getLogger('gtkdm.editor')

PASTE_MIME_TYPES: tuple[str, ...] = (
    GTKDM_WIDGET_MIME,
    'text/plain;charset=utf-8',
    'text/plain',
)


class GdkClipboardAdapter:
    """Production :class:`~gtkdm.editor.model.clipboard.ClipboardPort` backed by ``Gdk.Clipboard``.

    Writes a ``Gdk.ContentProvider.new_union`` offering :data:`GTKDM_WIDGET_MIME` (UTF-8
    bytes, preferred) and ``text/plain`` via ``new_for_value(str)``. Reads negotiate
    :data:`PASTE_MIME_TYPES` in preference order and always drain the returned stream
    asynchronously via ``Gio.MemoryOutputStream.splice_async`` to avoid local-pipe deadlocks.

    :param clipboard: Target ``Gdk.Clipboard`` instance for the active display.
    """

    def __init__(self, clipboard: Gdk.Clipboard) -> None:
        self._clipboard = clipboard

    def write(self, xml_payload: str) -> None:
        """Offer ``xml_payload`` as custom GtkDM XML MIME and plain text fallback.

        :param xml_payload: Canonical ``<interface>`` XML payload text.
        """
        encoded = GLib.Bytes.new(xml_payload.encode('utf-8'))
        provider = Gdk.ContentProvider.new_union([
            Gdk.ContentProvider.new_for_bytes(GTKDM_WIDGET_MIME, encoded),
            Gdk.ContentProvider.new_for_value(xml_payload),
        ])
        self._clipboard.set_content(provider)

    def read_async(
        self,
        callback: Callable[[str | None, bool], None],
        cancellable: Gio.Cancellable | None = None,
    ) -> None:
        """Read clipboard text asynchronously without blocking the GTK main loop.

        Treats ``Gio.IOErrorEnum.NOT_SUPPORTED`` and ``Gio.IOErrorEnum.CANCELLED``
        as silent no-ops invoking ``callback(None, False)``.

        :param callback: Receiver invoked with ``(text, is_custom_mime)`` or ``(None, False)``.
        :param cancellable: Optional window-scoped ``Gio.Cancellable``.
        """
        if cancellable is not None and cancellable.is_cancelled():
            callback(None, False)
            return

        def _on_read_ready(cb: Gdk.Clipboard, res: Gio.AsyncResult) -> None:
            try:
                stream, mime_type = cb.read_finish(res)
            except GLib.Error as err:
                if not (
                    err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_SUPPORTED)
                    or err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.NOT_FOUND)
                    or err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED)
                ):
                    _LOG.warning('Clipboard read failed: %s', err.message)
                callback(None, False)
                return

            if stream is None:
                callback(None, False)
                return

            out = Gio.MemoryOutputStream.new_resizable()

            def _on_splice_ready(
                out_stream: Gio.MemoryOutputStream,
                splice_res: Gio.AsyncResult,
            ) -> None:
                try:
                    out_stream.splice_finish(splice_res)
                    data = out_stream.steal_as_bytes().get_data() or b''
                except GLib.Error as err:
                    if not err.matches(Gio.io_error_quark(), Gio.IOErrorEnum.CANCELLED):
                        _LOG.warning('Clipboard stream read failed: %s', err.message)
                    callback(None, False)
                    return
                callback(data.decode('utf-8', errors='replace'), mime_type == GTKDM_WIDGET_MIME)

            out.splice_async(
                stream,
                Gio.OutputStreamSpliceFlags.CLOSE_SOURCE | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
                GLib.PRIORITY_DEFAULT,
                cancellable,
                _on_splice_ready,
            )

        self._clipboard.read_async(
            list(PASTE_MIME_TYPES),
            GLib.PRIORITY_DEFAULT,
            cancellable,
            _on_read_ready,
        )

    def has_pasteable_format(self) -> bool:
        """Return ``True`` if the clipboard advertises custom XML or plain text."""
        formats = self._clipboard.get_formats()
        return any(formats.contain_mime_type(mime) for mime in PASTE_MIME_TYPES)

    def connect_changed(self, callback: Callable[[], None]) -> int:
        """Subscribe ``callback`` to ``Gdk.Clipboard::changed`` notifications.

        :param callback: Zero-argument listener invoked when clipboard contents change.
        :returns: GLib signal handler ID for :meth:`disconnect`.
        """
        return self._clipboard.connect('changed', lambda _cb: callback())

    def disconnect(self, handler_id: int) -> None:
        """Disconnect a previously registered ``Gdk.Clipboard::changed`` handler.

        :param handler_id: Handler ID returned by :meth:`connect_changed`.
        """
        self._clipboard.disconnect(handler_id)
