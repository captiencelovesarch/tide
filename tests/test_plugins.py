"""The plugin host (plugin_host.py): manifests, discovery, on/off without a
restart, undo by construction, settings that only exist if declared, safe
mode, and error counting.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/
"""
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from tide import plugin_api, plugin_host
from tide.plugin_host import (
    ManifestError, PluginHost, PluginSettings, discover, parse_manifest,
)
from tide.sources.base import Track

_app = QApplication.instance() or QApplication([])


def _pump() -> None:
    for _ in range(3):
        _app.processEvents()


MANIFEST = """
[plugin]
slug = "{slug}"
name = "{name}"
description = "a test plugin"
version = "1.0.0"
api = {api}
entry = "plugin:Thing"
requires = {requires}
uses = ["playback"]
default = {default}

[[setting]]
key = "greeting"
label = "greeting"
kind = "str"
default = "hi"

[[setting]]
key = "loud"
label = "loud"
kind = "bool"
default = false

[[setting]]
key = "mode"
label = "mode"
kind = "choice"
choices = [["a", "first"], ["b", "second"]]
default = "a"
"""

# records what happens to it in a module-level list the test can read
CODE = """
import sys
EVENTS = sys.modules["tests_plugin_events"]

class Thing:
    def start(self, ctx):
        EVENTS.append(("start", ctx.slug, ctx.settings["greeting"]))
        self.ctx = ctx
        ctx.playback.track_changed.connect(self.on_track)
        ctx.settings_changed.connect(lambda keys: EVENTS.append(("settings", sorted(keys))))
        {start_extra}

    def on_track(self, track):
        EVENTS.append(("track", track.title if track else None))
        {on_track_extra}

    def stop(self):
        EVENTS.append(("stop", self.ctx.slug))
"""


class FakePlayer(QObject):
    state_changed = Signal(object)
    position_changed = Signal(float)
    duration_changed = Signal(float)
    speed_changed = Signal(float)
    ended = Signal()

    def __init__(self):
        super().__init__()
        self.state = None
        self.duration = 0.0
        self.seeks = []

    def seek(self, s):
        self.seeks.append(s)


class FakeQueue(QObject):
    current_changed = Signal(object)

    def __init__(self):
        super().__init__()
        self.current = None

    def tracks(self):
        return []

    def current_index(self):
        return -1


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tide-plugins-"))
        self.user = self.tmp / "user"
        self.store_root = self.tmp / "store"
        self.user.mkdir()
        self.store_root.mkdir()
        self.events = []
        sys.modules["tests_plugin_events"] = self.events
        self.player, self.queue = FakePlayer(), FakeQueue()

    def tearDown(self):
        sys.modules.pop("tests_plugin_events", None)

    def write(self, slug, *, root=None, name=None, api=1, requires="[]", default="false",
              start_extra="pass", on_track_extra="pass", code=None):
        folder = (root or self.user) / slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "plugin.toml").write_text(MANIFEST.format(
            slug=slug, name=name or slug, api=api, requires=requires, default=default))
        (folder / "plugin.py").write_text(code or textwrap.dedent(CODE).format(
            start_extra=start_extra, on_track_extra=on_track_extra))
        return folder

    def host(self, **kw):
        h = PluginHost(None, self.player, self.queue,
                       roots=[(self.store_root, "store"), (self.user, "yours")],
                       state_file=self.tmp / "plugins.toml",
                       settings_dir=self.tmp / "plugin-settings",
                       stamp=self.tmp / "plugin-starting", data_dir=self.tmp / "data", **kw)
        self.addCleanup(h.shutdown)
        return h


