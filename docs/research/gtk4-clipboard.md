# GTK 4 `Gdk.Clipboard` Research: Custom MIME, Async I/O, and Headless Testability

Research notes for [#82](https://github.com/michel4j/gtkdm/issues/82) (part of Wayfinder map [#81](https://github.com/michel4j/gtkdm/issues/81)).
Verified against official GTK 4 / GDK 4 / Wayland documentation and tested empirically against the workspace environment (**GTK 4.24.2**, **PyGObject 3.58.1**, CPython 3.15.3) under `xvfb-run` (`GDK_BACKEND=x11`) and headless (`DISPLAY`/`WAYLAND_DISPLAY` unset).

---

## 1. Multi-Format `Gdk.ContentProvider` in PyGObject

### Recommended construction

Combine a custom-MIME bytes provider with a plain-text value provider using `Gdk.ContentProvider.new_union()`:

```python
from gi.repository import Gdk, GLib

CUSTOM_MIME = 'application/vnd.gtkdm.widgets+xml'  # exact MIME TBD in design ticket

def build_content_provider(
    payload: bytes,
    mime_type: str = CUSTOM_MIME,
    text_fallback: str | None = None,
) -> Gdk.ContentProvider:
    providers: list[Gdk.ContentProvider] = [
        Gdk.ContentProvider.new_for_bytes(mime_type, GLib.Bytes.new(payload)),
    ]
    if text_fallback is not None:
        providers.append(Gdk.ContentProvider.new_for_value(text_fallback))
    if len(providers) == 1:
        return providers[0]
    return Gdk.ContentProvider.new_union(providers)
```

### Primary-source & empirical details

- **Provider precedence**: `Gdk.ContentProvider.new_union(providers)` queries child providers in order and uses the first provider matching the requested format ([GDK 4 `Gdk.ContentProvider.new_union`](https://docs.gtk.org/gdk4/ctor.ContentProvider.new_union.html)). Putting the custom MIME provider first ensures `gtkdm-editor` prefers the structured payload while external apps fall back to plain text.
- **Why `new_for_value(str)` beats `new_for_bytes('text/plain;charset=utf-8', ...)` for the text fallback**:
  - Empirically verified under GTK 4.24.2:
    - `new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(b'...'))` advertises **only** `text/plain;charset=utf-8` (`contain_mime_type('text/plain')` is `False`), though `read_text_async()` still succeeds via GTK's built-in content deserializer.
    - `new_for_value('...')` exposes `gchararray`, which GDK's content serializers automatically expand on `Gdk.Clipboard.set_content()` to `gchararray`, `text/plain;charset=utf-8`, and `text/plain` (plus legacy X11 text atoms `UTF8_STRING` / `STRING` / `TEXT`), maximizing interoperability with external editors and terminals ([GDK 4 `Gdk.ContentProvider.new_for_value`](https://docs.gtk.org/gdk4/ctor.ContentProvider.new_for_value.html)).
  - If you need strictly `text/plain;charset=utf-8` bytes with no `gchararray` serialization, `Gdk.ContentProvider.new_for_bytes('text/plain;charset=utf-8', GLib.Bytes.new(text.encode('utf-8')))` also works and is readable via both `read_async` and `read_text_async`.
- **PyGObject ownership / GC safety**:
  - Introspection confirms `new_union` takes `providers` as `transfer=everything` (`(transfer full)` array of `GdkContentProvider*`), while `new_for_bytes` and `new_for_value` return `transfer=everything` and `set_content` takes `transfer=nothing`.
  - Empirically verified under PyGObject 3.58.1: passing a Python `list[Gdk.ContentProvider]` to `Gdk.ContentProvider.new_union([p1, p2])` and triggering `gc.collect()` after `p1`/`p2` go out of scope works cleanly with no double-free or refcount corruption.
- **Storable formats**: Both `new_for_bytes` and `new_for_value` report their formats in `ref_storable_formats()`, meaning they are eligible for clipboard-manager persistence (`store_async`) where supported.
- **Clearing the clipboard**: `clipboard.set_content(None)` clears local ownership (`get_formats()` becomes empty).

---

## 2. Async Read/Write Lifecycle & Wayland vs. X11 Semantics

### Writing (`set_content`)

- Obtain the display clipboard from any realized widget (`widget.get_clipboard()`) or `Gdk.Display.get_default().get_clipboard()`. Both return the same display-wide `Gdk.Clipboard` instance ([GDK 4 `Gdk.Clipboard`](https://docs.gtk.org/gdk4/class.Clipboard.html)).
- `clipboard.set_content(provider)` is synchronous and returns `bool` (`True` on success). It claims ownership locally (`clipboard.is_local() == True`) and advertises formats lazily; actual bytes are only serialized when a consumer requests them ([GDK 4 `Gdk.Clipboard.set_content`](https://docs.gtk.org/gdk4/method.Clipboard.set_content.html)).
- **Wayland input serial constraint**: Under Wayland, `gdkclipboard-wayland` calls `wl_data_device.set_selection(source, serial)` using the latest seat input serial ([Wayland `wl_data_device`](https://wayland.freedesktop.org/docs/html/apa.html#protocol-spec-wl_data_device)). Copies triggered from real user input (`Ctrl+C`, context menu click, button press) always have a valid focus + serial; programmatic copies while unfocused may be rejected by the compositor.

### Reading (`read_async` + `read_finish`) — Critical In-Process Deadlock Pitfall

- `clipboard.read_async(mime_types, io_priority, cancellable, callback)` negotiates the first supported MIME type from `mime_types` (in preference order) and invokes `callback(clipboard, result)` ([GDK 4 `Gdk.Clipboard.read_async`](https://docs.gtk.org/gdk4/method.Clipboard.read_async.html)).
- `clipboard.read_finish(result)` returns a 2-tuple `(stream: Gio.InputStream | None, out_mime_type: str)` in PyGObject.
- **CRITICAL PITFALL (empirically reproduced)**: Never read the returned `Gio.InputStream` synchronously (`stream.read_bytes(...)`) on the GTK main thread!
  - When `clipboard.is_local() == True` (pasting within the same `gtkdm-editor` process), GDK opens an in-process pipe and writes the provider's bytes **asynchronously on the default `GLib.MainContext`**.
  - Calling synchronous `stream.read_bytes()` inside `on_read` blocks the main thread waiting for EOF on the pipe while the writer is queued on the same main loop — causing an **immediate permanent deadlock**.
- **Safe async drain pattern** (verified under GTK 4.24.2): splice asynchronously into a resizable `Gio.MemoryOutputStream`:

```python
from collections.abc import Callable
from gi.repository import Gdk, Gio, GLib

def read_clipboard_async(
    clipboard: Gdk.Clipboard,
    mime_types: list[str],
    callback: Callable[[str | None, bytes | None, GLib.Error | None], None],
    cancellable: Gio.Cancellable | None = None,
) -> None:
    def on_read_ready(cb: Gdk.Clipboard, res: Gio.AsyncResult) -> None:
        try:
            stream, mime_type = cb.read_finish(res)
        except GLib.Error as err:
            callback(None, None, err)
            return
        if stream is None:
            callback(None, None, None)
            return

        out = Gio.MemoryOutputStream.new_resizable()

        def on_splice_ready(out_stream: Gio.MemoryOutputStream, splice_res: Gio.AsyncResult) -> None:
            try:
                out_stream.splice_finish(splice_res)
                data = out_stream.steal_as_bytes().get_data()
            except GLib.Error as err:
                callback(None, None, err)
                return
            callback(mime_type, data, None)

        out.splice_async(
            stream,
            Gio.OutputStreamSpliceFlags.CLOSE_SOURCE | Gio.OutputStreamSpliceFlags.CLOSE_TARGET,
            GLib.PRIORITY_DEFAULT,
            cancellable,
            on_splice_ready,
        )

    clipboard.read_async(mime_types, GLib.PRIORITY_DEFAULT, cancellable, on_read_ready)
```

- **Error handling**:
  - When none of `mime_types` are available on the clipboard, `read_finish` raises `GLib.Error` with `domain == 'g-io-error-quark'` and `code == Gio.IOErrorEnum.NOT_SUPPORTED` (`15`: `"No compatible formats to transfer clipboard contents."`).
  - Pass a `Gio.Cancellable` owned by the window/session and call `cancellable.cancel()` on window close (`close-request` / `destroy`) so in-flight callbacks don't mutate a torn-down document; ignore `Gio.IOErrorEnum.CANCELLED` (`19`).
- **`read_text_async`**: Convenience wrapper around `read_value_async(GObject.TYPE_STRING)` ([GDK 4 `Gdk.Clipboard.read_text_async`](https://docs.gtk.org/gdk4/method.Clipboard.read_text_async.html)). Useful only if `gtkdm-editor` ever wants a plain-text-only read; for custom MIME + optional text fallback, a single `read_async([CUSTOM_MIME, 'text/plain;charset=utf-8', 'text/plain'], ...)` handles both in one priority-ordered negotiation.

### `Gdk.Clipboard::changed` & `get_formats()` Reliability on Wayland

| Scenario | X11 | Wayland |
| :--- | :--- | :--- |
| **Same window / same process** (`Adw.Application` with 1 or more `MainWindow`s) | Reliable. Shared `Gdk.Clipboard` (`is_local() == True`); `changed` fires immediately on `set_content()`. | Reliable. Shared `Gdk.Clipboard` (`is_local() == True`); `changed` fires immediately on `set_content()`. |
| **External copy while `gtkdm-editor` is unfocused** | Reliable (`XFixes` broadcasts selection owner changes globally). | **Unreliable while unfocused.** By Wayland protocol design, compositors only deliver `wl_data_device.selection` offers to the client holding keyboard focus ([Wayland `wl_data_device::selection`](https://wayland.freedesktop.org/docs/html/apa.html#protocol-spec-wl_data_device)). `::changed` will **not** fire and `get_formats()` stays stale until the window regains keyboard focus. |
| **Cross-process copy/paste between two `gtkdm-editor` processes** (both open) | Works; Process B receives formats via X11 selection and reads over `SelectionRequest`. | Works once Process B has keyboard focus; compositor delivers `wl_data_offer` on focus-in and transfers bytes over a UNIX pipe. |
| **Source window closes while another window in the same `Adw.Application` stays open** | Works; `Gdk.Display` and `Gdk.ContentProvider` remain alive with the process. | Works; `Gdk.Display`, `wl_data_source`, and `Gdk.ContentProvider` remain alive with the process. |
| **Source process exits completely** | `GtkApplication` automatically calls `gdk_clipboard_store_async()` on shutdown ([GDK 4 `Gdk.Clipboard.store_async`](https://docs.gtk.org/gdk4/method.Clipboard.store_async.html)). Persists **only** if an X11 `CLIPBOARD_MANAGER` (`SAVE_TARGETS`) is running; otherwise fails with `G_IO_ERROR_NOT_SUPPORTED` and clipboard clears. | `wl_data_source` dies when the client disconnects. Persistence requires a compositor-side or data-control (`ext-data-control-v1` / `wlr-data-control-v1`) clipboard manager that eagerly harvested the offer before exit; many managers only snapshot standard MIME types (`text/plain`, `image/png`) and drop custom `application/vnd.*` types. GNOME/Mutter without an extension drops clipboard contents on app exit. |

### Design implications for `gtkdm-editor`

1. **Do not gate `Paste` execution solely on a cached `get_formats()` check** (stale-format trap on Wayland focus transitions). If `Paste` action sensitivity is driven by `get_formats().contain_mime_type(CUSTOM_MIME)`, refresh it on **both** `clipboard::changed` **and** `window::notify::is-active`, and still treat `Gio.IOErrorEnum.NOT_SUPPORTED` in `read_finish()` as a clean no-op.
2. **Do not manually call `store_async()`** — `Adw.Application` (`Gtk.Application`) already invokes it during clean shutdown; custom MIME persistence across *closed* processes is best-effort by platform design and cannot be guaranteed on Wayland.

---

## 3. Clean Seam for Headless Unit Testability

### Existing repo test architecture

- **Tier 1 (`tests/unit/`)**: Pure-Python `unittest` suite run directly via `uv run python -m unittest` with no display server (`DISPLAY`/`WAYLAND_DISPLAY` may be absent).
- **Tier 2 (`tests/gtk/`)**: `GtkTestCase` in `tests/gtk/harness.py` skips cleanly when no display is present and runs under `xvfb-run` (`GLib.MainContext.default().iteration(False)` via `pump_events()`).
- **Existing precedent**: `src/gtkdm/gtk_binding.py` already decouples clipboard writes via an injectable `copy_text` callback so unit tests never touch `Gdk.Clipboard`.

### Recommended 3-layer architecture

1. **Pure-Python Codec (`gtkdm.editor.clipboard` or `gtkdm.editor.model.clipboard`)** — zero GTK/GI imports:
   - Pure functions `serialize_selection(items) -> tuple[bytes, str]` and `deserialize_selection(data: bytes) -> ...` (raising a typed domain error on corrupt/unknown-version payloads).
   - 100% unit-testable in `tests/unit/` with no display server or main loop.

2. **Thin `ClipboardPort` Protocol + `InMemoryClipboard` Fake**:
   ```python
   from collections.abc import Callable, Sequence
   from typing import Protocol

   ReadCallback = Callable[[str | None, bytes | None], None]

   class ClipboardPort(Protocol):
       def write(self, mime_type: str, payload: bytes, text_fallback: str | None = None) -> bool: ...
       def read_async(self, mime_types: Sequence[str], callback: ReadCallback) -> None: ...
       def has_mime_type(self, mime_type: str) -> bool: ...
       def connect_changed(self, callback: Callable[[], None]) -> object: ...
   ```
   - `InMemoryClipboard` stores `{mime_type: bytes}` (plus optional `text/plain;charset=utf-8`), fires `changed` listeners synchronously on `write()`, and invokes `callback(matched_mime, data)` (or `(None, None)`) immediately in `read_async()` without a `GLib.MainLoop`.
   - Editor copy/cut/paste/duplicate controllers accept an optional `clipboard: ClipboardPort | None = None`, defaulting to `GdkClipboardAdapter(window.get_clipboard())` when a live display exists.
   - All paste flows (offset placement, ID deduplication, undo/redo command integration, empty/malformed/foreign-MIME clipboard handling, multi-window paste) run headlessly and deterministically in `tests/unit/` under `uv run python -m unittest` with zero risk of hanging on a display server or clipboard daemon.

3. **Thin `GdkClipboardAdapter` (GTK 4 boundary)** — verified in Tier 2 (`tests/gtk/`):
   - Wraps `Gdk.Clipboard`: builds the `Gdk.ContentProvider.new_union(...)`, calls `set_content()`, implements `read_async()` via `Gdk.Clipboard.read_async()` + `Gio.MemoryOutputStream.splice_async()`, tracks a `Gio.Cancellable` cancelled on teardown, and translates `Gio.IOErrorEnum.NOT_SUPPORTED` / `CANCELLED` into `callback(None, None)`.
   - Tested by 2–3 focused Tier 2 `GtkTestCase` round-trip tests under `xvfb-run` (write custom MIME + text fallback → async read custom MIME → `read_text_async` fallback → missing MIME returns `(None, None)` cleanly). Use a bounded `GLib.MainContext` pump loop with a timeout guard (never an unbounded `GLib.MainLoop().run()`) so tests cannot hang even if a display server misbehaves.
   - Note: `Gdk.ContentProvider.new_for_bytes()` / `new_for_value()` / `new_union()` themselves also work headlessly without a display (`DISPLAY`/`WAYLAND_DISPLAY` unset), so provider-format assertions do not even strictly require `xvfb-run`.

---

## Sources

- [GDK 4 `Gdk.Clipboard` API Reference](https://docs.gtk.org/gdk4/class.Clipboard.html)
- [GDK 4 `Gdk.Clipboard.set_content`](https://docs.gtk.org/gdk4/method.Clipboard.set_content.html)
- [GDK 4 `Gdk.Clipboard.read_async`](https://docs.gtk.org/gdk4/method.Clipboard.read_async.html)
- [GDK 4 `Gdk.Clipboard.read_text_async`](https://docs.gtk.org/gdk4/method.Clipboard.read_text_async.html)
- [GDK 4 `Gdk.Clipboard.store_async`](https://docs.gtk.org/gdk4/method.Clipboard.store_async.html)
- [GDK 4 `Gdk.Clipboard::changed`](https://docs.gtk.org/gdk4/signal.Clipboard.changed.html)
- [GDK 4 `Gdk.ContentProvider.new_for_bytes`](https://docs.gtk.org/gdk4/ctor.ContentProvider.new_for_bytes.html)
- [GDK 4 `Gdk.ContentProvider.new_for_value`](https://docs.gtk.org/gdk4/ctor.ContentProvider.new_for_value.html)
- [GDK 4 `Gdk.ContentProvider.new_union`](https://docs.gtk.org/gdk4/ctor.ContentProvider.new_union.html)
- [Wayland Core Protocol Specification — `wl_data_device` / `wl_data_source`](https://wayland.freedesktop.org/docs/html/apa.html#protocol-spec-wl_data_device)
- Local empirical verification: GTK `4.24.2`, PyGObject `3.58.1`, `tests/gtk/harness.py`, `src/gtkdm/gtk_binding.py`.
