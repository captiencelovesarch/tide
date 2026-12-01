"""Pause / resume volume fade (tide.player.Player, the playback router).

The fade is checked against a fake mpv that records every volume, pause and
command write in order, so each test sees exactly what tide would send to
libmpv. Nothing is played. The ramp is stepped by calling the tick by hand,
except one case that runs the real 16 ms QTimer under the Qt event loop.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python3 -m pytest tests/test_pause_fade.py -q
"""
import sys
import time
import unittest
from unittest import mock

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tide.player import _FADE_MS, _FADE_STEPS, _FADE_TICK_MS, PlayState, Player
from tide.playback import PlaybackRouter
from tide.playback.mpv_backend import MpvBackend
from tide.ui import motion


class FakeMPV:
    """Stands in for mpv.MPV. Every property write, command and load is
    appended to ``calls`` as (name, value) in the order it happened."""

    def __init__(self, **_kwargs) -> None:
        self.calls: list[tuple[str, object]] = []

    def property_observer(self, _name):
        return lambda fn: fn

    def event_callback(self, _name):
        return lambda fn: fn

    def __setitem__(self, key, value) -> None:
        self.calls.append((key, value))

    def command(self, *args) -> None:
        self.calls.append(("command", args))

    def loadfile(self, url, mode=None) -> None:
        self.calls.append(("loadfile", url))

    def terminate(self) -> None:
        self.calls.append(("terminate", None))


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


