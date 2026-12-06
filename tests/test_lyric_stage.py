"""The lyrics tab's painted list (modern): layout, the glide, the sweep,
breaks, the mouse, and how LyricsView hands over to it.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_lyric_stage.py
"""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tide import lyric_timing, theming  # noqa: E402
from tide.lyric_words import Word, WordLine, line_sheet  # noqa: E402
from tide.lyrics_provider import LyricsResult  # noqa: E402
from tide.ui import lyric_stage, lyrics, motion as motion_module  # noqa: E402
from tide.ui.lyric_stage import ANCHOR, LyricStage  # noqa: E402

SUNG, COMING, PAST = QColor("#ff2020"), QColor("#808080"), QColor("#404040")


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


def _line(start: float, text: str, timing: str = "source") -> WordLine:
    parts = text.split()
    step = 0.5
    words = tuple(Word(start + i * step, start + (i + 1) * step, w) for i, w in enumerate(parts))
    return WordLine(start, start + len(parts) * step, text, words, timing)


def _sheet() -> list[WordLine]:
    return [_line(10.0 + 5.0 * i, f"line number {i} goes like this") for i in range(12)]


def _reddish(c: QColor) -> bool:
    return c.alpha() > 40 and c.red() > 2 * max(c.green(), c.blue(), 20)


class _Base(unittest.TestCase):
    MOTION = "off"

    def setUp(self) -> None:
        self.app = _app()
        p = mock.patch.object(self.app, "setStyleSheet")
        p.start()
        self.addCleanup(p.stop)
        self._motion = motion_module.intensity()
        motion_module.set_intensity(self.MOTION)
        self.addCleanup(motion_module.set_intensity, self._motion)


