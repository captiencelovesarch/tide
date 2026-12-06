"""the beat analyzer on synthetic material with known kick times."""
import math
import os
import shutil
import struct
import tempfile
import unittest
import wave

import numpy as np

from tide import beat_map, kick_net
from tide.beat_map import (
    ATTACK_S, HOLD_S, SR, Analysis, Beat, BeatMap, Hit, analyze, analyze_target,
    decode_pcm, is_analyzable,
)


def _kick(t, hz=60.0, decay=0.04):
    phase = 2 * np.pi * (hz * t + 40.0 * decay * (1 - np.exp(-t / decay)))
    return np.sin(phase) * np.exp(-t / decay)


def _snare(t, rng, decay=0.08):
    n = np.diff(rng.standard_normal(t.size), prepend=0.0)
    return n * np.exp(-t / decay) * 0.5


def song(bpm=120.0, seconds=30.0, *, snare=True, hats=True, intro=2.0,
         extra=None, gain=None, jitter=0.0, seed=1):
    """kick on odd beats, snare on even ones, hats on eighths. ``extra``
    adds off-grid kicks at these fractions of a period after the given
    beat indices. ``jitter`` moves every kick by up to that many seconds,
    the way a live drummer drifts around the click."""
    rng = np.random.default_rng(seed)
    out = np.zeros(int(seconds * SR))
    t = np.arange(int(0.25 * SR)) / SR
    k, s = _kick(t), _snare(t, rng)
    h = _snare(t[: int(0.03 * SR)], rng, decay=0.01)
    kicks = []
    period = 60.0 / bpm
    pos, beat = intro, 0
    while pos < seconds - 0.3:
        start = int(pos * SR)
        g = gain(pos) if gain is not None else 1.0
        if beat % 2 == 0:
            at = pos + (rng.uniform(-jitter, jitter) if jitter else 0.0)
            ks = int(at * SR)
            out[ks:ks + k.size] += 0.8 * g * k[: out.size - ks]
            kicks.append(at)
        elif snare:
            out[start:start + s.size] += 0.35 * g * s[: out.size - start]
        if hats:
            for sub in (0.0, 0.5):
                hs = int((pos + sub * period) * SR)
                if hs + h.size < out.size:
                    out[hs:hs + h.size] += 0.12 * g * h
        if extra and beat in extra:
            at = pos + extra[beat] * period
            st = int(at * SR)
            out[st:st + k.size] += 0.8 * g * k[: out.size - st]
            kicks.append(at)
        pos += period
        beat += 1
    peak = np.abs(out).max() or 1.0
    return (out / peak * 0.9).astype(np.float32), sorted(kicks)


def nearest(times, t):
    times = np.asarray(times)
    if not times.size:
        return math.inf
    j = np.searchsorted(times, t)
    return min((abs(times[i] - t) for i in (j - 1, j) if 0 <= i < times.size),
               default=math.inf)


def pulsed(m):
    return [b for b in m.beats if b.pulse]


