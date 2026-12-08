"""tide-drawn titlebar (CSD) — frameless flag, chrome wiring, theming.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/
"""
import sys
import unittest

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tide import settings as settings_module, theming
from tide.playback import MpvBackend, PlaybackRouter
from tide.settings import Settings
from tide.sources.base import NullSource
from tide.ui.titlebar import TitleBar
from tide.ui.window import MainWindow


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


class TitleBarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()
        theming.manager().refresh()
        theming.manager().apply("nord")
        QTest.qWait(30)
        router = PlaybackRouter()
        router.register(MpvBackend())
        cls.w = MainWindow(NullSource(), router)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.w.close()
        QTest.qWait(30)

    def test_enable_installs_titlebar_and_frameless(self) -> None:
        self.w.set_csd_titlebar(True)
        self.assertIsInstance(self.w._titlebar, TitleBar)
        self.assertTrue(self.w.windowFlags() & Qt.FramelessWindowHint)

    def test_disable_restores_native_decoration(self) -> None:
        self.w.set_csd_titlebar(True)
        self.w.set_csd_titlebar(False)
        self.assertIsNone(self.w._titlebar)
        self.assertFalse(self.w.windowFlags() & Qt.FramelessWindowHint)
        self.w.set_csd_titlebar(True)   # leave on for the other tests

    def test_maximize_toggle_round_trips(self) -> None:
        self.w.set_csd_titlebar(True)
        bar = self.w._titlebar
        self.w.show()
        QTest.qWait(30)
        bar.toggle_maximized()
        QTest.qWait(30)
        self.assertTrue(self.w.isMaximized())
        bar.toggle_maximized()
        QTest.qWait(30)
        self.assertFalse(self.w.isMaximized())

    def test_glyphs_follow_theme_aesthetic(self) -> None:
        self.w.set_csd_titlebar(True)
        bar = self.w._titlebar
        theming.manager().apply("storm")        # brutalist, case=upper
        QTest.qWait(30)
        self.assertEqual(bar.close_btn.text(), "[✕]")
        self.assertEqual(bar.title.text(), "TIDE")
        theming.manager().apply("nord")         # modern
        QTest.qWait(30)
        # Modern themes PAINT the window glyphs now (font glyphs never
        # shared an optical center — see titlebar._WinButton), so the
        # buttons carry no text and text mode is off.
        self.assertEqual(bar.close_btn.text(), "")
        self.assertFalse(bar.close_btn._text_mode)

    def test_titlebar_qss_defaults_are_injected(self) -> None:
        theme = theming.manager().current()
        qss = theming._substitute(theme.qss, theme)
        self.assertIn("#TitleBar", qss)
        self.assertNotIn("@bg_alt", qss.split("/*")[0])


class CsdSettingTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._real_save = settings_module.save
        settings_module.save = lambda s: None

    def tearDown(self) -> None:
        settings_module.save = self._real_save

    def test_toggle_round_trips_through_save(self) -> None:
        from tide.ui.settings import SettingsDialog
        s = Settings()
        s.csd_titlebar = True
        dlg = SettingsDialog(s)
        try:
            self.assertTrue(dlg.csd_toggle.isChecked())
            dlg.csd_toggle.setChecked(False)
            dlg._on_save()
            self.assertFalse(dlg._settings.csd_titlebar)
        finally:
            dlg.deleteLater()

    def test_default_is_on(self) -> None:
        self.assertTrue(Settings().csd_titlebar)


if __name__ == "__main__":
    unittest.main()


class AdaptiveCanvasTest(unittest.TestCase):
    """The shell wrapper must never repaint opaque over CentralBg.

    Regression: wrapping the content in a bare QWidget let the themes'
    universal background rule fill it solid — adaptive looked 'black'.
    """

    def test_adaptive_gradient_actually_changes_pixels(self) -> None:
        _app()
        theming.manager().refresh()
        theming.manager().apply("undertow")
        QTest.qWait(30)
        router = PlaybackRouter()
        router.register(MpvBackend())
        w = MainWindow(NullSource(), router)
        w.set_csd_titlebar(True)
        w.resize(500, 360)
        w.show()
        QTest.qWait(100)
        try:
            w.central_bg.set_enabled(False)
            QTest.qWait(120)
            off = w.grab().toImage()
            w.central_bg.set_enabled(True)
            w.central_bg.set_style("field")
            theming.manager().override_tokens(
                {"accent": "#ff4d6a", "ambient_bg": "#521a3a"}
            )
            QTest.qWait(250)
            on = w.grab().toImage()
            total = count = 0
            for y in (10, 60, 140, 220, 300):   # 10 = titlebar row
                for x in range(10, 490, 24):
                    a, b = off.pixelColor(x, y), on.pixelColor(x, y)
                    total += (abs(a.red() - b.red())
                              + abs(a.green() - b.green())
                              + abs(a.blue() - b.blue()))
                    count += 1
            self.assertGreater(
                total / count, 4.0,
                "adaptive on/off renders are near-identical — something "
                "opaque is covering the CentralBg gradient again",
            )
        finally:
            theming.manager().clear_accent_override()
            w.close()
            QTest.qWait(30)


