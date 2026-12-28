"""Tier 2 GTK 4 harness and CSS smoke tests."""

from __future__ import annotations

import unittest

import gtkdm
from tests.gtk.harness import GtkTestCase


class TestGtk4HarnessAndCss(GtkTestCase):
    """Verify GTK 4 harness lifecycle and stylesheet parsing."""

    def test_mount_label_and_pump_events(self) -> None:
        """Mounting a GTK 4 Label realizes it and pumps events cleanly."""
        from gi.repository import Gtk

        label = Gtk.Label(label='GtkDM GTK4')
        window = self.mount_widget(label)
        self.assertTrue(window.get_realized())
        self.assertTrue(label.get_realized())
        self.assertEqual(label.get_label(), 'GtkDM GTK4')

    def test_load_css_parses_cleanly_under_gtk4(self) -> None:
        """All bundled stylesheets load in GTK 4 without errors or legacy constructs."""
        from pathlib import Path
        import re

        from gi.repository import Gtk

        pkg_root = Path(gtkdm.__file__).resolve().parent
        stylesheets = (
            pkg_root / 'resources' / 'style.css',
            pkg_root / 'editor' / 'resources' / 'style.css',
            pkg_root / 'editor' / 'widgets' / 'theme-switcher.css',
        )
        legacy_pattern = re.compile(
            r'@define-color\b|@[a-z][a-z0-9_-]*\b|(?<![\w-])(?:alpha|shade|mix|lighter|darker)\s*\(|\bcombobox\b|\.combo\b'
        )
        for css_path in stylesheets:
            with self.subTest(stylesheet=str(css_path)):
                errors: list[str] = []
                provider = Gtk.CssProvider()
                provider.connect(
                    'parsing-error',
                    lambda _p, _sec, err, errs=errors: errs.append(str(err)),
                )
                provider.load_from_path(str(css_path))
                self.assertEqual(errors, [], f'GTK 4 CSS parsing errors in {css_path}: {errors}')
                text = css_path.read_text(encoding='utf-8')
                matches = legacy_pattern.findall(text)
                self.assertEqual(matches, [], f'Legacy GTK CSS constructs in {css_path}: {matches}')
        self.assertTrue(gtkdm.load_css())


if __name__ == '__main__':
    unittest.main()