class StageTest(_Base):
    def setUp(self) -> None:
        super().setUp()
        self.stage = LyricStage()
        self.stage.resize(640, 480)
        self.stage.set_look(sung=SUNG, coming=COMING, past=PAST, pt=18.0)
        self.stage.show()
        self.addCleanup(self.stage.close)
        self.stage.set_sheet(_sheet())
        QTest.qWait(20)

    def _top(self, i: int) -> float:
        import time
        return self.stage._y_of(self.stage._blocks[i], time.monotonic())

    def test_one_block_a_line_and_long_lines_wrap(self) -> None:
        self.assertEqual(len(self.stage._blocks), 12)
        self.assertEqual(len(self.stage._blocks[0].rows), 1)
        self.stage.resize(220, 480)
        QTest.qWait(20)
        self.assertGreater(len(self.stage._blocks[0].rows), 1)
        tops = [b.y for b in self.stage._blocks]
        self.assertEqual(tops, sorted(tops))

    def test_the_sung_line_sits_at_the_reading_spot(self) -> None:
        self.stage.set_state(5, 5, None)
        self.assertAlmostEqual(self._top(5), 480 * ANCHOR, delta=1.0)
        self.stage.set_state(6, 6, None)
        self.assertAlmostEqual(self._top(6), 480 * ANCHOR, delta=1.0)
        self.assertLess(self._top(5), self._top(6))

    def test_a_break_makes_room_for_its_dots_above_the_next_line(self) -> None:
        self.stage.set_state(2, 2, None)
        self.stage.set_position(21.0)
        gap_before = self._top(3) - self._top(2)
        self.stage.set_state(2, -1, (3, 21.0, 31.0))
        self.stage.set_position(26.0)          # mid-break: fully open
        self.assertGreater(self._top(3) - self._top(2), gap_before + 5)
        self.stage.grab()                       # and it paints

    def test_the_wipe_lights_what_has_been_sung_and_nothing_after(self) -> None:
        self.stage.set_state(0, 0, None)
        self.stage.set_position(11.25)         # "line", "number" done; mid "0"
        self.stage.set_position(11.25)
        img = self.stage.grab().toImage()
        block = self.stage._blocks[0]
        top = int(self._top(0))
        pad = self.stage._pad()

        def lit(word: int) -> bool:
            _wi, x, ww = block.rows[0][word]
            return any(_reddish(img.pixelColor(int(pad + x + dx), top + dy))
                       for dx in range(1, int(ww)) for dy in range(2, int(block.h) - 2, 2))
        self.assertTrue(lit(0))
        self.assertTrue(lit(1))
        self.assertFalse(lit(4), "a word not sung yet is lit")
        # other lines never wear the sung colour
        other = int(self._top(1))
        self.assertFalse(any(_reddish(img.pixelColor(x, other + 8)) for x in range(20, 400, 3)))

    def test_estimated_lines_sweep_only_when_asked(self) -> None:
        block = SimpleNamespace(line=_line(0.0, "one two", "line"), words=["one", "two"])
        self.stage.set_sweep_estimates(False)
        self.assertFalse(self.stage._sweeps(block))
        self.stage.set_sweep_estimates(True)
        self.assertTrue(self.stage._sweeps(block))
        block.line = _line(0.0, "one two", "source")
        self.stage.set_sweep_estimates(False)
        self.assertTrue(self.stage._sweeps(block))          # real timing always does

    def test_a_click_picks_the_line_and_the_wheel_takes_over(self) -> None:
        self.stage.set_state(3, 3, None)
        clicked, scrolled = [], []
        self.stage.line_clicked.connect(clicked.append)
        self.stage.user_scrolled.connect(lambda: scrolled.append(1))
        y = int(self._top(4) + self.stage._blocks[4].h / 2)
        self.assertEqual(self.stage.line_at(QPoint(60, y)), 4)
        between = int(self._top(4) + self.stage._blocks[4].h + 3)       # the space between two lines
        self.assertIsNone(self.stage.line_at(QPoint(60, between)))
        QTest.mouseClick(self.stage, Qt.LeftButton, Qt.NoModifier, QPoint(60, y))
        self.assertEqual(clicked, [4])
        before = self._top(3)
        self.stage._manual_scroll(90.0)
        self.assertEqual(scrolled, [1])
        self.assertFalse(self.stage.following())
        self.assertAlmostEqual(self._top(3), before - 90.0, delta=1.0)
        self.stage.set_state(4, 4, None)                    # the song moves on: the list stays
        self.assertAlmostEqual(self._top(3), before - 90.0, delta=1.0)
        self.stage.set_following(True)
        self.assertAlmostEqual(self._top(4), 480 * ANCHOR, delta=1.0)

    def test_a_retime_keeps_the_layout_and_new_lines_start_over(self) -> None:
        blocks = list(self.stage._blocks)
        self.stage.set_state(4, 4, None)
        self.stage.set_sheet([_line(l.start + 0.3, l.text) for l in _sheet()])
        self.assertEqual(self.stage._blocks, blocks)
        self.assertEqual(self.stage.lit_index(), 4)
        self.stage.set_sheet([_line(1.0, "another song")])
        self.assertEqual((len(self.stage._blocks), self.stage.lit_index()), (1, -1))

    def test_nothing_ticks_while_the_song_is_paused(self) -> None:
        self.stage.set_state(2, 2, None)
        QTest.qWait(700)                 # the fades end, and no position reports come
        self.stage._sync_timer()
        self.assertFalse(self.stage._timer.isActive())
        self.stage.set_position(20.0)
        self.stage.set_position(20.2)    # moving again
        self.assertTrue(self.stage._timer.isActive())


