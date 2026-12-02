"""The fullscreen visualizers (ui/fs_vis.py) and their place in the
fullscreen window.

Covers: the scene list and the walk through it, the baked shaders (in
step with their sources, every scene has its passes, each one carries
glsl + hlsl + metal), frame pacing, the audio numbers (levels, the held
waveform, the stand-in when there is no capture, rest when paused), the
colours, and the fullscreen wiring: off by default and nothing made, the
choice saved, the backdrop standing down, frames only while music plays,
the text-colour handover, the menu and the key.

The offscreen platform has no graphics context, so the drawing itself
is checked by tools/fs_vis/preview.py in a child process (a throwaway X
server when there is one). That test is skipped where neither exists.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_fs_vis.py
"""
import importlib.util
import math
import os
import shutil
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
from PySide6.QtCore import QByteArray, QObject, QRect, Signal
from PySide6.QtGui import QColor, QImage, QShader
from PySide6.QtWidgets import QApplication, QMenu, QWidget

from tide import audio_capture, contrast
from tide import settings as settings_module
from tide.beat_map import Beat, BeatMap
from tide.playback import MpvBackend, PlaybackRouter
from tide.player import PlayState
from tide.settings import Settings
from tide.sources.base import NullSource
from tide.ui import fs_vis, fs_vis_baked
from tide.ui import fullscreen as fullscreen_module
from tide.ui import legibility
from tide.ui import motion as motion_module
from tide.ui import settings_schema
from tide.ui.ambient import BeatClock
from tide.ui.window import MainWindow

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools" / "fs_vis"


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


