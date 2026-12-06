"""fullscreen visualizers: the picture behind the fullscreen window.

five scenes, each one fragment shader drawn by the graphics card:

    wake     the sound as one bright line, its light drifting away
    pillars  the spectrum as bars on a dark floor, with falling caps
    ink      the cover's colours poured into water
    rush     a tunnel of light, every beat a push forward
    bloom    a ring of petals, mirrored six ways, opening outward

why the card: a 2560x1440 screen at 240 Hz is 885 million pixels a
second, and QPainter in python would spend a whole core on a fraction
of that. a ``QRhiWidget`` runs the same shaders through direct3d on
windows, metal on macos and opengl on linux, and the widgets stacked on
top of it (cover, title, lyrics, controls) are not repainted when it
draws: Qt keeps them as a picture of their own and lays it over ours.

three parts, loosely coupled so each can be tested alone:

* ``VisAudio``: what the music is doing, as numbers. it eats the same
  capture the visualizer tab uses (spectrum, waveform, bass pulse) and
  the beat map the backdrop pulse uses. no capture (macos has none, or
  it failed) and the beat map alone drives a stand-in spectrum.
* ``FsVisualizer``: the widget. owns the frame timer, the uniforms and
  the gpu objects.
* the baked shaders, ``fs_vis_baked`` (sources in tools/fs_vis).

frames are paced to the screen (``frame_rate``), one precise timer, and
the timer only runs while the owner says the music is playing.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import logging
import math
import struct
import sys
import time

import numpy as np
from PySide6.QtCore import QByteArray, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage

try:                                    # Qt 6.7 and later
    from PySide6.QtGui import (
        QRhiBuffer, QRhiColorAttachment, QRhiDepthStencilClearValue,
        QRhiSampler, QRhiShaderResourceBinding, QRhiShaderStage, QRhiTexture,
        QRhiTextureRenderTargetDescription,
        QRhiTextureSubresourceUploadDescription, QRhiTextureUploadDescription,
        QRhiTextureUploadEntry, QRhiVertexInputAttribute,
        QRhiVertexInputBinding, QRhiVertexInputLayout, QRhiViewport, QShader,
    )
    from PySide6.QtWidgets import QRhiWidget
except ImportError:                     # pragma: no cover - old Qt
    QRhiWidget = None

from .. import audio_capture
from . import vis_deck

_log = logging.getLogger(__name__)


# ---------- the scenes ----------

@dataclass(frozen=True)
class Scene:
    slug: str
    blurb: str
    feedback: bool = False      # draws on top of its own last frame
    wave: bool = False          # reads the waveform


OFF = "off"
SCENES: tuple[Scene, ...] = (
    Scene("wake", "a glowing waveform that leaves a trail", feedback=True, wave=True),
    Scene("pillars", "bars with falling caps"),
    Scene("ink", "the cover's colours in water"),
    Scene("rush", "a tunnel that surges on the beat"),
    Scene("bloom", "petals opening outward", feedback=True),
)
_BY_SLUG = {s.slug: s for s in SCENES}


def slugs() -> list[str]:
    """every choice, off first: the order the menu and the key walk."""
    return [OFF] + [s.slug for s in SCENES]


def normalise(slug) -> str:
    slug = str(slug or "").strip().lower()
    return slug if slug in _BY_SLUG else OFF


def step(slug, by: int = 1) -> str:
    """the choice ``by`` places on from ``slug``, wrapping. off is one
    of the stops, so the key that cycles can also switch it off."""
    order = slugs()
    return order[(order.index(normalise(slug)) + by) % len(order)]


def blurb(slug) -> str:
    scene = _BY_SLUG.get(normalise(slug))
    return scene.blurb if scene is not None else "fullscreen as it was"


def available() -> bool:
    """whether this Qt can draw them at all."""
    return QRhiWidget is not None


# ---------- pacing ----------

FPS_CAP = 240.0
FPS_FALLBACK = 60.0


def frame_rate(refresh_hz, cap: float = FPS_CAP, divisor: int = 1) -> float:
    """frames a second for a screen that refreshes ``refresh_hz`` times.

    the screen's own rate when it is under the cap, else the rate
    divided by the smallest whole number that brings it under: frames
    then land on every 2nd (3rd ...) refresh, evenly, where an unrelated
    rate would land unevenly and judder. ``divisor`` divides again, for
    a card that can't keep up."""
    try:
        hz = float(refresh_hz)
    except (TypeError, ValueError):
        hz = 0.0
    if not math.isfinite(hz) or hz < 20.0:
        hz = FPS_FALLBACK
    n = max(1, int(divisor))
    while hz / n > cap + 0.5:
        n += 1
    return hz / n


