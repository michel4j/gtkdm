# GTK 4 `GtkSizeGroup` XML, Blueprint (`.blp`), and `GParamObject` Reference Constraints

Research findings for [Research GTK 4 GtkSizeGroup builder XML, Blueprint (.blp) round-trip, and GParamObject reference constraints](https://github.com/michel4j/gtkdm/issues/107) on Wayfinder map [Wayfinder: Widget Reference Picker and GtkSizeGroup Widgets Editor](https://github.com/michel4j/gtkdm/issues/106).

Verified on repo commit `4761451` against:
- **GTK**: `4.24.2` (`Gtk.get_major_version()/minor/micro`)
- **blueprint-compiler**: `0.22.2` (`/usr/bin/blueprint-compiler`)
- **Python**: CPython `3.15.3` under `xvfb-run -a uv run python`

---

## 1. `GtkSizeGroup` `<widgets><widget name="..."/></widgets>`

### 1.1 Exact `.ui` XML & `Gtk.Builder` Behavior (GTK 4.24.2)

| Case | `Gtk.Builder.add_from_string()` | `sg.get_widgets()` |
| :--- | :--- | :--- |
| `sg` before `<object class="GtkWindow">`, `<property>` before `<widgets>` | `ok=True` | `['lbl2', 'lbl1']` (reverse order — GTK prepends internally) |
| `sg` after `<object class="GtkWindow">` | `ok=True` | `['lbl2', 'lbl1']` |
| `<widgets>` before `<property>` | `ok=True` | `['lbl2', 'lbl1']` |
| Empty `<widgets/>` or `<widgets></widgets>` | `ok=True` | `[]` |
| Multiple `<widgets>` blocks on one `GtkSizeGroup` | `ok=True` | Merged: `['lbl2', 'lbl1']` |
| Duplicate `<widget name="lbl1"/>` entries | `ok=True` (silently deduplicated) | `['lbl2', 'lbl1']` |
| Dangling `<widget name="does_not_exist"/>` (`sg` before or after window) | **Raises `GLib.Error`** (`gtk-builder-error-quark`, code `13` / `invalid-id`): `Object with ID does_not_exist not found` | — |
| Missing `name` attr (`<widget/>`) | **Raises `GLib.Error`** (code `6` / `invalid-value`): `element 'widget' requires attribute 'name'` | — |
| Empty `name=""` or padded `" lbl1 "` | **Raises `GLib.Error`** (code `13` / `invalid-id`) | — |
| `GtkWindow` target (`<widget name="win1"/>`) | `ok=True` | `['win1']` |
| `MimicGtkWindow` target (`<widget name="__win_uuid"/>`) | `ok=True` | `['__win_uuid']` |
| Non-widget target (`GtkAdjustment`) before or after `sg` | `ok=True`, logs `Gtk-CRITICAL: gtk_size_group_add_widget: assertion 'GTK_IS_WIDGET (widget)' failed` | `[]` |
| Self-reference (`sg1` → `sg1`) | `ok=True`, logs same `Gtk-CRITICAL` | `[]` |
| Numeric enum `<property name="mode">1</property>` (from `.blp` compile) | `ok=True` | `sg.get_mode().value_nick == 'horizontal'` |

`Gtk.SizeGroupMode` values: `0='none'`, `1='horizontal'`, `2='vertical'`, `3='both'`.  
`GtkSizeGroup` own properties: `[('mode', 'GParamEnum', 'GtkSizeGroupMode')]` (no `widgets` GObject property).

### 1.2 `blueprint-compiler` 0.22.2 Compile / Decompile Round-Trip

Decompile syntax emitted for `<widgets>`:
```blp
SizeGroup sg1 {
  mode: horizontal;

  widgets [
    lbl1,
    lbl2,
  ]
}
```

| Case | `blueprint-compiler decompile` | `blueprint-compiler compile` |
| :--- | :--- | :--- |
| `sg` before or after `GtkWindow` | Preserves declaration order | Preserves declaration order; emits `<property name="mode">1</property>` (numeric enum: `1`=horizontal, `2`=vertical, `3`=both) |
| `<widgets>` before `<property>` | Preserves block order | Preserves block order |
| Empty `<widgets/>` | Emits `widgets []` | Emits `<widgets></widgets>` (accepted by `Gtk.Builder`) |
| Multiple `<widgets>` blocks | Emits multiple `widgets [ ... ]` blocks | Not re-tested (avoid emitting multiple blocks; emit single canonical `<widgets>`) |
| Duplicate widget names | **Emits duplicates verbatim** (`lbl1, lbl1, lbl2`) | **FAIL (rc=1)**: `error: Object 'lbl1' is listed twice` |
| Dangling widget ID | Emits verbatim (`does_not_exist`) | **FAIL (rc=1)**: `error: Could not find object with ID missing_id` |
| `GtkWindow` target | Emits verbatim | **OK** |
| Non-widget target (`GtkAdjustment`) | Emits verbatim | **FAIL (rc=1)**: `error: Cannot assign Gtk.Adjustment to Gtk.Widget` |
| Self-target (`sg1`) | (untested decompile) | **FAIL (rc=1)**: `error: Cannot assign Gtk.SizeGroup to Gtk.Widget` |

**Implication for serializer/editor**: Always deduplicate `<widget name="..."/>`, restrict candidate targets strictly to `Gtk.Widget` subtypes (excluding `GtkSizeGroup`, `GtkAdjustment`, `GtkTextBuffer`, etc.), and emit a single canonical `<widgets>` block after `<property>` elements (omitting empty `<widgets/>` unless explicitly desired). Note `blueprint-compiler compile` converts `mode` enum nicks to integers (`1`/`2`/`3`); `Gtk.Builder` parses both nicks and integers.

### 1.3 Current `Document` & `CanvasProjection` Behavior

- **Silent data loss on parse**: `_parse_object_element` (`src/gtkdm/editor/model/__init__.py:498-536`) only handles `<property>`, `<child>`, `<layout>`, `<style>`, and `<signal>`. `<widgets>` is **completely dropped** on `Document.from_xml_string()` (`sg_item.properties == {'mode': 'horizontal'}`, `sg_item.children == []`), so `to_xml_string()` and `to_canvas_xml()` omit `<widgets>`, and `proj.get_widget(sg_item.uuid).get_widgets()` returns `[]`.
- **Canvas projection rewrite**: In `Document.to_canvas_xml()` (`src/gtkdm/editor/model/__init__.py:1991-2000`), `canvas_id_map` maps `{node.id: node.uuid}` for `primary_root` **and** its descendants. Top-level siblings (`CANVAS_SIBLING`) keep `id = item.id or item.uuid` and are not in `canvas_id_map`.
  - When `<widgets>` entries targeting `primary_root` or its descendants are rewritten through `canvas_id_map.get(ref, ref)` and passed to `Gtk.Builder`, `sg.get_widgets()` resolves to the live projected widgets (`__<uuid>` buildable IDs, returned in reverse/prepended order).
  - Because dangling `<widget name="..."/>` throws `Gtk.BuilderError` code `13` (`invalid-id`) and non-widget targets trigger `Gtk-CRITICAL`, `to_canvas_xml()` must filter out dangling and non-widget refs when projecting `<widgets>` (while preserving them in canonical `to_xml()` until fixed/pruned, or warning in the inspector).
- **Existing `refs.py` note**: `resolve_ids_and_remap()` (`src/gtkdm/editor/model/refs.py:156-160`) already treats `MULTI_ID_REF_PROPERTIES` (`'widgets'`) as comma-separated IDs inside `node.properties`.

---

## 2. `WIDGET_REF_PROPERTIES` and Palette `GParamObject` Introspection

Introspected all **35 `GTKDM_PALETTE` widgets**, all **12 `CORE_GTK_PALETTE` classes**, and relevant GTK 4 sibling/reference types (`GtkSizeGroup`, `GtkAdjustment`, `GtkTextBuffer`, `GtkEntryBuffer`, `GtkTextView`, `GtkMenuButton`, `GtkEntry`, `GtkDropDown`, `GtkScale`, `GtkSpinButton`, `GtkCheckButton`, `GtkToggleButton`, `GtkPopover`, `GtkPopoverMenu`, `GtkNotebookPage`, `GtkStack`, `GtkStackSwitcher`, `GtkStackSidebar`, `GtkFileFilter`, `GtkStringList`, `GtkNoSelection`, `GtkSingleSelection`, `GtkMultiSelection`, `AdwWindow`, `AdwApplicationWindow`, `GtkApplicationWindow`, `GtkExpander`, `GtkViewport`, `AdwBin`) in `src/gtkdm/editor/widgets/editors/gallery.py:16-73`.

### 2.1 `SINGLE_ID_REF_PROPERTIES` & `MULTI_ID_REF_PROPERTIES` Audit

All entries in `src/gtkdm/editor/model/refs.py:25-42`:

| Property | Registry | Kind / ParamSpec | `spec.value_type` | Owner GType | In Palette? |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `frame` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `DisplayFrame` | `DisplayButton` | Yes (`DisplayButton`) |
| `menu` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkPopover` | `MenuButton` | Yes (`MenuButton`) |
| `mnemonic-widget` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkWidget` | `GtkLabel` | Yes (`GtkLabel`) |
| `hadjustment` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkAdjustment` | `GtkScrolledWindow`, `GtkScrollable` | Yes (`GtkScrolledWindow`); extra: `GtkTextView`, `GtkViewport` |
| `vadjustment` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkAdjustment` | `GtkScrolledWindow`, `GtkScrollable` | Yes (`GtkScrolledWindow`); extra: `GtkTextView`, `GtkViewport` |
| `adjustment` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkAdjustment` | `GtkRange`, `GtkSpinButton` | Extra only (`GtkScale`, `GtkSpinButton`) |
| `buffer` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkTextBuffer`, `GtkEntryBuffer` | `GtkTextView`, `GtkEntry` | Extra only (`GtkTextView`, `GtkEntry`) |
| `popover` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkPopover` | `GtkMenuButton` | Extra only (`GtkMenuButton`) |
| `stack` | `SINGLE_ID_REF_PROPERTIES` | `GParamObject` (R+W) | `GtkStack` | `GtkStackSwitcher`, `GtkStackSidebar` | Extra only |
| `group` | `SINGLE_ID_REF_PROPERTIES` | **`GParamObject` (R=False, W=True)** | `GtkCheckButton`, `GtkToggleButton` | `GtkCheckButton`, `GtkToggleButton` | **Write-only!** Present on `CheckControl` & `GtkCheckButton` |
| `widgets` | `MULTI_ID_REF_PROPERTIES` | `GParamString` (R+W) | `gchararray` | `HideSwitch` | Yes (`HideSwitch`) |

#### Notable Findings & Corrections
1. **`ScaleControl` has NO `adjustment` property**: `ScaleControl` subclasses `Adw.Bin` (`['ScaleControl', 'FontMixin', 'Bin', 'Widget', 'Widget']`) and defines only scalar/EPICS properties (`minimum`, `maximum`, `increment`, `digits`, `marks`, `labels`, `inverted`, `orientation`, etc.) — its only `GParamObject` property (besides `child`/`cursor`/`layout-manager`) is absent. `adjustment` exists only on GTK's `GtkRange` (`GtkScale`) and `GtkSpinButton`.
2. **`group` is write-only (`READABLE=False, WRITABLE=True`)**: `introspect_properties()` (`src/gtkdm/editor/inspector/view.py:326-332`) skips all non-readable properties, so `CheckControl::group` and `GtkCheckButton::group` are **never displayed** in `PropertyInspector` today unless `group` is special-cased.
3. **`Diagram::pixbuf` is `GParamString` (`gchararray`), NOT `GParamObject`**: `classify_property()` (`src/gtkdm/editor/inspector/core.py:316-317, 329-330`) handles it cleanly via the `GParamString` asset branch; the `GParamObject` check for `pixbuf` is defensive/unused for `Diagram`.
4. **`GtkNotebookPage::menu` is `CONSTRUCT_ONLY`**: `GtkNotebookPage` has `menu` (`GtkWidget`, `R=True, W=True, CO=True`), already skipped by `introspect_properties()`.
5. **`GtkDM` custom widgets introduce zero unlisted `GParamObject` ref properties**: Across all 35 `GTKDM_PALETTE` widgets, the only writable+readable non-excluded `GParamObject` properties are `DisplayButton::frame` and `MenuButton::menu`. (Plus `HideSwitch::widgets` as `GParamString`.)

### 2.2 `EXCLUDED_OBJECT_PROPERTIES` & Unlisted `GParamObject` Properties

All 13 entries in `EXCLUDED_OBJECT_PROPERTIES` (`src/gtkdm/editor/inspector/core.py:88-102`) are confirmed present as writable+readable `GParamObject` properties:
`application`, `child`, `cursor`, `default-widget`, `display`, `end-child`, `extra-menu`, `focus-widget`, `label-widget`, `layout-manager`, `start-child`, `titlebar`, `transient-for`.

Unlisted writable+readable `GParamObject` properties found outside the current palettes (currently classified as `READONLY` by `classify_property()`):

| Property | `value_type` | Owner | Recommendation |
| :--- | :--- | :--- | :--- |
| `content` | `GtkWidget` | `AdwWindow`, `AdwApplicationWindow` | **Add to `EXCLUDED_OBJECT_PROPERTIES`** (structural child slot, same as `child`) |
| `visible-child` | `GtkWidget` | `GtkStack` | Candidate for `EXCLUDED_OBJECT_PROPERTIES` or keep `READONLY` (transient active child) |
| `input-interceptor` | `GtkWidget` | `GtkEditable` (`GtkEntry`, `GtkSpinButton`) | Candidate for `EXCLUDED_OBJECT_PROPERTIES` (internal widget) |
| `model` | `GListModel` | `GtkDropDown`, `GtkNoSelection`, `GtkSingleSelection`, `GtkMultiSelection` | Keep `READONLY` (or future model-ref if `GtkStringList` linking is desired) |
| `menu-model` | `GMenuModel` | `GtkMenuButton`, `GtkPopoverMenu` | Keep `READONLY` (not a palette `<object>` class) |
| `factory`, `header-factory`, `list-factory` | `GtkListItemFactory` | `GtkDropDown` | Keep `READONLY` (internal factories) |
| `primary-icon-gicon`, `secondary-icon-gicon` | `GIcon` | `GtkEntry` | Keep `READONLY` |
| `primary-icon-paintable`, `secondary-icon-paintable` | `GdkPaintable` | `GtkEntry` | Keep `READONLY` |

Non-writable `GParamObject` properties skipped automatically: `GtkWidget::parent` (R), `GtkWidget::root` (R), `GtkNotebook::pages` (R).

### 2.3 `Gtk.Builder` / `CanvasProjection` Behavior for References

| Scenario | Result on `CanvasProjection.from_document()` |
| :--- | :--- |
| Dangling single-ID ref (`MenuButton.menu`, `DisplayButton.frame`, `GtkLabel.mnemonic-widget`, `GtkScrolledWindow.hadjustment`, `GtkScale.adjustment`, `GtkTextView.buffer` → `no_such_id`) | **FAIL (`ProjectionError`)**: `Gtk.Builder` raises `gtk-builder-error-quark` code `13` (`invalid-id`): `Object with ID no_such_id not found` |
| Dangling `HideSwitch.widgets` (`lbl1,missing`) | `OK` (`GParamString`; only resolved at runtime in `HideSwitch.on_realize` inside `DisplayWindow`, `src/gtkdm/widgets.py:2880-2889`) |
| Self-ref `DisplayButton.frame`, `GtkScrolledWindow.hadjustment`, `MenuButton.menu` | `OK`, logs `Warning: g_object_set_valist: invalid object type '...' for value type '...'` |
| Self-ref `GtkLabel.mnemonic-widget` | `OK`, `lbl.get_mnemonic_widget() is lbl` (`True`) |
| Wrong-type ref (`DisplayButton.frame` → `GtkLabel`) | `OK` (no exception; `db.get_property('frame')` is `None`) |
| Root ↔ sibling (`MenuButton.menu` → `DisplayMenu`, before or after window) | `OK`, `mb.get_property('menu') is dm1` (`True`). **Caveat**: `dm1.get_parent()` becomes the internal `Gtk.MenuButton` inside `widgets.MenuButton`, yet `_wrap_sibling_widget()` (`src/gtkdm/editor/projection.py:194-201`) checks `isinstance(obj, Gtk.Popover)` before `obj.get_parent() is None`, moving `dm1`'s child widget into `SiblingFrame` (emptying the bound popover on canvas). |
| Root ↔ sibling (`GtkScale.adjustment`, `GtkScrolledWindow.hadjustment`, `GtkTextView.buffer`, before or after window) | `OK`, all live object pointers match (`is`) regardless of declaration order |
| Descendant ↔ descendant (`DisplayButton.frame` → `DisplayFrame`, before or after) | `OK`, `db.get_property('frame') is df1` (`True`) regardless of declaration order |
| Descendant → root (`GtkLabel.mnemonic-widget` → `win1`) | `OK`, `lbl.get_mnemonic_widget() is proj.root` (`True`), because `canvas_id_map` includes `primary_root` |

---

## 3. Non-Modal `Gtk.Popover` Lifecycle inside Recycled `Gtk.ColumnView` Cells

### 3.1 GTK 4.24.2 Runtime Findings

| Aspect | Observed Behavior |
| :--- | :--- |
| `Gtk.Popover` defaults | `autohide=True`, `cascade-popdown=False`, `has-arrow=True`, `mnemonics-visible=False`, `position=BOTTOM` |
| Focus on `popup()` with `autohide=True` | Automatically moves window focus into child `Gtk.SearchEntry` (`Text`) |
| Focus on `popup()` with `autohide=False` | **Does NOT move focus** into popover (`win_focus=GtkColumnViewRowWidget`, `focus_inside_popover=False`); caller must call `search_entry.grab_focus()` explicitly |
| Escape shortcuts | `Gtk.Popover`'s `ShortcutController` (65 shortcuts) contains **no `Escape` binding** — only `move-focus` and `activate-default`. Escape is handled by its internal bubble-phase `EventControllerKey`. Meanwhile, `Gtk.SearchEntry`'s `ShortcutController` binds **`Escape` → `signal(stop-search)`** in bubble phase. |
| `popdown()` | Sets `visible=False`, emits `'closed'`, **leaves `get_parent()` set** |
| `unparent()` while visible | Leaves `get_visible()==True`, **does NOT emit `'closed'`**, sets `get_parent()==None`. Always call `popdown()` **before** `unparent()`. |
| `MenuButton.set_popover(None)` | Automatically unparents the popover (`pop.get_parent() is None`) |
| Anchor hidden (`btn.set_visible(False)`) | Sets `pop.visible=False`, `pop.mapped=False` |
| Cell `unbind` without cleanup | **Leaks widget & popover**: after `store.remove_all()` + `cell.set_child(None)` + `gc.collect()`, `leaky_pop.get_parent()` remains the detached `Gtk.Button` and `leaky_pop.get_visible()` stays `True`. |

### 3.2 Comparison with Existing Editors & `MainWindow.is_text_input_focused()`

- **`IconEntry` / `IconSelector`** (`src/gtkdm/editor/inspector/editors.py:406-459`, `src/gtkdm/editor/inspector/icons.py:94-231`):
  - Uses `selector.set_parent(self)` + `selector.popup()` with `autohide=True` and auto-unparents inside `_on_closed`.
  - `disconnect_signals()` calls `close_popover()` (`popdown()` then `unparent()` if still parented). Minor gap: `IconEntry.active_popover` is not cleared when `_on_closed` fires via autohide.
  - Safe for single-select picks because picking closes the popover before/as `on_commit` fires.
- **`_make_flags_editor`** (`src/gtkdm/editor/inspector/editors.py:583-633`):
  - Uses `Gtk.MenuButton` + `set_popover(popover)` (default `autohide=True`), keeping the popover parented across opens/closes until `_cleanup()` calls `popdown()`, `btn.set_popover(None)`, and defensive `unparent()`.
  - Stays open across multiple checkbox toggles **only** because `PropertyKind.FLAGS` emits `MutationKind.IN_PLACE` (never calling `inspector.clear()`).
- **Critical `WIDGET_REF` rebuild hazard**: `_commit_row()` (`src/gtkdm/editor/inspector/view.py:995-998`) emits `MutationKind.REBUILD` for `GParamObject` `WIDGET_REF` edits, which calls `MainWindow.rebuild_canvas()` → `self.inspector.clear()` (`src/gtkdm/editor/main_window.py:390`). For a multi-select popover (`GtkSizeGroup.widgets`, `HideSwitch.widgets`), firing `REBUILD` on every checkbox toggle would **immediately destroy and close the popover after the first click** unless commits are batched/deferred (e.g. on close) or applied without tearing down the active popover.
- **`MainWindow.is_text_input_focused()`** (`src/gtkdm/editor/main_window.py:860-894`):
  - Walks `self.get_focus()` ancestors and returns `True` if any ancestor is `Gtk.Editable`, `Gtk.TextView`, or a `Gtk.Popover` that is not a `Gtk.PopoverMenu` with `.popup-menu` CSS class.
  - **Gap for `autohide=False` popovers**: If a non-modal popover is open while focus is outside it (including immediately after `popup()` without explicit `grab_focus()`), `is_text_input_focused()` returns `False`, so Delete / Undo / Redo window shortcuts remain active and could mutate/destroy the document underneath the open picker. Either grab focus on open and/or track the inspector's active popover in `is_text_input_focused()`.
- **Deterministic teardown**: `_InspectorTable` (`src/gtkdm/editor/inspector/view.py:558-588, 684-700`) already runs every cell's `CleanupFn` on `unbind`, `teardown`, and `PropertyInspector.clear()`, so returning `popdown()` + `unparent()` (or `set_popover(None)`) from `CleanupFn` guarantees zero leaked popovers across `ColumnView` recycling.