class ManifestTests(Base):
    def test_parses(self):
        m = parse_manifest(self.write("good-one"), "yours")
        self.assertEqual(m.slug, "good-one")
        self.assertEqual(m.ident, "good_one")
        self.assertEqual([s.key for s in m.settings], ["greeting", "loud", "mode"])
        self.assertEqual(m.settings[2].choices, (("a", "first"), ("b", "second")))

    def test_rejects(self):
        cases = {
            "no plugin table": "x = 1\n",
            "bad slug": '[plugin]\nslug = "Bad Slug"\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\n',
            "bad entry": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="nope"\n',
            "no api": '[plugin]\nname="n"\ndescription="d"\nversion="1"\nentry="p:C"\n',
            "unknown uses": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\nuses=["rockets"]\n',
            "bad kind": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\n'
                        '[[setting]]\nkey="k"\nlabel="l"\nkind="slider"\n',
            "default type": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\n'
                            '[[setting]]\nkey="k"\nlabel="l"\nkind="int"\ndefault="3"\n',
            "choice default": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\n'
                              '[[setting]]\nkey="k"\nlabel="l"\nkind="choice"\nchoices=["x"]\ndefault="y"\n',
            "no label": '[plugin]\nname="n"\ndescription="d"\nversion="1"\napi=1\nentry="p:C"\n'
                        '[[setting]]\nkey="k"\nkind="bool"\ndefault=true\n',
        }
        for why, text in cases.items():
            folder = self.tmp / why.replace(" ", "-")
            folder.mkdir()
            (folder / "plugin.toml").write_text(text)
            with self.subTest(why), self.assertRaises(ManifestError):
                parse_manifest(folder, "yours")

    def test_a_default_line_switches_nothing_on(self):
        # tide 2.x let its own bundled plugins say default = true; tide 3
        # has none, and a folder you drop in always starts off
        self.write("mine", default="true")
        self.assertFalse(self.host().is_enabled("mine"))

    def test_later_root_overrides(self):
        self.write("same", root=self.store_root, name="store one")
        self.write("same", name="my one")
        found = discover([(self.store_root, "store"), (self.user, "yours")])
        self.assertEqual(found.manifests["same"].name, "my one")
        self.assertEqual(found.overrides["same"], "store")

    def test_broken_ones_are_listed_not_fatal(self):
        (self.user / "broken").mkdir()
        (self.user / "broken" / "plugin.toml").write_text("not toml [")
        self.write("fine")
        found = discover([(self.user, "yours")])
        self.assertIn("fine", found.manifests)
        self.assertEqual(len(found.broken), 1)


class LifecycleTests(Base):
    def test_user_plugins_start_off(self):
        self.write("mine")
        h = self.host()
        h.start_enabled()
        self.assertFalse(h.is_enabled("mine"))
        self.assertEqual(self.events, [])

    def test_a_store_plugin_starts_on(self):
        self.write("ours", root=self.store_root)
        h = self.host()
        h.start_enabled()
        self.assertEqual(self.events, [("start", "ours", "hi")])
        self.assertEqual(h.record("ours").status, "on")

    def test_switch_on_and_off_live_and_undo(self):
        self.write("mine")
        h = self.host()
        self.assertTrue(h.set_enabled("mine", True))
        self.queue.current_changed.emit(Track("v1", "song one", "artist"))
        _pump()
        h.set_enabled("mine", False)
        # after switching off, core signals must not reach it any more
        self.queue.current_changed.emit(Track("v2", "song two", "artist"))
        _pump()
        self.assertEqual(self.events, [("start", "mine", "hi"), ("track", "song one"),
                                       ("stop", "mine")])
        self.assertNotIn("tide_plugins.mine.plugin", sys.modules)
        # and the switch is saved
        self.assertFalse(self.host().is_enabled("mine"))

    def test_on_state_survives_restart(self):
        self.write("mine")
        self.host().set_enabled("mine", True)
        self.events.clear()
        h2 = self.host()
        h2.start_enabled()
        self.assertEqual(self.events, [("start", "mine", "hi")])

    def test_missing_requirement_blocks(self):
        self.write("needy", requires='["definitely_not_a_module_xyz"]')
        h = self.host()
        self.assertFalse(h.set_enabled("needy", True))
        self.assertEqual(h.record("needy").status, "needs definitely_not_a_module_xyz")
        self.assertFalse(h.is_enabled("needy"))

    def test_other_api_blocks(self):
        self.write("future", api=99)
        h = self.host()
        self.assertFalse(h.set_enabled("future", True))
        self.assertEqual(h.record("future").status, "built for a different tide")

    def test_crash_in_start_is_contained(self):
        self.write("boom", start_extra="raise RuntimeError('nope')")
        h = self.host()
        notices = []
        h.notice.connect(notices.append)
        self.assertFalse(h.set_enabled("boom", True))
        rec = h.record("boom")
        self.assertFalse(rec.running)
        self.assertTrue(rec.status.startswith("crashed: nope"))
        self.assertEqual(len(notices), 1)
        self.assertFalse((self.tmp / "plugin-starting").exists())

    def test_reload_picks_up_new_code(self):
        folder = self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        (folder / "plugin.py").write_text(textwrap.dedent(CODE).format(
            start_extra="EVENTS.append(('v2',))", on_track_extra="pass"))
        self.assertTrue(h.reload("mine"))
        self.assertIn(("v2",), self.events)


