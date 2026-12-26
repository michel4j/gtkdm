# Glade `.ui` XML and Runtime Rewriting

Displays are authored in Glade as standard GTK3 `.ui` XML files using custom GObject widgets exposed via `catalog.xml`. At runtime, `DisplayManager` parses the `.ui` XML, rewrites the top-level `GtkWindow` to `DisplayWindow` (or extracts its child for `DisplayFrame`), interpolates `{macro}` placeholders in `<property>` elements, and loads the result through `Gtk.Builder`; a module-level `EDITOR` flag prevents live EPICS connections while editing in Glade.

## Consequences

- Reusing Glade avoided building and maintaining a bespoke visual display designer early on, at the cost of XML-rewriting rules and `{macro}` formatting constraints.
- Glade is no longer maintained and is treated as a transient authoring tool; future versions will require an in-repository or external replacement editor while keeping display compatibility.