def _bake_module():
    spec = importlib.util.spec_from_file_location("fs_vis_bake", TOOLS / "bake.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _song(duration: float = 40.0) -> BeatMap:
    period = 0.5
    beats = tuple(Beat(i * period, 1.0 if i % 4 == 0 else 0.6, i % 4, period, True)
                  for i in range(int(duration / period)))
    swell = tuple(min(1.0, i / 80.0) for i in range(int(duration * 4) + 2))
    return BeatMap(duration, True, 120.0, 0.9, beats, (), swell)


# ---------- the list ----------

class SceneListTest(unittest.TestCase):
    def test_off_leads_and_the_rest_are_distinct(self) -> None:
        order = fs_vis.slugs()
        self.assertEqual(order[0], fs_vis.OFF)
        self.assertEqual(len(order), len(set(order)))
        self.assertTrue(4 <= len(fs_vis.SCENES) <= 6)

    def test_step_walks_every_choice_and_wraps(self) -> None:
        order = fs_vis.slugs()
        seen = [fs_vis.OFF]
        for _ in range(len(order) - 1):
            seen.append(fs_vis.step(seen[-1]))
        self.assertEqual(seen, order)
        self.assertEqual(fs_vis.step(order[-1]), fs_vis.OFF)
        self.assertEqual(fs_vis.step(fs_vis.OFF, -1), order[-1])

    def test_an_unknown_choice_is_off(self) -> None:
        for junk in ("", None, "milkdrop", 7):
            self.assertEqual(fs_vis.normalise(junk), fs_vis.OFF)
        self.assertEqual(fs_vis.normalise(" INK "), "ink")

    def test_names_and_blurbs_are_plain_lowercase(self) -> None:
        for scene in fs_vis.SCENES:
            for text in (scene.slug, scene.blurb):
                self.assertEqual(text, text.lower())
                self.assertNotIn("—", text)
        self.assertTrue(fs_vis.blurb(fs_vis.OFF))


# ---------- the baked shaders ----------

class BakedShaderTest(unittest.TestCase):
    def test_baked_module_matches_its_sources(self) -> None:
        self.assertEqual(
            fs_vis_baked.SOURCE_HASH, _bake_module().source_hash(),
            "tools/fs_vis changed: run python tools/fs_vis/bake.py")

    def test_every_scene_has_its_passes(self) -> None:
        self.assertIn("vert", fs_vis_baked.SHADERS)
        for scene in fs_vis.SCENES:
            self.assertIn(f"{scene.slug}.show", fs_vis_baked.SHADERS)
            self.assertEqual(f"{scene.slug}.feed" in fs_vis_baked.SHADERS,
                             scene.feedback, scene.slug)

    def test_each_shader_loads_and_speaks_all_three_systems(self) -> None:
        _app()
        import base64
        for name, text in fs_vis_baked.SHADERS.items():
            shader = QShader.fromSerialized(QByteArray(base64.b64decode(text)))
            self.assertTrue(shader.isValid(), name)
            sources = {key.source() for key in shader.availableShaders()}
            for wanted in (QShader.Source.GlslShader, QShader.Source.HlslShader,
                           QShader.Source.MslShader):
                self.assertIn(wanted, sources, f"{name} lacks {wanted}")

    def test_the_sources_never_lean_on_a_backwards_smoothstep(self) -> None:
        # smoothstep(a, b, x) with a > b is undefined, and drivers differ.
        import re
        number = r"\s*(-?\d+\.?\d*)\s*"
        for path in TOOLS.glob("*.glsl"):
            for a, b in re.findall(rf"smoothstep\({number},{number},", path.read_text()):
                self.assertLess(float(a), float(b), f"{path.name}: smoothstep({a}, {b}, …)")


# ---------- pacing ----------

class PacingTest(unittest.TestCase):
    def test_the_screens_own_rate_under_the_cap(self) -> None:
        for hz in (60.0, 75.0, 120.0, 144.0, 165.0, 239.97, 240.0):
            self.assertAlmostEqual(fs_vis.frame_rate(hz), hz)

    def test_a_faster_screen_gets_an_even_share(self) -> None:
        self.assertAlmostEqual(fs_vis.frame_rate(360.0), 180.0)
        self.assertAlmostEqual(fs_vis.frame_rate(480.0), 240.0)
        self.assertAlmostEqual(fs_vis.frame_rate(500.0), 500.0 / 3)

    def test_a_slow_card_halves_evenly(self) -> None:
        self.assertAlmostEqual(fs_vis.frame_rate(240.0, divisor=2), 120.0)
        self.assertAlmostEqual(fs_vis.frame_rate(144.0, divisor=3), 48.0)

    def test_nonsense_rates_fall_back(self) -> None:
        for hz in (0, -1, None, float("nan"), float("inf"), "fast"):
            self.assertAlmostEqual(fs_vis.frame_rate(hz), fs_vis.FPS_FALLBACK)

    def test_frame_time_snaps_to_whole_refreshes(self) -> None:
        period = 1.0 / 240.0
        self.assertAlmostEqual(fs_vis.snap_dt(period * 1.2, 240.0), period)
        self.assertAlmostEqual(fs_vis.snap_dt(period * 0.8, 240.0), period)
        self.assertAlmostEqual(fs_vis.snap_dt(period * 2.1, 240.0), 2 * period)
        # between two refreshes: taken as it is
        self.assertAlmostEqual(fs_vis.snap_dt(period * 1.5, 240.0), period * 1.5)
        # a stall is capped, never replayed
        self.assertAlmostEqual(fs_vis.snap_dt(3.0, 240.0), 0.1)
        self.assertEqual(fs_vis.snap_dt(-0.5, 240.0), 0.0)
        self.assertEqual(fs_vis.snap_dt(float("nan"), 240.0), 0.0)

    def test_motion_names_map_to_scales(self) -> None:
        self.assertEqual(fs_vis.MOTION_SCALE["off"], 0.0)
        self.assertLess(fs_vis.MOTION_SCALE["lite"], fs_vis.MOTION_SCALE["full"])


# ---------- colours ----------

class PaletteTest(unittest.TestCase):
    def test_two_cover_colours_become_four(self) -> None:
        a, b, c, d = fs_vis.palette_from(QColor("#c02020"), QColor("#2040c0"),
                                         QColor("#101018"))
        for col in (a, b, c, d):
            self.assertTrue(col.isValid())
        self.assertGreaterEqual(a.valueF(), 0.8)
        self.assertGreaterEqual(b.valueF(), 0.8)
        self.assertLessEqual(d.valueF(), 0.56, "the room tone stays dark")
        self.assertGreater(c.valueF(), 0.95)

    def test_a_one_hue_cover_still_gets_a_range(self) -> None:
        a, b, _c, _d = fs_vis.palette_from(QColor("#d03030"), QColor("#e04040"))
        turn = abs(((b.hueF() - a.hueF() + 0.5) % 1.0) - 0.5)
        self.assertGreater(turn, 0.08)

    def test_a_grey_shadow_borrows_the_main_hue(self) -> None:
        a, _b, _c, d = fs_vis.palette_from(QColor("#20c060"), QColor("#2060c0"),
                                           QColor("#202020"))
        self.assertAlmostEqual(d.hueF(), a.hueF(), places=2)
        self.assertGreater(d.saturationF(), 0.3)


# ---------- the audio numbers ----------

RATE = audio_capture.SAMPLE_RATE
CHUNK = audio_capture.CHUNK


def _feed_sine(audio: fs_vis.VisAudio, hz: float, seconds: float, t0: float = 10.0,
               amp: float = 0.5) -> float:
    """push ``seconds`` of a sine, chunk by chunk, stamped as the capture
    would. returns the time of the last chunk."""
    n = int(seconds * RATE / CHUNK)
    at = t0
    for k in range(n):
        idx = np.arange(k * CHUNK, (k + 1) * CHUNK)
        at = t0 + (k + 1) * CHUNK / RATE
        audio.push_wave((amp * np.sin(2 * np.pi * hz * idx / RATE)).astype(np.float32), at)
        audio.push_bands(np.full(32, 0.5), at)
    return at


class VisAudioTest(unittest.TestCase):
    def test_bands_raise_the_levels_and_silence_drops_them(self) -> None:
        a = fs_vis.VisAudio()
        a.set_playing(True)
        now = 5.0
        for _ in range(60):
            now += 1 / 240
            a.push_bands(np.linspace(0.9, 0.3, 32), now)
            a.step(now, 1 / 240)
        self.assertGreater(a.level, 0.4)
        self.assertGreater(a.bass, a.treble * 0.9)
        for v in (a.bass, a.mid, a.treble, a.level):
            self.assertTrue(0.0 <= v <= 1.0)
        a.set_playing(False)
        for _ in range(900):
            now += 1 / 240
            a.step(now, 1 / 240)
        self.assertTrue(a.settled(), "a paused picture has to come to rest")

    def test_the_top_end_is_leaned_up(self) -> None:
        a = fs_vis.VisAudio()
        a.set_playing(True)
        now = 1.0
        for _ in range(200):
            now += 1 / 240
            a.push_bands(np.full(32, 0.4), now)
            a.step(now, 1 / 240)
        self.assertGreater(a.treble, a.bass * 1.2)

    def test_bad_numbers_never_reach_a_frame(self) -> None:
        a = fs_vis.VisAudio()
        a.set_playing(True)
        bands = np.full(32, 0.5)
        bands[3] = np.nan
        bands[4] = np.inf
        wave = np.zeros(CHUNK, dtype=np.float32)
        wave[10] = np.nan
        a.push_bands(bands, 1.0)
        a.push_wave(wave, 1.0)
        a.push_pulse(float("nan"), 1.0)
        a.push_bands(np.zeros(1), 1.0)          # too short: ignored
        a.push_wave(np.zeros((2, 2)), 1.0)      # wrong shape: ignored
        a.step(1.004, 0.004)
        self.assertTrue(np.isfinite(a.spec.level).all())
        self.assertTrue(np.isfinite(a.wave).all())
        for v in (a.bass, a.mid, a.treble, a.level, a.kick, a.flow, a.spin):
            self.assertTrue(math.isfinite(v))

    def test_the_waveform_is_held_steady_between_frames(self) -> None:
        # a steady 110 Hz note: two frames a refresh apart must show
        # nearly the same picture, not the wave slid sideways
        a = fs_vis.VisAudio()
        a.WAVE_EASE_S = 1e-6            # the raw cut, without the easing
        a.set_playing(True)
        last = _feed_sine(a, 110.0, 0.3)
        a.step(last + 0.002, 1 / 240)
        first = a.wave.copy()
        a.step(last + 0.002 + 1 / 240, 1 / 240)
        second = a.wave.copy()
        self.assertGreater(float(np.abs(first).max()), 0.3)
        self.assertLessEqual(float(np.abs(first).max()), 1.3)
        match = float(np.corrcoef(first, second)[0, 1])
        self.assertGreater(match, 0.97, "the trigger lost the note")
        # and it starts where the wave crosses zero going up
        self.assertLess(abs(float(first[0])), 0.25)
        self.assertGreater(float(first[8]), float(first[0]))

    def test_scenes_without_a_waveform_skip_cutting_one(self) -> None:
        a = fs_vis.VisAudio()
        a.wants_wave = False
        a.set_playing(True)
        last = _feed_sine(a, 220.0, 0.2)
        a.step(last + 0.002, 1 / 240)
        self.assertEqual(float(np.abs(a.wave).max()), 0.0)

    def test_no_capture_and_the_beat_map_stands_in(self) -> None:
        # macos has no capture at all; a failed one looks the same
        a = fs_vis.VisAudio()
        a.set_playing(True)
        beat_map = _song()
        pos = [8.0]
        a.set_clock_provider(lambda: BeatClock(beat_map, pos[0], 1.0))
        now = 50.0
        kicks = []
        for _ in range(240):
            now += 1 / 240
            pos[0] += 1 / 240
            a.step(now, 1 / 240)
            kicks.append(a.kick)
        self.assertFalse(a.is_live(now))
        self.assertGreater(a.level, 0.02, "the spectrum must still move")
        self.assertGreater(float(np.abs(a.wave).max()), 0.05)
        self.assertGreater(max(kicks), 0.5, "beats land from the map")
        self.assertLess(min(kicks), 0.2, "and let go between them")

    def test_no_map_and_the_live_pulse_is_the_kick(self) -> None:
        a = fs_vis.VisAudio()
        a.set_playing(True)
        a.push_bands(np.full(32, 0.4), 3.0)
        a.push_pulse(0.9, 3.0)
        a.step(3.004, 1 / 240)
        self.assertGreater(a.kick, 0.6)
        for i in range(240):
            a.step(3.004 + (i + 1) / 240, 1 / 240)
        self.assertLess(a.kick, 0.05)

    def test_the_music_hurries_the_flow_and_motion_scales_it(self) -> None:
        quiet, loud, still = fs_vis.VisAudio(), fs_vis.VisAudio(), fs_vis.VisAudio()
        for a in (quiet, loud, still):
            a.set_playing(True)
        now = 1.0
        for _ in range(240):
            now += 1 / 240
            loud.push_bands(np.full(32, 0.9), now)
            loud.push_pulse(0.9, now)
            quiet.step(now, 1 / 240)
            loud.step(now, 1 / 240)
            still.step(now, 1 / 240, motion=0.0)
        self.assertGreater(loud.flow, quiet.flow * 1.5)
        self.assertAlmostEqual(quiet.t, 1.0, places=3)
        self.assertEqual(still.t, 0.0)
        self.assertEqual(still.flow, 0.0)

    def test_a_new_song_starts_clean(self) -> None:
        a = fs_vis.VisAudio()
        a.set_playing(True)
        last = _feed_sine(a, 110.0, 0.2)
        a.push_pulse(0.9, last)
        a.step(last + 0.002, 1 / 240)
        a.reset()
        self.assertEqual(float(np.abs(a.wave).max()), 0.0)
        self.assertEqual(len(a.live.edges), 0)


# ---------- in the fullscreen window ----------

class _FakeFeed(QObject):
    """the shared capture, without a capture."""
    bands_updated = Signal(object)
    waveform_updated = Signal(object)
    pulse_updated = Signal(float)
    pulse_frame = Signal(object)
    error = Signal(str)
    device = "fake"

    def __init__(self) -> None:
        super().__init__()
        self.consumers: set[str] = set()
        self.running = False
        self.retargets = 0

    def set_source(self, source) -> None:
        pass

    def stop(self) -> None:
        self.consumers.clear()
        self.running = False

    def add_consumer(self, name, source=None) -> bool:
        self.consumers.add(name)
        self.running = True
        return True

    def remove_consumer(self, name) -> None:
        self.consumers.discard(name)
        self.running = bool(self.consumers)

    def retarget(self) -> bool:
        self.retargets += 1
        return True


class _FakeVis(QWidget):
    """stands in for the gpu widget: same surface, records what it is told."""
    failed = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.audio = fs_vis.VisAudio()
        self.overlay_provider = None
        self.scene_slug = None
        self.motion = None
        self.veil = None
        self.art = "unset"
        self.fallback = None
        self.running = False
        self.stopped = 0
        self.songs = 0

    def set_scene(self, slug, *, fade=True) -> None:
        self.scene_slug = slug

    def set_motion(self, name) -> None:
        self.motion = name

    def set_veil(self, bg) -> None:
        self.veil = QColor(bg)

    def set_art(self, image, fallback, *, snap=False) -> None:
        self.art = image
        self.fallback = fallback

    def set_running(self, on) -> None:
        self.running = bool(on)

    def stop(self) -> None:
        self.stopped += 1
        self.running = False

    def new_song(self) -> None:
        self.songs += 1


class FullscreenVisualizerTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._real_save = settings_module.save
        self.saved: list[str] = []
        settings_module.save = lambda s: self.saved.append(s.fullscreen_visualizer)
        self.feed = _FakeFeed()
        router = PlaybackRouter()
        router.register(MpvBackend())
        self.w = MainWindow(NullSource(), router)
        self.w._settings = Settings()
        # after the window is built: only the fullscreen visualizer is to
        # see the stand-ins
        self._patches = [
            mock.patch.object(fullscreen_module.audio_capture, "feed", lambda: self.feed),
            mock.patch.object(fs_vis, "FsVisualizer", _FakeVis),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self) -> None:
        self.w.close()
        for p in self._patches:
            p.stop()
        settings_module.save = self._real_save
        # text over the picture took its ink from us: leave none of that
        # behind for the next file
        legibility.reset_caches()

    def _open(self, choice: str = "off"):
        self.w._settings.fullscreen_visualizer = choice
        self.w.set_fullscreen_mode(True)
        return self.w._fs

    def _playing(self):
        return mock.patch.object(type(self.w.player), "state",
                                 new_callable=mock.PropertyMock,
                                 return_value=PlayState.PLAYING)

    def test_off_by_default_and_nothing_is_made(self) -> None:
        self.assertEqual(Settings().fullscreen_visualizer, "off")
        fs = self._open()
        self.assertIsNone(fs._vis)
        self.assertFalse(self.feed.consumers)
        self.assertIsNone(fs.central_bg._ink_cover)
        self.assertFalse(fs.vis_btn._active_state)

    def test_a_saved_choice_is_up_when_the_window_opens(self) -> None:
        fs = self._open("ink")
        self.assertIsNotNone(fs._vis)
        self.assertEqual(fs._vis.scene_slug, "ink")
        self.assertTrue(fs._vis.isVisible())
        self.assertIs(fs._vis.parentWidget(), fs.central_bg)
        self.assertTrue(fs.vis_btn._active_state)

    def test_the_key_walks_the_list_and_saves_each_step(self) -> None:
        fs = self._open()
        order = fs_vis.slugs()
        for expected in order[1:] + [order[0]]:
            fs._next_visualizer()
            self.assertEqual(self.w._settings.fullscreen_visualizer, expected)
            self.assertEqual(self.saved[-1], expected)
        self.assertFalse(fs._vis.isVisible(), "the walk ends on off")
        fs._prev_visualizer()
        self.assertEqual(self.w._settings.fullscreen_visualizer, order[-1])
        self.assertTrue(fs._vis.isVisible())

    def test_a_change_is_named_and_the_name_clears(self) -> None:
        fs = self._open()
        fs._set_visualizer("rush")
        self.assertIn("rush", fs._vis_note.text().lower())
        self.assertFalse(fs._zen_asleep)
        fs._clear_vis_note()
        self.assertEqual(fs._vis_note.text(), "")
        fs._set_visualizer("off")
        self.assertIn("off", fs._vis_note.text().lower())

    def test_it_takes_the_backdrops_place_and_gives_it_back(self) -> None:
        self.w._settings.adaptive_background = True
        self.w._settings.fullscreen_backdrop_style = "field"
        fs = self._open()
        self.assertTrue(fs.central_bg._enabled)
        fs._set_visualizer("wake")
        self.assertFalse(fs.central_bg._enabled, "the backdrop under it must not draw")
        self.assertIsNotNone(fs.central_bg._ink_cover)
        fs._set_visualizer("off")
        self.assertTrue(fs.central_bg._enabled, "off is fullscreen as it was")
        self.assertIsNone(fs.central_bg._ink_cover)
        self.assertFalse(fs._vis.isVisible())

    def test_frames_only_run_while_music_plays(self) -> None:
        fs = self._open("pillars")
        self.assertFalse(fs._vis.running, "nothing is playing")
        self.assertFalse(fs._vis_watchdog.isActive())
        with self._playing():
            fs._on_state(PlayState.PLAYING)
            self.assertTrue(fs._vis.running)
            self.assertTrue(fs._vis_watchdog.isActive())
        fs._on_state(PlayState.PAUSED)
        self.assertFalse(fs._vis.running)
        self.assertFalse(fs._vis_watchdog.isActive())

    def test_the_capture_is_held_only_while_on_screen(self) -> None:
        fs = self._open("bloom")
        self.assertIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)
        self.w.set_fullscreen_mode(False)
        self.assertNotIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)
        self.assertFalse(fs._vis.running)
        self.assertFalse(fs._vis_watchdog.isActive())
        self.w.set_fullscreen_mode(True)
        self.assertIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)
        fs._set_visualizer("off")
        self.assertNotIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)

    def test_the_capture_reaches_the_scene(self) -> None:
        fs = self._open("wake")
        self.feed.bands_updated.emit(np.full(32, 0.7))
        self.feed.waveform_updated.emit(np.ones(CHUNK, dtype=np.float32) * 0.2)
        self.feed.pulse_updated.emit(0.8)
        audio = fs._vis.audio
        self.assertGreater(audio._total, 0)
        self.assertGreater(audio.live.level, 0.7)
        self.assertTrue(math.isfinite(audio._bands_at))
        # and none of it once the visualizer is off
        fs._set_visualizer("off")
        before = audio._total
        self.feed.waveform_updated.emit(np.ones(CHUNK, dtype=np.float32))
        self.assertEqual(audio._total, before)

    def test_a_quiet_capture_is_nudged_and_a_stopped_one_restarted(self) -> None:
        fs = self._open("wake")
        fs._vis_bands_at -= 10.0
        fs._vis_retry_at -= 10.0
        fs._check_vis_capture()
        self.assertEqual(self.feed.retargets, 1)
        self.feed.running = False
        self.feed.consumers.clear()
        fs._vis_retry_at -= 10.0
        fs._check_vis_capture()
        self.assertIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)

    def test_a_capture_that_never_starts_is_left_alone(self) -> None:
        # macos: there is none. asking forever would nag the status bar
        fs = self._open("wake")
        asked = []
        self.feed.add_consumer = lambda name, source=None: asked.append(name) or False
        for _ in range(6):
            self.feed.running = False
            fs._vis_retry_at -= 10.0
            fs._check_vis_capture()
        self.assertEqual(len(asked), fullscreen_module._VIS_RESTARTS)

    def test_the_picture_is_told_what_sits_on_it(self) -> None:
        self.w._settings.fullscreen_pane = "lyrics"
        fs = self._open("ink")
        boxes, top, bottom, chrome = fs._vis.overlay_provider()
        pane, title, cover = boxes
        self.assertIsNotNone(pane)
        self.assertIsNotNone(cover)
        self.assertGreater(cover[2] - cover[0], 100)
        self.assertGreater(top, 0)
        self.assertGreater(bottom, 0)
        self.assertEqual(chrome, 1.0)
        fs._apply_pane("off", animate=False)
        boxes, *_rest = fs._vis.overlay_provider()
        self.assertIsNone(boxes[0], "no pane, nothing to protect there")

    def test_text_over_the_picture_reads_its_brightness_from_it(self) -> None:
        fs = self._open("ink")
        bg = fs.central_bg
        mid = QRect(bg.width() // 2, bg.height() // 2, 200, 30)
        lo, hi = bg.ink_range(mid)
        self.assertEqual(lo, 0.0)
        cap = QColor.fromRgbF(fs_vis.TEXT_CAP, fs_vis.TEXT_CAP, fs_vis.TEXT_CAP)
        self.assertAlmostEqual(hi, contrast.apca_y(cap))
        strip = QRect(40, bg.height() - 8, 200, 6)
        self.assertNotEqual(bg.ink_range(strip), (lo, hi))
        before = bg.ink_version()
        fs._theme_visualizer()
        self.assertNotEqual(bg.ink_version(), before,
                            "a theme change has to refresh settled inks")

    def test_dark_ink_turns_light_over_the_capped_picture(self) -> None:
        # a light theme's near-black text, on a picture held under the cap
        cap = QColor.fromRgbF(fs_vis.TEXT_CAP, fs_vis.TEXT_CAP, fs_vis.TEXT_CAP)
        ink, side = contrast.legible_ink(
            QColor("#141414"), 0.0, contrast.apca_y(cap),
            contrast.apca_y(QColor("#f4f4f4")))
        self.assertEqual(side, 1)
        self.assertGreater(ink.lightnessF(), 0.7)

    def test_the_cover_colours_it_and_the_theme_is_the_fallback(self) -> None:
        fs = self._open("ink")
        self.assertIsNone(fs._vis.art)
        self.assertEqual(len(fs._vis.fallback), 2)
        img = QImage(8, 8, QImage.Format_RGB32)
        img.fill(QColor("#cc2244"))
        fs._art_url = "u"
        fs._on_art_ready("u", img)
        self.assertIs(fs._vis.art, img)
        fs._apply_track(None)
        self.assertIsNone(fs._vis.art)

    def test_motion_follows_the_setting(self) -> None:
        self.w._settings.motion = "lite"
        fs = self._open("rush")
        self.assertEqual(fs._vis.motion, "lite")
        self.w._settings.motion = "off"
        fs.apply_settings()
        self.assertEqual(fs._vis.motion, "off")

    def test_a_card_that_cant_draw_falls_back_and_keeps_the_choice(self) -> None:
        self.w._settings.adaptive_background = True
        self.w._settings.fullscreen_backdrop_style = "field"
        fs = self._open("wake")
        fs._vis.failed.emit("no")
        fs._after_vis_failed()
        self.assertTrue(fs._vis_failed)
        self.assertEqual(self.w._settings.fullscreen_visualizer, "wake")
        self.assertTrue(fs.central_bg._enabled, "the backdrop is back")
        self.assertFalse(fs._vis.isVisible())
        self.assertIn("can't", fs._vis_note.text().lower())
        self.assertNotIn(fullscreen_module._VIS_CONSUMER, self.feed.consumers)

    def test_the_menu_lists_every_choice_with_the_current_one_ticked(self) -> None:
        fs = self._open("pillars")
        menu = QMenu()
        fs._fill_menu(menu)
        sub = next(a.menu() for a in menu.actions()
                   if a.menu() is not None and "visualizer" in a.text().lower())
        rows = [a for a in sub.actions() if a.isCheckable()]
        self.assertEqual([a.text().lower() for a in rows], fs_vis.slugs())
        self.assertEqual([a.text().lower() for a in rows if a.isChecked()], ["pillars"])
        rows[fs_vis.slugs().index("rush")].trigger()
        self.assertEqual(self.w._settings.fullscreen_visualizer, "rush")

    def test_a_new_song_clears_the_scenes_memory(self) -> None:
        fs = self._open("wake")
        fs._on_track_changed(None)
        self.assertEqual(fs._vis.songs, 1)


class WithoutAGraphicsContextTest(unittest.TestCase):
    """the real widget on a platform that can't draw it (this one, when
    the suite runs offscreen): picking a visualizer must not break the
    window."""

    def test_the_window_survives_and_the_choice_is_kept(self) -> None:
        _app()
        real_save = settings_module.save
        settings_module.save = lambda s: None
        feed = _FakeFeed()
        router = PlaybackRouter()
        router.register(MpvBackend())
        w = MainWindow(NullSource(), router)
        w._settings = Settings()
        try:
            with mock.patch.object(fullscreen_module.audio_capture, "feed", lambda: feed):
                w.set_fullscreen_mode(True)
                fs = w._fs
                fs._set_visualizer("ink")
                for _ in range(20):
                    QApplication.processEvents()
                self.assertEqual(w._settings.fullscreen_visualizer, "ink")
                self.assertTrue(fs.isVisible())
                self.assertTrue(fs.art.isVisible())
                if fs._vis_failed:
                    self.assertFalse(fs._vis.isVisible())
                    self.assertFalse(feed.consumers)
                w.set_fullscreen_mode(False)
        finally:
            w.close()
            settings_module.save = real_save
            legibility.reset_caches()


class SettingsTest(unittest.TestCase):
    def test_the_choice_round_trips_through_toml(self) -> None:
        raw = tomllib.loads(settings_module._to_toml(Settings(fullscreen_visualizer="bloom")))
        self.assertEqual(raw["fullscreen_visualizer"], "bloom")

    def test_the_settings_page_offers_every_choice(self) -> None:
        rows = settings_schema.fullscreen_visualizer_choices()
        self.assertEqual([value for value, _label in rows], fs_vis.slugs())
        for _value, label in rows:
            self.assertEqual(label, label.lower())


class WidgetStateTest(unittest.TestCase):
    """the real widget's own bookkeeping, as far as it goes without a
    graphics context."""

    def setUp(self) -> None:
        _app()
        if fs_vis.FsVisualizer is None:
            self.skipTest("this Qt has no QRhiWidget")
        self.vis = fs_vis.FsVisualizer()

    def tearDown(self) -> None:
        self.vis.deleteLater()

    def test_hidden_it_never_runs(self) -> None:
        self.vis.set_running(True)
        self.assertFalse(self.vis.is_animating())
        self.vis.set_scene("rush")
        self.assertFalse(self.vis.is_animating())

    def test_a_scene_says_whether_it_reads_the_waveform(self) -> None:
        self.vis.set_scene("pillars", fade=False)
        self.assertFalse(self.vis.audio.wants_wave)
        self.vis.set_scene("wake", fade=False)
        self.assertTrue(self.vis.audio.wants_wave)
        self.assertEqual(self.vis.scene(), "wake")
        self.vis.set_scene("off")
        self.assertEqual(self.vis.scene(), "wake", "off is the owner's to handle")

    def test_motion_off_asks_for_a_still_picture(self) -> None:
        self.vis.set_motion(motion_module.Intensity.OFF)
        self.assertEqual(self.vis._motion, 0.0)
        self.assertGreater(self.vis._prime, 0)
        self.vis.set_motion("full")
        self.assertEqual(self.vis._motion, 1.0)

    def test_running_follows_the_owner(self) -> None:
        self.vis.set_running(True)
        self.assertTrue(self.vis.audio.playing)
        self.vis.set_running(False)
        self.assertFalse(self.vis.audio.playing)
        self.vis.stop()
        self.assertFalse(self.vis.is_animating())

    def test_the_target_rate_comes_from_the_screen(self) -> None:
        screen = self.vis.screen()
        hz = screen.refreshRate() if screen is not None else 0
        self.assertAlmostEqual(self.vis.target_fps(), fs_vis.frame_rate(hz))


class DrawingTest(unittest.TestCase):
    """every scene actually draws, on a real graphics context. runs the
    preview tool's check in a child process: inside a throwaway X server
    when xvfb is installed, else on the session's own (nothing is shown
    either way)."""

    def test_every_scene_draws_something(self) -> None:
        cmd = [sys.executable, str(TOOLS / "preview.py"), "check"]
        env = dict(os.environ, QT_QPA_PLATFORM="xcb",
                   PYTHONPATH=str(ROOT / "src") + os.pathsep + os.environ.get("PYTHONPATH", ""))
        if shutil.which("xvfb-run"):
            cmd = ["xvfb-run", "-a", *cmd]
        elif not os.environ.get("DISPLAY"):
            self.skipTest("no X server to make a graphics context on")
        try:
            done = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=240)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.skipTest(f"could not run the preview tool: {exc}")
        out = done.stdout + done.stderr
        if done.returncode != 0 and ("could not connect to display" in out.lower()
                                     or "needs a display server" in out
                                     or "xcb" in out.lower() and "plugin" in out.lower()):
            self.skipTest("no usable X server here")
        self.assertEqual(done.returncode, 0, out[-2000:])
        for scene in fs_vis.SCENES:
            self.assertIn(f"{scene.slug}: mean", out)


if __name__ == "__main__":
    unittest.main()
