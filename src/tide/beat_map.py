"""beat maps: the track's own audio, analyzed whole, driving the pulse.

the live detector judged every frame against the last two seconds of the
same song, so one kick scored differently depending on what came just
before it. this module instead decodes the stream tide is about to play
(ffmpeg, well ahead of realtime), scores the whole track at once, finds
its kicks, locks a beat grid to its tempo, and hands the ambient
controller a map it can schedule against the player clock. same beat,
same strength, every listen.

pure numpy + subprocess, no qt. beat_service.py owns the worker thread and
the cache; ui/ambient.py schedules the result.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import urllib.request

import numpy as np

from . import kick_net


SR = 22_050
N_FFT = 1024                 # 46 ms window: sharp enough for a kick's attack
HOP = 256                    # 11.6 ms frames
FRAME_S = HOP / SR
MAX_SECONDS = 20 * 60.0      # long mixes are analyzed this far and no further
DECODE_BLOCK_S = 2.0
# a stream whose url carries a sign-in is fetched here and fed to ffmpeg
FETCH_TIMEOUT_S = 15.0
FEED_CHUNK = 64 * 1024
MAX_SPOOL_BYTES = 512 * 1024 * 1024
PARTIAL_FIRST_S = 10.0       # first partial map after this much audio

LOW_HZ = (35.0, 160.0)       # the tracker's low band: it pulls the grid toward kicks
FULL_HZ = (30.0, 8000.0)     # periodicity reads the whole mix
BPM_MIN, BPM_MAX = 30.0, 240.0
BPM_PREFER = (70.0, 160.0)   # below the low end a tempo may double
TEMPO_PRIOR_BPM = 120.0
TEMPO_PRIOR_OCTAVES = 1.0
LOCAL_WINDOW_S = 8.0         # local tempo is read over this much audio...
LOCAL_HOP_S = 2.0            # ...every this often
LOCAL_DRIFT = 0.25           # a local period may stray this far from global
TIGHTNESS = 60.0             # dp penalty on off-tempo beat spacing
LOW_WEIGHT = 0.5             # share of the tracking score read from the low band
CONFIDENCE_FLOOR = 0.3       # below this the grid is not trusted: hits only
# the kick net also says where it hears the beat and the bar's first beat
# (it learned both from a beat tracker a thousand times its size). when it
# hears one, the grid follows it: on rendered songs of known tempo that
# grid is on the right level 89% of the time, the rise-only one 56%.
BEAT_HEARD = 0.3             # the net's surest beats must be this sure, or the rise decides
BEAT_WEIGHT = 0.5            # share of the tracking score read from the net's beat
BEAT_LAG_SHARE = 0.6         # the beat is the shortest lag this periodic against the best one
BEAT_FASTEST_BPM = 200.0     # ...and no faster than this: past it the net is counting half beats
LOW_SUM_FRAMES = 3           # a kick's rise is read over this many frames
MERGE_S = 0.1                # kicks this close are one pulse (see _merge)
FIRST_SHARE = 0.5
# a beat sits on its kick, not on the grid: the grid says which beat, the
# kick says when. a kick within this reach of a grid beat moves it.
SNAP_FRACTION = 0.15         # of the local period...
SNAP_MIN_S = 0.035           # ...but never less than this

# ---------- kicks ----------
# the pulse follows the drums, found first, with the grid only as a hint.
# a small net (kick_net.py) says, per frame, how sure it is of a kick and
# of a snare. tools/pulse_bench taught it from drum transcriptions of a
# couple of thousand songs and grades it on hand-labelled ones.
#
# the net reads two band spectrograms of the same frames: the narrow
# window's (sharp in time) and a wider one's (sharp in pitch). one band
# per wide bin up to ~90 hz, a sixth of an octave each from there.
WIDE_FFT = 2048
NET_BANDS = 48
NET_HZ = (32.3, 10_500.0)
# what the net's answers become. a peak over these odds is a drum. how
# hard the pulse hits is still read off the audio: the low band's rise at
# the drum ("punch") against the song's full kick.
NET_KICK = 0.25              # a peak of the kick odds this sure is a kick (on the bench: 0.25 shows 94.0% of kicks with 1.1 wrong pulses a minute, 0.3 93.3% and 0.9, 0.2 94.7% and 1.4)
NET_SNARE = 0.5
NET_REACH = 2                # a peak tops the odds this many frames either side
NET_LEAD_S = 0.0             # the net's timing against exact truth (pulse_bench)
PUNCH_REACH = 2              # the punch is read this many frames either side
PUNCH_SURE = 0.8             # "the song's full kick" is read from kicks this sure
# ...and it is one of the louder ones, not the loudest: a third of a
# song's kicks pulse at full strength and the typical one at nine tenths
KICK_REF_PERCENTILE = 65.0
KICK_FLOOR = 0.45            # a kick the net is sure of never pulses softer than this
# a snare pulses only when it has a kick's low end: this share of the full
# kick's punch, and never harder than SNARE_TOP
SNARE_PUNCH = 0.35
SNARE_TOP = 0.8
SNARE_CLEAR_S = 0.05         # ...and only clear of any kick
SURE_P = 0.5                 # odds that make a merged pair's first kick the pulse (see _merge)
# a stretch with no drums would go dark: a third of an everyday library is
# such stretches. there the beats themselves pulse, softly, where the net
# is sure of the beat and something in the music lands on it. never as
# strong as the weakest kick, and never among drums.
SOFT_TOP = 0.4               # the strongest a soft pulse gets (KICK_FLOOR is the weakest kick)
SOFT_LOW = 0.2               # ...and the weakest
SOFT_BEAT = 0.5              # beat odds that make a beat a sure one. a steady beat is
SOFT_AROUND = 4              # this many beats either side...
SOFT_STEADY = 3              # ...with this many sure ones among them (a voice gives a stray one or two)
SOFT_BEAT_MIN = 0.3          # the beat itself may dip to this where the beat is steady
SOFT_HIT = 0.2               # the rise at the beat against the song's big rises, at least
SOFT_REACH = 2               # frames either side of the beat that count as on it
DRUMS_BACK_BEATS = 4.5       # drums this far back keep the beats quiet: a bar and a bit, so the
DRUMS_BACK_S = 3.5           # rests of a sparse drum pattern stay rests (seconds, for a doubled grid)
DRUMS_AHEAD_BEATS = 0.5
DRUM_SURE = 0.6              # one kick or snare the net is this sure of is drums; an unsure one needs company
SWELL_WINDOW_S = 1.5
SWELL_RATE = 4.0
HALF_TIME_PERIOD_S = 0.4     # a beat faster than this releases over two beats' worth
# a rise that starts at t shows up in the frame whose window is just
# catching it at the trailing edge, so the frame center sits a little
# before the onset. measured on synthetic kicks (tools/pulse_lab.py
# --calibrate); tests/test_beat_map.py pins it.
ONSET_LEAD_S = 0.0086

# pulse shaping, in wall seconds
ATTACK_S = 0.048             # three render frames, peaking on the beat
HOLD_S = 0.02
RELEASE_FRACTION = 0.35      # of the pulse period...
RELEASE_MIN_S = 0.09         # ...clamped here
RELEASE_MAX_S = 0.26
HIT_RELEASE_S = 0.17
FLOOR_FROM_SWELL = 0.25
DEPTH_MIN = 0.5

# crowded pulses. kicks faster than a few a second stop reading as hits
# and start reading as a strobe. where they crowd they fuse into a rumble:
# the level lifts and holds, the kicks ride it as a tremor, and the pulses
# the bar leans on still land whole. the rumble ducks just ahead of each
# of those, the way a bass line ducks under a kick, so the whole pulse
# punches out of it.
CROWD_GAPS = 3               # the rate is read over this many gaps in a row
CROWD_FROM = 3.5             # pulses a wall second where they start to fuse...
CROWD_FULL = 5.5             # ...and where they are one rumble
TREMOR = 0.35                # what a fused kick keeps of its strength...
TREMOR_RELEASE_S = 0.08      # ...and how fast it lets go, so the run still flutters
ACCENT_GAP_S = 0.33          # the pulses that stay whole are this far apart at the least: three a second
# which stay whole: the harder kick, with a head start for a kick on the
# grid, more on the half bar, most on the one. small enough that a hard
# hit off the beat still wins over a soft kick on it
LEAN_GRID = 0.15
LEAN_THREE = 0.2
LEAN_ONE = 0.3
CROWD_BRIDGE_S = 0.45        # a wait this long between two crowded pulses ends the rumble
LIFT = 0.45                  # how far a full rumble lifts the level
LIFT_SMOOTH_S = 0.35
LIFT_RATE = 30.0             # lift samples a media second
DUCK = 0.75                  # how much of the lift lets go ahead of a whole pulse
DUCK_LEAD_S = 0.16           # ...starting this long before it (wall seconds)
DUCK_BACK_S = 0.22           # ...and back up this long after
# heat: how long the kicks have kept coming fast, for anything that wants
# to glow hotter the longer they do. it is read over a wider stretch than
# the rumble (a busy pattern with a burst on every beat fuses, but is not
# a run), and it climbs and cools slowly: a burst does not warm, a long
# run gets hot
HEAT_WINDOW_S = 1.5          # the pulses in this long a stretch (wall seconds)...
HEAT_FROM = 4.5              # ...start to warm at this many a second
HEAT_FULL = 6.0              # ...and are fully hot at this many
HEAT_UP_S = 1.2
HEAT_DOWN_S = 0.9
HEAT_RATE = 10.0             # heat samples a media second

MAX_BEATS = 40_000
MAX_HITS = 40_000
MAX_SWELL = 40_000
MAX_LOUDNESS = 40_000
# the whole mix's level, unsmoothed, for drawing the song as a waveform
# (the seek bar). swell is the kick band, smoothed: it follows the drums.
LOUDNESS_RATE = 16.0         # values per media second
LOUDNESS_REF_PERCENTILE = 99.0
COVER_SLACK_S = 0.25

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*)://")


def _bins(lo_hz: float, hi_hz: float) -> tuple[int, int]:
    hz = SR / N_FFT
    lo = max(1, int(round(lo_hz / hz)))
    hi = min(N_FFT // 2, int(round(hi_hz / hz))) + 1
    return lo, max(lo + 1, hi)


_LOW = _bins(*LOW_HZ)
_FULL = _bins(*FULL_HZ)
_WINDOW = np.hanning(N_FFT).astype(np.float32)
_WIDE_WINDOW = np.hanning(WIDE_FFT).astype(np.float32)


def _net_bank(n_fft: int) -> np.ndarray:
    """NET_BANDS triangles over an n_fft frame's bins. centres step by a
    wide bin while that is the larger step, then by equal ratios up to
    NET_HZ[1]; a triangle too narrow to hold a bin reads the nearest one."""
    step = SR / WIDE_FFT
    linear = [NET_HZ[0]]
    while True:
        rest = NET_BANDS + 1 - len(linear)
        ratio = (NET_HZ[1] / linear[-1]) ** (1.0 / rest)
        if linear[-1] * (ratio - 1.0) >= step:
            break
        linear.append(linear[-1] + step)
    edges = np.array([linear[0] - step] + linear
                     + [linear[-1] * ratio ** k for k in range(1, rest + 1)])
    freqs = np.fft.rfftfreq(n_fft, 1.0 / SR)
    bank = np.zeros((NET_BANDS, freqs.size), np.float32)
    for k in range(NET_BANDS):
        lo, c, hi = edges[k], edges[k + 1], edges[k + 2]
        up = (freqs - lo) / max(c - lo, 1e-9)
        down = (hi - freqs) / max(hi - c, 1e-9)
        bank[k] = np.clip(np.minimum(up, down), 0.0, None)
        if bank[k].sum() < 0.5:
            bank[k] = 0.0
            bank[k, int(np.argmin(np.abs(freqs - c)))] = 1.0
    # a steady tone reads the same in both: the wide window sums twice as much
    return bank * (N_FFT / n_fft)


def _spans(bank: np.ndarray) -> tuple[tuple[int, int, np.ndarray], ...]:
    """a bank of triangles as (first bin, past the last, weights) per
    band: nine bins in ten of every row are zero, and a product that
    skips them is twenty times quicker."""
    out = []
    for row in bank:
        nz = np.flatnonzero(row)
        out.append((int(nz[0]), int(nz[-1]) + 1, row[nz[0]:nz[-1] + 1].copy()))
    return tuple(out)


def _band_sums(mag: np.ndarray, spans) -> np.ndarray:
    """[frames, bins] magnitudes -> [frames, bands]."""
    out = np.empty((mag.shape[0], len(spans)), np.float32)
    for k, (lo, hi, w) in enumerate(spans):
        out[:, k] = mag[:, lo:hi] @ w
    return out


def _frames(buf: np.ndarray, size: int, first: int, count: int) -> np.ndarray:
    """`count` frames of `size` samples, a HOP apart, from frame `first`
    of buf: a view, nothing is copied."""
    view = np.lib.stride_tricks.sliding_window_view(buf, size)
    return view[first * HOP:(first + count - 1) * HOP + 1:HOP]


_KICK, _SNARE, _BEAT, _DOWNBEAT = (kick_net.OUTPUTS.index(k) for k in ("kick", "snare", "beat", "downbeat"))
_NET_NARROW = _spans(_net_bank(N_FFT))
_NET_WIDE = _spans(_net_bank(WIDE_FFT))
_LAG_MIN = int(round(60.0 / BPM_MAX / FRAME_S))
_LAG_MAX = int(round(60.0 / BPM_MIN / FRAME_S))


# ---------- crowded pulses ----------

def _crowding(times: np.ndarray, strengths: np.ndarray, lean: np.ndarray, duration: float,
              speed: float) -> tuple[np.ndarray, tuple[float, ...], np.ndarray, tuple[float, ...]]:
    """what each pulse shows, the lift under them (LIFT_RATE samples a
    media second), how crowded each pulse that stays whole is (0 for the
    rest), and the heat (HEAT_RATE samples a media second), for pulses at
    these media times played at this speed.

    a pulse is crowded when it sits in a run of CROWD_GAPS gaps that goes
    faster than CROWD_FROM a second. among the crowded ones, the hardest
    stay whole, ACCENT_GAP_S apart at the least, with a head start for
    the ones the bar leans on (`lean`, added to the strength). the rest
    fuse: they keep TREMOR of their strength, and the level lifts under
    the run."""
    n = times.size
    levels = strengths.astype(float).copy()
    none = np.zeros(n)
    if n <= CROWD_GAPS or (TREMOR >= 1.0 and LIFT <= 0.0):
        return levels, (), none, ()
    wall = times / speed
    rate = CROWD_GAPS / np.maximum(wall[CROWD_GAPS:] - wall[:-CROWD_GAPS], 1e-6)
    x = np.clip((rate - CROWD_FROM) / max(1e-6, CROWD_FULL - CROWD_FROM), 0.0, 1.0)
    fast = x * x * (3.0 - 2.0 * x)
    crowd = np.zeros(n)
    for k in range(CROWD_GAPS + 1):           # every run a pulse is part of
        np.maximum(crowd[k:k + fast.size], fast, out=crowd[k:k + fast.size])
    busy = np.flatnonzero(crowd > 0.0)
    if busy.size == 0:
        return levels, (), none, ()
    whole = np.zeros(n, dtype=bool)
    kept: list[float] = []
    for i in busy[np.argsort(-(strengths[busy] + lean[busy]), kind="stable")]:
        t = float(wall[i])
        k = bisect_left(kept, t)
        if ((k > 0 and t - kept[k - 1] < ACCENT_GAP_S)
                or (k < len(kept) and kept[k] - t < ACCENT_GAP_S)):
            continue
        kept.insert(k, t)
        whole[i] = True
    fused = (crowd > 0.0) & ~whole
    levels[fused] *= 1.0 - crowd[fused] * (1.0 - TREMOR)

    # the heat: toward 1 while the kicks stay fast, back toward 0 after
    at = np.arange(int(duration * HEAT_RATE) + 2) / (HEAT_RATE * speed)
    count = (np.searchsorted(wall, at + HEAT_WINDOW_S / 2.0, side="right")
             - np.searchsorted(wall, at - HEAT_WINDOW_S / 2.0, side="left"))
    x = np.clip((count / HEAT_WINDOW_S - HEAT_FROM) / max(1e-6, HEAT_FULL - HEAT_FROM), 0.0, 1.0)
    run = x * x * (3.0 - 2.0 * x)
    step = 1.0 / (HEAT_RATE * speed)
    up, down = -math.expm1(-step / HEAT_UP_S), -math.expm1(-step / HEAT_DOWN_S)
    heat = [0.0] * run.size
    going = np.flatnonzero(run > 0.0)
    h = 0.0
    for i, r in enumerate(run[int(going[0]):].tolist() if going.size else (), int(going[0]) if going.size else 0):
        h += (r - h) * (up if r > h else down)
        heat[i] = h
    if LIFT <= 0.0:
        return levels, (), none, tuple(heat)
    # the lift: up between two crowded pulses with no long wait, smoothed
    # so it swells in ahead of the run and settles after it
    at = np.arange(int(duration * LIFT_RATE) + 2) / LIFT_RATE
    j = np.searchsorted(times, at, side="right") - 1
    inside = (j >= 0) & (j < n - 1)
    j = np.clip(j, 0, n - 2)
    held = (wall[j + 1] - wall[j]) <= CROWD_BRIDGE_S
    raw = np.where(inside & held, np.minimum(crowd[j], crowd[j + 1]), 0.0)
    w = max(3, int(round(LIFT_SMOOTH_S * speed * LIFT_RATE)) | 1)
    k = np.hanning(w + 2)[1:-1]
    lift = LIFT * np.convolve(np.pad(raw, w // 2, mode="edge"), k / k.sum(), mode="valid")
    return (levels, tuple(float(v) for v in np.clip(lift, 0.0, 1.0)), np.where(whole, crowd, 0.0),
            tuple(heat))


# ---------- the map ----------

@dataclass(frozen=True, slots=True)
class Beat:
    time: float
    strength: float
    phase: int        # 0 is the strongest of four; 0 and 2 carry half-time
    period: float     # local beat period in media seconds
    pulse: bool = True  # false: no kick landed on this beat, and it earned no soft pulse


@dataclass(frozen=True, slots=True)
class Hit:
    time: float
    strength: float


def _fused_release(release: float, level: float, strength: float) -> float:
    """a pulse's release, shortened by how far it has fused into a rumble."""
    if level >= strength or strength <= 0.0 or TREMOR >= 1.0:
        return release
    fused = min(1.0, (1.0 - level / strength) / (1.0 - TREMOR))
    return release + (min(release, TREMOR_RELEASE_S) - release) * fused


