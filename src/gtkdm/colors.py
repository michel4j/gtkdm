"""Color Sequence palettes, ANSI terminal helpers, and pure-Python hex/RGB utilities."""

from __future__ import annotations

import colorsys
from collections.abc import Sequence

# Lower case letters represent lighter version of same color
COLOR_NAMES = {
    'R': 'red',
    'G': 'green',
    'Y': 'yellow',
    'O': 'orange',
    'P': 'purple',
    'B': 'blue',
    'K': 'black',
    'A': 'grey',
    'C': 'cyan',
    'W': 'white',
    'M': 'magenta',
}

DEFAULT = {
    'R': '#ef2929',
    'G': '#73d216',
    'Y': '#fce94f',
    'O': '#fcaf3e',
    'P': '#ad7fa8',
    'B': '#729fcf',
    'K': '#000000',
    'A': '#888a85',
    'C': '#17becf',
    'W': '#ffffff',
    'M': '#88419d',

    'r': '#ef2929',
    'g': '#73d216',
    'y': '#fce94f',
    'o': '#fcaf3e',
    'p': '#ad7fa8',
    'b': '#729fcf',
    'k': '#000000',
    'a': '#888a85',
    'c': '#17becf',
    'w': '#ffffff',
    'm': '#88419d',
}

TANGO = {
    'R': '#EF2929',
    'G': '#8AE234',
    'Y': '#FCE94F',
    'O': '#C4A000',
    'P': '#AD7FA8',
    'B': '#729FCF',
    'K': '#2E3436',
    'A': '#555753',
    'C': '#34E2E2',
    'W': '#EEEEEC',
    'M': '#75507B',

    'r': '#ef2929',
    'g': '#73d216',
    'y': '#fce94f',
    'o': '#fcaf3e',
    'p': '#ad7fa8',
    'b': '#729fcf',
    'k': '#000000',
    'a': '#888a85',
    'c': '#17becf',
    'w': '#ffffff',
    'm': '#88419d',
}

SOLAR = {
    'R': '#DC322F',
    'G': '#859900',
    'Y': '#B58900',
    'O': '#CB4B16',
    'P': '#D33682',
    'B': '#268BD2',
    'K': '#000000',
    'A': '#586E75',
    'C': '#2AA198',
    'W': '#FFFFFF',
    'M': '#75507B',

    'r': '#ef2929',
    'g': '#73d216',
    'y': '#fce94f',
    'o': '#fcaf3e',
    'p': '#ad7fa8',
    'b': '#729fcf',
    'k': '#000000',
    'a': '#888a85',
    'c': '#17becf',
    'w': '#ffffff',
    'm': '#88419d',
}


def color_code(spec: str | int, base: int) -> str:
    """Encode a 256-color ANSI SGR parameter sequence.

    :param spec: 8-bit ANSI color index (0..255); other values reset to default.
    :param base: ANSI base code (30 for foreground, 40 for background).
    :returns: Semicolon-delimited ANSI SGR parameter string.
    """
    if isinstance(spec, int) and 0 <= spec <= 255:
        return ';'.join(str(v) for v in (base + 8, 5, spec))
    return str(base + 9)


def color(s: str, fg: str | int | None = None, bg: str | int | None = None) -> str:
    """Wrap a string with ANSI foreground and/or background color codes.

    :param s: String to format.
    :param fg: Optional foreground color specification.
    :param bg: Optional background color specification.
    :returns: ANSI-formatted string, or ``s`` unchanged when no colors are given.
    """
    codes = []

    if fg:
        codes.append(color_code(fg, 30))
    if bg:
        codes.append(color_code(bg, 40))

    if codes:
        return '\x1b[{0}m{1}\x1b[0m'.format(';'.join(codes), s)
    return s


def _clamp_byte(value: float) -> int:
    """Clamp a normalized ``[0.0, 1.0]`` channel float and round to ``0..255``."""
    return round(max(0.0, min(1.0, float(value))) * 255)


def rgb_to_hex(r: float, g: float, b: float) -> str:
    """Convert normalized RGB channel floats in ``[0.0, 1.0]`` to ``#rrggbb``.

    Out-of-range channel values are clamped to ``[0.0, 1.0]`` before rounding.

    :param r: Red channel value.
    :param g: Green channel value.
    :param b: Blue channel value.
    :returns: Lowercase hexadecimal color string such as ``"#ff00dd"``.
    """
    return f'#{_clamp_byte(r):02x}{_clamp_byte(g):02x}{_clamp_byte(b):02x}'


def str_to_hex(values: Sequence[str | float], bits: int = 8) -> str:
    """Convert a 3-element sequence of channel values to a ``#rrggbb`` hex string.

    :param values: Sequence of three numeric strings or numbers ``(r, g, b)``.
    :param bits: Bit depth per channel (e.g. 8 or 16).
    :returns: Lowercase hexadecimal color string such as ``"#ff00dd"``.
    """
    max_value = (1 << bits) - 1
    r, g, b = (float(v) / max_value for v in values)
    return rgb_to_hex(r, g, b)


def _parse_rgb(spec: str | Sequence[float]) -> tuple[float, float, float]:
    """Parse a hex string or normalized RGB/RGBA tuple into ``(r, g, b)`` floats."""
    if isinstance(spec, str):
        if not spec.startswith('#'):
            raise ValueError(f'Unsupported color string: {spec!r}')
        raw = spec[1:]
        if len(raw) == 3:
            try:
                return tuple(int(ch * 2, 16) / 255.0 for ch in raw)  # type: ignore[return-value]
            except ValueError as err:
                raise ValueError(f'Invalid hex color: {spec!r}') from err
        if len(raw) in (6, 8):
            try:
                return (
                    int(raw[0:2], 16) / 255.0,
                    int(raw[2:4], 16) / 255.0,
                    int(raw[4:6], 16) / 255.0,
                )
            except ValueError as err:
                raise ValueError(f'Invalid hex color: {spec!r}') from err
        raise ValueError(f'Invalid hex color length: {spec!r}')

    if isinstance(spec, (tuple, list)) and len(spec) in (3, 4):
        try:
            r, g, b = (max(0.0, min(1.0, float(v))) for v in spec[:3])
        except (TypeError, ValueError) as err:
            raise ValueError(f'Invalid RGB tuple: {spec!r}') from err
        return (r, g, b)

    raise ValueError(f'Unsupported color specification: {spec!r}')


def darker(color1: str | Sequence[float], color2: str | Sequence[float]) -> bool:
    """Test whether ``color1`` has lower HLS lightness than ``color2``.

    Accepts ``#rgb``, ``#rrggbb``, ``#rrggbbaa`` hex strings (alpha ignored)
    and 3- or 4-element normalized RGB/RGBA float tuples.

    :param color1: First color specification.
    :param color2: Second color specification.
    :returns: ``True`` if ``color1`` is darker than ``color2``.
    :raises ValueError: If either color specification is invalid.
    """
    c1 = _parse_rgb(color1)
    c2 = _parse_rgb(color2)
    return colorsys.rgb_to_hls(*c1)[1] < colorsys.rgb_to_hls(*c2)[1]
