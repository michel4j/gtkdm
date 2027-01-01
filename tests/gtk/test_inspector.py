"""Tier 2 GTK 4 tests for ``gtkdm.editor.inspector`` (``PropertyInspector``)."""

from __future__ import annotations

import time
import unittest

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('Gdk', '4.0')
gi.require_version('Gsk', '4.0')
from gi.repository import Adw, Gdk, GLib, GObject, Gsk, Gtk  # noqa: E402

from gtkdm.channels import NoOpChannel, reset_channel_factory, set_channel_factory  # noqa: E402
from gtkdm.editor.inspector import MutationKind, PropertyInspector, PropertyKind  # noqa: E402
from gtkdm.editor.inspector.editors import (  # noqa: E402
    AssetPathEntry,
    ColorSequenceEntry,
    EditorCallbacks,
    IconEntry,
    ListEntry,
    MacroEntry,
    PVEntry,
    WidgetRefPicker,
    create_editor,
)
from gtkdm.editor.inspector.icons import IconSelector, get_icon_store  # noqa: E402
from gtkdm.editor.inspector.view import PropertyRow, introspect_properties  # noqa: E402
from gtkdm.editor.model import Document, EDITOR_CSS_CLASSES, SELECTED_CSS_CLASS  # noqa: E402
from gtkdm.editor.widgets.editors.gallery import CORE_GTK_PALETTE, GTKDM_PALETTE  # noqa: E402
from gtkdm.editor.widgets.mimic import MimicType  # noqa: E402
from gtkdm.editor.widgets.window import Root  # noqa: E402
from tests.gtk.harness import GtkTestCase  # noqa: E402


class _NonContiguousEnum(GObject.GEnum):
    """Test GEnum with non-zero and non-contiguous integer values."""

    __gtype_name__ = 'GtkdmTestNonContiguousEnum'
    ALPHA = 10
    BETA = 25
    GAMMA = 99


class _SampleFlags(GObject.GFlags):
    """Test GFlags for verifying ``PropertyKind.FLAGS`` checkbox editor."""

    __gtype_name__ = 'GtkdmTestSampleFlags'
    NONE = 0
    READ = 1
    WRITE = 2
    EXEC = 4


class _SyntheticTestWidget(Gtk.Box):
    """Synthetic GTK widget exposing non-contiguous enum, flags, unbounded double, and unichar."""

    __gtype_name__ = 'GtkdmSyntheticInspectorWidget'

    mode = GObject.Property(type=_NonContiguousEnum, default=_NonContiguousEnum.BETA)
    perms = GObject.Property(type=_SampleFlags, default=_SampleFlags.NONE)
    unbounded = GObject.Property(
        type=float,
        minimum=-1.7976931348623157e308,
        maximum=1.7976931348623157e308,
        default=0.0,
    )
    marker = GObject.Property(type=str, default='')


def _find_property_row(rows: list[PropertyRow], prop_name: str) -> PropertyRow | None:
    """Locate a leaf :class:`PropertyRow` by hyphenated property name."""
    for row in rows:
        if row.is_group:
            found = _find_property_row(row.children, prop_name)
            if found is not None:
                return found
        elif row.descriptor is not None and row.descriptor.name == prop_name:
            return row
    return None


def _iter_table_rows(table) -> list[PropertyRow]:
    """Return all top-level rows from an internal ``_InspectorTable``."""
    return [table.raw_store.get_item(i) for i in range(table.raw_store.get_n_items())]


