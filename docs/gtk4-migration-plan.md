# GTK 4 + `gtk-wright` Migration Plan

Architectural decisions governing this plan:
- [ADR-0005](adr/0005-gtk4-runtime-and-libadwaita-boundary.md) — GTK 4 runtime with Libadwaita scoped to editor & Strip Chart
- [ADR-0006](adr/0006-in-process-gtkwright-display-designer.md) — In-process `gtk-wright` Display Designer over Cambalache
- [ADR-0007](adr/0007-gtk4-ui-xml-and-migration-tool.md) — Standard GTK 4 `.ui` XML canonical format + `gtkdm-migrate` 3→4 bridge

## Guiding Principles

1. **Preserve pure-Python seams**: `channels.py`, `binding.py`, `colors.py`, `utils.py`, and `tests/unit/` stay GTK-agnostic and green throughout every milestone.
2. **Vertical slices over big-bang**: Get a minimal GTK 4 Display launching and tested early (Phase 1), then port widget groups incrementally with Tier 2 GTK 4 tests.
3. **Bounded editor scope**: Evolve `gtk-wright` into a focused **GtkDM Display Designer** (35 GtkDM widgets + core GTK 4 containers), not a general-purpose GTK 4 RAD tool.
4. **Backward-compatible Display assets**: Existing beamline `.ui` files migrate via `gtkdm-migrate`; `.sym`, `.plot`, `.plt`, and `.stp` formats remain unchanged.

---

## Phase 0 — Foundation & Packaging

**Goal**: Prepare project metadata, dependencies, CSS, and test harness for GTK 4.

- Bump `requires-python = ">=3.11,<4.0"` and update PyGObject / stubs dependencies in `pyproject.toml`.
- Update `gtkdm/__init__.py` (`load_css`) from `Gdk.Screen` / `add_provider_for_screen` to `Gdk.Display.get_default()` / `Gtk.StyleContext.add_provider_for_display`.
- Audit and update `style.scss` / `style.css` for GTK 4 CSS changes (removed selectors/properties, `gtkdm-warning` / `gtkdm-critical` / `gtkdm-inactive` classes).
- Port `tests/gtk/harness.py` to GTK 4:
  - Replace `Gtk.OffscreenWindow` with realized `Gtk.Window` (headless under `xvfb-run` or `GDK_BACKEND=x11`/headless Wayland) and `GLib.MainContext.default().iteration(False)` for `pump_events()`.
  - Replace `Gdk.Event.new` synthesis with controller/signal helpers.

**Exit criteria**: `tests/unit/` passes; GTK 4 `GtkTestCase` mounts and pumps a bare `Gtk.Label` under `xvfb-run`.

---

## Phase 1 — Core Runtime & Bridge

**Goal**: Launch a minimal GTK 4 Display end-to-end (`gtkdm examples/minimal.ui`).

- Port `gtk_binding.py`:
  - `get_style_context().add_class/remove_class` → `widget.add_css_class` / `remove_css_class`.
  - `button-press-event` / `add_events` → `Gtk.GestureClick` (middle button = `Gdk.BUTTON_MIDDLE`).
  - `Gtk.Clipboard` → `widget.get_primary_clipboard().set(text)`.
  - `destroy` signal → `unmap` / `destroy` lifecycle hook (`Gtk.Widget` teardown).
- Port `DisplayWindow`, `DisplayManager`, `Layout` (`Gtk.Fixed`), and `DisplayFrame` (replacing `Gtk.EventBox` with `Gtk.Box` / `Gtk.Widget` + `Gtk.BinLayout`).
- Port `scripts.py` (`main`): replace `Gtk.main()` / `Gtk.main_quit()` with `Gtk.Application` (keeping `SIGUSR1` window-present handler for Detached Displays per ADR-0003).
- Port `tests/gtk/test_gtk_bridge.py` and `tests/gtk/test_asset_search.py`.

**Exit criteria**: `gtkdm` opens a GTK 4 Display window with macros, alarm CSS classes, middle-click PV copy, and Detached Display `SIGUSR1` raise; bridge tests pass.