class MacControlsTest(unittest.TestCase):
    """4.0.0 had the linux and windows row at the top right on a mac."""

    def setUp(self) -> None:
        from unittest import mock
        from PySide6.QtWidgets import QVBoxLayout, QWidget
        from tide.ui import titlebar
        _app()
        patch = mock.patch.object(titlebar, "mac_controls", lambda: True)
        patch.start()
        self.addCleanup(patch.stop)
        self.win = QWidget()
        lay = QVBoxLayout(self.win)
        lay.setContentsMargins(0, 0, 0, 0)
        self.bar = TitleBar(self.win)
        lay.addWidget(self.bar)
        lay.addStretch(1)
        self.win.resize(700, 300)
        self.win.show()
        QTest.qWait(30)
        self.addCleanup(self.win.deleteLater)

    def test_three_lights_at_the_left_close_first(self) -> None:
        bar = self.bar
        xs = [b.mapTo(bar, b.rect().center()).x() for b in (bar.close_btn, bar.min_btn, bar.max_btn)]
        self.assertEqual(xs, sorted(xs))
        self.assertLess(xs[2], 80)
        self.assertEqual(xs[1] - xs[0], xs[2] - xs[1])
        for b in (bar.close_btn, bar.min_btn, bar.max_btn):
            self.assertEqual(b.width(), b.height())          # round, not the wide row buttons
            self.assertLessEqual(b.width(), 16)

    def test_the_title_is_in_the_middle(self) -> None:
        mid = self.bar.title.mapTo(self.bar, self.bar.title.rect().center()).x()
        self.assertAlmostEqual(mid, self.bar.width() / 2, delta=3)

    def test_no_brackets_whatever_the_theme(self) -> None:
        theming.manager().apply("storm")        # brutalist
        QTest.qWait(30)
        self.addCleanup(theming.manager().apply, "nord")
        self.assertEqual(self.bar.close_btn.text(), "")
        self.bar.grab()                          # and it paints

    def test_they_do_what_they_say(self) -> None:
        QTest.mouseClick(self.bar.max_btn, Qt.LeftButton)
        QTest.qWait(30)
        self.assertTrue(self.win.isMaximized())
        QTest.mouseClick(self.bar.close_btn, Qt.LeftButton)
        QTest.qWait(30)
        self.assertFalse(self.win.isVisible())

    def test_elsewhere_the_row_stays_at_the_right(self) -> None:
        from unittest import mock
        from PySide6.QtWidgets import QWidget
        from tide.ui import titlebar
        with mock.patch.object(titlebar, "mac_controls", lambda: False):
            win = QWidget()
            bar = TitleBar(win)
            bar.resize(700, bar.HEIGHT_PX)
            win.resize(700, 300)
            win.show()
            QTest.qWait(30)
            self.addCleanup(win.deleteLater)
            self.assertGreater(bar.close_btn.mapTo(bar, bar.close_btn.rect().center()).x(), 600)
            self.assertGreater(bar.close_btn.x(), bar.min_btn.x())


class MacMenuTest(unittest.TestCase):
    """the menu bar said "tide" and nothing else."""

    def setUp(self) -> None:
        from unittest import mock
        from tide.ui import mac_menu
        _app()
        patch = mock.patch.object(mac_menu, "wanted", lambda: True)
        patch.start()
        self.addCleanup(patch.stop)
        self.ran: list[str] = []
        ran = self.ran

        class Window:
            def open_settings(self): ran.append("settings")
            def request_quit(self): ran.append("quit")
            def showMinimized(self): ran.append("minimize")
            def showNormal(self): ran.append("normal")
            def showMaximized(self): ran.append("zoom")
            def isMaximized(self): return False
            def _on_next_clicked(self): ran.append("next")
            def _switch_view(self, name): ran.append("view " + name)
        self.window = Window()
        self.bar = mac_menu.install(self.window)
        self.addCleanup(self.bar.deleteLater)

    def menus(self) -> dict:
        return {m.title().lower(): m for m in (a.menu() for a in self.bar.actions()) if m is not None}

    def items(self, menu) -> dict:
        return {a.text().lower(): a for a in menu.actions() if not a.isSeparator()}

    def test_the_menus_a_mac_program_has(self) -> None:
        self.assertEqual(list(self.menus()), ["tide", "playback", "view", "window", "help"])

    def test_every_item_is_one_of_tides_own_actions(self) -> None:
        from tide.ui import mac_menu
        from tide.ui.window import ACTIONS
        ids = {a.id for a in ACTIONS}
        for i in mac_menu.PLAYBACK + mac_menu.VIEW:
            self.assertTrue(i is None or i in ids, i)
        m = self.menus()
        self.items(m["playback"])["next track"].trigger()
        self.items(m["view"])["go to lyrics"].trigger()
        self.items(m["window"])["zoom"].trigger()
        self.assertEqual(self.ran, ["next", "view lyrics", "zoom"])

    def test_settings_and_quit_are_where_macos_puts_them(self) -> None:
        from PySide6.QtGui import QAction, QKeySequence
        app = self.items(self.menus()["tide"])
        self.assertEqual(app["settings…"].menuRole(), QAction.PreferencesRole)
        self.assertEqual(app["quit tide"].menuRole(), QAction.QuitRole)
        self.assertEqual(app["quit tide"].shortcut(), QKeySequence(QKeySequence.Quit))
        app["quit tide"].trigger()
        app["settings…"].trigger()
        self.assertEqual(self.ran, ["quit", "settings"])

    def test_no_item_takes_a_key_from_the_windows_shortcuts(self) -> None:
        """the same key on a menu item and a shortcut is two answers for
        one press, and qt gives it to neither."""
        for name, menu in self.menus().items():
            for text, act in self.items(menu).items():
                if text != "quit tide":
                    self.assertTrue(act.shortcut().isEmpty(), text)

    def test_nowhere_else(self) -> None:
        from unittest import mock
        from tide.ui import mac_menu
        with mock.patch.object(mac_menu, "wanted", lambda: False):
            self.assertIsNone(mac_menu.install(self.window))
