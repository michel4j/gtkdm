"""Tier 1 pure-Python unit tests for Color Sequence palettes and helpers (gtkdm.colors)."""

from __future__ import annotations

import subprocess
import sys
import unittest

from gtkdm import colors


class TestColorsMatplotlibFree(unittest.TestCase):
    """Verify importing gtkdm.colors and gtkdm.utils never imports matplotlib."""

    def test_import_colors_and_utils_without_matplotlib(self) -> None:
        """Clean subprocess import of gtkdm.colors and gtkdm.utils must not load matplotlib."""
        code = (
            'import sys; '
            'import gtkdm.colors, gtkdm.utils; '
            'loaded = [m for m in sys.modules if m == "matplotlib" or m.startswith("matplotlib.")]; '
            'assert not loaded, f"unexpected matplotlib modules: {loaded}"'
        )
        proc = subprocess.run(
            [sys.executable, '-c', code],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)

    def test_dead_helpers_removed(self) -> None:
        """Unused is_string and _join helpers must not exist on gtkdm.colors."""
        self.assertFalse(hasattr(colors, 'is_string'))
        self.assertFalse(hasattr(colors, '_join'))


class TestColorPalettesAndAnsi(unittest.TestCase):
    """Verify Color Sequence palettes and ANSI formatting helpers."""

    def test_palettes_preserved(self) -> None:
        """COLOR_NAMES, DEFAULT, TANGO, and SOLAR retain expected keys and hex values."""
        expected_upper = {'R', 'G', 'Y', 'O', 'P', 'B', 'K', 'A', 'C', 'W', 'M'}
        self.assertEqual(set(colors.COLOR_NAMES.keys()), expected_upper)
        expected_all = expected_upper | {k.lower() for k in expected_upper}
        for palette in (colors.DEFAULT, colors.TANGO, colors.SOLAR):
            self.assertEqual(set(palette.keys()), expected_all)
        self.assertEqual(colors.TANGO['R'], '#EF2929')
        self.assertEqual(colors.DEFAULT['G'], '#73d216')
        self.assertEqual(colors.SOLAR['B'], '#268BD2')

    def test_color_code_and_ansi_color(self) -> None:
        """color_code and color format 256-color and reset ANSI escape codes."""
        self.assertEqual(colors.color_code(202, 30), '38;5;202')
        self.assertEqual(colors.color_code(0, 40), '48;5;0')
        self.assertEqual(colors.color_code(255, 30), '38;5;255')
        self.assertEqual(colors.color_code(300, 30), '39')
        self.assertEqual(colors.color_code('invalid', 40), '49')

        self.assertEqual(colors.color('hi', fg=196), '\x1b[38;5;196mhi\x1b[0m')
        self.assertEqual(colors.color('hi', bg=57), '\x1b[48;5;57mhi\x1b[0m')
        self.assertEqual(colors.color('hi', fg=202, bg=57), '\x1b[38;5;202;48;5;57mhi\x1b[0m')
        self.assertEqual(colors.color('hi'), 'hi')


class TestColorConversions(unittest.TestCase):
    """Verify pure-Python rgb_to_hex, str_to_hex, and darker helpers."""

    def test_rgb_to_hex_rounding_and_clamping(self) -> None:
        """rgb_to_hex clamps to [0.0, 1.0], rounds to nearest byte, and returns lowercase hex."""
        self.assertEqual(colors.rgb_to_hex(0.0, 0.0, 0.0), '#000000')
        self.assertEqual(colors.rgb_to_hex(1.0, 1.0, 1.0), '#ffffff')
        self.assertEqual(colors.rgb_to_hex(1.0, 0.0, 0.5), '#ff0080')
        self.assertEqual(colors.rgb_to_hex(-0.5, 1.5, 0.25), '#00ff40')

    def test_str_to_hex_8bit_and_16bit(self) -> None:
        """str_to_hex converts 8-bit and 16-bit string tuples to lowercase #rrggbb."""
        self.assertEqual(colors.str_to_hex(('255', '0', '221')), '#ff00dd')
        self.assertEqual(colors.str_to_hex(('0', '128', '255'), bits=8), '#0080ff')
        self.assertEqual(colors.str_to_hex(('65535', '0', '32768'), bits=16), '#ff0080')
        self.assertEqual(colors.str_to_hex(('0', '0', '0'), bits=16), '#000000')
        self.assertEqual(colors.str_to_hex(('70000', '-10', '65535'), bits=16), '#ff00ff')

    def test_darker_hex_formats_and_tuples(self) -> None:
        """darker compares HLS lightness across #rgb, #rrggbb, #rrggbbaa, and RGB/RGBA tuples."""
        self.assertTrue(colors.darker('#000000', '#ffffff'))
        self.assertFalse(colors.darker('#ffffff', '#000000'))
        self.assertFalse(colors.darker('#808080', '#808080'))

        # Short #rgb and uppercase
        self.assertTrue(colors.darker('#000', '#FFF'))
        self.assertFalse(colors.darker('#f0f', '#000'))

        # #rrggbbaa ignores alpha
        self.assertTrue(colors.darker('#101010ff', '#f0f0f000'))
        self.assertFalse(colors.darker('#f0f0f000', '#101010ff'))

        # Normalized RGB / RGBA tuples
        self.assertTrue(colors.darker((0.1, 0.1, 0.1), (0.9, 0.9, 0.9)))
        self.assertTrue(colors.darker((0.1, 0.1, 0.1, 1.0), (0.9, 0.9, 0.9, 0.2)))
        self.assertTrue(colors.darker('#222', (0.8, 0.8, 0.8)))

    def test_darker_invalid_inputs_raise_value_error(self) -> None:
        """darker raises ValueError on named colors, malformed hex, or invalid tuples."""
        for bad in ('red', '#12', '#12345', '#1234567', '#gggggg', '123456', (0.1, 0.2), (1, 2, 3, 4, 5), 123):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    colors.darker(bad, '#ffffff')


if __name__ == '__main__':
    unittest.main()
