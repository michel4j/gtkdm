# Separate Standalone Strip Chart and Embedded Plot Widget

Interactive time-series trending (`gtkdm-charting`, using `.plt` YAML and legacy EPICS StripTool `.stp` files) is kept separate from the embedded `Plot` widget (`widgets.Plot`, using `.plot` YAML specs for XY and strip plots). The standalone Strip Chart prioritizes interactive analysis—cursor inspection, dynamic configuration, waterfall stacking, and HDF5/CSV/Excel archival—whereas the embedded `Plot` widget prioritizes lightweight, declarative display integration.

## Consequences

- Both currently maintain their own Matplotlib-in-GTK3 setup and spec formats; shared charting components are envisioned in future iterations to reduce duplication while preserving the standalone vs. embedded distinction.
