---
status: accepted
---

# Editor Clipboard Canonical XML Envelope, Async Port Seam, and Reference Boundaries

`gtkdm-editor` exchanges copied and cut widget subtrees via the system clipboard using `Gdk.ContentProvider.new_union` offering `application/x-gtkdm-widget+xml` (first) and a `new_for_value(str)` plain-text fallback, carrying a canonical GTK 4 `<interface>` XML envelope (extending ADR-0007). GTK 4 clipboard I/O is isolated behind a pure-Python `ClipboardPort` protocol (`GdkClipboardAdapter` in production, synchronous `InMemoryClipboard` in Tier 1 tests). Clipboard reads always drain `Gdk.Clipboard.read_async()` streams asynchronously via `Gio.MemoryOutputStream.splice_async()`, `Paste` sensitivity refreshes on both `Gdk.Clipboard::changed` and `window::notify::is-active`, external clipboard text never spawns `blueprint-compiler`, and copying a widget never auto-bundles referenced top-level sibling objects.

## Considered Options

- **In-process Python clipboard**: Simpler, but cannot copy/paste across separate `gtkdm-editor` windows/processes or paste `.ui` snippets from external editors.
- **Custom JSON/model serialization or Blueprint (`.blp`) compilation on paste**: Diverges from ADR-0007 canonical `.ui` XML or invokes an external `blueprint-compiler` subprocess on untrusted clipboard text.
- **Synchronous `Gio.InputStream.read_bytes()` inside `read_async()`**: Deadlocks the GTK main loop whenever `clipboard.is_local() == True` because GDK writes the local pipe on the same `GLib.MainContext`.
- **Auto-bundling referenced top-level siblings (`DisplayMenu`, `GtkAdjustment`)**: Silently duplicates shared top-level objects on paste instead of keeping sibling ownership explicit.

## Consequences

- `new_for_value(str)` lets GDK expand plain text to `gchararray`, `text/plain;charset=utf-8`, `text/plain`, and legacy X11 text atoms; `store_async()` is left to `Adw.Application` shutdown.
- Refreshing `Paste` sensitivity on `notify::is-active` works around Wayland compositors withholding `wl_data_device.selection` offers while unfocused; `NOT_SUPPORTED` and `CANCELLED` remain silent no-ops.
- Cross-window paste (with `clear_dangling_external=True`) clears dangling external `GParamObject` references (from the shared pure-Python ID-reference catalog) and prunes dangling external IDs from both `GtkSizeGroup` `size_group_widgets` and `MULTI_ID_REF_PROPERTIES` such as `HideSwitch.widgets` (popping the property and its `property_attrs` if emptied), and `ProjectionError` rolls back both `Document` (including transient grid/slot bounds) and `CommandStack` untouched.
- All clipboard codec, ID/ref remapping, target resolution, and placement logic remains headless-testable in pure Python under `uv run python -m unittest`.
