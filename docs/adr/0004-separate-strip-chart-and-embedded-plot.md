# Separate Standalone Strip Chart and Embedded Plot Widget

Interactive time-series trending (`gtkdm-charting`, using `.plt` YAML and legacy EPICS StripTool `.stp` files) is kept separate from the embedded `Plot` widget (`widgets.Plot`, using `.plot` YAML specs for XY and strip plots). The standalone Strip Chart prioritizes interactive analysis—cursor inspection, dynamic configuration, waterfall stacking, and HDF5/CSV/Excel archival—whereas the embedded `Plot` widget prioritizes lightweight, declarative display integration.

## Consequences

- Both standalone Strip Chart (`gtkdm.charting.ChartWindow`) and embedded `Plot` (`gtkdm.widgets.Plot`) remain separate GTK 4 UI shells while sharing a strictly GTK-free Charting Engine (`gtkdm.charts`) for spec parsing/serialization, margin/cursor math, archival export, and headless Matplotlib multi-axis controllers.
