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
        """Bundled style.css loads in GTK 4 with zero CSS parsing errors."""
        from pathlib import Path
        from gi.repository import Gtk

        errors: list[str] = []
        provider = Gtk.CssProvider()
        provider.connect(
            'parsing-error',
            lambda _p, _sec, err: errors.append(str(err)),
        )
        provider.load_from_path(str(Path(gtkdm.PLUGIN_DIR) / 'style.css'))
        self.assertEqual(errors, [], f'GTK 4 CSS parsing errors: {errors}')
        self.assertTrue(gtkdm.load_css())


if __name__ == '__main__':
    unittest.main()