def snap_dt(dt: float, refresh_hz: float) -> float:
    """``dt`` moved onto a whole number of screen refreshes when it is
    near one. the timer's wake-up wobbles by a fraction of a millisecond
    while the screen shows frames at an exact beat; stepping the picture
    by the wobble is what makes even motion look uneven."""
    if not math.isfinite(dt) or dt <= 0.0:
        return 0.0
    period = 1.0 / max(20.0, refresh_hz)
    n = round(dt / period)
    if 1 <= n <= 4 and abs(dt - n * period) < 0.35 * period:
        return n * period
    return min(dt, 0.1)


MOTION_SCALE = {"off": 0.0, "lite": 0.45, "full": 1.0}


# ---------- colours ----------

def _hsv(c: QColor) -> tuple[float, float, float]:
    h, s, v, _a = c.getHsvF()
    return max(0.0, h), s, v


def palette_from(primary: QColor, secondary: QColor,
                 shadow: QColor | None = None) -> tuple[QColor, QColor, QColor, QColor]:
    """the four colours a scene paints with, from two the cover (or the
    theme) gave: both lifted so they glow on black, a bright third
    between them, and a dark tone for the room."""
    def lifted(c: QColor) -> QColor:
        h, s, v = _hsv(c)
        return QColor.fromHsvF(h, min(1.0, max(s, 0.45)), max(v, 0.82))

    a, b = lifted(primary), lifted(secondary)
    ha, sa, _va = _hsv(a)
    hb, sb, _vb = _hsv(b)
    turn = ((hb - ha + 0.5) % 1.0) - 0.5            # the short way round
    if abs(turn) < 0.06:
        # one hue on the cover: borrow its neighbour so there is a range
        b = QColor.fromHsvF((ha + 0.11) % 1.0, min(1.0, max(sb, 0.5)), 0.95)
        hb, sb, _vb = _hsv(b)
        turn = 0.11
    c = QColor.fromHsvF((ha + turn * 0.5 + 0.04) % 1.0, max(0.22, min(sa, sb) * 0.55), 1.0)
    base = shadow if shadow is not None and shadow.isValid() else a
    _hd, sd, vd = _hsv(base)
    hd = _hd if sd > 0.18 else ha
    d = QColor.fromHsvF(hd, min(1.0, max(sd, 0.45)), min(0.55, max(vd, 0.30)))
    return a, b, c, d


# ---------- the music, as numbers ----------