def _shape(t: float, strength: float, position: float, speed: float,
           release: float) -> float:
    age = (position - t) / speed
    if age < -ATTACK_S:
        return 0.0
    if age < 0.0:
        x = 1.0 + age / ATTACK_S
        return strength * x * x * (3.0 - 2.0 * x)
    if age <= HOLD_S:
        return strength
    return strength * math.exp(-(age - HOLD_S) / release)


@dataclass(frozen=True)
class BeatMap:
    duration: float
    complete: bool
    tempo: float
    confidence: float
    beats: tuple[Beat, ...]
    hits: tuple[Hit, ...]
    swell: tuple[float, ...]
    swell_rate: float = SWELL_RATE
    loudness: tuple[float, ...] = ()   # 0..1 full-band level, LOUDNESS_RATE per second
    loudness_rate: float = LOUDNESS_RATE
    _beat_times: tuple[float, ...] = field(init=False, repr=False, compare=False)
    _hit_times: tuple[float, ...] = field(init=False, repr=False, compare=False)
    _shown: dict = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_beat_times", tuple(b.time for b in self.beats))
        object.__setattr__(self, "_hit_times", tuple(h.time for h in self.hits))
        object.__setattr__(self, "_shown", {})

    def shown(self, speed: float = 1.0) -> tuple:
        """(level per beat, level per hit, lift, whole pulse times, their
        crowding, heat) as the pulse shows them at this speed: strengths,
        but for the kicks that fuse where pulses crowd (see _crowding). a
        beat that does not pulse shows 0. the whole pulses are the ones
        that stay whole inside a rumble, the ones it ducks for."""
        key = round(speed, 2) if math.isfinite(speed) and speed > 0.0 else 1.0
        got = self._shown.get(key)
        if got is None:
            beats = [(b.time, b.strength, LEAN_ONE if b.phase == 0 else LEAN_THREE if b.phase == 2 else LEAN_GRID, i)
                     for i, b in enumerate(self.beats) if b.pulse]
            hits = [(h.time, h.strength, 0.0, -1 - i) for i, h in enumerate(self.hits)]
            both = sorted(beats + hits)
            beat_levels = [0.0] * len(self.beats)
            hit_levels = [0.0] * len(self.hits)
            lift: tuple[float, ...] = ()
            whole_times: tuple[float, ...] = ()
            whole_crowd: tuple[float, ...] = ()
            heat: tuple[float, ...] = ()
            if both:
                times = np.array([e[0] for e in both])
                levels, lift, whole, heat = _crowding(times, np.array([e[1] for e in both]),
                                                      np.array([e[2] for e in both]), self.duration, key)
                for (_t, _s, _lean, i), v in zip(both, levels):
                    if i >= 0:
                        beat_levels[i] = float(v)
                    else:
                        hit_levels[-1 - i] = float(v)
                at = np.flatnonzero(whole > 0.0)
                whole_times = tuple(float(v) for v in times[at])
                whole_crowd = tuple(float(v) for v in whole[at])
            if len(self._shown) >= 4:
                self._shown.clear()
            got = self._shown[key] = (tuple(beat_levels), tuple(hit_levels), lift,
                                      whole_times, whole_crowd, heat)
        return got

    def heat_at(self, position: float, speed: float = 1.0) -> float:
        """0..1: how long the kicks have been coming too fast to show one
        by one. it climbs through a run and cools after it."""
        heat = self.shown(speed)[5]
        if not heat or not math.isfinite(position):
            return 0.0
        x = max(0.0, position * HEAT_RATE)
        i = int(x)
        if i >= len(heat) - 1:
            return heat[-1]
        return heat[i] + (x - i) * (heat[i + 1] - heat[i])

    def lift_at(self, position: float, speed: float = 1.0) -> float:
        """how far the level is held up here, 0..LIFT: over 0 inside a run
        of pulses too fast to show one by one. it lets go just ahead of
        each pulse that stays whole, and comes back after it."""
        lift, whole_times, whole_crowd = self.shown(speed)[2:5]
        if not lift:
            return 0.0
        x = max(0.0, position * LIFT_RATE)
        i = int(x)
        up = lift[-1] if i >= len(lift) - 1 else lift[i] + (x - i) * (lift[i + 1] - lift[i])
        if up <= 0.0 or not whole_times:
            return up
        duck = 0.0
        k = bisect_left(whole_times, position)
        if k < len(whole_times):                 # the next one
            ahead = (whole_times[k] - position) / speed
            if ahead < DUCK_LEAD_S:
                x = min(1.0, (DUCK_LEAD_S - ahead) / max(1e-6, DUCK_LEAD_S - ATTACK_S))
                duck = whole_crowd[k] * x * x * (3.0 - 2.0 * x)
        if k > 0:                                # the one just gone
            age = (position - whole_times[k - 1]) / speed
            if age < DUCK_BACK_S:
                x = 1.0 - age / DUCK_BACK_S
                duck = max(duck, whole_crowd[k - 1] * x * x * (3.0 - 2.0 * x))
        return up * (1.0 - DUCK * duck)

    def covers(self, position: float) -> bool:
        return (math.isfinite(position)
                and -COVER_SLACK_S <= position <= self.duration + COVER_SLACK_S)

    def swell_at(self, position: float) -> float:
        if not self.swell:
            return 0.0
        x = max(0.0, position * self.swell_rate)
        i = int(x)
        if i >= len(self.swell) - 1:
            return self.swell[-1]
        f = x - i
        return self.swell[i] + f * (self.swell[i + 1] - self.swell[i])

    def value_at(self, position: float, speed: float = 1.0) -> float | None:
        """the shaped pulse at a media position, or None outside coverage.

        floor and depth come from the swell (how loud this stretch is
        against the whole song); the beats ride on top. the attack starts
        early and peaks on the beat; the release is a fraction of the
        beat period so fast songs stay crisp and slow ones breathe. where
        pulses crowd, the level lifts and the kicks between the whole
        pulses ride it as a tremor (see _crowding)."""
        if not math.isfinite(speed) or speed <= 0.0 or not self.covers(position):
            return None
        beat_levels, hit_levels = self.shown(speed)[:2]
        swell = self.swell_at(position)
        floor = FLOOR_FROM_SWELL * swell
        depth = DEPTH_MIN + (1.0 - DEPTH_MIN) * swell
        env = 0.0
        reach = (6.0 * RELEASE_MAX_S + HOLD_S) * speed
        lo = bisect_left(self._beat_times, position - reach)
        hi = bisect_right(self._beat_times, position + ATTACK_S * speed)
        for i in range(lo, hi):
            b = self.beats[i]
            if not b.pulse:
                continue
            pulse_period = 2.0 * b.period if b.period < HALF_TIME_PERIOD_S else b.period
            release = min(RELEASE_MAX_S, max(
                RELEASE_MIN_S, RELEASE_FRACTION * pulse_period / speed))
            env = max(env, _shape(b.time, beat_levels[i], position, speed,
                                  _fused_release(release, beat_levels[i], b.strength)))
        lo = bisect_left(self._hit_times, position - reach)
        hi = bisect_right(self._hit_times, position + ATTACK_S * speed)
        for i in range(lo, hi):
            env = max(env, _shape(self._hit_times[i], hit_levels[i], position, speed,
                                  _fused_release(HIT_RELEASE_S, hit_levels[i], self.hits[i].strength)))
        up = self.lift_at(position, speed)
        env = up + (1.0 - up) * env
        return max(0.0, min(1.0, floor + (1.0 - floor) * depth * env))

    def payload(self) -> dict:
        return {
            "version": 2,
            "duration": round(self.duration, 4),
            "complete": bool(self.complete),
            "tempo": round(self.tempo, 3),
            "confidence": round(self.confidence, 4),
            "beats": [[round(b.time, 4), round(b.strength, 3), int(b.phase),
                       round(b.period, 4), int(b.pulse)] for b in self.beats],
            "hits": [[round(h.time, 4), round(h.strength, 3)] for h in self.hits],
            "swell_rate": self.swell_rate,
            "swell": [round(v, 3) for v in self.swell],
            "loudness_rate": self.loudness_rate,
            "loudness": [round(v, 3) for v in self.loudness],
        }

    @classmethod
    def from_payload(cls, payload) -> BeatMap | None:
        try:
            if not isinstance(payload, dict) or payload.get("version") != 2:
                return None
            duration = float(payload["duration"])
            tempo = float(payload["tempo"])
            confidence = float(payload["confidence"])
            rate = float(payload["swell_rate"])
            if not all(math.isfinite(v) for v in (duration, tempo, confidence, rate)):
                return None
            if duration < 0 or tempo < 0 or not 0 <= confidence <= 1 or not 0.5 <= rate <= 60:
                return None
            raw_beats = payload["beats"]
            raw_hits = payload["hits"]
            raw_swell = payload["swell"]
            if (not isinstance(raw_beats, list) or not isinstance(raw_hits, list)
                    or not isinstance(raw_swell, list)
                    or len(raw_beats) > MAX_BEATS or len(raw_hits) > MAX_HITS
                    or len(raw_swell) > MAX_SWELL):
                return None
            if any(len(r) != 5 or r[4] not in (0, 1) for r in raw_beats):
                return None
            beats = tuple(Beat(float(t), float(s), int(p), float(d), bool(u))
                          for t, s, p, d, u in raw_beats)
            previous = -math.inf
            for b in beats:
                if (not all(math.isfinite(v) for v in (b.time, b.strength, b.period))
                        or b.time <= previous or not 0 <= b.strength <= 1
                        or b.phase not in (0, 1, 2, 3) or not 0.1 <= b.period <= 5.0):
                    return None
                previous = b.time
            hits = tuple(Hit(float(t), float(s)) for t, s in raw_hits)
            previous = -math.inf
            for h in hits:
                if (not math.isfinite(h.time) or not math.isfinite(h.strength)
                        or h.time <= previous or not 0 <= h.strength <= 1):
                    return None
                previous = h.time
            swell = tuple(float(v) for v in raw_swell)
            # a map cached before loudness existed simply has none
            raw_loud = payload.get("loudness", [])
            loud_rate = float(payload.get("loudness_rate", LOUDNESS_RATE))
            if (not isinstance(raw_loud, list) or len(raw_loud) > MAX_LOUDNESS
                    or not math.isfinite(loud_rate) or not 1.0 <= loud_rate <= 120.0):
                return None
            loudness = tuple(float(v) for v in raw_loud)
            if any(not math.isfinite(v) or not 0 <= v <= 1 for v in loudness):
                return None
            if any(not math.isfinite(v) or not 0 <= v <= 1 for v in swell):
                return None
            return cls(duration, bool(payload["complete"]), tempo, confidence,
                       beats, hits, swell, rate, loudness, loud_rate)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


