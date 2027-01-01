# GTK 4 `GtkNotebookPage` Builder XML, Placeholders, and Active-Page Projection

Research report for [#95](https://github.com/michel4j/gtkdm/issues/95) (part of Wayfinder map [#93](https://github.com/michel4j/gtkdm/issues/93); blocks [#98](https://github.com/michel4j/gtkdm/issues/98)).

## Environment

Verified empirically under `xvfb-run -a` against:

- Python `3.15.3`
- PyGObject `3.58.1`
- GTK `4.24.2`
- GLib `2.90.2`
- Libadwaita `1.10.0`

Primary API references: [`Gtk.Notebook`](https://docs.gtk.org/gtk4/class.Notebook.html), [`Gtk.NotebookPage`](https://docs.gtk.org/gtk4/class.NotebookPage.html), [`Gtk.Notebook.get_page`](https://docs.gtk.org/gtk4/method.Notebook.get_page.html), [`Gtk.Notebook.get_pages`](https://docs.gtk.org/gtk4/method.Notebook.get_pages.html), [`Gtk.Notebook.set_current_page`](https://docs.gtk.org/gtk4/method.Notebook.set_current_page.html), [`Gtk.Notebook.get_tab_label`](https://docs.gtk.org/gtk4/method.Notebook.get_tab_label.html), [`Gtk.Notebook.set_tab_label_text`](https://docs.gtk.org/gtk4/method.Notebook.set_tab_label_text.html), [`Gtk.NotebookPage:position`](https://docs.gtk.org/gtk4/property.NotebookPage.position.html), [`Gtk.NotebookPage:tab-label`](https://docs.gtk.org/gtk4/property.NotebookPage.tab-label.html), and upstream [`gtk/gtknotebook.c`](https://gitlab.gnome.org/GNOME/gtk/-/blob/main/gtk/gtknotebook.c).

---

## 1. `Gtk.Builder` Parsing Matrix

Tested in isolated subprocesses via `Gtk.Builder.new().add_from_string(...)` with `<requires lib="gtk" version="4.0"/>`:

| Case | Result | Details |
| :--- | :--- | :--- |
| `GtkNotebook` with 0 pages | **OK** (`rc=0`) | `n_pages=0`, `current_page=-1`. Safe to project empty. |
| `GtkNotebookPage` with `DesignPlaceholder` as `<property name="child">` + `GtkLabel` `<property name="tab">` | **OK** (`rc=0`) | `n_pages=1`, `current_page=0`. `builder.get_object('pg1') is nb.get_page(child)` is **`True`**. |
| `GtkNotebookPage` with `DesignPlaceholder` as `<property name="child">`, **no** `tab` | **OK** (`rc=0`) | `n_pages=1`, `current_page=0`, `nb.get_tab_label(child)` is `None`. GTK auto-renders `"Page 1"` in header gizmo. |
| `GtkNotebookPage` with `DesignPlaceholder` as both `child` and `tab` | **OK** (`rc=0`) | `n_pages=1`, `child=DesignPlaceholder`, `tab_widget=DesignPlaceholder`. |
| `GtkNotebookPage` missing `<property name="child">` (has `tab` only) | **SIGSEGV** (`rc=-11`) | `Gtk-CRITICAL`: `gtk_stack_add_named: assertion 'GTK_IS_WIDGET (child)' failed` + `gtk_reference_list_accessible_value_get` assertion, then segfault. |
| Empty `GtkNotebookPage` (missing both `child` and `tab`) | **SIGSEGV** (`rc=-11`) | Same two `Gtk-CRITICAL`s, then segfault. |
| `GtkNotebookPage` using `<child>` tag instead of `<property name="child">` | **SIGSEGV** (`rc=-11`) | `gtk_buildable_add_child: assertion 'GTK_IS_BUILDABLE (buildable)' failed` (since `GtkNotebookPage` does not implement `Gtk.Buildable`), followed by same `gtk_stack_add_named` crash. |
| `GtkNotebookPage` missing `<property name="tab">` (has `GtkLabel` `child` only) | **OK** (`rc=0`) | `n_pages=1`, `tab_widget=None`, `tab_label_prop=None`. Header renders auto fallback `"Page N"` (1-based). |
| `GtkNotebookPage` with `tab-label` string only (no `tab` widget) | **OK** (`rc=0`) | `tab_widget=None`, `nb.get_tab_label_text(child)=None`, `pg.props.tab_label="String Tab"`. Visual header tree **does** render `<tab><label>` with `"StringTab"`. |
| `GtkNotebookPage` with both `tab` widget and `tab-label` string (either XML order) | **OK** (`rc=0`) | Both stored independently (`tab_widget=Label("Widget Tab")`, `tab_label_prop="String Tab"`). |
| `GtkNotebookPage` with both `menu` widget and `menu-label` string | **OK** (`rc=0`) | Both stored independently (`menu_widget=Label("Menu Widget")`, `menu_label_prop="Menu Text"`). |
| `GtkNotebook` direct widget child (no `GtkNotebookPage`) | **OK** (`rc=0`) | `n_pages=1`, `current_page=0`, `child_id="lbl1"`. |
| `GtkNotebook` direct widget child + `<child type="tab">` (GTK 3 style) | **OK** (`rc=0`) | `n_pages=1`, `tab_widget=Label("Tab")` (matches [`Gtk.Notebook` `GtkBuildable` docs](https://docs.gtk.org/gtk4/class.Notebook.html)). |
| `<child type="tab">` with no preceding page child | **OK** (`rc=0`) + **CRITICALs** | `n_pages=0`, logs `gtk_notebook_get_tab_label` and `gtk_notebook_set_tab_label` `GTK_IS_WIDGET (child)` criticals. |
| `<child type="action-start">` / `<child type="action-end">` | **OK** (`rc=0`) | Accepted alongside `GtkNotebookPage` children without incrementing `n_pages`. |
| `<property name="page">1</property>` **before** `<child>` elements | **Ignored** (`current_page=0`) | Set while `n_pages=0`, so GTK drops it. |
| `<property name="page">1</property>` **after** `<child>` elements | **OK** (`current_page=1`) | Applied once pages exist. |
| `<property name="navigable">true</property>` | **`GLib.Error`** | `gtk-builder-error-quark:11`: `Invalid property: GtkNotebookPage.navigable`. |

**Critical projection invariant:** Every `GtkNotebookPage` emitted to `Gtk.Builder` in `to_canvas_xml()` **must** have a valid `Gtk.Widget` inside `<property name="child">`. Missing `child` crashes the entire process with `SIGSEGV` in GTK 4.24.2 (cannot be caught as `GLib.Error`). Note that `Document.to_canvas_xml()` emits scalar properties before children (`src/gtkdm/editor/model/__init__.py` L584–605), so `<property name="page">` on `GtkNotebook` is also ineffective on canvas XML load unless re-applied post-build.

---

## 2. `GtkNotebookPage` Type & Editor Pipeline Behavior

`GtkNotebookPage` inherits directly from `GObject.Object` (`MRO: ['NotebookPage', 'Object', 'Object', 'GObject', 'object']`), is **not** a `Gtk.Widget`, and does **not** implement `Gtk.Buildable` (`hasattr(pg, 'get_buildable_id') == False`).

### Observed behavior across `gtkdm-editor`

| Component | Location | Behavior |
| :--- | :--- | :--- |
| `Document` / `CONTAINER_SPECS` | `src/gtkdm/editor/model/__init__.py` L191 | `GtkNotebook` is `ordered=True`, `max_children=None`, `placeholder_mode=PlaceholderMode.NONE`. `GtkNotebookPage` is **not** registered in `CONTAINER_SPECS`, so `doc.add_child(pg.uuid, 'GtkLabel')` raises `ValueError: 'GtkNotebookPage' is not a registered container`. |
| `Document.to_xml_string()` / `to_canvas_xml()` | `src/gtkdm/editor/model/__init__.py` L564–615 | Preserves `<property name="child">` and `<property name="tab">` wrappers via `is_property_child=True, child_name='child'|'tab'`. Canvas mode stamps `id=item.uuid` on `<object class="GtkNotebookPage">`. |
| `CanvasProjection.get_widget(pg_uuid)` | `src/gtkdm/editor/projection.py` L213–228 | Returns the live `Gtk.NotebookPage` instance (`builder.get_object(pg.uuid) is nb.get_page(child)` is **`True`**). `nb.get_pages()` returns `GtkNotebookPages` (`Gtk.SelectionModel`) whose items are those exact same `Gtk.NotebookPage` instances (`nb.get_pages().get_item(0) is pg0`). |
| `CanvasProjection.get_canvas_widget(pg_uuid)` | `src/gtkdm/editor/projection.py` L230–243 | Returns `None` (since `not isinstance(obj, Gtk.Widget)`). |
| `CanvasProjection.resolve_item_uuid(pg_obj)` | `src/gtkdm/editor/projection.py` L245–256 | Returns `None` (`GtkNotebookPage` has no `get_buildable_id()`). |
| `DesignCanvas.select_uuid(pg_uuid)` | `src/gtkdm/editor/canvas.py` L304–330 | Returns `True` via the non-widget fallback path (`_apply_non_widget_selection`); sets `_selected_non_widget_uuid = pg.uuid`, `selected_widget = None`, `selected_uuid = pg.uuid`. |
| `DesignCanvas._collect_selectable_ancestors()` | `src/gtkdm/editor/canvas.py` L613–636 | Walks `Gtk.Widget.get_parent()`, so clicking a page body or tab widget produces `[child/tab, GtkNotebook, ...]` — **skipping `GtkNotebookPage`** cleanly. |
| `DesignCanvas._switch_notebook_tab_if_clicked()` | `src/gtkdm/editor/canvas.py` L769–794 | **Bug for `tab-label`-only / default tabs:** calls `notebook.get_tab_label(page)`, which returns `None` when no `<property name="tab">` widget exists, so clicking a `tab-label`-only tab returns `False` and does **not** switch pages (verified empirically: `_switch_notebook_tab_if_clicked(tab1_lbl) -> False`, `current_page=0`). |
| `DesignCanvas.select_uuid(child_in_tab_1)` | `src/gtkdm/editor/canvas.py` L304–330 | Does **not** call `nb.set_current_page(...)`; `nb.get_current_page()` remains `0`. |
| `DesignCanvas.rebuild(select_uuid=child_in_tab_1)` | `src/gtkdm/editor/canvas.py` L236–289 | Creates a fresh `Gtk.Builder` projection, resetting `nb.get_current_page()` to `0`. |
| `PropertyInspector.inspect(doc, pg_item, pg_obj)` | `src/gtkdm/editor/inspector/view.py` L705–756 | Succeeds (`object_id` sensitive and editable). Populates 1 property group (`Gtk.NotebookPage` with 7 rows) **and** 1 synthetic `Layout` row (`position`, `owner=GtkNotebook`, `min=0, max=n-1`) because `GtkNotebook` is `ordered=True`. **Duplicate `position` UX hazard** (see §4). |
| `migrations._migrate_notebook_children()` | `src/gtkdm/migrations.py` L264–306 | Converts GTK 3 page + `<child type="tab">` pairs into `GtkNotebookPage`, dropping all `<packing>` properties (`tab-fill`, `position`, etc.). When a GTK 3 page contains `<placeholder/>` with no `<object>`, both the placeholder page and its following `<child type="tab">` are dropped, yielding a valid 0-page `GtkNotebook`. |

---

## 3. `Gtk.Notebook.get_current_page()` / `set_current_page()` & Rebuild Lifecycle

Verified empirically on GTK `4.24.2`:

| Scenario | Before realize/map | After realize/map (`win.present()`) |
| :--- | :--- | :--- |
| 0 pages (`nb.set_current_page(1)`) | Stays `-1` | Stays `-1` |
| Initial page after appending 3 pages (page 2 has `visible=False`) | `0` | `0` |
| `set_current_page(1)` (visible page) | **Works** (`current_page=1`); persists across `win.present()` | **Works** (`current_page=1`) |
| `set_current_page(2)` (`visible=False` page) | **Refused** (stays `1`) | **Refused** (stays `1`) |
| `set_current_page(99)` (out of bounds) | **Ignored** (stays `1`) | **Ignored** (stays `1`) |
| `set_current_page(-1)` (documented as "last page") | **Did not switch to page 2** (stayed `1`, because page 2 has `visible=False`) | **Same** (stayed `1`) |
| `reorder_child(c1, 0)` while `c1` is active (`page_num=1`) | N/A | Tracks active child widget: `current_page` updates `1 -> 0` |
| `remove_page(0)` on last remaining page | `n_pages=0`, `current_page=-1` | `n_pages=0`, `current_page=-1` |

Documented caveat ([`Gtk.Notebook.set_current_page`](https://docs.gtk.org/gtk4/method.Notebook.set_current_page.html)): GTK refuses to switch to a page whose child widget is not visible. Because `set_current_page()` **works before realize/map**, `DesignCanvas.rebuild()` can restore each notebook's active page index (or switch to the page containing `select_uuid`) directly on the newly built `CanvasProjection` before mounting onto `self.canvas`, provided the target page child is visible (note: editor `DesignPlaceholder`s are visible by default).

**Rebuild interaction summary:**
- Rebuilding replaces the `Gtk.Notebook` instance, so `current_page` always resets to `0` unless `DesignCanvas` preserves active page state across rebuilds (e.g. keyed by notebook UUID → page UUID or clamped index).
- Switching tabs via `nb.set_current_page(idx)` works for both visible widgets and `DesignPlaceholder` pages, before or after realize/map.
- `GtkNotebook.get_pages()` implements `Gtk.SelectionModel`, so active-page selection also mirrors `current_page`.

---

## 4. `GtkNotebookPage` Properties (GTK `4.24.2` & `PropertyInspector`)

All 10 GParamSpecs on `GtkNotebookPage` (none are `DEPRECATED`; `navigable` does **not** exist):

| Property | `GParamSpec` / Value Type | Default | Flags | `Gtk.Builder` XML behavior | Post-build `set_property` | Shown in `PropertyInspector` |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `child` | `GParamObject` / `GtkWidget` | `None` | `R\|W\|CONSTRUCT_ONLY` | Required (missing → **SIGSEGV**) | Cannot set (construct-only) | Hidden (`CONSTRUCT_ONLY`) |
| `tab` | `GParamObject` / `GtkWidget` | `None` | `R\|W\|CONSTRUCT_ONLY` | Optional widget; preferred for custom tabs & `DesignCanvas` click-switch | Cannot set (construct-only) | Hidden (`CONSTRUCT_ONLY`) |
| `menu` | `GParamObject` / `GtkWidget` | `None` | `R\|W\|CONSTRUCT_ONLY` | Optional widget | Cannot set (construct-only) | Hidden (`CONSTRUCT_ONLY`) |
| `tab-expand` | `GParamBoolean` / `gboolean` | `False` | `R\|W\|EXPLICIT_NOTIFY` | **Silently dropped/reset to `False`** in `Gtk.Builder` (tested with & without `tab`, before & after `child`) | **Works** (`True`/`False` retained) | Shown (reads `False` after projection even when XML has `true`, while `is_default=False`) |
| `tab-fill` | `GParamBoolean` / `gboolean` | `True` | `R\|W\|EXPLICIT_NOTIFY` | **Silently dropped/reset to `True`** in `Gtk.Builder` (tested with & without `tab`, before & after `child`) | **Works** (`True`/`False` retained) | Shown (reads `True` after projection even when XML has `false`, while `is_default=False`) |
| `reorderable` | `GParamBoolean` / `gboolean` | `False` | `R\|W\|EXPLICIT_NOTIFY` | **Works** (`True` retained) | **Works** | Shown |
| `detachable` | `GParamBoolean` / `gboolean` | `False` | `R\|W\|EXPLICIT_NOTIFY` | **Works** (`True` retained) | **Works** | Shown |
| `tab-label` | `GParamString` / `gchararray` | `None` | `R\|W` | **Works** visually (renders internal `<label>`), but `nb.get_tab_label()` and `nb.get_tab_label_text()` both return `None` | **Works** (updates internal `<label>` visually; **desynced** from `nb.set_tab_label_text()`) | Shown |
| `menu-label` | `GParamString` / `gchararray` | `None` | `R\|W` | **Works** (`'Menu 0'` retained) | **Works** | Shown |
| `position` | `GParamInt` / `gint` (`-1..2147483647`) | `0` | `R\|W` | **Silently ignored** in `Gtk.Builder` (`position=0` on page 1 and `position=5` on page 0 both keep XML order) | **Works** (reorders page inside `GtkNotebook`) | Shown **twice**: real `GtkNotebookPage::position` on Properties tab + synthetic `GtkNotebook` `position` on Layout tab |

Additional empirical quirks verified:
- `GObject.new(Gtk.NotebookPage, child=lbl, tab_expand=True, tab_fill=False)` **does** retain `tab_expand=True, tab_fill=False`, confirming the reset is specific to `Gtk.Builder` / `GtkNotebook` buildable insertion rather than the property setter itself.
- Calling `nb.set_tab_label_text(child, 'ViaAPI')` does **not** update `pg.props.tab_label`, and `pg.set_property('tab-label', 'Updated')` does **not** make `nb.get_tab_label_text(child)` return `'Updated'` (it stays `None`), even though it updates the visible internal `<label>` widget in the tab header.

---

## 5. Implications for #98

1. **Always project a valid `Gtk.Widget` for `GtkNotebookPage`'s `child` property:** An empty or `child`-less `GtkNotebookPage` segfaults GTK `4.24.2`. Synthesize a `DesignPlaceholder` inside `<property name="child">` on canvas export whenever a `GtkNotebookPage` has no `child` item.
2. **Preserve active notebook page across `DesignCanvas.rebuild()`:** Store active page per notebook UUID (preferring page UUID over raw index) and re-apply via `nb.set_current_page()` after projection — safe before or after realize/map, skipping `visible=False` pages. Auto-switch the enclosing notebook when `select_uuid()` targets a descendant inside a non-active page.
3. **Post-apply `tab-expand` / `tab-fill` on projection (if supported):** Because `Gtk.Builder` drops `tab-expand` and `tab-fill` from XML on `GtkNotebookPage`, `CanvasProjection` must apply them via `page.set_property(...)` post-build if accurate live preview and inspector readback are desired.
4. **Resolve the duplicate `position` row:** Hide or exclude real `GtkNotebookPage::position` from `PropertyInspector` (since XML order — edited via the synthetic Layout `position` row — is authoritative on load).
5. **Fix tab click-switching for `tab-label`-only / default tabs:** `DesignCanvas._switch_notebook_tab_if_clicked()` relies on `notebook.get_tab_label(page)`, which returns `None` when no `<property name="tab">` widget is present; match tab gizmo index position inside `<tabs>` as a fallback (or require a `<property name="tab">` `GtkLabel` widget when authoring pages).
6. **Keep `tab-label` vs `<property name="tab">` choice explicit:** Avoid relying on both `GtkNotebook.set_tab_label_text()` and `GtkNotebookPage.props.tab_label` together since they desync in GTK `4.24.2`.