---

## Phase 2 — Custom Widgets (Monitors, Controls, Navigation)

**Goal**: Port all 35 GtkDM widgets in `widgets.py` with full Tier 2 test coverage.

### 2a. Base Drawing & Static Layout Widgets
- Replace `BlankWidget` (`do_realize` + `Gdk.Window` + `do_draw`) with `Gtk.DrawingArea` (`set_draw_func` delegating to existing `do_draw(cr)`).
- Port `TextLabel`, `DateLabel`, `Diagram`, `HideSwitch`.

### 2b. Monitor Widgets
- Text/log monitors: `TextMonitor`, `ArrayMonitor`, `TextPanel`, `MessageLog` (replacing `Gtk.EventBox` with `Gtk.Box` + `Gtk.GestureClick`).
- Cairo-drawn monitors: `LineMonitor`, `Byte`, `Indicator`, `Gauge`, `Symbol`, `Vessel`, `Shape`.
- Embedded `Plot`: switch Matplotlib backend to `FigureCanvasGTK4Agg`.
- Port `tests/gtk/test_monitors.py` and `tests/gtk/test_plot_and_cleanup.py`.

### 2c. Control & Navigation Widgets
- Entry/value controls: `TextControl`, `TextEntryMonitor`, `ScaleControl`, `TweakControl`, `CheckControl`.
- Buttons/switches: `CommandButton`, `MessageButton`, `OnOffButton`, `OnOffSwitch`, `ShellButton`, `ChoiceButton`.
- Menus/dropdowns:
  - `ChoiceMenu`: `Gtk.ComboBoxText` → `Gtk.DropDown` (`Gtk.StringList`).
  - `DisplayButton`, `MenuButton`, `DisplayMenu`, `DisplayMenuItem`, `ShellMenuItem`: keep `DisplayMenu(Gtk.Popover)` + `MenuButton.menu` (zero `.ui` schema break), replacing internal `Gtk.ModelButton` with flat `Gtk.Button` (+ `popdown()` on click).
- Port `tests/gtk/test_controls.py`.

**Exit criteria**: All 35 widgets instantiate, render, bind PVs, and pass `tests/gtk/`.

---

## Phase 3 — Standalone Strip Chart & Shared GTK4 Table

**Goal**: Port `gtkdm-charting` (`charting.py`) and replace `gui.py`'s `Gtk.TreeView` wrapper.

- Extract/adapt `gtk-wright`'s `ColumnView`-based `Table` (`widgets/table.py`) into a shared GTK 4 `gtkdm.gui` module (replacing `Gtk.TreeView` / `Gtk.TreeStore` / `CellRenderer*`).
- Port `charting.py`:
  - `FigureCanvasGTK4Agg` + `NavigationToolbar2GTK4`.
  - `ChartWindow` / `ChartConfig` on `Adw.ApplicationWindow` / `Gtk.Application`.
  - `LegendItem`: `Gtk.EventBox` → `Gtk.Box` + `Gtk.GestureClick`.
  - `Gtk.FileChooserDialog` / `Gtk.ColorChooserDialog` → async `Gtk.FileDialog` / `Gtk.ColorDialog`.
  - Convert `chart-config.ui` to GTK 4 (or Blueprint → `.ui`).

**Exit criteria**: `gtkdm-charting examples/strip.stp` runs, plots live/fake PVs, supports cursor inspection, waterfall stacking, and HDF5/CSV/Excel export.

---

## Phase 4 — `.ui` Migration Tooling & Examples

**Goal**: Provide a reliable automated upgrade path for existing GTK 3 beamline Displays.

- Extend `gtkdm-migrate` (`scripts.py` + `migrations.py`) with a self-contained pure-Python XML migrator (no runtime `gtk4-builder-tool` dependency):
    - `<packing>` → `<layout>` (including `GtkFixed`/`Layout` `x`/`y` properties).
    - Drop removed GTK 3 properties (`can-focus` defaults, `visible=True` noise, `shadow-type`, `expand`/`fill` packing → `hexpand`/`vexpand`).
    - Update `DisplayMenu` / `MenuButton` / `ChoiceMenu` structure where needed.
    - Preserve `{macro}` placeholders untouched.
