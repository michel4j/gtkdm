from __future__ import annotations

import os
import re
import bisect

from datetime import datetime
from pathlib import Path
import gi
import yaml
import numpy
import pandas
import cairo

gi.require_version('Gtk', '4.0')
gi.require_version('Gdk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('PangoCairo', "1.0")
from gi.repository import Adw, Gtk, GObject, Gio, GLib, Pango, Gdk

from matplotlib.backends.backend_gtk4agg import FigureCanvasGTK4Agg as FigureCanvas
from matplotlib.backends.backend_gtk4 import NavigationToolbar2GTK4 as NavigationToolbar
from matplotlib.backend_tools import Cursors
from matplotlib.figure import Figure
from matplotlib import pyplot

from matplotlib.markers import MarkerStyle

from . import version, colors
from .timeseries import StripSampler
from .utils import logger
from .gui import Column, ColumnType, Table, Validator, FormField, Form

STP_CONVERTERS = {
    'Min': ('ymin', float),
    'Max': ('ymax', float),
    'Scale': ('log', lambda v: bool(int(v))),
    'Precision': ('precision', int),
    'PlotStatus': ('show', bool),
    'Comment': ('comments', lambda v: str(v).strip("\"'")),
    'Name': ('name', str),
    'Timespan': ('period', float),
    'NumSamples': ('samples', int),
    'SampleInterval': ('sample_freq', lambda v: int(1/float(v))),
    'RefreshInterval': ('refresh_freq', lambda v: int(1/float(v))),
    'GridXon': ('x_grid', bool),
    'GridYon': ('y_grid', bool),
    'AxisYcolorStat': ('color_axis', bool),
    'GraphLineWidth': ('line_width', lambda v: numpy.linspace(0, 3, 6)[int(v)+1]),
    'Units': ('units', str),
}


def get_relative_path(path):
    """
    Get full path relative to the location of this module
    :param path: relative path
    :return: str
    """
    return str(Path(__file__).parent.joinpath(path))


def stp_to_spec(filename):
    """
    Load a StripTool STP file and return a plot specification

    :param filename:
    :return:
    """
    color_pattern = re.compile(r'^Strip\.Color\.(?P<key>\w+)\s+(?P<r>\d+)\s+(?P<g>\d+)\s+(?P<b>\d+)\s+$', re.MULTILINE)
    curve_pattern = re.compile(r'^Strip\.Curve\.(?P<curve>\d+)\.(?P<key>\w+)(?P<value>[^\n]*?)$', re.MULTILINE)
    option_pattern = re.compile(r'^Strip\.(?:(Time)|(Option))\.(?P<key>\w+)(?P<value>[^\n]*?)$', re.MULTILINE)
    with open(filename, 'r') as fobj:
        data = fobj.read()
    stp_colors = {
        item[0].lower(): colors.str_to_hex(item[1:], bits=16)
        for item in color_pattern.findall(data)
    }

    info = {
        'options': {'dark': False},
        'plots': [{} for _ in range(10)]
    }

    if colors.darker(stp_colors['background'], stp_colors['foreground']):
        info['options']['dark'] = True

    for m in curve_pattern.finditer(data):
        item = m.groupdict()
        key, clean_func = STP_CONVERTERS.get(item['key'])
        info['plots'][int(item['curve'])][key] = clean_func(item['value'].strip())

    for m in option_pattern.finditer(data):
        item = m.groupdict()
        if not item['key'] in STP_CONVERTERS: continue
        key, clean_func = STP_CONVERTERS.get(item['key'])
        info['options'][key] = clean_func(item['value'])

    # Transfer colors from to curves
    for i in range(10):
        info['plots'][i]['color'] = stp_colors[f'color{i+1}']
    info['plots'] = list(filter(lambda item: item.get('name', '').strip(), info['plots']))
    return info


def plt_to_spec(filename):
    with open(filename, 'r') as fobj:
        info = yaml.safe_load(fobj)
    return info

def get_margins(n, sig=1):
    """
    Calculate the margins for the given number of plots
    :param n: Number of plots
    :param sig: single number of standard deviations, plots will be offset to avoid overlap.
    :return: 2D array consisting of pairs of values which are the numbers of standard deviations on each side.
    """
    y = numpy.arange(n)
    step = (sig*2)/(n+1)
    margins = step*numpy.column_stack((-(y+1), n-y))
    return margins


def _get_valid_y_values(x, y_data, x_range):
    valid = ~numpy.isnan(x)
    if x_range is not None:
        valid = valid & (x >= x_range[0]) & (x <= x_range[1])
    return y_data[valid, :]


def stack_margins(
    x: numpy.ndarray,
    y_data: numpy.ndarray,
    x_range: tuple[float, float] | None = None,
    padding: float = 0.05
) -> list[tuple[float, float]]:
    """
    Calculate the stack margins for the given x data and y_data for waterfall plot
    :param x: shared x-axis array
    :param y_data: y-axis array
    :param x_range: range of x-axis to consider
    :param padding: Vertical buffer between plots as a fraction of range
    :return: list of tuples of  ymin, ymax margins
    """
    norm_ydata = _get_valid_y_values(x, y_data, x_range)
    num_values, num_plots = norm_ydata.shape
    offsets = numpy.zeros((num_plots, ))
    scales = numpy.ones((num_plots, ))
    skyline = numpy.zeros((num_values,))

    for i in range(num_plots):
        y = norm_ydata[:, i]
        # normalize this plot
        y_min, y_max = numpy.nanmin(y), numpy.nanmax(y)
        offsets[i] = y_min
        if y_max > y_min:
            scales[i] = 1 / (y_max - y_min)
        y = (y - offsets[i]) * scales[i]

        # place over skyline
        shift = numpy.nanmax((skyline - y)) + padding
        offsets[i] -= shift / scales[i]    # adjust and transform offset to unscaled units

        # update skyline
        skyline[:] = y + shift

    # pad skyline to get top margin
    top_margin = numpy.nanmax(skyline) + padding

    return [
        (offsets[i],  (top_margin / scales[i]) + offsets[i])
        for i in range(num_plots)
    ]


def standard_margins(
        x: numpy.ndarray,
        y_data: numpy.ndarray,
        x_range: tuple[float, float] | None = None,
        deviations: float = 1.0
) -> list[tuple[float, float]]:
    """
    Calculate the margins for the given x data and y_data based on the number of standard deviations
    :param x: shared x-axis array
    :param y_data: y-axis array
    :param x_range: range of x-axis to consider
    :param deviations: Number of standard deviations for each plot
    :return: list of tuples of  ymin, ymax margins
    """

    y_values = _get_valid_y_values(x, y_data, x_range)
    num_values, num_plots = y_values.shape
    means = means[:] = numpy.mean(y_values, axis=0)
    stds = numpy.std(y_values, axis=0) * deviations

    return [
        (means[i] - stds[i],  means[i] + stds[i])
        for i in range(num_plots)
    ]


PAUSE_ICONS = {
    False:  "media-playback-pause",
    True:   "media-playback-start",
}


class ChartToolbar(NavigationToolbar):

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

    def __init__(self, canvas, window):
        super().__init__(canvas)
        self.chart = window
        self.paused = False
        self.panning = False
        self.widgets = {}
        self.scale = 1
        self.max_scale = 10

        for name, _tooltip, icon_base, _cb in self.toolitems:
            if name and name in self._gtk_ids:
                btn = self._gtk_ids[name]
                btn.set_icon_name(f'{icon_base}-symbolic')
                self.widgets[name] = btn

    def configure(self, btn):
        self.chart.configure()

    def pause(self, btn):
        self.paused = not self.paused
        icon_name = f'{PAUSE_ICONS[self.paused]}-symbolic'
        btn.set_icon_name(icon_name)
        self.chart.pause(self.paused)

    def pan(self, *args):
        self.panning = not self.panning
        self.chart.set_cursor(Cursors.HAND if self.panning else None)
        super().pan(*args)

    def save_data(self, btn):
        self.chart.save_data()

    def save_plot(self, btn):
        self.chart.save_plot()

    def save_image(self, btn):
        self.chart.save_image()

    def reset_plot(self, btn):
        self.chart.reset()

    def open_chart(self, btn):
        self.chart.open_chart()

    def scale_diverge(self, btn):
        self.set_scale(min(self.scale + 1, self.max_scale))

    def scale_converge(self, btn):
        self.set_scale(max(self.scale - 1, 1))

    def stack(self, btn):
        self.chart.stack()

    def set_scale(self, scale=1):
        self.scale = scale
        self.widgets['Diverge'].set_sensitive(self.scale < self.max_scale)
        self.widgets['Converge'].set_sensitive(self.scale > 1)
        self.chart.auto_scale(self.scale)


class LegendItem(Gtk.Box):
    """Legend entry displaying a PV name/comment and live formatted value."""

    def __init__(self, name, color, units=None, comments='', on_copy=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, hexpand=True)
        self.label = Gtk.Label(xalign=0.0, hexpand=True)
        self.value = Gtk.Label(xalign=1.0, hexpand=True)
        self.value.add_css_class('text-monitor')
        self.append(self.label)
        self.append(self.value)

        self.info = {}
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

    def set_info(self, **kwargs):
        self.info.update(kwargs)
        color = self.info.get('color', '#000')
        name = self.info.get('name', '').strip()
        units = self.info.get('units')
        comments = self.info.get('comments', '').strip()
        text = name if not comments else comments
        self.label.set_ellipsize(Pango.EllipsizeMode.END)
        self.label.set_markup(f'<span color="{color}">{text}</span>')
        self.value.set_markup(f'<span color="{color}"><small><tt>nan</tt></small></span>')
        self.set_tooltip_markup(f'<small>{name}</small>')
        self.name = name

    def set_value(self, value):
        units = self.info.get('units')
        color = self.info.get('color', '#000')
        suffix = '' if not units else f' {units}'
        self.value.set_markup(f'<span color="{color}"><small><tt>{value:g}{suffix}</tt></small></span>')

    def select(self, state):
        self.selected = state
        if self.selected:
            self.label.add_css_class('selected')
        else:
            self.label.remove_css_class('selected')


class ChartConfigTable(Table):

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
    parent = 'name'
    sortable = False
    flat = True
    single_click = True


@Gtk.Template.from_file(get_relative_path('resources/chart-config.ui'))
class ChartConfig(Gtk.Window):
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
    def __init__(self, form):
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

    def monitor_changes(self, field, name, value):
        super().monitor_changes(field, name, value)


class ChartWindow(Adw.ApplicationWindow):
    """Standalone Strip Chart window built on Libadwaita + Matplotlib GTK4Agg."""

    __gtype_name__ = 'ChartWindow'

    paused = GObject.Property(type=bool, default=False, nick='Pause Updates')
    line_width = GObject.Property(type=float, default=0.5, nick='Line Width')
    x_grid = GObject.Property(type=bool, default=False, nick='Show X-Grid Lines')
    y_grid = GObject.Property(type=bool, default=False, nick='Show Y-Grid Lines')
    dark = GObject.Property(type=bool, default=False, nick='Dark Mode')

    def __init__(self, title=None, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.header = Adw.HeaderBar()
        title_text = f"GtkDM Chart - {title}" if title else "GtkDM Chart"
        self.header.set_title_widget(Gtk.Label(label=title_text, css_classes=['title']))

        button = Gtk.MenuButton(icon_name='open-menu-symbolic')
        self.header.pack_end(button)

        logo = Gtk.Image.new_from_icon_name('applications-engineering')
        self.header.pack_start(logo)
        self.add_css_class('gtkdm')

        # prepare application menu
        self._popover = Gtk.Popover()
        button.set_popover(self._popover)
        menu_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        menu_box.set_margin_top(3)
        menu_box.set_margin_bottom(3)
        menu_box.set_margin_start(3)
        menu_box.set_margin_end(3)
        self._popover.set_child(menu_box)

        about_btn = Gtk.Button(label='About GtkDM Chart', css_classes=['flat'])
        about_btn.set_size_request(120, -1)
        about_btn.connect('clicked', lambda b: (self._popover.popdown(), self.on_about(b)))
        menu_box.append(about_btn)
        menu_box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))

        quit_btn = Gtk.Button(label='Quit', css_classes=['flat'])
        quit_btn.set_size_request(120, -1)
        quit_btn.connect('clicked', lambda b: (self._popover.popdown(), self.on_close(b)))
        menu_box.append(quit_btn)

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, hexpand=True, vexpand=True)

        self.figure = Figure(dpi=80)
        self.figure.set_tight_layout(True)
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
        self.color_cycle = pyplot.rcParams['axes.prop_cycle'].by_key()['color']
        # chart variables
        self.activated = False
        self.info = {
            'specs': {},
            'data': None,
            'plots': [],
            'axes': [],
            'config': [],
            'labels': [],
            'tags': [],
            'cursor': None,
            'markers': [],
            'yaxis': None,         # Which y-axis to show, defaults to the first curve
            'colors': [],
        }
        self.marker_size = 5
        self.data_src = None
        self.settings = Gtk.Settings.get_default()
        self.bind_property(
            'dark', self.settings, 'gtk_application_prefer_dark_theme',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
        )
        self.connect('unrealize', self._on_unrealize)

    def _teardown_data(self) -> None:
        """Stop and close the active :class:`StripSampler` if present."""
        old_data = self.info.get('data')
        if old_data is not None:
            old_data.close()
            self.info['data'] = None
        self.data_src = None
        self.activated = False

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

    def on_cursor_motion(self, event):
        if event.inaxes and self.info['data'] and self.activated:
            x_data = self.info['data'].x_data()
            x = max(numpy.nanmin(x_data), min(event.xdata, numpy.nanmax(x_data)))
            self.info['cursor'].set_linestyle('-')
            finder = len(x_data) - bisect.bisect_right(x_data[::-1], x) - 1
            self.info['cursor'].set_xdata([x_data[finder]])
            markers = [finder]
            self.legend.add_css_class('finding')
        else:
            self.info['cursor'].set_linestyle('none')
            self.legend.remove_css_class('finding')
            markers = []

        if markers != self.info['markers']:
            self.info['markers'] = markers
            for i, ln in enumerate(self.info['plots']):
                ln.set_markevery(markers)
        self.canvas.draw_idle()

    def on_legend_activated(self, listbox, row):
        index = row.get_index()

        self.info['yaxis'] = None if self.info['yaxis'] == index else index
        for i, axis in enumerate(self.info['axes']):
            is_visible = i == index
            axis.yaxis.set_visible(is_visible)
            axis.yaxis.grid(is_visible and self.y_grid)

            self.info['labels'][i].select(is_visible)
            width = 3*self.line_width if i == self.info['yaxis'] else self.line_width
            self.info['plots'][i].set_linewidth(width)

    def set_cursor(self, cursor: Cursors = None):
        if cursor is None:
            self.canvas.set_cursor(Cursors.POINTER)
        else:
            self.canvas.set_cursor(cursor)

    def pause(self, state):
        self.props.paused = state

    def save_data(self):
        filters = (
            {'name': 'HDF5', 'mime-type': 'application/x-hdf5', 'pattern': '*.h5'},
            {'name': 'CSV', 'mime-type': 'text/csv', 'pattern': '*.csv'},
            {'name': 'Excel', 'mime-type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
             'pattern': '*.xlsx'},
        )
        dialog = self._build_file_dialog('Select File to Save', filters=filters)

        def _on_save(dlg, result):
            try:
                gfile = dlg.save_finish(result)
            except Exception:
                return
            filename = gfile.get_path() if gfile else None
            if not filename or not self.info['data']:
                return
            df = pandas.DataFrame.from_records(self.info['data'].get_structured()).dropna(subset='time')
            basename, ext = os.path.splitext(filename)
            ext_low = ext.lower()
            if ext_low in ('.h5', '.hdf5'):
                df.to_hdf(f'{basename}.h5', 'data', complevel=9, complib='blosc:zstd')
            elif ext_low == '.xlsx':
                df.to_excel(f'{basename}.xlsx')
            else:
                df.to_csv(f'{basename}.csv')

        dialog.save(self, None, _on_save)

    def save_image(self):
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

    def save_plot(self):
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
                root, _ext = os.path.splitext(filename)
                with open(f'{root}.plt', 'w', encoding='utf-8') as fobj:
                    yaml.dump(self.info['specs'], fobj, default_flow_style=False)

        dialog.save(self, None, _on_save)

    def open_chart(self):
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

    def reset(self):
        plot = self.info['data']
        self.toolbar.set_scale(1)
        if plot is None:
            return

        specs = self.info['specs']

        xmax = numpy.nanmax(plot.x_data())
        xmin = xmax - specs['options']['period']
        self.info['axes'][0].set_xlim(xmin, xmax)
        margins = [
            (item.get('orig_ymin', item['ymin']), item.get('orig_ymax', item['ymax']))
            for item in specs.get('plots', [])
        ]
        self.set_margins(margins)

    def set_margins(self, margins):
        for i, axis in enumerate(self.info['axes']):
            ymin, ymax = margins[i]
            if ymax > ymin:
                axis.set_ylim(ymin, ymax)

    def auto_scale(self, scale):
        plot = self.info['data']
        if plot is None:
            return

        x_axis = self.info['axes'][0]
        margins = standard_margins(
            plot.x_data(),
            plot.y_data(),
            x_range=x_axis.get_xlim(),
            deviations=scale
        )
        self.set_margins(margins)

    def stack(self):
        plot = self.info['data']
        if plot is None:
            return

        x_axis = self.info['axes'][0]

        margins = stack_margins(
            plot.x_data(),
            plot.y_data(),
            x_range=x_axis.get_xlim(),
            padding=0.1
        )
        self.set_margins(margins)

    def setup_chart(self, specs):
        if specs:
            self.props.x_grid = specs['options'].get('x_grid', False)
            self.props.y_grid = specs['options'].get('y_grid', False)
            self.props.line_width = specs['options'].get('line_width', 0.5)
            self.props.dark = specs['options'].get('dark', False)

        if self.dark:
            style = get_relative_path('resources/dark.mplstyle')
            fg_color = '#9c9c9c'
            bg_color = '#303030'
            self.figure.patch.set_facecolor(bg_color)
        else:
            style = 'default'
            fg_color = '#000'
            bg_color = '#fff'
            self.figure.patch.set_facecolor(bg_color)

        pyplot.style.use(style)

        # clear chart if items exist
        self.figure.clear()
        del self.info['axes']
        del self.info['plots']
        del self.info['labels']
        del self.info['cursor']

        self.info.update({
            'specs': specs, 'plots': [], 'axes': [], 'config': [], 'labels': [], 'tags': [],
            'cursor': None, 'markers': [], 'yaxis': None, 'colors': []
        })

        # clear legend
        while (child := self.legend.get_first_child()) is not None:
            self.legend.remove(child)

        # clear figure
        self.figure.clear()

        host = self.figure.add_subplot()
        host.set_xlabel(datetime.now().strftime("%b %d\n%H:%M:%S"), loc='right')
        host.xaxis.grid(linewidth=.5, linestyle=':', color=fg_color)
        host.xaxis.grid(self.x_grid)
        self.info['cursor'] = host.axvline(1, ls="none", lw=1, color=fg_color, alpha=0.5)
        self.info['axes'] = [host]
        data_names = []
        artists = []

        marker_style = MarkerStyle(marker='o', fillstyle="full")
        for i, item in enumerate(specs.get('plots', [])):
            data_names.append(item['name'])
            color = item['color']
            self.info['colors'].append(color)
            label = LegendItem(item['name'], color=color, units=item.get('units'), comments=item.get('comments'))
            label.select(i == 0)
            self.legend.append(label)
            self.info['labels'].append(label)
            if i == 0:
                axis = self.info['axes'][i]
            else:
                axis = host.twinx()
                axis.yaxis.tick_left()
                axis.yaxis.set_label_position('left')
                axis.set_frame_on(False)
                self.info['axes'].append(axis)

            if item.get('log'):
                axis.set_yscale('symlog')

            axis.yaxis.set_visible(i == 0)
            axis.yaxis.grid(linewidth=.5, linestyle=':', color=fg_color)
            axis.yaxis.grid(self.y_grid and i == 0)

            axis.tick_params(axis='y', colors=color)

            ln, = axis.plot(
                [], [], '-', marker=marker_style, markevery=[], color=color,
                markerfacecolor=bg_color, markersize=self.marker_size, lw=self.line_width
            )
            axis.set_ylim(item['ymin'], item['ymax'])
            artists.append(ln)

        self.info['plots'] = artists

        # transfer and destroy current data
        existing = None
        if self.info['data']:
            old_data = self.info['data']
            existing = old_data.get_structured()
            old_data.destroy()
            self.activated = False
            self.info['data'] = None
            del old_data

        if specs:
            data = StripSampler(
                *data_names,
                period=specs['options']['period'],
                samples=specs['options']['samples'],
                sample_freq=specs['options']['sample_freq'],
                refresh_freq=specs['options']['refresh_freq'],
                data=existing,
                dispatch=GLib.idle_add,
            )

            self.data_src = data.add_listener(self.on_data_changed)
            self.info['data'] = data

    def on_data_changed(self, plot):
        try:
            x_data = plot.x_data()
            y_data = plot.y_data()

            if x_data is None :
                return

            for j in range(plot.count-1):
                ln = self.info['plots'][j]
                if not self.paused:
                    ln.set_data(x_data, y_data[:, j])

                finder = 0
                if self.info['markers']:
                    finder = self.info['markers'][0]
                value = ln.get_ydata()[finder]
                self.info['labels'][j].set_value(value)

            if not self.activated:
                xmin, xmax = -self.info['specs']['options']['period'], 0
                if xmin != xmax:
                    self.info['axes'][0].set_xlim(xmin, xmax)
                self.activated = True

            self.info['axes'][0].set_xlabel(self.info['data'].end_time().strftime("%b %d\n%H:%M:%S"), loc='right')
            self.canvas.draw_idle()

        except (IndexError, AttributeError) as e:
            pass

    def configure(self):
        specs = self.info['specs']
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

        form.set_values(**specs.get("options", {}))

        table.add_items(specs.get('plots', []))
        window.present()
        return window, table, form

    def _on_table_key_pressed(self, _ctrl, keyval, _keycode, _state, table):
        if keyval == Gdk.KEY_Delete:
            return table.remove_selected()
        return False

    def add_plot(self, btn, window, table):
        if table.size() < 10:
            pv_name = window.add_entry.get_text().strip()
            index = table.size() % len(self.color_cycle)
            if pv_name:
                table.add_item({
                    'name': pv_name,
                    'show': True,
                    'ymin': 0,
                    'ymax': 1,
                    'log': False,
                    'units': '',
                    'comments': '',
                    'color': self.color_cycle[index]
                })
        else:
            btn.set_sensitive(False)

    def apply_config(self, btn, window, table, form):
        specs = self.info['specs']
        specs['plots'] = table.get_items()
        specs['options'] = form.get_values()
        self.setup_chart(specs)
        window.destroy()

    def on_about(self, btn):
        about_dialog = Gtk.AboutDialog(transient_for=self, modal=True)
        about_dialog.set_program_name("GtkDM Charting")
        about_dialog.set_logo_icon_name('applications-engineering')
        about_dialog.set_comments("Python-based Gtk Display Manager Strip Charting for \nEPICS Process Variables")
        about_dialog.set_version(version.get_version())
        about_dialog.set_copyright("© 2019-{} Canadian Light Source, Inc.".format(datetime.now().year))
        about_dialog.set_license_type(Gtk.License.MIT_X11)
        about_dialog.set_authors(["Michel Fodje <michel.fodje@lightsource.ca>"])
        about_dialog.present()

    def on_close(self, btn):
        self._teardown_data()
        self.destroy()