# ---------- decoding ----------

def is_analyzable(target: str | None) -> bool:
    """http(s) urls and local files only, and only with ffmpeg on the box."""
    if not isinstance(target, str) or not target or shutil.which("ffmpeg") is None:
        return False
    m = _SCHEME_RE.match(target)
    if m is None:
        return os.path.isfile(target)
    scheme = m.group(1).lower()
    if scheme in ("http", "https"):
        return True
    if scheme == "file":
        return os.path.isfile(target[len("file://"):])
    return False


def _open_stream(url: str, headers: dict | None):
    request = urllib.request.Request(url, headers={"User-Agent": "tide", **(headers or {})})
    return urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_S)


def _feed(response, head: bytes, sink) -> None:
    """copy the download into ffmpeg's stdin, on its own thread. ends when
    the body does, when ffmpeg has had enough and closes the pipe, or when
    the server stalls past the timeout."""
    try:
        sink.write(head)
        while True:
            chunk = response.read(FEED_CHUNK)
            if not chunk:
                break
            sink.write(chunk)
    except (OSError, ValueError):
        pass
    finally:
        for end in (sink, response):
            try:
                end.close()
            except Exception:
                pass


def _spool(response, head: bytes, should_stop: Callable[[], bool] | None) -> str | None:
    """save the download to a temp file only this user can read, and return
    its path (the caller deletes it). None if it stopped, failed or is
    absurdly large."""
    fd, path = tempfile.mkstemp(prefix="tide-beat-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(head)
            size = len(head)
            while True:
                if should_stop is not None and should_stop():
                    raise InterruptedError
                chunk = response.read(FEED_CHUNK)
                if not chunk:
                    return path
                size += len(chunk)
                if size > MAX_SPOOL_BYTES:
                    raise OverflowError
                out.write(chunk)
    except Exception:
        _unlink(path)
        return None
    finally:
        response.close()


def _unlink(path: str | None) -> None:
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def decode_pcm(target: str, headers: dict | None = None, *,
               private: bool = False,
               should_stop: Callable[[], bool] | None = None,
               max_seconds: float = MAX_SECONDS,
               block_seconds: float = DECODE_BLOCK_S) -> Iterator[np.ndarray]:
    """mono float32 at SR, in blocks, straight off ffmpeg's stdout.

    ``private`` says the url (or the headers) carry a sign-in. Any user on
    the machine can read another process's command line (ps, /proc), so
    such a url never goes on ffmpeg's: tide downloads the stream itself and
    pipes it into ffmpeg's stdin. The one thing a pipe can't do is seek,
    and an mp4 often keeps its index at the end of the file, so an mp4 is
    saved to a temp file first and decoded from that."""
    if not is_analyzable(target):
        return
    remote = target.lower().startswith(("http://", "https://"))
    argv = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error"]
    stdin = subprocess.DEVNULL
    response = spooled = None
    head = b""
    if remote and private:
        try:
            response = _open_stream(target, headers)
            head = response.read(12)
        except Exception:
            return
        if head[4:8] == b"ftyp":
            spooled = _spool(response, head, should_stop)
            if spooled is None:
                return
            source = spooled
        else:
            source, stdin = "pipe:0", subprocess.PIPE
    else:
        if remote:
            argv += ["-reconnect", "1", "-reconnect_streamed", "1",
                     "-reconnect_delay_max", "4"]
            if headers:
                argv += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
        source = target
    argv += ["-i", source, "-vn", "-sn", "-dn", "-map", "0:a:0",
             "-ac", "1", "-ar", str(SR), "-f", "f32le",
             "-t", f"{max_seconds:.3f}", "pipe:1"]
    try:
        proc = subprocess.Popen(argv, stdin=stdin,
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    except OSError:
        if response is not None:
            response.close()
        _unlink(spooled)
        return
    if stdin is subprocess.PIPE:
        # the feeder owns the response and ffmpeg's stdin from here on
        threading.Thread(target=_feed, args=(response, head, proc.stdin),
                         name="tide-beat-feed", daemon=True).start()
    block = int(SR * block_seconds) * 4
    try:
        assert proc.stdout is not None
        while True:
            data = proc.stdout.read(block)
            if not data:
                break
            usable = len(data) - len(data) % 4
            if usable:
                yield np.frombuffer(data[:usable], dtype=np.float32)
    finally:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=2.0)
        except Exception:
            pass
        _unlink(spooled)


# ---------- analysis ----------

def _acf(segment: np.ndarray, lag_max: int) -> np.ndarray:
    x = segment - segment.mean()
    n = x.size
    size = 1 << (2 * n - 1).bit_length()
    f = np.fft.rfft(x, size)
    ac = np.fft.irfft(f * np.conj(f), size)[:lag_max + 1]
    if ac[0] <= 1e-12:
        return np.zeros(lag_max + 1)
    # fewer products go into longer lags; undo that bias before comparing
    ac *= n / np.maximum(1.0, n - np.arange(lag_max + 1))
    return ac / ac[0]


def _prefer_octave(lag: int, acf: np.ndarray) -> int:
    """a too-slow estimate may double if the faster lag is nearly as
    periodic. never halve: a fast grid is right for fast music, and the
    half-time pulse rule keeps the screen calm."""
    bpm = 60.0 / (lag * FRAME_S)
    if bpm >= BPM_PREFER[0]:
        return lag
    alt = lag // 2
    lo, hi = max(_LAG_MIN, alt - 2), min(_LAG_MAX, alt + 2)
    if lo > hi:
        return lag
    best = lo + int(np.argmax(acf[lo:hi + 1]))
    return best if acf[best] >= 0.5 * acf[lag] else lag


def _tempo(onset: np.ndarray, marked: bool = False) -> tuple[float, float, np.ndarray | None]:
    """global tempo (bpm), confidence 0..1, and a per-frame local period.
    `marked`: the curve is the net's beat, a bump on every beat and little
    between, so it repeats at the beat and its multiples and never at a
    fraction: the beat is the shortest lag that is nearly as periodic as
    the best. a curve of rises repeats at every level of the rhythm, and
    there a prior around 120 bpm has to choose. (on 189 songs no net had
    learned from, either rule lands on the reference's level about 70%
    of the time; this one's misses are mostly a clean double, the
    prior's a half, and a doubled grid only adds beats that don't pulse.)"""
    n = onset.size
    if n < 2 * _LAG_MAX + 2:
        return 0.0, 0.0, None
    win = min(n, int(round(LOCAL_WINDOW_S / FRAME_S)))
    hop = max(1, int(round(LOCAL_HOP_S / FRAME_S)))
    starts = list(range(0, max(1, n - win + 1), hop))
    if starts[-1] + win < n:
        starts.append(n - win)
    acfs = np.array([_acf(onset[s:s + win], _LAG_MAX) for s in starts])
    centers = np.array([s + win / 2.0 for s in starts])
    mean_acf = acfs.mean(axis=0)
    lags = np.arange(_LAG_MIN, _LAG_MAX + 1)
    bpm = 60.0 / (lags * FRAME_S)
    if marked:
        a = mean_acf[lags]
        tops = np.flatnonzero((a >= mean_acf[lags - 1]) & (a >= np.append(a[1:], a[-1]))
                              & (a >= BEAT_LAG_SHARE * a.max()) & (bpm <= BEAT_FASTEST_BPM))
        best = int(lags[tops[0] if tops.size else int(np.argmax(a))])
    else:
        prior = np.exp(-0.5 * (np.log2(bpm / TEMPO_PRIOR_BPM) / TEMPO_PRIOR_OCTAVES) ** 2)
        best = int(lags[int(np.argmax(mean_acf[lags] * prior))])
        best = _prefer_octave(best, mean_acf)
    peak = float(mean_acf[best])
    confidence = max(0.0, min(1.0, (peak - 0.05) / 0.25))
    lo = max(_LAG_MIN, int(math.floor(best * (1.0 - LOCAL_DRIFT))))
    hi = min(_LAG_MAX, int(math.ceil(best * (1.0 + LOCAL_DRIFT))))
    local = []
    for a in acfs:
        seg = a[lo:hi + 1]
        j = int(np.argmax(seg))
        local.append(lo + j if seg[j] >= 0.5 * peak else best)
    local_arr = np.array(local, dtype=float)
    if local_arr.size >= 3:
        padded = np.concatenate(([local_arr[0]], local_arr, [local_arr[-1]]))
        local_arr = np.median(np.stack((padded[:-2], padded[1:-1], padded[2:])), axis=0)
    period = np.interp(np.arange(n, dtype=float), centers, local_arr)
    return 60.0 / (best * FRAME_S), confidence, period


def _smooth(x: np.ndarray, sigma: float = 1.5) -> np.ndarray:
    half = int(math.ceil(3 * sigma))
    k = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma) ** 2)
    k /= k.sum()
    padded = np.pad(x, half, mode="edge")
    return np.convolve(padded, k, mode="valid")


