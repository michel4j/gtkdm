# GtkDM

GtkDM is a GTK-based Display Manager for EPICS operator interfaces, providing live control-system monitoring, operator controls, and time-series charting.

## Language

### Control System

**Channel**:
A named data source or destination in a control system.

**Process Variable (PV)**:
An EPICS-specific specialization of a Channel carrying a live value, alarm severity, connection state, and control metadata.

**Alarm**:
A severity state (`Normal`, `Minor`, `Major`, `Invalid`) reported by a PV to indicate off-normal conditions.

**Macro**:
A key-value parameter substituted into a Display or Plot definition at load time so a single definition can be reused across multiple devices.

### Displays & Navigation

**Display**:
An operator interface definition describing a screen composed of Layouts, Monitors, and Controls.
_Avoid_: Screen, window (for the definition itself)

**Related Display**:
A secondary Display opened from a parent Display, either in-process or as a Detached Display.

**Detached Display**:
A Related Display running in its own independent process for isolation from its parent Display.

**Embedded Display**:
A Display rendered inside a Display Frame within a parent Display.

**Display Frame**:
A container region inside a Display that hosts an Embedded Display.

### Widget Roles & Assets

**Layout**:
A non-PV structural or static widget (containers, frames, static labels, diagrams, visibility toggles) that organizes a Display.
_Avoid_: Display widget

**Monitor**:
A read-only widget that visualizes the live value, alarm state, or connection status of one or more PVs.

**Control**:
An interactive widget that writes operator commands or setpoints to a PV, opens a Related Display, or launches an external shell command.

**Symbol**:
A multi-state graphical asset packaged as an ordered sequence of frames, where a PV value selects the active frame.
_Avoid_: Icon, sprite

**Diagram**:
A static graphical image placed on a Display for visual context.
_Avoid_: Symbol

**Color Sequence**:
A compact ordered palette mapping discrete integer PV states to display colors.

### Charting & Plotting

**Strip Chart**:
A standalone time-series charting application for live PV trending, cursor inspection, and data archival.
_Avoid_: Display (in charting contexts), embedded plot

**Plot**:
An embedded Display widget that renders live XY or strip-mode data series from a plot specification.
_Avoid_: Strip Chart