class TestPropertyInspectorLifecycle(GtkTestCase):
    """Verify deterministic ``ColumnView`` teardown, zero leaks, and popover unparenting."""

    def setUp(self) -> None:
        super().setUp()
        Adw.init()
        set_channel_factory(NoOpChannel)

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def _make_mounted_inspector(
        self,
        *,
        on_mutation=None,
        debounce_ms: int = 400,
    ) -> tuple[PropertyInspector, Gtk.Box]:
        """Build and mount a real window hosting ``PropertyInspector``."""
        prop_view = Gtk.ColumnView()
        layout_view = Gtk.ColumnView()
        obj_id = Adw.EntryRow(title='Object ID')

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        id_list = Gtk.ListBox()
        id_list.append(obj_id)
        sc1 = Gtk.ScrolledWindow(vexpand=True, min_content_height=200)
        sc1.set_child(prop_view)
        sc2 = Gtk.ScrolledWindow(vexpand=True, min_content_height=100)
        sc2.set_child(layout_view)
        box.append(id_list)
        box.append(sc1)
        box.append(sc2)
        self.mount_widget(box)

        inspector = PropertyInspector(
            prop_view,
            layout_view,
            obj_id,
            on_mutation=on_mutation,
            debounce_ms=debounce_ms,
        )
        return inspector, box

    def test_column_view_20_cycle_bind_unbind_has_zero_leaks_and_single_command(self) -> None:
        """Cycling ``inspect(A) -> inspect(B) -> clear()`` 20+ times leaks zero handlers or cleanups."""
        inspector, _ = self._make_mounted_inspector()
        doc = Document.new_empty()
        layout_item = doc.root.children[0]
        item_a = doc.add_child(layout_item.uuid, 'GtkLabel', obj_id='lbl_a')
        item_b = doc.add_child(layout_item.uuid, 'GtkButton', obj_id='btn_b')
        widget_a = Gtk.Label(label='Alpha')
        widget_b = Gtk.Button(label='Beta')

        for _ in range(20):
            inspector.inspect(doc, item_a, widget_a)
            self.pump_events()
            inspector.inspect(doc, item_b, widget_b)
            self.pump_events()
            inspector.clear()
            self.pump_events()
            self.assertEqual(len(inspector._cell_cleanups), 0)
            self.assertEqual(len(inspector._name_cleanups), 0)

        # Re-inspect A and commit one edit -> exactly 1 command pushed (no duplicate handlers)
        inspector.inspect(doc, item_a, widget_a)
        self.pump_events()
        row = _find_property_row(_iter_table_rows(inspector._property_table), 'label')
        assert row is not None
        self.assertTrue(row.is_default)

        before_cmds = len(doc.commands._undo)
        inspector._commit_row(row, 'Edited')
        self.assertEqual(len(doc.commands._undo) - before_cmds, 1)
        self.assertFalse(row.is_default)
        self.assertEqual(item_a.properties.get('label'), 'Edited')
        self.assertEqual(widget_a.get_label(), 'Edited')

        # Resetting back to default restores is_default == True
        inspector._commit_row(row, '')
        self.assertTrue(row.is_default)
        self.assertNotIn('label', item_a.properties)

        inspector.clear()
        self.pump_events()
        self.assertEqual(len(inspector._cell_cleanups), 0)
        self.assertEqual(len(inspector._name_cleanups), 0)

    def test_icon_selector_and_flags_popovers_unparent_on_close_and_unbind(self) -> None:
        """``IconSelector`` and ``FLAGS`` popovers report ``get_parent() is None`` after close/unbind."""
        # IconSelector lazy store + unparent on closed
        entry = IconEntry(text='document-open-symbolic')
        self.mount_widget(entry)
        entry.emit('icon-press', Gtk.EntryIconPosition.SECONDARY)
        self.pump_events()
        pop = entry.active_popover
        self.assertIsInstance(pop, IconSelector)
        assert pop is not None
        self.assertIsNotNone(pop.get_parent())
        pop.popdown()
        self.pump_events()
        self.assertIsNone(pop.get_parent())

        # Empty fallback when display is None
        empty_store = get_icon_store(None)
        self.assertEqual(empty_store.get_n_items(), 0)

        # FLAGS popover unparents cleanly on editor cleanup (ColumnView unbind)
        doc = Document.new_empty()
        layout_item = doc.root.children[0]
        syn_item = doc.add_child(layout_item.uuid, 'GtkBox', obj_id='syn1')
        syn_widget = _SyntheticTestWidget()
        rows = introspect_properties(syn_widget, syn_item, group=False)
        flags_row = _find_property_row(rows, 'perms')
        assert flags_row is not None
        self.assertEqual(flags_row.descriptor.kind, PropertyKind.FLAGS)

        committed: list[list[str]] = []
        cb = EditorCallbacks(
            on_commit=lambda v: (committed.append(v), None)[1],
            on_preview=lambda _v: None,
            on_revert=lambda: 0,
            on_flush=lambda: None,
        )
        btn, cleanup = create_editor(flags_row, cb)
        self.assertIsInstance(btn, Gtk.MenuButton)
        assert isinstance(btn, Gtk.MenuButton)
        self.assertEqual(btn.get_label(), '(none)')
        popover = btn.get_popover()
        self.assertIsNotNone(popover)
        assert popover is not None
        cleanup()
        self.assertIsNone(btn.get_popover())
        self.assertIsNone(popover.get_parent())


