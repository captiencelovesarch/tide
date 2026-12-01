"""Discord presence: lyrics that don't skip lines, inside Discord's budget.

The complaint (2026-10-07): live lyrics refreshed every ~4 s, so two lines
sung inside one gap meant the first never showed. Discord drops writes
past 5 per 20 s, so the fix can't be "push faster": each write now carries
the line about to be sung plus every line that starts before the next
write could go out, a little ahead of time. Also pinned here: the member
list shows the song, links and the listen button, the privacy switches,
and the fallback when a client refuses the newer fields.

Back in tide's own tests with the presence class (tide 4); the tests came
from the store plugin's. Run:
  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python3 -m pytest tests/test_discord_presence.py -q
"""
import dataclasses
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(__file__))

from PySide6.QtWidgets import QApplication

from tide import discord_ipc, discord_presence as discord_rpc
from tide.api import Track
from tide.plugin_api import track_info


class PlayState:
    PLAYING = "playing"
    PAUSED = "paused"


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return 1_700_000_000.0 + self.now


class _Timer:
    """Stands in for the flush QTimer on the fake clock."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.due: float | None = None

    def start(self, ms: int) -> None:
        self.due = self.clock.now + ms / 1000.0

    def stop(self) -> None:
        self.due = None

    def isActive(self) -> bool:
        return self.due is not None

    def remainingTime(self) -> int:
        return int(max(0.0, self.due - self.clock.now) * 1000)


class _Client:
    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.writes: list[tuple[float, str, dict]] = []

    def update(self, **kw) -> None:
        self.writes.append((self.clock.now, "update", kw))

    def clear(self) -> None:
        self.writes.append((self.clock.now, "clear", {}))

    def states(self) -> list[str]:
        return [kw.get("state", "") for _t, kind, kw in self.writes if kind == "update"]


def _track(source="ytmusic", **extras):
    return track_info(Track(video_id="vid1" if source != "soundcloud" else
                 "https://soundcloud.com/a/b",
                 title="Let Down", artists="Radiohead", album="OK Computer",
                 duration_seconds=300, source=source, extras=extras))


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self.clock = _Clock()
        self._real_time = discord_rpc.time
        discord_rpc.time = SimpleNamespace(monotonic=self.clock.monotonic,
                                           time=self.clock.time)
        self.addCleanup(setattr, discord_rpc, "time", self._real_time)
        feed = SimpleNamespace(speed=lambda: 1.0)
        self.p = discord_rpc.DiscordPresence(feed)
        self.p._flush_timer = _Timer(self.clock)
        self.client = _Client(self.clock)
        self.p._client = self.client
        self.p._connected = True
        self.pos = 0.0

    def play(self, track=None) -> None:
        self.p._on_current_changed(track or _track())
        self.p._on_position_changed(0.0)
        self.p._on_state_changed(PlayState.PLAYING)
        self.settle()

    def settle(self) -> None:
        t = self.p._flush_timer
        if t.due is not None and self.clock.now >= t.due:
            t.due = None
            self.p._flush()

    def listen(self, seconds: float, step: float = 0.05) -> None:
        """Playback for ``seconds``: the clock and the playhead move
        together, position ticks arrive every ``step``."""
        end = self.clock.now + seconds
        while self.clock.now < end - 1e-9:
            self.clock.now += step
            self.pos += step
            self.p._on_position_changed(self.pos)
            self.settle()

    def assert_budget(self) -> None:
        times = [t for t, _k, _kw in self.client.writes]
        for i, t in enumerate(times):
            inside = [u for u in times[i:] if u < t + discord_rpc.PUSH_WINDOW_S]
            self.assertLessEqual(len(inside), discord_rpc.PUSH_BUDGET,
                                 f"over budget from t={t}")


class LyricTests(_Case):
    def test_fast_lines_are_never_skipped(self) -> None:
        # a line a second for 30 s: the old 4.5 s spacing lost most of them
        # (from 5 s in: a song's start spends two writes on the track and
        # on play, as it always has)
        lines = [f"line {n}" for n in range(30)]
        self.play()
        self.p.set_lyric_timeline(([5.0 + n for n in range(30)], lines))
        self.listen(36)
        shown = " / ".join(s.removeprefix("♪ ") for s in self.client.states())
        for line in lines:
            self.assertIn(line, shown)
        self.assert_budget()

    def test_slow_lines_go_one_at_a_time(self) -> None:
        # past the first 20 s, so the start's own writes are out of the window
        times = [21.0, 27.0, 33.0, 39.0]
        self.play()
        self.p.set_lyric_timeline((times, ["one", "two", "three", "four"]))
        self.listen(41)
        lyric_states = [s for s in self.client.states() if s.startswith("♪")]
        self.assertEqual(lyric_states, ["♪ one", "♪ two", "♪ three", "♪ four"])

    def test_a_line_lands_ahead_of_its_timestamp(self) -> None:
        self.play()
        self.listen(4)
        self.p.set_lyric_timeline(([10.0], ["late line"]))
        self.listen(10)
        when = [t for t, _k, kw in self.client.writes
                if kw.get("state") == "♪ late line"][0]
        # 1000 + 4 s already played; the line's at song time 10
        self.assertLess(when - 1000.0, 10.0)
        self.assertGreater(when - 1000.0, 10.0 - 1.0)

    def test_a_gap_puts_the_artist_line_back(self) -> None:
        self.play()
        self.p.set_lyric_timeline(([0.0, 3.0, 12.0], ["sung", "", "again"]))
        self.listen(8)
        self.assertEqual(self.client.states()[-1].lower(), "radiohead · ok computer")

    def test_merged_text_fits_discords_field(self) -> None:
        self.play()
        long = ["x" * 60 + str(n) for n in range(10)]
        self.p.set_lyric_timeline(([n * 0.5 for n in range(10)], long))
        self.listen(6)
        for state in self.client.states():
            self.assertLessEqual(len(state), discord_rpc.STATE_MAX)


def _breaks(*spans):
    """A stand-in for ctx.lyrics.break_at over fixed (begin, end) spans."""
    def at(t: float):
        return next(((b, e) for b, e in spans if b <= t < e), None)
    return at


class BreakTests(_Case):
    """The lyrics tab's three dots for a break between lines, lighting up
    as the next line gets close (2026-11-09)."""

    STAGES = ["♪ " + d for d in discord_rpc.DOT_STAGES]

    def _break(self, end: float) -> list[str]:
        """a line at 21, a break from 23 to ``end``, the next line at
        ``end``: the lyric states the profile got, in order."""
        self.play()
        self.p.set_break_source(_breaks((0.0, 21.0), (23.0, end)))
        self.p.set_lyric_timeline(([21.0, end], ["one", "two"]))
        self.listen(end + 1.0)
        self.assert_budget()
        when = [t for t, _k, kw in self.client.writes if kw.get("state") == "♪ two"][0]
        self.assertLess(when - 1000.0, end, "the line after the break came late")
        return [s for s in self.client.states() if s.startswith("♪")]

    def test_a_long_break_fills_one_dot_at_a_time(self) -> None:
        self.assertEqual(self._break(55.0), ["♪ one", *self.STAGES, "♪ two"])

    def test_a_medium_break_goes_from_one_to_all_three(self) -> None:
        self.assertEqual(self._break(38.0),
                         ["♪ one", self.STAGES[0], self.STAGES[2], "♪ two"])

    def test_a_break_with_room_for_one_write_shows_the_full_row(self) -> None:
        self.assertEqual(self._break(33.0), ["♪ one", self.STAGES[2], "♪ two"])

    def test_a_break_too_short_for_its_write_keeps_the_line(self) -> None:
        # right after a line the next write is 5 s off; a 7 s break would
        # spend it on dots and make the line after late, so nothing goes
        self.assertEqual(self._break(30.0), ["♪ one", "♪ two"])

    def test_a_short_break_is_not_worth_a_write(self) -> None:
        self.play()
        self.p.set_break_source(_breaks((23.0, 27.0)))
        self.p.set_lyric_timeline(([21.0, 27.0], ["one", "two"]))
        self.listen(28)
        self.assertFalse(set(self.STAGES) & set(self.client.states()))

    def test_the_intro_keeps_the_artist(self) -> None:
        self.play()
        self.p.set_break_source(_breaks((0.0, 21.0)))
        self.p.set_lyric_timeline(([21.0], ["one"]))
        self.listen(15)
        self.assertFalse(set(self.STAGES) & set(self.client.states()))
        self.assertEqual(self.client.states()[-1].lower(), "radiohead · ok computer")

    def test_a_pause_in_a_break_doesnt_skip_ahead(self) -> None:
        # a write that isn't the dots' own (pause, then play) keeps them
        self.play()
        self.p.set_break_source(_breaks((0.0, 21.0), (23.0, 55.0)))
        self.p.set_lyric_timeline(([21.0, 55.0], ["one", "two"]))
        self.listen(25)
        self.p._on_state_changed(PlayState.PAUSED)
        self.listen(0.5)
        self.p._on_state_changed(PlayState.PLAYING)
        self.listen(31)
        lyric = [s for s in self.client.states() if s.startswith("♪")]
        stages = [s for s in lyric if s in self.STAGES]
        self.assertEqual(stages, sorted(stages, key=self.STAGES.index))
        self.assertEqual(lyric[-1], "♪ two")
        self.assert_budget()

    def test_no_break_source_no_dots(self) -> None:
        # tide 3.2.0 and older: the plugin works as it did
        self.play()
        self.p.set_lyric_timeline(([21.0, 40.0], ["one", "two"]))
        self.listen(30)
        self.assertEqual(self.client.states()[-1], "♪ one")


class BudgetTests(_Case):
    def test_pause_still_lands_while_lyrics_are_dense(self) -> None:
        self.play()
        self.p.set_lyric_timeline(([n * 0.7 for n in range(60)],
                                   [f"l{n}" for n in range(60)]))
        self.listen(9)
        self.p._on_state_changed(PlayState.PAUSED)
        paused_at = self.clock.now
        self.listen(5)
        clears = [t for t, kind, _kw in self.client.writes if kind == "clear"]
        self.assertTrue(clears)
        # the reserved write: no waiting out a 20 s window
        self.assertLess(clears[0] - paused_at, discord_rpc.MIN_PUSH_INTERVAL_S + 0.1)
        self.assert_budget()

    def test_skipping_fast_never_breaks_the_budget(self) -> None:
        self.play()
        for _ in range(12):
            self.p._on_current_changed(_track())
            self.p._on_state_changed(PlayState.PLAYING)
            self.listen(0.5)
        self.listen(25)
        self.assert_budget()
        self.assertEqual(self.client.writes[-1][2].get("details").lower(), "let down")


class ShapeTests(_Case):
    def _last(self) -> dict:
        return [kw for _t, kind, kw in self.client.writes if kind == "update"][-1]

    def test_member_list_shows_the_song(self) -> None:
        self.play()
        self.assertEqual(self._last()["status_display_type"],
                         discord_ipc.STATUS_DETAILS)
        self.p.set_options(status_display="app")
        self.listen(3)
        self.assertNotIn("status_display_type", self._last())

    def test_links_and_button(self) -> None:
        self.play(_track(artists=[{"name": "Radiohead", "id": "UC123"}],
                         album={"name": "OK Computer", "id": "MPREb_9"}))
        kw = self._last()
        self.assertEqual(kw["details_url"], "https://music.youtube.com/watch?v=vid1")
        self.assertEqual(kw["state_url"], "https://music.youtube.com/channel/UC123")
        self.assertEqual(kw["large_url"], "https://music.youtube.com/browse/MPREb_9")
        self.assertEqual(kw["buttons"][0]["url"], kw["details_url"])
        self.assertLessEqual(len(kw["buttons"][0]["label"]), 32)

    def test_no_artist_link_on_a_lyric_line(self) -> None:
        self.play(_track(artists=[{"name": "Radiohead", "id": "UC123"}]))
        self.p.set_lyric_timeline(([0.0], ["a line"]))
        self.listen(3)
        self.assertEqual(self._last()["state"], "♪ a line")
        self.assertNotIn("state_url", self._last())

    def test_local_files_get_no_links(self) -> None:
        self.play(_track(source="local"))
        kw = self._last()
        for key in ("details_url", "state_url", "large_url", "buttons"):
            self.assertNotIn(key, kw)

    def test_soundcloud_links_its_permalink(self) -> None:
        self.play(_track(source="soundcloud"))
        self.assertEqual(self._last()["details_url"], "https://soundcloud.com/a/b")

    def test_links_can_be_switched_off(self) -> None:
        self.p.set_options(links=False)
        self.play()
        self.assertNotIn("buttons", self._last())


class PrivacyTests(_Case):
    def test_hiding_clears_and_stays_quiet(self) -> None:
        self.play()
        self.p.set_lyric_timeline(([n * 1.0 for n in range(20)],
                                   [f"l{n}" for n in range(20)]))
        self.listen(3)
        self.p.set_hidden(True)
        self.listen(3)
        before = len(self.client.writes)
        self.assertEqual(self.client.writes[-1][1], "clear")
        self.listen(15)
        self.p._on_current_changed(_track())
        self.listen(3)
        self.assertEqual(len(self.client.writes), before)

    def test_unhiding_brings_it_back(self) -> None:
        self.play()
        self.p.set_hidden(True)
        self.listen(3)
        self.p.set_hidden(False)
        self.listen(3)
        self.assertEqual(self.client.writes[-1][1], "update")

    def test_local_files_can_stay_private(self) -> None:
        self.p.set_options(hide_local=True)
        self.play(_track(source="local"))
        self.listen(3)
        self.assertEqual([k for _t, k, _kw in self.client.writes], [])
        self.p._on_current_changed(_track())
        self.p._on_state_changed(PlayState.PLAYING)
        self.listen(3)
        self.assertEqual(self.client.writes[-1][1], "update")

class CensorTests(_Case):
    def test_masks_whole_words_keeping_the_first_letter(self) -> None:
        c = discord_rpc.censor
        self.assertEqual(c("what the fuck"), "what the f***")
        self.assertEqual(c("Shit happens"), "S*** happens")
        self.assertEqual(c("SHIT"), "S***")
        self.assertEqual(c("fucking shitty bitches"), "f****** s***** b******")
        self.assertEqual(c("fuckin' right, fuckin\u2019 left"), "f*****' right, f*****\u2019 left")
        self.assertEqual(c("clean line"), "clean line")

    def test_leaves_words_that_only_contain_one(self) -> None:
        c = discord_rpc.censor
        for text in ("Scunthorpe", "Dickens and Hancock", "a classic assassin",
                     "shiitake", "peacock feathers"):
            self.assertEqual(c(text), text)

    def test_length_is_unchanged(self) -> None:
        text = "motherfucker, you bullshit bitch"
        self.assertEqual(len(discord_rpc.censor(text)), len(text))

    def _lyric_states(self, **opts) -> list[str]:
        self.p.set_options(**opts)
        self.play()
        self.p.set_lyric_timeline(([21.0, 21.5, 40.0], ["oh shit", "damn fucking right", "clean"]))
        self.listen(42)
        return [s for s in self.client.states() if s.startswith("\u266a")]

    def test_setting_on_masks_the_lyric_even_when_merged(self) -> None:
        states = self._lyric_states(censor=True)
        shown = " / ".join(s.removeprefix("\u266a ") for s in states)
        self.assertIn("oh s***", shown)
        self.assertIn("damn f****** right", shown)
        self.assertNotIn("shit", shown)
        self.assertNotIn("fuck", shown)

    def test_setting_off_sends_the_lyric_as_sung(self) -> None:
        states = self._lyric_states(censor=False)
        shown = " / ".join(s.removeprefix("\u266a ") for s in states)
        self.assertIn("oh shit", shown)
        self.assertIn("damn fucking right", shown)

    def test_song_title_is_not_censored(self) -> None:
        self.p.set_options(censor=True)
        self.play(dataclasses.replace(_track(), title="Shit Show"))
        self.assertIn("Shit Show", self.client.writes[-1][2].get("details", ""))





# ---------------------------------------------------------------------------
# presence inside tide: the application id, a whole run against a fake
# Discord endpoint, the tray switch, the old plugin
# ---------------------------------------------------------------------------

import tempfile  # noqa: E402
from pathlib import Path  # noqa: E402
from unittest import mock  # noqa: E402

from PySide6.QtCore import QObject, QCoreApplication, Signal  # noqa: E402

from discord_fake import FakeDiscord  # noqa: E402
from tide import plugin_migrate, settings as settings_module  # noqa: E402
from tide.settings import Settings  # noqa: E402

MADE_UP_ID = "1111111111111111111"
OWN_ID = "2222222222222222222"


def _no_env_id():
    return mock.patch.dict(os.environ, {"DISCORD_APP_ID": ""})


class AppIdTests(unittest.TestCase):
    def test_the_shipped_id_is_a_single_constant(self) -> None:
        # the one thing that has to be filled in before a release
        self.assertIsInstance(discord_rpc.TIDE_APP_ID, str)
        with _no_env_id(), mock.patch.object(discord_rpc, "TIDE_APP_ID", MADE_UP_ID):
            self.assertEqual(discord_rpc.resolve_app_id(""), MADE_UP_ID)

    def test_your_own_id_wins_when_it_looks_like_one(self) -> None:
        with _no_env_id(), mock.patch.object(discord_rpc, "TIDE_APP_ID", MADE_UP_ID):
            self.assertEqual(discord_rpc.resolve_app_id(f"  {OWN_ID} "), OWN_ID)

    def test_something_that_is_not_an_id_is_ignored(self) -> None:
        with _no_env_id(), mock.patch.object(discord_rpc, "TIDE_APP_ID", MADE_UP_ID):
            for junk in ("my app", "123", "12345678901234567x", "https://discord.com/x"):
                self.assertEqual(discord_rpc.resolve_app_id(junk), MADE_UP_ID, junk)

    def test_the_environment_beats_both(self) -> None:
        with mock.patch.dict(os.environ, {"DISCORD_APP_ID": "3333333333333333333"}), \
                mock.patch.object(discord_rpc, "TIDE_APP_ID", MADE_UP_ID):
            self.assertEqual(discord_rpc.resolve_app_id(OWN_ID), "3333333333333333333")


class _FakePlayer(QObject):
    state_changed = Signal(object)
    position_changed = Signal(float)
    duration_changed = Signal(float)
    speed_changed = Signal(float)
    ended = Signal()
    state = None


class _FakeQueue(QObject):
    current_changed = Signal(object)
    current = None


class _Tray:
    def __init__(self) -> None:
        self.actions = []

    def add_plugin_action(self, a) -> None:
        self.actions.append(a)

    def remove_plugin_action(self, a) -> None:
        self.actions.remove(a)


def _pump() -> None:
    QCoreApplication.processEvents()


class RunTests(unittest.TestCase):
    """tide with no plugins, a made-up application id, and a fake Discord."""

    def setUp(self) -> None:
        _app()
        self.fake = FakeDiscord()
        self.addCleanup(self.fake.close)
        # the only endpoint any client in this test can see is the fake's
        p = mock.patch.object(discord_ipc, "endpoint_paths", self.fake.paths)
        p.start()
        self.addCleanup(p.stop)
        for name, value in (("TIDE_APP_ID", MADE_UP_ID), ("TRACK_SETTLE_S", 0.0),
                            ("MIN_PUSH_INTERVAL_S", 0.0)):
            m = mock.patch.object(discord_rpc, name, value)
            m.start()
            self.addCleanup(m.stop)
        e = mock.patch.dict(os.environ, {"DISCORD_APP_ID": ""})
        e.start()
        self.addCleanup(e.stop)
        self.saved: list = []
        sv = mock.patch.object(settings_module, "save_fields",
                               lambda s, *names: self.saved.append(names))
        sv.start()
        self.addCleanup(sv.stop)

        self.player, self.queue, self.tray = _FakePlayer(), _FakeQueue(), _Tray()
        self.settings = Settings()
        self.window = SimpleNamespace(_tray=self.tray, _settings=self.settings, api=None,
                                      _current=None)
        self.svc = discord_rpc.DiscordService(self.window, self.player, self.queue)
        self.addCleanup(self.svc.shutdown)
        # quick reconnects, and the client sees the fake only
        self.svc.presence._make_client = lambda app_id: discord_ipc.IpcClient(
            app_id, on_state=self.svc.presence._link.emit,
            on_fatal=self.svc.presence._refused.emit, retry_s=0.05, watch_s=0.05)

    def until(self, pred, timeout=5.0) -> bool:
        return self.fake.wait(pred, timeout, pump=_pump)

    def playing(self) -> bool:
        """the song is on the profile with its clock (the write after audio started)"""
        acts = self.fake.activities()
        return bool(acts) and acts[-1] is not None and "timestamps" in acts[-1]

    def listen(self, title="Let Down") -> None:
        track = Track(video_id="vid1", title=title, artists="Radiohead", album="OK Computer",
                      duration_seconds=300, source="ytmusic")
        self.queue.current = track
        self.queue.current_changed.emit(track)
        self.player.duration_changed.emit(300.0)
        self.player.state = "playing"
        self.player.state_changed.emit("playing")

    def test_a_plain_tide_publishes_the_playing_song(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.assertEqual(self.fake.received[0][1]["client_id"], MADE_UP_ID)
        self.listen()
        self.assertTrue(self.until(self.playing))
        act = self.fake.activities()[-1]
        self.assertEqual(act["details"].lower(), "let down")
        self.assertEqual(act["state"].lower(), "radiohead · ok computer")
        self.assertEqual(act["type"], 2)
        self.assertEqual(act["details_url"], "https://music.youtube.com/watch?v=vid1")
        self.assertIn("start", act["timestamps"])

    def test_pausing_clears_it(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        self.player.state = "paused"
        self.player.state_changed.emit("paused")
        self.assertTrue(self.until(lambda: self.fake.activities()[-1] is None))

    def test_quitting_clears_it(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        self.svc.shutdown()
        self.assertIsNone(self.fake.activities()[-1])

    def test_turning_it_on_mid_song_shows_that_song(self) -> None:
        self.fake.start()
        self.listen()                        # playing, presence off
        self.svc.apply(self.settings)
        self.fake.wait(lambda: False, 0.2, pump=_pump)
        self.assertEqual(self.fake.received, [], "off means nothing is sent, not even a handshake")
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(self.playing))
        self.assertEqual(self.fake.activities()[-1]["details"].lower(), "let down")

    def test_it_follows_discord_restarting(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        before = len(self.fake.activities())
        self.fake.drop()
        self.assertTrue(self.until(lambda: not self.svc.presence.connected))
        self.fake.start()
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        # what is playing goes back up without a skip
        self.assertTrue(self.until(lambda: len(self.fake.activities()) > before and self.playing()))
        self.assertEqual(self.fake.activities()[-1]["details"].lower(), "let down")

    def test_discord_not_running_is_silent(self) -> None:
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.listen()
        self.fake.wait(lambda: False, 0.3, pump=_pump)
        self.assertFalse(self.svc.presence.connected)
        self.assertTrue(self.svc.presence.enabled)

    def test_no_application_id_means_off(self) -> None:
        self.fake.start()
        made = []
        self.svc.presence._make_client = lambda app_id: made.append(app_id)
        self.settings.discord_enabled = True
        with mock.patch.object(discord_rpc, "TIDE_APP_ID", ""):
            self.svc.apply(self.settings)
            self.listen()
        self.fake.wait(lambda: False, 0.2, pump=_pump)
        self.assertEqual(made, [])
        self.assertFalse(self.svc.presence.enabled)
        self.assertEqual(self.fake.received, [])

    def test_your_own_id_is_the_one_used(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.settings.discord_app_id = OWN_ID
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.fake.received))
        self.assertEqual(self.fake.received[0][1]["client_id"], OWN_ID)

    def test_switching_off_clears_and_disconnects(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        self.settings.discord_enabled = False
        self.svc.apply(self.settings)
        self.assertIsNone(self.fake.activities()[-1])
        self.assertFalse(self.svc.presence.connected)

    def test_the_hide_switches_still_work(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.settings.discord_links = False
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        self.assertNotIn("buttons", self.fake.activities()[-1])
        self.settings.discord_hidden = True
        self.svc.apply(self.settings)
        self.assertTrue(self.until(lambda: self.fake.activities()[-1] is None))

    def test_the_tray_switch_hides_and_is_saved(self) -> None:
        self.fake.start()
        self.settings.discord_enabled = True
        self.svc.apply(self.settings)
        self.assertEqual([a.text() for a in self.tray.actions], ["hide from discord"])
        self.assertTrue(self.until(lambda: self.svc.presence.connected))
        self.listen()
        self.assertTrue(self.until(self.playing))
        self.tray.actions[0].setChecked(True)
        self.assertTrue(self.settings.discord_hidden)
        self.assertEqual(self.saved, [("discord_hidden",)])
        self.assertTrue(self.until(lambda: self.fake.activities()[-1] is None))

    def test_no_tray_item_for_someone_not_using_presence(self) -> None:
        self.svc.apply(self.settings)
        self.assertFalse(self.tray.actions[0].isVisible() if self.tray.actions else False)


class PluginCoexistenceTests(unittest.TestCase):
    """the old store plugin never starts: core wins, so they can't both publish"""

    def test_the_plugin_is_listed_but_does_not_start(self) -> None:
        from tide.plugin_host import PluginHost
        _app()
        tmp = Path(tempfile.mkdtemp(prefix="tide-discord-plugin-"))
        folder = tmp / "store" / "discord"
        folder.mkdir(parents=True)
        (folder / "plugin.toml").write_text(
            '[plugin]\nslug = "discord"\nname = "discord presence"\ndescription = "d"\n'
            'version = "1.2.1"\napi = 1\nentry = "plugin:Discord"\n')
        started = tmp / "started"
        (folder / "plugin.py").write_text(
            f"class Discord:\n    def start(self, ctx):\n        open({str(started)!r}, 'w').write('x')\n"
            "    def stop(self):\n        pass\n")
        host = PluginHost(None, _FakePlayer(), _FakeQueue(), roots=[(tmp / "store", "store")],
                          state_file=tmp / "p.toml", settings_dir=tmp / "s",
                          stamp=tmp / "stamp", data_dir=tmp / "d")
        self.addCleanup(host.shutdown)
        host.start_enabled()
        rec = host.record("discord")
        self.assertIsNotNone(rec)
        self.assertFalse(rec.running)
        self.assertFalse(started.exists())
        self.assertIn("tide does discord presence itself", rec.status)
        self.assertFalse(host.set_enabled("discord", True))
        self.assertFalse(started.exists())