def _track_beats(score: np.ndarray, period: np.ndarray) -> np.ndarray:
    """dynamic-programming beat tracking after ellis (2007): every frame
    asks which earlier frame, about one period back, would make the best
    previous beat, paying for spacing that strays from the local period."""
    n = score.size
    cum = np.zeros(n)
    back = np.full(n, -1, dtype=np.int64)
    for i in range(n):
        p = period[i]
        hi = i - int(round(0.5 * p))
        lo_raw = i - int(round(2.0 * p))
        best = -math.inf
        if lo_raw < 0:
            # a predecessor before time zero costs nothing but its spacing:
            # without this, frames in the first two periods are forced onto
            # a too-close real predecessor, the opening silence goes deeply
            # negative, and later beats prefer to leap back over it
            best = 0.0 if i + 1 <= p else -TIGHTNESS * math.log((i + 1) / p) ** 2
        if hi >= 0:
            lo = max(0, lo_raw)
            gaps = np.log((i - np.arange(lo, hi + 1)) / p)
            vals = cum[lo:hi + 1] - TIGHTNESS * gaps * gaps
            j = int(np.argmax(vals))
            if vals[j] >= best:
                best = float(vals[j])
                back[i] = lo + j
        cum[i] = score[i] + (best if math.isfinite(best) else 0.0)
    tail = int(round(period[-1])) + 1
    if n > tail:
        end = n - tail + int(np.argmax(cum[n - tail:]))
    else:
        end = int(np.argmax(cum))
    beats = []
    i = end
    while i >= 0:
        beats.append(i)
        i = back[i]
    return np.array(beats[::-1], dtype=np.int64)


