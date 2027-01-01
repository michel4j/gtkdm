# GTK 4 `ColumnView` + `TreeListModel` Drag-and-Drop Mechanics

Research report for [#94](https://github.com/michel4j/gtkdm/issues/94) (part of Wayfinder map [#93](https://github.com/michel4j/gtkdm/issues/93)).
Documents GTK 4 drag-and-drop (DnD) APIs, constraints, and empirical runtime behavior for `src/gtkdm/editor/widgets/table.py` (`objects_view`).

## Environment Verified

Verified empirically under `xvfb-run -a uv run python`:

| Component | Version |
| :--- | :--- |
| GTK | `4.24.2` |
| PyGObject | `3.58.1` |
| GLib | `2.90.2` |
| libadwaita | `1.10.0` |

---

## 1. Live `Gtk.ColumnView` Hierarchy & Controller Attachment

### Observed Widget Tree (`Table` with `headers=False`, `WidgetTreeColumn`)

Mounted in a `300×300` `Gtk.Window` with `Document.new_empty(root_class='GtkWindow', child_class='GtkBox')` after frame-clock layout:

```text
ColumnView            css='columnview'   size=300×264  classes=['view']
├── GtkColumnViewRowWidget  css='header'       visible=False
└── GtkColumnListView       css='listview'     size=300×264  classes=['view']
    └── GtkColumnViewRowWidget  css='row'      size=300×34   classes=['activatable']
        └── GtkColumnViewCellWidget  css='cell'  size=288×18
            └── TreeExpander  css='treeexpander' size=100×18  (halign=START)
                ├── GtkBuiltinIcon  css='expander' (or 'indent')
                └── WidgetLabel     css='box'    size=80×18
                    ├── Label       css='label'  classes=['name-label']
                    └── Label       css='label'  classes=['type-label']
```

### Key Structural Findings

1. **`Gtk.ColumnViewRow` / `set_row_factory()` cannot host child widgets or DnD controllers.**
   In GTK 4.12+ (`Gtk.ColumnView.set_row_factory` exists in 4.24.2), `Gtk.ColumnViewRow` exposes only metadata properties (`accessible-description`, `accessible-label`, `activatable`, `focusable`, `item`, `position`, `selectable`, `selected`) and has **no `set_child()`** method.
2. **Current `WidgetTreeColumn` leaves a large dead zone for per-cell controllers.**
   `TreeExpander` is created with `halign=Gtk.Align.START` (`table.py` L154), so its allocated box is only `100×18` inside a `288×18` `cell` and a `300×34` `row`. `view.pick(150, 10, Gtk.PickFlags.DEFAULT)` returns `GtkColumnViewCellWidget` (`css='cell'`), **not** `TreeExpander`. Per-cell `DragSource`/`DropTarget` attached to `TreeExpander` would miss both trailing whitespace and vertical row padding unless `TreeExpander` is expanded to fill the cell (and vertical padding is moved off `row`).
3. **Signal-factory recycling lifecycle (`setup` / `bind` / `unbind` / `teardown`).**
   Empirically verified when collapsing/expanding a parent row and calling `Table.clear_items()`:
   - Collapsing the root row triggers `unbind` → `teardown` on child cells.
   - Re-expanding triggers `setup` → `bind`.
   - `clear_items()` (`raw_store.remove_all()`) triggers `unbind` → `teardown`.
   - Per GTK's `Gtk.SignalListItemFactory` docs, `bind` pairs strictly with `unbind`, and `setup` pairs with `teardown`. Any per-cell signal handlers, CSS drop classes, or active hover timers created in `bind` **must** be disconnected/cleared in `unbind` so recycled widgets never leak handlers or display stale drop highlights.
   - **PyGObject wrapper identity note:** Python `id(cell)` observed across `setup` → `bind` → `unbind` → `teardown` changed because PyGObject can materialize distinct Python wrappers for the same underlying C `GtkListItem*`. If per-cell tracking is ever used, store handler IDs as attributes on the created child widget (from `setup`) or disconnect via `GObject.Object.disconnect(handler_id)` — never key a cache dict by `id(cell)`.

### Recommendation: View-Level vs. Per-Cell Controllers

| Approach | Pros | Cons |
| :--- | :--- | :--- |
| **View-level `Gtk.DragSource` + `Gtk.DropTarget` on `Gtk.ColumnView`** (recommended for single-column `objects_view`) | Zero per-cell handler leaks or `bind`/`unbind` churn; covers full `row` width and padding via `Table.pick_row_at(x, y)`; single CSS-indicator slot and single auto-expand timer; trivial deterministic testing | Requires manual hit-test (`pick`) + coordinate conversion (`compute_point`) to find target row and drop zone; must avoid hijacking `expander` arrow clicks |
| **Per-cell controllers on `TreeExpander` (with `hexpand=True, halign=FILL`)** | Native per-widget `:drop(active)` pseudo-class; no manual row lookup for drops | Must strictly manage `bind`/`unbind` cleanup and `id()` pitfalls; `row` vertical padding remains outside `cell`/`TreeExpander`; still needs coordinator state for cross-row indicator cleanup and auto-expand cancellation |

---

## 2. Payload Representation & `Gdk.DragAction.MOVE`

### Empirical `Gtk.DragSource` / `Gtk.DropTarget` Defaults (GTK 4.24.2)

- **`Gtk.DragSource`** inherits `Gtk.GestureSingle` → `Gtk.Gesture` → `Gtk.EventController`.
  - Default `actions`: `Gdk.DragAction.COPY` (`1`). **Must explicitly pass `actions=Gdk.DragAction.MOVE` (`2`).**
  - Default `propagation_phase`: `Gtk.PropagationPhase.BUBBLE` (`2`).
  - Default `button`: `1` (`Gdk.BUTTON_PRIMARY`).
  - Signals:
    - `prepare(x: float, y: float) -> Gdk.ContentProvider`
    - `drag-begin(drag: Gdk.Drag) -> None`
    - `drag-end(drag: Gdk.Drag, delete_data: bool) -> None`
    - `drag-cancel(drag: Gdk.Drag, reason: Gdk.DragCancelReason) -> bool`
- **`Gtk.DropTarget`** inherits `Gtk.EventController`.
  - Default `preload`: `False`.
  - Default `propagation_phase`: `Gtk.PropagationPhase.BUBBLE` (`2`).
  - Signals:
    - `accept(drop: Gdk.Drop) -> bool`
    - `enter(x: float, y: float) -> Gdk.DragAction`
    - `motion(x: float, y: float) -> Gdk.DragAction`
    - `leave() -> None`
    - `drop(value: GValue, x: float, y: float) -> bool`

### Content Provider Options

| Representation | PyGObject API | Matches `GObject.TYPE_STRING`? | Notes |
| :--- | :--- | :--- | :--- |
| Plain string UUID | `Gdk.ContentProvider.new_for_value(GObject.Value(GObject.TYPE_STRING, uuid))` | Yes (`gchararray`) | Simple and standard; **caveat:** `Gtk.DropTarget.new(GObject.TYPE_STRING, ...)` also matches external plain-text drags from other apps unless guarded in `accept` or by checking in-process drag state |
| Custom `GObject.Object` subclass (e.g. `GtkdmDragPayload`) | `Gdk.ContentProvider.new_for_value(GObject.Value(cls.__gtype__, obj))` | **No** (verified `False`) | Strictly in-process, zero collision with external text drags; `drop` delivers the Python instance directly |
| Custom MIME bytes (`application/x-gtkdm-item-uuid`) | `Gdk.ContentProvider.new_for_bytes(mime, GLib.Bytes.new(uuid.encode()))` | **No** (verified `False`) | Works cross-process if ever needed, but requires `Gtk.DropTargetAsync` or `Gdk.Drop.read_value_async` / stream reading |

**PyGObject introspection quirks observed (3.58.1):**
- `Gdk.ContentProvider.new_typed()` is **not exposed** in PyGObject; use `Gdk.ContentProvider.new_for_value(GObject.Value(GObject.TYPE_STRING, uuid))`.
- Calling `cp.get_value()` directly in Python fails with `Gdk-CRITICAL: gdk_content_provider_get_value: assertion 'G_IS_VALUE (value)' failed` / `TypeError: Invalid type` because the GI binding declares `value` as an uninitialized out-param. (GTK's internal `Gtk.DropTarget` unpacks the `GValue` safely before emitting `drop`.)

### Self-Drop, Cycle Filtering & `drag-begin` / `drag-end`

- **`Gtk.DropTarget::accept(drop)` does not synchronously contain the payload value.** GTK docs specify that content-based rejection requires either:
  1. Setting `preload=True`, returning `True` from `accept`, watching `notify::value`, and calling `target.reject()` if invalid; **or**
  2. For same-process tree DnD, recording `self._active_drag_uuid = uuid` in `prepare` (clearing in `drag-end`), so `accept` and `motion` can synchronously check self-drop, protected-root, and descendant-cycle validity and return `Gdk.DragAction.NONE` (`0`) over disallowed targets/zones.
- **Drag icon & hotspot:** In `drag-begin`, call `source.set_icon(Gtk.WidgetPaintable.new(row_or_label_widget), hot_x, hot_y)` to render a live snapshot of the dragged row.
- **`drag-end` safety with canvas rebuild:** `MainWindow.rebuild_canvas()` clears and repopulates `document_tree` via `raw_store.remove_all()`. Never mutate the source model by deleting in `drag-end` based on `delete_data`, and never hold strong references to recycled `Gtk.ListItem` or `Gtk.TreeListRow` widgets across `drop` → `drag-end`. Execute the single undoable `ReparentWidgetCommand` in `drop`, then clear transient drag state in `drag-end`.

---

## 3. Drop Zones (`before` / `into` / `after`), CSS Indicators & Auto-Expand

### Coordinate Mapping & Zone Detection

For view-level `Gtk.DropTarget::motion(x, y)` / `drop(value, x, y)`:
1. Hit-test the row widget at `(x, y)` using `view.pick(x, y, Gtk.PickFlags.DEFAULT)` and walk up to the enclosing `GtkColumnViewRowWidget` (`css_name == 'row'`), matching `Table.pick_row_at()` (`table.py` L282–309).
2. Convert view-relative `(x, y)` into row-local coordinates via `ok, pt = view.compute_point(row_widget, Graphene.Point().init(x, y))`.
   Empirically verified: `compute_point(first_row, (150, 10))` → `ok=True, pt=(150.0, 10.0)` for `row_h=34`.
3. Classify `ratio = pt.y / row_widget.get_height()`:
   - Container accepting children: e.g. `< 0.25` → `before`, `0.25..0.75` → `into`, `> 0.75` → `after`.
   - Non-container leaf (or target where `into` is disallowed): `< 0.5` → `before`, `>= 0.5` → `after`.

### CSS Drop-Indicator Classes

- GTK automatically toggles `:drop(active)` (`Gtk.StateFlags.DROP_ACTIVE`) on the widget owning the matching `Gtk.DropTarget` — for a **view-level** `DropTarget`, that applies to the entire `columnview`, **not** the individual hovered row.
- Apply explicit CSS classes (e.g. `.drop-before`, `.drop-into`, `.drop-after`) to the target `GtkColumnViewRowWidget` (`row`), using `border-top` / `outline` / `background-color` (note: use `box-shadow: inset ...` or `outline` rather than changing border widths to avoid row height jitter during hover).
- Track `_active_drop_row: Gtk.Widget | None` and remove all three classes whenever:
  - the hovered row changes,
  - the zone becomes invalid (`Gdk.DragAction.NONE`),
  - `leave` or `drop` fires,
  - `drag-end` fires, or
  - `Table.clear_items()` runs.
- Note existing tree CSS in `src/gtkdm/editor/resources/style.css` L7–11:
  ```css
  .object-tree cell {
      padding: 0;
      min-height: 24px;
      font-size: 0.9em;
  }
  ```

### Auto-Expanding Collapsed `Gtk.TreeListRow`s on Hover

- Empirical controller inspection shows `Gtk.TreeExpander` **already attaches an internal `Gtk.DropControllerMotion`**, and `docs.gtk.org` documents that `Gtk.TreeExpander` expands collapsed rows on drag hover (implemented in `gtktreeexpander.c` with an internal expand timeout).
- **Caveat:** Because `WidgetTreeColumn` currently sets `halign=Gtk.Align.START` on `TreeExpander` (`100×18` inside `300×34` `row`), hovering in the trailing whitespace of a collapsed row will **not** trigger `TreeExpander`'s internal motion controller.
- For consistent full-row auto-expand, either make `TreeExpander` fill the cell or run a single `GLib.timeout_add(...)` timer on the view-level drop coordinator when hovering `into` a collapsed expandable `Gtk.TreeListRow`:
  - Cancel the previous source ID via `GLib.source_remove(timer_id)` whenever the hovered row or zone changes, on `leave`, `drop`, `drag-end`, `clear_items()`, and widget `unmap`/`destroy`.
  - Keep a weak/re-resolved reference (e.g. target `item.uuid`, not a stale `Gtk.TreeListRow` pointer across rebuilds) and re-check `row.is_expandable() and not row.get_expanded()` when the timer fires; return `GLib.SOURCE_REMOVE`.

---

## 4. Interaction with `Gtk.SingleSelection`, Rubberband & Secondary-Click Context Menu

### Observed Controllers on Live `Table` (`Gtk.ColumnView`, GTK 4.24.2)

| Widget / Node | Built-in Controllers |
| :--- | :--- |
| `columnview` | `DropControllerMotion(bubble)`, `EventControllerKey(bubble)` |
| `listview` | `DropControllerMotion(bubble)`, `ShortcutController(bubble)` |
| `row` (`GtkColumnViewRowWidget`) | `EventControllerMotion(bubble)`, `GestureClick(bubble, btn=1)`, `ShortcutController(bubble)` |
| `cell` (`GtkColumnViewCellWidget`) | `EventControllerMotion(bubble)`, `GestureClick(bubble, btn=1)`, `ShortcutController(bubble)` |
| `expander` (`Gtk.TreeExpander`) | `DropControllerMotion(bubble)`, `ShortcutController(bubble)` |

### Interaction Matrix

- **`Gtk.SingleSelection`:** `Table` defaults `enable-rubberband=False`, `single-click-activate=False`, `reorderable=False`. Rubberband selection only applies to multi-selection models (GTK docs), so there is **no rubberband conflict**.
- **Primary click-selection vs. `Gtk.DragSource`:** `Gtk.DragSource` defaults to `button=1` (`Gdk.BUTTON_PRIMARY`) and `propagation_phase=BUBBLE`. Because it waits for pointer motion to exceed GTK's drag threshold before beginning a drag and claiming the sequence, normal primary clicks still select rows via `row`/`cell`'s `GestureClick(btn=1, bubble)`.
  - **Expander arrow caveat:** If a view-level `DragSource` is attached in `CAPTURE` phase (or starts a drag on press over the arrow), check `view.pick(x, y, Gtk.PickFlags.DEFAULT)` in `prepare` and return `None` when the hit widget has `css_name == 'expander'`.
- **Secondary-click context menu (`MainWindow._tree_secondary_click`, `main_window.py` L125–129):**
  Uses `Gtk.GestureClick` with `button=Gdk.BUTTON_SECONDARY` (`3`) and `propagation_phase=CAPTURE`. Because `Gtk.DragSource` listens only on `button=1`, there is **zero conflict** with right-click context menus.

---

## 5. Deterministic Tier 2 Test Patterns (`tests/gtk/`) Under `xvfb-run`

### GTK 4 Event-Injection Limits

Empirically verified absent in GTK 4.24.2:
- `hasattr(Gdk.Event, 'put') == False` (removed in GTK 4).
- `hasattr(Gtk, 'test_widget_send_key') == False` (removed in GTK 4).

Therefore, end-to-end synthetic pointer drag sequences across the X11/Xvfb window manager cannot be driven purely through GTK Python APIs inside `GtkTestCase`.

### Verified Working Pattern

1. **Direct controller signal emission works under `xvfb-run`.** Empirically verified:
   - `ds.emit('prepare', x, y)` returns the `Gdk.ContentProvider` (with verified `ref_formats()`).
   - `dt.emit('motion', x, y)` returns the `Gdk.DragAction` integer (`2` for `MOVE`).
   - `dt.emit('leave')` invokes cleanup handlers cleanly.
   - `dt.emit('drop', value, x, y)` succeeds with both bare Python `str` and `GObject.Value(GObject.TYPE_STRING, uuid)` (and with custom `GObject.Object` instances).
2. **Recommended testable seam:**
   - Pure-Python zone classifier (`classify_drop_zone(local_y, height, allow_into)`) and model cycle/reparent validation tested in Tier 1 (`tests/unit/`).
   - Stateful DnD helper/controller methods invoked by `DragSource`/`DropTarget` callbacks, so Tier 2 `GtkTestCase` tests (`tests/gtk/`) can verify real `Gtk.ColumnView` layout/allocation, `compute_point`, CSS indicator class toggling/clearing, auto-expand timeout scheduling & cancellation, and `ReparentWidgetCommand` execution + canvas rebuild without flaky compositor-level pointer synthesis.

---

## Primary Sources

- [`Gtk.DragSource`](https://docs.gtk.org/gtk4/class.DragSource.html) — controller lifecycle, `prepare`/`drag-begin`/`drag-end`/`drag-cancel`, `set_icon()`, default `COPY` action, inherits `Gtk.GestureSingle`.
- [`Gtk.DropTarget`](https://docs.gtk.org/gtk4/class.DropTarget.html) — `accept`/`enter`/`motion`/`leave`/`drop`, `preload`, `notify::value`, `reject()`, `:drop(active)` state flag.
- [GTK 4 Drag and Drop overview](https://docs.gtk.org/gtk4/drag-and-drop.html) — `Gdk.ContentProvider` and `Gdk.DragAction` model.
- [`Gtk.ColumnView`](https://docs.gtk.org/gtk4/class.ColumnView.html) — internal `GtkListView` composition, CSS nodes (`columnview`, `header`, `listview`, `row`, `rubberband`), `enable-rubberband`.
- [`Gtk.ColumnViewRow`](https://docs.gtk.org/gtk4/class.ColumnViewRow.html) — row metadata-only configuration (no `set_child()`).
- [`Gtk.SignalListItemFactory`](https://docs.gtk.org/gtk4/class.SignalListItemFactory.html) — `setup`/`bind`/`unbind`/`teardown` pairing and recycling rules.
- [`Gtk.TreeExpander`](https://docs.gtk.org/gtk4/class.TreeExpander.html) & [`Gtk.TreeListRow`](https://docs.gtk.org/gtk4/class.TreeListRow.html) — expansion API and drag-hover expansion.
- [`Gtk.DropControllerMotion`](https://docs.gtk.org/gtk4/class.DropControllerMotion.html) — drag hover motion controller.
- [`Gtk.PropagationPhase`](https://docs.gtk.org/gtk4/enum.PropagationPhase.html) — `CAPTURE`, `BUBBLE`, `TARGET` event ordering.
- [`Gtk.SingleSelection`](https://docs.gtk.org/gtk4/class.SingleSelection.html) & [`Gtk.ListView`](https://docs.gtk.org/gtk4/class.ListView.html) — `single-click-activate`, `enable-rubberband`.
- [`gtk/gtkcolumnview.c`](https://gitlab.gnome.org/GNOME/gtk/-/blob/main/gtk/gtkcolumnview.c) & [`gtk/gtktreeexpander.c`](https://gitlab.gnome.org/GNOME/gtk/-/blob/main/gtk/gtktreeexpander.c) — GTK internal `GtkColumnListView` and `TreeExpander` drag-hover expansion.
