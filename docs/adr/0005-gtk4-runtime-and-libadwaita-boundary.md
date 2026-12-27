---
status: accepted
---

# GTK4 Runtime with Libadwaita Scoped to Editor and Charting

GtkDM will port its runtime from GTK 3 to GTK 4 (PyGObject, `Gtk.Application`, `Gtk.DrawingArea` with Cairo for `BlankWidget`, `Gtk.EventController`, `Gtk.ColumnView`, and Matplotlib `GTK4Agg`), evolving ADR-0002 while keeping the pure-Python `Channel` seam and `PVBinding` layer unchanged. Libadwaita (`Adw`) is adopted for the Display Designer and Strip Chart application chrome, while operator Display widgets remain plain GTK 4. Runtime assets (`style.css`, `dark.mplstyle`, `chart-config.ui`) move from `src/gtkdm/glade/` to `src/gtkdm/resources/`.

## Considered Options

- **Stay on GTK 3**: Maintenance-only toolkit with unmaintained Glade designer and declining distro/Wayland support.
- **Full Libadwaita everywhere**: Modern defaults, but Libadwaita's opinionated styling and spacing conflict with dense EPICS operator Displays and custom alarm CSS.
- **Non-GTK toolkit (Qt/PyDM, web)**: Full rewrite of all 35 custom widgets, `.ui` Displays, and existing beamline screens.

## Consequences

- `binding.py`, `channels.py`, and Tier 1 unit tests require no GTK4 changes.
- Operator Display CSS stays predictable and independent of GNOME HIG chrome.
- Minimum runtime shifts to Python 3.11+, GTK 4, and Libadwaita (for editor/charting); legacy GTK 3 `.ui` Displays require migration via `gtkdm-migrate`.
