from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import textwrap
import time
import zipfile
from datetime import datetime
from enum import Enum
from pathlib import Path
from queue import Queue

import cairo
import gi
import matplotlib
import numpy
import yaml

from math import atan2, pi, cos, sin, ceil

gi.require_version('Gtk', '4.0')
gi.require_version('PangoCairo', "1.0")
from gi.repository import Gtk, GObject, Gdk, Gio, GdkPixbuf, GLib, PangoCairo, Pango

matplotlib.use('Gtk4Agg')

from matplotlib.backends.backend_gtk4agg import FigureCanvasGTK4Agg as FigureCanvas
from matplotlib.figure import Figure
from matplotlib.style import context as style_context

import xml.etree.ElementTree as ET

from . import utils, colors, version, PLUGIN_DIR
from .binding import MultiPVBinding, PVBinding, format_value
from .channels import Alarm as ChannelAlarm, is_live_channel_factory
from .gtk_binding import apply_alarm_classes, attach_widget
from .timeseries import StripSampler, XYSampler
from .utils import logger


def _bind_single_pv(
    widget,
    channel_name: str,
    *,
    channel_factory=None,
    is_control: bool = False,
    alarm_enabled: bool = False,
    alarm_target=None,
    **binding_kwargs,
) -> PVBinding:
    """Close any existing binding on ``widget``, create a :class:`PVBinding`, and attach it."""
    existing = getattr(widget, 'binding', None)
    if existing is not None:
        existing.close()
    binding = PVBinding(
        channel_name,
        channel_factory=channel_factory,
        **binding_kwargs,
    )
    widget.binding = binding
    attach_widget(
        widget,
        binding,
        is_control=is_control,
        alarm_enabled=alarm_enabled,
        alarm_target=alarm_target,
    )
    return binding


EDITOR = True

UPDATE_INTERVAL = 0.25  # seconds, minimum time between updates
FONT_SIZES = {
    -3: 'xxs', -2: 'xs', -1: 'sm', 0: 'md', 1: 'lg', 2: 'xl', 3: 'xxl'
}




class DisplayManager(object):
    """Manages all displays"""

    def __init__(self):
        self.macros = {}
        self.registry = {}
        self.detached = {}
        self.detach_queue = Queue()
        self.main_window = None
        self.application = None
        self.stopped = False
        self._started = False
        self.command = ['gtkdm']
        self.search_paths = [os.getcwd()] + [
            p for p in os.environ.get('GTKDM_DISPLAY_PATH', '').split(os.pathsep) if p
        ]

    def start(self) -> None:
        """Register the ``SIGUSR1`` handler and start the external-process monitor thread.

        Idempotent: calling :meth:`start` more than once has no additional effect.
        """
        if self._started:
            return
        self._started = True
        signal.signal(signal.SIGUSR1, self.present_handler)
        threading.Thread(target=self.manage_externals, daemon=True).start()

    def set_application(self, app) -> None:
        """Associate a :class:`Gtk.Application` with managed display windows.

        :param app: Active ``Gtk.Application`` instance, or ``None``.
        """
        self.application = app

    def set_command(self, args: list[str]):
        """
        Set the command line arguments used to launch the display
        :param args: list of command line arguments like sys.argv
        """
        self.command = args

    def manage_externals(self):
        while not self.stopped:
            # first remove all stopped processes
            self.detached = {
                key: proc for key, proc in self.detached.items()
                if proc.poll() is None
            }
            # now add new processes
            if not self.detach_queue.empty():
                key, args = self.detach_queue.get()
                proc = subprocess.Popen(
                    args,
                    stdout=subprocess.DEVNULL,
                    close_fds=True,
                    preexec_fn=os.setsid,
                    creationflags=0,
                    stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL
                )
                self.detached[key] = proc
            time.sleep(0.01)

    def reset(self, macro_spec):
        self.macros = utils.parse_macro_spec(macro_spec)

    @staticmethod
    def get_display_dirs(widget) -> list[str]:
        """Return enclosing display directories for ``widget``, innermost first.

        Walks up the widget hierarchy (following :meth:`Gtk.Popover.get_relative_to`
        for popover menus) and collects the directory of every enclosing embedded
        display or :class:`DisplayWindow` that has a recorded display path.

        :param widget: GTK widget whose enclosing display directories should be found.
        :returns: Ordered, deduplicated list of absolute directory paths.
        """
        dirs: list[str] = []
        seen: set[str] = set()
        current = widget
        visited: set[object] = set()
        while current is not None and current not in visited:
            visited.add(current)
            display_path = getattr(current, '_display_path', None)
            if not display_path and isinstance(current, DisplayWindow):
                display_path = current.props.path
            if display_path:
                directory = os.path.dirname(os.path.abspath(display_path))
                if directory and directory not in seen:
                    seen.add(directory)
                    dirs.append(directory)
            parent = current.get_parent() if hasattr(current, 'get_parent') else None
            current = parent
        return dirs

    def find_display(self, path, root_path=None):
        """Search for a display or child asset file and return its full path.

        :param path: Relative or absolute path to find.
        :param root_path: Optional parent display directory or sequence of
            directories to search before :attr:`search_paths`.
        :returns: Absolute path to the file, or ``None`` if not found.
        """
        if not path:
            return None

        extra_paths: list[str] = []
        if root_path:
            if isinstance(root_path, (str, os.PathLike)):
                extra_paths = [os.fspath(root_path)]
            else:
                extra_paths = [os.fspath(p) for p in root_path if p]

        search_locations: list[str] = []
        seen: set[str] = set()
        for loc in [*extra_paths, *self.search_paths]:
            if loc and loc not in seen:
                seen.add(loc)
                search_locations.append(loc)

        is_abs = os.path.isabs(path)
        if is_abs and os.path.exists(path):
            full_path = os.path.abspath(path)
        elif not is_abs:
            for display_path in search_locations:
                candidate = os.path.join(display_path, path)
                if os.path.exists(candidate):
                    full_path = os.path.abspath(candidate)
                    break
            else:
                full_path = None
        else:
            full_path = None

        return full_path

    def destroy_window(self, key):
        """Remove a closed window from the deduplication registry.

        :param key: Registry key.
        """
        self.registry.pop(key, None)

    def present(self):
        """
        Present the main_window
        """
        if self.main_window is not None:
            self.main_window.present()


    def present_handler(self, sig, frame):
        """
        Signal Handler for presenting main window
        """
        self.present()

    def show_display(self, path, macros_spec="", main=False, multiple=False, detach=False, root_path=None):
        """Show a display file.

        :param path: Absolute or relative path to display file.
        :param macros_spec: Macro specification.
        :param main: Whether this is a main window or a related display.
        :param multiple: Whether multiple instances are allowed or not.
        :param detach: Run in a subprocess if ``True``.
        :param root_path: Optional parent display directory or sequence of
            directories to search first.
        """
        global EDITOR
        if main:
            EDITOR = False

        # Resolve display path name
        full_path = self.find_display(path, root_path=root_path)
        if not full_path:
            logger.error(f'Display File {path} not found')
            return
        directory, filename = os.path.split(full_path)

        # Update macros
        new_macros = {}
        new_macros.update(self.macros)
        new_macros.update(utils.parse_macro_spec(macros_spec))
        new_macro_spec = utils.compress_macro(new_macros)
        unique_text = f'{filename}{new_macro_spec}'.encode('utf-8')
        key = hashlib.sha256(unique_text).hexdigest()

        if detach:
            if multiple or key not in self.detached:
                # add new external display
                cmd = [self.command[0], full_path]
                if new_macro_spec:
                    cmd.extend(['-m', new_macro_spec])
                self.detach_queue.put((key, cmd))
            else:
                # present existing external display
                self.detached[key].send_signal(signal.SIGUSR1)

        elif multiple or key not in self.registry:
            logger.info(f"Loading: {full_path}...")
            # Replace Top-level Window
            tree = ET.parse(full_path)
            w = tree.find(".//object[@class='GtkWindow']")
            w.set('class', 'DisplayWindow')  # Switch to full Window
            w.set('id', 'related_display')

            try:
                utils.update_properties(tree, new_macros)
            except KeyError as e:
                logger.warn(f'Macro {e} not specified for display "{filename}"')
            data = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n' +
                    ET.tostring(tree.getroot(), encoding='unicode', method='xml')
            )
            with utils.working_dir(directory):
                builder = Gtk.Builder.new_from_string(data, -1)
                window = builder.get_object('related_display')
                window.builder = builder
                window.macros = new_macro_spec
                window.set_subtitle(filename)
                window.props.path = full_path
                if self.application is not None:
                    window.set_application(self.application)
                if main:
                    self.main_window = window
                elif not multiple:
                    self.registry[key] = window
                    window.connect('unrealize', lambda _w: self.destroy_window(key))
                window.present()
        else:
            # Show existing window
            window = self.registry[key]
            window.present()

    def new_display(self, path, macros_spec=""):
        pass

    def embed_display(self, frame, path, macros_spec="", root_path=None):
        """Embed a display in a target frame.

        :param frame: Target :class:`DisplayFrame` or :class:`DisplayWindow` to embed display in.
        :param path: Relative or absolute path to the display file to embed.
        :param macros_spec: Macro specification.
        :param root_path: Optional parent display directory or sequence of
            directories to search first.
        """
        search_roots: list[str] = []
        if root_path:
            if isinstance(root_path, (str, os.PathLike)):
                search_roots.append(os.fspath(root_path))
            else:
                search_roots.extend(os.fspath(p) for p in root_path if p)
        search_roots.extend(self.get_display_dirs(frame))
        full_path = self.find_display(path, root_path=search_roots)
        if not full_path:
            logger.error('Display File {} not found'.format(path))
            return

        directory, filename = os.path.split(full_path)
        tree = ET.parse(full_path)
        w = tree.find(".//object[@class='GtkWindow']/child/object[1]")
        w.set('id', 'embedded_display')

        # get list of non GtkWindow Top levels. These should be loaded.
        top_levels = list(
            {
                element.get('id') for element in tree.findall("./object")
            } - {
                element.get('id') for element in tree.findall("./object[@class='GtkWindow']")
            }
        ) + ['embedded_display']

        new_macros = {}
        new_macros.update(self.macros)
        new_macros.update(utils.parse_macro_spec(macros_spec))
        new_macro_spec = utils.compress_macro(new_macros)
        try:
            utils.update_properties(tree, new_macros)
        except KeyError as e:
            logger.warn('Macro {} not specified for display "{}"'.format(e, filename))
        data = (
                '<?xml version="1.0" encoding="UTF-8"?>\n' +
                ET.tostring(tree.getroot(), encoding='unicode', method='xml')
        )
        with utils.working_dir(directory):
            builder = Gtk.Builder()
            builder.add_objects_from_string(data, top_levels)
            display = builder.get_object('embedded_display')
            display._display_path = full_path
            frame.set_child(display)
            # If reloading main window, frame will be a DisplayWindow, keep reference to builder
            if isinstance(frame, DisplayWindow):
                frame.builder = builder
                frame.macros = new_macro_spec


Manager = DisplayManager()


class ColorSequence(object):
    def __init__(self, sequence):
        self.specs = [colors.TANGO.get(v, '#000000') for v in sequence]

    def __call__(self, value, alpha=1.0):
        try:
            i = min(value, len(self.specs) - 1)
        except ValueError:
            i = 0
        spec = self.specs[i]
        return self.parse(spec)

    def __getitem__(self, item):
        try:
            i = int(item)
        except:
            i = 0
        return self.specs[i % len(self.specs)]

    @staticmethod
    def parse(spec):
        col = Gdk.RGBA()
        col.parse(spec)
        return col


def alpha(rgba, a):
    r, g, b, _ = _rgba_tuple(rgba)
    return (r, g, b, a)


def pix(v):
    """Round to neareast 0.5 for cairo drawing"""
    x = round(v * 2)
    return x / 2 if x % 2 else (x + 1) / 2