def _refine(idx: np.ndarray, full: np.ndarray, reach: int = 2) -> np.ndarray:
    out = np.empty_like(idx)
    n = full.size
    for k, i in enumerate(idx):
        lo = max(0, i - reach)
        out[k] = lo + int(np.argmax(full[lo:min(n, i + reach + 1)]))
    out = np.unique(out)
    return out


def _sliding(x: np.ndarray, k: int, axis: int, fn) -> np.ndarray:
    """fn over a centred window of k along axis, edges held (like
    scipy.ndimage with mode="nearest"). chunked so a long song never
    builds the whole window stack at once."""
    half = k // 2
    out = np.empty_like(x)
    n = x.shape[0]
    step = 4096
    for s in range(0, n, step):
        e = min(n, s + step)
        if axis == 0:
            lo, hi = max(0, s - half), min(n, e + half)
            seg = np.pad(x[lo:hi], ((half - (s - lo), half - (hi - e)), (0, 0)), mode="edge")
        else:
            seg = np.pad(x[s:e], ((0, 0), (half, half)), mode="edge")
        win = np.lib.stride_tricks.sliding_window_view(seg, k, axis=axis)
        out[s:e] = fn(win, axis=-1)
    return out


def _net_peaks(p: np.ndarray, thr: float) -> tuple[np.ndarray, np.ndarray]:
    """peaks of an odds curve over thr: their frames (fractional: a peak
    between two frames is timed by its shape) and their odds."""
    n = p.size
    if n < 3:
        return np.zeros(0), np.zeros(0)
    top = _sliding(p[:, None], 2 * NET_REACH + 1, 0, np.max)[:, 0]
    idx = np.flatnonzero((p >= top) & (p >= thr))
    idx = idx[(idx > 0) & (idx < n - 1)]
    if idx.size:
        idx = idx[np.concatenate(([True], np.diff(idx) > NET_REACH))]
    a, b, c = p[idx - 1], p[idx], p[idx + 1]
    shift = 0.5 * (a - c) / np.minimum(a - 2.0 * b + c, -1e-6)
    return idx + np.clip(shift, -0.5, 0.5), b


