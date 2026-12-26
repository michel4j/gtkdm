"""Glade catalog plugin entrypoint for GtkDM custom widgets."""

import sys
from pathlib import Path

plugin_path = Path(__file__)
PLUGIN_DIR = str(plugin_path.parent.parent.parent)
if PLUGIN_DIR not in sys.path:
    sys.path.append(PLUGIN_DIR)

import gtkdm  # noqa: E402
from gtkdm import widgets  # noqa: E402

gtkdm.load_css()


def do_post_create(*args, **kwargs):
    """Glade post-create hook invoked when instantiating custom widgets."""
    print(widgets, *args, **kwargs)