class SafeModeTests(Base):
    def test_stamp_switches_the_crasher_off(self):
        self.write("crasher")
        self.write("innocent")
        h = self.host()
        h.set_enabled("crasher", True)
        h.set_enabled("innocent", True)
        h.shutdown()
        # what a native crash during crasher's start would leave behind
        (self.tmp / "plugin-starting").write_text("crasher")
        self.events.clear()
        h2 = self.host()
        notices = []
        h2.notice.connect(notices.append)
        h2.start_enabled()
        self.assertFalse(h2.is_enabled("crasher"))
        self.assertEqual(self.events, [("start", "innocent", "hi")])
        self.assertIn("crashed tide last time", notices[0])
        self.assertFalse((self.tmp / "plugin-starting").exists())


class ErrorTests(Base):
    def test_repeated_errors_switch_it_off(self):
        self.write("flaky", on_track_extra="raise ValueError('bad track')")
        h = self.host()
        h.install_hooks()
        h.set_enabled("flaky", True)
        notices = []
        h.notice.connect(notices.append)
        for i in range(plugin_host.ERROR_LIMIT):
            # a raising slot goes to sys.excepthook, which the host owns
            try:
                self.events.clear()
                h.record("flaky").instance.on_track(None)
            except ValueError:
                h._attribute(*sys.exc_info())
        _pump()
        self.assertFalse(h.record("flaky").running)
        self.assertEqual(h.record("flaky").status, "off: it kept failing")
        self.assertIn("kept failing", notices[0])
        # each one, with where it came from, for after the fact
        logged = h.error_log("flaky").read_text()
        self.assertEqual(logged.count("Traceback"), plugin_host.ERROR_LIMIT)
        self.assertIn("on_track", logged)

    def test_errors_elsewhere_pass_through(self):
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        try:
            raise KeyError("not a plugin's")
        except KeyError:
            self.assertFalse(h._attribute(*sys.exc_info()))


class SettingsTests(Base):
    def test_defaults_set_and_persist(self):
        m = parse_manifest(self.write("mine"), "yours")
        path = self.tmp / "s.toml"
        s = PluginSettings(m, path)
        self.assertEqual(s["greeting"], "hi")
        self.assertTrue(s.set("greeting", "hello"))
        self.assertFalse(s.set("greeting", "hello"))
        self.assertEqual(PluginSettings(m, path)["greeting"], "hello")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_undeclared_and_bad_values(self):
        s = PluginSettings(parse_manifest(self.write("mine"), "yours"), self.tmp / "s.toml")
        with self.assertRaises(KeyError):
            s["secret_thing"]
        with self.assertRaises(KeyError):
            s.set("secret_thing", 1)
        with self.assertRaises(ValueError):
            s.set("loud", "yes")
        with self.assertRaises(ValueError):
            s.set("mode", "c")

    def test_garbage_on_disk_falls_back(self):
        m = parse_manifest(self.write("mine"), "yours")
        path = self.tmp / "s.toml"
        path.write_text('greeting = 3\nloud = true\nmode = "zzz"\nstray = 1\n')
        s = PluginSettings(m, path)
        self.assertEqual((s["greeting"], s["loud"], s["mode"]), ("hi", True, "a"))

    def test_apply_settings_reaches_the_plugin(self):
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        h.apply_settings("mine", {"loud"})
        _pump()
        self.assertIn(("settings", ["loud"]), self.events)