def _net_kicks(odds: np.ndarray, low: np.ndarray) -> list[tuple[int, float, float]]:
    """(frame, time, strength) of every pulse, from the net's odds
    ([frames, kick_net.OUTPUTS]) and the low band's rise."""
    n = low.size
    if n < 2 * PUNCH_REACH + 1 or odds.shape[0] < n:
        return []
    rise = low.copy()
    for k in range(1, LOW_SUM_FRAMES):
        rise[k:] += low[:-k]
    punch_at = _sliding(rise[:, None], 2 * PUNCH_REACH + 1, 0, np.max)[:, 0]

    def when(pos: np.ndarray) -> np.ndarray:
        return (pos * HOP + N_FFT / 2.0) / SR + NET_LEAD_S

    kick_pos, kick_p = _net_peaks(odds[:n, _KICK], NET_KICK)
    if kick_pos.size == 0:
        return []
    kick_f = np.clip(np.round(kick_pos).astype(np.int64), 0, n - 1)
    punch = punch_at[kick_f]
    sure = kick_p >= PUNCH_SURE
    ref = max(1e-9, float(np.percentile(punch[sure] if sure.sum() >= 4 else punch,
                                        KICK_REF_PERCENTILE)))
    kick_t = when(kick_pos)
    found = [(int(f), float(t), float(min(1.0, max(KICK_FLOOR, v / ref))), float(p))
             for f, t, v, p in zip(kick_f, kick_t, punch, kick_p)]
    snare_pos, snare_p = _net_peaks(odds[:n, _SNARE], NET_SNARE)
    for pos, p in zip(snare_pos, snare_p):
        f = int(min(n - 1, max(0, round(float(pos)))))
        t = float(when(pos))
        v = punch_at[f] / ref
        j = int(np.searchsorted(kick_t, t))
        near = min((abs(kick_t[k] - t) for k in (j - 1, j) if 0 <= k < kick_t.size), default=math.inf)
        if v >= SNARE_PUNCH and near > SNARE_CLEAR_S:
            found.append((f, t, float(min(SNARE_TOP, v)), float(p)))
    return _merge(sorted(found, key=lambda e: e[1]))


