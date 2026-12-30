---
status: accepted
---

# GTK4 Runtime with Libadwaita Scoped to Application Chrome

GtkDM will port its runtime from GTK 3 to GTK 4 (PyGObject, `Adw.Application`, `Gtk.DrawingArea` with Cairo for `BlankWidget`, `Gtk.EventController`, `Gtk.ColumnView`, and Matplotlib `GTK4Agg`), evolving ADR-0002 while keeping the pure-Python `Channel` seam and `PVBinding` layer unchanged. Libadwaita (`Adw`) is adopted for top-level application window chrome (`DisplayWindow`, Display Designer `MainWindow`, and Strip Chart `ChartWindow` — `Adw.ApplicationWindow`, `Adw.ToolbarView`, `Adw.HeaderBar`, `Adw.WindowTitle`, `Adw.AboutDialog`, and `ThemeSwitcher`) and as the unstyled single-child layout base (`Adw.Bin`, GTK 4's replacement for `Gtk.Bin`) for single-child operator widgets where direct GTK inheritance is unsuitable, while all operator Display widgets remain unstyled by Libadwaita chrome inside a `.gtkdm`-scoped content container. Runtime assets (`style.css`, `dark.mplstyle`, `chart-config.ui`, `theme-switcher.ui`, `theme-switcher.css`) live in `src/gtkdm/resources/`.

## Considered Options

- **Stay on GTK 3**: Maintenance-only toolkit with unmaintained Glade designer and declining distro/Wayland support.
- **Full Libadwaita everywhere**: Modern defaults, but Libadwaita's opinionated styling and spacing conflict with dense EPICS operator Displays and custom alarm CSS.
- **Non-GTK toolkit (Qt/PyDM, web)**: Full rewrite of all 35 custom widgets, `.ui` Displays, and existing beamline screens.

## Consequences

- `binding.py`, `channels.py`, and Tier 1 unit tests require no GTK4 changes.
- Operator Display CSS stays predictable and independent of GNOME HIG chrome.
- Minimum runtime shifts to Python 3.11+, GTK 4, and Libadwaita (for editor/charting); legacy GTK 3 `.ui` Displays require migration via `gtkdm-migrate`.
