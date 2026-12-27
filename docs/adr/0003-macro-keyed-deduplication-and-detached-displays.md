# Macro-Keyed Display Deduplication and `SIGUSR1` Detached Displays

`DisplayManager` identifies each open Display instance by hashing its filename and sorted Macro specification, presenting an existing window instead of opening duplicates unless `multiple` is enabled. When a Related Display is launched with `detach=True`, it is spawned as an independent `gtkdm` subprocess managed by a background monitor thread, and subsequent requests to open the same `(filename, macros)` key send `SIGUSR1` to that subprocess to raise its window.

## Consequences

- Detached Displays isolate heavy or failing screens from the parent GTK main loop and Channel Access context, at the cost of separate processes and OS signal coordination (`SIGUSR1`).

## Addendum (Display Loader Consolidation)

- Deduplication keys hash the normalized absolute Display path (`os.path.abspath`) plus sorted Macro specification rather than basename alone, avoiding collisions between identically named Displays in different directories.
- The `SIGUSR1` handler marshals `present()` onto the GLib main loop (`GLib.idle_add`) rather than calling GTK window methods directly from POSIX signal context.
