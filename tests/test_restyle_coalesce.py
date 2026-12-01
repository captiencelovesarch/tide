"""Full-app restyle deferral regressions.

QApplication.setStyleSheet repolishes every live widget, and the widget style
runs its own code (QObject::connect included) during that repolish. Calling it
synchronously inside a signal emission deadlocked on PySide6 + py3.14 + Breeze
the moment an adaptive palette landed — the "tide froze then aborted for no
reason" crash. ThemeManager therefore must never push QSS inline: every restyle
is coalesced onto the next event-loop turn via _queue_restyle.

Since the 2026-11 perf pass the colours a cover moves (accent, sel_bg,
sel_fg) are palette roles in the app sheet, so a change to one of them
costs no app-wide restyle at all: the roles go on the app palette and only
the widgets those rules reach are re-polished. Everything else still goes
through the one deferred setStyleSheet.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/
"""
import sys
import unittest
from unittest import mock

from PySide6.QtGui import QPalette
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from tide import theming


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


class RestyleCoalesceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = _app()
        # Flush anything an earlier FILE left queued (a late palette
        # worker can land right as its drain closes) so it hits the real
        # setStyleSheet now instead of inflating this test's spy count.
        QTest.qWait(20)
        # Fresh manager per test so scheduled flushes can't leak across tests.
        self.mgr = theming.ThemeManager()
        self.mgr.refresh()
        self.spy = mock.patch.object(self.app, "setStyleSheet").start()
        self.addCleanup(mock.patch.stopall)

    def tearDown(self) -> None:
        # Drain any pending flush so it fires against this test's spy, not
        # the next test's.
        QTest.qWait(20)

    def _pump(self) -> None:
        # singleShot(0) rides the timer queue — the loop has to run timers,
        # not just deliver posted events.
        QTest.qWait(20)

    def test_apply_never_sets_stylesheet_synchronously(self) -> None:
        self.mgr.apply("brutalist-mono")
        self.assertEqual(self.spy.call_count, 0,
                         "apply() pushed QSS inside the calling turn")
        self._pump()
        self.assertEqual(self.spy.call_count, 1)

    def test_override_burst_coalesces_to_one_repolish(self) -> None:
        # a token the sheet carries as text: the old path, one restyle
        self.mgr.apply("brutalist-mono")
        self._pump()
        self.spy.reset_mock()
        for fg in ("#111111", "#222222", "#333333"):
            self.mgr.override_tokens({"fg": fg})
        self.assertEqual(self.spy.call_count, 0,
                         "override_tokens pushed QSS inside the calling turn")
        self._pump()
        self.assertEqual(self.spy.call_count, 1,
                         "a burst of overrides must cost one repolish")
        # The one push carries the LAST value of the burst.
        (qss,), _ = self.spy.call_args
        self.assertIn("#333333", qss)
        self.assertNotIn("#111111", qss)

    def test_accent_burst_costs_no_app_restyle(self) -> None:
        # the per-track case: a cover's colours never touch the sheet
        self.mgr.apply("brutalist-mono")
        self._pump()
        self.spy.reset_mock()
        for accent in ("#111111", "#222222", "#333333"):
            self.mgr.override_tokens({"accent": accent})
        self.assertNotEqual(self._accent(), "#333333",
                            "the palette moved inside the calling turn")
        self._pump()
        self.assertEqual(self.spy.call_count, 0,
                         "an accent change repolished the whole app")
        self.assertEqual(self._accent(), "#333333")

    def _accent(self) -> str:
        return self.app.palette().color(QPalette.ColorRole.Accent).name()

    def test_identical_qss_is_not_repushed(self) -> None:
        self.mgr.apply("brutalist-mono")
        self._pump()
        self.spy.reset_mock()
        self.mgr.override_tokens({"fg": "#123456"})
        self._pump()
        self.assertEqual(self.spy.call_count, 1)
        self.mgr.override_tokens({"fg": "#123456"})  # same value again
        self._pump()
        self.assertEqual(self.spy.call_count, 1,
                         "unchanged QSS repolished the whole app for nothing")

    def test_clear_accent_override_defers_too(self) -> None:
        self.mgr.apply("brutalist-mono")
        self._pump()
        base = self._accent()
        self.mgr.override_tokens({"accent": "#123456", "fg": "#654321"})
        self._pump()
        self.assertEqual(self._accent(), "#123456")
        self.spy.reset_mock()
        self.mgr.clear_accent_override()
        self.assertEqual(self.spy.call_count, 0)
        self.assertEqual(self._accent(), "#123456")
        self._pump()
        # fg went back as sheet text, the accent as a palette role
        self.assertEqual(self.spy.call_count, 1)
        self.assertEqual(self._accent(), base)

    def test_theme_changed_still_fires_immediately(self) -> None:
        # Custom-painted widgets repaint off this signal; deferring the QSS
        # must not defer them.
        seen: list[object] = []
        self.mgr.theme_changed.connect(seen.append)
        self.mgr.apply("brutalist-mono")
        self.assertEqual(len(seen), 1)


