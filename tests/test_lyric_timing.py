"""The word-timing service (offscreen): stages, the cache, settings and
the fallback to line mode. NetEase and the aligner are swapped for fakes
through the service's seams — no network, no model."""
from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from tide import lyric_timing, lyric_words as lw  # noqa: E402
from tide.lyric_words import Word, WordLine  # noqa: E402
from tide.lyrics_provider import LyricsResult  # noqa: E402

_app = QApplication.instance() or QApplication([])

LINES = [(10.0, "White shirt now red"), (13.0, "my bloody nose"),
         (16.0, "Sleeping you're on your tippy toes")]


def _source_sheet(shift: float) -> list[WordLine]:
    out = []
    for t, text in LINES:
        ws = tuple(Word(t + shift + 0.4 * i, t + shift + 0.4 * i + 0.3, w)
                   for i, w in enumerate(text.split()))
        out.append(WordLine(ws[0].start, ws[-1].end, text, ws, "source"))
    return out


def _wait(pred, timeout=5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        _app.processEvents()
        if pred():
            return True
        time.sleep(0.01)
    return pred()


class ServiceTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch("tide.cache.config.CACHE_DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.svc = lyric_timing.WordTimingService()
        self.addCleanup(self.svc.close)
        self.settings = SimpleNamespace(lyrics_word_timing="sources", lyrics_netease=True,
                                        lyrics_unison=True)
        self.svc.set_settings_provider(lambda: self.settings)
        self.got: list = []
        self.svc.updated.connect(lambda key, sheet: self.got.append((key, sheet)))
        self.calls = 0

        def fake_ne(**_kw):
            self.calls += 1
            return _source_sheet(1.5)
        self.svc.fetch_netease = fake_ne
        self.unison_calls = 0
        self.svc.fetch_unison = lambda _track: None
        self.bl_calls = 0
        self.svc.fetch_betterlyrics = lambda _track: None
        self.track = SimpleNamespace(video_id="vid1", source="ytmusic", title="bad guy",
                                     artists="Billie Eilish", duration_seconds=194)
        self.result = LyricsResult(timed_lines=list(LINES), line_ends=[12.0, 15.0, None])

    def test_line_mode_now_source_words_later(self) -> None:
        now = self.svc.sheet_for(self.track, self.result)
        self.assertEqual([l.timing for l in now], ["line"] * 3)
        self.assertAlmostEqual(now[0].end, 12.0)          # YT's line end is used
        self.assertTrue(_wait(lambda: self.got))
        key, sheet = self.got[-1]
        self.assertEqual(key, "ytmusic:vid1")
        self.assertEqual([l.timing for l in sheet], ["source"] * 3)
        # NetEase's 1.5 s offset is removed against the video's lines
        self.assertAlmostEqual(sheet[1].words[0].start, 13.0, places=3)

    def test_cached_after_the_first_time(self) -> None:
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        fresh = lyric_timing.WordTimingService()
        self.addCleanup(fresh.close)
        fresh.set_settings_provider(lambda: self.settings)
        fresh.fetch_netease = lambda **_kw: self.fail("should come from the cache")
        sheet = fresh.sheet_for(self.track, self.result)
        self.assertEqual(sheet[0].timing, "source")

    def test_lines_setting_skips_sources(self) -> None:
        self.settings.lyrics_word_timing = "lines"
        sheet = self.svc.sheet_for(self.track, self.result)
        self.assertEqual(sheet[0].timing, "line")
        _wait(lambda: False, timeout=0.3)
        self.assertEqual(self.calls, 0)

    def test_netease_toggle(self) -> None:
        self.settings.lyrics_netease = False
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.got[-1][1][0].timing, "line")

    def test_unison_is_asked_before_netease(self) -> None:
        def fake_unison(_track):
            self.unison_calls += 1
            return _source_sheet(0.0)
        self.svc.fetch_unison = fake_unison
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual((self.unison_calls, self.calls), (1, 0))
        self.assertEqual(self.got[-1][1][0].timing, "source")
        # timed against this video: the words keep their own times
        self.assertAlmostEqual(self.got[-1][1][0].words[0].start, 10.0)
        self.assertEqual(self.svc.word_source(self.track, self.result), "unison")
        # and a fresh service reads the source back from the cache
        fresh = lyric_timing.WordTimingService()
        self.addCleanup(fresh.close)
        fresh.set_settings_provider(lambda: self.settings)
        self.assertEqual(fresh.word_source(self.track, self.result), "unison")

    def test_unison_miss_goes_on_to_netease(self) -> None:
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.calls, 1)
        self.assertEqual(self.svc.word_source(self.track, self.result), "netease")

    def test_better_lyrics_comes_after_unison_and_before_netease(self) -> None:
        def fake_bl(_track):
            self.bl_calls += 1
            return _source_sheet(1.5)       # the album recording, 1.5 s off this video
        self.svc.fetch_betterlyrics = fake_bl
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual((self.bl_calls, self.calls), (1, 0))
        first = self.got[-1][1][0]
        self.assertEqual(first.timing, "source")
        self.assertAlmostEqual(first.words[0].start, 10.0)       # moved onto the video's line
        self.assertEqual(self.svc.word_source(self.track, self.result), "better lyrics")

    def test_better_lyrics_toggle(self) -> None:
        self.settings.lyrics_betterlyrics = False
        self.svc.fetch_betterlyrics = lambda _track: self.fail("better lyrics is switched off")
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.calls, 1)

    def test_unison_toggle(self) -> None:
        self.settings.lyrics_unison = False
        self.svc.fetch_unison = lambda _track: self.fail("unison is switched off")
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.calls, 1)

    def test_own_word_lines_win(self) -> None:
        self.result.word_lines = _source_sheet(0.0)
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.calls, 0)
        self.assertEqual(self.got[-1][1][0].timing, "source")

    def test_wrong_song_falls_back_to_lines(self) -> None:
        self.svc.fetch_netease = lambda **_kw: [
            WordLine(1.0, 2.0, "something else entirely", (Word(1.0, 2.0, "x"),), "source"),
            WordLine(3.0, 4.0, "and more of it", (Word(3.0, 4.0, "y"),), "source")]
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual({l.timing for l in self.got[-1][1]}, {"line"})

    def test_untimed_lyrics_take_the_word_sheet(self) -> None:
        plain = LyricsResult(plain_text="White shirt now red")
        self.assertEqual(self.svc.sheet_for(self.track, plain), [])
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.got[-1][1][0].text, "White shirt now red")

    def test_precise_stage_runs_after_sources(self) -> None:
        # the lyric timing plugin's aligner (ctx.lyrics.add_aligner)
        from tide.sources.base import StreamRef
        seen = []

        def aligner(sheet, ref, should_stop, say):
            seen.append(([l.timing for l in sheet], ref.payload))
            say("timing words to the audio...")
            return [lw.shift(l, 0.25) for l in sheet]
        self.svc.set_aligner(aligner)
        self.svc.set_stream_provider(lambda track: StreamRef(backend="mpv", payload="file:///song"))
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: len(self.got) >= 2))
        self.assertEqual(seen, [(["source"] * 3, "file:///song")])
        self.assertAlmostEqual(self.got[-1][1][1].words[0].start, 13.25, places=3)

    def test_no_aligner_is_sources_only(self) -> None:
        self.svc.set_stream_provider(lambda track: self.fail("no aligner, no stream wait"))
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.got[-1][1][0].timing, "source")

    def test_a_broken_aligner_keeps_source_timing(self) -> None:
        from tide.sources.base import StreamRef
        self.svc.set_aligner(lambda *a: 1 / 0)
        self.svc.set_stream_provider(lambda track: StreamRef(backend="mpv", payload="x"))
        self.svc.sheet_for(self.track, self.result)
        self.assertTrue(_wait(lambda: self.got))
        self.assertEqual(self.got[-1][1][0].timing, "source")


