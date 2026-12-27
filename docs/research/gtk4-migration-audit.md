# GTK 4 Migration Audit

Research audit for [#19](https://github.com/michel4j/gtkdm/issues/19) (part of Wayfinder map [#18](https://github.com/michel4j/gtkdm/issues/18)).
Catalogs GTK 3-specific Python APIs, CSS rules, and `.ui` XML constructs across `src/gtkdm/`, `tests/gtk/`, and `examples/`.

---

## 1. Python API Inventory (`src/gtkdm/` & `tests/gtk/`)

### Module-by-Module Summary

| File | GTK 3 Hotspots | GTK 4 Replacement |
| :--- | :--- | :--- |
| `src/gtkdm/__init__.py` | `gi.require_version('Gtk'/'Gdk', '3.0')` (L23–24); `Gdk.Screen.get_default()` + `Gtk.StyleContext.add_provider_for_screen` (L45, L52) | `Gtk`/`Gdk` `4.0`; `Gdk.Display.get_default()` + `Gtk.StyleContext.add_provider_for_display` |
| `src/gtkdm/utils.py` | Unused `gi.require_version('Gtk', '3.0')` (L14) — only imports `GObject`, `GLib` | Remove `gi.require_version('Gtk', ...)` entirely |
| `src/gtkdm/gtk_binding.py` | `Gtk`/`Gdk` `3.0` (L14–15); `get_style_context().add_class/remove_class` (L53, L127); `add_events` + `button-press-event` (L86, L93); `widget.get_clipboard(Gdk.SELECTION_PRIMARY)` (L69); `connect('destroy', ...)` (L151) | `add_css_class` / `remove_css_class`; `Gtk.GestureClick` (button 2 = `Gdk.BUTTON_MIDDLE`); `widget.get_primary_clipboard().set(text)`; `unmap` / `destroy` teardown |
| `src/gtkdm/scripts.py` | `Gtk` `3.0` (L32, L216); `Gtk.main()` (L48, L227); Glade env-var launcher | `Gtk.Application` / `Adw.Application`; Phase 5 replaces Glade launcher with `gtkdm-editor` |
| `src/gtkdm/widgets.py` | `Gtk` `3.0` (L28); `Gtk3Agg` / `FigureCanvasGTK3Agg` (L32, L34); 12 `Gtk.EventBox` subclasses; 10 `Gtk.Bin` subclasses; `Gtk.Alignment` (L605); `BlankWidget` (`do_realize` + `Gdk.Window` + 8 `do_draw`, L443+); `Gdk.cairo_set_source_pixbuf` (2); `Gtk.ComboBoxText` (L1792); 6 `Gtk.ModelButton`; `Gtk.ShadowType` (L2725); `Gtk.IconSize` (4); 41 `get_style_context()`; 10 `show_all()`; 46 `add()`/`pack_start()`/`remove()`; `Gtk.main_quit()` (L310) | `GTK4Agg` / `FigureCanvasGTK4Agg`; `Gtk.Box` / `Gtk.Widget` + `Gtk.BinLayout`; `Gtk.DrawingArea` (`set_draw_func`) or `do_snapshot` + `append_cairo`; `Gtk.DropDown` (`Gtk.StringList`); `Gtk.Button` / `Gtk.PopoverMenu`; `add_css_class`; drop `show_all()`; `append()`/`set_child()`/`remove()`; `Gtk.Application` |
| `src/gtkdm/charting.py` | `Gtk` `3.0` (L15); `FigureCanvasGTK3Agg` + `NavigationToolbar2GTK3` (L19–20); `LegendItem(Gtk.EventBox)` (L287); `Gtk.ToolButton` (L236); `Gtk.ModelButton` (2); `Gtk.STOCK_*` (4); `Gtk.IconSize` (4); `Gtk.FileChooserDialog` (10); `Gtk.Clipboard` (L400); `Gdk.Window` + `Gdk.cairo_set_source_window` (L626, L630); `Gtk.main()` (L1000); 19 `add()`/`pack_start()` | `FigureCanvasGTK4Agg` + `NavigationToolbar2GTK4`; `Gtk.Box` + `Gtk.GestureClick`; `Gtk.Button`; `Adw.ApplicationWindow` / `Gtk.Application`; async `Gtk.FileDialog`; `get_clipboard()`; `Gtk.WidgetPaintable` / snapshot for cursor/copy |
| `src/gtkdm/gui.py` | 44 `Gtk.TreeView`/`TreeStore`/`CellRenderer*` refs; `Gtk.ComboBox` (2); `Gtk.ColorChooserDialog` (L365); `Gtk.IconSize` (L281) | Shared GTK 4 `Gtk.ColumnView` + `Gio.ListStore` `Table` (adapted from `gtk-wright/widgets/table.py`); `Gtk.DropDown`; async `Gtk.ColorDialog` |
| `tests/gtk/harness.py` | `Gtk`/`Gdk` `3.0`; `Gtk.OffscreenWindow` (L71); `Gtk.init_check([])` + `Gdk.Screen`; `Gtk.events_pending()` / `Gtk.main_iteration_do(False)`; `show_all()`; `Gdk.Event.new(BUTTON_PRESS)` | `Gtk.Window` under `xvfb-run`; `Gtk.init_check()` + `Gdk.Display.get_default()`; `GLib.MainContext.default().iteration(False)`; controller/signal helpers |
| `tests/gtk/test_*.py` | `Gtk.EventBox` (5 in `test_gtk_bridge.py`); `get_style_context()` (6); `button-press-event` emission (6); `Gdk.SELECTION_PRIMARY` (2) | `Gtk.Box` / `Gtk.Label`; `has_css_class()`; `Gtk.GestureClick` / helper invocation; `get_primary_clipboard()` |

### Pure-Python Modules Requiring Zero GTK 4 Changes
- `src/gtkdm/channels.py`
- `src/gtkdm/binding.py`
- `src/gtkdm/colors.py`
- `src/gtkdm/version.py`
- `tests/unit/`

---

## 2. CSS Audit (`src/gtkdm/glade/style.scss` & `style.css`)

| Selector / Rule | Location | Issue in GTK 4 | Action |
| :--- | :--- | :--- | :--- |
| `glade-design-layout` | `style.scss` L20, L25, L30 | Glade-specific CSS node | Replace with `.design-root` (matching `gtk-wright`) |
| `entry.combo`, `button.combo` | `style.scss` L56–67, L80–88, L93–98 | `Gtk.ComboBox` replaced by `Gtk.DropDown` | Add `dropdown > button` / `dropdown` selectors |
| `.bg-#{$name}-#{$i} > .button` | `style.scss` L290 | Legacy GTK 3.18 `.button` class selector | Change to `> button` element selector |
| `$btn-size/2` | `style.scss` L96–97 | Deprecated Sass division syntax | Replace with `math.div($btn-size, 2)` or `7px` |
| `.gtkdm-warning`, `.gtkdm-critical`, `.gtkdm-inactive > *` | `style.scss` L190–198 | Compatible in GTK 4 | Verify contrast/rendering after `Gtk.EventBox` → `Gtk.Box` migration |
| `text-monitor`, `text-panel`, `on-off` | `style.scss` L32, L178, L246 | Custom CSS element names set via `set_css_name()` | Preserve `set_css_name()` calls on GTK 4 widget classes |
| `list.chart-legend > row + row` | `style.scss` L333–341 | Compatible with `GtkListBox` in GTK 4 | Verify visually in Phase 3 |

---

## 3. `.ui` XML Audit (`examples/*.ui` & `chart-config.ui`)

Audited all **10 `.ui` files** (9 in `examples/`, 1 in `src/gtkdm/glade/chart-config.ui`) and dry-ran `gtk4-builder-tool simplify --3to4`.

### Key Finding on `gtk4-builder-tool`
1. `gtk4-builder-tool` is **not installed on the host by default** (only available inside Flatpak).
2. Because `gtk4-builder-tool` has no knowledge of GtkDM custom GTypes, it emits hundreds of `Property <GtkDMWidget>::... not found` warnings and **cannot recognize that `Layout` subclasses `GtkFixed`** — leaving `Layout`'s `<packing><property name="x">…</property><property name="y">…</property></packing>` unconverted.
3. **Recommendation for Phase 4 (`gtkdm-migrate`)**: Implement a **self-contained, deterministic pure-Python XML migrator** in `gtkdm-migrate` (no hard runtime dependency on `gtk4-builder-tool`).

### Exact XML Constructs Across All 10 `.ui` Files

- **`<requires>`**: `gtk+` `3.20`/`3.22`/`3.24` (10) + `gtkdmplugin` `0.0` (8) → rewrite to `<requires lib="gtk" version="4.0"/>` (drop `gtkdmplugin` or bump to `gtkdm` `4.0`).
- **GTK classes used (18)**: `GtkAdjustment` (3), `GtkBox` (32), `GtkButton` (3), `GtkCheckButton` (3), `GtkEntry` (4), `GtkFrame` (11), `GtkGrid` (18), `GtkHeaderBar` (1), `GtkImage` (1), `GtkLabel` (15), `GtkNotebook` (1), `GtkScrolledWindow` (1), `GtkSeparator` (12), `GtkSpinButton` (3), `GtkTreeSelection` (1, `chart-config.ui` only), `GtkTreeView` (1, `chart-config.ui` only), `GtkViewport` (1), `GtkWindow` (9).
- **GtkDM classes used (30 of 35)**: all standard Monitors, Controls, and Layout widgets.
- **`<packing>` transforms required**:
  - `GtkBox` (`expand`: 95, `fill`: 95, `position`: 95, `padding`: 1, `pack-type`: 1) → remove `<packing>`; map `expand=True` to `hexpand`/`vexpand` (based on parent `orientation`), `fill=False` to `halign`/`valign=center`, `padding` to `margin-*`.
  - `GtkGrid` (`left_attach`/`left-attach`: 278, `top_attach`/`top-attach`: 278, `width`: 9) → move into child `<object>`'s `<layout>` as `column`, `row`, `column-span` (and `row-span` for `height`).
  - `Layout` / `GtkFixed` (`x`: 34, `y`: 34) → move into child `<object>`'s `<layout>` as `<property name="transform">translate(x, y)</property>` (or `Gtk.Fixed` child positioning handled by `Layout`).
  - `GtkNotebook` (`tab-fill`: 5, `position`: 8, `<child type="tab">`: 5) → convert page + tab pairs to `GtkNotebookPage`.
  - `GtkHeaderBar` (`pack-type`: 1, `position`: 1) → `<child type="end">` / `<child type="start">`.
- **Removed/changed GTK 3 properties**:
  - `border-width` / `border_width` (22 on `GtkBox`/`GtkGrid`) → `margin-top`, `margin-bottom`, `margin-start`, `margin-end`.
  - `visible` (`True` on 450+ widgets) → strip when `True` (GTK 4 default is `True`), keep when `False`.
  - `window-position` (1 in `chart-config.ui`), `always-show-image` (1 in `chart-config.ui`) → remove.
  - `{macro}` placeholders in `<property>` elements → preserve verbatim.