def _soft(grid: np.ndarray, grid_times: np.ndarray, periods: list[float], strengths: np.ndarray,
          odds: np.ndarray, hit: np.ndarray) -> np.ndarray:
    """strengths for the beats that pulse softly (0 for the rest): beats
    no kick landed on, with no drums around, where the net hears a steady
    beat and the music rises on it. `hit` is that rise per frame, 0..1
    against the song's big ones. drums are the kicks and snares the net
    hears, pulsing or not: a verse with a thin snare and no kick is a
    stretch with drums, and stays as it was."""
    out = np.zeros(grid.size)
    n = hit.size
    if SOFT_TOP <= 0.0 or grid.size == 0 or n < 2 * SOFT_REACH + 1:
        return out
    width = 2 * SOFT_REACH + 1
    beat_at = _sliding(odds[:n, _BEAT].astype(float)[:, None], width, 0, np.max)[:, 0][grid]
    hit_at = _sliding(hit[:, None], width, 0, np.max)[:, 0][grid]
    kick_pos, kick_p = _net_peaks(odds[:n, _KICK], NET_KICK)
    snare_pos, snare_p = _net_peaks(odds[:n, _SNARE], NET_SNARE)
    order = np.argsort(np.concatenate((kick_pos, snare_pos)))
    drum_t = (np.concatenate((kick_pos, snare_pos))[order] * HOP + N_FFT / 2.0) / SR + NET_LEAD_S
    sure = np.concatenate((kick_p, snare_p))[order] >= DRUM_SURE
    around = np.convolve((beat_at >= SOFT_BEAT).astype(int), np.ones(2 * SOFT_AROUND + 1, int), mode="same")
    steady = (beat_at >= SOFT_BEAT_MIN) & (around >= SOFT_STEADY)
    for j in np.flatnonzero((strengths <= 0.0) & steady & (hit_at >= SOFT_HIT)):
        t, period = float(grid_times[j]), periods[j]
        lo = int(np.searchsorted(drum_t, t - max(DRUMS_BACK_BEATS * period, DRUMS_BACK_S)))
        hi = int(np.searchsorted(drum_t, t + DRUMS_AHEAD_BEATS * period))
        if hi - lo >= 2 or sure[lo:hi].any():
            continue
        share = (hit_at[j] - SOFT_HIT) / max(1e-6, 1.0 - SOFT_HIT)
        out[j] = SOFT_LOW + (SOFT_TOP - SOFT_LOW) * min(1.0, share)
    return out


def _merge(found: list[tuple[int, float, float, float]]) -> list[tuple[int, float, float]]:
    """(frame, time, strength) per pulse from (frame, time, strength,
    odds) per kick, in time order. kicks within MERGE_S of a group's first
    are one pulse. it sits on the first when the model is sure of that
    one and it has FIRST_SHARE of the louder's strength (a double kick
    starts there), otherwise on the louder (a soft ghost before the real
    hit). groups are measured from their first kick, so a run of fast
    kicks gives one pulse per pair instead of sliding along the run."""
    kept: list[tuple[int, float, float]] = []
    first_sure = False
    start = -math.inf
    for f, t, s, p in found:
        if kept and t - start < MERGE_S:
            kf, kt, ks = kept[-1]
            if first_sure and ks >= FIRST_SHARE * s:
                kept[-1] = (kf, kt, max(s, ks))
            elif s > ks:
                kept[-1] = (f, t, s)
            continue
        start = t
        first_sure = p >= SURE_P
        kept.append((f, t, s))
    return kept


def _loudness(level: np.ndarray | None, times: np.ndarray, duration: float) -> np.ndarray:
    """the full mix's level per 1/LOUDNESS_RATE s window (the loudest frame
    in it, so a short hit still shows), against the song's own peak level."""
    count = int(duration * LOUDNESS_RATE) + 1
    if level is None or level.size == 0 or count <= 0:
        return np.zeros(0)
    slot = np.minimum((times * LOUDNESS_RATE).astype(np.int64), count - 1)
    slot = np.maximum(slot, 0)
    out = np.zeros(count)
    np.maximum.at(out, slot, level)
    ref = float(np.percentile(level, LOUDNESS_REF_PERCENTILE))
    return np.clip(out / max(ref, 1e-9), 0.0, 1.0)


