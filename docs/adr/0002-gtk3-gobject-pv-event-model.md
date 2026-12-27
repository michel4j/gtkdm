# GTK3 and GObject Signal-Driven PV Event Model

GtkDM integrates EPICS into the GTK3/GLib main loop through GObject signals (`changed`, `alarm`, `active`) emitted by PV wrappers, while high-frequency `PlotData` / `StripData` samplers run in background daemon threads and marshal UI redraws back onto the main loop via `GLib.idle_add`. Currently `gepics` provides the EPICS-to-GObject PV layer, avoiding manual thread-safe callback bridging on every widget.

## Consequences

- The GTK3/GObject signal architecture is foundational and costly to change, whereas the dependency on `gepics` itself is reversible and could be replaced by a thin in-repository GObject PV layer over Channel Access if needed.

## Addendum: Channel Seam and Glade-Safe No-Op Default

- Widgets and PV Binding interact with EPICS through a pure-Python `Channel` seam (`gtkdm.channels`) rather than importing `gepics` or `epics` directly.
- `GepicsChannelAdapter` bridges `gepics.PV`'s GObject signals into the `Channel` interface at runtime, normalizing metadata (`ChannelMetadata`), `Alarm` severity, and `ChannelAccessGetFailure` / write errors behind the seam.
- Bare package import defaults the process-level Channel provider to `NoOpChannel` (Glade-editor safe without `EDITOR` globals); `scripts.main()` explicitly activates the `gepics` adapter at CLI startup, and tests swap in `FakeChannelFactory` via context manager or per-widget override.

## Addendum: Pure-Python Time-Series Sampler and Cached Channel Values

- High-frequency Strip Chart and Plot buffering/sampling live in pure-Python `gtkdm.timeseries` (zero `gi`/`GLib`/`gepics` imports), using `threading.RLock`-guarded `.copy()` snapshots, `time.monotonic()` deadlines, `threading.Event.wait` teardown, and an injectable UI dispatcher (`GLib.idle_add` at GTK call sites, synchronous in tests) rather than subclassing `GObject.GObject`.
- `GepicsChannelAdapter` caches the latest PV value on the main loop (`_on_pv_active`/`_refresh_metadata` and `_on_pv_changed`) so background sampler threads read `Channel.value` and `Channel.metadata.count` without libca calls or `gepics.threads_init()`.
- `scripts.charting_main()` activates `GepicsChannelAdapter` at CLI startup alongside `scripts.main()`.
