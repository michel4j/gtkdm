"""GTK-free Charting Engine for Strip Chart and embedded Plot widgets.

Owns ``.stp``/``.plt``/``.plot`` specification parsing and serialization, typed
chart and plot models, NaN-safe margin/waterfall/cursor calculations, and
HDF5/Excel/CSV data archival, with zero ``gi`` or GTK imports.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
import re
from typing import Any, Iterator, Mapping, Sequence

from matplotlib.axes import Axes
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.markers import MarkerStyle
from matplotlib import style as mpl_style
import numpy
import pandas
import yaml

from . import colors, loader
from .utils import logger

DEFAULT_COLOR_CYCLE: tuple[str, ...] = (
    '#1f77b4',
    '#ff7f0e',
    '#2ca02c',
    '#d62728',
    '#9467bd',
    '#8c564b',
    '#e377c2',
    '#7f7f7f',
    '#bcbd22',
    '#17becf',
)

VALID_PLOT_AXES: tuple[str, ...] = ('y', 'y1', 'y2')

_STP_COLOR_RE = re.compile(
    r'^Strip\.Color\.(?P<key>\w+)\s+(?P<r>\d+)\s+(?P<g>\d+)\s+(?P<b>\d+)\s*$',
    re.MULTILINE,
)
_STP_CURVE_RE = re.compile(
    r'^Strip\.Curve\.(?P<curve>\d+)\.(?P<key>\w+)(?P<value>[^\n]*?)$',
    re.MULTILINE,
)
_STP_OPTION_RE = re.compile(
    r'^Strip\.(?:Time|Option)\.(?P<key>\w+)(?P<value>[^\n]*?)$',
    re.MULTILINE,
)
_STP_LINE_WIDTHS = numpy.linspace(0.0, 3.0, 6)


def _parse_bool(value: Any, *, default: bool = False) -> bool:
    """Parse booleans safely from YAML values or StripTool ``'0'``/``'1'`` strings."""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float, numpy.number)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ('0', 'false', 'no', 'off', ''):
        return False
    if text in ('1', 'true', 'yes', 'on'):
        return True
    try:
        return int(text) != 0
    except ValueError:
        return bool(text)


def _parse_stp_interval_hz(value: str) -> float:
    """Convert a StripTool interval in seconds to frequency in Hz."""
    interval = float(value)
    if interval <= 0.0:
        return 1.0
    return 1.0 / interval


def _parse_stp_line_width(value: str) -> float:
    """Map StripTool ``GraphLineWidth`` integer index to Matplotlib line width."""
    idx = max(0, min(len(_STP_LINE_WIDTHS) - 1, int(value) + 1))
    return float(_STP_LINE_WIDTHS[idx])


_STP_CONVERTERS: dict[str, tuple[str, Any]] = {
    'Min': ('ymin', float),
    'Max': ('ymax', float),
    'Scale': ('log', _parse_bool),
    'Precision': ('precision', int),
    'PlotStatus': ('show', _parse_bool),
    'Comment': ('comments', lambda v: str(v).strip().strip("\"'")),
    'Name': ('name', lambda v: str(v).strip()),
    'Timespan': ('period', float),
    'NumSamples': ('samples', int),
    'SampleInterval': ('sample_freq', _parse_stp_interval_hz),
    'RefreshInterval': ('refresh_freq', _parse_stp_interval_hz),
    'GridXon': ('x_grid', _parse_bool),
    'GridYon': ('y_grid', _parse_bool),
    'AxisYcolorStat': ('color_axis', _parse_bool),
    'GraphLineWidth': ('line_width', _parse_stp_line_width),
    'Units': ('units', lambda v: str(v).strip()),
}


def _format_macro_str(value: Any, macros: Mapping[str, str]) -> str:
    """Apply ``str.format(**macros)`` safely, preserving the original on missing keys."""
    text = str(value)
    if not macros:
        return text
    try:
        return text.format(**macros)
    except (KeyError, ValueError) as err:
        logger.warning('Failed to interpolate macros in %r: %s', text, err)
        return text


def _parse_limits(raw: Any) -> tuple[float | None, float | None] | None:
    """Normalize a 2-element YAML limit sequence into ``(min, max)`` or ``None``."""
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    lo = None if raw[0] is None else float(raw[0])
    hi = None if raw[1] is None else float(raw[1])
    return (lo, hi)


@dataclass
class StripChartOptions:
    """Configuration options for a standalone Strip Chart."""

    period: float = 60.0
    samples: int = 7200
    sample_freq: float = 1.0
    refresh_freq: float = 1.0
    line_width: float = 0.5
    x_grid: bool = False
    y_grid: bool = False
    dark: bool = False
    color_axis: bool = False

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> StripChartOptions:
        """Build :class:`StripChartOptions` from a ``.plt``/form dictionary.

        :param data: Raw options mapping, or ``None`` for defaults.
        :returns: Normalized :class:`StripChartOptions` instance.
        """
        if not data:
            return cls()
        return cls(
            period=float(data.get('period', cls.period)),
            samples=int(data.get('samples', cls.samples)),
            sample_freq=float(data.get('sample_freq', cls.sample_freq)),
            refresh_freq=float(data.get('refresh_freq', cls.refresh_freq)),
            line_width=float(data.get('line_width', cls.line_width)),
            x_grid=_parse_bool(data.get('x_grid'), default=cls.x_grid),
            y_grid=_parse_bool(data.get('y_grid'), default=cls.y_grid),
            dark=_parse_bool(data.get('dark'), default=cls.dark),
            color_axis=_parse_bool(data.get('color_axis'), default=cls.color_axis),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize options to a plain dictionary compatible with ``.plt`` and ``ConfigForm``.

        :returns: Dictionary of option fields.
        """
        return {
            'period': float(self.period),
            'samples': int(self.samples),
            'sample_freq': float(self.sample_freq),
            'refresh_freq': float(self.refresh_freq),
            'line_width': float(self.line_width),
            'x_grid': bool(self.x_grid),
            'y_grid': bool(self.y_grid),
            'dark': bool(self.dark),
            'color_axis': bool(self.color_axis),
        }


