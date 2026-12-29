"""GTK 4 standalone Strip Chart window, toolbar, legend, and configuration dialogs.

Thin UI shell delegating spec loading/saving, margin/cursor math, archival
export, and headless Matplotlib multi-axis management to :mod:`gtkdm.charts`.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Mapping

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, Pango

from matplotlib.backend_tools import Cursors
from matplotlib.backends.backend_gtk4 import NavigationToolbar2GTK4 as NavigationToolbar
from matplotlib.backends.backend_gtk4agg import FigureCanvasGTK4Agg as FigureCanvas

from . import charts, loader, version
from .gui import Column, ColumnType, Form, FormField, Table, Validator
from .theme import ThemeSwitcher
from .timeseries import StripSampler
from .utils import logger


def get_relative_path(path: str) -> str:
    """Get full path relative to the location of this module.

    :param path: Relative path under the ``gtkdm`` package directory.
    :returns: Absolute path string.
    """
    return str(Path(__file__).parent.joinpath(path))


PAUSE_ICONS = {
    False: 'media-playback-pause',
    True: 'media-playback-start',
}


class ChartToolbar(NavigationToolbar):
    """GTK 4 Matplotlib navigation toolbar extended with Strip Chart controls."""

    toolitems = (
        ('Open', 'Open Chart/Data', 'document-open', 'open_chart'),
        ('Save', 'Save the Chart', 'media-floppy', 'save_plot'),
        ('Archive', 'Save the Data', 'insert-object', 'save_data'),
        ('Image', 'Save an Image', 'insert-image', 'save_image'),
        (None, None, None, None),
        ('Home', 'Reset original view', 'view-refresh', 'reset_plot'),
        ('Back', 'Back to  previous view', 'go-previous', 'back'),
        ('Forward', 'Forward to next view', 'go-next', 'forward'),
        ('Pan', 'Pan axes with left mouse, zoom with right', 'preferences-system-privacy', 'pan'),
        ('Zoom', 'Zoom to rectangle', 'zoom-fit-best', 'zoom'),
        ('Stack', 'Stack Plots', 'open-menu-symbolic', 'stack'),
        ('Diverge', 'Zoom Out and Expand plots', 'zoom-in', 'scale_diverge'),
        ('Converge', 'Compress plots', 'zoom-out', 'scale_converge'),
        ('Pause', 'Pause Updates', 'media-playback-pause', 'pause'),
        (None, None, None, None),
        ('Configure', 'Configure The Chart', 'document-properties', 'configure'),
    )

    def __init__(self, canvas: FigureCanvas, window: ChartWindow) -> None:
        """Attach Strip Chart action buttons to ``canvas`` and ``window``.

        :param canvas: Matplotlib GTK 4 figure canvas.
        :param window: Owning :class:`ChartWindow`.
        """
        super().__init__(canvas)
        self.chart = window
        self.paused = False
        self.panning = False
        self.widgets: dict[str, Gtk.Widget] = {}
        self.scale = 1
        self.max_scale = 10

        for name, _tooltip, icon_base, _cb in self.toolitems:
            if name and name in self._gtk_ids:
                btn = self._gtk_ids[name]
                btn.set_icon_name(f'{icon_base}-symbolic')
                self.widgets[name] = btn

    def configure(self, btn) -> None:
        """Open the Strip Chart configuration dialog."""
        self.chart.configure()

    def pause(self, btn) -> None:
        """Toggle live plot updates and swap the pause/play icon."""
        self.paused = not self.paused
        icon_name = f'{PAUSE_ICONS[self.paused]}-symbolic'
        btn.set_icon_name(icon_name)
        self.chart.pause(self.paused)

    def pan(self, *args) -> None:
        """Toggle Matplotlib pan mode and update pointer cursor."""
        self.panning = not self.panning
        self.chart.set_cursor(Cursors.HAND if self.panning else None)
        super().pan(*args)

    def save_data(self, btn) -> None:
        """Open the archival data export dialog."""
        self.chart.save_data()

    def save_plot(self, btn) -> None:
        """Open the ``.plt`` specification save dialog."""
        self.chart.save_plot()

    def save_image(self, btn) -> None:
        """Open the PNG image export dialog."""
        self.chart.save_image()

    def reset_plot(self, btn) -> None:
        """Reset chart X/Y limits to their baseline specification."""
        self.chart.reset()

    def open_chart(self, btn) -> None:
        """Open a ``.plt`` or ``.stp`` specification file."""
        self.chart.open_chart()

    def scale_diverge(self, btn) -> None:
        """Increase standard-deviation auto-scale factor."""
        self.set_scale(min(self.scale + 1, self.max_scale))

    def scale_converge(self, btn) -> None:
        """Decrease standard-deviation auto-scale factor."""
        self.set_scale(max(self.scale - 1, 1))

    def stack(self, btn) -> None:
        """Apply waterfall skyline stacking to all traces."""
        self.chart.stack()

    def set_scale(self, scale: int = 1) -> None:
        """Set auto-scale deviation multiplier and update button sensitivity.

        :param scale: Deviation multiplier in ``[1, max_scale]``.
        """
        self.scale = scale
        self.widgets['Diverge'].set_sensitive(self.scale < self.max_scale)
        self.widgets['Converge'].set_sensitive(self.scale > 1)
        self.chart.auto_scale(self.scale)


class LegendItem(Gtk.Box):
    """Legend entry displaying a PV name/comment and live formatted value."""

    def __init__(
        self,
        name: str,
        color: str,
        units: str | None = None,
        comments: str = '',
        on_copy=None,
    ) -> None:
        """Initialize a legend row for a Strip Chart series.

        :param name: Process Variable name.
        :param color: Hex trace color.
        :param units: Optional engineering units suffix.
        :param comments: Optional human-readable label overriding ``name``.
        :param on_copy: Optional callback invoked on middle-click with ``name``.
        """
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.label = Gtk.Label(xalign=0.0, hexpand=True)
        self.value = Gtk.Label(xalign=1.0, hexpand=True)
        self.value.add_css_class('text-monitor')
        self.append(self.label)
        self.append(self.value)

        self.info: dict[str, Any] = {}
        self.set_info(name=name, color=color, units=units, comments=comments)
        self.selected = False

        gesture = Gtk.GestureClick()
        gesture.set_button(Gdk.BUTTON_MIDDLE)

        def _on_middle_click(_g, _n, _x, _y):
            if on_copy is not None:
                on_copy(self.name)
            else:
                cb = self.get_primary_clipboard()
                if cb is not None:
                    cb.set(self.name)

        gesture.connect('pressed', _on_middle_click)
        self.add_controller(gesture)
        self._copy_gesture = gesture

    def set_info(self, **kwargs) -> None:
        """Update legend label, tooltip, color, and unit metadata."""
        self.info.update(kwargs)
        color = self.info.get('color', '#000')
        name = self.info.get('name', '').strip()
        comments = (self.info.get('comments') or '').strip()
        text = name if not comments else comments
        self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.label.set_markup(f'<span color="{color}">{text}</span>')
        self.value.set_markup(f'<span color="{color}"><small><tt>nan</tt></small></span>')
        self.set_tooltip_markup(f'<small>{name}</small>')
        self.name = name

    def set_value(self, value: float) -> None:
        """Update the formatted numeric reading displayed in the legend."""
        units = self.info.get('units')
        color = self.info.get('color', '#000')
        suffix = '' if not units else f' {units}'
        self.value.set_markup(
            f'<span color="{color}"><small><tt>{value:g}{suffix}</tt></small></span>'
        )

    def select(self, state: bool) -> None:
        """Toggle the ``selected`` CSS class on the legend label."""
        self.selected = state
        if self.selected:
            self.label.add_css_class('selected')
        else:
            self.label.remove_css_class('selected')


class ChartConfigTable(Table):
    """Editable ``Gtk.ColumnView`` table for Strip Chart series rows."""

    Columns = {
        'name': Column(title='PV Name', type=ColumnType.TEXT, text='{}', expand=True, editable=True, min_width=200),
        'show': Column(title='👁', type=ColumnType.TOGGLE, text='', expand=False, editable=False),
        'color': Column(title='', type=ColumnType.COLOR, text='{}', expand=False, editable=True),
        'ymin': Column(title='Y-min', type=ColumnType.FLOAT, text='{:g}', expand=False, editable=True, min_width=75),
        'ymax': Column(title='Y-max', type=ColumnType.FLOAT, text='{:g}', expand=False, editable=True, min_width=75),
        'log': Column(title='Log', type=ColumnType.TOGGLE, text='', expand=False, editable=False),
        'units': Column(title='Units', type=ColumnType.TEXT, text='{}', expand=False, editable=True, min_width=75),
        'comments': Column(title='Comments', type=ColumnType.TEXT, text='{}', expand=True, editable=True, min_width=75),
    }


@Gtk.Template.from_file(get_relative_path('resources/chart-config.ui'))
class ChartConfig(Gtk.Window):
    """GTK 4 template window for editing Strip Chart options and series."""

    __gtype_name__ = 'ChartConfig'

    cancel_button = Gtk.Template.Child()
    apply_button = Gtk.Template.Child()
    add_entry = Gtk.Template.Child()
    add_button = Gtk.Template.Child()
    editor_view = Gtk.Template.Child()
    period_entry = Gtk.Template.Child()
    samples_entry = Gtk.Template.Child()
    sample_freq_spin = Gtk.Template.Child()
    refresh_freq_spin = Gtk.Template.Child()
    line_width_spin = Gtk.Template.Child()
    xgrid_toggle = Gtk.Template.Child()
    ygrid_toggle = Gtk.Template.Child()
    dark_toggle = Gtk.Template.Child()


class ConfigForm(Form):
    """Validated form wrapper binding :class:`ChartConfig` option widgets."""

    def __init__(self, form: ChartConfig) -> None:
        """Bind option entry/spin/toggle widgets to typed validators."""
        super().__init__(
            fields=(
                FormField('period', form.period_entry, Validator.Float(default=2, fmt='{:0.0f}')),
                FormField('samples', form.samples_entry, Validator.Int(lo=1, hi=65535, default=7200)),
                FormField('refresh_freq', form.refresh_freq_spin, Validator.Float(lo=0.1, hi=10, default=1.0)),
                FormField('sample_freq', form.sample_freq_spin, Validator.Float(lo=0.1, hi=10, default=1.0)),
                FormField('line_width', form.line_width_spin, Validator.Float(lo=0.25, hi=4, default=0.5)),
                FormField('x_grid', form.xgrid_toggle, Validator.Bool(default=True)),
                FormField('y_grid', form.ygrid_toggle, Validator.Bool(default=True)),
                FormField('dark', form.dark_toggle, Validator.Bool(default=False)),
            )
        )


class ChartWindow(Adw.ApplicationWindow):
    """Standalone Strip Chart window built on Libadwaita + Matplotlib GTK4Agg."""

    __gtype_name__ = 'ChartWindow'

    paused = GObject.Property(type=bool, default=False, nick='Pause Updates')
    line_width = GObject.Property(type=float, default=0.5, nick='Line Width')
    x_grid = GObject.Property(type=bool, default=False, nick='Show X-Grid Lines')
    y_grid = GObject.Property(type=bool, default=False, nick='Show Y-Grid Lines')
    dark = GObject.Property(type=bool, default=False, nick='Dark Mode')

    def __init__(self, title: str | None = None, *args, **kwargs) -> None:
        """Construct the Strip Chart window chrome, canvas, toolbar, and legend.

        :param title: Optional chart filename or label shown in the header bar.
        """
        super().__init__(*args, **kwargs)
        self.header = Adw.HeaderBar()
        self._window_title = Adw.WindowTitle(title='GtkDM Chart', subtitle=title or '')
        self.header.set_title_widget(self._window_title)

        self.menu_button = Gtk.MenuButton(
            icon_name='open-menu-symbolic',
            tooltip_text='Main Menu',
            primary=True,
        )
        self.header.pack_end(self.menu_button)

        for name, handler in (
            ('about', self.on_about),
            ('close', self.on_close),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect('activate', handler)
            self.add_action(action)

        menu = self._build_menu()
        self._popover = Gtk.PopoverMenu.new_from_model(menu)
        self.theme_switcher = ThemeSwitcher()
        self._popover.add_child(self.theme_switcher, 'theme_switcher')
        self._popover.set_autohide(True)
        self.menu_button.set_popover(self._popover)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        vbox.add_css_class('gtkdm')
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, hexpand=True, vexpand=True)

        self.controller = charts.StripChartController(dpi=80, marker_size=5.0)
        self.figure = self.controller.figure
        self.canvas = FigureCanvas(self.figure)
        self.canvas.set_size_request(650, 550)
        self.canvas.set_hexpand(True)
        self.canvas.set_vexpand(True)
        self.canvas.mpl_connect('motion_notify_event', self.on_cursor_motion)
        self.toolbar = ChartToolbar(self.canvas, self)

        self.legend = Gtk.ListBox()
        self.legend.add_css_class('chart-legend')
        self.legend.set_selection_mode(Gtk.SelectionMode.NONE)
        self.legend.set_size_request(200, -1)
        self.legend.connect('row-activated', self.on_legend_activated)

        hbox.append(self.canvas)
        hbox.append(self.legend)
        vbox.append(hbox)
        vbox.append(self.toolbar)

        toolbar_view = Adw.ToolbarView()
        toolbar_view.add_top_bar(self.header)
        toolbar_view.set_content(vbox)
        self.set_content(toolbar_view)
        self.hbox = hbox

        self.color_cycle = charts.DEFAULT_COLOR_CYCLE
        self.sampler: StripSampler | None = None
        self.labels: list[LegendItem] = []
        self.data_src: int | None = None

        self.settings = Gtk.Settings.get_default()
        self.bind_property(
            'dark',
            self.settings,
            'gtk_application_prefer_dark_theme',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE,
        )
        self.connect('unrealize', self._on_unrealize)

    @property
    def activated(self) -> bool:
        """Return ``True`` once the first live data frame has been rendered."""
        return self.controller.activated

    def _teardown_data(self) -> None:
        """Stop and close the active :class:`StripSampler` if present."""
        if self.sampler is not None:
            self.sampler.close()
            self.sampler = None
        self.data_src = None
        self.controller.activated = False

    def _on_unrealize(self, *_args) -> None:
        """Ensure sampler worker thread and channels are closed on unrealize."""
        self._teardown_data()

    def _build_file_dialog(self, title: str, filters=()) -> Gtk.FileDialog:
        """Create a GTK 4 :class:`Gtk.FileDialog` populated with ``filters``."""
        dialog = Gtk.FileDialog(title=title)
        if filters:
            store = Gio.ListStore.new(Gtk.FileFilter)
            for file_filter in filters:
                flt = Gtk.FileFilter()
                flt.set_name(file_filter['name'])
                if 'mime-type' in file_filter:
                    flt.add_mime_type(file_filter['mime-type'])
                if 'pattern' in file_filter:
                    flt.add_pattern(file_filter.get('pattern', '*.*'))
                elif 'patterns' in file_filter:
                    for pattern in file_filter['patterns']:
                        flt.add_pattern(pattern)
                store.append(flt)
            dialog.set_filters(store)
        return dialog

    def on_cursor_motion(self, event) -> None:
        """Delegate pointer motion to :attr:`controller` and toggle legend highlight."""
        x_data = self.sampler.x_data() if self.sampler is not None else None
        x_val = event.xdata if event.inaxes else None
        idx = self.controller.update_cursor(x_data, x_val)
        if idx is not None:
            self.legend.add_css_class('finding')
        else:
            self.legend.remove_css_class('finding')
        self.canvas.draw_idle()

    def on_legend_activated(self, listbox, row) -> None:
        """Select or toggle the active Y-axis and legend row highlight."""
        index = row.get_index()
        self.controller.select_y_axis(index)
        for i, label in enumerate(self.labels):
            label.select(i == index)
        self.canvas.draw_idle()

    def set_cursor(self, cursor: Cursors | None = None) -> None:
        """Set the Matplotlib canvas pointer cursor."""
        self.canvas.set_cursor(Cursors.POINTER if cursor is None else cursor)

    def pause(self, state: bool) -> None:
        """Pause or resume live trace updates."""
        self.props.paused = state

    def save_data(self) -> None:
        """Prompt for an output path and archive live buffer data via :mod:`gtkdm.charts`."""
        filters = (
            {'name': 'HDF5', 'mime-type': 'application/x-hdf5', 'pattern': '*.h5'},
            {'name': 'CSV', 'mime-type': 'text/csv', 'pattern': '*.csv'},
            {
                'name': 'Excel',
                'mime-type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'pattern': '*.xlsx',
            },
        )
        dialog = self._build_file_dialog('Select File to Save', filters=filters)

        def _on_save(dlg, result):
            try:
                gfile = dlg.save_finish(result)
            except Exception:
                return
            filename = gfile.get_path() if gfile else None
            if filename and self.sampler is not None:
                charts.export_chart_data(self.sampler.get_structured(), filename)

        dialog.save(self, None, _on_save)

    def save_image(self) -> None:
        """Prompt for a PNG path and save the current figure image."""
        dialog = self._build_file_dialog(
            'Save Chart Image',
            filters=({'name': 'Portable Network Graphics', 'mime-type': 'image/png', 'pattern': '*.png'},),
        )

        def _on_save(dlg, result):
            try:
                gfile = dlg.save_finish(result)
            except Exception:
                return
            filename = gfile.get_path() if gfile else None
            if filename:
                self.figure.savefig(filename)

        dialog.save(self, None, _on_save)

    def save_plot(self) -> None:
        """Prompt for a ``.plt`` path and serialize the current chart specification."""
        dialog = self._build_file_dialog(
            'Save Chart Specification',
            filters=({'name': 'GtkDM Chart', 'pattern': '*.plt'},),
        )

        def _on_save(dlg, result):
            try:
                gfile = dlg.save_finish(result)
            except Exception:
                return
            filename = gfile.get_path() if gfile else None
            if filename:
                charts.save_plt_spec(self.controller.spec, filename)

        dialog.save(self, None, _on_save)

    def open_chart(self) -> None:
        """Prompt for a ``.plt`` or ``.stp`` file and open it via :data:`Manager`."""
        dialog = self._build_file_dialog(
            'Open Chart Specification',
            filters=({'name': 'GtkDM Chart', 'patterns': ('*.plt', '*.stp')},),
        )

        def _on_open(dlg, result):
            try:
                gfile = dlg.open_finish(result)
            except Exception:
                return
            filename = gfile.get_path() if gfile else None
            if filename:
                Manager.load_chart(filename)

        dialog.open(self, None, _on_open)

    def reset(self) -> None:
        """Reset toolbar scale and restore baseline X/Y limits."""
        self.toolbar.set_scale(1)
        if self.sampler is None:
            return
        self.controller.reset(self.sampler.x_data())
        self.canvas.draw_idle()

    def auto_scale(self, scale: float) -> None:
        """Auto-scale all Y-axes to ``scale`` standard deviations."""
        if self.sampler is None:
            return
        self.controller.auto_scale(
            self.sampler.x_data(),
            self.sampler.y_data(),
            deviations=scale,
        )
        self.canvas.draw_idle()

    def stack(self) -> None:
        """Stack traces vertically using waterfall skyline margins."""
        if self.sampler is None:
            return
        self.controller.stack(
            self.sampler.x_data(),
            self.sampler.y_data(),
            padding=0.1,
        )
        self.canvas.draw_idle()

    def setup_chart(
        self,
        specs: charts.StripChartSpec | Mapping[str, Any] | None,
    ) -> None:
        """Configure the headless controller, legend rows, and live :class:`StripSampler`.

        :param specs: :class:`~gtkdm.charts.StripChartSpec`, legacy spec dict, or ``None``.
        """
        if isinstance(specs, charts.StripChartSpec):
            spec = specs
        else:
            spec = charts.StripChartSpec.from_dict(specs)

        self.props.x_grid = spec.options.x_grid
        self.props.y_grid = spec.options.y_grid
        self.props.line_width = spec.options.line_width
        self.props.dark = spec.options.dark

        self.controller.configure(spec)

        while (child := self.legend.get_first_child()) is not None:
            self.legend.remove(child)
        self.labels = []

        for i, series in enumerate(spec.plots):
            label = LegendItem(
                series.name,
                color=series.color,
                units=series.units,
                comments=series.comments,
            )
            label.select(i == 0)
            self.legend.append(label)
            self.labels.append(label)

        existing = None
        if self.sampler is not None:
            existing = self.sampler.get_structured()
            self.sampler.destroy()
            self.sampler = None
            self.data_src = None

        if spec.plots:
            data = StripSampler(
                *spec.pv_names,
                period=spec.options.period,
                samples=spec.options.samples,
                sample_freq=spec.options.sample_freq,
                refresh_freq=spec.options.refresh_freq,
                data=existing,
                dispatch=GLib.idle_add,
            )
            self.data_src = data.add_listener(self.on_data_changed)
            self.sampler = data

        self.canvas.draw_idle()

    def on_data_changed(self, plot: StripSampler) -> None:
        """Render a sampler refresh frame and update legend values."""
        values = self.controller.apply_frame(
            plot.x_data(),
            plot.y_data(),
            end_time=plot.end_time(),
            paused=self.paused,
        )
        if values is None:
            return
        for j, value in enumerate(values):
            if j < len(self.labels):
                self.labels[j].set_value(value)
        self.canvas.draw_idle()

    def configure(self):
        """Open the Strip Chart configuration dialog populated from the current spec."""
        spec = self.controller.spec
        window = ChartConfig()
        window.set_transient_for(self)
        table = ChartConfigTable(window.editor_view)
        form = ConfigForm(window)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect('key-pressed', self._on_table_key_pressed, table)
        table.view.add_controller(key_ctrl)

        window.cancel_button.connect('clicked', lambda b: window.destroy())
        window.apply_button.connect('clicked', self.apply_config, window, table, form)
        window.add_button.connect('clicked', self.add_plot, window, table)

        form.set_values(**spec.options.to_dict())
        table.add_items([series.to_dict() for series in spec.plots])
        window.present()
        return window, table, form

    def _on_table_key_pressed(self, _ctrl, keyval, _keycode, _state, table) -> bool:
        """Delete the selected series row when Delete is pressed."""
        if keyval == Gdk.KEY_Delete:
            return table.remove_selected()
        return False

    def add_plot(self, btn, window: ChartConfig, table: ChartConfigTable) -> None:
        """Append a new PV row to the configuration table (up to 10 traces)."""
        if table.size() < 10:
            pv_name = window.add_entry.get_text().strip()
            index = table.size() % len(self.color_cycle)
            if pv_name:
                table.add_item(
                    charts.StripSeriesSpec(
                        name=pv_name,
                        color=self.color_cycle[index],
                    ).to_dict()
                )
        else:
            btn.set_sensitive(False)

    def apply_config(
        self,
        btn,
        window: ChartConfig,
        table: ChartConfigTable,
        form: ConfigForm,
    ) -> None:
        """Apply edited options and series from the dialog and reconfigure the chart."""
        spec = charts.StripChartSpec.from_dict({
            'options': form.get_values(),
            'plots': table.get_items(),
        })
        self.setup_chart(spec)
        window.destroy()

    @staticmethod
    def _build_menu() -> Gio.Menu:
        """Build the primary ``Gio.Menu`` model with theme switcher, about, and quit."""
        menu = Gio.Menu()

        theme_section = Gio.Menu()
        theme_item = Gio.MenuItem()
        theme_item.set_attribute_value('custom', GLib.Variant('s', 'theme_switcher'))
        theme_section.append_item(theme_item)
        menu.append_section(None, theme_section)

        about_section = Gio.Menu()
        about_section.append('About GtkDM Chart', 'win.about')
        menu.append_section(None, about_section)

        quit_section = Gio.Menu()
        quit_section.append('_Quit', 'win.close')
        menu.append_section(None, quit_section)

        return menu

    def on_about(self, *_args) -> None:
        """Display the GtkDM Charting About dialog."""
        about_dialog = Adw.AboutDialog(
            application_name='GtkDM Charting',
            application_icon='applications-engineering',
            comments='Python-based Gtk Display Manager Strip Charting for EPICS Process Variables',
            version=version.get_version(),
            copyright=f'© 2019-{datetime.now().year} Canadian Light Source, Inc.',
            license_type=Gtk.License.MIT_X11,
            developer_name='Michel Fodje',
            developers=['Michel Fodje <michel.fodje@lightsource.ca>'],
            website='https://github.com/michel4j/gtkdm',
        )
        about_dialog.present(self)

    def on_close(self, *_args) -> None:
        """Tear down live sampling and destroy the window."""
        self._teardown_data()
        self.destroy()


class ChartManager:
    """Manages Strip Chart windows and chart specification file lookup."""

    def __init__(self) -> None:
        """Initialize search paths and active window tracking."""
        self.macros: dict[str, str] = {}
        self.registry: dict[str, Any] = {}
        self.search_paths = loader.default_search_paths()
        self.windows: list[ChartWindow] = []
        self.application = None

    def set_application(self, app) -> None:
        """Associate an ``Adw.Application`` / ``Gtk.Application`` with chart windows."""
        self.application = app

    def find_chart(self, path, root_path=None) -> str | None:
        """Search for a Strip Chart file and return its normalized absolute path.

        :param path: Relative or absolute path to find.
        :param root_path: Optional directory or sequence of directories to
            search before :attr:`search_paths`.
        :returns: Absolute path to the chart file, or ``None`` if not found.
        """
        return loader.resolve_path(path, search_paths=self.search_paths, root_path=root_path)

    def load_chart(self, path: str | None = None) -> ChartWindow:
        """Load a ``.stp`` or ``.plt`` specification and open a :class:`ChartWindow`.

        :param path: Absolute or relative path to chart specification file.
        :returns: Newly created :class:`ChartWindow`.
        """
        full_path = self.find_chart(path) if path else None
        spec: charts.StripChartSpec | None = None
        name: str | None = None
        if not full_path:
            logger.warning('Chart File %s not found', path)
        else:
            logger.info('Loading: %s...', full_path)
            try:
                spec = charts.load_strip_spec(full_path)
                name = Path(path).name if path else Path(full_path).name
            except (OSError, ValueError) as err:
                logger.warning('Failed to load chart %s: %s', full_path, err)
        return self.create_chart(spec, name)

    def create_chart(
        self,
        specs: charts.StripChartSpec | Mapping[str, Any] | None,
        name: str | None,
    ) -> ChartWindow:
        """Create and display a new :class:`ChartWindow`.

        :param specs: :class:`~gtkdm.charts.StripChartSpec`, legacy spec dict, or ``None``.
        :param name: Chart window title suffix.
        :returns: Newly created :class:`ChartWindow`.
        """
        window = ChartWindow(title=name)
        if self.application is not None:
            window.set_application(self.application)
        window.setup_chart(specs)
        window.connect('unrealize', self.close_window)
        self.windows.append(window)
        window.present()
        return window

    def close_window(self, window: ChartWindow) -> None:
        """Remove a closed chart window from the active list."""
        if window in self.windows:
            self.windows.remove(window)


Manager = ChartManager()