class AnalysisTest(unittest.TestCase):
    def test_tempo_and_beats_land_on_the_kicks(self):
        pcm, kicks = song(120.0)
        m = analyze(pcm)
        self.assertTrue(m.complete)
        self.assertAlmostEqual(m.tempo, 120.0, delta=2.5)
        self.assertGreater(m.confidence, 0.8)
        times = [b.time for b in m.beats]
        for t in kicks:
            self.assertLess(nearest(times, t), 0.015, f"kick at {t:.3f} has no beat")
        # kicks read stronger than the snares between them
        by_kick = [b.strength for b in m.beats if nearest(kicks, b.time) < 0.03 and b.time > 2.0]
        by_snare = [b.strength for b in m.beats if nearest(kicks, b.time) > 0.2 and b.time > 2.5]
        self.assertGreater(min(by_kick), max(by_snare))

    def test_identical_kicks_get_identical_strength(self):
        pcm, kicks = song(140.0, snare=False, hats=False)
        m = analyze(pcm)
        strengths = np.array([b.strength for b in m.beats if nearest(kicks, b.time) < 0.03])
        self.assertGreater(strengths.mean(), 0.8)
        self.assertLess(strengths.std() / strengths.mean(), 0.1)

    def test_a_kick_only_song_pulses_on_its_kicks(self):
        # a kick a second counts as beats one and three at 120, or as
        # every beat at 60: the grid may run at either, every kick is on
        # it, and a beat between two kicks does not pulse
        pcm, kicks = song(120.0, snare=False, hats=False)
        m = analyze(pcm)
        self.assertLess(min(abs(m.tempo - 60.0), abs(m.tempo - 120.0)), 1.5)
        times = [b.time for b in m.beats if b.time > 2.5 and b.strength > 0.0]
        for t in kicks[1:]:
            self.assertLess(nearest(times, t), 0.015)
        self.assertLessEqual(len(times), len(kicks) + 1)

    def test_onset_lead_is_calibrated(self):
        offsets = []
        for bpm, shift in ((90.0, 0.0), (120.0, 0.004), (150.0, 0.008)):
            pcm, kicks = song(bpm, snare=False, hats=False, intro=2.0 + shift)
            m = analyze(pcm)
            times = [b.time for b in m.beats]
            for t in kicks:
                j = int(np.argmin(np.abs(np.array(times) - t)))
                offsets.append(times[j] - t)
        self.assertLess(abs(np.median(offsets)), 0.005)
        self.assertLess(np.percentile(np.abs(offsets), 90), 0.010)

    def test_a_ramp_in_volume_keeps_the_grid_and_orders_strength(self):
        pcm, kicks = song(100.0, gain=lambda pos: 0.3 + 0.7 * min(1.0, pos / 25.0))
        m = analyze(pcm)
        times = [b.time for b in m.beats]
        for t in kicks:
            self.assertLess(nearest(times, t), 0.015)
        early = [b.strength for b in m.beats if 2.0 < b.time < 8.0 and nearest(kicks, b.time) < 0.03]
        late = [b.strength for b in m.beats if 22.0 < b.time < 29.0 and nearest(kicks, b.time) < 0.03]
        self.assertLess(np.mean(early), np.mean(late))
        self.assertLess(m.swell_at(5.0), m.swell_at(26.0))

    def test_fast_music_pulses_on_the_kicks_not_twice_as_often(self):
        pcm, kicks = song(174.0)
        m = analyze(pcm)
        grid = np.arange(5.0, 25.0, 0.002)
        values = np.array([m.value_at(p) for p in grid])
        rising = grid[1:][(values[1:] > 0.6) & (values[:-1] <= 0.6)]   # one crossing per pulse
        expected = [t for t in kicks if 5.0 <= t <= 25.0]
        self.assertAlmostEqual(len(rising), len(expected), delta=1)
        for t in expected:
            self.assertLess(nearest(rising, t), 0.05)
        # and never a pulse on the snare between two kicks
        snares = [(a + b) / 2 for a, b in zip(expected, expected[1:])]
        for t in snares:
            self.assertGreater(nearest(rising, t), 0.15)

    def test_silence_and_noise_earn_no_grid(self):
        quiet = analyze(np.zeros(int(20 * SR), dtype=np.float32))
        self.assertEqual(quiet.beats, ())
        self.assertEqual(quiet.hits, ())
        self.assertEqual(quiet.value_at(5.0), 0.0)
        noise = analyze(np.random.default_rng(2).standard_normal(int(20 * SR)).astype(np.float32) * 0.3)
        self.assertLess(noise.confidence, beat_map.CONFIDENCE_FLOOR)
        self.assertEqual(noise.beats, ())

    def test_syncopated_kick_survives_as_a_hit(self):
        extra = {b: 0.5 for b in range(8, 60, 8)}
        pcm, kicks = song(110.0, extra=extra)
        m = analyze(pcm)
        offgrid = [t for t in kicks if nearest([b.time for b in m.beats], t) > 0.1]
        self.assertGreaterEqual(len(offgrid), 3)
        hit_times = [h.time for h in m.hits]
        for t in offgrid:
            self.assertLess(nearest(hit_times, t), 0.02, f"off-grid kick at {t:.3f} lost")
        # and no phantom hits elsewhere
        self.assertLessEqual(len(m.hits), len(offgrid) + 2)

    def test_a_kick_between_grid_slots_still_pulses(self):
        # a fifth of a beat after the snare: too far to be the snare's beat,
        # too near to have counted as off-grid before. it fell between.
        extra = {b: 0.2 for b in range(9, 60, 8)}
        pcm, kicks = song(110.0, extra=extra)
        m = analyze(pcm)
        events = sorted([b.time for b in pulsed(m)] + [h.time for h in m.hits])
        for t in kicks:
            if t > 2.5:
                self.assertLess(nearest(events, t), 0.02, f"kick at {t:.3f} has no pulse")

    def test_a_loose_drummer_gets_a_pulse_on_every_kick(self):
        # the grid is even; the drummer is not. the pulse follows the drum.
        pcm, kicks = song(120.0, seconds=40.0, jitter=0.03, seed=4)
        m = analyze(pcm)
        events = sorted([b.time for b in pulsed(m) if b.strength > 0.5] + [h.time for h in m.hits])
        offsets = [nearest(events, t) for t in kicks if t > 2.5]
        self.assertLess(np.percentile(offsets, 90), 0.012)
        self.assertLess(max(offsets), 0.025)

    def test_a_ringing_bass_note_off_the_grid_is_not_a_kick(self):
        pcm, kicks = song(110.0, seconds=30.0)
        period = 60.0 / 110.0
        # a plucked string: a low note with its overtones, ringing on. (a
        # bare sine this low that starts within one cycle is something
        # else, an 808, and that one does pulse.)
        t = np.arange(int(0.6 * SR)) / SR
        note = sum(np.sin(2 * np.pi * 50.0 * h * t) / h for h in (1, 2, 3))
        note *= np.minimum(1.0, t / 0.008) * np.exp(-t / 1.5) / np.abs(note).max()
        note[-int(0.05 * SR):] *= np.linspace(1.0, 0.0, int(0.05 * SR))
        notes = []
        for b in range(4, 48, 4):
            at = 2.0 + (b + 0.5) * period        # the "and" after a kick, once a bar
            st = int(at * SR)
            pcm[st:st + note.size] += 0.55 * note[: pcm.size - st]
            notes.append(at)
        m = analyze(pcm)
        events = sorted([b.time for b in pulsed(m) if b.strength > 0.3] + [h.time for h in m.hits])
        for at in notes:
            self.assertGreater(nearest(events, at), 0.05, f"bass note at {at:.3f} pulsed")

    def test_partial_prefix_agrees_with_the_final_map(self):
        pcm, kicks = song(120.0, seconds=40.0)
        full = analyze(pcm)
        an = Analysis()
        block = int(2 * SR)
        for start in range(0, int(20 * SR), block):
            an.push(pcm[start:start + block])
        partial = an.build(False)
        self.assertFalse(partial.complete)
        self.assertLess(partial.duration, 21.0)
        early = [b.time for b in full.beats if 2.5 < b.time < 15.0]
        pt = [b.time for b in partial.beats]
        for t in early:
            self.assertLess(nearest(pt, t), 0.02)
        self.assertIsNone(partial.value_at(30.0))
        self.assertIsNotNone(full.value_at(30.0))