class CtxTests(Base):
    def test_playback_controls_reach_tide(self):
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        ctx = h.record("mine").ctx
        ctx.playback.seek(12.5)
        self.assertEqual(self.player.seeks, [12.5])
        self.player.position_changed.emit(3.0)
        self.assertEqual(ctx.playback.position(), 3.0)

    def test_tray_action_comes_and_goes(self):
        from types import SimpleNamespace
        tray = SimpleNamespace(actions=[])
        tray.add_plugin_action = tray.actions.append
        tray.remove_plugin_action = tray.actions.remove
        self.write("mine")
        h = PluginHost(SimpleNamespace(_tray=tray), self.player, self.queue,
                       roots=[(self.user, "yours")], state_file=self.tmp / "plugins.toml",
                       settings_dir=self.tmp / "plugin-settings",
                       stamp=self.tmp / "plugin-starting", data_dir=self.tmp / "data")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        got = []
        item = h.record("mine").ctx.ui.add_tray_action("a thing", got.append, checkable=True)
        tray.actions[0].setChecked(True)
        item.set_checked(False)                 # the plugin's own change: no callback
        self.assertEqual(got, [True])
        h.set_enabled("mine", False)
        self.assertEqual(tray.actions, [])

    def test_sources_come_and_go_with_the_plugin(self):
        from types import SimpleNamespace
        from tide.sources import registry
        from tide.sources.base import NullSource
        from tide.settings import Settings

        class Fake(NullSource):
            def __init__(self, slug):
                self.slug = slug

        reg = registry()
        before_active = reg.active_slug
        self.addCleanup(lambda: (reg.unregister("fake-a"), reg.unregister("fake-b")))
        s = Settings()
        s.sources_enabled = {"fake-b": False}          # a switch from before
        s.active_source = "fake-a"
        self.write("mine")
        with __import__("unittest.mock").mock.patch("tide.settings.save_fields"):
            h = PluginHost(SimpleNamespace(_settings=s), self.player, self.queue,
                           roots=[(self.user, "yours")], state_file=self.tmp / "plugins.toml",
                           settings_dir=self.tmp / "plugin-settings",
                           stamp=self.tmp / "plugin-starting", data_dir=self.tmp / "data")
            self.addCleanup(h.shutdown)
            h.set_enabled("mine", True)
            ctx = h.record("mine").ctx
            listed = []
            reg.listing_changed.connect(lambda: listed.append(1))
            ctx.sources.register(Fake("fake-a"))
            ctx.sources.register(Fake("fake-b"))
        self.assertTrue(reg.is_enabled("fake-a"), "new: on")
        self.assertFalse(reg.is_enabled("fake-b"), "the old switch is kept")
        self.assertEqual(reg.active_slug, "fake-a", "your active source comes back")
        self.assertTrue(ctx.sources.is_on("fake-a"))
        h.set_enabled("mine", False)
        self.assertIsNone(reg.get("fake-a"))
        self.assertIsNone(reg.get("fake-b"))
        self.assertNotEqual(reg.active_slug, "fake-a")
        self.assertGreaterEqual(len(listed), 4)
        if reg.get(before_active) is not None:
            reg.set_active(before_active)

    def test_a_lyrics_toggle_comes_and_goes(self):
        from tide.sources.base import NullSource
        from tide.ui.lyrics import LyricsView
        import shiboken6
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        got = []
        handle = h.record("mine").ctx.ui.add_lyrics_toggle("a toggle", lambda on, t: got.append((on, t.title)))
        view = LyricsView(NullSource())
        self.addCleanup(lambda: shiboken6.isValid(view) and shiboken6.delete(view))
        with __import__("unittest.mock").mock.patch.object(view, "_on_done", lambda *a: None), \
                __import__("unittest.mock").mock.patch("tide.ui.lyrics.QThread.start", lambda self: None):
            view.show_for(Track("v1", "a song", "artist"))
        btns = [b for _e, b in view._plugin_btns]
        self.assertEqual([b.text().strip("[]").lower() for b in btns], ["a toggle"])
        self.assertTrue(btns[0].isEnabled())
        btns[0].click()
        self.assertEqual(got, [(True, "a song")])
        handle.set_status("busy")
        self.assertEqual(view.plugin_status.text().lower(), "busy")
        h.set_enabled("mine", False)
        self.assertEqual(view._plugin_btns, [])

    def test_live_lyrics_for_a_window_of_the_plugins_own(self):
        from tide.lyric_words import Word, WordLine
        import shiboken6
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        ctx = h.record("mine").ctx
        view = ctx.lyrics.view(driven=True)
        self.addCleanup(lambda: shiboken6.isValid(view) and shiboken6.delete(view))
        view.resize(600, 400)
        self.assertIsNone(ctx.lyrics.words())
        h._on_lyric_sheet(([1.0, 5.0], ["one two", "three"]))
        # nobody timed the words: spread over their line
        self.assertEqual([w.text for w in ctx.lyrics.words()[0].words], ["one", "two"])
        self.assertEqual(view.lines(), 2)
        # asleep it costs nothing, and asks for nothing
        h._emit("position_changed", 5.5)
        self.assertEqual(view.lit_index(), -1)
        self.assertEqual(h._word_wants, set())
        view.wake(True)
        self.assertEqual(len(h._word_wants), 1)
        h._emit("position_changed", 5.5)
        self.assertEqual(view.lit_index(), 1)
        self.assertTrue(view.advance())
        # better timing lands: same lines, new words
        better = [WordLine(1.0, 2.0, "one two", (Word(1.0, 1.4, "one"), Word(1.4, 2.0, "two")), "source"),
                  WordLine(5.0, 6.0, "three", (Word(5.0, 6.0, "three"),), "source")]
        h._word_sheet = lambda: (better, [2.0, 6.0])
        h._emit("lyric_words_changed")
        self.assertIs(view._blocks[1].line, better[1])
        h.set_enabled("mine", False)
        self.assertEqual(h._word_wants, set())

    def test_the_tracker_asks_for_words_when_somebody_shows_them(self):
        from types import SimpleNamespace
        from unittest import mock
        from tide import lyric_timing
        from tide.lyric_tracker import LyricTracker
        from tide.lyric_words import line_sheet
        t = LyricTracker(None, None, None)
        t._enabled, t._video_id, t._track = True, "v1", Track("v1", "a song", "artist")
        timed = [(1.0, "one two"), (5.0, "three")]
        result = SimpleNamespace(has_timed=True, timed_lines=timed, line_ends=[])
        svc = SimpleNamespace(peek=mock.Mock(return_value=line_sheet(timed, [])),
                              sheet_for=mock.Mock(return_value=line_sheet(timed, [])))
        told = []
        t.sheet_changed.connect(lambda: told.append(1))
        with mock.patch.object(lyric_timing, "service", lambda: svc):
            t._on_fetched("v1", result)
            svc.sheet_for.assert_not_called()
            t.want_words(True)
            svc.sheet_for.assert_called_once()
        self.assertEqual(told, [1])
        self.assertEqual(len(t.word_sheet()[0]), 2)

    def test_no_plugins_run_starts_nothing(self):
        self.write("mine")
        h = self.host()
        h.paused_run = True
        self.assertFalse(h.set_enabled("mine", True))
        self.assertEqual(h.record("mine").status, "off for this run (tide --no-plugins)")
        self.assertEqual(self.events, [])

    def test_track_links(self):
        info = plugin_api.track_info(Track(
            "abc", "t", "a", extras={"artists": [{"name": "a", "id": "UC1"}],
                                     "album": {"name": "al", "id": "MP1"}}))
        self.assertEqual(info.artist_link, "https://music.youtube.com/channel/UC1")
        self.assertEqual(info.album_link, "https://music.youtube.com/browse/MP1")
        self.assertEqual(plugin_api.track_info(Track("x", "t", "a", source="local")).link, "")

    def test_track_info(self):
        info = plugin_api.track_info(Track("abc", "t", "a", album="al", duration_seconds=200,
                                           thumbnail="https://x/y.jpg"))
        self.assertEqual(info.link, "https://music.youtube.com/watch?v=abc")
        self.assertEqual(info.duration, 200)
        self.assertEqual(plugin_api.track_link("/home/me/song.flac", "local"), "")

    def test_jobs_come_back_on_gui_thread_and_stop_with_plugin(self):
        import threading
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        ctx = h.record("mine").ctx
        got = []
        main = threading.get_ident()
        ctx.jobs.run(lambda: threading.get_ident(),
                     on_done=lambda tid: got.append((tid != main, threading.get_ident() == main)))
        for _ in range(200):
            _pump()
            if got:
                break
        self.assertEqual(got, [(True, True)])


