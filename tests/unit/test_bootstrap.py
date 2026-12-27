"""Unit tests for lazy package bootstrap and explicit entrypoint wiring."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest
from unittest import mock

import gtkdm


def _run_python(
    test_case: unittest.TestCase,
    code: str,
    *,
    env: dict[str, str] | None = None,
    label: str,
) -> None:
    """Execute ``code`` in a fresh Python subprocess and assert a zero exit code."""
    result = subprocess.run(
        [sys.executable, '-c', code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    test_case.assertEqual(
        result.returncode,
        0,
        f'{label} failed:\nSTDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}',
    )


class TestHeadlessBootstrap(unittest.TestCase):
    """Verify pure-Python imports and idempotent ``gtkdm.load_css()``."""

    def test_headless_subprocess_imports_without_gtk_or_side_effects(self) -> None:
        """Importing gtkdm, channels, and scripts with no DISPLAY does not load GTK."""
        code = (
            'import signal, sys, threading\n'
            'orig_usr1 = signal.getsignal(signal.SIGUSR1)\n'
            'before_threads = {t.name for t in threading.enumerate()}\n'
            'import gtkdm\n'
            'import gtkdm.channels\n'
            'import gtkdm.binding\n'
            'import gtkdm.scripts\n'
            'assert "gi" not in sys.modules, "gi was imported"\n'
            'assert "gepics" not in sys.modules, "gepics was imported"\n'
            'assert signal.getsignal(signal.SIGUSR1) == orig_usr1, "SIGUSR1 modified"\n'
            'after_threads = {t.name for t in threading.enumerate()}\n'
            'assert after_threads == before_threads, f"threads spawned: {after_threads - before_threads}"\n'
            'assert str(gtkdm.PLUGIN_DIR).endswith("glade")\n'
            'assert gtkdm.NAME == "gtkdm"\n'
            'assert gtkdm.load_css() is False\n'
        )
        env = os.environ.copy()
        env['DISPLAY'] = ''
        env['WAYLAND_DISPLAY'] = ''
        _run_python(self, code, env=env, label='Headless import')

    def test_load_css_is_idempotent_when_display_available(self) -> None:
        """load_css() registers the stylesheet once and returns True on repeat calls."""
        fake_provider = mock.Mock()
        fake_display = object()
        fake_gtk = mock.Mock()
        fake_gtk.CssProvider.return_value = fake_provider
        fake_gtk.STYLE_PROVIDER_PRIORITY_APPLICATION = 600
        fake_gdk = mock.Mock()
        fake_gdk.Display.get_default.return_value = fake_display

        with (
            mock.patch.object(gtkdm, '_css_loaded', False),
            mock.patch.object(gtkdm, '_import_gtk_gdk', return_value=(fake_gtk, fake_gdk)),
        ):
            self.assertTrue(gtkdm.load_css())
            self.assertTrue(gtkdm.load_css())

        fake_provider.load_from_path.assert_called_once_with(
            os.path.join(gtkdm.PLUGIN_DIR, 'style.css')
        )
        fake_gtk.StyleContext.add_provider_for_display.assert_called_once_with(
            fake_display,
            fake_provider,
            fake_gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )


class TestDisplayManagerLifecycle(unittest.TestCase):
    """Verify DisplayManager has no import-time side effects and start() is idempotent."""

    def test_widgets_import_is_side_effect_free_and_start_is_idempotent(self) -> None:
        """Importing widgets neither registers SIGUSR1 nor starts threads; start() does once."""
        code = (
            'import signal, threading\n'
            'orig_usr1 = signal.getsignal(signal.SIGUSR1)\n'
            'before_threads = {t.ident for t in threading.enumerate()}\n'
            'from gtkdm import widgets\n'
            'assert not hasattr(widgets.Manager, "clipboard"), "Manager.clipboard should be removed"\n'
            'assert signal.getsignal(signal.SIGUSR1) == orig_usr1, "SIGUSR1 registered on import"\n'
            'after_import_threads = {t.ident for t in threading.enumerate()}\n'
            'assert after_import_threads == before_threads, "thread spawned on import"\n'
            'widgets.Manager.start()\n'
            'assert signal.getsignal(signal.SIGUSR1) == widgets.Manager.present_handler\n'
            'after_start_threads = {t.ident for t in threading.enumerate()}\n'
            'new_threads = after_start_threads - before_threads\n'
            'assert len(new_threads) == 1, f"expected 1 thread, got {len(new_threads)}"\n'
            'widgets.Manager.start()  # idempotent\n'
            'after_second_start = {t.ident for t in threading.enumerate()}\n'
            'assert after_second_start == after_start_threads, "start() spawned duplicate thread"\n'
            'widgets.Manager.stopped = True\n'
        )
        _run_python(self, code, label='DisplayManager lifecycle check')


class TestEntrypointBootstrap(unittest.TestCase):
    """Verify explicit bootstrap sequencing in CLI entrypoints and Glade plugin."""

    def test_scripts_main_boots_css_provider_and_manager_before_show_display(self) -> None:
        """scripts.main() boots Gtk.Application, load_css, GepicsChannelAdapter, and Manager."""
        import gtkdm.channels as channels
        import gtkdm.scripts as scripts

        order: list[str] = []
        fake_widgets = mock.Mock()
        fake_widgets.Manager.set_application.side_effect = lambda _a: order.append('set_application')
        fake_widgets.Manager.start.side_effect = lambda: order.append('manager.start')
        fake_widgets.Manager.show_display.side_effect = lambda *a, **kw: order.append('show_display')
        fake_utils = mock.Mock()
        fake_app = mock.Mock()
        activate_callbacks: list[object] = []
        fake_app.connect.side_effect = lambda sig, fn: activate_callbacks.append(fn) if sig == 'activate' else None
        fake_app.run.side_effect = lambda _argv: [fn(fake_app) for fn in activate_callbacks]
        fake_gtk = mock.Mock()
        fake_gtk.Application.return_value = fake_app
        fake_gio = mock.Mock()
        fake_gio.ApplicationFlags.NON_UNIQUE = 1
        fake_gi = mock.Mock()

        def _fake_load_css() -> bool:
            order.append('load_css')
            return True

        def _fake_set_factory(factory: object) -> None:
            order.append(f'set_factory:{getattr(factory, "__name__", factory)}')

        fake_repo = mock.Mock(Gtk=fake_gtk, Gio=fake_gio)
        with (
            mock.patch.object(sys, 'argv', ['gtkdm', 'demo.ui']),
            mock.patch.object(gtkdm, 'load_css', side_effect=_fake_load_css),
            mock.patch.object(gtkdm, 'widgets', fake_widgets, create=True),
            mock.patch.object(gtkdm, 'utils', fake_utils, create=True),
            mock.patch.object(channels, 'set_channel_factory', side_effect=_fake_set_factory),
            mock.patch.dict(
                sys.modules,
                {
                    'gi': fake_gi,
                    'gi.repository': fake_repo,
                    'gtkdm.widgets': fake_widgets,
                    'gtkdm.utils': fake_utils,
                },
            ),
        ):
            scripts.main()

        self.assertEqual(
            order,
            [
                'load_css',
                'set_factory:GepicsChannelAdapter',
                'set_application',
                'manager.start',
                'show_display',
            ],
        )
        fake_gtk.Application.assert_called_once_with(
            application_id='ca.lightsource.gtkdm',
            flags=fake_gio.ApplicationFlags.NON_UNIQUE,
        )
        fake_app.run.assert_called_once_with(None)

    def test_scripts_charting_main_loads_css_before_load_chart(self) -> None:
        """scripts.charting_main() boots Adw.Application, loads CSS, and calls load_chart."""
        import gtkdm.scripts as scripts

        order: list[str] = []
        fake_charting = mock.Mock()
        fake_charting.Manager.set_application.side_effect = lambda _a: order.append('set_application')
        fake_charting.Manager.load_chart.side_effect = lambda *a, **kw: order.append('load_chart')
        fake_utils = mock.Mock()
        fake_app = mock.Mock()
        activate_callbacks: list[object] = []
        fake_app.connect.side_effect = lambda sig, fn: activate_callbacks.append(fn) if sig == 'activate' else None
        fake_app.run.side_effect = lambda _argv: [fn(fake_app) for fn in activate_callbacks]
        fake_adw = mock.Mock()
        fake_adw.Application.return_value = fake_app
        fake_gio = mock.Mock()
        fake_gio.ApplicationFlags.NON_UNIQUE = 1
        fake_gi = mock.Mock()
        fake_repo = mock.Mock(Adw=fake_adw, Gio=fake_gio)

        with (
            mock.patch.object(sys, 'argv', ['gtkdm-charting', 'trend.yml']),
            mock.patch.object(gtkdm, 'load_css', side_effect=lambda: (order.append('load_css'), True)[1]),
            mock.patch.object(gtkdm, 'charting', fake_charting, create=True),
            mock.patch.object(gtkdm, 'utils', fake_utils, create=True),
            mock.patch.dict(
                sys.modules,
                {
                    'gi': fake_gi,
                    'gi.repository': fake_repo,
                    'gtkdm.charting': fake_charting,
                    'gtkdm.utils': fake_utils,
                },
            ),
        ):
            scripts.charting_main()

        self.assertEqual(order, ['load_css', 'set_application', 'load_chart'])
        fake_adw.Application.assert_called_once_with(
            application_id='ca.lightsource.gtkdm.charting',
            flags=fake_gio.ApplicationFlags.NON_UNIQUE,
        )
        fake_app.run.assert_called_once_with(None)

    def test_glade_plugin_loads_css_without_live_provider_or_manager_start(self) -> None:
        """Glade plugin calls load_css(), keeps NoOpChannel default, and skips Manager.start()."""
        code = (
            'import signal, threading\n'
            'from unittest import mock\n'
            'import gtkdm\n'
            'from gtkdm import channels\n'
            'orig_usr1 = signal.getsignal(signal.SIGUSR1)\n'
            'before_threads = {t.ident for t in threading.enumerate()}\n'
            'called = []\n'
            'orig_load_css = gtkdm.load_css\n'
            'def spy_load_css():\n'
            '    called.append(True)\n'
            '    return False\n'
            'with mock.patch.object(gtkdm, "load_css", side_effect=spy_load_css):\n'
            '    import gtkdm.glade.gtkdmplugin as plugin\n'
            'assert called == [True], f"load_css not called: {called}"\n'
            'assert not channels.is_live_channel_factory(), "Glade plugin must stay on NoOpChannel"\n'
            'assert signal.getsignal(signal.SIGUSR1) == orig_usr1, "Glade plugin must not start Manager"\n'
            'assert {t.ident for t in threading.enumerate()} == before_threads\n'
        )
        _run_python(self, code, label='Glade plugin bootstrap check')

    def test_scripts_editor_propagates_pythonpath_and_glade_search_paths(self) -> None:
        """scripts.editor() passes active non-stdlib sys.path entries via PYTHONPATH to glade."""
        import sysconfig
        import gtkdm.scripts as scripts

        stdlib = os.path.realpath(sysconfig.get_path('stdlib') or '')
        fake_venv_site = '/fake/venv/lib/python3.15/site-packages'
        fake_editable_src = '/fake/repo/src'
        fake_sys_path = [
            '',
            os.path.join(stdlib, 'python315.zip'),
            stdlib,
            os.path.join(stdlib, 'lib-dynload'),
            fake_venv_site,
            fake_editable_src,
            fake_venv_site,  # duplicate
        ]
        base_env = {
            'PATH': '/usr/bin',
            'PYTHONPATH': '/existing/override',
        }

        with (
            mock.patch.object(sys, 'argv', ['gtkdm-editor', 'demo.ui']),
            mock.patch.object(sys, 'path', fake_sys_path),
            mock.patch.dict(os.environ, base_env, clear=True),
            mock.patch.object(scripts.subprocess, 'check_call') as mock_call,
        ):
            scripts.editor()

        mock_call.assert_called_once()
        cmd = mock_call.call_args.args[0]
        env = mock_call.call_args.kwargs.get('env')
        self.assertEqual(cmd, ['glade', 'demo.ui'])
        self.assertIsNotNone(env, 'editor() must pass explicit env to subprocess.check_call')
        assert env is not None
        self.assertEqual(env['GLADE_CATALOG_SEARCH_PATH'].split(os.pathsep)[0], gtkdm.PLUGIN_DIR)
        self.assertEqual(env['GLADE_MODULE_SEARCH_PATH'].split(os.pathsep)[0], gtkdm.PLUGIN_DIR)
        py_entries = env['PYTHONPATH'].split(os.pathsep)
        self.assertEqual(
            py_entries,
            ['/existing/override', fake_venv_site, fake_editable_src],
        )


if __name__ == '__main__':
    unittest.main()