class _FadeCase(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        mpv_patch = mock.patch("tide.player.mpv.MPV", FakeMPV)
        mpv_patch.start()
        self.addCleanup(mpv_patch.stop)
        # Motion on by default; individual tests override to OFF.
        motion_patch = mock.patch.object(
            motion, "intensity", return_value=motion.Intensity.LITE)
        motion_patch.start()
        self.addCleanup(motion_patch.stop)

        self.player = Player()
        self.addCleanup(self.player._fade_timer.stop)
        self.fake = self.player._mpv
        self.player.set_volume(80)
        self.player._set_state(PlayState.PLAYING)
        self.fake.calls.clear()

    # ---- helpers ----

    def volumes(self) -> list[int]:
        return [v for k, v in self.fake.calls if k == "volume"]

    def pauses(self) -> list[bool]:
        return [v for k, v in self.fake.calls if k == "pause"]

    def tick(self, n: int) -> None:
        for _ in range(n):
            self.player._fade_tick()

    def run_fade(self) -> None:
        for _ in range(100):
            if not self.player._fade_dir:
                break
            self.player._fade_tick()
        self.assertEqual(self.player._fade_dir, 0, "ramp did not finish")

    def assert_idle_at_user_volume(self) -> None:
        self.assertEqual(self.player._fade_dir, 0)
        self.assertFalse(self.player._fade_timer.isActive())
        self.assertEqual(self.player._fade_level, 1.0)
        self.assertEqual(self.volumes()[-1], self.player._volume)


class PauseFadeTests(_FadeCase):

    def test_fade_constants_match_the_brief(self) -> None:
        self.assertEqual(_FADE_MS, 250)
        self.assertEqual(_FADE_TICK_MS, 16)
        self.assertEqual(self.player._fade_timer.interval(), 16)
        self.assertEqual(_FADE_STEPS, 16)

    def test_pause_ends_paused_at_user_volume(self) -> None:
        self.player.pause()
        self.assertEqual(self.player.state, PlayState.PAUSED)
        # mpv is not paused until the ramp reaches silence.
        self.assertEqual(self.pauses(), [])
        self.run_fade()
        self.assertEqual(self.pauses(), [True])
        self.assertEqual(self.volumes()[-1], 80)
        self.assertEqual(self.player._volume, 80)
        self.assertEqual(self.player.state, PlayState.PAUSED)

    def test_resume_starts_silent_and_ends_at_user_volume(self) -> None:
        self.player.pause()
        self.run_fade()
        self.fake.calls.clear()
        self.player.play()
        # silence, then unpause, before any ramp step
        self.assertEqual(self.fake.calls[:2], [("volume", 0), ("pause", False)])
        self.assertEqual(self.player.state, PlayState.PLAYING)
        self.run_fade()
        self.assertEqual(self.pauses(), [False])
        self.assertEqual(self.volumes()[-1], 80)
        self.assertEqual(self.player._volume, 80)

    def test_ramp_goes_down_then_up_without_jumps(self) -> None:
        self.player.pause()
        self.run_fade()
        down = self.volumes()
        # 15 ramp writes, then silence, then the user's volume back
        self.assertEqual(down[-2:], [0, 80])
        ramp = down[:-2]
        self.assertTrue(all(a >= b for a, b in zip(ramp, ramp[1:])),
                        f"fade-out not monotonic: {ramp}")
        chain = [80] + ramp + [0]
        self.assertLessEqual(max(a - b for a, b in zip(chain, chain[1:])), 10)

        self.fake.calls.clear()
        self.player.play()
        self.run_fade()
        up = self.volumes()
        self.assertEqual(up[0], 0)
        self.assertEqual(up[-1], 80)
        ramp = up[1:-1]
        self.assertTrue(all(a <= b for a, b in zip(ramp, ramp[1:])),
                        f"fade-in not monotonic: {ramp}")
        chain = [0] + ramp + [80]
        self.assertLessEqual(max(a - b for a, b in zip(chain, chain[1:])), 10)

    def test_pause_during_fade_in_turns_round_from_where_it_is(self) -> None:
        self.player.pause()
        self.run_fade()
        self.player.play()
        self.tick(5)
        before = self.volumes()[-1]
        self.fake.calls.clear()

        self.player.pause()
        self.assertEqual(self.player._fade_dir, -1)
        self.assertEqual(self.player.state, PlayState.PAUSED)
        self.run_fade()
        down = self.volumes()
        # first write continues from the level the fade-in had reached
        self.assertLessEqual(abs(down[0] - before), 2)
        self.assertEqual(self.pauses(), [True])
        self.assertEqual(down[-1], 80)

    def test_resume_during_fade_out_turns_round_without_pausing(self) -> None:
        self.player.pause()
        self.tick(5)
        before = self.volumes()[-1]
        self.fake.calls.clear()

        self.player.play()
        self.assertEqual(self.player._fade_dir, 1)
        self.assertEqual(self.player.state, PlayState.PLAYING)
        self.run_fade()
        # mpv was never paused, so it never needs unpausing
        self.assertEqual(self.pauses(), [])
        up = self.volumes()
        self.assertLessEqual(abs(up[0] - before), 2)
        self.assertEqual(up[-1], 80)

    def test_second_pause_during_fade_out_is_ignored(self) -> None:
        self.player.pause()
        self.tick(3)
        step = self.player._fade_step
        self.fake.calls.clear()
        self.player.pause()
        self.assertEqual(self.player._fade_step, step)
        self.assertEqual(self.player._fade_dir, -1)
        self.assertEqual(self.fake.calls, [])

    def test_slider_during_fade_in_lands_on_user_volume(self) -> None:
        self.player.pause()
        self.run_fade()
        self.player.play()
        self.tick(3)
        self.fake.calls.clear()
        self.player.set_volume(50)
        self.assertEqual(self.volumes(), [50])
        self.assertEqual(self.pauses(), [])
        self.assertEqual(self.player.state, PlayState.PLAYING)
        self.assertEqual(self.player._volume, 50)
        self.assert_idle_at_user_volume()

    def test_slider_during_fade_out_still_pauses_at_user_volume(self) -> None:
        self.player.pause()
        self.tick(3)
        self.fake.calls.clear()
        self.player.set_volume(50)
        self.assertEqual(self.volumes(), [0, 50])
        self.assertEqual(self.pauses(), [True])
        self.assertEqual(self.player.state, PlayState.PAUSED)
        self.assertEqual(self.player._volume, 50)
        self.assert_idle_at_user_volume()

    def test_new_track_during_fade_out_plays_at_user_volume(self) -> None:
        self.player.pause()
        self.tick(3)
        self.fake.calls.clear()
        self.player.load_url("https://example.com/track.opus")
        self.assertEqual(self.volumes(), [80])
        self.assertEqual(self.pauses(), [False])
        self.assert_idle_at_user_volume()

    def test_seek_during_fade_in_lands_on_user_volume(self) -> None:
        self.player.pause()
        self.run_fade()
        self.player.play()
        self.tick(3)
        self.fake.calls.clear()
        self.player.seek(12.0)
        self.assertEqual(self.volumes(), [80])
        self.assertEqual(self.pauses(), [])
        self.assertIn(("command", ("seek", "12.0", "absolute")), self.fake.calls)
        self.assert_idle_at_user_volume()

    def test_seek_during_fade_out_keeps_it_paused(self) -> None:
        self.player.pause()
        self.tick(3)
        self.fake.calls.clear()
        self.player.seek(12.0)
        self.assertEqual(self.volumes(), [0, 80])
        self.assertEqual(self.pauses(), [True])
        self.assertEqual(self.player.state, PlayState.PAUSED)
        self.assert_idle_at_user_volume()

    def test_stop_during_fade_restores_volume(self) -> None:
        self.player.pause()
        self.tick(3)
        self.fake.calls.clear()
        self.player.stop()
        self.assertEqual(self.volumes(), [80])
        self.assertEqual(self.pauses(), [])
        self.assertIn(("command", ("stop",)), self.fake.calls)
        self.assertEqual(self.player.state, PlayState.IDLE)
        self.assert_idle_at_user_volume()

    def test_shutdown_during_fade_restores_volume(self) -> None:
        self.player.pause()
        self.tick(3)
        self.fake.calls.clear()
        self.player.shutdown()
        self.assertEqual(self.volumes(), [80])
        self.assertEqual(self.pauses(), [])
        self.assertEqual(self.fake.calls[-1], ("terminate", None))
        self.assert_idle_at_user_volume()

    def test_no_signal_fires_during_the_ramp(self) -> None:
        # Player has no volume-changed signal; this checks that the ramp
        # emits nothing at all, and that the user's number is untouched.
        seen: list[str] = []
        p = self.player
        p.state_changed.connect(lambda s: seen.append("state"))
        p.position_changed.connect(lambda s: seen.append("position"))
        p.duration_changed.connect(lambda s: seen.append("duration"))
        p.speed_changed.connect(lambda s: seen.append("speed"))
        p.ended.connect(lambda: seen.append("ended"))
        p.error.connect(lambda s: seen.append("error"))

        p.pause()          # emits PAUSED once, before the ramp starts
        seen.clear()
        self.run_fade()
        self.assertEqual(seen, [])
        self.assertEqual(p._volume, 80)

        p.play()           # emits PLAYING once, before the ramp starts
        seen.clear()
        self.run_fade()
        self.assertEqual(seen, [])
        self.assertEqual(p._volume, 80)

    def test_fade_off_cuts_as_before(self) -> None:
        self.player.set_fade_on_pause(False)
        self.player.pause()
        self.assertEqual(self.fake.calls, [("pause", True)])
        self.assertFalse(self.player._fade_timer.isActive())

        self.fake.calls.clear()
        self.player._set_state(PlayState.PAUSED)
        self.player.play()
        self.assertEqual(self.fake.calls, [("pause", False)])

    def test_motion_off_cuts(self) -> None:
        with mock.patch.object(motion, "intensity",
                               return_value=motion.Intensity.OFF):
            self.player.pause()
            self.assertEqual(self.fake.calls, [("pause", True)])
            self.fake.calls.clear()
            self.player._set_state(PlayState.PAUSED)
            self.player.play()
        self.assertEqual(self.fake.calls, [("pause", False)])
        self.assertFalse(self.player._fade_timer.isActive())

    def test_motion_switched_off_mid_fade_in_drops_the_ramp_before_pausing(self) -> None:
        self.player.pause()
        self.run_fade()
        self.player.play()
        self.tick(3)
        self.fake.calls.clear()
        with mock.patch.object(motion, "intensity",
                               return_value=motion.Intensity.OFF):
            self.player.pause()
        self.assertEqual(self.volumes(), [80])
        self.assertEqual(self.pauses(), [True])
        self.assert_idle_at_user_volume()

    def test_plain_set_volume_is_unchanged_when_not_fading(self) -> None:
        self.player.set_volume(60)
        self.assertEqual(self.fake.calls, [("volume", 60)])
        self.player.set_volume(150)
        self.assertEqual(self.fake.calls[-1], ("volume", 100))
        self.assertEqual(self.player._volume, 100)

    def test_real_timer_runs_the_ramp(self) -> None:
        self.player.pause()
        self.assertTrue(self.player._fade_timer.isActive())
        deadline = time.monotonic() + 2.0
        while self.player._fade_dir and time.monotonic() < deadline:
            QTest.qWait(_FADE_TICK_MS)
        self.assertEqual(self.player._fade_dir, 0)
        self.assertEqual(self.pauses(), [True])
        self.assertEqual(self.volumes()[-1], 80)
        self.assertFalse(self.player._fade_timer.isActive())


class FadeRouterTests(_FadeCase):

    def test_router_forwards_the_setting_and_the_pause(self) -> None:
        router = PlaybackRouter()
        backend = MpvBackend()
        router.register(backend)

        router.set_fade_on_pause(False)
        self.assertFalse(backend.player._fade_on_pause)
        router.set_fade_on_pause(True)
        self.assertTrue(backend.player._fade_on_pause)

        backend.player._set_state(PlayState.PLAYING)
        router.pause()
        self.assertEqual(backend.player._fade_dir, -1)
        self.assertEqual(backend.player.state, PlayState.PAUSED)


if __name__ == "__main__":
    unittest.main()
