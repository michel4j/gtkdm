# GtkDM

**GtkDM** is a Python GTK 3 Display Manager for [EPICS](https://epics-controls.org/) operator interfaces, providing live Process Variable (PV) monitoring, operator controls, multi-state symbols, embedded plots, and a standalone time-series Strip Chart application.

## Features

- **Glade-authored Displays**: Build operator screens as standard GTK 3 `.ui` XML files using custom GtkDM widgets exposed through a Glade catalog.
- **Macro parameterization**: Reuse a single Display or Plot definition across multiple devices via `{key}` placeholders substituted at load time.
- **Display composition & isolation**: Support for Embedded Displays inside a `DisplayFrame`, Related Displays with macro-keyed window deduplication, and Detached Displays running in isolated subprocesses.
- **Alarm-aware Monitors & Controls**: Live PV widgets with alarm severity (`Normal`, `Minor`, `Major`, `Invalid`) and connection-state feedback.
- **Charting & Plotting**:
  - **Embedded `Plot` widget**: Declarative `.plot` YAML specifications for live XY and strip-mode plots inside a Display.
  - **Standalone Strip Chart (`gtkdm-charting`)**: Live time-series trending with cursor inspection, waterfall stacking, HDF5/CSV/Excel archival, and compatibility with both `.plt` YAML and legacy EPICS StripTool `.stp` files.
- **Multi-state Symbols**: Package ordered image frames into `.sym` archives driven by discrete PV values.

## Requirements

- Python 3.9+
- GTK 3 (`gtk+3`) and PyGObject system libraries
- EPICS Channel Access libraries (used by `gepics`)
- [Glade](https://glade.gnome.org/) (optional, required only for `gtkdm-editor`)

## Installation

Using [`uv`](https://docs.astral.sh/uv/):

```bash
uv sync
```

Or install with `pip`:

```bash
pip install .
```

## Usage

### Launch a Display

```bash
gtkdm <display.ui> [-m key1=val1,key2=val2] [-v | --verbose] [--debug]
```

Example using the bundled simulated beamline display:

```bash
gtkdm examples/sim-beamline.ui -m "P=SIM1"
```

### Launch the Strip Chart

```bash
gtkdm-charting [chart.plt | chart.stp] [-v | --verbose]
```

`gtkdm-charting` opens a standalone Strip Chart window. It can be launched empty or preloaded with a `.plt` YAML specification or a legacy EPICS StripTool `.stp` file (for example, `examples/strip.stp`).

### Edit Displays in Glade

```bash
gtkdm-editor [display.ui]
```

Launches Glade with `GLADE_CATALOG_SEARCH_PATH`, `GLADE_MODULE_SEARCH_PATH`, and `PYTHONPATH` configured so the GtkDM widget catalog loads from the active Python environment without connecting to live EPICS PVs.

### Build a Symbol Archive

```bash
gtkdm-mksym -n <name> <frame0.svg> <frame1.svg> [...]
```

Packages an ordered sequence of image files into `<name>.sym` for use with the `Symbol` widget.

### Migrate Legacy `.ui` Files

```bash
gtkdm-migrate <display1.ui> [display2.ui ...] [-v | --verbose]
```

Updates deprecated widget class and property names in place, saving the original file with a `.bk` suffix.

## Configuration

### Display Search Path

Set `GTKDM_DISPLAY_PATH` to a colon-separated list of directories searched when resolving Display files, Embedded Displays, Symbols, Diagrams, and Plot specifications:

```bash
export GTKDM_DISPLAY_PATH="/path/to/displays:/path/to/shared-assets"
```

See [deploy/gtkdm.sh](deploy/gtkdm.sh) for a template snippet.

### Macros

Any `<property>` text in a `.ui` file can reference macros using Python format syntax (e.g., `{P}:TEMP`). Supply values on the command line with `-m "P=SIM1,R=DEV01"` or via Related/Embedded Display widget properties.

## Widgets

GtkDM registers three widget groups in Glade (`src/gtkdm/glade/catalog.xml`):

| Group | Widgets |
| --- | --- |
| **Display / Layout** | `Layout`, `DisplayFrame`, `TextLabel`, `DateLabel`, `Diagram`, `HideSwitch` |
| **Monitor** | `TextMonitor`, `ArrayMonitor`, `TextPanel`, `MessageLog`, `LineMonitor`, `Byte`, `Indicator`, `Gauge`, `Symbol`, `Vessel`, `Shape`, `Plot` |
| **Control** | `TextControl`, `TextEntryMonitor`, `ScaleControl`, `TweakControl`, `CheckControl`, `CommandButton`, `OnOffButton`, `OnOffSwitch`, `MessageButton`, `ShellButton`, `ChoiceButton`, `ChoiceMenu`, `DisplayButton`, `MenuButton`, `DisplayMenu`, `DisplayMenuItem`, `ShellMenuItem` |

## Development

Run the full test suite:

```bash
uv run python -m unittest
```

Run a specific test module:

```bash
uv run python -m unittest tests/unit/test_binding.py
```

Tests are organized into:
- `tests/unit/`: Pure-Python headless unit tests (no display server required).
- `tests/gtk/`: GTK 3 widget and integration tests using an in-memory fake Channel backend.

For domain terminology and architectural decisions, see [GLOSSARY.md](GLOSSARY.md) and [docs/adr/](docs/adr/).

## License

MIT License — Copyright (c) 2019-2020 Canadian Light Source. See [LICENSE](LICENSE).