class ChartManager(object):
    """Manages all displays"""

    def __init__(self):
        self.macros = {}
        self.registry = {}
        self.search_paths = [os.getcwd()] + os.environ.get('GTKDM_DISPLAY_PATH', '').split(':')
        self.windows = []
        self.application = None

    def set_application(self, app) -> None:
        """Associate an ``Adw.Application`` / ``Gtk.Application`` with chart windows."""
        self.application = app

    def find_chart(self, path, root_path=None):
        """
        Search for the chart file and return the full path
        :param path: relative or absolute path to find
        :param root_path: top-level path of display frame to search first.
        :return: Full path to display file, or None if not found

        """

        if path is None:
            return

        search_locations = self.search_paths if not root_path else [root_path] + self.search_paths
        is_abs = os.path.isabs(path)
        if is_abs and os.path.exists(path):
            full_path = path
        elif not is_abs:
            for display_path in search_locations:
                full_path = os.path.join(display_path, path)
                if os.path.exists(full_path):
                    break
            else:
                full_path = None
        else:
            full_path = None

        return full_path

    def load_chart(self, path=None):
        """
        Show a display file

        :param path: absolute or relative path to display file
        """

        full_path = self.find_chart(path)
        if not full_path:
            logger.warning('Chart File {} not found'.format(path))
            specs = {}
            name = None
        else:
            logger.info(f"Loading: {full_path}...")
            name = Path(path).name
            if full_path.endswith('.stp'):
                specs = stp_to_spec(full_path)
            elif full_path.endswith('.plt'):
                specs = plt_to_spec(full_path)
            else:
                logger.warning('Unsupported chart format!')
                specs = {}
                name = None
        self.create_chart(specs, name)

    def create_chart(self, specs, name):
        """
        Create and display a new chart window

        :param specs: specs dictionary
        :param name:  chart title
        """

        window = ChartWindow(title=name)
        if self.application is not None:
            window.set_application(self.application)
        window.setup_chart(specs)
        window.connect('unrealize', self.close_window)
        self.windows.append(window)
        window.present()
        return window

    def close_window(self, window):
        """Remove a closed chart window from the active list."""
        if window in self.windows:
            self.windows.remove(window)


Manager = ChartManager()