if __name__ == "__main__":
    unittest.main()


class MusicAndSpeedTests(Base):
    """ctx.music through a fake source, speed through the speed button."""

    def setUp(self):
        super().setUp()
        from tide.sources import registry
        from tide.sources.base import AlbumEntry, AlbumDetail, MusicSource, PlaylistDetail

        class Fake(MusicSource):
            slug = "fakesrc"
            def search_songs(self, q, limit=20):
                return [Track("s1", f"{q} one", "a"), Track("s2", f"{q} two", "b")]
            def resolve_stream(self, track):
                return None
            def search_albums(self, q, limit=20):
                return [AlbumEntry("al1", "album", "artist", "2001")]
            def get_album(self, bid):
                return AlbumDetail(bid, "album", tracks=[Track("t1", "track", "a")])
            def get_playlist(self, pid, limit=500):
                return PlaylistDetail(pid, "liked", tracks=[Track("l1", "liked one", "a")])

        reg = registry()
        self._prev_active = reg.active_slug
        reg.register(Fake())
        reg.set_active("fakesrc")
        self.addCleanup(lambda: reg.set_active(self._prev_active) if self._prev_active in
                        [s.slug for s in reg.all()] else None)

    def run_until(self, cond):
        for _ in range(300):
            _pump()
            if cond():
                return
        self.fail("timed out")

    def test_search_open_and_play(self):
        played = []

        class Win:
            _current = None
            _auto_radio_on_play = True
            def _play_now(self, t, seed_radio=False): played.append(("now", t.video_id, seed_radio))
            def _start_radio(self, t): played.append(("radio", t.video_id))
            def _queue_next(self, t): played.append(("next", t.video_id))
            def _play_all(self, ts): played.append(("all", [t.video_id for t in ts]))
        self.write("mine")
        h = PluginHost(Win(), self.player, self.queue,
                       roots=[(self.user, "yours")], state_file=self.tmp / "p.toml",
                       settings_dir=self.tmp / "s", stamp=self.tmp / "st")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        music = h.record("mine").ctx.music
        got = {}
        music.search("daft", "songs", lambda r: got.setdefault("songs", r))
        music.search("daft", "albums", lambda r: got.setdefault("albums", r))
        music.library("liked", lambda r: got.setdefault("liked", r))
        self.run_until(lambda: len(got) == 3)
        self.assertEqual([t.title for t in got["songs"]], ["daft one", "daft two"])
        self.assertEqual(got["albums"][0].subtitle, "artist, 2001")
        self.assertEqual(got["liked"][0].title, "liked one")
        music.open(got["albums"][0], lambda r: got.setdefault("album", r))
        self.run_until(lambda: "album" in got)
        music.play_now(got["songs"][1])
        music.play_now(got["songs"][1], radio=False)
        music.radio(got["songs"][0])
        music.play_next(got["songs"][0])
        music.play(got["songs"], start=1)
        # a song played on its own keeps going like tide's search does
        self.assertEqual(played, [("now", "s2", True), ("now", "s2", False), ("radio", "s1"),
                                  ("next", "s1"), ("all", ["s2", "s1"])])

    def test_speed_goes_through_the_button(self):
        class Btn:
            value = 1.0
            def speed(self): return self.value
            def set_speed(self, v): self.value = v
            def backend_supported(self): return True

        class Win:
            speed_btn = Btn()
        self.write("mine")
        h = PluginHost(Win(), self.player, self.queue, roots=[(self.user, "yours")],
                       state_file=self.tmp / "p.toml", settings_dir=self.tmp / "s",
                       stamp=self.tmp / "st")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        pb = h.record("mine").ctx.playback
        pb.set_speed(1.234)
        self.assertEqual(pb.speed(), 1.25)          # tide's 0.05 steps
        pb.set_speed(9)
        self.assertEqual(pb.speed(), 2.0)           # and its range
        self.assertTrue(pb.speed_supported())

    def test_speech_says_what_it_needs(self):
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        ok, why = h.record("mine").ctx.speech.available()
        if not ok:
            self.assertTrue(why.startswith("voice needs"))


