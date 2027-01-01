---
status: accepted
---

# In-Process `gtk-wright` Display Designer Over Cambalache

GtkDM will absorb and evolve `gtk-wright` into `src/gtkdm/editor/` as an in-process, GTK 4 Display Designer (`gtkdm-editor`), replacing Glade (ADR-0001) instead of targeting Cambalache or a code-only Blueprint workflow. Running in-process in Python lets all 35 custom GtkDM widgets render live on the design canvas via the existing `NoOpChannel` default without `.gir` typelibs or C shims.

## Considered Options

- **Cambalache 1.2**: Evaluated on `spike/cambalache-gtk3-catalog`. Catalog metadata and `.ui` round-trip work, but Merengue's out-of-process `load_namespace()` requires GObject Introspection (`gi.repository.*` `.typelib`), and `workspace_type` proxy widgets still emit custom properties that abort `Gtk.Builder`. Pure-Python widget libraries cannot preview live.
- **Blueprint (`.blp`) + live reload only**: Clean diffs and zero visual-editor maintenance, but poor UX for beamline scientists authoring free-positioned `Layout` mimics and Diagrams.
- **Web-based canvas editor**: Cannot render native GTK 4 widgets without reimplementing all 35 widgets in HTML/CSS.

## Consequences

- GtkDM owns editor maintenance (undo/redo, widget placement, `Layout`/`Grid` editing), so editor scope is explicitly bounded to GtkDM's 35 widgets plus core GTK 4 layout containers (`Box`, `Grid`, `Fixed`, `Frame`, `Notebook`, `Paned`, `ScrolledWindow`, `Overlay`, `Label`, `Button`). The `Core GTK 4` palette also includes non-widget top-level sibling objects (`GtkSizeGroup`, `GtkAdjustment`, `GtkTextBuffer`).
- Enables domain-specific property editors (PV names, Macros, Color Sequences, `.sym`/`.plot` asset pickers, `HideSwitch`/`MenuButton` target pickers) that generic RAD tools cannot provide.
- Editor (`src/gtkdm/editor/widgets/table.py`) and Strip Chart (`src/gtkdm/gui.py` / `ChartConfigTable`) intentionally keep separate focused `Gtk.ColumnView` table implementations rather than sharing a generic table abstraction.
