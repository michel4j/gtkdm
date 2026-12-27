---
status: proposed
---

# Standard GTK4 `.ui` XML Canonical Format with Automated 3→4 Migration

Displays remain standard GTK 4 `Gtk.Builder` `.ui` XML files, preserving runtime `DisplayWindow` rewriting and `{macro}` property interpolation (ADR-0001). The editor may optionally import/export Blueprint (`.blp`) via `blueprint-compiler`, and `gtkdm-migrate` will be extended to convert existing GTK 3 `.ui` Displays to GTK 4 in place.

## Considered Options

- **Custom YAML/JSON Display DSL**: Cleaner macro syntax, but abandons `Gtk.Builder` compatibility and requires maintaining a custom widget-tree instantiator.
- **Blueprint (`.blp`) as sole format**: Requires `blueprint-compiler` at runtime or a compile step before operators can launch Displays.

## Consequences

- Operators continue launching single `.ui` files directly with no build step.
- `gtkdm-migrate` wraps `gtk4-builder-tool simplify --3to4` plus GtkDM-specific XML transforms (e.g. `<packing>` → `<layout>`, removed GTK 3 properties, `DisplayMenu`/`MenuButton` updates) so existing beamline Displays migrate without manual rewrites.
- `{macro}` placeholders in typed properties remain handled before `Gtk.Builder` parsing, just as in GTK 3.