class AdoptPluginTests(unittest.TestCase):
    """someone with the old plugin set up keeps it, as core settings, once"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="tide-discord-adopt-"))
        self.sdir = self.tmp / "plugin-settings"
        self.sdir.mkdir()
        self.stamp = self.tmp / "stamp"

    def adopt(self, s):
        return plugin_migrate.adopt_discord_plugin(s, self.sdir, self.stamp)

    def test_their_setup_becomes_core_settings(self) -> None:
        (self.sdir / "discord.toml").write_text(
            f'app_id = "{OWN_ID}"\nlyrics = true\nhidden = true\nactivity_type = "playing"\n')
        s = Settings()
        changed = self.adopt(s)
        self.assertTrue(s.discord_enabled)
        self.assertEqual(s.discord_app_id, OWN_ID)
        self.assertTrue(s.discord_lyrics_enabled)
        self.assertTrue(s.discord_hidden)
        self.assertEqual(s.discord_activity_type, "playing")
        self.assertIn("discord_enabled", changed)

    def test_only_once(self) -> None:
        (self.sdir / "discord.toml").write_text(f'app_id = "{OWN_ID}"\n')
        self.adopt(Settings())
        again = Settings()
        self.assertEqual(self.adopt(again), [])
        self.assertFalse(again.discord_enabled)

    def test_no_id_in_the_plugin_means_nothing_to_carry(self) -> None:
        (self.sdir / "discord.toml").write_text('lyrics = true\n')
        s = Settings()
        self.assertEqual(self.adopt(s), [])
        self.assertFalse(s.discord_enabled)

    def test_core_settings_already_set_are_left_alone(self) -> None:
        (self.sdir / "discord.toml").write_text(f'app_id = "{OWN_ID}"\n')
        s = Settings()
        s.discord_app_id = "4444444444444444444"
        self.assertEqual(self.adopt(s), [])
        self.assertEqual(s.discord_app_id, "4444444444444444444")

    def test_a_wrong_typed_value_is_skipped(self) -> None:
        (self.sdir / "discord.toml").write_text(f'app_id = "{OWN_ID}"\nlyrics = "yes"\n')
        s = Settings()
        self.adopt(s)
        self.assertFalse(s.discord_lyrics_enabled)

    def test_nothing_in_the_plugin_folder_is_fine(self) -> None:
        self.assertEqual(self.adopt(Settings()), [])


class SettingsTests(unittest.TestCase):
    def test_presence_is_off_until_chosen(self) -> None:
        s = Settings()
        self.assertFalse(s.discord_enabled)
        self.assertEqual(s.discord_app_id, "")

    def test_every_switch_has_a_row_in_settings(self) -> None:
        from tide.ui import settings_schema
        keys = {d.key for d in settings_schema.REGISTRY}
        for name in discord_rpc._OPTION_FIELDS:
            self.assertIn(name, keys)
        for name in ("discord_enabled", "discord_app_id", "discord_lyrics_enabled"):
            self.assertIn(name, keys)

    def test_the_rows_apply_live(self) -> None:
        from tide.ui import settings_schema
        from tide.ui.window import MainWindow
        self.assertIn("apply_discord_setting", MainWindow.LIVE_APPLY_ORDER)
        for d in settings_schema.REGISTRY:
            if d.key.startswith("discord_"):
                self.assertEqual(d.live, "apply_discord_setting", d.key)


if __name__ == "__main__":
    unittest.main()
