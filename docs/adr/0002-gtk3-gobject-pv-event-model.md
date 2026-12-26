# GTK3 and GObject Signal-Driven PV Event Model

GtkDM integrates EPICS into the GTK3/GLib main loop through GObject signals (`changed`, `alarm`, `active`) emitted by PV wrappers, while high-frequency `PlotData` / `StripData` samplers run in background daemon threads and marshal UI redraws back onto the main loop via `GLib.idle_add`. Currently `gepics` provides the EPICS-to-GObject PV layer, avoiding manual thread-safe callback bridging on every widget.

## Consequences

- The GTK3/GObject signal architecture is foundational and costly to change, whereas the dependency on `gepics` itself is reversible and could be replaced by a thin in-repository GObject PV layer over Channel Access if needed.