class BackVocalsTest(_Base):
    """Words in round brackets are background vocals: small rows of
    their own under the line, which reads whole without them."""

    TEXTS = ["a plain line to start", "I've been waiting (waiting) for you", "(Ooh, ooh)"]

    def setUp(self) -> None:
        super().setUp()
        self.stage = LyricStage()
        self.stage.resize(640, 480)
        self.stage.set_look(sung=SUNG, coming=COMING, past=PAST, pt=18.0)
        self.stage.show()
        self.addCleanup(self.stage.close)
        self.stage.set_sheet([_line(10.0 + 5.0 * i, t) for i, t in enumerate(self.TEXTS)])
        QTest.qWait(20)

    def test_the_line_reads_whole_and_its_background_sits_under_it(self) -> None:
        plain, block, _whole = self.stage._blocks
        self.assertEqual(block.back, frozenset({3}))
        self.assertEqual([wi for wi, _x, _w in block.rows[0]], [0, 1, 2, 4, 5])
        self.assertEqual([wi for wi, _x, _w in block.rows[1]], [3])
        self.assertEqual(block.words[3], "waiting", "the brackets come off")
        self.assertEqual(block.small, 1)
        # a smaller row, below the line's own, and the block is taller for it
        top, height, _down = self.stage._row(block, 1)
        self.assertGreater(top, self.stage._row(block, 0)[0])
        self.assertLess(height, self.stage._row(block, 0)[1])
        self.assertGreater(block.h, plain.h)
        self.assertLess(block.rows[1][0][2], block.rows[0][2][2], "the same word, in smaller type")

    def test_a_line_all_in_brackets_is_a_small_line(self) -> None:
        plain, _block, whole = self.stage._blocks
        self.assertEqual(whole.small, 0)
        self.assertEqual(whole.words, ["Ooh,", "ooh"])
        self.assertLess(whole.h, plain.h)

    def test_background_words_light_at_their_own_time(self) -> None:
        import time
        block = self.stage._blocks[1]
        self.stage.set_state(1, 1, None)
        pad = self.stage._pad()

        def lit(row: int, word: int, at: float) -> bool:
            self.stage.set_position(at)
            self.stage.set_position(at)
            img = self.stage.grab().toImage()
            y = self.stage._y_of(block, time.monotonic())
            top, height, _down = self.stage._row(block, row)
            _wi, x, ww = block.rows[row][word]
            return any(_reddish(img.pixelColor(int(pad + x + dx), int(y + top + dy)))
                       for dx in range(1, int(ww)) for dy in range(2, int(height) - 1))
        # words are half a second each from 15.0: "waiting" (in brackets) is 16.5 to 17.0
        self.assertFalse(lit(1, 0, 16.2), "the background word, before it is sung")
        self.assertTrue(lit(0, 2, 16.2), "the line's own third word, sung by then")
        self.assertTrue(lit(1, 0, 17.4))
        self.assertTrue(lit(0, 3, 17.4), "and the line goes on after it")


class GlideTest(_Base):
    MOTION = "full"

    def test_lines_below_set_off_later(self) -> None:
        import time
        stage = LyricStage()
        stage.resize(640, 480)
        stage.set_look(sung=SUNG, coming=COMING, past=PAST, pt=18.0)
        stage.show()
        self.addCleanup(stage.close)
        stage.set_sheet(_sheet())
        stage.set_state(2, 2, None)
        QTest.qWait(lyric_stage.GLIDE_S * 1000 + 400)
        rest = [stage._y_of(b, time.monotonic()) for b in stage._blocks]
        stage.set_state(3, 3, None)
        QTest.qWait(90)
        now = time.monotonic()
        moved = [rest[i] - stage._y_of(stage._blocks[i], now) for i in range(len(rest))]
        self.assertGreater(moved[3], 1.0)                    # under way
        self.assertGreater(moved[3], moved[6])               # the ones below trail
        self.assertGreater(moved[6], moved[9] - 1e-6)
        QTest.qWait(lyric_stage.GLIDE_S * 1000 + 500)
        self.assertAlmostEqual(stage._y_of(stage._blocks[3], time.monotonic()), 480 * ANCHOR, delta=1.0)


