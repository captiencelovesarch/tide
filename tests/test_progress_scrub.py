"""The progress bars seek by press, drag and release (offscreen): one
seek, where the pointer is let go, for every variant."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tide.ui.variants import PROGRESS_VARIANTS, make_progress  # noqa: E402

_app = QApplication.instance() or QApplication([])
DUR = 200.0


class ScrubTest(unittest.TestCase):
    def _bar(self, slug: str):
        bar = make_progress(slug)
        bar.resize(600, bar.height() or 24)
        bar.show()
        _app.processEvents()
        bar.setDuration(DUR)
        bar.setPosition(20.0)
        self.addCleanup(bar.deleteLater)
        return bar

    def _span(self, bar) -> tuple[int, int]:
        span = getattr(bar, "seek_span", None)
        return span() if span is not None else (0, bar.width())

    def _at(self, bar, frac: float) -> QPoint:
        x0, w = self._span(bar)
        return QPoint(int(x0 + w * frac), bar.height() // 2)

    def test_every_variant_seeks_where_the_drag_ends(self) -> None:
        self.assertIn("spring", PROGRESS_VARIANTS)
        for slug in PROGRESS_VARIANTS:
            with self.subTest(slug=slug):
                bar = self._bar(slug)
                target = getattr(bar, "event_surface", lambda: bar)()
                seeks: list[float] = []
                bar.seek_requested.connect(seeks.append)
                QTest.mousePress(target, Qt.LeftButton, pos=self._at(bar, 0.2))
                QTest.mouseMove(target, self._at(bar, 0.5))
                self.assertEqual(seeks, [])                 # not while dragging
                self.assertTrue(bar.scrubbing())
                QTest.mouseMove(target, self._at(bar, 0.7))
                # the player keeps reporting; the bar stays under the pointer
                bar.setPosition(21.0)
                QTest.mouseRelease(target, Qt.LeftButton, pos=self._at(bar, 0.7))
                self.assertEqual(len(seeks), 1)
                self.assertAlmostEqual(seeks[0], DUR * 0.7, delta=DUR * 0.02)
                self.assertFalse(bar.scrubbing())

    def test_the_old_spot_doesnt_bounce_the_bar_back(self) -> None:
        bar = self._bar("bar")
        QTest.mousePress(bar, Qt.LeftButton, pos=self._at(bar, 0.6))
        QTest.mouseRelease(bar, Qt.LeftButton, pos=self._at(bar, 0.6))
        bar.setPosition(21.5)                   # the player, not there yet
        self.assertAlmostEqual(bar.shown_position(), DUR * 0.6, delta=2.0)
        bar.setPosition(DUR * 0.6 + 0.3)        # caught up
        self.assertAlmostEqual(bar.shown_position(), DUR * 0.6 + 0.3, delta=0.01)

    def test_nothing_to_seek_without_a_song(self) -> None:
        bar = make_progress("thin")
        bar.resize(300, bar.height())
        bar.show()
        self.addCleanup(bar.deleteLater)
        seeks: list[float] = []
        bar.seek_requested.connect(seeks.append)
        QTest.mouseClick(bar, Qt.LeftButton, pos=QPoint(100, 5))
        self.assertEqual(seeks, [])

    def test_the_text_bar_is_as_long_as_its_cells(self) -> None:
        bar = self._bar("blocks")
        x0, cw, n = bar.seek_cells()
        self.assertEqual(n, bar.CELLS)
        self.assertEqual(self._span(bar)[1], round(cw * n))
        self.assertGreaterEqual(bar.seek_top(), 0)
        self.assertLess(bar.seek_top(), bar.height() // 2)


if __name__ == "__main__":
    unittest.main()