class LiveColourTest(unittest.TestCase):
    """The colours a cover moves: palette roles in the sheet, and widgets
    that follow them with no app-wide restyle.

    The app's own setStyleSheet stays mocked throughout. In a full run
    the app carries every widget the earlier files built, and one real
    restyle of it takes most of a minute, which is the cost this path
    exists to avoid. The sheet goes on a container instead; Qt resolves
    its palette() colours the same way.
    """

    def setUp(self) -> None:
        self.app = _app()
        QTest.qWait(20)
        self.spy = mock.patch.object(self.app, "setStyleSheet").start()
        self.addCleanup(mock.patch.stopall)
        self.mgr = theming.ThemeManager()
        self.mgr.refresh()
        self.mgr.apply("blackwater")
        QTest.qWait(30)

    def tearDown(self) -> None:
        QTest.qWait(20)

    def _ink(self, label: QLabel) -> str:
        return label.palette().color(label.foregroundRole()).name()

    def test_sheet_text_survives_a_cover(self) -> None:
        theme = self.mgr.current()
        first = theming._substitute(theme.qss, self.mgr.current_effective(),
                                    theming._LIVE_ROLES)
        self.mgr.override_tokens({"accent": "#ff8800", "sel_bg": "#ff8800",
                                  "sel_fg": "#000000"})
        second = theming._substitute(theme.qss, self.mgr.current_effective(),
                                     theming._LIVE_ROLES)
        self.assertEqual(first, second)
        self.assertIn("palette(accent)", first)
        # previews of other themes still get plain colours
        self.assertNotIn("palette(accent)",
                         theming._substitute(theme.qss, theme))

    def test_widgets_follow_without_an_app_restyle(self) -> None:
        box = QWidget()
        self.addCleanup(box.deleteLater)
        # what the app sheet would be, scoped to this box
        box.setStyleSheet(self.mgr._applied_qss)
        shown = QLabel("shown", box)
        shown.setObjectName("accent")
        plain = QLabel("plain", box)
        box.show()
        other = QWidget()
        self.addCleanup(other.deleteLater)
        other.setStyleSheet(self.mgr._applied_qss)
        hidden = QLabel("hidden", other)
        hidden.setObjectName("accent")
        hidden.ensurePolished()
        QTest.qWait(30)
        plain_before = self._ink(plain)
        self.assertNotEqual(self._ink(shown), "#ff8800")
        self.spy.reset_mock()
        self.mgr.override_tokens({"accent": "#ff8800"})
        QTest.qWait(30)
        self.spy.assert_not_called()
        self.assertEqual(self._ink(shown), "#ff8800")
        self.assertEqual(self._ink(plain), plain_before)
        # widgets off screen follow a few milliseconds at a time
        for _ in range(500):
            if not self.mgr._live_stale:
                break
            QTest.qWait(10)
        self.assertEqual(self._ink(hidden), "#ff8800",
                         "a widget off screen kept the last cover's colour")

    def test_a_role_only_goes_where_qss_takes_one(self) -> None:
        import dataclasses
        theme = dataclasses.replace(
            self.mgr.current(), aesthetic="brutalist",
            qss="QFrame { color: @accent; background: qlineargradient("
                "x1:0, y1:0, x2:1, y2:1, stop:0 @accent, stop:1 @bg);"
                " qproperty-accent: @accent; }")
        out = theming._substitute(theme.qss, theme, theming._LIVE_ROLES)
        accent = theme.token("accent", "")
        self.assertIn("color: palette(accent);", out)
        self.assertIn(f"stop:0 {accent}", out)
        self.assertIn(f"qproperty-accent: {accent}", out)


if __name__ == "__main__":
    unittest.main()