class PickTest(unittest.TestCase):
    def test_title_artist_and_duration_must_agree(self) -> None:
        from tide.lyrics_netease import pick
        songs = [
            {"id": 1, "name": "bad guy (Live)", "artists": [{"name": "Billie Eilish"}], "duration": 250000},
            {"id": 2, "name": "bad guy", "artists": [{"name": "Some Cover Band"}], "duration": 194000},
            {"id": 3, "name": "bad guy", "artists": [{"name": "Billie Eilish"}], "duration": 194100},
        ]
        self.assertEqual(pick(songs, title="bad guy", artist="Billie Eilish",
                              duration_seconds=194), 3)
        self.assertIsNone(pick(songs[:2], title="bad guy", artist="Billie Eilish",
                               duration_seconds=194))
        self.assertIsNone(pick([{"id": "x"}, None], title="a", artist="b", duration_seconds=0))

    def test_fetch_caches_misses(self) -> None:
        from tide import lyrics_netease as ne
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ne.config, "LYRICS_CACHE_DIR", Path(tmp)), \
                mock.patch.object(ne, "_get_json", return_value={"result": {"songs": []}}) as get:
            self.assertIsNone(ne.fetch_yrc(title="t", artist="a", duration_seconds=100))
            self.assertIsNone(ne.fetch_yrc(title="t", artist="a", duration_seconds=100))
            self.assertEqual(get.call_count, 1)

    def test_network_error_is_not_cached(self) -> None:
        from tide import lyrics_netease as ne
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ne.config, "LYRICS_CACHE_DIR", Path(tmp)), \
                mock.patch.object(ne, "_get_json", side_effect=OSError("down")) as get:
            ne.fetch_yrc(title="t", artist="a")
            ne.fetch_yrc(title="t", artist="a")
            self.assertEqual(get.call_count, 2)