class QueueTests(Base):
    """ctx.queue over tide's own Queue, not a stand-in: its tracks and
    current_index are properties, and calling them raised until tide 4."""

    def setUp(self):
        super().setUp()
        from tide.queue import Queue
        self.queue = Queue()
        self.queue.add_many([Track(f"v{i}", f"song {i}", "a") for i in range(5)])
        self.queue.set_current(1)
        calls = self.calls = []
        queue = self.queue

        class Win:
            _current = None
            def _play_track(self, t): calls.append(("play", t.video_id))
            def _queue_add(self, t): queue.add(t)
            def _on_radio_toggle(self):
                queue.disable_radio() if queue.radio_enabled else queue.enable_radio(None)
        self.write("mine")
        h = PluginHost(Win(), self.player, self.queue, roots=[(self.user, "yours")],
                       state_file=self.tmp / "p.toml", settings_dir=self.tmp / "s",
                       stamp=self.tmp / "st")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        self.ctx = h.record("mine").ctx

    def ids(self):
        return [t.id for t in self.ctx.queue.tracks()]

    def test_reads_jumps_and_edits(self):
        q = self.ctx.queue
        changes = []
        q.changed.connect(lambda: changes.append(1))
        self.assertEqual(self.ids(), ["v0", "v1", "v2", "v3", "v4"])
        self.assertEqual(q.current_index(), 1)
        q.remove(0)
        self.assertEqual((self.ids(), q.current_index()), (["v1", "v2", "v3", "v4"], 0))
        q.move(3, 1)
        self.assertEqual((self.ids(), q.current_index()), (["v1", "v4", "v2", "v3"], 0))
        q.add(plugin_api.track_info(Track("new", "new", "a")))
        self.assertEqual(self.ids()[-1], "new")
        self.assertEqual(len(changes), 3)
        q.play_at(2)
        self.assertEqual(self.calls, [("play", "v2")])
        q.remove(99)                                  # gone already: nothing happens
        q.move(0, 99)
        self.assertEqual(len(self.ids()), 5)
        q.clear()
        self.assertEqual((self.ids(), q.current_index()), ([], -1))

    def test_radio_says_when_it_changed(self):
        q = self.ctx.queue
        changes = []
        q.modes_changed.connect(lambda: changes.append(q.radio()))
        self.assertFalse(q.radio())
        q.set_radio(True)
        q.set_radio(True)
        self.assertEqual(changes, [True])
        q.set_radio(False)
        self.assertEqual(changes, [True, False])