class ShapeTest(unittest.TestCase):
    def one(self, strength=1.0, swell=1.0, period=0.5, phase=0, hits=()):
        return BeatMap(10.0, True, 60.0 / period, 1.0,
                       (Beat(5.0, strength, phase, period),), tuple(hits),
                       (swell,) * 42)

    def test_peaks_on_the_beat_and_never_after(self):
        m = self.one()
        grid = np.arange(4.8, 5.6, 0.0005)
        values = [m.value_at(p) for p in grid]
        peak_at = grid[int(np.argmax(values))]
        self.assertGreaterEqual(peak_at, 5.0 - 0.0006)
        self.assertLessEqual(peak_at, 5.0 + HOLD_S + 0.0006)
        self.assertAlmostEqual(m.value_at(5.0), 1.0)
        self.assertAlmostEqual(m.value_at(5.0 - ATTACK_S), 0.25)
        self.assertLess(m.value_at(5.0 - ATTACK_S / 2), m.value_at(5.0))
        self.assertLess(m.value_at(5.3), m.value_at(5.1))

    def test_swell_sets_floor_and_depth(self):
        loud, quiet, silent = self.one(swell=1.0), self.one(swell=0.4), self.one(swell=0.0)
        self.assertAlmostEqual(loud.value_at(3.0), 0.25)
        self.assertAlmostEqual(quiet.value_at(3.0), 0.10)
        self.assertAlmostEqual(silent.value_at(3.0), 0.0)
        self.assertAlmostEqual(loud.value_at(5.0), 1.0)
        self.assertAlmostEqual(quiet.value_at(5.0), 0.10 + 0.90 * 0.70)
        self.assertAlmostEqual(silent.value_at(5.0), 0.5)

    def test_release_follows_the_beat_period(self):
        fast, slow = self.one(period=0.3), self.one(period=1.0)
        age = 5.0 + HOLD_S + 0.15
        self.assertLess(fast.value_at(age), slow.value_at(age))
        self.assertAlmostEqual(fast.value_at(5.0), slow.value_at(5.0))

    def test_beats_marked_off_ride_under(self):
        m = BeatMap(10.0, True, 170.0, 1.0,
                    tuple(Beat(4.0 + i * 0.353, 1.0, i % 4, 0.353, i % 2 == 0) for i in range(8)),
                    (), (1.0,) * 42)
        peaks = [m.value_at(b.time) for b in m.beats]
        for i, value in enumerate(peaks):
            if i % 2 == 0:
                self.assertGreater(value, 0.9)
            else:
                self.assertLess(value, 0.9)

    def test_speed_stretches_the_attack_in_media_time(self):
        m = self.one()
        self.assertAlmostEqual(m.value_at(5.0 - ATTACK_S * 2.0, speed=2.0), 0.25)
        self.assertGreater(m.value_at(5.0 - ATTACK_S * 1.0, speed=2.0), 0.25)
        self.assertIsNone(m.value_at(5.0, speed=0.0))

    def test_outside_coverage_is_none(self):
        m = self.one()
        self.assertIsNone(m.value_at(-1.0))
        self.assertIsNone(m.value_at(10.5))
        self.assertIsNotNone(m.value_at(10.1))
        self.assertIsNone(m.value_at(float("nan")))

    def test_hits_pulse_too(self):
        m = self.one(hits=(Hit(7.0, 0.8),))
        self.assertAlmostEqual(m.value_at(7.0), 0.25 + 0.75 * 0.8)