UNISON_TTML = (
    '<tt xmlns="http://www.w3.org/ns/ttml"><body><div>'
    '<p begin="0:10.000" end="0:12.000"><span begin="0:10.000" end="0:10.500">White</span> '
    '<span begin="0:10.500" end="0:11.000">shirt</span></p>'
    '</div></body></tt>'
)


def _unison_body(**over) -> dict:
    data = {"videoId": "vid1", "format": "ttml", "lyrics": UNISON_TTML, "language": "en",
            "syncType": "richsync", "submitter": {"displayName": "someone", "keyId": "abc"}}
    data.update(over)
    return {"success": True, "data": data}


class UnisonTest(unittest.TestCase):
    def setUp(self) -> None:
        from tide import lyrics_unison as un
        self.un = un
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(un.config, "LYRICS_CACHE_DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.track = SimpleNamespace(video_id="vid1", source="ytmusic", title="bad guy",
                                     artists="Billie Eilish", album="", duration_seconds=194)

    def test_hit_is_parsed_cached_and_credited(self) -> None:
        with mock.patch.object(self.un, "_get", return_value=(200, _unison_body())) as get:
            sheet = self.un.fetch_words(self.track)
            again = self.un.fetch_words(self.track)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args[0][0]["v"], "vid1")
        self.assertEqual([w.text for w in sheet[0].words], ["White", "shirt"])
        self.assertEqual(again[0].words[0].start, 10.0)
        self.assertEqual(self.un.credit(self.track),
                         ("someone", "https://unison.betterlyrics.org/song/vid1"))

    def test_miss_is_cached_and_trouble_is_not(self) -> None:
        with mock.patch.object(self.un, "_get", return_value=(404, None)) as get:
            self.assertIsNone(self.un.fetch(self.track))
            self.assertIsNone(self.un.fetch(self.track))
            self.assertEqual(get.call_count, 1)
        self.assertIsNone(self.un.credit(self.track))
        other = SimpleNamespace(video_id="vid2", source="ytmusic", title="t", artists="a")
        with mock.patch.object(self.un, "_get", return_value=(0, None)) as get:
            self.un.fetch(other)
            self.un.fetch(other)
            self.assertEqual(get.call_count, 2)

    def test_only_youtube_videos_are_asked(self) -> None:
        local = SimpleNamespace(video_id="track-9", source="subsonic", title="t", artists="a")
        with mock.patch.object(self.un, "_get", side_effect=AssertionError("asked")):
            self.assertIsNone(self.un.fetch(local))

    def test_line_synced_and_plain_answers(self) -> None:
        lrc = _unison_body(format="lrc", lyrics="[00:10.00]White shirt\n[00:13.00]now red")
        with mock.patch.object(self.un, "_get", return_value=(200, lrc)):
            self.assertIsNone(self.un.fetch_words(self.track))       # no word timing
            from tide.lyrics_provider import fetch_unison
            result = fetch_unison(self.track)
        self.assertEqual(result.source, "unison")
        self.assertEqual([t for t, _l in result.timed_lines], [10.0, 13.0])
        self.assertEqual(result.word_lines, [])
        plain = SimpleNamespace(video_id="vid3", source="ytmusic", title="t", artists="a")
        body = _unison_body(format="plain", lyrics="White shirt\nnow red")
        with mock.patch.object(self.un, "_get", return_value=(200, body)):
            result = fetch_unison(plain)
        self.assertEqual((result.plain_text, result.timed_lines), ("White shirt\nnow red", []))