class ViewTest(_Base):
    THEME = "nord"

    def setUp(self) -> None:
        super().setUp()
        theming.manager().refresh()
        theming.manager().apply(self.THEME)
        self.addCleanup(theming.manager().apply, "brutalist-mono")
        self.track = SimpleNamespace(video_id="v1", source="ytmusic", title="t", artists="a",
                                     duration_seconds=100, thumbnail="")
        self.sheet = _sheet()
        self.result = LyricsResult(timed_lines=[(l.start, l.text) for l in self.sheet],
                                   line_ends=[l.end for l in self.sheet])
        p = mock.patch.object(lyric_timing.service(), "sheet_for", return_value=self.sheet)
        p.start()
        self.addCleanup(p.stop)

    def _view(self, **kw):
        view = lyrics.LyricsView(SimpleNamespace(), **kw)
        view.resize(700, 500)
        view.show()
        self.addCleanup(view.close)
        view._current_track = self.track
        view._current_video_id = "v1"
        view._current_key = lyric_timing.track_key(self.track)
        view._on_done("v1", self.result)
        QTest.qWait(20)
        return view

    def test_the_tab_in_modern_shows_the_painted_list(self) -> None:
        view = self._view(tab=True)
        self.assertTrue(view._stage_on())
        self.assertTrue(view._stage.isVisible())
        self.assertFalse(view._scroll.isVisible())
        view.update_position(21.2)
        self.assertEqual(view._lit_index, 2)
        self.assertEqual(view._stage.lit_index(), 2)
        self.assertEqual(view._sweep_at, -1)                # the label list sits it out

    def test_karaoke_and_empty_states_go_back_to_the_scroll_area(self) -> None:
        view = self._view(tab=True)
        view.karaoke_check.setChecked(True)
        self.assertFalse(view._stage.isVisible())
        self.assertTrue(view._scroll.isVisible())
        view.karaoke_check.setChecked(False)
        self.assertTrue(view._stage.isVisible())
        view._show_status("missing")
        self.assertFalse(view._stage.isVisible())
        self.assertTrue(view._scroll.isVisible())

    def test_brutalist_and_embeds_keep_the_label_list(self) -> None:
        self.assertIsNone(self._view()._stage)              # the mini, fullscreen, the tile
        theming.manager().apply("brutalist-mono")
        QTest.qWait(30)
        view = self._view(tab=True)
        self.assertFalse(view._stage_on())
        self.assertFalse(view._stage.isVisible())
        self.assertTrue(view._scroll.isVisible())

    def test_a_click_seeks_and_a_scroll_brings_the_pill(self) -> None:
        import time
        view = self._view(tab=True)
        view.update_position(21.2)
        seeks = []
        lyrics.set_seeker(seeks.append)
        self.addCleanup(lyrics.set_seeker, None)
        stage = view._stage
        y = int(stage._y_of(stage._blocks[4], time.monotonic()) + stage._blocks[4].h / 2)
        self.assertEqual(view._line_at(stage.mapToGlobal(QPoint(60, y))), 4)
        QTest.mouseClick(stage, Qt.LeftButton, Qt.NoModifier, QPoint(60, y))
        self.assertEqual(len(seeks), 1)
        self.assertAlmostEqual(float(seeks[0]), self.sheet[4].start, delta=0.6)
        stage._manual_scroll(60.0)
        self.assertFalse(view._following)
        self.assertFalse(view._back_btn.isHidden())
        view._resume_follow()
        self.assertTrue(stage.following())
        self.assertTrue(view._back_btn.isHidden())

    def test_real_word_timing_sweeps_in_the_label_list_whatever_the_switch_says(self) -> None:
        was = lyrics.list_sweep()
        lyrics.set_list_sweep(False)
        self.addCleanup(lyrics.set_list_sweep, was)
        view = self._view()                                  # an embed: labels
        view.update_position(21.2)
        self.assertEqual(view._sweep_at, 2)
        estimated = line_sheet([(l.start, l.text) for l in self.sheet])
        view._on_sheet(view._current_key, estimated)
        view.update_position(21.2)
        self.assertEqual(view._sweep_at, -1)                # estimates follow the switch


if __name__ == "__main__":
    unittest.main()
