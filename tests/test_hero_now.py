"""The hero's left card follows the player (offscreen): where you left
off while paused, the next songs while playing, the last song played
with an empty queue; and the window's _home_now that feeds it."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from tide import theming  # noqa: E402
from tide.history import HistoryEntry  # noqa: E402
from tide.player import PlayState  # noqa: E402
from tide.ui.home import hero as hero_module  # noqa: E402
from tide.ui.home.hero import Hero, NowState, text_bar  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _t(vid: str):
    return HistoryEntry(video_id=vid, title=f"song {vid}", artists="a",
                        duration_seconds=200, thumbnail="").to_track()


class ContinueTest(unittest.TestCase):
    def setUp(self) -> None:
        theming.manager().apply("nord")

    def _hero(self, now, last=None):
        h = Hero("hi", "", last, now=now)
        self.addCleanup(h.deleteLater)
        return h

    def test_paused_shows_where_it_stopped(self) -> None:
        now = NowState(track=_t("cur"), playing=False, position=50, duration=200,
                       index=4, count=20, shuffle=True)
        h = self._hero(now)
        self.assertEqual(h.mode(), "resume")
        bars = h.findChildren(hero_module._ProgressLine)
        self.assertEqual(len(bars), 1)
        resumed = []
        h.resume_clicked.connect(lambda: resumed.append(1))
        btn = next(b for b in h.findChildren(hero_module.BracketButton)
                   if getattr(b, "_cta", False))
        btn.click()
        self.assertEqual(resumed, [1])
        h.set_position(120, 200)
        self.assertEqual(bars[0]._pos, 120)

    def test_playing_shows_up_next_and_a_row_plays_it(self) -> None:
        now = NowState(track=_t("cur"), playing=True, index=4, count=20,
                       upcoming=[(5, _t("n1")), (6, _t("n2"))], more=13)
        h = self._hero(now)
        self.assertEqual(h.mode(), "next")
        rows = h.continue_zone.rows
        self.assertEqual(len(rows), 2)
        picked = []
        h.queue_row_clicked.connect(picked.append)
        rows[1].clicked.emit()
        self.assertEqual(picked, [6])
        # the next song leads, big, with play now and the way to the queue
        self.assertIsInstance(rows[0], hero_module._Cover)
        play = next(b for b in h.findChildren(hero_module.BracketButton)
                    if getattr(b, "_cta", False))
        play.click()
        self.assertEqual(picked, [6, 5])
        opened = []
        h.queue_open_clicked.connect(lambda: opened.append(1))
        next(b for b in h.findChildren(hero_module.BracketButton)
             if b._label == "open queue").click()
        self.assertEqual(opened, [1])

    def test_it_follows_play_and_pause(self) -> None:
        now = NowState(track=_t("cur"), playing=False, position=10, duration=200)
        h = self._hero(now)
        self.assertEqual(h.mode(), "resume")
        h.set_now(NowState(track=_t("cur"), playing=True, upcoming=[(1, _t("n"))]))
        self.assertEqual(h.mode(), "next")
        h.set_now(NowState())
        self.assertEqual(h.mode(), "empty")

    def test_empty_queue_falls_back_to_the_last_song(self) -> None:
        h = self._hero(NowState(), last=_t("last"))
        self.assertEqual(h.mode(), "last")
        played = []
        h.track_clicked.connect(played.append)
        btn = next(b for b in h.findChildren(hero_module.BracketButton)
                   if getattr(b, "_cta", False))
        btn.click()
        self.assertEqual([t.video_id for t in played], ["last"])

    def test_nothing_after_this_one_offers_radio(self) -> None:
        now = NowState(track=_t("cur"), playing=True, upcoming=[])
        h = self._hero(now)
        radio = []
        h.radio_clicked.connect(radio.append)
        btn = next(b for b in h.findChildren(hero_module.BracketButton)
                   if "radio" in b._label)
        btn.click()
        self.assertEqual([t.video_id for t in radio], ["cur"])

    def test_brutalist_lists_up_next_as_text(self) -> None:
        theming.manager().apply("brutalist-mono")
        try:
            now = NowState(track=_t("cur"), playing=True,
                           upcoming=[(5, _t("n1")), (6, _t("n2"))], more=0)
            h = self._hero(now)
            first, second = h.continue_zone.rows
            self.assertIsInstance(first, hero_module._Cover)
            self.assertTrue(first._framed)          # square, framed: brutalist
            self.assertIsInstance(second, hero_module._TextRow)
            self.assertFalse(h.findChildren(hero_module._SongRow))
        finally:
            theming.manager().apply("nord")

    def test_text_bar(self) -> None:
        self.assertEqual(text_bar(50, 200, cells=8), "[▮▮▯▯▯▯▯▯]  0:50 / 3:20")


class HomeNowTest(unittest.TestCase):
    """MainWindow._home_now over a stand-in queue and player."""

    def _win(self, *, shuffle: bool, state=PlayState.PLAYING):
        from tide.queue import Queue
        q = Queue()
        q.add_many([_t(f"v{i}") for i in range(8)])
        q.set_current(2)
        q.set_shuffle(shuffle)
        player = SimpleNamespace(state=state, duration=200.0)
        return SimpleNamespace(queue=q, player=player, _last_position=42.0)

    def test_in_order(self) -> None:
        from tide.ui.window import MainWindow
        now = MainWindow._home_now(self._win(shuffle=False))
        self.assertTrue(now.playing)
        # the next and the rest of the queue, as many as the card might fit
        self.assertEqual([r for r, _t in now.upcoming], [3, 4, 5, 6, 7])
        self.assertEqual(now.more, 0)
        self.assertEqual(now.pool, [])
        self.assertEqual((now.index, now.count), (2, 8))
        self.assertEqual(now.position, 42.0)

    def test_shuffle_knows_only_the_next_pick(self) -> None:
        from tide.ui.window import MainWindow
        win = self._win(shuffle=True, state=PlayState.PAUSED)
        now = MainWindow._home_now(win)
        self.assertFalse(now.playing)
        self.assertEqual(len(now.upcoming), 1)
        row, track = now.upcoming[0]
        self.assertEqual(win.queue.peek_next().video_id, track.video_id)  # the promise holds
        self.assertEqual(now.more, 6)
        # the songs still waiting: not the one playing, not the next pick
        vids = [t.video_id for _r, t in now.pool]
        self.assertEqual(len(vids), 6)
        self.assertNotIn("v2", vids)
        self.assertNotIn(track.video_id, vids)


if __name__ == "__main__":
    unittest.main()