class BetterLyricsTest(unittest.TestCase):
    def setUp(self) -> None:
        from tide import lyrics_betterlyrics as bl
        self.bl = bl
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        p = mock.patch.object(bl.config, "LYRICS_CACHE_DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        bl._blocked_until = 0.0
        self.addCleanup(setattr, bl, "_blocked_until", 0.0)
        self.track = SimpleNamespace(video_id="vid1", source="ytmusic", title="bad guy",
                                     artists="Billie Eilish", album="WHEN WE ALL FALL ASLEEP",
                                     duration_seconds=194.4)

    def test_hit_is_parsed_and_asked_for_once(self) -> None:
        answer = (200, {"ttml": UNISON_TTML}, {"X-RateLimit-Remaining": "9"})
        with mock.patch.object(self.bl, "_get", return_value=answer) as get:
            sheet = self.bl.fetch_words(self.track)
            again = self.bl.fetch_words(self.track)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args[0][0], {
            "s": "bad guy", "a": "Billie Eilish", "al": "WHEN WE ALL FALL ASLEEP",
            "d": "194", "videoId": "vid1"})
        self.assertEqual([w.text for w in sheet[0].words], ["White", "shirt"])
        self.assertEqual(again[0].words[1].start, 10.5)
        self.assertFalse(self.bl.resting())

    def test_a_song_they_have_not_cached_is_a_miss_for_a_few_days(self) -> None:
        with mock.patch.object(self.bl, "_get", return_value=(401, None, {})) as get:
            self.assertIsNone(self.bl.fetch(self.track))
            self.assertIsNone(self.bl.fetch(self.track))
        self.assertEqual(get.call_count, 1)

    def test_told_to_stop_it_stops_asking_and_remembers_nothing(self) -> None:
        other = SimpleNamespace(video_id="vid2", source="ytmusic", title="t", artists="a")
        with mock.patch.object(self.bl, "_get", return_value=(429, None, {"Retry-After": "300"})) as get:
            self.assertIsNone(self.bl.fetch(self.track))
            self.assertTrue(self.bl.resting())
            self.assertIsNone(self.bl.fetch(other))             # not even asked
            self.assertEqual(get.call_count, 1)
        self.bl._blocked_until = 0.0
        with mock.patch.object(self.bl, "_get", return_value=(200, {"ttml": UNISON_TTML}, {})) as get:
            self.assertIsNotNone(self.bl.fetch(self.track))      # the 429 was not cached as a miss
            self.assertEqual(get.call_count, 1)

    def test_an_empty_allowance_rests_a_little(self) -> None:
        answer = (200, {"ttml": UNISON_TTML}, {"x-ratelimit-remaining": "0"})
        with mock.patch.object(self.bl, "_get", return_value=answer):
            self.assertIsNotNone(self.bl.fetch(self.track))
        self.assertTrue(self.bl.resting())

    def test_trouble_is_not_cached_and_nameless_songs_are_not_asked(self) -> None:
        with mock.patch.object(self.bl, "_get", return_value=(0, None, {})) as get:
            self.bl.fetch(self.track)
            self.bl.fetch(self.track)
            self.assertEqual(get.call_count, 2)
            self.assertIsNone(self.bl.fetch(SimpleNamespace(video_id="x", title="", artists="a")))
            self.assertEqual(get.call_count, 2)

    def test_the_menu_pick_is_a_whole_result(self) -> None:
        from tide.lyrics_provider import fetch_betterlyrics
        with mock.patch.object(self.bl, "_get", return_value=(200, {"ttml": UNISON_TTML}, {})):
            result = fetch_betterlyrics(self.track)
        self.assertEqual(result.source, "better lyrics")
        self.assertEqual(result.timed_lines, [(10.0, "White shirt")])
        self.assertEqual(len(result.word_lines), 1)


if __name__ == "__main__":
    unittest.main()