def _swell(rms: np.ndarray, times: np.ndarray, duration: float) -> np.ndarray:
    w = int(round(SWELL_WINDOW_S / FRAME_S)) | 1
    k = np.hanning(w + 2)[1:-1]
    k /= k.sum()
    padded = np.pad(rms, w // 2, mode="edge")
    sm = np.convolve(padded, k, mode="valid")
    ref = float(np.percentile(sm, 98))
    sm = np.clip(sm / max(ref, 1e-9), 0.0, 1.0)
    count = int(duration * SWELL_RATE) + 2
    grid = np.arange(count) / SWELL_RATE
    return np.interp(grid, times, sm)


def _build(low: np.ndarray, full: np.ndarray, rms: np.ndarray, odds: np.ndarray,
           complete: bool, level: np.ndarray | None = None) -> BeatMap:
    n = low.size
    duration = n * FRAME_S
    times = (np.arange(n) * HOP + N_FFT / 2.0) / SR + ONSET_LEAD_S
    ref_full = float(np.percentile(full, 98)) if n else 0.0
    onset = np.clip(full / max(ref_full, 1e-6), 0.0, 1.0)
    beat = odds[:n, _BEAT].astype(float)
    heard = float(np.percentile(beat, 98)) if n else 0.0
    by_net = heard >= BEAT_HEARD
    if by_net:
        tempo, confidence, period = _tempo(beat, marked=True)
        by_net = period is not None and confidence >= CONFIDENCE_FLOOR
    if not by_net:
        tempo, confidence, period = _tempo(onset)
    grid = np.zeros(0, dtype=np.int64)
    if period is not None and confidence >= CONFIDENCE_FLOOR:
        # a kick's attack spans a few frames and splits across their edges
        # differently each time; summing the rise over LOW_SUM_FRAMES reads
        # it the same wherever it lands in the frame grid. the grid should
        # sit on the low-band events when it has a choice: a snare is the
        # louder onset, the kick is the one the pulse wants.
        low2 = low.copy()
        for k in range(1, LOW_SUM_FRAMES):
            low2[k:] += low[:-k]
        ref_low = float(np.percentile(low2, 98))
        low_norm = np.clip(low2 / max(ref_low, 1e-6), 0.0, 1.0)
        hit = (1.0 - LOW_WEIGHT) * onset + LOW_WEIGHT * low_norm
        score = hit
        if by_net:
            score = (1.0 - BEAT_WEIGHT) * hit + BEAT_WEIGHT * np.clip(beat / heard, 0.0, 1.0)
        grid = _refine(_track_beats(_smooth(score), period), full)
        grid = grid[(grid >= 0) & (grid < n)]
    grid_times = times[grid]
    kicks = _net_kicks(odds, low)
    kick_times = np.array([t for _f, t, _s in kicks])
    used: set[int] = set()
    beats: list[Beat] = []
    if grid.size:
        # each beat moves onto the nearest kick within its reach; a beat
        # with none keeps its grid place, and pulses softly or not at all
        periods = [float(period[i] * FRAME_S) for i in grid]
        beat_times = grid_times.copy()
        strengths = np.zeros(grid.size)
        for j, bt in enumerate(grid_times):
            reach = max(SNAP_MIN_S, SNAP_FRACTION * periods[j])
            k = int(np.searchsorted(kick_times, bt))
            best = None
            for kk in (k - 1, k):
                if (0 <= kk < kick_times.size and kk not in used
                        and abs(kick_times[kk] - bt) <= reach
                        and (best is None or abs(kick_times[kk] - bt) < abs(kick_times[best] - bt))):
                    best = kk
            if best is not None:
                used.add(best)
                beat_times[j] = kick_times[best]
                strengths[j] = kicks[best][2]
        # the bar starts where the net hears its first beat; without the
        # net's grid, on whichever beat of four carries the most kick
        first = 0
        if grid.size >= 4:
            weight = odds[grid, _DOWNBEAT] if by_net else strengths
            first = int(np.argmax([weight[j::4].mean() for j in range(4)]))
        if by_net:
            strengths = strengths + _soft(grid, grid_times, periods, strengths, odds, hit)
        last = -math.inf
        for j in range(grid.size):
            t = max(float(beat_times[j]), last + 1e-3)
            last = t
            beats.append(Beat(t, float(strengths[j]), (j - first) % 4, periods[j],
                              bool(strengths[j] > 0.0)))
    hits = tuple(Hit(t, s) for k, (_f, t, s) in enumerate(kicks) if k not in used)
    swell = tuple(float(v) for v in _swell(rms, times, duration)) if n else ()
    loudness = tuple(float(v) for v in _loudness(level, times, duration)) if n else ()
    return BeatMap(duration, complete, tempo, confidence, tuple(beats), hits, swell,
                   loudness=loudness)


class Analysis:
    """incremental spectra: push decoded audio as it arrives, build a map
    whenever. every build re-scores everything heard so far, so a partial
    map is exactly what the final one would say about that prefix."""

    def __init__(self) -> None:
        self._tail = np.zeros(0, dtype=np.float32)
        # wide frames centre where the narrow ones do, so they start half
        # the difference in window length before the audio
        self._wide_tail = np.zeros(WIDE_FFT // 2 - N_FFT // 2, dtype=np.float32)
        self._wide_frames = 0
        self._prev: np.ndarray | None = None
        self._prev_sq: np.ndarray | None = None
        self._low: list[np.ndarray] = []
        self._level: list[np.ndarray] = []
        self._full: list[np.ndarray] = []
        self._rms: list[np.ndarray] = []
        self._net_narrow: list[np.ndarray] = []
        self._net_wide: list[np.ndarray] = []
        self._front = kick_net.Front()
        self.frames = 0

    @property
    def seconds(self) -> float:
        return self.frames * FRAME_S

    def push(self, pcm: np.ndarray) -> None:
        pcm = np.nan_to_num(np.asarray(pcm, dtype=np.float32).ravel())
        self._push_wide(pcm)
        buf = np.concatenate((self._tail, pcm)) if self._tail.size else pcm
        n = (buf.size - N_FFT) // HOP + 1 if buf.size >= N_FFT else 0
        if n <= 0:
            self._tail = buf
            return
        mag = np.abs(np.fft.rfft(_frames(buf, N_FFT, 0, n) * _WINDOW, axis=1))
        # full band: log flux, the usual onset measure, robust to dynamics.
        # low band: square-root flux, so a kick's energy outweighs the low
        # leakage of a snare or a strummed chord instead of being logged
        # down to nearly the same rise.
        self._net_narrow.append(_band_sums(mag, _NET_NARROW))
        logm = np.log1p(mag)
        band = mag[:, _LOW[0]:_LOW[1]]
        sq = np.sqrt(band)
        prev = self._prev if self._prev is not None else logm[:1]
        prev_sq = self._prev_sq if self._prev_sq is not None else sq[:1]
        rise = np.diff(np.vstack((prev, logm)), axis=0)
        np.maximum(rise, 0.0, out=rise)
        rise_sq = np.diff(np.vstack((prev_sq, sq)), axis=0)
        np.maximum(rise_sq, 0.0, out=rise_sq)
        self._low.append(rise_sq.sum(axis=1))
        self._full.append(rise[:, _FULL[0]:_FULL[1]].sum(axis=1))
        self._prev_sq = sq[-1:]
        self._rms.append(np.sqrt((band * band).sum(axis=1)) / (N_FFT / 4.0))
        self._level.append(np.sqrt((mag * mag).sum(axis=1)) / (N_FFT / 4.0))
        self._prev = logm[-1:]
        self._tail = buf[n * HOP:]
        self.frames += n

    def _wide_bands(self, buf: np.ndarray, n: int) -> np.ndarray:
        """the net's bands of n wide frames of buf."""
        out = np.empty((n, NET_BANDS), np.float32)
        for s in range(0, n, 1024):
            e = min(n, s + 1024)
            mag = np.abs(np.fft.rfft(_frames(buf, WIDE_FFT, s, e - s) * _WIDE_WINDOW, axis=1))
            out[s:e] = _band_sums(mag, _NET_WIDE)
        return out

    def _push_wide(self, pcm: np.ndarray) -> None:
        buf = np.concatenate((self._wide_tail, pcm))
        n = (buf.size - WIDE_FFT) // HOP + 1 if buf.size >= WIDE_FFT else 0
        if n <= 0:
            self._wide_tail = buf
            return
        self._net_wide.append(self._wide_bands(buf, n))
        self._wide_tail = buf[n * HOP:]
        self._wide_frames += n

    def net_input(self) -> np.ndarray:
        """[frames, 2, NET_BANDS]: the narrow and the wide band spectra
        for every frame so far. the last few wide frames need audio past
        the frontier, read as silence until it arrives."""
        if not self.frames:
            return np.zeros((0, 2, NET_BANDS), np.float32)
        wide = list(self._net_wide)
        missing = self.frames - self._wide_frames
        if missing > 0:
            buf = np.concatenate((self._wide_tail, np.zeros(missing * HOP + WIDE_FFT, np.float32)))
            wide.append(self._wide_bands(buf, missing))
        return np.stack((np.concatenate(self._net_narrow)[:self.frames],
                         np.concatenate(wide)[:self.frames]), axis=1)

    def odds(self) -> np.ndarray:
        """the kick net's answer for every frame so far: [frames, kick_net.OUTPUTS]."""
        w = kick_net.weights()
        # the wide frames past the frontier were read with silence ahead
        # of them; they settle when the audio arrives
        return kick_net.finish(self._front.update(self.net_input(), w, settled=self._wide_frames),
                               w, self.frames)

    def build(self, complete: bool = False) -> BeatMap | None:
        if self.frames < 4:
            return None
        return _build(np.concatenate(self._low), np.concatenate(self._full),
                      np.concatenate(self._rms), self.odds(), complete,
                      level=np.concatenate(self._level))


def analyze(pcm: np.ndarray) -> BeatMap | None:
    analysis = Analysis()
    analysis.push(pcm)
    return analysis.build(True)


def analyze_target(target: str, headers: dict | None = None, *,
                   private: bool = False,
                   on_partial: Callable[[BeatMap], None] | None = None,
                   should_stop: Callable[[], bool] | None = None,
                   max_seconds: float = MAX_SECONDS) -> BeatMap | None:
    """decode and analyze a url or file. partial maps arrive after the
    first ten seconds and then at doubling intervals, so the frontier
    stays ahead of the playhead without re-scoring the track every block."""
    analysis = Analysis()
    next_at = PARTIAL_FIRST_S
    for block in decode_pcm(target, headers, private=private, should_stop=should_stop,
                            max_seconds=max_seconds):
        if should_stop is not None and should_stop():
            return None
        analysis.push(block)
        if on_partial is not None and analysis.seconds >= next_at:
            partial = analysis.build(False)
            if partial is not None:
                on_partial(partial)
            next_at = max(next_at + PARTIAL_FIRST_S, analysis.seconds * 2.0)
    if should_stop is not None and should_stop():
        return None
    return analysis.build(True)