def ticks(lo, hi, step):
    return [i * step + ceil(float(lo) / step) * step for i in range(1 + int(ceil((float(hi) - lo) / step)))]


def tick_points(vmin, vmax, vstep, vticks):
    minimum = (vmin // vstep) * vstep
    maximum = ceil(vmax // vstep) * vstep
    major = ticks(minimum, maximum, vstep)
    if vticks:
        minor_raw = ticks(minimum, maximum, vstep / (vticks + 1))
        minor = [minor_raw[v] for v in list(range(len(minor_raw))) if v % (vticks + 1) != 0]
    else:
        minor = []
    return minimum, maximum, major, minor


Direction = Gdk.SurfaceEdge


def _rgba_tuple(rgba) -> tuple[float, float, float, float]:
    """Convert a ``Gdk.RGBA`` or 4-tuple into a ``(r, g, b, a)`` tuple for Cairo."""
    if isinstance(rgba, Gdk.RGBA):
        return (rgba.red, rgba.green, rgba.blue, rgba.alpha)
    return tuple(rgba)


def _pixbuf_to_cairo_surface(pixbuf: GdkPixbuf.Pixbuf) -> cairo.ImageSurface:
    """Convert a ``GdkPixbuf.Pixbuf`` into a Cairo ``FORMAT_ARGB32`` image surface.

    Replaces the removed GTK 3 ``Gdk.cairo_set_source_pixbuf`` helper for
    :class:`Diagram` and :class:`Symbol` rendering in GTK 4.

    :param pixbuf: Source ``GdkPixbuf.Pixbuf`` image.
    :returns: Pre-multiplied ``cairo.ImageSurface`` in native-endian BGRA order.
    """
    width = pixbuf.get_width()
    height = pixbuf.get_height()
    n_channels = pixbuf.get_n_channels()
    rowstride = pixbuf.get_rowstride()
    raw = numpy.frombuffer(pixbuf.get_pixels(), dtype=numpy.uint8)
    rows = raw.reshape((height, rowstride))[:, : width * n_channels].reshape((height, width, n_channels))

    bgra = numpy.empty((height, width, 4), dtype=numpy.uint8)
    if n_channels == 4:
        alpha_f = rows[:, :, 3].astype(numpy.uint16)
        bgra[:, :, 0] = (rows[:, :, 2].astype(numpy.uint16) * alpha_f // 255).astype(numpy.uint8)
        bgra[:, :, 1] = (rows[:, :, 1].astype(numpy.uint16) * alpha_f // 255).astype(numpy.uint8)
        bgra[:, :, 2] = (rows[:, :, 0].astype(numpy.uint16) * alpha_f // 255).astype(numpy.uint8)
        bgra[:, :, 3] = rows[:, :, 3]
    else:
        bgra[:, :, 0] = rows[:, :, 2]
        bgra[:, :, 1] = rows[:, :, 1]
        bgra[:, :, 2] = rows[:, :, 0]
        bgra[:, :, 3] = 255

    buf = bytearray(bgra.tobytes())
    return cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, width, height, width * 4)


class BlankWidget(Gtk.DrawingArea):
    """Base Cairo-drawn GTK 4 widget delegating draws to :meth:`do_draw`."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.set_draw_func(self._on_draw)
        self.connect('notify', self.do_notify)

    def _on_draw(self, _area, cr, _width: int, _height: int) -> None:
        """GTK 4 ``Gtk.DrawingArea`` draw callback delegating to :meth:`do_draw`."""
        self.do_draw(cr)

    def do_draw(self, cr) -> None:
        """Draw widget contents onto ``cr``; subclasses override this method."""

    def do_notify(self, *args):
        self.queue_draw()

    def get_top_level(self):
        return self.get_root()


class FontMixin(object):
    # font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    # monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    # bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def on_realize(self, *args):
        # adjust style classes
        for k, v in FONT_SIZES.items():
            if k == self.font_size:
                self.add_css_class(v)
            else:
                self.remove_css_class(v)

        if self.monospace:
            self.add_css_class('mono-font')
        if self.bold:
            self.add_css_class('bold-font')


class Layout(Gtk.Fixed):
    __gtype_name__ = 'Layout'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class DisplayWindow(Gtk.Window):
    """Top-level GTK 4 operator Display window with header bar and menu."""

    __gtype_name__ = 'DisplayWindow'
    path = GObject.Property(type=str, default='')
    builder = GObject.Property(type=Gtk.Builder)
    macros = GObject.Property(type=str, default='')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.header = Gtk.HeaderBar()
        self.header.set_show_title_buttons(True)
        self.set_titlebar(self.header)

        self._title_label = Gtk.Label(label='GtkDM')
        self._title_label.add_css_class('title')
        self._subtitle_label = Gtk.Label(label='')
        self._subtitle_label.add_css_class('subtitle')
        self._subtitle_label.set_visible(False)
        title_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        title_box.append(self._title_label)
        title_box.append(self._subtitle_label)
        self.header.set_title_widget(title_box)

        button = Gtk.MenuButton(icon_name='open-menu-symbolic')
        self.header.pack_end(button)

        logo = Gtk.Image.new_from_icon_name('applications-engineering')
        self.header.pack_start(logo)
        self.add_css_class('gtkdm')

        # prepare application menu
        self._popover = Gtk.Popover()
        button.set_popover(self._popover)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(3)
        box.set_margin_bottom(3)
        box.set_margin_start(3)
        box.set_margin_end(3)
        self._popover.set_child(box)

        def _add_menu_item(label: str, callback) -> None:
            btn = Gtk.Button(label=label)
            btn.add_css_class('flat')
            btn.set_size_request(100, -1)
            btn.connect('clicked', lambda b: (self._popover.popdown(), callback(b)))
            box.append(btn)

        _add_menu_item('Edit ...', self.on_edit)
        _add_menu_item('Reload', self.on_reload)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        _add_menu_item('About GtkDM', self.on_about)
        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        _add_menu_item('Close', self.on_close)

        self.connect('notify::title', self._sync_title)
        self._sync_title()

    def _sync_title(self, *_args) -> None:
        """Synchronize the window title property into the header title label."""
        title = self.get_title()
        self._title_label.set_label(f'GtkDM - {title}' if title else 'GtkDM')

    def set_subtitle(self, text: str) -> None:
        """Set the header bar subtitle (typically the Display filename).

        :param text: Subtitle text to display.
        """
        self._subtitle_label.set_label(text or '')
        self._subtitle_label.set_visible(bool(text))

    def on_edit(self, btn):
        try:
            subprocess.Popen(['gtkdm-editor', self.path])
        except FileNotFoundError:
            logger.warn("GtkDM Editor not available")

    def on_reload(self, btn):
        Manager.embed_display(self, self.path, self.macros)

    def on_about(self, btn):
        about_dialog = Gtk.AboutDialog(transient_for=self, modal=True)
        about_dialog.set_program_name("GtkDM")
        about_dialog.set_logo_icon_name('applications-engineering')
        about_dialog.set_comments("Python-based Gtk Display Manager for \nEPICS Operator Screens")
        about_dialog.set_version(version.get_version())
        about_dialog.set_copyright("© 2019-{} Canadian Light Source, Inc.".format(datetime.now().year))
        about_dialog.set_license_type(Gtk.License.MIT_X11)
        about_dialog.set_authors(["Michel Fodje <michel.fodje@lightsource.ca>"])
        about_dialog.present()

    def on_close(self, btn):
        self.destroy()


def _align_from_float(val: float, scale: float) -> Gtk.Align:
    """Map legacy GTK 3 ``Gtk.Alignment`` align/scale floats to ``Gtk.Align``."""
    if scale >= 1.0:
        return Gtk.Align.FILL
    if val <= 0.25:
        return Gtk.Align.START
    if val >= 0.75:
        return Gtk.Align.END
    return Gtk.Align.CENTER


class DisplayFrame(Gtk.Box):
    """Container hosting an Embedded Display inside a parent Display."""

    __gtype_name__ = 'DisplayFrame'
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    yalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='Y-Alignment')
    xscale = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0, nick='X-Scale')
    yscale = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0, nick='Y-Scale')
    display = GObject.Property(type=str, default='', nick='Default Display')
    macros = GObject.Property(type=str, default='', nick='Default Macros')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_css_class('display-frame')
        self._embedded_child: Gtk.Widget | None = None
        for prop in ('xalign', 'yalign', 'xscale', 'yscale'):
            self.connect(f'notify::{prop}', lambda *_a: self._apply_child_alignment())
        self.connect('realize', self.on_realize)

    def get_child(self) -> Gtk.Widget | None:
        """Return the currently embedded child widget, or ``None``."""
        return self._embedded_child

    def set_child(self, child: Gtk.Widget | None) -> None:
        """Replace the embedded child widget hosted inside this frame.

        :param child: New child widget to embed, or ``None`` to clear.
        """
        if self._embedded_child is not None:
            self.remove(self._embedded_child)
            self._embedded_child = None
        if child is not None:
            self._embedded_child = child
            self._apply_child_alignment()
            self.append(child)

    def _apply_child_alignment(self) -> None:
        """Apply ``xalign``/``yalign``/``xscale``/``yscale`` to the embedded child."""
        child = self._embedded_child
        if child is None:
            return
        child.set_halign(_align_from_float(self.xalign, self.xscale))
        child.set_valign(_align_from_float(self.yalign, self.yscale))
        child.set_hexpand(self.xscale > 0)
        child.set_vexpand(self.yscale > 0)

    def on_realize(self, obj):
        top_level = self.get_root()
        if self.display and isinstance(top_level, DisplayWindow):
            try:
                self.display = self.display.format(**utils.parse_macro_spec(self.macros))
            except KeyError as e:
                logger.warn('Macro {} not specified for display "{}": {}'.format(e, self.display, self.macros))
            Manager.embed_display(self, self.display, macros_spec=self.macros)


class TextMonitor(FontMixin, Gtk.Box):
    __gtype_name__ = 'TextMonitor'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')
    colors = GObject.Property(type=str, default="", nick='Value Colors')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=1.0, nick='X-Alignment')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    prec = GObject.Property(type=int, default=-1, minimum=-1, maximum=10, nick='Precision')
    sci = GObject.Property(type=bool, default=False, nick='Sci. Format')
    show_units = GObject.Property(type=bool, default=True, nick='Show Units')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, channel_factory=None, scheduler=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self._scheduler = scheduler
        self.add_css_class('text-monitor')
        self.label = Gtk.Label(label='...', hexpand=True)
        self.label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        self.append(self.label)
        self.binding: PVBinding | None = None
        self.connect('realize', self.on_realize)
        self.bind_property(
            'xalign', self.label, 'xalign',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.palette = ColorSequence(self.colors)

    def on_realize(self, obj):
        self.palette = ColorSequence(self.colors)
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                scheduler=self._scheduler,
                on_change=self.on_change,
                throttle_ms=int(UPDATE_INTERVAL * 1000),
            )

        super().on_realize(obj)

    def on_change(self, value):
        if self.binding is None:
            return
        color = self.palette[value] if self.colors else None
        text = self.binding.format_value(
            value,
            prec=self.prec,
            sci=self.sci,
            show_units=bool(self.show_units),
            color=color,
            markup=True,
        )
        self.label.set_markup(text)


class ArrayMonitor(TextMonitor):
    __gtype_name__ = 'ArrayMonitor'

    index = GObject.Property(type=int, default=0, nick='Show Index')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def on_change(self, value):
        if self.binding is not None:
            count = self.binding.metadata.count
            if count > 1 and value is not None:
                value = value[self.index % count]
        super().on_change(value)


class TextPanel(FontMixin, Gtk.Box):
    __gtype_name__ = 'TextPanel'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    label = GObject.Property(type=str, default='', nick='Label')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')
    colors = GObject.Property(type=str, default="", nick='Value Colors')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    prec = GObject.Property(type=int, default=-1, minimum=-1, maximum=10, nick='Precision')
    sci = GObject.Property(type=bool, default=False, nick='Sci. Format')
    show_units = GObject.Property(type=bool, default=True, nick='Show Units')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, channel_factory=None, scheduler=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self._scheduler = scheduler
        self.add_css_class('text-panel')
        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, vexpand=True)
        self.desc_label = Gtk.Label(label='<descr>', xalign=0.0, hexpand=True)
        self.value_label = Gtk.Label(label='<value>', hexpand=True, vexpand=True)
        self.box.append(self.desc_label)
        self.box.append(self.value_label)
        self.append(self.box)
        self.binding: PVBinding | None = None
        self.connect('realize', self.on_realize)
        self.bind_property(
            'xalign', self.value_label, 'xalign',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'label', self.desc_label, 'label',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.palette = ColorSequence(self.colors)

        self.value_label.add_css_class('value')
        self.desc_label.add_css_class('desc')

    def on_realize(self, obj):
        self.palette = ColorSequence(self.colors)
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                scheduler=self._scheduler,
                on_change=self.on_change,
                desc_fallback=not self.label,
                on_desc=self.on_label_change,
                throttle_ms=int(UPDATE_INTERVAL * 1000),
            )
        super().on_realize(obj)

    def on_label_change(self, value):
        self.props.label = value

    def on_change(self, value):
        if self.binding is None:
            return
        color = self.palette[value] if self.colors else None
        text = self.binding.format_value(
            value,
            prec=self.prec,
            sci=self.sci,
            show_units=bool(self.show_units),
            color=color,
            markup=True,
        )
        self.value_label.set_markup(text)

class TextLabel(FontMixin, Gtk.Box):
    __gtype_name__ = 'TextLabel'

    text = GObject.Property(type=str, default='Label', nick='Label')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.label = Gtk.Label(label='Label', hexpand=True)
        self.bind_property('text', self.label, 'label', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)
        self.bind_property(
            'xalign', self.label, 'xalign',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.append(self.label)
        self.connect('realize', self.on_realize)

    def on_realize(self, obj):
        super().on_realize(obj)


class DateLabel(FontMixin, Gtk.Box):
    __gtype_name__ = 'DateLabel'

    format = GObject.Property(type=str, default='%a %b %d, %X', nick='Date/Time Format')
    refresh = GObject.Property(type=float, default=1, minimum=.1, maximum=10, nick='Redraw Freq (hz)')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timer_id: int | None = None

        self.label = Gtk.Label(label='', hexpand=True)
        self.bind_property(
            'xalign', self.label, 'xalign',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.append(self.label)
        self.connect('realize', self.on_realize)
        self.connect('unrealize', self._on_unrealize)

    def update(self):
        self.label.set_text(datetime.now().strftime(self.format))
        return True

    def on_realize(self, obj):
        self.update()
        if self._timer_id is None:
            interval_ms = max(1, int(1000.0 / self.refresh))
            self._timer_id = GLib.timeout_add(interval_ms, self.update)
        super().on_realize(obj)

    def _on_unrealize(self, *_args) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None


class LineMonitor(BlankWidget):
    __gtype_name__ = 'LineMonitor'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    line_width = GObject.Property(type=float, minimum=0.1, maximum=100.0, default=1.0, nick='Width')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')
    colors = GObject.Property(type=str, default="K", nick='Value Colors')
    arrow = GObject.Property(type=bool, default=False, nick='Arrow')
    arrow_size = GObject.Property(type=int, minimum=1, maximum=10, default=2, nick='Arrow Size')
    direction = GObject.Property(type=Direction, default=Direction.EAST, nick='Direction')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.add_css_class('line')
        self.set_size_request(40, 40)
        self.binding: PVBinding | None = None
        self.palette = ColorSequence(self.colors)
        self.connect('realize', self.on_realize)

    def get_coords(self):
        width = self.get_width()
        height = self.get_height()
        x1 = x2 = y1 = y2 = 0
        if self.direction in [Direction.NORTH, Direction.SOUTH]:
            x1 = x2 = width / 2
        elif self.direction in [Direction.WEST, Direction.NORTH_WEST, Direction.SOUTH_WEST]:
            x1 = width
        elif self.direction in [Direction.EAST, Direction.NORTH_EAST, Direction.SOUTH_EAST]:
            x2 = width

        if self.direction in [Direction.NORTH, Direction.NORTH_WEST, Direction.NORTH_EAST]:
            y1 = height
        elif self.direction in [Direction.SOUTH, Direction.SOUTH_WEST, Direction.SOUTH_EAST]:
            y2 = height
        elif self.direction in [Direction.EAST, Direction.WEST]:
            y1 = y2 = height / 2

        return pix(x1), pix(y1), pix(x2), pix(y2)

    def do_draw(self, cr):
        # draw line
        x1, y1, x2, y2 = self.get_coords()

        if not self.color:
            self.props.color = self.get_color()

        cr.set_source_rgba(*_rgba_tuple(self.color))
        cr.set_line_width(self.line_width)

        cr.move_to(x1, y1)  # top left of the widget
        cr.line_to(x2, y2)
        cr.stroke()

        if self.arrow:
            w = self.arrow_size * 5
            ang = atan2(y2 - y1, x2 - x1) + pi
            a = pi / 12

            ax1 = x2 + w * cos(ang - a)
            ay1 = y2 + w * sin(ang - a)
            ax2 = x2 + w * cos(ang + a)
            ay2 = y2 + w * sin(ang + a)

            cr.move_to(x2, y2)
            cr.line_to(ax1, ay1)
            cr.stroke()
            cr.move_to(x2, y2)
            cr.line_to(ax2, ay2)
            cr.stroke()

    def on_realize(self, widget):
        self.palette = ColorSequence(self.colors)
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
            )

    def on_change(self, value):
        self.color = self.palette(int(value))


class Byte(BlankWidget):
    __gtype_name__ = 'Byte'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    offset = GObject.Property(type=int, minimum=0, maximum=4, default=0, nick='Byte Offset')
    count = GObject.Property(type=int, minimum=1, maximum=16, default=8, nick='Bit Count')
    shift = GObject.Property(type=int, minimum=0, maximum=16, default=0, nick='Bit Shift')
    inverted = GObject.Property(type=bool, default=False, nick='Inverted')
    big_endian = GObject.Property(type=bool, default=False, nick='Big-Endian')
    labels = GObject.Property(type=str, default='', nick='Labels')
    colors = GObject.Property(type=str, default="AG", nick='Value Colors')
    columns = GObject.Property(type=int, minimum=1, maximum=8, default=1, nick='Columns')
    size = GObject.Property(type=int, minimum=5, maximum=50, default=10, nick='LED Size')
    spacing = GObject.Property(type=int, minimum=0, maximum=50, default=4, nick='Spacing')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.add_css_class('byte')
        self.binding: PVBinding | None = None
        self._view_bits = '0' * self.count
        self._view_labels = [''] * self.count

        self.theme = {
            'border': Gdk.RGBA(red=0.0, green=0.0, blue=0.0, alpha=1.0),
            'fill': Gdk.RGBA(red=1.0, green=1.0, blue=1.0, alpha=1.0),
        }
        self.connect('realize', self.on_realize)
        self.palette = ColorSequence(self.colors)

    def do_draw(self, cr):
        width = self.get_width()
        actual_count = len([l for l in self._view_labels if l.strip()])
        if actual_count <= 0:
            return
        stride = ceil(actual_count / self.columns)
        col_width = width / self.columns

        # draw boxes
        self.theme['label'] = self.get_color()

        cr.set_line_width(0.75)
        pos = 0
        for i in range(self.count):
            if not self._view_labels[i].strip(): continue
            x = pix((pos // stride) * col_width + self.spacing)
            y = pix(self.spacing + (pos % stride) * (self.size + self.spacing))
            cr.rectangle(x, y, self.size, self.size)
            if i < len(self._view_bits):
                color = self.palette(int(self._view_bits[i]))
                cr.set_source_rgba(*_rgba_tuple(color))
                cr.fill_preserve()
            cr.set_source_rgba(*_rgba_tuple(self.theme['border']))
            cr.stroke()

            if i < len(self._view_labels):
                cr.set_source_rgba(*_rgba_tuple(self.theme['label']))
                label = self._view_labels[i]
                layout = self.create_pango_layout(label)
                ink, logical = layout.get_pixel_extents()
                cr.move_to(self.spacing + x + self.size, y + self.size / 2 - logical.height / 2)
                PangoCairo.show_layout(cr, layout)
            pos += 1

    def on_realize(self, widget):
        self.palette = ColorSequence(self.colors)
        labels = [v.strip() for v in self.labels.split(',')]
        self._view_labels = labels + (self.count - len(labels)) * ['']
        actual_count = len([l for l in self._view_labels if l.strip()])

        stride = ceil(actual_count / self.columns)
        height = stride * self.size + (stride + 1) * self.spacing
        self.set_size_request(self.get_width() or -1, int(height))
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
            )

    def on_change(self, value):
        bit_string = f'{numpy.int32(value):064b}'[::-1]
        byte_strings = [bit_string[i:i + 8] for i in range(0, 64, 8)]
        if self.big_endian:
            bit_string = "".join(byte_strings[::-1])

        start = self.offset * 8 + self.shift
        end = start + self.count
        self._view_bits = bit_string[start:end]

        if self.inverted:
            self._view_bits = self._view_bits[::-1]

        self.queue_draw()


class Indicator(BlankWidget):
    __gtype_name__ = 'Indicator'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    label = GObject.Property(type=str, default='', nick='Label')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    colors = GObject.Property(type=str, default="AG", nick='Value Colors')
    size = GObject.Property(type=int, minimum=5, maximum=50, default=10, nick='LED Size')
    spacing = GObject.Property(type=int, minimum=0, maximum=50, default=4, nick='Spacing')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.add_css_class('indicator')
        self.binding: PVBinding | None = None
        self.palette = ColorSequence(self.colors)
        self.theme = {
            'border': Gdk.RGBA(red=0.0, green=0.0, blue=0.0, alpha=1.0),
            'fill': self.palette(0),
        }
        self.connect('realize', self.on_realize)

    def do_draw(self, cr):
        self.theme['label'] = self.get_color()

        cr.set_line_width(0.75)
        cr.set_source_rgba(*_rgba_tuple(self.theme['fill']))
        x = pix(self.spacing)
        y = pix(self.spacing / 2)

        cr.rectangle(x, y, self.size, self.size)
        cr.fill_preserve()
        cr.set_source_rgba(*_rgba_tuple(self.theme['border']))
        cr.stroke()

        cr.set_source_rgba(*_rgba_tuple(self.theme['label']))
        label = '<label>' if not is_live_channel_factory() and not self.label else self.label
        layout = self.create_pango_layout(label)
        ink, logical = layout.get_pixel_extents()
        cr.move_to(self.spacing + x + self.size, y + self.size / 2 - logical.height / 2)
        PangoCairo.show_layout(cr, layout)

    def on_realize(self, widget):
        self.palette = ColorSequence(self.colors)
        self.set_size_request(self.get_width() or -1, self.size + self.spacing)
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
                desc_fallback=not self.label,
                on_desc=self.on_label_change,
            )

    def on_label_change(self, value):
        self.props.label = value
        self.queue_draw()

    def on_change(self, value):
        self.theme['fill'] = self.palette(int(value))
        self.queue_draw()


class ScaleControl(FontMixin, Gtk.Box):
    __gtype_name__ = 'ScaleControl'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    minimum = GObject.Property(type=float, default=0., nick='Minimum')
    maximum = GObject.Property(type=float, default=100., nick='Maximum')
    increment = GObject.Property(type=float, default=1., nick='Increment')
    digits = GObject.Property(type=int, minimum=0, maximum=5, default=1, nick='Decimals')
    marks = GObject.Property(type=int, minimum=0, maximum=10, default=2, nick='Marks')
    orientation = GObject.Property(type=Gtk.Orientation, default=Gtk.Orientation.HORIZONTAL, nick='Orientation')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    inverted = GObject.Property(type=bool, default=False, nick='Inverted')
    labels = GObject.Property(type=str, default='', nick='Mark Labels')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.adjustment = Gtk.Adjustment(value=50, lower=0, upper=100, step_increment=1, page_increment=0, page_size=0)
        self.scale = Gtk.Scale(hexpand=True, vexpand=True)
        self.scale.set_adjustment(self.adjustment)
        self.adjustment.connect('value-changed', self.on_value_set)
        self.connect('realize', self.on_realize)
        self.append(self.scale)
        self.bind_property(
            'orientation', self.scale, 'orientation',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'inverted', self.scale, 'inverted',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'maximum', self.adjustment, 'upper',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'minimum', self.adjustment, 'lower',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'increment', self.adjustment, 'step-increment',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'digits', self.scale, 'digits',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        for signal in ['notify::marks', 'notify::digits', 'notify::labels']:
            self.connect(signal, self.update_marks)
        self.set_sensitive(False)

    def update_marks(self, *args):
        position = Gtk.PositionType.TOP if self.orientation == Gtk.Orientation.HORIZONTAL else Gtk.PositionType.LEFT
        self.scale.clear_marks()
        mark_labels = [v.strip() for v in re.split(r'[,|;]', self.labels)] if self.labels else []
        for i, mark_value in enumerate(numpy.linspace(self.minimum, self.maximum, self.marks)):
            if not mark_labels:
                label = f'{{:0.{self.props.digits}f}}'.format(mark_value)
            elif i < len(mark_labels):
                if mark_labels[i] == '#':
                    label = f'{{:0.{self.props.digits}f}}'.format(mark_value)
                elif mark_labels[i]:
                    label = mark_labels[i]
                else:
                    label = None
            else:
                label = None
            self.scale.add_mark(mark_value, position, label)

    def on_realize(self, obj):
        value_pos = Gtk.PositionType.BOTTOM if self.orientation == Gtk.Orientation.HORIZONTAL else Gtk.PositionType.RIGHT
        self.scale.props.value_pos = value_pos
        self.update_marks()
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
            )
        else:
            self.adjustment.set_value(self.minimum)
        super().on_realize(obj)

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            self.adjustment.set_value(value)

    def on_value_set(self, obj):
        if self.binding is not None:
            self.binding.write(self.adjustment.props.value)


class TweakControl(Gtk.Box):
    __gtype_name__ = 'TweakControl'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    minimum = GObject.Property(type=float, default=0., nick='Minimum')
    maximum = GObject.Property(type=float, default=100., nick='Maximum')
    increment = GObject.Property(type=float, default=1., nick='Increment')
    digits = GObject.Property(type=int, minimum=0, maximum=5, default=1, nick='Decimals')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    use_limits = GObject.Property(type=bool, default=False, nick='Use PV Limits')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None

        self.tweak = Gtk.SpinButton(hexpand=True)
        self.adjustment = self.tweak.get_adjustment()
        self.tweak.connect('value-changed', self.on_value_set)

        self.connect('realize', self.on_realize)
        self.append(self.tweak)
        self.set_sensitive(False)
        self.bind_property(
            'maximum', self.adjustment, 'upper',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'minimum', self.adjustment, 'lower',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'increment', self.adjustment, 'step-increment',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'digits', self.tweak, 'digits',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )

    def on_realize(self, obj):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
                on_active=self.on_active,
            )

    def on_active(self, connected):
        """Apply control limits from :class:`ChannelMetadata` when ``use_limits`` is enabled."""
        if (
            connected
            and self.use_limits
            and self.binding is not None
            and self.binding.metadata.ctrl_limits is not None
        ):
            lo, hi = self.binding.metadata.ctrl_limits
            with self.binding.applying_update():
                self.props.minimum = lo
                self.props.maximum = hi

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            self.tweak.set_value(value)

    def on_value_set(self, obj):
        if self.binding is not None:
            self.binding.write(self.tweak.get_value())


class TextControl(Gtk.Box):
    __gtype_name__ = 'TextControl'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    editable = GObject.Property(type=bool, default=True, nick='Editable')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    prec = GObject.Property(type=int, default=-1, minimum=-1, maximum=10, nick='Precision')
    sci = GObject.Property(type=bool, default=False, nick='Sci. Format')
    restore = GObject.Property(type=bool, default=True, nick='Restore Value')

    def __init__(self, *args, channel_factory=None, scheduler=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self._scheduler = scheduler
        self.binding: PVBinding | None = None
        self.connect('realize', self.on_realize)
        self.entry = Gtk.Entry(width_chars=5, hexpand=True)
        self.bind_property(
            'xalign', self.entry, 'xalign',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'editable', self.entry, 'editable',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'editable', self.entry, 'sensitive',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.bind_property(
            'editable', self.entry, 'can-focus',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.entry.connect('activate', self.on_activate)
        focus_ctrl = Gtk.EventControllerFocus()
        focus_ctrl.connect('leave', self.on_focus_out)
        focus_ctrl.connect('enter', self.disable_restore)
        self.entry.add_controller(focus_ctrl)
        self.append(self.entry)
        self.set_sensitive(False)

    def on_realize(self, obj):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=bool(self.alarm),
                scheduler=self._scheduler,
                on_change=self.on_change,
                restore_delay_ms=5000,
                on_restore=self.restore_value,
            )

    def disable_restore(self, *args, **kwargs):
        if self.binding is not None:
            self.binding.cancel_restore()

    def on_focus_out(self, *args):
        if self.restore and self.binding is not None:
            self.binding.schedule_restore()

    def restore_value(self):
        if self.binding is not None:
            self.on_change(self.binding.channel.value)

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            self.entry.set_text(
                self.binding.format_value(
                    value,
                    prec=self.prec,
                    sci=self.sci,
                    show_units=False,
                )
            )

    def on_activate(self, entry):
        if self.binding is not None:
            self.binding.write(self.entry.get_text())


class TextEntryMonitor(Gtk.Box):
    __gtype_name__ = 'TextEntryMonitor'
    tgt_channel = GObject.Property(type=str, default='', nick='Target PV')
    fbk_channel = GObject.Property(type=str, default='', nick='Feedback PV')
    color = GObject.Property(type=Gdk.RGBA, nick='Color')
    colors = GObject.Property(type=str, default="", nick='Value Colors')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    prec = GObject.Property(type=int, default=-1, minimum=-1, maximum=10, nick='Precision')
    sci = GObject.Property(type=bool, default=False, nick='Sci. Format')
    restore = GObject.Property(type=bool, default=True, nick='Restore Value')
    show_units = GObject.Property(type=bool, default=True, nick='Show Units')

    def __init__(self, *args, channel_factory=None, scheduler=None, copy_text=None, **kwargs):
        kwargs.setdefault('orientation', Gtk.Orientation.HORIZONTAL)
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self._scheduler = scheduler
        self._copy_text = copy_text
        self.binding: MultiPVBinding | None = None
        self.connect('realize', self.on_realize)
        target = Gtk.Entry(width_chars=6, hexpand=True)
        self.entries = {
            'target': target,
            'feedback': Gtk.Entry(width_chars=6, editable=False, can_focus=False, hexpand=True)
        }

        for entry in self.entries.values():
            self.append(entry)
            self.bind_property(
                'xalign', entry, 'xalign',
                GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
                )

        self.entries['target'].connect('activate', self.on_activate)
        focus_ctrl = Gtk.EventControllerFocus()
        focus_ctrl.connect('leave', self.on_focus_out)
        focus_ctrl.connect('enter', self.disable_restore)
        self.entries['target'].add_controller(focus_ctrl)

        self.add_css_class('linked')
        self.entries['feedback'].add_css_class('feedback')
        self.set_sensitive(False)

    def on_alarm(self, name, alarm):
        if self.alarm:
            apply_alarm_classes(self.entries[name], alarm)

    def _on_feedback_active(self, connected):
        """Toggle ``gtkdm-inactive`` on the feedback entry when feedback connects/disconnects."""
        if connected:
            self.entries['feedback'].remove_css_class('gtkdm-inactive')
        else:
            self.entries['feedback'].add_css_class('gtkdm-inactive')
        self.entries['feedback'].queue_draw()

    def on_realize(self, obj):
        if not self.tgt_channel:
            return
        fbk = self.fbk_channel or self.tgt_channel
        if self.binding is not None:
            self.binding.close()
        throttle = int(UPDATE_INTERVAL * 1000)
        self.binding = MultiPVBinding(
            {'target': self.tgt_channel, 'feedback': fbk},
            primary_role='target',
            channel_factory=self._channel_factory,
            scheduler=self._scheduler,
            deduplicate=True,
            on_change={
                'target': lambda v: self.on_field_change('target', v),
                'feedback': lambda v: self.on_field_change('feedback', v),
            },
            on_active={'feedback': self._on_feedback_active},
            on_alarm={
                'target': lambda a: self.on_alarm('target', a),
                'feedback': lambda a: self.on_alarm('feedback', a),
            },
            throttle_ms={'target': throttle, 'feedback': throttle},
            restore_delay_ms=5000,
            on_restore=self.restore_value,
        )
        attach_widget(
            self,
            self.binding,
            is_control=True,
            alarm_enabled=False,
            tooltip_targets=[
                (self.entries['target'], self.tgt_channel),
                (self.entries['feedback'], fbk),
            ],
            copy_text=self._copy_text,
        )

    def disable_restore(self, *args, **kwargs):
        if self.binding is not None:
            self.binding.cancel_restore()

    def on_focus_out(self, *args):
        if self.restore and self.binding is not None:
            self.binding.schedule_restore()

    def restore_value(self):
        if self.binding is not None:
            self.on_field_change('target', self.binding.channel('target').value)

    def on_field_change(self, name, value):
        if self.binding is None:
            return
        ch = self.binding.channel(name)
        show_units = (name == 'feedback' and bool(self.show_units))
        text = format_value(
            value,
            ch.metadata,
            is_active=ch.is_active(),
            char_value=ch.char_value,
            prec=self.prec,
            sci=self.sci,
            show_units=show_units,
        )
        with self.binding.applying_update():
            self.entries[name].set_text(text)

    def on_activate(self, entry):
        if self.binding is not None:
            self.binding.write('target', self.entries['target'].get_text())


class CommandButton(Gtk.Box):
    __gtype_name__ = 'CommandButton'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    label = GObject.Property(type=str, default='', nick='Label')
    icon_name = GObject.Property(type=str, default='', nick='Icon Name')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.button = Gtk.Button()
        self.connect('realize', self.on_realize)
        self.button.connect('clicked', self.on_clicked)
        self.bind_property(
            'label', self.button, 'label',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.button.set_hexpand(True)
        self.append(self.button)
        self.set_sensitive(False)
        self.add_css_class('gtkdm-button')
        self.button.add_css_class('button')

    def on_clicked(self, button):
        if self.binding is not None:
            self.binding.write(1)

    def on_realize(self, obj):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=False,
                desc_fallback=not (self.label or self.icon_name),
                on_desc=self.on_label_change,
            )

        label = '<label>' if not is_live_channel_factory() and not (self.label or self.icon_name) else self.label
        if self.icon_name and label:
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            content.append(Gtk.Image.new_from_icon_name(self.icon_name))
            content.append(Gtk.Label(label=label))
            self.button.set_child(content)
        elif self.icon_name:
            self.button.set_icon_name(self.icon_name)
        elif label:
            self.button.set_label(label)

    def on_label_change(self, value):
        self.props.label = value
        self.queue_draw()


class OnOffButton(Gtk.Box):
    __gtype_name__ = 'OnOffButton'
    # channels
    on_channel = GObject.Property(type=str, default='', nick='On PV')
    off_channel = GObject.Property(type=str, default='', nick='Off PV')
    state_channel = GObject.Property(type=str, default='', nick='State PV')
    # values
    on_value = GObject.Property(type=int, default=0, nick='On Value')
    off_value = GObject.Property(type=int, default=1, nick='Off Value')
    on_state_value = GObject.Property(type=int, default=0, nick='On State')
    off_state_value = GObject.Property(type=int, default=1, nick='Off State')
    # labels
    on_label = GObject.Property(type=str, default='↑', nick='On Label')
    off_label = GObject.Property(type=str, default='↓', nick='Off Label')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: MultiPVBinding | None = None
        self.add_css_class('tiny')
        self.button = Gtk.Button(hexpand=True)
        self.state = None
        self.registry = {}

        self.connect('realize', self.on_realize)
        self.button.connect('clicked', self.on_clicked)
        self.bind_property(
            'on_label', self.button, 'label',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.append(self.button)
        self.set_sensitive(False)
        self.add_css_class('gtkdm-button')
        self.button.add_css_class('button')

    def on_clicked(self, button):
        if self.binding is not None and self.binding.is_connected and self.state:
            spec = self.registry[self.state]
            self.binding.write(spec['role'], spec['value'])

    def on_state_change(self, value):
        self.state = None
        self.button.set_sensitive(False)

        for cls in ['on-btn', 'off-btn']:
            self.remove_css_class(cls)

        for state, spec in self.registry.items():
            if value == spec['state']:
                self.state = state
                self.button.set_label(spec['label'])
                self.button.set_sensitive(True)
                self.add_css_class(f'{self.state}-btn')

    def on_realize(self, obj):
        self.registry = {
            'on': {
                'role': 'off',
                'value': self.off_value,
                'state': self.on_state_value,
                'label': self.off_label,
            },
            'off': {
                'role': 'on',
                'value': self.on_value,
                'state': self.off_state_value,
                'label': self.on_label,
            },
        }
        self.button.set_label(self.on_label)
        if self.state_channel:
            if self.binding is not None:
                self.binding.close()
            self.binding = MultiPVBinding(
                {
                    'state': self.state_channel,
                    'on': self.on_channel,
                    'off': self.off_channel,
                },
                primary_role='state',
                channel_factory=self._channel_factory,
                deduplicate=True,
                on_change={'state': self.on_state_change},
            )
            attach_widget(self, self.binding, is_control=True, alarm_enabled=False)


class OnOffSwitch(Gtk.Box):
    __gtype_name__ = 'OnOffSwitch'
    # channels
    on_channel = GObject.Property(type=str, default='', nick='On PV')
    off_channel = GObject.Property(type=str, default='', nick='Off PV')
    state_channel = GObject.Property(type=str, default='', nick='State PV')
    # values
    on_value = GObject.Property(type=int, default=1, nick='On Value')
    off_value = GObject.Property(type=int, default=0, nick='Off Value')
    on_state_value = GObject.Property(type=int, default=1, nick='On State')
    off_state_value = GObject.Property(type=int, default=0, nick='Off State')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: MultiPVBinding | None = None
        self.add_css_class('on-off')
        self.add_css_class('tiny')
        self.button = Gtk.Switch()

        self.registry = {}
        self.connect('realize', self.on_realize)
        self.button.connect('state-set', self.on_switch_change)
        self.append(self.button)
        self.set_sensitive(False)

    def on_switch_change(self, button, value):
        if self.binding is not None and self.binding.is_connected:
            for spec in self.registry.values():
                if value == spec['active']:
                    self.binding.write(spec['role'], spec['value'])
                    break
        return True

    def on_state_change(self, value):
        if self.binding is None:
            return
        for spec in self.registry.values():
            if value == spec['state']:
                with self.binding.applying_update():
                    self.button.set_state(spec['active'])
                break

    def on_realize(self, obj):
        self.registry = {
            'on': {
                'role': 'on',
                'value': self.on_value,
                'state': self.on_state_value,
                'active': True,
            },
            'off': {
                'role': 'off',
                'value': self.off_value,
                'state': self.off_state_value,
                'active': False,
            },
        }
        if self.state_channel:
            if self.binding is not None:
                self.binding.close()
            self.binding = MultiPVBinding(
                {
                    'state': self.state_channel,
                    'on': self.on_channel,
                    'off': self.off_channel,
                },
                primary_role='state',
                channel_factory=self._channel_factory,
                deduplicate=True,
                on_change={'state': self.on_state_change},
            )
            attach_widget(self, self.binding, is_control=True, alarm_enabled=False)


class MessageButton(CommandButton):
    __gtype_name__ = 'MessageButton'
    value = GObject.Property(type=str, default='', nick='Value')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def on_clicked(self, button):
        if self.binding is not None:
            self.binding.write(self.value)


class ChoiceButton(Gtk.Box):
    __gtype_name__ = 'ChoiceButton'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    labels = GObject.Property(type=str, default='', nick='Labels')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')

    def __init__(self, *args, channel_factory=None, **kwargs):
        kwargs.setdefault('orientation', Gtk.Orientation.VERTICAL)
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.box = Gtk.Box(orientation=self.get_orientation(), hexpand=True)
        self.connect('realize', self.on_realize)
        self.menu_labels = []
        self.bind_property(
            'orientation', self.box, 'orientation',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.buttons = [Gtk.ToggleButton(label='One'), Gtk.ToggleButton(label='Two')]
        self._button_entries = list(enumerate(self.buttons))
        for i, btn in self._button_entries:
            self.box.append(btn)
            btn.connect('toggled', self.on_toggled, i)
        self.append(self.box)
        self.set_sensitive(False)
        self.box.add_css_class('linked')

    def on_toggled(self, button, i):
        if self.binding is not None and button.get_active():
            self.binding.write(i)

    def on_realize(self, obj):
        if self.labels.strip():
            self.menu_labels = [v.strip() for v in re.split(r'[,|;]', self.labels)]

        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=bool(self.alarm),
                on_active=self.on_active,
                on_change=self.on_change,
            )

    def on_active(self, connected):
        if not connected or self.binding is None:
            return
        enum_strs = self.binding.metadata.enum_strs
        labels = enum_strs if (enum_strs and not self.menu_labels) else self.menu_labels
        if not labels:
            return

        with self.binding.applying_update():
            for btn in self.buttons:
                self.box.remove(btn)
            self.buttons = []
            self._button_entries = []
            for i, label in enumerate(labels):
                if label:
                    btn = Gtk.ToggleButton(label=label)
                    btn.connect('toggled', self.on_toggled, i)
                    self.buttons.append(btn)
                    self._button_entries.append((i, btn))
                    self.box.append(btn)

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            for idx, btn in self._button_entries:
                btn.set_active(idx == value)


class ChoiceMenu(Gtk.Box):
    __gtype_name__ = 'ChoiceMenu'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    labels = GObject.Property(type=str, default='', nick='Labels')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.model = Gtk.StringList()
        self.box = Gtk.DropDown(model=self.model, hexpand=True)
        self.connect('realize', self.on_realize)
        self.box.connect('notify::selected', self.on_toggled)
        self.menu_labels = []
        self.append(self.box)
        self.box.add_css_class('linked')
        self.set_sensitive(False)

    def on_toggled(self, *_args):
        if self.binding is not None:
            active = self.box.get_selected()
            if active != Gtk.INVALID_LIST_POSITION:
                self.binding.write(int(active))

    def on_realize(self, obj):
        if self.labels.strip():
            self.menu_labels = [v.strip() for v in re.split(r'[,|;]', self.labels)]
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=False,
                on_active=self.on_active,
                on_change=self.on_change,
            )

    def on_active(self, connected):
        if not connected or self.binding is None:
            return
        enum_strs = self.binding.metadata.enum_strs
        labels = enum_strs if (enum_strs and not self.menu_labels) else self.menu_labels
        items = [label for label in labels if label]
        with self.binding.applying_update():
            self.model.splice(0, self.model.get_n_items(), items)

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            self.box.set_selected(int(value))


class ShellButton(Gtk.Box):
    __gtype_name__ = 'ShellButton'
    command = GObject.Property(type=str, default='', nick='Shell Command')
    label = GObject.Property(type=str, default='', nick='Label')
    icon_name = GObject.Property(type=str, default='', nick='Icon Name')
    multiple = GObject.Property(type=bool, default=False, nick='Allow Multiple')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.add_css_class('tiny')
        self.button = Gtk.Button(hexpand=True)
        self.button.connect('clicked', self.on_clicked)
        self.append(self.button)
        self.proc = None
        self.bind_property(
            'label', self.button, 'label',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.add_css_class('gtkdm-button')
        self.button.add_css_class('button')

    def on_clicked(self, button):
        if self.command:
            if self.proc:
                self.proc.poll()
            if self.multiple or self.proc is None or self.proc.returncode is not None:
                cmds = shlex.split(self.command)
                if shutil.which(cmds[0]) is not None:
                    self.proc = subprocess.Popen(cmds, stdout=subprocess.DEVNULL)
                else:
                    logger.error(f"{cmds[0]} not found!")


class Gauge(BlankWidget):
    __gtype_name__ = 'Gauge'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    angle = GObject.Property(type=int, minimum=90, maximum=335, default=270, nick='Angle')
    step = GObject.Property(type=float, default=10., nick='Step Size')
    ticks = GObject.Property(type=int, default=5, nick='Ticks/Step')
    minimum = GObject.Property(type=float, default=0., nick='Minimum')
    maximum = GObject.Property(type=float, default=100., nick='Maximum')
    label = GObject.Property(type=str, default='', nick='Label')
    units = GObject.Property(type=bool, default=True, nick='Show Units')
    levels = GObject.Property(type=bool, default=False, nick='Show Levels')
    colors = GObject.Property(type=str, default='GOR', nick='Colors')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.add_css_class('gauge')
        self.set_size_request(120, 100)
        self.binding: PVBinding | None = None
        self.value = 0
        self.units_label = 'mA'
        self.connect('realize', self.on_realize)
        self.palette = ColorSequence(self.colors)
        self.alarm_limits: tuple[float, float, float, float] | None = None

    def do_draw(self, cr):
        x = self.get_width() / 2
        y = self.get_height() / 2
        r = 4 * x / 6

        color = _rgba_tuple(self.get_color())
        cr.set_source_rgba(*color)
        cr.set_line_width(0.75)

        minimum = (self.minimum // self.step) * self.step
        maximum = ceil(self.maximum // self.step) * self.step

        half_angle = self.angle / 2
        start_angle = numpy.radians(270 - half_angle)
        end_angle = numpy.radians(270 + half_angle)
        offset = r * sin(90 - numpy.radians(half_angle)) / 2
        angle_scale = (end_angle - start_angle) / (maximum - minimum)
        tick_width = 12
        y += offset
        cr.arc(x, y, r, start_angle, end_angle)
        cr.stroke()

        rt = r + tick_width
        r1 = r - tick_width / 2
        r0 = r + tick_width / 2

        major = ticks(minimum, maximum, self.step)
        minor = ticks(minimum, maximum, self.step / (self.ticks + 1))

        # levels
        cr.set_line_width(2)
        rl = 2 * r / 3
        if self.levels and self.alarm_limits:
            lolo_val, lo_val, hi_val, hihi_val = self.alarm_limits
            lolo = lolo_val * angle_scale + start_angle
            lo = lo_val * angle_scale + start_angle
            hi = hi_val * angle_scale + start_angle
            hihi = hihi_val * angle_scale + start_angle

            if lolo > start_angle:
                cr.set_source_rgba(*_rgba_tuple(self.palette(2, alpha=0.6)))
                cr.arc(x, y, rl, start_angle, lolo)
                cr.stroke()
            if lo > lolo:
                cr.set_source_rgba(*_rgba_tuple(self.palette(1, alpha=0.6)))
                cr.arc(x, y, rl, lolo, lo)
                cr.stroke()
            if hi > lo:
                cr.set_source_rgba(*_rgba_tuple(self.palette(0, alpha=0.6)))
                cr.arc(x, y, rl, lo, hi)
                cr.stroke()
            if hihi > hi:
                cr.set_source_rgba(*_rgba_tuple(self.palette(1, alpha=0.6)))
                cr.arc(x, y, rl, hi, hihi)
                cr.stroke()
            if end_angle > hihi:
                cr.set_source_rgba(*_rgba_tuple(self.palette(2, alpha=0.6)))
                cr.arc(x, y, rl, hihi, end_angle)
                cr.stroke()

        # ticks4
        cr.set_line_width(0.75)
        for tick in set(minor + major):
            is_major = tick in major
            tick_angle = angle_scale * (tick - minimum) + start_angle
            rt2 = r0 if is_major else r
            tx1 = x + r1 * cos(tick_angle)
            ty1 = y + r1 * sin(tick_angle)
            tx2 = x + rt2 * cos(tick_angle)
            ty2 = y + rt2 * sin(tick_angle)

            cr.set_source_rgba(*color)
            if is_major:
                tx3 = x + rt * cos(tick_angle)
                ty3 = y + rt * sin(tick_angle)
                label = '{:g}'.format(tick)
                xb, yb, tw, th = cr.text_extents(label)[:4]
                cr.move_to(tx3 - xb - tw / 2, ty3 - yb - th / 2)
                cr.show_text(label)
            cr.move_to(tx2, ty2)
            cr.line_to(tx1, ty1)
            cr.stroke()

        # Units
        if self.units:
            units_angle = (end_angle + start_angle) / 2
            ur = r / 3
            ux2 = x + ur * cos(units_angle)
            uy2 = y + ur * sin(units_angle)
            xb, yb, tw, th = cr.text_extents(self.units_label)[:4]
            cr.set_source_rgba(*color)
            cr.move_to(ux2 - xb - tw / 2, uy2 - yb - th / 2)
            cr.show_text(self.units_label)

        # needle
        cr.save()
        cr.set_operator(cairo.OPERATOR_DIFFERENCE)
        cr.set_line_width(0.75)
        value_angle = angle_scale * (self.value - minimum) + start_angle
        vr = 5 * r / 6
        vx2 = x + vr * cos(value_angle)
        vy2 = y + vr * sin(value_angle)
        nx = 2 * sin(value_angle)
        ny = -2 * cos(value_angle)
        cr.set_source_rgba(*alpha(color, 0.5))
        cr.move_to(x - nx, y - ny)
        cr.line_to(vx2, vy2)
        cr.line_to(x + nx, y + ny)
        cr.fill_preserve()
        cr.stroke()
        cr.restore()

        # label
        if self.label:
            xb, yb, tw, th = cr.text_extents(self.label)[:4]
            w = int(len(self.label) * 0.6 * allocation.width / tw)
            if w > 0:
                lines = textwrap.wrap(self.label, w)
            else:
                lines = [self.label]
            cr.set_source_rgba(*color)
            yl = max(y, y + rt * sin(start_angle))
            for i, line in enumerate(lines):
                xb, yb, tw, th = cr.text_extents(line)[:4]
                cr.move_to(x - xb - tw / 2, yl + (i + 1.2) * th)
                cr.show_text(line)

    def on_realize(self, widget):
        self.palette = ColorSequence(self.colors)
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                on_change=self.on_change,
                on_active=self.on_active,
                desc_fallback=not self.label,
                on_desc=self.on_label_change,
            )

    def on_label_change(self, value):
        self.props.label = value
        self.queue_draw()

    def on_change(self, value):
        self.value = value
        self.queue_draw()

    def on_active(self, connected):
        if connected and self.binding is not None:
            meta = self.binding.metadata
            self.alarm_limits = meta.alarm_limits
            self.units_label = meta.units
        self.queue_draw()


class SymbolFrames(object):
    registry = {}

    def __init__(self, path=None):
        self.frames = []
        self.width = 0
        self.height = 0
        if path:
            self.load_symbol_file(path)

    def load_symbol_file(self, path):
        with zipfile.ZipFile(path, 'r') as sym:
            index = json.loads(sym.read('symbol.json'))
            for frame in index:
                data = sym.read(frame)
                if frame.endswith('.sym'):  # nested symbols for animation
                    self.frames.append(SymbolFrames.new_from_data(data, os.path.join(path, frame)))
                else:
                    stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
                    pixbuf = GdkPixbuf.Pixbuf.new_from_stream(stream, None)
                    self.width = max(self.width, pixbuf.get_width())
                    self.height = max(self.height, pixbuf.get_height())
                    self.frames.append(pixbuf)

    @classmethod
    def new_from_file(cls, path):
        full_path = os.path.abspath(path)
        if full_path in cls.registry:
            return cls.registry[full_path]
        else:
            sf = SymbolFrames(full_path)
            cls.registry[full_path] = sf
            return sf

    @classmethod
    def new_from_data(cls, data, path):
        full_path = os.path.abspath(path)
        if full_path in cls.registry:
            return cls.registry[full_path]
        else:
            sf = SymbolFrames(full_path)
            cls.registry[full_path] = sf
            return sf

    def __call__(self, value):
        if 0 <= abs(int(value)) < len(self.frames):
            return self.frames[int(value)]


class Symbol(BlankWidget):
    __gtype_name__ = 'Symbol'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    file = GObject.Property(type=str, nick='Symbol File')
    angle = GObject.Property(type=float, default=0, nick='Angle')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.frames = None
        self.image = None
        self.connect('realize', self.on_realize)

    def do_draw(self, cr):
        vw = self.get_width()
        vh = self.get_height()
        if vw <= 0 or vh <= 0:
            return
        x = vw / 2
        y = vh / 2
        if self.image:
            scale = min(vw / self.frames.width, vh / self.frames.height)
            w = max(1, int(self.image.get_width() * scale))
            h = max(1, int(self.image.get_height() * scale))
            pixbuf = self.image.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR)
            surface = _pixbuf_to_cairo_surface(pixbuf)
            cr.save()
            if self.angle != 0:
                cr.translate(x, y)
                cr.rotate(self.angle * pi / 180.0)
                cr.translate(-x, -y)
            cr.set_source_surface(surface, x - w / 2, y - h / 2)
            cr.paint()
            cr.restore()
        else:
            cr.set_source_rgba(*_rgba_tuple(self.get_color()))
            cr.set_line_width(.25)
            cr.rectangle(1.5, 1.5, vw - 3, vh - 3)
            cr.stroke()

    def on_realize(self, widget):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                on_change=self.on_change,
            )

        if self.file:
            symbol_path = Manager.find_display(self.file, root_path=Manager.get_display_dirs(self))
            if symbol_path:
                self.frames = SymbolFrames.new_from_file(symbol_path)
                self.image = self.frames(-1)
            else:
                logger.error(f"Symbol file not found: {self.file}")

    def on_change(self, value):
        if self.frames is not None:
            self.image = self.frames(value)
        self.queue_draw()


class Diagram(BlankWidget):
    __gtype_name__ = 'Diagram'
    pixbuf = GObject.Property(type=GdkPixbuf.Pixbuf, nick='Image File')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

    def do_draw(self, cr):
        vw = self.get_width()
        vh = self.get_height()
        if vw <= 0 or vh <= 0:
            return

        if self.pixbuf:
            iw = self.pixbuf.get_width()
            ih = self.pixbuf.get_height()
            if iw <= 0 or ih <= 0:
                return
            scale = min(vw / iw, vh / ih)
            xoff = (vw - iw * scale) / 2
            yoff = (vh - ih * scale) / 2
            surface = _pixbuf_to_cairo_surface(self.pixbuf)
            cr.save()
            cr.translate(xoff, yoff)
            cr.scale(scale, scale)
            cr.set_source_surface(surface, 0, 0)
            cr.paint()
            cr.restore()
        else:
            cr.set_source_rgba(*_rgba_tuple(self.get_color()))
            cr.rectangle(pix(1), pix(1), vw - 2, vh - 2)
            cr.stroke()


class Vessel(BlankWidget):
    __gtype_name__ = 'Vessel'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    kind = GObject.Property(type=str, nick='Type')
    scale = GObject.Property(type=float, default=1, nick='Value Scale')
    offset = GObject.Property(type=float, default=0, nick='Value Offset')
    animate = GObject.Property(type=bool, default=False, nick='Animate Surface')
    xalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='X-Alignment')
    yalign = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.5, nick='Y-Alignment')
    margin = GObject.Property(type=float, minimum=0.0, maximum=0.5, default=0.05, nick='Margin Fraction')
    body = GObject.Property(type=float, minimum=0.0, maximum=1.0, default=0.8, nick='Body Fraction')
    shelves = GObject.Property(type=int, minimum=0, maximum=4, default=0, nick='# Shelves')
    ripples = GObject.Property(type=int, minimum=0, maximum=6, default=6, nick='# Ripples')

    class Type(Enum):
        RECTANGLE = 0
        COLUMN = 1

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.ready = False
        self.ripple_height = 0.025
        self.value = 0.0
        self.gap = 2
        self.binding: PVBinding | None = None
        self._animate_source: int | None = None
        self.colors = {
            'vessel': (0.0, 0.0, 0.0, 0.5),
            'liquid': (1.0, 1.0, 1.0, 0.5)
        }
        self.config = {}
        self.connect('realize', self._on_realize)
        self.connect('resize', self._on_resize)
        self.connect('unrealize', self._on_destroy)

    def _on_realize(self, *_args):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                on_change=self.on_change,
                on_active=self.on_active,
            )
        self.colors['vessel'] = _rgba_tuple(self.get_color())
        self._update_geometry(self.get_width(), self.get_height())

    def _on_resize(self, _area, width: int, height: int):
        self._update_geometry(width, height)

    def _stop_animation(self):
        if self._animate_source is not None:
            GLib.source_remove(self._animate_source)
            self._animate_source = None

    def _on_destroy(self, *_args):
        self._stop_animation()

    def do_notify(self, *args):
        self._update_geometry(self.get_width(), self.get_height())
        super().do_notify(*args)

    def on_active(self, connected):
        if connected:
            self.colors['liquid'] = (0.2, 0.75, 0.85, .75)
            if self.props.animate and self._animate_source is None:
                self._animate_source = GLib.timeout_add(100, self.animate_surface)
        else:
            self._stop_animation()
            self.colors['liquid'] = (1.0, 1.0, 1.0, 0.5)

    def on_change(self, value):
        self.value = (value - self.offset) * self.scale
        self.queue_draw()

    def _update_geometry(self, alloc_width: int, alloc_height: int):
        x_margin = pix(self.props.margin * alloc_width)
        y_margin = pix(self.props.margin * alloc_height)
        width = alloc_width - 2 * x_margin
        height = alloc_height - 2 * y_margin
        full = self.props.body * height

        self.config = {
            'x_margin': x_margin,
            'y_margin': y_margin,
            'width': width,
            'height': height,
            'full': full,
            'base': (height - full) / 2,
            'label_pos': (x_margin + width * self.props.xalign, y_margin + height * self.props.yalign),
            'matrix': cairo.Matrix(1.0, 0.0, 0.0, -1.0, 0.0, alloc_height),
        }
        self.ready = True

    def animate_surface(self):
        self.ripple_height = 0.025 * numpy.sin(time.time() * 5)
        self.queue_draw()
        active = self.binding is not None and self.binding.is_connected
        if not active:
            self._animate_source = None
        return active

    def do_draw(self, cr):
        if not self.ready:
            return
        elif self.kind == 'rectangle':
            self.draw_rect(cr)
        elif self.kind == 'column':
            self.draw_column(cr)

    def draw_liquid_surface(self, cr):
        # liquid surface
        width = self.config['width'] - 2 * self.gap
        if self.props.ripples:
            height = self.config['height']
            w = width / (self.props.ripples * 3)
            h = self.ripple_height * height
            for i in range(self.props.ripples):
                cr.rel_curve_to(w, -h, 2 * w, h, 3 * w, 0)
        else:
            cr.rel_line_to(width, 0)

    def draw_level(self, cr):
        cr.save()
        cr.set_source_rgba(1, 1, 1, 1)
        cx, cy = self.config['label_pos']
        label = f'{self.value:0.2g} %'
        layout = self.create_pango_layout(label)
        ink, logical = layout.get_pixel_extents()
        cr.move_to(cx - logical.width / 2, cy - logical.height / 2)
        cr.set_operator(cairo.OPERATOR_DIFFERENCE)
        PangoCairo.show_layout(cr, layout)
        cr.restore()

    def draw_shelves(self, cr):
        if self.props.shelves:
            # setup variables
            x_margin = self.config['x_margin']
            y_margin = self.config['y_margin']
            width = self.config['width']
            height = self.config['height']
            full = self.config['full']
            base = self.config['base']

            cr.set_line_width(0.5)
            if self.kind in ['column', 'rectangle', 'tank', 'cylinder']:
                separation = (full - base)
                shelf = separation / 4
                bottom = (height - separation) / 2
                for i in range(self.props.shelves - 1):
                    cr.move_to(x_margin, y_margin + bottom + i * shelf)
                    cr.rel_line_to(width, 0)
                    if i < 3:
                        cr.move_to(x_margin, y_margin + bottom + separation - i * shelf)
                        cr.rel_line_to(width, 0)
                cr.stroke()

    def draw_rect(self, cr):
        cr.save()
        cr.transform(self.config['matrix'])  # flip Y axis

        # setup variables
        x_margin = self.config['x_margin']
        y_margin = self.config['y_margin']
        width = self.config['width']
        height = self.config['height']
        full = self.config['full']
        base = self.config['base']
        cx, cy = self.config['label_pos']
        contents = int(self.value * full / 100)

        # vessel body
        cr.set_source_rgba(*self.colors['vessel'])  # vessel walls
        cr.set_line_width(1.5)
        cr.rectangle(x_margin, y_margin, width, height)
        cr.stroke()
        self.draw_shelves(cr)

        # contents
        width = width - 2 * self.gap
        cr.set_source_rgba(*self.colors['liquid'])
        cr.move_to(x_margin + self.gap, y_margin + self.gap)
        cr.rel_line_to(0, contents + base)

        self.draw_liquid_surface(cr)  # liquid surface

        cr.rel_line_to(0, -(contents + base))
        cr.rel_line_to(-width, 0)
        cr.close_path()
        cr.fill()

        cr.restore()
        cr.save()

        self.draw_level(cr)  # show level

    def draw_column(self, cr):
        cr.save()
        cr.transform(self.config['matrix'])  # flip Y axis

        # setup variables
        x_margin = self.config['x_margin']
        y_margin = self.config['y_margin']
        width = self.config['width']
        height = self.config['height']
        full = self.config['full']
        base = self.config['base']
        cx, cy = self.config['label_pos']
        contents = int(self.value * full / 100)

        # vessel
        cr.set_line_width(1.5)
        cr.set_source_rgba(*self.colors['vessel'])  # vessel walls
        cr.move_to(x_margin, y_margin)
        cr.rel_move_to(0, base)
        cr.rel_line_to(0, full)
        cr.rel_curve_to(0, base, width, base, width, 0)
        cr.rel_line_to(0, -full)
        cr.rel_curve_to(0, -base, -width, -base, -width, 0)
        cr.stroke()
        self.draw_shelves(cr)

        # contents
        width -= 2 * self.gap
        base -= self.gap / 2
        cr.set_source_rgba(*self.colors['liquid'])
        cr.move_to(x_margin + self.gap, y_margin + self.gap)
        cr.rel_move_to(0, base)
        cr.rel_line_to(0, contents)

        self.draw_liquid_surface(cr)

        cr.rel_line_to(0, -contents)
        cr.rel_curve_to(0, -base, -width, -base, -width, 0)
        cr.close_path()
        cr.fill()
        cr.restore()

        self.draw_level(cr)


class CheckControl(Gtk.Box):
    __gtype_name__ = 'CheckControl'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    label = GObject.Property(type=str, default='', nick='Label')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.btn = Gtk.CheckButton(label=self.label)
        self.append(self.btn)
        self.set_sensitive(False)

        self.btn.connect('toggled', self.on_toggle)
        self.bind_property('label', self.btn, 'label', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)
        self.connect('realize', self.on_realize)

    def on_toggle(self, obj):
        if self.binding is not None:
            self.binding.write(int(obj.get_active()))

    def on_realize(self, obj):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                is_control=True,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
                desc_fallback=not self.label,
                on_desc=self.on_label_change,
            )

    def on_label_change(self, value):
        self.props.label = value
        self.queue_draw()

    def on_change(self, value):
        if self.binding is None:
            return
        with self.binding.applying_update():
            self.btn.set_active(bool(value))


class DisplayButton(Gtk.Box):
    """
    A button for launching single related displays
    """
    __gtype_name__ = 'DisplayButton'
    label = GObject.Property(type=str, default='', nick='Label')
    display = GObject.Property(type=str, default='', nick='Display File')
    macros = GObject.Property(type=str, default='', nick='Macros')
    frame = GObject.Property(type=DisplayFrame, nick='Target Frame', default=None)
    multiple = GObject.Property(type=bool, default=False, nick='Allow Multiple')
    detach = GObject.Property(type=bool, default=False, nick='Detach')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.button = Gtk.Button(label=self.label, hexpand=True)
        self.button.connect('clicked', self.on_clicked)
        self.bind_property(
            'label', self.button, 'label',
            GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
            )
        self.append(self.button)
        self.add_css_class('tiny')
        self.add_css_class('gtkdm-button')
        self.button.add_css_class('button')

    def on_clicked(self, button):
        if self.display and not EDITOR:
            root_path = Manager.get_display_dirs(self)
            if self.frame:
                Manager.embed_display(self.frame, self.display, macros_spec=self.macros, root_path=root_path)
            else:
                Manager.show_display(
                    self.display,
                    macros_spec=self.macros,
                    multiple=self.multiple,
                    detach=self.detach,
                    root_path=root_path,
                )


class Shape(BlankWidget):
    """
    A drawing of a rectangle or oval with fill color determined by a process variable and optional label.
    """
    __gtype_name__ = 'Shape'
    channel = GObject.Property(type=str, default='', nick='PV Name')
    label = GObject.Property(type=str, default='', nick='Label')
    labelled = GObject.Property(type=bool, default=False, nick='Show Label')
    filled = GObject.Property(type=bool, default=False, nick='Fill Shape')
    colors = GObject.Property(type=str, default='RGB', nick='Fill Colors')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    oval = GObject.Property(type=bool, default=False, nick='Oval')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.theme = {
            'border': _rgba_tuple(self.get_color())
        }
        self.value = 0
        self.connect('realize', self.on_realize)
        self.palette = ColorSequence(self.colors)

    def do_draw(self, cr):
        vw = self.get_width()
        vh = self.get_height()
        if vw <= 0 or vh <= 0:
            return

        cr.set_line_width(0.75)
        width = min(vw - 2, vh - 2)
        cr.set_font_size(min(2 * width // 5, 12))
        x = pix(vw / 2)
        y = pix(vh / 2)

        if self.oval:
            cr.arc(x, y, width / 2, 0, 2 * pi)
        else:
            cr.rectangle(x - width // 2, y - width // 2, width, width)
        if self.filled:

            try:
                color = self.palette(int(self.value))
            except ValueError:
                color = self.palette(0)
            cr.set_source_rgba(*_rgba_tuple(color))
            cr.fill_preserve()
        cr.set_source_rgba(*_rgba_tuple(self.theme['border']))
        cr.stroke()
        if self.labelled:
            xb, yb, w, h = cr.text_extents(self.label)[:4]
            cr.move_to(x - xb - w / 2, y - yb - h / 2)
            cr.show_text(self.label)
            cr.stroke()

    def on_realize(self, widget):
        self.palette = ColorSequence(self.colors)
        self.theme = {
            'border': _rgba_tuple(self.get_color())
        }
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                alarm_enabled=bool(self.alarm),
                on_change=self.on_change,
                desc_fallback=bool(self.labelled and not self.label),
                on_desc=self.on_label_change,
            )

    def on_label_change(self, value):
        self.props.label = value
        self.queue_draw()

    def on_change(self, value):
        self.value = value
        self.queue_draw()


def _popdown_enclosing_popover(widget: Gtk.Widget) -> None:
    """Close the nearest enclosing :class:`Gtk.Popover` ancestor, if any."""
    parent = widget.get_parent()
    while parent is not None:
        if isinstance(parent, Gtk.Popover):
            parent.popdown()
            return
        parent = parent.get_parent()


class MenuButton(Gtk.Box):
    """
    A Menu Button for launching DisplayMenu popovers
    """
    __gtype_name__ = 'MenuButton'
    label = GObject.Property(type=str, default='', nick='Label')
    menu = GObject.Property(type=Gtk.Popover, nick='Display Menu', default=None)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.btn = Gtk.MenuButton(hexpand=True)
        self.icon = Gtk.Image.new_from_icon_name('pan-down-symbolic')
        self.text = Gtk.Label(label=self.label, hexpand=True)
        child = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        child.append(self.icon)
        child.append(self.text)
        self.btn.set_child(child)
        self.append(self.btn)
        self.bind_property('label', self.text, 'label', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)
        self.bind_property('menu', self.btn, 'popover', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)


class DisplayMenu(Gtk.Popover):
    """
    A Popover menu for DisplayMenuItem entries
    """
    __gtype_name__ = 'DisplayMenu'

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)


class DisplayMenuItem(Gtk.Box):
    """
    A menu item for a display menu linking to a related display.
    """
    __gtype_name__ = 'DisplayMenuItem'
    file = GObject.Property(type=str, default='', nick='Display')
    label = GObject.Property(type=str, default='', nick='Label')
    macros = GObject.Property(type=str, default='', nick='Macros')
    multiple = GObject.Property(type=bool, default=False, nick='Allow Multiple')
    detach = GObject.Property(type=bool, default=False, nick='Detach')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.entry = Gtk.Button(label=self.label, hexpand=True)
        self.entry.add_css_class('flat')
        self.entry.set_size_request(100, -1)
        self.bind_property('label', self.entry, 'label', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)
        self.append(self.entry)
        self.entry.connect('clicked', self.on_clicked)

    def on_clicked(self, obj):
        _popdown_enclosing_popover(self)
        if self.file and not EDITOR:
            Manager.show_display(
                self.file,
                macros_spec=self.macros,
                multiple=self.multiple,
                detach=self.detach,
                root_path=Manager.get_display_dirs(self),
            )


class ShellMenuItem(Gtk.Box):
    """
    A menu item for a display menu linking to a shell command.
    """
    __gtype_name__ = 'ShellMenuItem'
    label = GObject.Property(type=str, default='', nick='Label')
    command = GObject.Property(type=str, default='', nick='Command')
    multiple = GObject.Property(type=bool, default=False, nick='Allow Multiple')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.entry = Gtk.Button(label=self.label, hexpand=True)
        self.entry.add_css_class('flat')
        self.entry.set_size_request(100, -1)
        self.bind_property('label', self.entry, 'label', GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE)
        self.append(self.entry)
        self.proc = None
        self.entry.connect('clicked', self.on_clicked)

    def on_clicked(self, button):
        _popdown_enclosing_popover(self)
        if self.command and not EDITOR:
            if self.proc:
                self.proc.poll()
            if self.multiple or self.proc is None or self.proc.returncode is not None:
                self.proc = subprocess.Popen(self.command, shell=True, stdout=subprocess.DEVNULL)


class MessageLog(FontMixin, Gtk.Box):
    """
    A rolling log viewer displaying values from the process variable with optional time prefix and alarm colors.
    """
    __gtype_name__ = 'MessageLog'

    channel = GObject.Property(type=str, default='', nick='PV Name')
    alarm = GObject.Property(type=bool, default=False, nick='Alarm Sensitive')
    buffer_size = GObject.Property(type=int, default=5000, nick='Buffer Size')
    show_time = GObject.Property(type=bool, default=True, nick='Show Time')

    font_size = GObject.Property(type=int, minimum=-3, maximum=3, default=0, nick='Font Size')
    monospace = GObject.Property(type=bool, default=False, nick='Monospace Font')
    bold = GObject.Property(type=bool, default=False, nick='Bold Font')

    def __init__(self, *args, channel_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._channel_factory = channel_factory
        self.binding: PVBinding | None = None
        self.view = Gtk.TextView()
        self.buffer = Gtk.TextBuffer()
        self.sw = Gtk.ScrolledWindow(hexpand=True, vexpand=True)
        self.sw.set_has_frame(True)
        self.sw.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.ALWAYS)
        self.view.set_buffer(self.buffer)
        self.view.set_editable(False)
        self.view.set_top_margin(3)
        self.view.set_bottom_margin(3)
        self.view.set_left_margin(3)
        self.view.set_right_margin(3)
        self.wrap_mode = Gtk.WrapMode.WORD
        self.sw.set_child(self.view)
        self.append(self.sw)
        self.adj = self.sw.get_vadjustment()
        self.tags = {
            ChannelAlarm.MAJOR: self.buffer.create_tag(foreground='Red', wrap_mode=Gtk.WrapMode.WORD),
            ChannelAlarm.MINOR: self.buffer.create_tag(foreground='Orange', wrap_mode=Gtk.WrapMode.WORD),
            ChannelAlarm.NORMAL: self.buffer.create_tag(wrap_mode=Gtk.WrapMode.WORD),
            ChannelAlarm.INVALID: self.buffer.create_tag(foreground='Gray', wrap_mode=Gtk.WrapMode.WORD),
        }
        self.active_tag = self.tags[ChannelAlarm.NORMAL]
        self.connect('realize', self.on_realize)

    def on_realize(self, obj):
        if self.channel:
            _bind_single_pv(
                self,
                self.channel,
                channel_factory=self._channel_factory,
                on_change=self.on_change,
                on_alarm=self.on_alarm,
            )
        super().on_realize(obj)

    def on_change(self, value):
        lines = self.buffer.get_line_count()
        if lines > self.buffer_size:
            start_iter = self.buffer.get_start_iter()
            end_iter = self.buffer.get_start_iter()
            end_iter.forward_lines(10)
            self.buffer.delete(start_iter, end_iter)

        _iter = self.buffer.get_end_iter()
        if self.show_time:
            text = f"{datetime.now().strftime('%m/%d %H:%M:%S')} - {value}\n"
        else:
            text = f"{value}\n"
        self.buffer.insert_with_tags(_iter, text, self.active_tag)
        self.adj.set_value(self.adj.get_upper() - self.adj.get_page_size())

    def on_alarm(self, alarm):
        if self.alarm:
            self.active_tag = self.tags[alarm]


class HideSwitch(Gtk.Box):
    """
    A Switch to which widgets are attached. The visibility of attached widgets follows the active state of the switch.
    """
    __gtype_name__ = 'HideSwitch'
    widgets = GObject.Property(type=str, default='', nick='Widgets')
    default = GObject.Property(type=bool, default=False, nick='Show by default')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._timer_id: int | None = None
        self.btn = Gtk.Switch(active=True)
        self.append(self.btn)
        self.btn.connect('realize', self.on_realize)
        self.connect('unrealize', self._on_unrealize)

    def on_realize(self, obj):
        top_level = self.get_root()
        if isinstance(top_level, DisplayWindow) and self.widgets:
            for name in self.widgets.split(','):
                w = top_level.builder.get_object(name.strip())
                if w:
                    self.btn.bind_property(
                        'active', w, 'visible',
                        GObject.BindingFlags.DEFAULT | GObject.BindingFlags.SYNC_CREATE
                        )
        if self._timer_id is None:
            def _apply_default() -> bool:
                self._timer_id = None
                self.btn.set_active(self.default)
                return False

            self._timer_id = GLib.timeout_add(2000, _apply_default)

    def _on_unrealize(self, *_args) -> None:
        if self._timer_id is not None:
            GLib.source_remove(self._timer_id)
            self._timer_id = None
        # self.btn.set_active(self.default)


Y_AXIS_OFFSET = 60
AXIS_SPACE = 0.92


class Plot(Gtk.Box):
    __gtype_name__ = 'Plot'

    scheme = GObject.Property(type=str, default="default", nick='Plot Style')
    dpi = GObject.Property(type=int, default=60, minimum=50, maximum=500, nick='DPI')
    line_width = GObject.Property(type=float, default=0.75, minimum=0.1, maximum=5, nick='Line Width')
    legend = GObject.Property(type=bool, default=False, nick='Show Legend')
    marker_size = GObject.Property(type=float, default=5, minimum=0, maximum=50, nick='Marker Size')
    strip_plot = GObject.Property(type=bool, default=False, nick='Strip Plot')
    specs = GObject.Property(type=str, nick='Specification File')
    macros = GObject.Property(type=str, default='', nick='Macros')

    refresh = GObject.Property(type=float, default=1, minimum=0, maximum=10, nick='Redraw Freq (hz)')
    sample = GObject.Property(type=float, default=1, minimum=0, maximum=10, nick='Sample Freq (hz)')
    period = GObject.Property(type=int, default=60, minimum=1, nick='Display Period (s)')
    buffer = GObject.Property(type=int, default=1, minimum=1, nick='Buffer Size')
    y_margin = GObject.Property(type=float, default=2, minimum=0, maximum=5, nick='Y-margin (std)')
    waterfall = GObject.Property(type=bool, default=False, nick='Waterfall')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.connect('realize', self.on_realize)
        self.connect('unrealize', self._on_unrealize)
        self.figure = None
        self.canvas = None
        self.info = {
            'specs': {},
            'data': [],
            'plots': [],
            'axes': {},
            'selectors': []
        }

    def _on_unrealize(self, *_args):
        for data in self.info['data']:
            data.destroy()
        self.info['data'].clear()

    def load_specs(self):
        if not self.specs.strip():
            return {}

        full_spec_path = Manager.find_display(self.specs, root_path=Manager.get_display_dirs(self))
        if not full_spec_path:
            logger.error(f'Plot specification file not found: {self.specs}')
            return {}
        spec_file = Path(full_spec_path)
        if spec_file.exists():
            with open(spec_file, 'r') as fobj:
                try:
                    specs = yaml.safe_load(fobj)
                except yaml.YAMLError as err:
                    logger.error('Invalid File Format')
                    specs = {}
        else:
            specs = {}

        macros = utils.parse_macro_spec(self.macros)
        if macros:

            for field in ['x-label', 'y-label', 'y1-label', 'y2-label']:
                if field in specs:
                    specs[field] = specs[field].format(**macros)
            for group in specs.get('series', []):
                if 'x-data' in group:
                    group['x-data'] = group['x-data'].format(**macros)

                for item in group['y-data']:
                    for field in ['y', 'style', 'label', 'y1', 'y2']:
                        if field in item:
                            item[field] = item[field].format(**macros)
        return specs

    def setup_axes(self, count):
        specs = self.info['specs']

        host = self.figure.add_subplot()
        host.set_xlim(*specs.get('x-limits', (None, None)))
        original_pos = host.get_position()
        host.set_position((0.1, original_pos.y0, 0.88, original_pos.height))
        self.info['axes']['y'] = host

        for i in range(1, min(count, 3)):
            axis = host.twinx()
            axis.spines["right"].set_position(("outward", Y_AXIS_OFFSET * (i - 1)))
            axis.xaxis.set_ticks([])
            self.info['axes'][f'y{i}'] = axis

        for key in ["y", "y1", "y2"]:
            axis = self.info['axes'].get(key)
            if not axis: continue
            self.info['axes'][key].set_ylabel(specs.get(f'{key}-label', None))
            axis.set_ylim(*specs.get(f'{key}-limits', (None, None)))

        if self.strip_plot:
            host.set_xlabel(datetime.now().strftime("%b %d, %H:%M:%S"), loc='right')
        elif self.info['specs'].get('x-label'):
            host.set_xlabel(self.info['specs'].get('x-label'), loc='center')

    def on_realize(self, obj):
        self.info['specs'] = self.load_specs()
        specs = self.info['specs']
        y_axes = {item.get('axis', 'y') for group in specs.get('series', []) for item in group['y-data']}

        # with plt.xkcd():
        with style_context(self.scheme):
            self.figure = Figure(dpi=self.dpi)
            self.figure.set_constrained_layout(True)
            self.canvas = FigureCanvas(self.figure)
            self.setup_axes(len(y_axes))

        self.canvas.set_hexpand(True)
        self.canvas.set_vexpand(True)
        self.append(self.canvas)

        if specs:
            if self.strip_plot:
                data_class = StripSampler
                data_args = {'period': self.period}
            else:
                data_class = XYSampler
                data_args = {'buffer': self.buffer}

            handles = []
            for i, group in enumerate(specs['series']):
                data_names = [] if self.strip_plot else [group.get('x-data', "#")]
                artists = []
                selectors = []
                for item in group['y-data']:
                    data_names.append(item['y'])
                    axis = self.info['axes'][item.get('axis', 'y')]
                    item.get("style", "-")

                    ln, = axis.plot(
                        [], [], item.get("style", "-"),
                        ms=self.marker_size,
                        lw=self.line_width,
                        label=item.get('label', item["y"])
                    )
                    artists.append(ln)
                    selectors.append({'y': 0, 'y1': 1, 'y2': 2}[item.get('axis', 'y')])
                self.info['plots'].append(artists)
                self.info['selectors'].append(numpy.array(selectors))
                handles.extend(artists)
                if is_live_channel_factory():
                    data = data_class(
                        *data_names,
                        **data_args,
                        sample_freq=self.sample,
                        refresh_freq=self.refresh,
                        dispatch=GLib.idle_add,
                    )
                    self.info['data'].append(data)
                    data.add_listener(lambda sampler, idx=i: self.on_data_changed(sampler, idx))

        if self.legend:
            self.figure.legend(loc="outside upper right", frameon=False, mode="expand", ncol=4, borderaxespad=0)

    def on_data_changed(self, plot, i):
        artists = self.info['plots'][i]
        selectors = self.info['selectors'][i]
        x_data = plot.x_data()
        y_data = plot.y_data()
        if x_data is None or y_data is None:
            return

        if self.waterfall:
            y_data = numpy.cumsum(y_data[::-1,:], axis=0)[::-1,:]

        for j in range(plot.count - 1):
            ln = artists[j]
            ln.set_data(x_data, y_data[:, j])

        # update x-limits if not explicitly set
        if self.strip_plot:
            # update x-limits if not explicitly set
            xmin, xmax = -plot.period, 0
            if xmin != xmax:
                self.info['axes']['y'].set_xlim(xmin, xmax)
        elif not self.info['specs'].get('x-limits') and not numpy.isnan(x_data).all():
            vx_min, vx_max = numpy.nanmin(x_data), numpy.nanmax(x_data)
            if vx_min != vx_max:
                self.info['axes']['y'].set_xlim(vx_min, vx_max)

        # y-limits are special, update them based on all children
        axis_names = ["y", "y1", "y2"]
        for k in numpy.unique(selectors):
            axis = self.info['axes'][axis_names[k]]
            sel = (selectors == k)
            if not self.info['specs'].get('y-limits') and not numpy.isnan(y_data[:, sel]).all():
                vy_min, vy_max = numpy.nanmin(y_data[:, sel]), numpy.nanmax(y_data[:, sel])
                dev = numpy.nanstd(y_data[:, sel])
                if vy_min != vy_max or dev > 0:
                    axis.set_ylim(vy_min - self.y_margin * dev, vy_max + self.y_margin * dev)

        if self.strip_plot:
            self.info['axes']["y"].set_xlabel(datetime.now().strftime("%b %d, %H:%M:%S"), loc='right')

        self.canvas.draw_idle()