- Migrate all bundled `examples/*.ui` Displays and verify each opens cleanly in `gtkdm`.
- Add unit tests covering GTK 3 → GTK 4 `.ui` migration rules.

**Exit criteria**: All `examples/*.ui` files migrate cleanly via `gtkdm-migrate` and render without warnings in GTK 4 `gtkdm`.

---

## Phase 5 — Evolve `gtk-wright` into `gtkdm-editor`

**Goal**: Replace legacy Glade (`src/gtkdm/glade/gtkdmplugin.py`) with an in-process GTK 4 Display Designer.

### 5a. Integration & Palette
- Absorb `gtk-wright` into `src/gtkdm/editor/` (sharing GTK 4 `ColumnView` `Table` via `gtkdm.gui`).
- Register GtkDM's 35 widgets (grouped as Display/Layout, Monitor, Control) alongside a curated set of core GTK 4 containers (`Box`, `Grid`, `Fixed`, `Frame`, `Notebook`, `Paned`, `ScrolledWindow`, `Overlay`, `Label`, `Button`).
- Load `gtkdm.load_css()` with `NoOpChannel` active so every widget renders live with alarm/theme styling and zero EPICS traffic.

### 5b. Core Authoring Workflow
- **Placement & Manipulation**: Add/delete/reparent widgets from palette into containers (`Box`, `Grid`, `Layout`/`Fixed`, `DisplayMenu`, `Notebook`), drag/resize inside `Layout` (`Gtk.Fixed`) with snap-to-grid/alignment guides.
- **Undo/Redo**: Command stack over `Document`/`Item` mutations (property edits, add/remove, move/reparent, style classes).
- **Save & Round-Trip**: Clean GTK 4 `.ui` XML export (`Item.to_xml(output=True)`) preserving `id`, `<layout>`, `<style>`, and `{macro}` values; optional `.blp` import/export via `blueprint-compiler`.

### 5c. EPICS-Specific Property Editors
- Custom property inspectors for:
  - PV / `channel` fields & `macros` strings (with live macro-preview toggle).
  - Color / Color Sequence pickers (`Gdk.RGBA` and discrete color strings).
  - Asset pickers for `DisplayFrame.display`, `DisplayButton.file`, `Symbol.symbol`, `Diagram.filename`, `Plot.spec` (searching `GTKDM_DISPLAY_PATH`).
  - Object/widget pickers for `HideSwitch.widgets`, `MenuButton.menu`, `DisplayButton.frame`.
- Wire `gtkdm-editor [display.ui]` CLI entrypoint to launch the GTK 4 designer directly (dropping Glade env-var hacks).

**Exit criteria**: Operator can create, edit, save, and launch `examples/sim-beamline.ui` entirely within `gtkdm-editor` + `gtkdm`, with zero Glade dependency.

---

## Resolved Decisions (#20)

1. **Repo layout**: Absorb `gtk-wright` into `src/gtkdm/editor/` (single repo, shared `ColumnView` `Table`).
2. **`BlankWidget` base**: `Gtk.DrawingArea` (`set_draw_func` delegating to `do_draw(cr)`).
3. **Menus & dropdowns**: Keep `DisplayMenu(Gtk.Popover)` + `MenuButton.menu`, flat `Gtk.Button` in `DisplayMenuItem`/`ShellMenuItem`, `Gtk.DropDown` for `ChoiceMenu`.
4. **`gtkdm-migrate`**: Self-contained pure-Python XML migrator (no `gtk4-builder-tool` runtime dependency).
5. **Legacy Glade**: Remove `catalog.xml`, `gtkdmplugin.py`, and Glade launcher on `gtk4-port` (GTK 3 frozen on `master`); move runtime assets to `src/gtkdm/resources/`.