def run_of_kicks(seconds=8.0, beat=0.5, between=3, strength=1.0, grid=True, weigh=None):
    """a kick every beat / (between + 1), from 1 s to 1 s before the end:
    the ones on the beat are grid beats, the ones between are hits."""
    beats, hits = [], []
    step = beat / (between + 1)
    for k in range(int(round((seconds - 2.0) / step))):
        t = 1.0 + k * step
        level = weigh(k) if weigh else strength
        if grid and k % (between + 1) == 0:
            beats.append(Beat(t, level, (k // (between + 1)) % 4, beat))
        else:
            hits.append(Hit(t, level))
    return BeatMap(seconds, True, 60.0 / beat, 1.0, tuple(beats), tuple(hits),
                   (1.0,) * (int(seconds * 4) + 2))


def flashes(m, start, end, speed=1.0, fps=240.0, jump=0.3):
    """the peaks of the rendered pulse that stand `jump` over the dip before them."""
    v = [m.value_at(start + i * speed / fps, speed) for i in range(int((end - start) / speed * fps))]
    out, low = [], v[0]
    for i in range(1, len(v) - 1):
        low = min(low, v[i])
        if v[i] >= v[i - 1] and v[i] > v[i + 1]:
            if v[i] - low >= jump:
                out.append(start + i * speed / fps)
            low = v[i]
    return out


class CrowdTest(unittest.TestCase):
    """kicks too fast to show one by one fuse into a rumble."""

    def off(self):
        keep = (beat_map.TREMOR, beat_map.LIFT)
        beat_map.TREMOR, beat_map.LIFT = 1.0, 0.0
        self.addCleanup(lambda: (setattr(beat_map, "TREMOR", keep[0]), setattr(beat_map, "LIFT", keep[1])))

    def test_a_steady_beat_is_left_alone(self):
        for beat in (0.5, 0.34):
            m = run_of_kicks(beat=beat, between=0)
            beats, hits, lift = m.shown()[:3]
            self.assertEqual(beats, tuple(b.strength for b in m.beats))
            self.assertEqual(max(lift, default=0.0), 0.0)
            self.assertEqual(m.lift_at(4.0), 0.0)

    def test_a_lone_double_kick_is_two_pulses(self):
        m = BeatMap(8.0, True, 120.0, 1.0, tuple(Beat(1.0 + 0.5 * k, 1.0, k % 4, 0.5) for k in range(12)),
                    (Hit(3.1, 0.9),), (1.0,) * 34)
        beats, hits = m.shown()[:2]
        self.assertEqual(hits, (0.9,))
        self.assertEqual(set(beats), {1.0})

    def test_the_kicks_between_the_beats_fuse(self):
        m = run_of_kicks()                                   # 8 kicks a second, a beat every half
        beats, hits = m.shown()[:2]
        self.assertEqual(set(beats), {1.0})
        for h, level in zip(m.hits, hits):
            if 2.0 < h.time < 6.0:
                self.assertAlmostEqual(level, beat_map.TREMOR)

    def test_the_level_lifts_under_the_run_and_comes_back_down(self):
        m = run_of_kicks(seconds=12.0)
        self.assertAlmostEqual(m.lift_at(5.0 + 0.28), beat_map.LIFT, delta=0.02)   # between two beats
        self.assertLess(m.lift_at(0.2), 0.02)
        self.assertEqual(m.lift_at(11.9), 0.0)
        self.assertAlmostEqual(m.value_at(11.9), 0.25, delta=0.01)                 # the swell's floor

    def test_the_rumble_lets_go_just_ahead_of_a_whole_pulse(self):
        m = run_of_kicks()
        held = m.lift_at(4.0 + 0.28)
        self.assertLess(m.lift_at(4.5 - ATTACK_S), 0.5 * held)
        self.assertLess(m.value_at(4.5 - ATTACK_S), m.value_at(4.0 + 0.28))
        self.assertGreater(m.value_at(4.5), 0.95)

    def test_a_fast_run_does_not_strobe_and_its_beats_still_land(self):
        m = run_of_kicks(beat=0.4, between=1)                # 5 kicks a second
        landed = flashes(m, 2.0, 6.0)
        self.assertEqual(len(landed), 10)
        for t in landed:
            self.assertLess(nearest([b.time for b in m.beats], t), 0.03)
        self.off()
        self.assertGreater(len(flashes(run_of_kicks(beat=0.4, between=1), 2.0, 6.0)), 16)

    def test_whole_pulses_keep_their_distance_and_lean_on_the_bar(self):
        m = run_of_kicks(beat=0.2, between=0)                # a grid too fast to show: 300 bpm
        beats = m.shown()[0]
        for b, level in zip(m.beats, beats):
            if 2.0 < b.time < 6.0:
                if b.phase in (0, 2):
                    self.assertEqual(level, 1.0)
                else:
                    self.assertLess(level, 0.6)

    def test_without_a_grid_the_hardest_kicks_stay_whole(self):
        m = run_of_kicks(grid=False, weigh=lambda k: 0.9 if k % 4 == 0 else 0.6)
        hits = m.shown()[1]
        for k, (h, level) in enumerate(zip(m.hits, hits)):
            if 2.0 < h.time < 6.0:
                if k % 4 == 0:
                    self.assertEqual(level, 0.9)
                else:
                    self.assertAlmostEqual(level, 0.6 * beat_map.TREMOR)

    def test_crowding_is_counted_in_wall_time(self):
        m = run_of_kicks()                                   # 8 a second at speed 1
        self.assertEqual(m.shown(0.25)[1], tuple(h.strength for h in m.hits))   # 2 a second
        self.assertEqual(max(m.shown(0.25)[2], default=0.0), 0.0)
        calm = run_of_kicks(beat=0.6, between=1)             # 3.3 a second: fine at speed 1
        self.assertEqual(calm.shown(1.0)[1], tuple(h.strength for h in calm.hits))
        fast = [v for h, v in zip(calm.hits, calm.shown(2.0)[1]) if 2.0 < h.time < 6.0]
        self.assertLess(max(fast), 0.5)                      # 6.7 a second at double speed

    def test_heat_climbs_through_a_run_and_cools_after_it(self):
        run = run_of_kicks()                                 # kicks from 1 s to 7 s
        m = BeatMap(14.0, True, run.tempo, 1.0, run.beats, run.hits, (1.0,) * 58)
        self.assertEqual(m.heat_at(0.5), 0.0)
        early, mid, late = m.heat_at(1.6), m.heat_at(3.0), m.heat_at(5.8)
        self.assertLess(early, 0.5)
        self.assertGreater(mid, early + 0.2)
        self.assertGreater(late, 0.9)
        self.assertLess(m.heat_at(8.0), late)
        self.assertGreater(m.heat_at(8.0), 0.05)             # still cooling a second on
        self.assertLess(m.heat_at(13.0), 0.02)

    def test_a_burst_or_a_busy_pattern_fuses_but_does_not_warm(self):
        beats = tuple(Beat(1.0 + 0.5 * k, 1.0, k % 4, 0.5) for k in range(12))
        steady = BeatMap(8.0, True, 120.0, 1.0, beats, (), (1.0,) * 34)
        self.assertEqual(max(steady.shown()[5], default=0.0), 0.0)
        burst = BeatMap(8.0, True, 120.0, 1.0, beats,
                        (Hit(3.125, 0.9), Hit(3.25, 0.9), Hit(3.375, 0.9)), (1.0,) * 34)
        self.assertLess(max(burst.shown()[1]), 0.9)          # the burst fuses
        self.assertLess(max(burst.shown()[5]), 0.05)         # and is over before it warms
        # two quick kicks after every beat, all song long: crowded, at a
        # little over 4 a second, but never a run
        busy = BeatMap(9.0, True, 60.0 / 0.7, 1.0,
                       tuple(Beat(1.0 + 0.7 * k, 1.0, k % 4, 0.7) for k in range(10)),
                       tuple(Hit(1.0 + 0.7 * k + d, 0.9) for k in range(10) for d in (0.12, 0.24)),
                       (1.0,) * 38)
        self.assertLess(max(busy.shown()[1]), 0.8)           # its quick kicks fuse
        self.assertLess(max(busy.shown()[5]), 0.1)

    def test_heat_is_counted_in_wall_time_too(self):
        m = run_of_kicks()
        self.assertEqual(m.heat_at(5.0, speed=0.25), 0.0)    # 2 kicks a second: no run at all
        self.assertGreater(m.heat_at(5.0), 0.9)

    def test_the_map_itself_is_untouched(self):
        m = run_of_kicks()
        before = m.payload()
        m.value_at(4.0)
        self.assertEqual(m.payload(), before)
        self.assertEqual(BeatMap.from_payload(before).shown(), m.shown())


class LoudnessTest(unittest.TestCase):
    """the full-mix level the seek bar draws as a waveform."""

    def test_loudness_covers_the_song_and_follows_its_level(self):
        pcm, _kicks = song(120.0, seconds=20.0, gain=lambda pos: 0.2 if pos < 10.0 else 1.0)
        m = analyze(pcm)
        self.assertEqual(m.loudness_rate, beat_map.LOUDNESS_RATE)
        self.assertAlmostEqual(len(m.loudness) / m.loudness_rate, m.duration, delta=0.2)
        self.assertTrue(all(0.0 <= v <= 1.0 for v in m.loudness))
        rate = m.loudness_rate
        quiet = np.mean(m.loudness[int(3 * rate):int(9 * rate)])
        loud = np.mean(m.loudness[int(12 * rate):int(19 * rate)])
        self.assertLess(quiet, 0.5 * loud)

    def test_a_partial_map_has_loudness_up_to_its_frontier(self):
        pcm, _kicks = song(120.0, seconds=20.0)
        an = Analysis()
        an.push(pcm[: int(8 * SR)])
        part = an.build(False)
        self.assertAlmostEqual(len(part.loudness) / part.loudness_rate, part.duration, delta=0.2)

    def test_round_trip_and_older_payloads(self):
        pcm, _kicks = song(120.0, seconds=10.0)
        m = analyze(pcm)
        back = BeatMap.from_payload(m.payload())
        self.assertEqual(len(back.loudness), len(m.loudness))
        for a, b in zip(m.loudness, back.loudness):
            self.assertAlmostEqual(a, b, places=3)
        older = {k: v for k, v in m.payload().items() if k not in ("loudness", "loudness_rate")}
        self.assertEqual(BeatMap.from_payload(older).loudness, ())
        self.assertIsNone(BeatMap.from_payload({**m.payload(), "loudness": [1.5]}))


def bassline(seconds, bpm=100.0):
    """a plucked bass note on every beat and a pad chord every bar: music
    with no drums in it."""
    out = np.zeros(int(seconds * SR))
    period = 60.0 / bpm
    t = np.arange(int(0.9 * period * SR)) / SR
    roots = [41.2, 49.0, 55.0, 36.7]
    for k, pos in enumerate(np.arange(0.5, seconds - 1.0, period)):
        f = roots[(k // 4) % 4]
        note = sum(np.sin(2 * np.pi * f * h * t) / h for h in (1, 2, 3))
        note *= np.minimum(1.0, t / 0.010) * np.exp(-t / 0.5)
        note *= np.minimum(1.0, (t[-1] - t) / 0.03)       # damped, not cut: no click
        st = int(pos * SR)
        out[st:st + note.size] += 0.5 * note[: out.size - st]
        if k % 4 == 0:
            tb = np.arange(int(4 * period * SR)) / SR
            pad = sum(np.sin(2 * np.pi * f * 4 * r * tb) for r in (1.0, 1.26, 1.5))
            pad *= np.minimum(1.0, tb / 0.3) * np.minimum(1.0, (tb[-1] - tb) / 0.3) * 0.08
            out[st:st + pad.size] += pad[: out.size - st]
    return (out / np.abs(out).max() * 0.9).astype(np.float32)


class DrumlessTest(unittest.TestCase):
    """drums, then bass notes and pads with no drums, then drums again."""

    @classmethod
    def setUpClass(cls):
        first, k1 = song(100.0, seconds=15.0, intro=0.5)
        last, k2 = song(100.0, seconds=15.0, intro=0.5, seed=5)
        cls.pcm = np.concatenate((first, bassline(15.0), last))
        cls.kicks = [t for t in k1 + [t + 30.0 for t in k2] if 2.0 < t < 14.0 or 32.0 < t < 44.0]
        cls.notes = [15.5 + 0.6 * k for k in range(23)]
        cls.map = analyze(cls.pcm)

    def test_a_drumless_bridge_pulses_softly_on_its_beat(self):
        # the bass notes look like kicks to the low band, but nothing near
        # them is surely a kick: none gets a kick's pulse, the steady ones
        # get a soft one, on the note
        m = self.map
        self.assertEqual([h.time for h in m.hits if 15.0 <= h.time <= 30.0], [])
        bridge = [b for b in pulsed(m) if 15.0 <= b.time <= 30.0]
        self.assertGreaterEqual(len(bridge), 15)
        for b in bridge:
            self.assertGreaterEqual(b.strength, beat_map.SOFT_LOW)
            self.assertLessEqual(b.strength, beat_map.SOFT_TOP)
            self.assertLess(nearest(self.notes, b.time), 0.04, f"soft pulse at {b.time:.3f} is on no note")

    def test_the_drums_either_side_still_pulse_in_full(self):
        m = self.map
        full = sorted([b.time for b in pulsed(m) if b.strength >= beat_map.KICK_FLOOR]
                      + [h.time for h in m.hits])
        for t in self.kicks:
            self.assertLess(nearest(full, t), 0.02, f"kick at {t:.3f} has no pulse")

    def test_the_beats_right_after_the_drums_stop_stay_dark(self):
        # a rest in a drum pattern is a rest: the soft pulses wait a bar
        # and a bit before they take the drums for gone
        events = [b.time for b in pulsed(self.map)] + [h.time for h in self.map.hits]
        self.assertEqual([t for t in events if 15.0 <= t <= 17.0], [])

    def test_soft_pulses_change_nothing_else(self):
        m = self.map
        top = beat_map.SOFT_TOP
        beat_map.SOFT_TOP = 0.0
        try:
            off = analyze(self.pcm)
        finally:
            beat_map.SOFT_TOP = top
        self.assertEqual(off.hits, m.hits)
        self.assertEqual([(b.time, b.phase, b.period) for b in off.beats],
                         [(b.time, b.phase, b.period) for b in m.beats])
        self.assertEqual([b for b in pulsed(off)],
                         [b for b, was in zip(m.beats, off.beats) if was.pulse])
        self.assertEqual([b.time for b in pulsed(off) if 15.0 <= b.time <= 30.0], [])


class SoftPulseTest(unittest.TestCase):
    """the soft pulse rule on made-up odds: a beat every 50 frames."""

    def setUp(self):
        n = 2000
        self.grid = np.arange(100, 1900, 50)
        self.times = (self.grid * beat_map.HOP + beat_map.N_FFT / 2.0) / SR
        self.periods = [50 * beat_map.HOP / SR] * self.grid.size
        self.odds = np.zeros((n, len(kick_net.OUTPUTS)), dtype=np.float32)
        self.beat = kick_net.OUTPUTS.index("beat")
        self.kick = kick_net.OUTPUTS.index("kick")
        self.snare = kick_net.OUTPUTS.index("snare")
        self.odds[self.grid, self.beat] = 0.9
        self.hit = np.zeros(n)
        self.hit[self.grid] = 0.6

    def soft(self, strengths=None):
        if strengths is None:
            strengths = np.zeros(self.grid.size)
        return beat_map._soft(self.grid, self.times, self.periods, strengths, self.odds, self.hit)

    def test_a_steady_beat_with_no_drums_pulses_softly(self):
        out = self.soft()
        self.assertTrue(np.all(out >= beat_map.SOFT_LOW))
        self.assertTrue(np.all(out <= beat_map.SOFT_TOP))
        self.assertLess(beat_map.SOFT_TOP, beat_map.KICK_FLOOR)

    def test_a_bigger_rise_pulses_harder(self):
        self.hit[self.grid[5]] = 1.0
        out = self.soft()
        self.assertAlmostEqual(out[5], beat_map.SOFT_TOP)
        self.assertLess(out[4], out[5])

    def test_a_beat_the_music_does_not_rise_on_stays_dark(self):
        self.hit[self.grid[7]] = 0.5 * beat_map.SOFT_HIT
        out = self.soft()
        self.assertEqual(out[7], 0.0)
        self.assertGreater(out[6], 0.0)

    def test_a_beat_with_a_kick_keeps_its_own_strength(self):
        strengths = np.zeros(self.grid.size)
        strengths[3] = 0.9
        self.assertEqual(self.soft(strengths)[3], 0.0)

    def test_a_sure_drum_keeps_the_beats_after_it_dark(self):
        self.odds[self.grid[10], self.kick] = 0.9
        out = self.soft()
        back = max(beat_map.DRUMS_BACK_BEATS * self.periods[0], beat_map.DRUMS_BACK_S)
        for j, t in enumerate(self.times):
            since = t - self.times[10]
            dark = -beat_map.DRUMS_AHEAD_BEATS * self.periods[0] <= since <= back
            self.assertEqual(out[j] == 0.0, dark, f"beat {j}, {since:+.2f} s from the drum")

    def test_one_drum_the_net_doubts_is_not_drums_and_two_are(self):
        self.odds[self.grid[10], self.snare] = 0.55
        self.assertTrue(np.all(self.soft() > 0.0))
        self.odds[self.grid[11], self.snare] = 0.55
        out = self.soft()
        self.assertEqual(out[12], 0.0)
        self.assertGreater(out[30], 0.0)

    def test_a_stray_beat_or_two_is_not_a_beat(self):
        # a voice: the net hears a beat here and there, never a run of them
        self.odds[:, self.beat] = 0.0
        self.odds[self.grid[[8, 20]], self.beat] = 0.9
        self.assertTrue(np.all(self.soft() == 0.0))

    def test_a_dip_in_a_steady_beat_still_pulses(self):
        self.odds[self.grid[15], self.beat] = beat_map.SOFT_BEAT_MIN + 0.05
        self.assertGreater(self.soft()[15], 0.0)
        self.odds[self.grid[15], self.beat] = 0.0
        self.assertEqual(self.soft()[15], 0.0)

    def test_off_is_off(self):
        top = beat_map.SOFT_TOP
        beat_map.SOFT_TOP = 0.0
        try:
            self.assertTrue(np.all(self.soft() == 0.0))
        finally:
            beat_map.SOFT_TOP = top


class FastKickTest(unittest.TestCase):
    def test_a_fast_four_on_the_floor_pulses_every_kick(self):
        # the grid may lock at half speed; the kicks still each get one
        period = 60.0 / 170.0
        out = np.zeros(int(20 * SR))
        t = np.arange(int(0.25 * SR)) / SR
        k = _kick(t)
        h = _snare(t[: int(0.03 * SR)], np.random.default_rng(1), decay=0.01)
        kicks = []
        for pos in np.arange(1.0, 19.5, period):
            st = int(pos * SR)
            out[st:st + k.size] += 0.8 * k[: out.size - st]
            kicks.append(pos)
            hs = int((pos + period / 2) * SR)
            out[hs:hs + h.size] += 0.12 * h[: out.size - hs]
        m = analyze((out / np.abs(out).max() * 0.9).astype(np.float32))
        events = sorted([b.time for b in pulsed(m)] + [h.time for h in m.hits])
        for t in kicks:
            if t > 2.0:
                self.assertLess(nearest(events, t), 0.02, f"kick at {t:.3f} has no pulse")


class MergeTest(unittest.TestCase):
    def test_a_rising_double_kick_run_gives_a_pulse_per_pair(self):
        # each kick a little louder than the last: measured from the last
        # kept one, the whole run used to slide into a single pulse
        run = [(i, 1.0 + 0.08 * i, 0.4 + 0.08 * i, 0.9) for i in range(8)]
        kept = beat_map._merge(run)
        self.assertEqual([round(t, 2) for _f, t, _s in kept], [1.0, 1.16, 1.32, 1.48])
        self.assertAlmostEqual(kept[-1][2], 0.4 + 0.08 * 7)

    def test_a_soft_ghost_before_the_kick_gives_way(self):
        kept = beat_map._merge([(0, 1.0, 0.3, 0.9), (1, 1.06, 1.0, 0.95)])
        self.assertEqual(kept, [(1, 1.06, 1.0)])

    def test_a_first_hit_the_model_doubts_gives_way(self):
        kept = beat_map._merge([(0, 1.0, 0.8, 0.2), (1, 1.05, 0.9, 0.9)])
        self.assertEqual(kept, [(1, 1.05, 0.9)])


class KickNetTest(unittest.TestCase):
    def test_the_weights_fit_the_layers(self):
        # tools/pulse_bench/ship.py writes kick_weights.py; a layout the
        # layers cannot read fails here
        pcm, _kicks = song(120.0, seconds=10.0)
        an = Analysis()
        an.push(pcm)
        odds = an.odds()
        self.assertEqual(odds.shape, (an.frames, len(kick_net.OUTPUTS)))
        self.assertTrue(np.all((odds >= 0.0) & (odds <= 1.0)))

    def test_a_song_heard_in_pieces_gets_the_same_odds(self):
        pcm, _kicks = song(120.0, seconds=24.0)
        whole = Analysis()
        whole.push(pcm)
        parts = Analysis()
        for start in range(0, pcm.size, 3 * SR):
            parts.push(pcm[start:start + 3 * SR])
            parts.odds()            # a partial map asks mid-song
        np.testing.assert_allclose(parts.odds(), whole.odds(), atol=1e-5)

    def test_both_ways_to_multiply_agree(self):
        # dot() picks the quicker of the two per machine
        rng = np.random.default_rng(5)
        a = rng.standard_normal((300, 7, 40)).astype(np.float32)
        w = rng.standard_normal((40, 9)).astype(np.float32)
        np.testing.assert_allclose(kick_net._dot_plain(a, w), kick_net._dot_blas(a, w), rtol=1e-4, atol=1e-4)

    def test_band_sums_match_the_whole_bank(self):
        rng = np.random.default_rng(6)
        for size in (beat_map.N_FFT, beat_map.WIDE_FFT):
            bank = beat_map._net_bank(size)
            mag = np.abs(rng.standard_normal((50, size // 2 + 1))).astype(np.float32)
            np.testing.assert_allclose(beat_map._band_sums(mag, beat_map._spans(bank)), mag @ bank.T,
                                       rtol=1e-5, atol=1e-5)

    def test_sliding_filters_hold_the_edges_like_scipy(self):
        x = np.random.default_rng(3).random((9000, 7)).astype(np.float32)
        for k, axis in ((17, 0), (5, 1)):
            got = beat_map._sliding(x, k, axis, np.median)
            pad = [(k // 2, k // 2) if a == axis else (0, 0) for a in range(2)]
            xp = np.pad(x, pad, mode="edge")
            for i, j in ((0, 0), (5, 3), (4095, 6), (4096, 2), (8999, 0), (8990, 6)):
                if axis == 0:
                    want = np.median(xp[i:i + k, j])
                else:
                    want = np.median(xp[i, j:j + k])
                self.assertAlmostEqual(float(got[i, j]), float(want), places=6)


class PayloadTest(unittest.TestCase):
    def test_round_trip(self):
        pcm, _kicks = song(120.0, seconds=12.0)
        m = analyze(pcm)
        back = BeatMap.from_payload(m.payload())
        self.assertIsNotNone(back)
        self.assertEqual(len(back.beats), len(m.beats))
        self.assertEqual(back.complete, m.complete)
        for a, b in zip(m.beats, back.beats):
            self.assertAlmostEqual(a.time, b.time, places=4)
            self.assertAlmostEqual(a.strength, b.strength, places=3)
            self.assertEqual(a.phase, b.phase)
            self.assertEqual(a.pulse, b.pulse)
        for p in (3.0, 5.25, 8.9):
            self.assertAlmostEqual(m.value_at(p), back.value_at(p), places=2)

    def test_garbage_is_a_miss(self):
        good = ShapeTest().one().payload()
        self.assertIsNotNone(BeatMap.from_payload(good))
        for bad in (None, [], {"version": 2}, {**good, "version": 1},
                    {**good, "beats": [[1, 2]]},
                    {**good, "beats": [[5.0, 1.0, 0, 0.5]]},
                    {**good, "beats": [[5.0, 1.5, 0, 0.5, 1]]},
                    {**good, "beats": [[5.0, 1.0, 7, 0.5, 1]]},
                    {**good, "beats": [[5.0, 1.0, 0, 0.5, 2]]},
                    {**good, "swell": [2.0]}, {**good, "duration": float("nan")},
                    {**good, "hits": [[3.0, 0.5], [2.0, 0.5]]}):
            self.assertIsNone(BeatMap.from_payload(bad))


class DecodeTest(unittest.TestCase):
    def test_only_urls_and_files_are_analyzable(self):
        self.assertFalse(is_analyzable(None))
        self.assertFalse(is_analyzable(""))
        self.assertFalse(is_analyzable("edl://foo"))
        self.assertFalse(is_analyzable("lavfi://amovie=x"))
        self.assertFalse(is_analyzable("/definitely/not/here.mp3"))
        self.assertFalse(is_analyzable("spotify:track:abc"))
        if shutil.which("ffmpeg"):
            self.assertTrue(is_analyzable("https://example.invalid/a.webm"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_decode_and_analyze_a_wav_file(self):
        pcm, kicks = song(120.0, seconds=16.0)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "kicks.wav")
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(SR)
                w.writeframes(struct.pack(f"<{pcm.size}h", *(pcm * 32767).astype(np.int16)))
            blocks = list(decode_pcm(path))
            decoded = np.concatenate(blocks)
            self.assertAlmostEqual(decoded.size / SR, 16.0, delta=0.05)
            partials = []
            m = analyze_target(path, on_partial=partials.append)
        self.assertTrue(m.complete)
        self.assertAlmostEqual(m.tempo, 120.0, delta=2.5)
        times = [b.time for b in m.beats]
        for t in kicks:
            self.assertLess(nearest(times, t), 0.02)
        self.assertGreaterEqual(len(partials), 1)
        self.assertFalse(partials[0].complete)


if __name__ == "__main__":
    unittest.main()