class VisAudio:
    """everything the shaders are told about the sound, eased so it
    stays smooth at any frame rate. plain python and numpy: no gpu, no
    widgets.

    feed it with ``push_bands`` / ``push_wave`` / ``push_pulse`` (the
    capture's three signals), give it the beat clock, call ``step`` once
    a frame and read the fields."""

    BARS = 64
    WAVE = 512                      # points in the waveform the scenes see
    SPAN = 1024                     # samples that waveform covers
    RING = 4096                     # samples kept
    SEARCH = 512                    # how far back the trigger may look
    LIVE_S = 0.6                    # capture counts as live this long after a chunk
    WAVE_EASE_S = 0.028

    def __init__(self) -> None:
        self.spec = vis_deck.Spectrum(self.BARS)
        self.live = vis_deck.LiveTrace()
        self.playing = False
        self._clock_provider = None
        self._mv: vis_deck.MapView | None = None
        self._ring = np.zeros(self.RING, dtype=np.float32)
        self._total = 0
        self._wave_at = -math.inf
        self._bands_at = -math.inf
        self._gain = 0.25
        self._x = np.linspace(0.0, 1.0, self.BARS)
        rng = np.random.default_rng(20261201)
        self._wob_rate = rng.uniform(0.7, 2.3, self.BARS)
        self._wob_phase = rng.uniform(0.0, math.tau, self.BARS)
        self._wx = np.linspace(0.0, 1.0, self.WAVE)
        self._tilt = np.ones(1)
        # bass, mid, treble and overall as one product per frame
        n = self.BARS
        self._mix = np.zeros((4, n))
        self._mix[0, : n // 3] = 1.0 / (n // 3)
        self._mix[1, n // 3: (n * 3) // 4] = 1.0 / ((n * 3) // 4 - n // 3)
        self._mix[2, (n * 3) // 4:] = 1.0 / (n - (n * 3) // 4)
        self._mix[3, :] = 1.0 / n
        # whether the scene on screen draws the waveform. the others
        # skip the work of cutting one out every frame
        self.wants_wave = True
        # what a frame reads
        self.wave = np.zeros(self.WAVE, dtype=np.float32)
        self.bass = 0.0
        self.mid = 0.0
        self.treble = 0.0
        self.level = 0.0
        self.kick = 0.0
        self.swell = 0.0
        self.t = 0.0                # seconds of picture time
        self.flow = 0.0             # the same, hurried along by the music
        self.spin = 0.0             # a slow turn, radians

    # ---------- data in ----------

    def set_clock_provider(self, provider) -> None:
        """a callable returning the ambient controller's ``BeatClock`` or
        None."""
        self._clock_provider = provider

    def set_playing(self, playing: bool) -> None:
        self.playing = bool(playing)
        if not self.playing:
            self.spec.silence()

    def push_bands(self, bands, now: float) -> None:
        bands = np.asarray(bands, dtype=float)
        if bands.ndim != 1 or bands.shape[0] < 2:
            return
        bands = np.nan_to_num(bands, nan=0.0, posinf=1.0, neginf=0.0)
        if self._tilt.shape[0] != bands.shape[0]:
            self._tilt = np.linspace(0.9, 1.7, bands.shape[0])
        # music carries less up high, and a picture that is all bass
        # leaves half the screen still: lean the top end up
        self.spec.push(np.clip(bands * self._tilt, 0.0, 1.0))
        self._bands_at = now

    def push_wave(self, samples, now: float) -> None:
        samples = np.asarray(samples, dtype=np.float32)
        if samples.ndim != 1 or samples.size == 0:
            return
        if not np.isfinite(samples).all():
            samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
        if samples.size >= self.RING:
            self._ring = samples[-self.RING:].copy()
        else:
            self._ring = np.concatenate((self._ring[samples.size:], samples))
        self._total += int(samples.size)
        self._wave_at = now

    def push_pulse(self, level: float, now: float) -> None:
        self.live.push(now, level)

    def reset(self) -> None:
        """a new song: nothing of the last one carries over."""
        self.live.clear()
        self._mv = None
        self._ring[:] = 0.0
        self.wave[:] = 0.0
        self.spec.silence()

    def is_live(self, now: float) -> bool:
        return self.playing and now - self._bands_at <= self.LIVE_S

    def settled(self) -> bool:
        """nothing left to ease: a paused picture can stop here."""
        return (self.spec.settled() and self.kick < 0.004
                and float(np.abs(self.wave).max(initial=0.0)) < 0.004)

    # ---------- a frame ----------

    def _beat(self, now: float) -> tuple[float, float, float | None]:
        """(kick, swell, loudness or None) from the beat map when it
        covers the playhead, else from the live pulse."""
        clock = None
        if self._clock_provider is not None:
            try:
                clock = self._clock_provider()
            except Exception:
                clock = None
        if clock is not None and clock.beat_map is not None:
            if self._mv is None or self._mv.map is not clock.beat_map:
                self._mv = vis_deck.MapView(clock.beat_map)
            mv = self._mv
            pos = clock.position
            speed = clock.speed if math.isfinite(clock.speed) and clock.speed > 0 else 1.0
            if (pos is not None and math.isfinite(pos) and mv.map.covers(pos)
                    and self.playing):
                loud = None
                if mv.loud.size:
                    at = pos * mv.loud_rate
                    i = int(at)
                    if 0 <= i < mv.loud.size - 1:
                        frac = at - i
                        loud = float(mv.loud[i] * (1.0 - frac) + mv.loud[i + 1] * frac)
                    elif i >= 0:
                        loud = float(mv.loud[-1])
                return mv.kick(pos, speed), float(mv.map.swell_at(pos)), loud
        else:
            self._mv = None
        if not self.playing:
            return 0.0, 0.0, None
        return self.live.decay(now), 0.0, None

    def _stand_in(self, now: float, kick: float, loud: float) -> None:
        """no capture to read: shape a spectrum and a waveform from what
        the beat map knows, so every scene still moves with the song."""
        wob = 0.62 + 0.38 * np.sin(now * self._wob_rate + self._wob_phase)
        body = loud * (0.62 - 0.40 * self._x) * wob
        low = kick * 0.95 * np.exp(-self._x * 8.0)
        self.spec.push(np.clip(body + low, 0.0, 1.0))
        x = self._wx
        self.wave[:] = (
            (0.30 + 0.55 * kick) * np.sin(math.tau * (1.5 * x + now * 0.9))
            + 0.32 * loud * np.sin(math.tau * (5.0 * x - now * 1.7))
            + 0.16 * loud * np.sin(math.tau * (13.0 * x + now * 2.9))
        ) * (0.35 + 0.65 * loud)

    def _window(self, now: float, dt: float) -> None:
        """the newest stretch of sound, held steady. the window's end
        runs through the last chunk at the sample rate, so it moves on
        every frame and not only when a chunk lands (43 times a second);
        then it steps back to where the slow part of the wave last
        crossed zero going up, which keeps a steady note from sliding
        sideways."""
        rate = audio_capture.SAMPLE_RATE
        chunk = audio_capture.CHUNK
        behind = chunk - (now - self._wave_at) * rate
        behind = int(min(chunk, max(0.0, behind)))
        end = self.RING - behind
        start = end - self.SPAN
        lo = start - self.SEARCH
        width = 48
        seg = self._ring[lo - width: start + 1]
        sums = np.cumsum(seg, dtype=np.float64)
        slow = sums[width:] - sums[:-width]            # len SEARCH + 1
        rising = np.nonzero((slow[:-1] < 0.0) & (slow[1:] >= 0.0))[0]
        if rising.size:
            # the average trails the sound by half its width
            start = lo + int(rising[-1]) + 1 - width // 2
        win = self._ring[start: start + self.SPAN]
        target = max(float(win.max()), -float(win.min()), 0.02)
        k = 1.0 - math.exp(-dt / (0.04 if target > self._gain else 1.6))
        self._gain += (target - self._gain) * k
        # quiet passages stay small: the gain rides the level, it doesn't
        # blow a whisper up to full height
        scale = (0.45 / self._gain) * min(1.0, 0.25 + self._gain * 6.0)
        out = (win[0::2] + win[1::2]) * scale       # two samples a point
        np.clip(out, -1.3, 1.3, out=out)
        # each frame is a different slice of the sound. eased toward it,
        # the line moves across the screen; shown raw, it jumps
        self.wave += (out - self.wave) * (1.0 - math.exp(-dt / self.WAVE_EASE_S))

    def step(self, now: float, dt: float, motion: float = 1.0) -> None:
        """advance to ``now``. ``dt`` is the frame time the picture
        should move by, ``motion`` the motion setting as a scale."""
        dt = max(0.0, min(0.1, dt))
        kick, swell, loud = self._beat(now)
        live = self.is_live(now)
        if not self.playing:
            self.wave *= math.exp(-dt / 0.12)
        elif live and now - self._wave_at <= self.LIVE_S:
            if self.wants_wave:
                self._window(now, dt)
        elif not live:
            if loud is None:
                loud = 0.25 + 0.5 * swell if self._mv is not None else 0.0
            self._stand_in(now, kick, loud)
        self.spec.step(dt, now)
        self.bass, self.mid, self.treble, self.level = (
            self._mix @ self.spec.level).tolist()
        # the kick rises at once and lets go over a short tail
        if kick >= self.kick:
            self.kick = kick
        else:
            self.kick += (kick - self.kick) * (1.0 - math.exp(-dt / 0.05))
        self.swell += (swell - self.swell) * (1.0 - math.exp(-dt / 0.5))
        self.t += dt * motion
        self.flow += dt * motion * (0.30 + 0.9 * self.level + 2.2 * self.kick)
        self.spin = (self.spin + dt * motion * (0.04 + 0.22 * self.mid)) % math.tau


# ---------- the widget ----------

# under the lyrics and the title the picture is held to this brightness
# (display luma), so light text always reads. the fullscreen window tells
# the text-colour pass the same number.
TEXT_CAP = 0.30
# how much of the theme's background sits behind the two control bars
# while they are up
VEIL = 0.72

_FADE_OUT_S = 0.16
_FADE_IN_S = 0.30
_COLOUR_S = 0.6
_PAUSE_SETTLE_S = 1.2
_SLOW_FOR_S = 2.0               # this long behind before the rate is halved
_PRIME_FRAMES = 90              # a still picture is this many frames, run at once
_UBUF_FLOATS = 16 + 14 * 4
_PACK_REST = struct.Struct(f"{14 * 4}f").pack


def _shader(name: str):
    from . import fs_vis_baked
    blob = base64.b64decode(fs_vis_baked.SHADERS[name])
    shader = QShader.fromSerialized(QByteArray(blob))
    if not shader.isValid():
        raise RuntimeError(f"shader {name} did not load")
    return shader


def _rgb(c: QColor) -> tuple[float, float, float]:
    return c.redF(), c.greenF(), c.blueF()


if QRhiWidget is not None:

    class FsVisualizer(QRhiWidget):
        """the picture. give it a scene, colours and the overlay's
        geometry; push the capture into ``audio``; ``set_running`` while
        the music plays.

        ``failed`` fires once if the graphics card (or its driver) can't
        do this. the owner then carries on without us."""

        failed = Signal(str)

        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self.setFocusPolicy(Qt.NoFocus)
            self.audio = VisAudio()
            # the frame clock, swappable so a preview can step it by hand
            self.clock = time.monotonic
            # () -> (boxes, top px, bottom px, chrome opacity): what is
            # stacked on top of us right now. boxes are three
            # (x0, y0, x1, y1) in our pixels, y down: pane, title, cover
            self.overlay_provider = None
            self._scene = SCENES[0].slug
            self._pending: str | None = None
            self._fade = 0.0
            self._fade_to = 1.0
            self._motion = 1.0
            self._running = False
            self._paused_at: float | None = None
            self._failed = False
            self._cols = [np.array(_rgb(QColor(c)), dtype=float)
                          for c in ("#6cc6ff", "#ff7ad9", "#ffffff", "#1a2740")]
            self._col_to = [c.copy() for c in self._cols]
            self._veil = np.array([0.04, 0.04, 0.04], dtype=float)
            self._col_moving = False
            self._last: float | None = None
            self._seed = 0.0
            self._prime = 0
            self._clear = True
            # frame accounting
            self._divisor = 1
            self._behind_since: float | None = None
            self._interval = 0.0
            self._cost_ms = 0.0
            self.frames = 0
            # gpu objects, made in initialize()
            self._rhi = None
            self._res: list = []            # everything to destroy on release
            self._sized: list = []          # the part that follows the size
            self._pipes: dict = {}
            self._fb: list = []
            self._srb: list = []
            self._cur = 0
            self._ubuf = None
            self._vbuf = None
            self._spec_tex = None
            self._wave_tex = None
            self._sampler = None
            self._spec_px = np.zeros((VisAudio.BARS, 4), dtype=np.float16)
            self._wave_px = np.zeros((VisAudio.WAVE, 4), dtype=np.float16)
            self._corr = b""
            self._flip = 0.0

            self._timer = QTimer(self)
            self._timer.setTimerType(Qt.TimerType.PreciseTimer)
            self._timer.setSingleShot(True)
            self._timer.timeout.connect(self._on_timer)
            self._deadline = 0.0
            self.renderFailed.connect(lambda: self._fail("the graphics card refused"))

        # ---------- what the owner sets ----------

        def scene(self) -> str:
            return self._pending or self._scene

        def set_scene(self, slug: str, *, fade: bool = True) -> None:
            slug = normalise(slug)
            if slug == OFF or slug == self.scene():
                return
            if fade and self._running and self._motion > 0.0 and self._fade > 0.02:
                # out through black, swap at the dark point, back in
                self._pending = slug
                self._fade_to = 0.0
            else:
                self._swap(slug)
            self._wake()

        def _swap(self, slug: str) -> None:
            if slug != self._scene:
                print(f"[fullscreen] visualizer scene now {slug}", file=sys.stderr)
            self._scene = slug
            self.audio.wants_wave = _BY_SLUG[slug].wave
            self._pending = None
            self._clear = True
            self._fade = 0.0
            self._fade_to = 1.0
            if self._motion <= 0.0:
                self._prime = _PRIME_FRAMES

        def set_palette(self, a: QColor, b: QColor, c: QColor, d: QColor,
                        *, snap: bool = False) -> None:
            self._col_to = [np.array(_rgb(x), dtype=float) for x in (a, b, c, d)]
            if snap or self.frames == 0 or self._motion <= 0.0:
                self._cols = [x.copy() for x in self._col_to]
            self._col_moving = True
            self._poke()

        def set_art(self, image: QImage | None, fallback: tuple[QColor, QColor],
                    *, snap: bool = False) -> None:
            """colours from the cover; ``fallback`` (the theme's accents)
            when there is none or it is grey."""
            cols = None
            if image is not None and not image.isNull():
                try:
                    cols = vis_deck.art_colors(image)
                except Exception:
                    cols = None
            if cols is not None:
                self.set_palette(*palette_from(cols[0], cols[1], cols[2]), snap=snap)
            else:
                self.set_palette(*palette_from(fallback[0], fallback[1]), snap=snap)

        def set_veil(self, bg: QColor) -> None:
            self._veil = np.array(_rgb(bg), dtype=float)
            self._poke()

        def set_motion(self, name) -> None:
            """the motion setting: "off" holds one still frame, "lite"
            moves slower and softer, "full" is everything."""
            scale = MOTION_SCALE.get(str(getattr(name, "value", name)), 1.0)
            if scale == self._motion:
                return
            self._motion = scale
            if scale <= 0.0:
                self._prime = _PRIME_FRAMES
            self._poke()

        def set_running(self, on: bool) -> None:
            """the music is playing and we are on screen. off lets the
            picture come to rest and then stops the timer."""
            on = bool(on)
            if on == self._running:
                return
            self._running = on
            self.audio.set_playing(on)
            self._paused_at = None if on else self.clock()
            self._divisor = 1
            self._behind_since = None
            self._wake()

        def stop(self) -> None:
            """hidden: stop now, mid-frame or not."""
            self._running = False
            self.audio.set_playing(False)
            self._timer.stop()
            self._last = None

        def new_song(self) -> None:
            self.audio.reset()

        # ---------- what it costs ----------

        def fps(self) -> float:
            """frames a second actually drawn, lately."""
            return 1.0 / self._interval if self._interval > 0 else 0.0

        def cost_ms(self) -> float:
            """python time in one frame (the card's own time is not in it)."""
            return self._cost_ms

        def target_fps(self) -> float:
            screen = self.screen()
            hz = screen.refreshRate() if screen is not None else FPS_FALLBACK
            return frame_rate(hz, FPS_CAP, self._divisor)

        def is_animating(self) -> bool:
            return self._timer.isActive()

        # ---------- the timer ----------

        def _refresh(self) -> float:
            screen = self.screen()
            hz = screen.refreshRate() if screen is not None else 0.0
            return hz if math.isfinite(hz) and hz >= 20.0 else FPS_FALLBACK

        def _wants_frames(self) -> bool:
            if self._failed or not self.isVisible():
                return False
            if self._prime or self._clear or self._pending is not None:
                return True
            if self._motion <= 0.0:
                return False
            if self._running:
                return True
            # paused: finish the fades and let the levels fall, then rest
            if abs(self._fade - self._fade_to) > 0.004 or self._col_moving:
                return True
            if self._paused_at is not None:
                return (self.clock() - self._paused_at < _PAUSE_SETTLE_S
                        and not self.audio.settled())
            return False

        def _wake(self) -> None:
            if self._wants_frames() and not self._timer.isActive():
                self._deadline = self.clock()
                self._timer.start(0)

        def _poke(self) -> None:
            """something a still picture shows has changed: run if there
            is motion to run, else draw the one frame."""
            self._wake()
            if not self._timer.isActive() and self.isVisible() and not self._failed:
                self.update()

        def _on_timer(self) -> None:
            if not self._wants_frames():
                self._last = None
                return
            handle = self.window().windowHandle()
            if handle is not None and not handle.isExposed():
                # covered or minimized: nothing would be shown. look again
                # a few times a second, drawing nothing meanwhile
                self._last = None
                self._timer.start(250)
                return
            self.update()
            fps = self.target_fps()
            period = 1.0 / fps
            if self._divisor == 1 and fps >= self._refresh() - 0.5:
                # at the screen's own rate the wait for the screen is the
                # pacing: ask a little early so a frame is always ready
                period *= 0.9
            now = self.clock()
            self._deadline = max(self._deadline + period, now)
            self._timer.start(max(0, round((self._deadline - now) * 1000.0)))

        def showEvent(self, event) -> None:
            super().showEvent(event)
            self._last = None
            self._wake()

        def hideEvent(self, event) -> None:
            super().hideEvent(event)
            self._timer.stop()
            self._last = None
            # the two screen-sized pictures a feedback scene swaps between
            # are nearly all the video memory we hold (about 60 MB at
            # 2560x1440). not while nobody is looking: the next frame
            # makes them again
            self._free_sized()

        # ---------- gpu ----------

        def _fail(self, why: str) -> None:
            if self._failed:
                return
            self._failed = True
            self._timer.stop()
            _log.warning("fullscreen visualizer off: %s", why)
            self.failed.emit(why)

        def _keep(self, obj, sized: bool = False):
            (self._sized if sized else self._res).append(obj)
            return obj

        def _drop(self, objs: list) -> None:
            for obj in reversed(objs):
                try:
                    obj.destroy()
                except Exception:
                    pass
            objs.clear()

        def _free_sized(self) -> None:
            self._pipes.clear()
            self._fb.clear()
            self._srb.clear()
            self._drop(self._sized)

        def releaseResources(self) -> None:
            self._free_sized()
            self._drop(self._res)
            self._rhi = None

        def initialize(self, cb) -> None:
            try:
                self._initialize(cb)
            except Exception as exc:
                _log.warning("fullscreen visualizer setup failed", exc_info=exc)
                self._fail(str(exc))

        def _initialize(self, cb) -> None:
            rhi = self.rhi()
            if rhi is None:
                raise RuntimeError("no graphics backend")
            if self._rhi is not rhi:
                self.releaseResources()
                self._rhi = rhi
                # the same for as long as this backend lives
                self._corr = np.array(rhi.clipSpaceCorrMatrix().data(),
                                      dtype=np.float32).tobytes()
                self._flip = 0.0 if rhi.isYUpInFramebuffer() else 1.0
                if not rhi.isTextureFormatSupported(QRhiTexture.Format.RGBA16F):
                    raise RuntimeError("no half-float textures")
                self._vbuf = self._keep(rhi.newBuffer(
                    QRhiBuffer.Type.Immutable, QRhiBuffer.UsageFlag.VertexBuffer, 24))
                self._ubuf = self._keep(rhi.newBuffer(
                    QRhiBuffer.Type.Dynamic, QRhiBuffer.UsageFlag.UniformBuffer,
                    _UBUF_FLOATS * 4))
                self._spec_tex = self._keep(rhi.newTexture(
                    QRhiTexture.Format.RGBA16F, QSize(VisAudio.BARS, 1)))
                self._wave_tex = self._keep(rhi.newTexture(
                    QRhiTexture.Format.RGBA16F, QSize(VisAudio.WAVE, 1)))
                self._sampler = self._keep(rhi.newSampler(
                    QRhiSampler.Filter.Linear, QRhiSampler.Filter.Linear,
                    QRhiSampler.Filter.None_,
                    QRhiSampler.AddressMode.ClampToEdge,
                    QRhiSampler.AddressMode.ClampToEdge))
                for obj in self._res:
                    if not obj.create():
                        raise RuntimeError("a gpu object could not be made")
                batch = rhi.nextResourceUpdateBatch()
                # one triangle that covers the screen
                batch.uploadStaticBuffer(
                    self._vbuf, np.array([-1, -1, 3, -1, -1, 3], dtype=np.float32).tobytes())
                cb.resourceUpdate(batch)
            self._make_sized()

        def _make_sized(self) -> None:
            """the part that follows the size: the two pictures a feedback
            scene swaps between, and everything bound to them."""
            rhi = self._rhi
            size = self.renderTarget().pixelSize()
            self._free_sized()
            stage = QRhiShaderResourceBinding.StageFlag
            for fmt in (QRhiTexture.Format.RGBA16F, QRhiTexture.Format.RGBA8):
                made = []
                ok = True
                for _i in range(2):
                    tex = rhi.newTexture(fmt, size, 1, QRhiTexture.Flag.RenderTarget)
                    ok = tex.create() and ok
                    rt = rhi.newTextureRenderTarget(
                        QRhiTextureRenderTargetDescription(QRhiColorAttachment(tex)))
                    rp = rt.newCompatibleRenderPassDescriptor()
                    rt.setRenderPassDescriptor(rp)
                    ok = rt.create() and ok
                    made.append((tex, rt, rp))
                if ok:
                    break
                for tex, rt, rp in made:        # this card can't draw into
                    for obj in (rt, rp, tex):   # half floats: 8 bit will do
                        obj.destroy()
            else:
                raise RuntimeError("could not make a picture to draw into")
            for tex, rt, rp in made:
                self._sized += [tex, rp, rt]
                self._fb.append((tex, rt, rp))
                srb = self._keep(rhi.newShaderResourceBindings(), sized=True)
                srb.setBindings([
                    QRhiShaderResourceBinding.uniformBuffer(
                        0, stage.VertexStage | stage.FragmentStage, self._ubuf),
                    QRhiShaderResourceBinding.sampledTexture(
                        1, stage.FragmentStage, self._spec_tex, self._sampler),
                    QRhiShaderResourceBinding.sampledTexture(
                        2, stage.FragmentStage, self._wave_tex, self._sampler),
                    QRhiShaderResourceBinding.sampledTexture(
                        3, stage.FragmentStage, tex, self._sampler),
                ])
                if not srb.create():
                    raise RuntimeError("could not bind the textures")
                self._srb.append(srb)
            self._cur = 0
            self._clear = True

        def _pipe(self, scene: str, which: str):
            """the pipeline for one pass of one scene, made on first use."""
            key = (scene, which)
            pipe = self._pipes.get(key)
            if pipe is not None:
                return pipe
            rhi = self._rhi
            pipe = self._keep(rhi.newGraphicsPipeline(), sized=True)
            pipe.setShaderStages([
                QRhiShaderStage(QRhiShaderStage.Type.Vertex, _shader("vert")),
                QRhiShaderStage(QRhiShaderStage.Type.Fragment, _shader(f"{scene}.{which}")),
            ])
            layout = QRhiVertexInputLayout()
            layout.setBindings([QRhiVertexInputBinding(8)])
            layout.setAttributes([QRhiVertexInputAttribute(
                0, 0, QRhiVertexInputAttribute.Format.Float2, 0)])
            pipe.setVertexInputLayout(layout)
            pipe.setShaderResourceBindings(self._srb[0])
            pipe.setRenderPassDescriptor(
                self._fb[0][2] if which == "feed"
                else self.renderTarget().renderPassDescriptor())
            if not pipe.create():
                raise RuntimeError(f"the {scene} shader did not build")
            self._pipes[key] = pipe
            return pipe

        def render(self, cb) -> None:
            if self._failed or self._rhi is None:
                return
            started = time.perf_counter()
            try:
                if not self._fb:
                    self._make_sized()      # freed while hidden
                self._render(cb)
            except Exception as exc:
                _log.warning("fullscreen visualizer frame failed", exc_info=exc)
                self._fail(str(exc))
                return
            ms = (time.perf_counter() - started) * 1000.0
            self._cost_ms += (ms - self._cost_ms) * (0.05 if self.frames > 1 else 1.0)

        def _advance(self, now: float) -> float:
            """step the clocks to ``now``; returns the frame time used."""
            raw = 0.0 if self._last is None else now - self._last
            self._last = now
            refresh = self._refresh()
            dt = snap_dt(raw, refresh)
            if raw > 0.0:
                self._interval += (raw - self._interval) * (0.1 if self._interval else 1.0)
                # a card that can't hold the rate: halve it, evenly, once
                # it has been behind for a while
                period = 1.0 / self.target_fps()
                if self._running and self._interval > period * 1.45:
                    if self._behind_since is None:
                        self._behind_since = now
                    elif now - self._behind_since > _SLOW_FOR_S and self._divisor < 4:
                        self._divisor += 1
                        self._behind_since = None
                else:
                    self._behind_since = None
            # the fade: out for a scene change, in afterwards
            if self._motion <= 0.0:
                self._fade = self._fade_to
            if self._fade != self._fade_to:
                span = _FADE_IN_S if self._fade_to > self._fade else _FADE_OUT_S
                move = (dt if dt > 0 else 1.0 / 60.0) / span
                if self._fade_to > self._fade:
                    self._fade = min(self._fade_to, self._fade + move)
                else:
                    self._fade = max(self._fade_to, self._fade - move)
            if self._pending is not None and self._fade <= 0.0:
                self._swap(self._pending)
            if self._col_moving:
                k = 1.0 - math.exp(-dt / _COLOUR_S) if dt > 0 else 0.0
                far = 0.0
                for cur, to in zip(self._cols, self._col_to):
                    cur += (to - cur) * k
                    far = max(far, float(np.abs(to - cur).max()))
                self._col_moving = far > 0.004
            return dt

        def _uniforms(self, size, dt: float) -> bytes:
            a = self.audio
            w, h = max(1, size.width()), max(1, size.height())
            self._seed = (self._seed + 0.6180339887) % 1.0
            # ease the fade so neither end of it snaps
            f = self._fade * self._fade * (3.0 - 2.0 * self._fade)
            boxes, top, bottom, chrome = ((), 0.0, 0.0, 0.0)
            if self.overlay_provider is not None:
                try:
                    boxes, top, bottom, chrome = self.overlay_provider()
                except Exception:
                    boxes = ()
            lw, lh = max(1, self.width()), max(1, self.height())
            ca, cb_, cc, cd = self._cols
            vals = [
                w, h, w / h, 1.0 / h,
                a.t, a.flow, dt, self._seed * 64.0,
                a.bass, a.mid, a.treble, a.level,
                a.kick, a.swell, 0.0, a.spin,
                ca[0], ca[1], ca[2], 0.0,
                cb_[0], cb_[1], cb_[2], 0.0,
                cc[0], cc[1], cc[2], 0.0,
                cd[0], cd[1], cd[2], 0.0,
                self._motion, f, self._flip, TEXT_CAP,
                self._veil[0], self._veil[1], self._veil[2],
                VEIL * max(0.0, min(1.0, chrome)),
                top / lh, bottom / lh, 0.0, 0.0,
            ]
            for i in range(3):
                if i < len(boxes) and boxes[i] is not None:
                    x0, y0, x1, y1 = boxes[i]
                    # ours are y up, a widget's are y down
                    vals += (x0 / lw, 1.0 - y1 / lh, x1 / lw, 1.0 - y0 / lh)
                else:
                    vals += (0.0, 0.0, 0.0, 0.0)
            return self._corr + _PACK_REST(*vals)

        def _render(self, cb) -> None:
            rhi = self._rhi
            target = self.renderTarget()
            size = target.pixelSize()
            now = self.clock()
            dt = self._advance(now)
            scene = _BY_SLUG[self._scene]
            black = QColor(0, 0, 0, 255)
            depth = QRhiDepthStencilClearValue(1.0, 0)
            view = QRhiViewport(0, 0, size.width(), size.height())

            if self._clear:
                self._clear = False
                for _tex, rt, _rp in self._fb:
                    cb.beginPass(rt, black, depth)
                    cb.endPass()

            # a still picture (motion off) is built in one go: the scene
            # run forward a second and a half, unseen, then held
            rounds = 1
            if self._prime:
                rounds, self._prime = (self._prime if scene.feedback else 1), 0
            for i in range(rounds):
                step_dt = dt if rounds == 1 else 1.0 / 60.0
                motion = self._motion if rounds == 1 else 1.0
                self.audio.step(now, step_dt, motion)
                batch = rhi.nextResourceUpdateBatch()
                blob = self._uniforms(size, step_dt)
                batch.updateDynamicBuffer(self._ubuf, 0, blob)
                if i == 0:
                    self._spec_px[:, 0] = self.audio.spec.level
                    self._spec_px[:, 1] = self.audio.spec.peak
                    loads = [(self._spec_tex, self._spec_px)]
                    if scene.wave:
                        self._wave_px[:, 0] = self.audio.wave
                        loads.append((self._wave_tex, self._wave_px))
                    for tex, px in loads:
                        batch.uploadTexture(tex, QRhiTextureUploadDescription(
                            QRhiTextureUploadEntry(
                                0, 0, QRhiTextureSubresourceUploadDescription(px.tobytes()))))
                if scene.feedback:
                    src, dst = self._cur, 1 - self._cur
                    cb.beginPass(self._fb[dst][1], black, depth, batch)
                    cb.setGraphicsPipeline(self._pipe(scene.slug, "feed"))
                    cb.setViewport(view)
                    cb.setShaderResources(self._srb[src])
                    cb.setVertexInput(0, [(self._vbuf, 0)])
                    cb.draw(3)
                    cb.endPass()
                    self._cur = dst
                    batch = None
            cb.beginPass(target, black, depth, batch)
            cb.setGraphicsPipeline(self._pipe(scene.slug, "show"))
            cb.setViewport(view)
            cb.setShaderResources(self._srb[self._cur])
            cb.setVertexInput(0, [(self._vbuf, 0)])
            cb.draw(3)
            cb.endPass()
            self.frames += 1

else:                                   # pragma: no cover - old Qt
    FsVisualizer = None