class TestPropertyInspectorEditorsAndUndo(GtkTestCase):
    """Verify all 13 ``PropertyKind`` editors, debounce/flush, MimicType, and 35-widget sweep."""

    def setUp(self) -> None:
        super().setUp()
        Adw.init()
        set_channel_factory(NoOpChannel)

    def tearDown(self) -> None:
        reset_channel_factory()
        super().tearDown()

    def _make_inspector(self, *, debounce_ms: int = 400):
        mutations: list[MutationKind] = []
        inspector = PropertyInspector(
            Gtk.ColumnView(),
            Gtk.ColumnView(),
            Adw.EntryRow(title='Object ID'),
            on_mutation=mutations.append,
            debounce_ms=debounce_ms,
        )
        return inspector, mutations

    def test_enum_non_contiguous_and_unmatched_initial_value_connects_signal(self) -> None:
        """0-based ``ENUM`` dropdown handles non-contiguous values and ``INVALID_LIST_POSITION``."""
        inspector, mutations = self._make_inspector()
        doc = Document.new_empty()
        layout_item = doc.root.children[0]
        syn_item = doc.add_child(layout_item.uuid, 'GtkBox', obj_id='syn_enum')
        syn_widget = _SyntheticTestWidget()

        inspector.inspect(doc, syn_item, syn_widget)
        row = _find_property_row(_iter_table_rows(inspector._property_table), 'mode')
        assert row is not None
        self.assertEqual(row.descriptor.kind, PropertyKind.ENUM)

        # Simulate unmatched initial value (INVALID_LIST_POSITION) -> signal must STILL connect
        row.value = 999
        cb = inspector._make_row_callbacks(row)
        dropdown, cleanup = create_editor(row, cb)
        self.assertIsInstance(dropdown, Gtk.DropDown)
        assert isinstance(dropdown, Gtk.DropDown)
        # Initial unmatched value must not push a spurious command
        self.assertNotIn('mode', syn_item.properties)

        # Selecting index 2 (GAMMA, value=99) commits canonical nick 'gamma'
        dropdown.set_selected(2)
        self.assertEqual(syn_item.properties.get('mode'), 'gamma')
        self.assertEqual(mutations[-1], MutationKind.IN_PLACE)

        # Undo -> redo
        doc.commands.undo()
        self.assertNotIn('mode', syn_item.properties)
        doc.commands.redo()
        self.assertEqual(syn_item.properties.get('mode'), 'gamma')
        cleanup()

    def test_flags_commit_undo_redo(self) -> None:
        """``FLAGS`` checkboxes commit ``|``-joined nicks and update button label."""
        inspector, mutations = self._make_inspector()
        doc = Document.new_empty()
        layout_item = doc.root.children[0]
        syn_item = doc.add_child(layout_item.uuid, 'GtkBox', obj_id='syn_flags')
        syn_widget = _SyntheticTestWidget()

        inspector.inspect(doc, syn_item, syn_widget)
        row = _find_property_row(_iter_table_rows(inspector._property_table), 'perms')
        assert row is not None
        cb = inspector._make_row_callbacks(row)
        btn, cleanup = create_editor(row, cb)
        assert isinstance(btn, Gtk.MenuButton)
        box = btn.get_popover().get_child()
        checks = list(box.observe_children())
        checks[0].set_active(True)
        checks[2].set_active(True)
        self.assertEqual(btn.get_label(), 'read|exec')
        self.assertEqual(syn_item.properties.get('perms'), 'read|exec')
        self.assertEqual(mutations[-1], MutationKind.IN_PLACE)

        doc.commands.undo()
        self.assertEqual(syn_item.properties.get('perms'), 'read')
        doc.commands.redo()
        self.assertEqual(syn_item.properties.get('perms'), 'read|exec')
        cleanup()

    def test_scalar_rgba_css_transform_epics_widget_ref_and_readonly_matrix(self) -> None:
        """All remaining ``PropertyKind`` editors route through ``Document.commands`` with undo/redo."""
        from gtkdm import widgets as gtkdm_widgets

        inspector, mutations = self._make_inspector()
        doc = Document.new_empty()
        layout_item = doc.root.children[0]

        # 1. SCALAR bool (Switch) + CSS_CLASSES (ListEntry) + READONLY (GtkLabel::attributes)
        lbl_item = doc.add_child(layout_item.uuid, 'GtkLabel', obj_id='lbl1')
        lbl_widget = Gtk.Label(label='Init')
        lbl_widget.add_css_class(SELECTED_CSS_CLASS)
        inspector.inspect(doc, lbl_item, lbl_widget)
        rows = _iter_table_rows(inspector._property_table)

        vis_row = _find_property_row(rows, 'visible')
        assert vis_row is not None
        sw, sw_clean = create_editor(vis_row, inspector._make_row_callbacks(vis_row))
        assert isinstance(sw, Gtk.Switch)
        sw.set_active(False)
        self.assertEqual(lbl_item.properties.get('visible'), 'false')
        self.assertFalse(lbl_widget.get_visible())
        doc.commands.undo()
        self.assertNotIn('visible', lbl_item.properties)
        doc.commands.redo()
        self.assertEqual(lbl_item.properties.get('visible'), 'false')
        sw_clean()

        css_row = _find_property_row(rows, 'css-classes')
        assert css_row is not None
        css_entry, css_clean = create_editor(css_row, inspector._make_row_callbacks(css_row))
        self.assertIsInstance(css_entry, ListEntry)
        css_entry.set_text('heading, design-selected, accent')
        css_entry.emit('activate')
        self.assertEqual(lbl_item.styles, ['heading', 'accent'])
        # Preserves live editor CSS class on canvas widget!
        self.assertTrue(lbl_widget.has_css_class(SELECTED_CSS_CLASS))
        self.assertTrue(lbl_widget.has_css_class('heading'))
        doc.commands.undo()
        self.assertEqual(lbl_item.styles, [])
        css_clean()

        ro_row = _find_property_row(rows, 'attributes')
        assert ro_row is not None
        self.assertEqual(ro_row.descriptor.kind, PropertyKind.READONLY)
        ro_w, ro_clean = create_editor(ro_row, inspector._make_row_callbacks(ro_row))
        self.assertIsInstance(ro_w, Gtk.Label)
        self.assertTrue(ro_w.has_css_class('dim-label'))
        ro_clean()

        # 2. TRANSFORM on GtkFixedLayoutChild (valid commit + invalid blocked with .error)
        fixed = Gtk.Fixed()
        fixed_child = Gtk.Label(label='Moved')
        fixed.put(fixed_child, 10, 20)
        inspector.inspect(doc, lbl_item, fixed_child)
        layout_rows = _iter_table_rows(inspector._layout_table)
        xf_row = _find_property_row(layout_rows, 'transform')
        assert xf_row is not None
        self.assertEqual(xf_row.descriptor.kind, PropertyKind.TRANSFORM)
        xf_entry, xf_clean = create_editor(xf_row, inspector._make_row_callbacks(xf_row))
        assert isinstance(xf_entry, Gtk.Entry)

        # Invalid transform blocked with .error
        before = len(doc.commands._undo)
        xf_entry.set_text('not_a_valid_transform(??)')
        xf_entry.emit('activate')
        self.assertTrue(xf_entry.has_css_class('error'))
        self.assertEqual(len(doc.commands._undo), before)

        # Valid transform commits & updates layout_child
        xf_entry.set_text('translate(40, 80)')
        xf_entry.emit('activate')
        self.assertFalse(xf_entry.has_css_class('error'))
        self.assertEqual(lbl_item.layout.get('transform'), 'translate(40, 80)')
        doc.commands.undo()
        self.assertNotIn('transform', lbl_item.layout)
        xf_clean()

        # 3. RGBA on TextLabel (widgets with 'colors' do not expose 'color')
        tlabel_item = doc.add_child(layout_item.uuid, 'TextLabel', obj_id='tl_rgba')
        tlabel_w = gtkdm_widgets.TextLabel()
        inspector.inspect(doc, tlabel_item, tlabel_w)
        color_row = _find_property_row(_iter_table_rows(inspector._property_table), 'color')
        assert color_row is not None
        self.assertEqual(color_row.descriptor.kind, PropertyKind.RGBA)
        cbtn, cclean = create_editor(color_row, inspector._make_row_callbacks(color_row))
        assert isinstance(cbtn, Gtk.ColorDialogButton)
        new_rgba = Gdk.RGBA()
        new_rgba.parse('rgb(10, 20, 30)')
        cbtn.set_rgba(new_rgba)
        self.assertEqual(tlabel_item.properties.get('color'), new_rgba.to_string())
        doc.commands.undo()
        self.assertNotIn('color', tlabel_item.properties)
        cclean()

        for cls_name, cls in (
            ('TextMonitor', gtkdm_widgets.TextMonitor),
            ('ArrayMonitor', gtkdm_widgets.ArrayMonitor),
            ('TextPanel', gtkdm_widgets.TextPanel),
            ('LineMonitor', gtkdm_widgets.LineMonitor),
            ('TextEntryMonitor', gtkdm_widgets.TextEntryMonitor),
        ):
            item = doc.add_child(layout_item.uuid, cls_name, obj_id=f'no_color_{cls_name.lower()}')
            inspector.inspect(doc, item, cls())
            rows = _iter_table_rows(inspector._property_table)
            self.assertIsNotNone(_find_property_row(rows, 'colors'), msg=cls_name)
            self.assertIsNone(_find_property_row(rows, 'color'), msg=cls_name)

        # 4. PV, MACRO (non-blocking .error still commits), ASSET, WIDGET_REF -> REBUILD
        db_item = doc.add_child(layout_item.uuid, 'DisplayButton', obj_id='db1')
        db_w = gtkdm_widgets.DisplayButton()
        inspector.inspect(doc, db_item, db_w)
        db_rows = _iter_table_rows(inspector._property_table)

        macro_row = _find_property_row(db_rows, 'macros')
        assert macro_row is not None
        me, me_clean = create_editor(macro_row, inspector._make_row_callbacks(macro_row))
        self.assertIsInstance(me, MacroEntry)
        me.set_text('partial_not_yet_kv')
        self.assertTrue(me.has_css_class('error'))
        me.emit('activate')
        self.assertEqual(db_item.properties.get('macros'), 'partial_not_yet_kv')
        me_clean()

        disp_row = _find_property_row(db_rows, 'display')
        assert disp_row is not None
        ae, ae_clean = create_editor(disp_row, inspector._make_row_callbacks(disp_row))
        self.assertIsInstance(ae, AssetPathEntry)
        ae.entry.set_text('examples/simple.ui')
        ae.entry.emit('activate')
        self.assertEqual(db_item.properties.get('display'), 'examples/simple.ui')
        ae_clean()

        frame_item = doc.add_child(layout_item.uuid, 'DisplayFrame', obj_id='target_frame')
        frame_row = _find_property_row(db_rows, 'frame')
        assert frame_row is not None
        self.assertEqual(frame_row.descriptor.kind, PropertyKind.WIDGET_REF)
        fe, fe_clean = create_editor(frame_row, inspector._make_row_callbacks(frame_row))
        self.assertIsInstance(fe, WidgetRefPicker)
        assert fe.ref_context is not None
        fe.ref_context.on_commit_single(frame_item.uuid)
        self.assertEqual(db_item.properties.get('frame'), 'target_frame')
        self.assertEqual(mutations[-1], MutationKind.REBUILD)
        fe.refresh_summary()
        self.assertEqual(fe.summary_label.get_text(), 'target_frame')
        self.assertTrue(fe.clear_btn.get_sensitive())
        fe_clean()

        # 5. PVEntry + ColorSequenceEntry + Diagram::pixbuf -> IN_PLACE
        ind_item = doc.add_child(layout_item.uuid, 'Indicator', obj_id='ind1')
        ind_w = gtkdm_widgets.Indicator()
        inspector.inspect(doc, ind_item, ind_w)
        ind_rows = _iter_table_rows(inspector._property_table)
        ch_row = _find_property_row(ind_rows, 'channel')
        col_row = _find_property_row(ind_rows, 'colors')
        assert ch_row is not None and col_row is not None
        pve, pve_clean = create_editor(ch_row, inspector._make_row_callbacks(ch_row))
        self.assertIsInstance(pve, PVEntry)
        pve.set_text('{P}:VAL')
        pve.emit('activate')
        self.assertEqual(ind_item.properties.get('channel'), '{P}:VAL')
        pve_clean()

        cse, cse_clean = create_editor(col_row, inspector._make_row_callbacks(col_row))
        self.assertIsInstance(cse, ColorSequenceEntry)
        cse.entry.set_text('GOR')
        cse.entry.emit('activate')
        self.assertEqual(ind_item.properties.get('colors'), 'GOR')
        cse_clean()

        diag_item = doc.add_child(layout_item.uuid, 'Diagram', obj_id='diag1')
        diag_w = gtkdm_widgets.Diagram()
        inspector.inspect(doc, diag_item, diag_w)
        pix_row = _find_property_row(_iter_table_rows(inspector._property_table), 'pixbuf')
        assert pix_row is not None
        self.assertEqual(pix_row.descriptor.kind, PropertyKind.ASSET)
        pe, pe_clean = create_editor(pix_row, inspector._make_row_callbacks(pix_row))
        self.assertIsInstance(pe, AssetPathEntry)
        pe.entry.set_text('beamline.svg')
        pe.entry.emit('activate')
        self.assertEqual(diag_item.properties.get('pixbuf'), 'beamline.svg')
        self.assertEqual(diag_w.pixbuf, 'beamline.svg')
        self.assertEqual(mutations[-1], MutationKind.IN_PLACE)
        pe_clean()

        # 6. ICON + UNICHAR
        btn_item = doc.add_child(layout_item.uuid, 'GtkButton', obj_id='btn_icon')
        btn_w = Gtk.Button()
        inspector.inspect(doc, btn_item, btn_w)
        icon_row = _find_property_row(_iter_table_rows(inspector._property_table), 'icon-name')
        assert icon_row is not None
        self.assertEqual(icon_row.descriptor.kind, PropertyKind.ICON)
        ie, ie_clean = create_editor(icon_row, inspector._make_row_callbacks(icon_row))
        self.assertIsInstance(ie, IconEntry)
        ie._on_icon_chosen('document-save-symbolic')
        self.assertEqual(btn_item.properties.get('icon-name'), 'document-save-symbolic')
        ie_clean()

        ent_item = doc.add_child(layout_item.uuid, 'GtkEntry', obj_id='ent_uni')
        ent_w = Gtk.Entry()
        inspector.inspect(doc, ent_item, ent_w)
        uni_row = _find_property_row(_iter_table_rows(inspector._property_table), 'invisible-char')
        assert uni_row is not None
        ue, ue_clean = create_editor(uni_row, inspector._make_row_callbacks(uni_row))
        assert isinstance(ue, Gtk.Entry)
        self.assertEqual(ue.get_max_length(), 1)
        ue.set_text('#')
        ue.emit('activate')
        self.assertEqual(ent_item.properties.get('invisible-char'), '#')
        ue_clean()

    def test_spin_button_live_preview_debounce_flush_and_clear(self) -> None:
        """``SpinButton`` previews live, debounces into 1 command, flushes, and cancels on ``clear()``."""
        inspector, _ = self._make_inspector(debounce_ms=25)
        doc = Document.new_empty()
        layout_item = doc.root.children[0]
        box_item = doc.add_child(layout_item.uuid, 'GtkBox', obj_id='box1')
        box_w = Gtk.Box()

        inspector.inspect(doc, box_item, box_w)
        sp_row = _find_property_row(_iter_table_rows(inspector._property_table), 'spacing')
        assert sp_row is not None
        spin, cleanup = create_editor(sp_row, inspector._make_row_callbacks(sp_row))
        assert isinstance(spin, Gtk.SpinButton)

        # Rapid changes patch live canvas immediately, 0 commands before flush/expiry
        before = len(doc.commands._undo)
        spin.set_value(4)
        spin.set_value(8)
        spin.set_value(12)
        self.assertEqual(box_w.get_spacing(), 12)
        self.assertEqual(len(doc.commands._undo), before)

        # flush() pushes exactly 1 command with final value
        inspector.flush()
        self.assertEqual(len(doc.commands._undo), before + 1)
        self.assertEqual(box_item.properties.get('spacing'), '12')

        # Timer expiry pushes exactly 1 command
        spin.set_value(20)
        deadline = time.monotonic() + 0.3
        ctx = GLib.MainContext.default()
        while time.monotonic() < deadline and box_item.properties.get('spacing') != '20':
            ctx.iteration(False)
            time.sleep(0.005)
        self.assertEqual(box_item.properties.get('spacing'), '20')
        self.assertEqual(len(doc.commands._undo), before + 2)

        # clear() cancels pending timer without committing
        spin.set_value(30)
        inspector.clear()
        time.sleep(0.04)
        self.pump_events()
        self.assertEqual(box_item.properties.get('spacing'), '20')
        self.assertEqual(len(doc.commands._undo), before + 2)
        cleanup()

    def test_mimic_type_preserves_window_gravity_and_default_size_bounds(self) -> None:
        """``MimicType`` forwards ``GtkWindow::gravity`` and ``default-width``/``default-height`` bounds."""
        mimic_cls = MimicType.create('MimicGtkWindow', 'GtkWindow', Root)
        mimic = mimic_cls(type_name='GtkWindow')
        doc = Document.new_empty()
        rows = introspect_properties(mimic, doc.root, group=True)

        grav = _find_property_row(rows, 'gravity')
        self.assertIsNotNone(grav)
        assert grav is not None
        self.assertEqual(grav.descriptor.kind, PropertyKind.ENUM)

        dw = _find_property_row(rows, 'default-width')
        dh = _find_property_row(rows, 'default-height')
        assert dw is not None and dh is not None
        self.assertEqual(dw.descriptor.minimum, -1)
        self.assertEqual(dh.descriptor.minimum, -1)

        # Editor-internal Root props are excluded
        self.assertIsNone(_find_property_row(rows, 'template'))
        self.assertIsNone(_find_property_row(rows, 'type-name'))

    def test_35_gtkdm_widgets_and_core_containers_inspect_smoke_sweep(self) -> None:
        """All 35 GtkDM widgets + core GTK 4 containers inspect and build editors without error."""
        from gtkdm import widgets as gtkdm_widgets

        inspector, _ = self._make_inspector()
        doc = Document.new_empty()
        layout_item = doc.root.children[0]

        gtkdm_names = [name for group in GTKDM_PALETTE.values() for name in group]
        self.assertEqual(len(gtkdm_names), 35)

        for name in gtkdm_names:
            with self.subTest(widget=name):
                cls = getattr(gtkdm_widgets, name)
                w = cls()
                item = doc.add_child(layout_item.uuid, name)
                inspector.inspect(doc, item, w)
                rows = _iter_table_rows(inspector._property_table)
                self.assertGreater(len(rows), 0)
                # Instantiate every editor in the most-derived group to catch calc_digits / getter bugs
                for leaf in rows[0].children:
                    editor, cleanup = create_editor(leaf, inspector._make_row_callbacks(leaf))
                    self.assertIsInstance(editor, Gtk.Widget)
                    cleanup()

        for gtk_name in CORE_GTK_PALETTE:
            if gtk_name == 'Window':
                continue
            with self.subTest(widget=f'Gtk.{gtk_name}'):
                cls = getattr(Gtk, gtk_name)
                w = cls()
                item = doc.add_child(layout_item.uuid, f'Gtk{gtk_name}')
                inspector.inspect(doc, item, w)
                rows = _iter_table_rows(inspector._property_table)
                self.assertGreater(len(rows), 0)

    def test_synthetic_position_row_reorders_box_children_without_layout_xml(self) -> None:
        """Children of ``GtkBox`` get a synthetic ``position`` Layout row backed by ``ReparentWidgetCommand``."""
        inspector, mutations = self._make_inspector()
        doc = Document.new_empty(child_class='GtkBox')
        box_item = doc.root.children[0]
        a = doc.add_child(box_item.uuid, 'GtkLabel', properties={'label': 'A'}, obj_id='lbl_a')
        b = doc.add_child(box_item.uuid, 'GtkLabel', properties={'label': 'B'}, obj_id='lbl_b')
        c = doc.add_child(box_item.uuid, 'GtkLabel', properties={'label': 'C'}, obj_id='lbl_c')

        box = Gtk.Box()
        wa, wb, wc = Gtk.Label(label='A'), Gtk.Label(label='B'), Gtk.Label(label='C')
        box.append(wa)
        box.append(wb)
        box.append(wc)

        # Inspect first child: synthetic position row exists with bounds [0, 2]
        inspector.inspect(doc, a, wa)
        layout_rows = _iter_table_rows(inspector._layout_table)
        pos_row = _find_property_row(layout_rows, 'position')
        self.assertIsNotNone(pos_row)
        assert pos_row is not None
        self.assertEqual(pos_row.value, 0)
        self.assertEqual(pos_row.descriptor.minimum, 0)
        self.assertEqual(pos_row.descriptor.maximum, 2)

        # No-op commit at current position pushes no command
        before_cmds = len(doc.commands._undo)
        inspector._commit_row(pos_row, 0)
        self.assertEqual(len(doc.commands._undo), before_cmds)
        self.assertEqual(mutations, [])

        # Commit move to position 2 -> reorders children, emits REBUILD, writes nothing to item.layout
        inspector._commit_row(pos_row, 2)
        self.assertEqual(len(doc.commands._undo), before_cmds + 1)
        self.assertEqual(mutations, [MutationKind.REBUILD])
        self.assertEqual([child.id for child in box_item.children], ['lbl_b', 'lbl_c', 'lbl_a'])
        self.assertEqual(a.layout, {})
        self.assertNotIn('name="position"', doc.to_xml_string())

        # Undo restores order
        doc.commands.undo()
        self.assertEqual([child.id for child in box_item.children], ['lbl_a', 'lbl_b', 'lbl_c'])

        # Non-ordered container (Layout) does not expose synthetic position row
        layout_doc = Document.new_empty(child_class='Layout')
        lay = layout_doc.root.children[0]
        child_item = layout_doc.add_child(lay.uuid, 'GtkLabel', obj_id='in_layout')
        inspector.inspect(layout_doc, child_item, Gtk.Label())
        self.assertIsNone(_find_property_row(_iter_table_rows(inspector._layout_table), 'position'))

    def test_editor_slot_group_for_box_and_grid_is_non_undoable_and_clamped(self) -> None:
        """``GtkBox`` and ``GtkGrid`` expose top ``Editor`` slot controls that rebuild without undo commands."""
        inspector, mutations = self._make_inspector()

        # GtkBox -> top Editor group with 'slots'
        box_doc = Document.new_empty(child_class='GtkBox')
        box_item = box_doc.root.children[0]
        box_doc.add_child(box_item.uuid, 'GtkLabel')
        box_doc.add_child(box_item.uuid, 'GtkLabel')
        inspector.inspect(box_doc, box_item, Gtk.Box())

        prop_groups = _iter_table_rows(inspector._property_table)
        self.assertEqual(prop_groups[0].group_name, 'Editor')
        slots_row = _find_property_row(prop_groups, 'slots')
        assert slots_row is not None
        self.assertEqual(slots_row.value, 3)
        self.assertEqual(slots_row.descriptor.minimum, 2)

        # Updating slots mutates transient state, triggers REBUILD, and pushes 0 undo commands
        inspector._commit_row(slots_row, 5)
        self.assertEqual(box_doc.get_linear_slots(box_item.uuid), 5)
        self.assertEqual(len(box_doc.commands._undo), 0)
        self.assertEqual(mutations, [MutationKind.REBUILD])

        # Shrinking below occupied count clamps to 2
        inspector._commit_row(slots_row, 1)
        self.assertEqual(box_doc.get_linear_slots(box_item.uuid), 2)
        self.assertEqual(slots_row.value, 2)

        # GtkGrid -> top Editor group with 'columns' and 'rows'
        mutations.clear()
        grid_doc = Document.new_empty(child_class='GtkGrid')
        grid_item = grid_doc.root.children[0]
        grid_doc.add_child(grid_item.uuid, 'GtkLabel', layout={'column': '1', 'row': '0'})
        inspector.inspect(grid_doc, grid_item, Gtk.Grid())

        grid_groups = _iter_table_rows(inspector._property_table)
        self.assertEqual(grid_groups[0].group_name, 'Editor')
        cols_row = _find_property_row(grid_groups, 'columns')
        rows_row = _find_property_row(grid_groups, 'rows')
        assert cols_row is not None and rows_row is not None
        self.assertEqual(cols_row.descriptor.minimum, 2)
        self.assertEqual(rows_row.descriptor.minimum, 1)

        inspector._commit_row(rows_row, 4)
        self.assertEqual(grid_doc.get_grid_dimensions(grid_item.uuid), (3, 4))
        self.assertEqual(len(grid_doc.commands._undo), 0)
        self.assertEqual(mutations, [MutationKind.REBUILD])

        # Layout (free-positioned) has no Editor group
        lay_doc = Document.new_empty(child_class='Layout')
        inspector.inspect(lay_doc, lay_doc.root.children[0], Gtk.Fixed())
        self.assertNotEqual(_iter_table_rows(inspector._property_table)[0].group_name, 'Editor')

    def test_default_group_expansion_only_expands_editor_and_immediate_widget(self) -> None:
        """Only ``Editor`` and the immediate widget group start expanded; ancestor groups start collapsed."""
        from gtkdm import widgets as gtkdm_widgets

        inspector, _ = self._make_inspector()
        table = inspector._property_table

        def _group_expansion() -> list[tuple[str, bool]]:
            return [
                (
                    table.raw_store.get_item(i).group_name,
                    table.tree_model.get_child_row(i).get_expanded(),
                )
                for i in range(table.raw_store.get_n_items())
            ]

        # 1. Container with Editor group (GtkBox): Editor + Gtk.Box expanded, Gtk.Widget collapsed
        box_doc = Document.new_empty(child_class='GtkBox')
        inspector.inspect(box_doc, box_doc.root.children[0], Gtk.Box())
        self.assertEqual(
            _group_expansion(),
            [('Editor', True), ('Gtk.Box', True), ('Gtk.Widget', False)],
        )

        # 2. Container with Editor group (GtkGrid): Editor + Gtk.Grid expanded, Gtk.Widget collapsed
        grid_doc = Document.new_empty(child_class='GtkGrid')
        inspector.inspect(grid_doc, grid_doc.root.children[0], Gtk.Grid())
        self.assertEqual(
            _group_expansion(),
            [('Editor', True), ('Gtk.Grid', True), ('Gtk.Widget', False)],
        )

        # 3. Deep GtkDM subclass without Editor group: only immediate class expanded
        doc = Document.new_empty()
        lay = doc.root.children[0]
        arr_item = doc.add_child(lay.uuid, 'ArrayMonitor', obj_id='arr1')
        inspector.inspect(doc, arr_item, gtkdm_widgets.ArrayMonitor())
        self.assertEqual(
            _group_expansion(),
            [
                ('widgets.ArrayMonitor', True),
                ('widgets.TextMonitor', False),
                ('Gtk.Widget', False),
            ],
        )

        # Collapsed ancestor group can still be expanded on demand
        widget_tree_row = table.tree_model.get_child_row(2)
        assert widget_tree_row is not None
        before_visible = table.tree_model.get_n_items()
        widget_tree_row.set_expanded(True)
        self.assertTrue(widget_tree_row.get_expanded())
        self.assertGreater(table.tree_model.get_n_items(), before_visible)

    def test_inspect_non_widget_gobjects(self) -> None:
        """``PropertyInspector`` inspects non-widget ``GObject``s without calling ``Gtk.Widget`` methods."""
        xml = """<?xml version="1.0" encoding="UTF-8"?>
<interface>
  <requires lib="gtk" version="4.0"/>
  <object class="GtkAdjustment" id="adj1">
    <property name="lower">0</property>
    <property name="upper">100</property>
    <property name="value">25</property>
  </object>
  <object class="GtkSizeGroup" id="sg1">
    <property name="mode">horizontal</property>
  </object>
  <object class="GtkTextBuffer" id="buf1">
    <property name="text">hello</property>
  </object>
  <object class="GtkWindow">
    <child>
      <object class="GtkBox"/>
    </child>
  </object>
</interface>
"""
        doc = Document.from_xml_string(xml)
        from gtkdm.editor.projection import CanvasProjection

        proj = CanvasProjection.from_document(doc)
        inspector, _ = self._make_inspector()

        for obj_id, expected_prop in (('adj1', 'upper'), ('sg1', 'mode'), ('buf1', 'text')):
            item = doc.get_item_by_id(obj_id)
            assert item is not None
            live = proj.get_widget(item.uuid)
            assert live is not None
            inspector.inspect(doc, item, live)
            self.assertEqual(inspector.object_id.get_text(), obj_id)
            self.assertTrue(inspector.object_id.get_sensitive())
            row = _find_property_row(_iter_table_rows(inspector._property_table), expected_prop)
            self.assertIsNotNone(row, f'Expected property {expected_prop!r} for {obj_id}')
            self.assertEqual(_iter_table_rows(inspector._layout_table), [])


if __name__ == '__main__':
    unittest.main()
