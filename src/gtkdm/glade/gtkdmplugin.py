"""Glade catalog plugin entrypoint for GtkDM custom widgets."""

import os
import sys
from pathlib import Path


def _configure_sys_path() -> None:
    """Ensure the plugin's package root and active virtualenv site-packages are importable."""
    candidates: list[str] = [str(Path(__file__).resolve().parent.parent.parent)]

    venv = os.environ.get('VIRTUAL_ENV')
    if venv:
        py_ver = f'python{sys.version_info.major}.{sys.version_info.minor}'
        for libdir in ('lib64', 'lib'):
            site_dir = Path(venv) / libdir / py_ver / 'site-packages'
            if site_dir.is_dir():
                candidates.append(str(site_dir))

    for path in reversed(candidates):
        if path not in sys.path:
            sys.path.insert(0, path)


_configure_sys_path()

import gtkdm  # noqa: E402
from gtkdm import widgets  # noqa: E402

gtkdm.load_css()


def do_post_create(*args, **kwargs):
    """Glade post-create hook invoked when instantiating custom widgets."""
    print(widgets, *args, **kwargs)