class FxAndSleepTests(Base):
    def start(self, win):
        self.write("mine")
        h = PluginHost(win, self.player, self.queue, roots=[(self.user, "yours")],
                       state_file=self.tmp / "p.toml", settings_dir=self.tmp / "s",
                       stamp=self.tmp / "st")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        return h.record("mine").ctx

    def test_fx_moves_the_sound_page(self):
        from tide.ui.audio_fx_view import AudioFxView

        class Win:
            audio_fx_view = AudioFxView()
        view = Win.audio_fx_view
        fx = self.start(Win()).fx
        changes = []
        fx.changed.connect(lambda: changes.append(1))
        self.assertTrue(fx.available())
        self.assertFalse(fx.on())
        self.assertIn("slowed + reverb", fx.sounds())
        fx.pick("bass")
        self.assertEqual((fx.on(), fx.sound()), (True, ("bass", False)))
        self.assertTrue(view._master_box.isChecked())
        effects = {e.key: e for e in fx.effects()}
        self.assertTrue(effects["sub_bass"].on)
        self.assertAlmostEqual(effects["sub_bass"].amount, 0.4)
        self.assertIsNone(effects["mono"].amount)
        fx.set_effect("lofi", True)
        fx.set_amount("lofi", 0.8)
        self.assertEqual((view.state().lofi, round(view.state().lofi_amount, 2)), (True, 0.8))
        self.assertTrue(view._tiles["lofi"].is_on())
        self.assertEqual(fx.sound(), ("bass", True))          # a knob moved
        fx.set_amount("tremolo", 1.0)                         # 0.5 to 10 Hz on the page
        self.assertEqual(view.state().tremolo_speed, 10.0)
        fx.set_on(False)
        self.assertFalse(view.state().master_enabled)
        view.state().save_sound("mine")
        self.assertEqual(fx.sounds()[-1], "mine")
        self.assertGreaterEqual(len(changes), 5)

    def test_sleep_timer(self):
        calls = []

        class Win:
            _sleep_mode = None
            _sleep_deadline = None
            def _sleep_start(self, mode, minutes):
                calls.append((mode.value, minutes))
                self._sleep_mode = mode
                self._sleep_deadline = time.time() + minutes * 60 if minutes else None
            def _sleep_cancel(self, silent=False):
                self._sleep_mode = self._sleep_deadline = None
        sleep = self.start(Win()).sleep
        self.assertEqual(sleep.state(), ("off", 0.0))
        sleep.start("minutes", 30)
        mode, left = sleep.state()
        self.assertEqual(mode, "minutes")
        self.assertAlmostEqual(left, 1800, delta=5)
        sleep.start("song")
        self.assertEqual(sleep.state(), ("song", 0.0))
        sleep.cancel()
        self.assertEqual(sleep.state()[0], "off")
        self.assertEqual(calls, [("minutes", 30), ("after_song", 0)])
        self.assertRaises(ValueError, sleep.start, "minutes", 0)

    def test_a_window_without_them(self):
        ctx = self.start(None)
        self.assertFalse(ctx.fx.available() or ctx.sleep.available())
        self.assertEqual((ctx.fx.sounds(), ctx.fx.effects(), ctx.fx.sound()), ([], [], ("", False)))
        ctx.fx.pick("bass")
        ctx.sleep.cancel()