@dataclass
class StripSeriesSpec:
    """Configuration for a single Process Variable trace in a Strip Chart."""

    name: str
    ymin: float = 0.0
    ymax: float = 1.0
    color: str = DEFAULT_COLOR_CYCLE[0]
    show: bool = True
    log: bool = False
    units: str = ''
    comments: str = ''
    precision: int = 2
    orig_ymin: float | None = None
    orig_ymax: float | None = None

    def reset_limits(self) -> tuple[float, float]:
        """Return the baseline ``(ymin, ymax)`` limits restored by chart reset.

        :returns: ``(orig_ymin or ymin, orig_ymax or ymax)`` tuple.
        """
        ymin = self.orig_ymin if self.orig_ymin is not None else self.ymin
        ymax = self.orig_ymax if self.orig_ymax is not None else self.ymax
        return (ymin, ymax)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        default_color: str = DEFAULT_COLOR_CYCLE[0],
    ) -> StripSeriesSpec:
        """Build a :class:`StripSeriesSpec` from a ``.plt`` or table-row mapping.

        :param data: Raw series mapping containing at least ``'name'``.
        :param default_color: Fallback hex color when ``'color'`` is absent.
        :returns: Normalized :class:`StripSeriesSpec` instance.
        """
        orig_ymin = data.get('orig_ymin')
        orig_ymax = data.get('orig_ymax')
        return cls(
            name=str(data.get('name', '')).strip(),
            ymin=float(data.get('ymin', cls.ymin)),
            ymax=float(data.get('ymax', cls.ymax)),
            color=str(data.get('color') or default_color),
            show=_parse_bool(data.get('show'), default=cls.show),
            log=_parse_bool(data.get('log'), default=cls.log),
            units=str(data.get('units') or '').strip(),
            comments=str(data.get('comments') or '').strip(),
            precision=int(data.get('precision', cls.precision)),
            orig_ymin=None if orig_ymin is None else float(orig_ymin),
            orig_ymax=None if orig_ymax is None else float(orig_ymax),
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize series fields to a ``.plt`` / ``ChartConfigTable`` dictionary.

        :returns: Plain dictionary; omits ``orig_ymin``/``orig_ymax`` when ``None``.
        """
        result: dict[str, Any] = {
            'name': self.name,
            'ymin': float(self.ymin),
            'ymax': float(self.ymax),
            'color': self.color,
            'show': bool(self.show),
            'log': bool(self.log),
            'units': self.units,
            'comments': self.comments,
            'precision': int(self.precision),
        }
        if self.orig_ymin is not None:
            result['orig_ymin'] = float(self.orig_ymin)
        if self.orig_ymax is not None:
            result['orig_ymax'] = float(self.orig_ymax)
        return result


@dataclass
class StripChartSpec:
    """Complete Strip Chart specification comprising options and PV series."""

    options: StripChartOptions = field(default_factory=StripChartOptions)
    plots: list[StripSeriesSpec] = field(default_factory=list)

    @property
    def pv_names(self) -> list[str]:
        """Return ordered PV names for all series in this specification."""
        return [series.name for series in self.plots]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> StripChartSpec:
        """Build a :class:`StripChartSpec` from a ``.plt`` dictionary.

        :param data: Mapping with optional ``'options'`` and ``'plots'`` keys.
        :returns: Normalized :class:`StripChartSpec` instance.
        """
        if not data:
            return cls()
        options = StripChartOptions.from_dict(data.get('options'))
        raw_plots = data.get('plots') or []
        plots: list[StripSeriesSpec] = []
        for idx, item in enumerate(raw_plots):
            if not isinstance(item, Mapping):
                continue
            series = StripSeriesSpec.from_dict(
                item,
                default_color=DEFAULT_COLOR_CYCLE[idx % len(DEFAULT_COLOR_CYCLE)],
            )
            if series.name:
                plots.append(series)
        return cls(options=options, plots=plots)

    def to_dict(self) -> dict[str, Any]:
        """Serialize the full Strip Chart spec to a ``.plt``-compatible dictionary.

        :returns: Dictionary with ``'options'`` and ``'plots'`` keys.
        """
        return {
            'options': self.options.to_dict(),
            'plots': [series.to_dict() for series in self.plots],
        }


def load_stp_spec(path: str | Path) -> StripChartSpec:
    """Load a legacy EPICS StripTool ``.stp`` file into a :class:`StripChartSpec`.

    Unknown ``Strip.Curve.*`` and ``Strip.Option.*`` keys are ignored, boolean
    flags (``0``/``1``) are parsed accurately, and missing palette entries fall
    back to :data:`DEFAULT_COLOR_CYCLE`.

    :param path: Path to the ``.stp`` file.
    :returns: Parsed :class:`StripChartSpec`.
    """
    data = Path(path).read_text(encoding='utf-8')

    stp_colors = {
        match.group('key').lower(): colors.str_to_hex(
            (match.group('r'), match.group('g'), match.group('b')),
            bits=16,
        )
        for match in _STP_COLOR_RE.finditer(data)
    }

    raw_options: dict[str, Any] = {'dark': False}
    if 'background' in stp_colors and 'foreground' in stp_colors:
        raw_options['dark'] = colors.darker(
            stp_colors['background'],
            stp_colors['foreground'],
        )

    curves: dict[int, dict[str, Any]] = {}
    for match in _STP_CURVE_RE.finditer(data):
        converter = _STP_CONVERTERS.get(match.group('key'))
        if converter is None:
            continue
        key, clean_func = converter
        idx = int(match.group('curve'))
        curves.setdefault(idx, {})[key] = clean_func(match.group('value').strip())

    for match in _STP_OPTION_RE.finditer(data):
        converter = _STP_CONVERTERS.get(match.group('key'))
        if converter is None:
            continue
        key, clean_func = converter
        raw_options[key] = clean_func(match.group('value').strip())

    plots: list[StripSeriesSpec] = []
    for idx in sorted(curves):
        entry = curves[idx]
        if not str(entry.get('name', '')).strip():
            continue
        color = stp_colors.get(
            f'color{idx + 1}',
            DEFAULT_COLOR_CYCLE[idx % len(DEFAULT_COLOR_CYCLE)],
        )
        entry['color'] = color
        plots.append(StripSeriesSpec.from_dict(entry, default_color=color))

    return StripChartSpec(
        options=StripChartOptions.from_dict(raw_options),
        plots=plots,
    )


def load_plt_spec(path: str | Path) -> StripChartSpec:
    """Load a GtkDM YAML ``.plt`` file into a :class:`StripChartSpec`.

    :param path: Path to the ``.plt`` file.
    :returns: Parsed :class:`StripChartSpec`.
    :raises ValueError: If the YAML document is empty or not a mapping.
    """
    with open(path, 'r', encoding='utf-8') as fobj:
        raw = yaml.safe_load(fobj)
    if not isinstance(raw, Mapping):
        raise ValueError(f'Invalid .plt chart specification in {path}')
    return StripChartSpec.from_dict(raw)


def load_strip_spec(path: str | Path) -> StripChartSpec:
    """Load either a ``.stp`` or ``.plt`` Strip Chart specification by suffix.

    :param path: Path to a ``.stp`` or ``.plt`` file.
    :returns: Parsed :class:`StripChartSpec`.
    :raises ValueError: If the file extension is unsupported or contents invalid.
    """
    suffix = Path(path).suffix.lower()
    if suffix == '.stp':
        return load_stp_spec(path)
    if suffix == '.plt':
        return load_plt_spec(path)
    raise ValueError(f'Unsupported Strip Chart format: {path}')


def save_plt_spec(spec: StripChartSpec, path: str | Path) -> Path:
    """Write a :class:`StripChartSpec` to a ``.plt`` YAML file.

    :param spec: Strip Chart specification to serialize.
    :param path: Target file path (extension is normalized to ``.plt``).
    :returns: Resolved output :class:`~pathlib.Path`.
    """
    out_path = Path(path).with_suffix('.plt')
    with open(out_path, 'w', encoding='utf-8') as fobj:
        yaml.safe_dump(spec.to_dict(), fobj, default_flow_style=False, sort_keys=False)
    return out_path


@dataclass
class PlotSeriesItem:
    """Single Y-channel entry inside an embedded :class:`PlotSeriesGroup`."""

    y: str
    axis: str = 'y'
    style: str = '-'
    label: str = ''

    @property
    def display_label(self) -> str:
        """Return explicit legend label, falling back to the Y PV name."""
        return self.label or self.y

    @property
    def axis_index(self) -> int:
        """Return integer index ``0``, ``1``, or ``2`` for ``'y'``, ``'y1'``, ``'y2'``."""
        return VALID_PLOT_AXES.index(self.axis)


@dataclass
class PlotSeriesGroup:
    """Group of Y-traces sharing an X source (PV name or ``'#'`` index)."""

    y_data: list[PlotSeriesItem] = field(default_factory=list)
    x_data: str = '#'


@dataclass
class PlotSpec:
    """Typed specification for an embedded ``Plot`` widget (``.plot`` YAML)."""

    series: list[PlotSeriesGroup] = field(default_factory=list)
    x_label: str | None = None
    y_label: str | None = None
    y1_label: str | None = None
    y2_label: str | None = None
    x_limits: tuple[float | None, float | None] | None = None
    y_limits: tuple[float | None, float | None] | None = None
    y1_limits: tuple[float | None, float | None] | None = None
    y2_limits: tuple[float | None, float | None] | None = None

    @property
    def is_empty(self) -> bool:
        """Return ``True`` when the specification defines no series."""
        return not self.series

    @property
    def y_axes_count(self) -> int:
        """Return the number of distinct Y-axes referenced by series items (1..3)."""
        used = {item.axis for group in self.series for item in group.y_data}
        return max(1, min(3, len(used)))

    def axis_label(self, axis: str) -> str | None:
        """Return the configured label for ``axis`` (``'y'``, ``'y1'``, or ``'y2'``)."""
        return getattr(self, f'{axis}_label', None)

    def axis_limits(self, axis: str) -> tuple[float | None, float | None] | None:
        """Return explicit ``(ymin, ymax)`` limits for ``axis``, or ``None``."""
        return getattr(self, f'{axis}_limits', None)

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any] | None,
        *,
        macros: Mapping[str, str] | None = None,
    ) -> PlotSpec:
        """Parse a ``.plot`` YAML mapping into a :class:`PlotSpec` with macro substitution.

        :param data: Raw YAML mapping, or ``None`` for an empty spec.
        :param macros: Optional key-value macro dictionary for ``{macro}`` expansion.
        :returns: Normalized :class:`PlotSpec`.
        """
        if not isinstance(data, Mapping):
            return cls()
        macro_map = dict(macros) if macros else {}

        def _opt_label(key: str) -> str | None:
            val = data.get(key)
            return None if val is None else _format_macro_str(val, macro_map)

        groups: list[PlotSeriesGroup] = []
        for raw_group in data.get('series') or []:
            if not isinstance(raw_group, Mapping):
                continue
            raw_x = raw_group.get('x-data', '#')
            x_data = _format_macro_str(raw_x, macro_map) if raw_x is not None else '#'
            items: list[PlotSeriesItem] = []
            for raw_item in raw_group.get('y-data') or []:
                if not isinstance(raw_item, Mapping) or 'y' not in raw_item:
                    continue
                y_name = _format_macro_str(raw_item['y'], macro_map)
                axis = str(raw_item.get('axis', 'y'))
                if axis not in VALID_PLOT_AXES:
                    axis = 'y'
                style = _format_macro_str(raw_item.get('style', '-'), macro_map)
                raw_label = raw_item.get('label', '')
                label = _format_macro_str(raw_label, macro_map) if raw_label else ''
                items.append(
                    PlotSeriesItem(y=y_name, axis=axis, style=style, label=label)
                )
            if items:
                groups.append(PlotSeriesGroup(y_data=items, x_data=x_data))

        return cls(
            series=groups,
            x_label=_opt_label('x-label'),
            y_label=_opt_label('y-label'),
            y1_label=_opt_label('y1-label'),
            y2_label=_opt_label('y2-label'),
            x_limits=_parse_limits(data.get('x-limits')),
            y_limits=_parse_limits(data.get('y-limits')),
            y1_limits=_parse_limits(data.get('y1-limits')),
            y2_limits=_parse_limits(data.get('y2-limits')),
        )


def load_plot_spec(
    path: str | Path | None,
    macros: Mapping[str, str] | str | None = None,
) -> PlotSpec:
    """Load an embedded ``.plot`` YAML specification with optional macro expansion.

    Returns an empty :class:`PlotSpec` (logging an error) if ``path`` is empty,
    missing, unreadable, empty YAML, or malformed YAML so embedded displays
    remain resilient.

    :param path: Path to the ``.plot`` file, or ``None``.
    :param macros: Optional macro dictionary or comma-separated macro string.
    :returns: Parsed :class:`PlotSpec` (empty on error).
    """
    if not path or not str(path).strip():
        return PlotSpec()
    spec_path = Path(path)
    if not spec_path.exists():
        logger.error('Plot specification file not found: %s', path)
        return PlotSpec()
    try:
        with open(spec_path, 'r', encoding='utf-8') as fobj:
            raw = yaml.safe_load(fobj)
    except (OSError, yaml.YAMLError) as err:
        logger.error('Invalid plot specification %s: %s', path, err)
        return PlotSpec()

    if isinstance(macros, str):
        macro_map = loader.parse_macro_spec(macros)
    elif macros is not None:
        macro_map = dict(macros)
    else:
        macro_map = {}

    return PlotSpec.from_dict(raw, macros=macro_map)


def _get_valid_y_values(
    x: numpy.ndarray,
    y_data: numpy.ndarray,
    x_range: tuple[float, float] | None,
) -> numpy.ndarray:
    """Slice ``y_data`` rows where ``x`` is finite and within ``x_range``."""
    valid = ~numpy.isnan(x)
    if x_range is not None:
        lo, hi = min(x_range), max(x_range)
        valid = valid & (x >= lo) & (x <= hi)
    return y_data[valid, :]


def standard_margins(
    x: numpy.ndarray,
    y_data: numpy.ndarray,
    x_range: tuple[float, float] | None = None,
    deviations: float = 1.0,
) -> list[tuple[float, float]]:
    """Calculate per-series ``(ymin, ymax)`` margins at ``mean +/- deviations * std``.

    NaN-safe: rows with NaN ``x`` are excluded, and empty or all-NaN Y columns
    yield ``(nan, nan)``.

    :param x: Shared 1D X-axis array.
    :param y_data: 2D Y-axis array with shape ``(num_samples, num_series)``.
    :param x_range: Optional ``(xmin, xmax)`` window to restrict rows.
    :param deviations: Number of standard deviations around the mean.
    :returns: List of ``(ymin, ymax)`` tuples, one per series column.
    """
    y_values = _get_valid_y_values(x, y_data, x_range)
    num_values, num_plots = y_values.shape
    margins: list[tuple[float, float]] = []
    for i in range(num_plots):
        col = y_values[:, i]
        if num_values == 0 or not numpy.any(~numpy.isnan(col)):
            margins.append((numpy.nan, numpy.nan))
            continue
        mean = float(numpy.nanmean(col))
        std = float(numpy.nanstd(col)) * deviations
        margins.append((mean - std, mean + std))
    return margins


def stack_margins(
    x: numpy.ndarray,
    y_data: numpy.ndarray,
    x_range: tuple[float, float] | None = None,
    padding: float = 0.05,
) -> list[tuple[float, float]]:
    """Calculate non-overlapping waterfall skyline ``(ymin, ymax)`` margins.

    NaN-safe: empty or all-NaN Y columns yield ``(nan, nan)`` without corrupting
    the skyline for remaining series.

    :param x: Shared 1D X-axis array.
    :param y_data: 2D Y-axis array with shape ``(num_samples, num_series)``.
    :param x_range: Optional ``(xmin, xmax)`` window to restrict rows.
    :param padding: Vertical buffer between stacked traces as a fraction of range.
    :returns: List of ``(ymin, ymax)`` tuples, one per series column.
    """
    norm_ydata = _get_valid_y_values(x, y_data, x_range)
    num_values, num_plots = norm_ydata.shape
    if num_values == 0:
        return [(numpy.nan, numpy.nan) for _ in range(num_plots)]

    offsets = numpy.full((num_plots,), numpy.nan, dtype=float)
    scales = numpy.ones((num_plots,), dtype=float)
    skyline = numpy.zeros((num_values,), dtype=float)
    valid_cols = numpy.zeros((num_plots,), dtype=bool)

    for i in range(num_plots):
        y = norm_ydata[:, i]
        finite = ~numpy.isnan(y)
        if not numpy.any(finite):
            continue
        valid_cols[i] = True
        y_min = float(numpy.nanmin(y))
        y_max = float(numpy.nanmax(y))
        offsets[i] = y_min
        if y_max > y_min:
            scales[i] = 1.0 / (y_max - y_min)
        scaled_y = (y - offsets[i]) * scales[i]

        shift = float(numpy.nanmax(skyline - scaled_y)) + padding
        offsets[i] -= shift / scales[i]

        shifted = scaled_y + shift
        skyline = numpy.where(numpy.isnan(shifted), skyline, shifted)

    if not numpy.any(valid_cols):
        return [(numpy.nan, numpy.nan) for _ in range(num_plots)]

    top_margin = float(numpy.nanmax(skyline)) + padding
    return [
        (float(offsets[i]), float((top_margin / scales[i]) + offsets[i]))
        if valid_cols[i]
        else (numpy.nan, numpy.nan)
        for i in range(num_plots)
    ]


def find_cursor_index(x_data: numpy.ndarray | None, x: float) -> int | None:
    """Find the index of the finite sample in ``x_data`` nearest to ``x``.

    Handles both descending ``StripBuffer`` relative-time arrays with trailing
    ``NaN``s and ascending X arrays safely.

    :param x_data: 1D X-axis array (may contain ``NaN``s), or ``None``.
    :param x: Cursor X coordinate in data units.
    :returns: Row index of the nearest finite sample, or ``None`` if empty.
    """
    if x_data is None or x_data.size == 0 or numpy.isnan(x):
        return None
    valid_indices = numpy.flatnonzero(~numpy.isnan(x_data))
    if valid_indices.size == 0:
        return None
    valid_x = x_data[valid_indices]
    clamped = max(float(numpy.min(valid_x)), min(float(x), float(numpy.max(valid_x))))
    nearest_pos = int(numpy.argmin(numpy.abs(valid_x - clamped)))
    return int(valid_indices[nearest_pos])


def apply_waterfall(y_data: numpy.ndarray) -> numpy.ndarray:
    """Apply the embedded Plot waterfall cumulative-sum transform along rows.

    :param y_data: 2D Y-axis array.
    :returns: Transformed 2D array of the same shape.
    """
    return numpy.cumsum(y_data[::-1, :], axis=0)[::-1, :]


def export_chart_data(structured: numpy.ndarray, path: str | Path) -> Path:
    """Archive a structured time-series array to HDF5, Excel, or CSV.

    Drops rows with ``NaN`` in the ``'time'`` column (when present) and
    dispatches format by suffix:

    - ``.h5`` / ``.hdf5`` → HDF5 (key ``'data'``, ``complevel=9``, ``complib='blosc:zstd'``)
    - ``.xlsx`` → Excel workbook
    - any other suffix (including ``.csv`` or none) → CSV

    :param structured: Structured NumPy array from ``TimeSeriesBuffer.get_structured()``.
    :param path: Target output path; its suffix is normalized to the chosen format.
    :returns: Resolved output :class:`~pathlib.Path` written to disk.
    """
    df = pandas.DataFrame.from_records(structured)
    if 'time' in df.columns:
        df = df.dropna(subset=['time'])

    target = Path(path)
    ext = target.suffix.lower()
    if ext in ('.h5', '.hdf5'):
        out_path = target.with_suffix('.h5')
        df.to_hdf(str(out_path), key='data', complevel=9, complib='blosc:zstd')
    elif ext == '.xlsx':
        out_path = target.with_suffix('.xlsx')
        df.to_excel(str(out_path))
    else:
        out_path = target.with_suffix('.csv')
        df.to_csv(str(out_path))
    return out_path


_DARK_STYLE_PATH: Path = Path(__file__).parent / 'resources' / 'dark.mplstyle'
_DARK_FG: str = '#9c9c9c'
_DARK_BG: str = '#303030'
_LIGHT_FG: str = '#000'
_LIGHT_BG: str = '#fff'
Y_AXIS_OFFSET: int = 60


@contextmanager
def matplotlib_style_context(style: str | Path) -> Iterator[None]:
    """Apply a Matplotlib style within a scoped context without global mutation.

    :param style: Matplotlib style name (e.g. ``'default'``) or path to an
        ``.mplstyle`` file.
    """
    with mpl_style.context(str(style)):
        yield


class StripChartController:
    """Headless Matplotlib multi-axis controller for the standalone Strip Chart.

    Owns the :class:`~matplotlib.figure.Figure`, overlaid left ``twinx`` axes,
    ``symlog`` scaling, line visibility, active Y-axis highlighting, cursor
    marker placement, and margin/reset operations with zero GTK dependencies.
    """

    def __init__(
        self,
        figure: Figure | None = None,
        *,
        dpi: int = 80,
        marker_size: float = 5.0,
    ) -> None:
        """Initialize the Strip Chart controller around a Matplotlib figure.

        :param figure: Optional existing :class:`~matplotlib.figure.Figure` to
            reuse across reconfigurations (keeps an attached GTK canvas bound).
        :param dpi: DPI used when creating a new figure.
        :param marker_size: Cursor highlight marker size in points.
        """
        self.figure: Figure = figure if figure is not None else Figure(dpi=dpi)
        self.figure.set_layout_engine('tight')
        self.marker_size: float = float(marker_size)
        self.spec: StripChartSpec = StripChartSpec()
        self.axes: list[Axes] = []
        self.lines: list[Line2D] = []
        self.cursor_line: Line2D | None = None
        self.markers: list[int] = []
        self.selected_yaxis: int | None = None
        self.activated: bool = False

    def configure(
        self,
        spec: StripChartSpec | None,
        *,
        now: datetime | None = None,
    ) -> None:
        """Rebuild axes, line artists, and cursor for ``spec`` using scoped styling.

        :param spec: Strip Chart specification to render (empty if ``None``).
        :param now: Optional timestamp for the initial X-axis label.
        """
        self.spec = spec if spec is not None else StripChartSpec()
        self.axes = []
        self.lines = []
        self.cursor_line = None
        self.markers = []
        self.selected_yaxis = None
        self.activated = False

        if self.spec.options.dark:
            style: str | Path = _DARK_STYLE_PATH
            fg_color = _DARK_FG
            bg_color = _DARK_BG
        else:
            style = 'default'
            fg_color = _LIGHT_FG
            bg_color = _LIGHT_BG

        with matplotlib_style_context(style):
            self.figure.clear()
            self.figure.patch.set_facecolor(bg_color)

            host = self.figure.add_subplot()
            timestamp = now if now is not None else datetime.now()
            host.set_xlabel(timestamp.strftime('%b %d\n%H:%M:%S'), loc='right')
            host.xaxis.grid(linewidth=0.5, linestyle=':', color=fg_color)
            host.xaxis.grid(self.spec.options.x_grid)
            self.cursor_line = host.axvline(
                1, ls='none', lw=1, color=fg_color, alpha=0.5
            )
            self.axes = [host]

            marker_style = MarkerStyle(marker='o', fillstyle='full')
            for i, series in enumerate(self.spec.plots):
                if i == 0:
                    axis = host
                else:
                    axis = host.twinx()
                    axis.yaxis.tick_left()
                    axis.yaxis.set_label_position('left')
                    axis.set_frame_on(False)
                    self.axes.append(axis)

                if series.log:
                    axis.set_yscale('symlog')

                axis.yaxis.set_visible(i == 0)
                axis.yaxis.grid(linewidth=0.5, linestyle=':', color=fg_color)
                axis.yaxis.grid(self.spec.options.y_grid and i == 0)
                axis.tick_params(axis='y', colors=series.color)

                ln, = axis.plot(
                    [],
                    [],
                    '-',
                    marker=marker_style,
                    markevery=[],
                    color=series.color,
                    markerfacecolor=bg_color,
                    markersize=self.marker_size,
                    lw=self.spec.options.line_width,
                )
                ln.set_visible(series.show)
                if series.ymax > series.ymin:
                    axis.set_ylim(series.ymin, series.ymax)
                self.lines.append(ln)

    def select_y_axis(self, index: int) -> int | None:
        """Select or toggle the highlighted Y-axis and trace linewidth for ``index``.

        :param index: Zero-based series index activated in the legend.
        :returns: Currently highlighted series index, or ``None`` if toggled off.
        """
        if not (0 <= index < len(self.axes)):
            return self.selected_yaxis

        self.selected_yaxis = None if self.selected_yaxis == index else index
        base_lw = self.spec.options.line_width
        for i, axis in enumerate(self.axes):
            is_visible = i == index
            axis.yaxis.set_visible(is_visible)
            axis.yaxis.grid(is_visible and self.spec.options.y_grid)
            if i < len(self.lines):
                width = 3.0 * base_lw if i == self.selected_yaxis else base_lw
                self.lines[i].set_linewidth(width)
        return self.selected_yaxis

    def update_cursor(
        self,
        x_data: numpy.ndarray | None,
        x_value: float | None,
    ) -> int | None:
        """Update cursor vertical line and trace markers for pointer X coordinate.

        :param x_data: Current 1D X-axis array from the sampler, or ``None``.
        :param x_value: Pointer X coordinate in data units, or ``None`` when
            outside the axes.
        :returns: Active sample index under the cursor, or ``None`` when hidden.
        """
        markers: list[int] = []
        if (
            x_value is not None
            and x_data is not None
            and self.activated
            and self.cursor_line is not None
        ):
            idx = find_cursor_index(x_data, x_value)
            if idx is not None:
                self.cursor_line.set_linestyle('-')
                self.cursor_line.set_xdata([float(x_data[idx])])
                markers = [idx]
            else:
                self.cursor_line.set_linestyle('none')
        elif self.cursor_line is not None:
            self.cursor_line.set_linestyle('none')

        if markers != self.markers:
            self.markers = markers
            for ln in self.lines:
                ln.set_markevery(markers)
        return markers[0] if markers else None

    def apply_frame(
        self,
        x_data: numpy.ndarray | None,
        y_data: numpy.ndarray | None,
        *,
        end_time: datetime | None = None,
        paused: bool = False,
    ) -> list[float] | None:
        """Render a new time-series frame onto all trace artists.

        :param x_data: 1D relative-time array from ``StripSampler.x_data()``.
        :param y_data: 2D PV-value array from ``StripSampler.y_data()``.
        :param end_time: Optional timestamp of the newest sample for X-label.
        :param paused: When ``True``, skips updating line data while still
            returning cursor/latest legend values.
        :returns: List of per-series scalar values for legend display, or
            ``None`` when no data is available.
        """
        if x_data is None or y_data is None or not self.axes:
            return None

        num_series = min(len(self.lines), y_data.shape[1])
        finder = self.markers[0] if self.markers else 0
        values: list[float] = []

        for j in range(num_series):
            ln = self.lines[j]
            if not paused:
                ln.set_data(x_data, y_data[:, j])
            line_y = numpy.asarray(ln.get_ydata(), dtype=float)
            if 0 <= finder < line_y.size:
                values.append(float(line_y[finder]))
            else:
                values.append(float('nan'))

        if not self.activated:
            xmin, xmax = -self.spec.options.period, 0.0
            if xmin != xmax:
                self.axes[0].set_xlim(xmin, xmax)
            self.activated = True

        if end_time is not None:
            self.axes[0].set_xlabel(end_time.strftime('%b %d\n%H:%M:%S'), loc='right')

        return values

    def set_margins(self, margins: Sequence[tuple[float, float]]) -> None:
        """Apply per-axis ``(ymin, ymax)`` limits, skipping invalid or NaN pairs.

        :param margins: Sequence of ``(ymin, ymax)`` tuples aligned with :attr:`axes`.
        """
        for i, axis in enumerate(self.axes):
            if i >= len(margins):
                break
            ymin, ymax = margins[i]
            if ymax > ymin:
                axis.set_ylim(ymin, ymax)

    def auto_scale(
        self,
        x_data: numpy.ndarray | None,
        y_data: numpy.ndarray | None,
        deviations: float = 1.0,
    ) -> list[tuple[float, float]]:
        """Auto-scale all Y-axes around visible-window mean +/- ``deviations`` std.

        :param x_data: 1D X-axis array.
        :param y_data: 2D Y-axis array.
        :param deviations: Number of standard deviations.
        :returns: Computed ``(ymin, ymax)`` margin list.
        """
        if x_data is None or y_data is None or not self.axes:
            return []
        margins = standard_margins(
            x_data,
            y_data,
            x_range=self.axes[0].get_xlim(),
            deviations=deviations,
        )
        self.set_margins(margins)
        return margins

    def stack(
        self,
        x_data: numpy.ndarray | None,
        y_data: numpy.ndarray | None,
        padding: float = 0.1,
    ) -> list[tuple[float, float]]:
        """Stack traces vertically using waterfall skyline margins.

        :param x_data: 1D X-axis array.
        :param y_data: 2D Y-axis array.
        :param padding: Fractional vertical buffer between traces.
        :returns: Computed ``(ymin, ymax)`` margin list.
        """
        if x_data is None or y_data is None or not self.axes:
            return []
        margins = stack_margins(
            x_data,
            y_data,
            x_range=self.axes[0].get_xlim(),
            padding=padding,
        )
        self.set_margins(margins)
        return margins

    def reset(self, x_data: numpy.ndarray | None) -> None:
        """Restore X window to ``period`` and Y limits to baseline spec limits.

        :param x_data: 1D X-axis array used to locate ``xmax``, or ``None``.
        """
        if not self.axes:
            return
        if x_data is not None and numpy.any(~numpy.isnan(x_data)):
            xmax = float(numpy.nanmax(x_data))
            xmin = xmax - self.spec.options.period
            if xmin != xmax:
                self.axes[0].set_xlim(xmin, xmax)
        margins = [series.reset_limits() for series in self.spec.plots]
        self.set_margins(margins)


class EmbeddedPlotController:
    """Headless Matplotlib multi-axis controller for the embedded ``Plot`` widget.

    Owns the :class:`~matplotlib.figure.Figure`, right-offset ``y``/``y1``/``y2``
    axes, XY vs. strip mode rendering, waterfall transform, and per-axis
    auto-limit calculation with zero GTK dependencies.
    """

    def __init__(
        self,
        spec: PlotSpec,
        *,
        scheme: str = 'default',
        dpi: int = 60,
        line_width: float = 0.75,
        marker_size: float = 5.0,
        strip_plot: bool = False,
        legend: bool = False,
        y_margin: float = 2.0,
        waterfall: bool = False,
        figure: Figure | None = None,
        now: datetime | None = None,
    ) -> None:
        """Build the Matplotlib figure, axes, and line artists for ``spec``.

        :param spec: Parsed :class:`PlotSpec`.
        :param scheme: Matplotlib style name or path for scoped styling.
        :param dpi: Figure DPI when creating a new figure.
        :param line_width: Trace line width in points.
        :param marker_size: Trace marker size in points.
        :param strip_plot: ``True`` for rolling strip mode; ``False`` for XY mode.
        :param legend: ``True`` to attach a top figure legend.
        :param y_margin: Auto-limit padding multiplier in standard deviations.
        :param waterfall: ``True`` to apply :func:`apply_waterfall` to Y frames.
        :param figure: Optional pre-existing figure to populate.
        :param now: Optional timestamp for initial strip-mode X-label.
        """
        self.spec: PlotSpec = spec
        self.scheme: str = scheme
        self.line_width: float = float(line_width)
        self.marker_size: float = float(marker_size)
        self.strip_plot: bool = bool(strip_plot)
        self.legend_enabled: bool = bool(legend)
        self.y_margin: float = float(y_margin)
        self.waterfall: bool = bool(waterfall)
        self.axes: dict[str, Axes] = {}
        self.plot_groups: list[list[Line2D]] = []
        self.selectors: list[numpy.ndarray] = []

        with matplotlib_style_context(self.scheme):
            self.figure: Figure = figure if figure is not None else Figure(dpi=dpi)
            self.figure.set_layout_engine('constrained')
            self._setup_axes(now=now)
            self._setup_series()
            if self.legend_enabled and any(self.plot_groups):
                self.figure.legend(
                    loc='outside upper right',
                    frameon=False,
                    mode='expand',
                    ncol=4,
                    borderaxespad=0,
                )

    def _setup_axes(self, *, now: datetime | None = None) -> None:
        """Create host ``y`` axis and any referenced right-offset ``y1``/``y2`` axes."""
        host = self.figure.add_subplot()
        if self.spec.x_limits is not None:
            host.set_xlim(*self.spec.x_limits)
        original_pos = host.get_position()
        host.set_position((0.1, original_pos.y0, 0.88, original_pos.height))
        self.axes['y'] = host

        used_axes = {
            item.axis for group in self.spec.series for item in group.y_data
        }
        extra_axes: list[str] = []
        if 'y1' in used_axes or 'y2' in used_axes:
            extra_axes.append('y1')
        if 'y2' in used_axes:
            extra_axes.append('y2')

        for offset_idx, axis_name in enumerate(extra_axes):
            axis = host.twinx()
            axis.spines['right'].set_position(('outward', Y_AXIS_OFFSET * offset_idx))
            axis.xaxis.set_ticks([])
            self.axes[axis_name] = axis

        for axis_name in VALID_PLOT_AXES:
            axis = self.axes.get(axis_name)
            if axis is None:
                continue
            label = self.spec.axis_label(axis_name)
            if label is not None:
                axis.set_ylabel(label)
            limits = self.spec.axis_limits(axis_name)
            if limits is not None:
                axis.set_ylim(*limits)

        if self.strip_plot:
            timestamp = now if now is not None else datetime.now()
            host.set_xlabel(timestamp.strftime('%b %d, %H:%M:%S'), loc='right')
        elif self.spec.x_label:
            host.set_xlabel(self.spec.x_label, loc='center')

    def _setup_series(self) -> None:
        """Create Matplotlib line artists and axis selectors for all series groups."""
        for group in self.spec.series:
            artists: list[Line2D] = []
            selectors: list[int] = []
            for item in group.y_data:
                axis = self.axes[item.axis]
                ln, = axis.plot(
                    [],
                    [],
                    item.style,
                    ms=self.marker_size,
                    lw=self.line_width,
                    label=item.display_label,
                )
                artists.append(ln)
                selectors.append(item.axis_index)
            self.plot_groups.append(artists)
            self.selectors.append(numpy.array(selectors, dtype=int))

    def update_series(
        self,
        group_index: int,
        x_data: numpy.ndarray | None,
        y_data: numpy.ndarray | None,
        *,
        period: float | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Update line artists and per-axis auto-limits for ``group_index``.

        :param group_index: Index into :attr:`plot_groups`.
        :param x_data: 1D X-axis array from the sampler, or ``None``.
        :param y_data: 2D Y-axis array from the sampler, or ``None``.
        :param period: Visible strip window in seconds when ``strip_plot`` is ``True``.
        :param now: Optional timestamp for updating strip-mode X-label.
        :returns: ``True`` if the figure was updated and should be redrawn.
        """
        if x_data is None or y_data is None:
            return False
        if not (0 <= group_index < len(self.plot_groups)):
            return False

        artists = self.plot_groups[group_index]
        selectors = self.selectors[group_index]
        frame_y = apply_waterfall(y_data) if self.waterfall else y_data

        num_lines = min(len(artists), frame_y.shape[1])
        for j in range(num_lines):
            artists[j].set_data(x_data, frame_y[:, j])

        host = self.axes['y']
        if self.strip_plot and period is not None:
            xmin, xmax = -float(period), 0.0
            if xmin != xmax:
                host.set_xlim(xmin, xmax)
        elif self.spec.x_limits is None and not numpy.isnan(x_data).all():
            vx_min = float(numpy.nanmin(x_data))
            vx_max = float(numpy.nanmax(x_data))
            if vx_min != vx_max:
                host.set_xlim(vx_min, vx_max)

        for axis_idx in numpy.unique(selectors):
            axis_name = VALID_PLOT_AXES[int(axis_idx)]
            axis = self.axes[axis_name]
            if self.spec.axis_limits(axis_name) is not None:
                continue
            sel = selectors == axis_idx
            selected_y = frame_y[:, sel]
            if numpy.isnan(selected_y).all():
                continue
            vy_min = float(numpy.nanmin(selected_y))
            vy_max = float(numpy.nanmax(selected_y))
            dev = float(numpy.nanstd(selected_y))
            if vy_min != vy_max or dev > 0.0:
                axis.set_ylim(
                    vy_min - self.y_margin * dev,
                    vy_max + self.y_margin * dev,
                )

        if self.strip_plot:
            timestamp = now if now is not None else datetime.now()
            host.set_xlabel(timestamp.strftime('%b %d, %H:%M:%S'), loc='right')

        return True