class PagesAndPlaylistsTests(Base):
    """what a plugin with a screen of its own needs: home, an artist's
    page, from a song to its artist and album, your playlists."""

    def setUp(self):
        super().setUp()
        from tide.sources import registry
        from tide.sources.base import (AlbumEntry, ArtistDetail, ArtistEntry, MusicSource,
                                       PlaylistEntry, Shelf, ShelfItem)
        made = self.made = []
        t = Track("s1", "one", "Someone, Else", album="Their Album", source="pagesrc")

        class Fake(MusicSource):
            slug = "pagesrc"
            def search_songs(self, q, limit=20): return []
            def resolve_stream(self, track): return None
            def get_home(self, limit=5):
                return [Shelf("quick picks", [ShelfItem("song", "one", track=t)]),
                        Shelf("albums", [ShelfItem("album", "al", album=AlbumEntry("al1", "al")),
                                         ShelfItem("album", "broken")]),
                        Shelf("nothing usable", [ShelfItem("album", "broken")])]
            def get_artist(self, cid):
                return ArtistDetail(cid, "Someone", top_songs=[t], albums=[AlbumEntry("al1", "al")],
                                    related=[ArtistEntry("ar2", "Else")])
            def search_artists(self, q, limit=20): return [ArtistEntry("ar1", q)]
            def search_albums(self, q, limit=20):
                return [AlbumEntry("x", "Other"), AlbumEntry("al9", "their album")]
            def get_library_playlists(self, limit=100):
                return [PlaylistEntry("LM", "liked"), PlaylistEntry("p1", "drives")]
            def add_to_playlist(self, pid, ids):
                made.append((pid, ids))
                return pid == "p1"
            def create_playlist_remote(self, name, description="", video_ids=None):
                made.append((name, video_ids))
                return "new id"

        reg = registry()
        before = reg.active_slug
        src = Fake()
        reg.register(src)
        reg.set_active("pagesrc")
        self.addCleanup(reg.unregister, "pagesrc")
        self.addCleanup(reg.set_active, before)
        said = self.said = []

        class Win:
            _current = None
            def _playlist_edit_source(self, tr): return src if tr.source == "pagesrc" else None
            def _track_can_dislike(self, tr): return tr.source == "pagesrc"
            def _dislike_track(self, tr): made.append(("dislike", tr.video_id))
            def _set_status(self, text): said.append(text)
            def _on_playlist_created(self, text): said.append(text)
        self.write("mine")
        h = PluginHost(Win(), self.player, self.queue, roots=[(self.user, "yours")],
                       state_file=self.tmp / "p.toml", settings_dir=self.tmp / "s",
                       stamp=self.tmp / "st")
        self.addCleanup(h.shutdown)
        h.set_enabled("mine", True)
        self.music = h.record("mine").ctx.music
        self.track = plugin_api.track_info(t)

    def run_until(self, cond):
        end = time.monotonic() + 5.0
        while time.monotonic() < end:
            _pump()
            if cond():
                return
            time.sleep(0.002)
        self.fail("timed out")

    def ask(self, fn, *args):
        got = []
        fn(*args, got.append, got.append)
        self.run_until(lambda: got)
        return got[0]

    def test_home_and_an_artists_page(self):
        home = self.ask(self.music.home)
        self.assertEqual([title for title, _ in home], ["quick picks", "albums"])
        self.assertEqual(home[0][1][0].title, "one")
        self.assertEqual([(i.kind, i.id) for i in home[1][1]], [("album", "al1")])
        who = self.ask(self.music.artist_of, self.track)
        self.assertEqual((who.kind, who.id, who.source), ("artist", "ar1", "pagesrc"))
        page = self.ask(self.music.page, who)
        self.assertEqual([title for title, _ in page], ["top songs", "albums", "similar artists"])

    def test_from_a_song_to_its_album(self):
        self.assertEqual(self.ask(self.music.album_of, self.track).id, "al9")
        # the song's own record beats a search
        self.track.ref.extras = {"album": {"id": "real", "name": "x"},
                                 "artists": [{"id": "UC1", "name": "Someone"}]}
        self.assertEqual(self.ask(self.music.album_of, self.track).id, "real")
        self.assertEqual(self.ask(self.music.artist_of, self.track).id, "UC1")
        single = plugin_api.track_info(Track("s3", "three", "a", source="pagesrc"))
        self.assertIsNone(self.ask(self.music.album_of, single))

    def test_playlists(self):
        other = plugin_api.track_info(Track("z", "z", "a", source="elsewhere"))
        self.assertTrue(self.music.can_add(self.track))
        self.assertFalse(self.music.can_add(other))
        lists = self.ask(self.music.playlists_for, self.track)
        self.assertEqual([p.id for p in lists], ["p1"])
        done = []
        self.music.add_to_playlist(self.track, lists[0], lambda: done.append(True))
        self.run_until(lambda: done)
        self.assertIn(("p1", ["s1"]), self.made)
        self.assertIn("drives", self.said[-1])
        refused = []
        self.music.add_to_playlist(self.track, plugin_api.ItemInfo("playlist", "p2", "no"),
                                   None, refused.append)
        self.run_until(lambda: refused)
        saved = self.ask(self.music.create_playlist, " from  vr ", [self.track, other])
        self.assertEqual(saved, 1)
        self.assertEqual(self.made[-1], ("from vr", ["s1"]))

    def test_dislike(self):
        self.assertTrue(self.music.can_dislike(self.track))
        self.music.dislike(self.track)
        self.assertEqual(self.made[-1], ("dislike", "s1"))


class PhraseTests(Base):
    def test_labels_follow_the_letter_case(self):
        from tide import theming
        self.write("mine")
        h = self.host()
        h.set_enabled("mine", True)
        t = h.record("mine").ctx.theme
        self.addCleanup(theming.set_case_override, "")
        theming.set_case_override("normal")
        self.assertEqual(t.phrase("added to {}", "MY list"), "Added to MY list")
        self.assertEqual(t.case("added to"), "added to")
        theming.set_case_override("upper")
        self.assertEqual(t.phrase("up next"), "UP NEXT")
