"""The lyrics tab's list in modern: one painted surface instead of a
column of labels.

What it draws:

  * every line big and bold, the one being sung at full size and the
    rest a touch smaller, dimmer the further they are from it, and
    softly out of focus past the second line away;
  * the sung line filled word by word: a soft edge runs through each
    word across its own [start, end], with a glow behind what is lit
    that fades after the word ends. Sung words stay lit until the line
    is over, then fade back as the next one starts;
  * a line change as a glide: the list moves the next line up to the
    reading spot, each line below setting off a moment after the one
    above it;
  * a held word (one sung for a second or more) a letter at a time:
    each letter swells and rises as the singing comes to it, then eases
    back, slowly enough that its neighbours are part-way through the
    same move, so a wave runs along the word. A wide glow comes up
    behind it. These letters are drawn as shapes, not from the cached
    picture, so they stay sharp at every size;
  * a break in the singing as three dots that fill in turn where the
    next line will be. A ♪ line is drawn as the same three dots, and
    when the break has one, those are the dots that fill: one set, not
    two.

Painting is from cached pixmaps (a line is drawn once per colour, focus
level and size, then blitted), so a frame is a handful of blits. A line
that isn't moving is copied straight from a picture made at its own
size, onto whole pixels: stretching a picture, or laying it between
pixels, is what makes text look soft. The
timer only runs while something moves: a word being sung, a glide, a
fade. Paused, it costs nothing. An ordinary word filling gets 60 frames
a second; a swell, a glide or a line change gets one per screen refresh
(up to MAX_FPS), since a slow, small move steps visibly on a fast screen.

It keeps its own clock between position reports (karaoke_line.PlayClock)
and knows nothing about fetching, sources or menus: LyricsView feeds it
a sheet, the playhead and which line is lit, and listens for a click on
a line and for the user scrolling.
"""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from dataclasses import dataclass, field

import numpy as np
from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QFontMetricsF, QImage, QLinearGradient,
                           QRadialGradient,
                           QPainter, QPainterPath, QPixmap, QRegion, QTextLayout)
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import lyric_words
from ..lyric_words import WordLine, bare_back, sheet_back_vocals
from . import motion as motion_module, scale as _scale
from .karaoke_line import BACK_REST, BACK_RUN_GAP, BACK_SCALE, BACK_SUNG, PlayClock

FRAME_MS = 16
# where the sung line sits, as a share of the height from the top
ANCHOR = 0.30
REST_SCALE = 0.955          # lines that aren't being sung
SCALE_S = 0.18              # a line growing into / out of being sung
LIT_FADE_S = 0.5            # sung words fading back once the line is over
GLOW_S = 1.0                # the glow's fade after a word ends
GLOW_ALPHA = 0.55
GLIDE_S = 0.62              # a line change (motion: full)
GLIDE_LITE_S = 0.32
STAGGER_S = 0.035           # each line below sets off this much later
STAGGER_MAX = 8
FEATHER_EM = 0.45           # the wipe's soft edge, in font heights
FEATHER_STEPS = 6
# Room for a break's dots opens and closes this slowly, on a sine: the
# next line rises into their place as they leave, and at a quicker, cubic
# pace that was a snap.
DOT_IN_S, DOT_OUT_S = 0.4, 0.7
# A break's dots count up to the line as one wave: each lights up and
# swells, and as it settles back the next one is already on its way up.
# The first swells by this much of its size, the second a bit more, the
# third most. The third comes down over the break's last DOT_OUT_S, the
# very stretch the room closes and the next line comes up in. Everything
# rides a sine, up and down: nothing starts, stops or turns with a jerk.
# A swell takes DOT_UP_S up and DOT_OUT_S down at most, so in a long
# break it is still something that moves, with the dots resting between.
DOT_GROW = (0.4, 0.65, 1.1)
DOT_UP_S = 1.4
# Background vocals, the words a sheet has in round brackets: their own
# smaller, quieter rows under the line they belong to, without the
# brackets, lit by their own timing. The line itself reads whole, with
# nothing in the middle of it.
# (How small and how quiet: karaoke_line's BACK_ numbers, shared with the
# label list's sung line.)
BACK_LIFT_EM = 0.1          # how far they tuck up under the line, in row heights
PIX_CACHE = 96
# (opacity, focus level) by lines away from the sung one; the last entry
# holds for everything further. Focus: 0 sharp, 1 soft, 2 softer.
COMING = ((1.0, 0), (0.78, 0), (0.60, 1), (0.46, 1), (0.36, 2))
PAST = ((1.0, 0), (0.62, 0), (0.44, 1), (0.34, 2))
# how soft each thing is: a gaussian's spread, in row heights
BLUR_EM = (0.0, 0.022, 0.04)    # by focus level
GLOW_EM = 0.07
# A held word: sung for at least this long (real word timing only).
HELD_S = 1.0
HALO_EM = 0.2               # its wider, softer glow
HALO_ALPHA = 0.85
HALO_EDGE_STEPS = 6         # how finely its sides fade out
HELD_GROW = 0.16            # how much bigger a letter gets at the top of its swell
HELD_LIFT_EM = 0.07         # and how far it rises, in font heights
HELD_SHINE = 0.22           # and how far its colour goes toward white
# The swell is one slow move per letter, up and back. It lasts as long
# as the word is held (within these bounds), and the letters set off one
# after another across the first part of the word, so several are always
# part-way through it at once. That overlap is what makes it a wave and
# not a row of letters popping.
SWELL_MIN_S = 1.1
SWELL_MAX_S = 3.0
SWELL_STAGGER = 0.45        # the letters set off across this much of the word
SWELL_RISE = 0.42           # how much of a letter's swell is the way up
SWELL_SPREAD = 0.7          # how far letters move apart to make room for bigger ones
SWELL_LEFT = 0.3            # how much of that room is taken on the word's left
SWELL_GLOW = 0.6            # how much stronger a letter's glow is at the top
MAX_FPS = 144.0
SWEPT = ("source", "aligned")


def _ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 4


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def _smooth(t: float) -> float:
    """Smootherstep: no speed at either end, so nothing starts or stops
    with a jerk."""
    t = max(0.0, min(1.0, t))
    return t * t * t * (t * (6.0 * t - 15.0) + 10.0)


def _swing(t: float) -> float:
    """A sine's half turn, 0 to 1: the gentlest way there, its top speed
    the lowest of the lot."""
    t = max(0.0, min(1.0, t))
    return 0.5 - 0.5 * math.cos(math.pi * t)


def _dot_turn(a: float, b: float) -> tuple[float, float, float]:
    """A break from ``a`` to ``b`` as its dots take it: how far apart
    their tops are (the first that far in, the last one a swell's way
    down before the end), and how long a swell takes going up and coming
    down."""
    length = max(4e-3, b - a)
    down = min(DOT_OUT_S, length / 4.0)
    step = (length - down) / 3.0
    return step, min(DOT_UP_S, step), down


def dot_fills(a: float, b: float, t: float) -> tuple[float, float, float]:
    """How lit each of a break's three dots is at ``t``: one after
    another, each fully lit at the top of its swell and staying lit."""
    step, _up, _down = _dot_turn(a, b)
    return tuple(_swing((t - a - k * step) / step) for k in range(3))


def dot_grow(a: float, b: float, t: float) -> tuple[float, float, float]:
    """How much bigger than its own size each of a break's three dots is
    at ``t`` (DOT_GROW at the top). One goes up as the one before comes
    down; the third is back to size at ``b``, when the next line is
    sung."""
    step, up, down = _dot_turn(a, b)
    out = []
    for k in range(3):
        since = t - (a + (k + 1) * step)        # since this dot's top
        if -up < since <= 0.0:
            out.append(DOT_GROW[k] * _swing(1.0 + since / up))
        elif 0.0 < since < down:
            out.append(DOT_GROW[k] * _swing(1.0 - since / down))
        else:
            out.append(0.0)
    return tuple(out)


def _bump(u: float) -> float:
    """A swell: 0 up to 1 and back to 0 over u in 0..1, with no speed at
    the start, the top or the end."""
    if u <= 0.0 or u >= 1.0:
        return 0.0
    if u < SWELL_RISE:
        return _smooth(u / SWELL_RISE)
    return 1.0 - _smooth((u - SWELL_RISE) / (1.0 - SWELL_RISE))


def _swell(span: float) -> tuple[float, float]:
    """(how long one letter's swell lasts, how strong it is 0..1) for a
    word held ``span`` seconds. A longer hold swells slower and further."""
    return (max(SWELL_MIN_S, min(SWELL_MAX_S, span)),
            max(0.0, min(1.0, 0.6 + 0.4 * (span - HELD_S))))


def _mix(a: QColor, b: QColor, f: float) -> QColor:
    """``a`` to ``b`` by ``f``, see-through colours included."""
    f = max(0.0, min(1.0, f))
    if f <= 0.0:
        return a
    if f >= 1.0:
        return b
    aa, ba = a.alphaF() * (1.0 - f), b.alphaF() * f
    alpha = aa + ba
    if alpha <= 0.0:
        return QColor(0, 0, 0, 0)
    return QColor.fromRgbF(min(1.0, (a.redF() * aa + b.redF() * ba) / alpha),
                           min(1.0, (a.greenF() * aa + b.greenF() * ba) / alpha),
                           min(1.0, (a.blueF() * aa + b.blueF() * ba) / alpha),
                           min(1.0, alpha))


def _soften(img: QImage, sigma: float, colour: QColor) -> QImage:
    """``img`` blurred (a gaussian, ``sigma`` in its own pixels). The
    picture has to be one colour throughout, ``colour``: then only how
    solid each pixel is needs blurring, a quarter of the work.

    Shrinking a picture and stretching it back is cheaper still, but it
    doesn't look out of focus, it looks low-resolution."""
    if sigma < 0.2:
        return img
    w, h = img.width(), img.height()
    raw = np.frombuffer(img.constBits(), np.uint8, count=h * img.bytesPerLine())
    alpha = raw.reshape(h, img.bytesPerLine())[:, 3:w * 4:4].astype(np.float32)
    r = max(1, int(sigma * 3.0 + 0.5))
    xs = np.arange(-r, r + 1, dtype=np.float32)
    kernel = np.exp(-xs * xs / (2.0 * sigma * sigma))
    kernel /= kernel.sum()
    for axis, n in ((0, h), (1, w)):
        wide = np.pad(alpha, ((r, r), (0, 0)) if axis == 0 else ((0, 0), (r, r)))
        alpha = np.zeros_like(alpha)
        for j, weight in enumerate(kernel):
            alpha += weight * (wide[j:j + n, :] if axis == 0 else wide[:, j:j + n])
    out = np.empty((h, w, 4), np.uint8)
    out[..., 3] = np.clip(alpha + 0.5, 0, 255)
    for at, part in ((0, colour.blue()), (1, colour.green()), (2, colour.red())):
        out[..., at] = np.clip(alpha * (part / 255.0) + 0.5, 0, 255)
    soft = QImage(out.data, w, h, w * 4, QImage.Format_ARGB32_Premultiplied).copy()
    soft.setDevicePixelRatio(img.devicePixelRatio())
    return soft


def _blit(p: QPainter, x: float, y: float, pix: QPixmap, src: QRectF) -> None:
    """Part of a cached picture, ``src`` in the picture's own points, drawn
    at (x, y). Qt reads a source rectangle in pixels, and on a screen at 2x
    (a Mac, a scaled Windows) points and pixels differ: measured in points,
    the sung words never lit and slivers of glow showed in the wrong place."""
    d = pix.devicePixelRatio()
    p.drawPixmap(QRectF(x, y, src.width(), src.height()), pix,
                 QRectF(src.x() * d, src.y() * d, src.width() * d, src.height() * d))


def _ladder(table, dist: int) -> tuple[float, int]:
    return table[min(max(0, dist), len(table) - 1)]


@dataclass
class _Block:
    index: int
    kind: str                      # "line" | "blank" | "note"
    line: WordLine | None
    words: list[str]
    rows: list[list[tuple[int, float, float]]] = field(default_factory=list)   # word, x, width
    tops: list[float] = field(default_factory=list)     # each row's top, from the block's
    small: int = 0                 # rows from here on are background vocals
    back: frozenset = frozenset()  # the words that are background vocals
    y: float = 0.0
    h: float = 0.0
    text_h: float = 0.0
    width: float = 0.0
    roman: str = ""


class LyricStage(QWidget):
    line_clicked = Signal(int)
    user_scrolled = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("lyricStage")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setMouseTracking(True)
        self.setCursor(Qt.ArrowCursor)
        self.clock = PlayClock()
        self._sheet: list[WordLine] = []
        self._roman: list = []
        self._blocks: list[_Block] = []
        self._layout_key: tuple | None = None
        self._pix: "OrderedDict[tuple, QPixmap]" = OrderedDict()
        self._glyph_cache: dict[tuple, list | None] = {}
        self._glyph_glow: dict[tuple, tuple[QPixmap, QPointF]] = {}
        self._held: dict[int, list[tuple[int, float, float]]] = {}
        self._swell_live = False
        self._warmed: tuple | None = None
        self._base_dy = 0.0
        # look
        self._sung = QColor("#ffffff")
        self._coming = QColor("#c8c8c8")
        self._past = QColor("#7a7a7a")
        self._pt = 22.0
        self._centered = False
        self._sweep_estimates = True
        self._pad_px = 22           # see set_insets
        self._edge_px = 56
        # state from the view
        self._idx = -1              # the latest line that has started
        self._lit = -1              # the line drawn as sung (-1 in a break)
        self._gap: tuple | None = None
        self._following = True
        # motion: per-line transitions and the glide
        self._trans: dict[int, tuple[str, float]] = {}     # index -> ("in"|"out", wall)
        self._offsets: list[float] = []     # where each block's glide started
        self._target = 0.0
        self._glide_t0 = 0.0
        self._glide_anchor = 0
        self._manual = 0.0
        self._hover = -1
        self._press: QPointF | None = None
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        # (wall, song time) as last drawn: see _time
        self._drawn: tuple[float, float] | None = None

    def _time(self, now: float) -> float:
        """Song time for a frame at ``now``. The playhead is only heard
        about four times a second and the clock coasts in between, so
        each report nudges it by a few hundredths of a second. Drawn
        straight, every nudge is a small jump in whatever is moving. This
        runs at the clock's own pace and only leans toward it, a tenth of
        the gap per frame; a real jump (a seek, a new song) is taken at
        once."""
        target = self.clock.now(now)
        last = self._drawn
        if last is None:
            self._drawn = (now, target)
            return target
        wall, shown = last
        dt = now - wall
        if dt <= 1e-4:
            return shown
        ahead = shown + dt * max(0.0, self.clock.rate if self.clock.running(now) else 0.0)
        gap = target - ahead
        if abs(gap) > 0.25 or dt > 0.5:
            ahead = target
        else:
            ahead += gap * min(1.0, 0.1 * dt / (FRAME_MS / 1000.0))
        self._drawn = (now, ahead)
        return ahead

    # ------------------------------------------------------------ feed

    def set_sheet(self, sheet: list[WordLine]) -> None:
        """New lines (a new song, another source) or the same lines with
        better timing. Same text keeps the layout and where it scrolled."""
        sheet = list(sheet or [])
        same = [l.text for l in sheet] == [l.text for l in self._sheet]
        self._sheet = sheet
        if same and self._blocks:
            for block, line in zip(self._blocks, sheet):
                block.line = line
            self._held = {}
            self.update()
            return
        self._roman = []
        self._layout_key = None
        self._drop_pixmaps()
        self._trans.clear()
        self._idx = self._lit = -1
        self._gap = None
        self._hover = -1
        self._offsets = []
        self._manual = 0.0
        self._relayout()
        self._jump()
        self.update()

    def set_roman(self, roman: list | None) -> None:
        """A romanized line under each line (None where there is none)."""
        roman = list(roman or [])
        if roman == self._roman:
            return
        self._roman = roman
        self._layout_key = None
        self._drop_pixmaps()
        self._relayout()
        self._jump()
        self.update()

    def set_look(self, *, sung: QColor, coming: QColor, past: QColor, pt: float,
                 centered: bool = False) -> None:
        key = (sung.rgba(), coming.rgba(), past.rgba(), round(float(pt), 2), bool(centered))
        if key == (self._sung.rgba(), self._coming.rgba(), self._past.rgba(),
                   round(self._pt, 2), self._centered):
            return
        relayout = (round(float(pt), 2), bool(centered)) != (round(self._pt, 2), self._centered)
        self._sung, self._coming, self._past = QColor(sung), QColor(coming), QColor(past)
        self._pt, self._centered = float(pt), bool(centered)
        self._drop_pixmaps()
        if relayout:
            self._layout_key = None
            self._relayout()
            self._jump()
        self.update()

    def set_sweep_estimates(self, on: bool) -> None:
        """Whether lines with no real word timing sweep too (their words
        spread across the line by length) or light whole."""
        self._sweep_estimates = bool(on)
        self.update()

    def set_position(self, secs: float) -> None:
        self.clock.report(float(secs))
        self._sync_timer()

    def set_state(self, idx: int, lit: int, gap: tuple | None) -> None:
        """Which line has started, which one is drawn as sung, and the
        break the dots are up for (next sung line, from, to) or None."""
        now = time.monotonic()
        if lit != self._lit:
            if 0 <= self._lit < len(self._blocks):
                self._trans[self._lit] = ("out", now)
            if 0 <= lit < len(self._blocks):
                self._trans[lit] = ("in", now)
        moved = (idx, lit, gap and gap[0]) != (self._idx, self._lit, self._gap and self._gap[0])
        self._idx, self._lit, self._gap = int(idx), int(lit), gap
        if moved and self._following:
            self._glide()
        self._sync_timer()
        self.update()

    def set_following(self, on: bool) -> None:
        on = bool(on)
        if on == self._following:
            return
        self._following = on
        if on:
            self._glide()
        else:
            self._manual = self._scroll_now(time.monotonic())
        self._sync_timer()
        self.update()

    def following(self) -> bool:
        return self._following

    def line_at(self, pos) -> int | None:
        """The line under ``pos`` (widget coordinates), or None."""
        now = time.monotonic()
        y = float(pos.y())
        for block in self._blocks:
            top = self._y_of(block, now)
            if top <= y < top + block.h and block.kind == "line":
                return block.index
        return None

    def lit_index(self) -> int:
        return self._lit

    # ------------------------------------------------------------ layout

    def _font(self, scale: float = 1.0, weight=QFont.Bold) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(1.0, self._pt * scale))
        f.setWeight(weight)
        return f

    @staticmethod
    def _px(n: float) -> int:
        return _scale.px(n)

    def _ratio(self) -> float:
        """How many pixels a point is on the screen this is on."""
        return max(1.0, float(self.devicePixelRatioF()))

    def _pad(self) -> float:
        return float(self._px(self._pad_px))

    def set_insets(self, *, pad: int | None = None, edge: int | None = None) -> None:
        """Room at the sides (``pad``) and how far in the lines fade at
        the top and bottom (``edge``), in px at scale 1. The tab's 22 and
        56 suit a page; a small panel (the mini player's) passes less so
        the lines keep their width and more of them are fully there."""
        if pad is not None and int(pad) != self._pad_px:
            self._pad_px = max(0, int(pad))
            self._layout_key = None
            self._relayout()
            self._drop_pixmaps()
        if edge is not None:
            self._edge_px = max(1, int(edge))
        self.update()

    def _relayout(self) -> None:
        width = float(self.width())
        key = (len(self._sheet), round(width), round(self._pt, 2), self._centered,
               self.font().family(), len(self._roman), self._pad_px)
        if key == self._layout_key:
            return
        self._layout_key = key
        self._drop_pixmaps()
        self._glyph_cache = {}
        self._held = {}
        fm = QFontMetricsF(self._font())
        rfm = QFontMetricsF(self._font(0.56, QFont.Medium))
        bfm = QFontMetricsF(self._back_font())
        space, bspace = fm.horizontalAdvance(" "), bfm.horizontalAdvance(" ")
        row_h = fm.height() * 1.16
        back_h = bfm.height() * 1.2
        gap = fm.height() * 0.46
        avail = max(60.0, width - 2 * self._pad())
        # what each line is, and its words
        told: list[tuple[str, list[str]]] = []
        for line in self._sheet:
            text = " ".join((line.text or "").split())
            if not text:
                told.append(("blank", []))
            elif not text.strip("♪♫ \t"):
                told.append(("note", ["•", "•", "•"]))
            else:
                told.append(("line", [w.text for w in line.words] if line.words else text.split()))
        voices = sheet_back_vocals([words if kind == "line" else [] for kind, words in told])

        def flow(items, metrics, between, run_gap=0.0):
            """Words onto rows: (word, text, run) in, rows of (word, x,
            width) out. A new run on the same row starts ``run_gap``
            further along."""
            rows: list[list[tuple[int, float, float]]] = []
            row: list[tuple[int, float, float]] = []
            x, last = 0.0, None
            for wi, word, run in items:
                ww = metrics.horizontalAdvance(word)
                if row and last is not None and run != last:
                    x += run_gap
                if row and x + ww > avail:
                    rows.append(row)
                    row, x = [], 0.0
                row.append((wi, x, ww))
                x += ww + between
                last = run
            if row:
                rows.append(row)
            return rows

        blocks: list[_Block] = []
        y = 0.0
        for i, (line, (kind, words), runs) in enumerate(zip(self._sheet, told, voices)):
            if kind == "blank":
                block = _Block(i, "blank", line, [], y=y, h=row_h * 0.38)
            else:
                back = frozenset(wi for wi, run in enumerate(runs) if run)
                # a background word is shown without its brackets
                words = [bare_back(w) if wi in back else w for wi, w in enumerate(words)]
                rows = flow([(wi, w, 0) for wi, w in enumerate(words) if wi not in back],
                            fm, space)
                small = len(rows)
                rows += flow([(wi, w, runs[wi]) for wi, w in enumerate(words)
                              if wi in back and w], bfm, bspace, bspace * BACK_RUN_GAP)
                if self._centered:
                    rows = [[(wi, x0 + (avail - (r[-1][1] + r[-1][2])) / 2.0, ww)
                             for wi, x0, ww in r] for r in rows]
                # the background rows tuck up under the line they belong to
                under = small * row_h - (row_h * BACK_LIFT_EM if 0 < small < len(rows) else 0.0)
                tops = [r * row_h if r < small else under + (r - small) * back_h
                        for r in range(len(rows))]
                text_h = under + (len(rows) - small) * back_h if len(rows) > small else small * row_h
                roman = ""
                if kind == "line" and i < len(self._roman) and self._roman[i]:
                    roman = str(self._roman[i])
                h = text_h + (rfm.height() * 1.25 if roman else 0.0)
                block = _Block(i, kind, line, words, rows, tops, small, back, y, h, text_h,
                               max((r[-1][1] + r[-1][2] for r in rows), default=0.0), roman)
            blocks.append(block)
            y += block.h + gap
        self._blocks = blocks
        self._row_h = row_h
        self._back_h = back_h
        # from the top of a row down to the line the letters sit on
        self._base_dy = fm.ascent() + (row_h - fm.height()) / 2.0
        self._back_dy = bfm.ascent() + (back_h - bfm.height()) / 2.0
        self._content_h = y

    def _back_font(self) -> QFont:
        return self._font(BACK_SCALE, QFont.DemiBold)

    def _row(self, block: _Block, r: int) -> tuple[float, float, float]:
        """A row of a block: its top (from the block's), how tall it is,
        and how far down the line its letters sit on is. A row of
        background vocals is the smaller kind."""
        top = block.tops[r] if r < len(block.tops) else r * self._row_h
        if r >= block.small:
            return top, self._back_h, self._back_dy
        return top, self._row_h, self._base_dy

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._relayout()
        self._jump()

    def sizeHint(self) -> QSize:
        return QSize(self._px(420), self._px(320))

    # ------------------------------------------------------------ the glide

    def _anchor_block(self) -> int:
        n = len(self._blocks)
        if n == 0:
            return 0
        if 0 <= self._lit < n:
            return self._lit
        if self._gap is not None and 0 <= int(self._gap[0]) < n:
            return int(self._gap[0])
        return min(max(self._idx, 0), n - 1)

    def _dots_h(self) -> float:
        return getattr(self, "_row_h", 30.0) * 0.9

    def _aim(self) -> float:
        """Scroll offset that puts the anchor line at the reading spot."""
        if not self._blocks:
            return 0.0
        block = self._blocks[self._anchor_block()]
        spot = self.height() * ANCHOR
        if block.h > self.height() * 0.5:
            spot = self.height() * 0.12
        return block.y - spot

    def _glide_dur(self) -> tuple[float, float]:
        level = motion_module.intensity()
        if level == motion_module.Intensity.OFF:
            return 0.0, 0.0
        if level == motion_module.Intensity.FULL:
            return GLIDE_S, STAGGER_S
        return GLIDE_LITE_S, 0.0

    def _progress(self, i: int, now: float) -> float:
        dur, stagger = self._glide_dur()
        if dur <= 0.0:
            return 1.0
        delay = stagger * min(max(i - self._glide_anchor, 0), STAGGER_MAX)
        return _ease_out((now - self._glide_t0 - delay) / dur)

    def _scroll_of(self, i: int, now: float) -> float:
        if not self._following:
            return self._manual
        start = self._offsets[i] if i < len(self._offsets) else self._target
        return start + (self._target - start) * self._progress(i, now)

    def _scroll_now(self, now: float) -> float:
        return self._scroll_of(self._anchor_block(), now)

    def _gap_open(self, now_t: float) -> float:
        """How open the room for the break's dots is, 0..1."""
        if self._gap is None:
            return 0.0
        a, b = float(self._gap[1]), float(self._gap[2])
        if b - a < DOT_IN_S + DOT_OUT_S:
            return 0.0
        return max(0.0, min(1.0, (now_t - a) / DOT_IN_S, (b - now_t) / DOT_OUT_S))

    def _gap_note(self) -> int:
        """The ♪ line the break's dots are drawn on, or -1: one right
        above the line the break leads to (blank lines aside). It is
        already three dots; a second set over it would be one too many."""
        if self._gap is None:
            return -1
        k = int(self._gap[0]) - 1
        while 0 <= k < len(self._blocks) and self._blocks[k].kind != "line":
            if self._blocks[k].kind == "note":
                return k
            k -= 1
        return -1

    def _settled(self, i: int, now: float) -> bool:
        """Whether line ``i`` is standing still: not gliding, and no room
        opening or closing for a break's dots."""
        if self._following and self._progress(i, now) < 1.0:
            return False
        if self._gap is None or self._gap_note() >= 0:
            return True
        return self._gap_open(self._time(now)) in (0.0, 1.0)

    def _y_of(self, block: _Block, now: float) -> float:
        shift = 0.0
        if (self._gap is not None and block.index >= int(self._gap[0])
                and self._gap_note() < 0):
            shift = self._dots_h() * _swing(self._gap_open(self._time(now)))
        return block.y + shift - self._scroll_of(block.index, now)

    def _glide(self) -> None:
        """Set off toward the anchor line from wherever each line is."""
        now = time.monotonic()
        self._offsets = [self._scroll_of(i, now) for i in range(len(self._blocks))]
        self._target = self._aim()
        self._glide_t0 = now
        self._glide_anchor = self._anchor_block()
        self._sync_timer()

    def _jump(self) -> None:
        self._target = self._aim()
        self._offsets = [self._target] * len(self._blocks)
        self._glide_t0 = 0.0
        self._glide_anchor = self._anchor_block()

    def _gliding(self, now: float) -> bool:
        if not self._following or not self._blocks:
            return False
        dur, stagger = self._glide_dur()
        return now - self._glide_t0 < dur + stagger * STAGGER_MAX + 0.02

    # ------------------------------------------------------------ the clock

    def _busy(self, now: float) -> bool:
        if self._gliding(now):
            return True
        if any(now - t < max(SCALE_S, LIT_FADE_S) for _k, t in self._trans.values()):
            return True
        if not self.clock.running(now):
            return False
        return self._lit >= 0 or self._gap is not None or self._swell_live

    def _dots_moving(self, now: float) -> bool:
        """Whether one of a break's dots is swelling or settling, or the
        room for them is opening or closing."""
        if self._gap is None:
            return False
        t = self._time(now)
        if any(self._dot_grow(t)):
            return True
        return self._gap_note() < 0 and 0.0 < self._gap_open(t) < 1.0

    def _fine(self, now: float) -> bool:
        """Whether what moves is slow and small (see _frame_ms)."""
        return (self._swell_live or self._gliding(now) or self._dots_moving(now)
                or any(now - t < max(SCALE_S, LIT_FADE_S) for _k, t in self._trans.values()))

    def _settle(self, now: float) -> None:
        """Forget the line changes that are over."""
        for i in [i for i, (_k, t) in self._trans.items() if now - t > max(SCALE_S, LIT_FADE_S)]:
            if i != self._lit:
                del self._trans[i]

    def _frame_ms(self, now: float) -> int:
        """How long until the next frame. A word filling is fine at 60 a
        second. A swell, a glide, a line change or a break's dot growing
        is slow, small movement,
        which visibly steps at that pace on a 240 Hz screen, so those get
        a frame per screen refresh, up to MAX_FPS."""
        if not self._fine(now):
            return FRAME_MS
        screen = self.screen()
        hz = float(screen.refreshRate()) if screen is not None else 60.0
        if not 30.0 <= hz <= 1000.0:
            hz = 60.0
        return min(FRAME_MS, max(1, round(1000.0 / min(hz, MAX_FPS))))

    def _sync_timer(self) -> None:
        want = self.isVisible() and bool(self._blocks) and self._busy(time.monotonic())
        if want and not self._timer.isActive():
            self._timer.setInterval(self._frame_ms(time.monotonic()))
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        self._settle(now)
        self.update()
        if not self._busy(now):
            self._timer.stop()
            return
        pace = self._frame_ms(now)
        if pace != self._timer.interval():
            self._timer.setInterval(pace)
        self._warm(now)

    def _warm(self, now: float) -> None:
        """Make one picture the next line change will want, ahead of it.
        A change gives most lines on screen a new colour, focus or size,
        and making them all in the frame the glide starts would hitch
        it."""
        nxt = self._lit + 1
        if self._lit < 0 or not self._following or self._warmed == (nxt, self._layout_key):
            return
        still = motion_module.intensity() == motion_module.Intensity.OFF
        height, reach = float(self.height()), self._row_h * 3.0
        for block in self._blocks:
            if block.kind != "line":
                continue
            y = self._y_of(block, now)
            if y + block.h < -reach or y > height + reach:
                continue
            dist = block.index - nxt
            if dist == 0:
                wants = [("coming", 0, False), ("sung", 0, False), ("glow", 0, False)]
            elif dist > 0:
                wants = [("coming", _ladder(COMING, dist)[1], not still)]
            else:
                wants = [("past", _ladder(PAST, -dist)[1], not still)]
                if dist == -1:
                    wants.append(("past", 0, False))    # while it fades back
            for kind, level, rest in wants:
                if (block.index, kind, level, rest) not in self._pix:
                    self._pixmap(block, kind, level, rest)
                    return
        self._warmed = (nxt, self._layout_key)

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._jump()
        self._sync_timer()

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        self._timer.stop()

    # ------------------------------------------------------------ pixmaps

    def _margin(self) -> int:
        return self._px(14)

    def _drop_pixmaps(self) -> None:
        self._pix.clear()
        self._warmed = None
        self._glyph_glow.clear()

    def _pixmap(self, block: _Block, kind: str, level: int = 0,
                rest: bool = False) -> QPixmap:
        """The block in one colour ("sung" | "coming" | "past") at one
        focus level, or the sung colour's glow. ``rest`` is the block at
        the size of a line that isn't being sung, drawn at that size (not
        the full-size picture shrunk), about the point the line grows
        from, so it lands where the shrunk one would."""
        key = (block.index, kind, level, rest)
        hit = self._pix.get(key)
        if hit is not None:
            self._pix.move_to_end(key)
            return hit
        dpr = self._ratio()
        m = self._margin()
        avail = max(60.0, self.width() - 2 * self._pad())
        w = int(avail + 2 * m + 1)
        h = int(block.h + 2 * m + 1)
        img = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)),
                     QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.transparent)
        colour = {"sung": self._sung, "glow": self._sung, "halo": self._sung,
                  "coming": self._coming, "past": self._past}[kind]
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        if rest:
            ax, ay = m + (avail / 2.0 if self._centered else 0.0), m + block.h / 2.0
            p.translate(ax, ay)
            p.scale(REST_SCALE, REST_SCALE)
            p.translate(-ax, -ay)
        font, back_font = self._font(), self._back_font()
        quiet = QColor(colour)
        quiet.setAlphaF(colour.alphaF() * (BACK_REST if kind in ("coming", "past") else BACK_SUNG))
        for r, row in enumerate(block.rows):
            top, _rh, down = self._row(block, r)
            base = m + top + down
            behind = r >= block.small           # a row of background vocals
            p.setFont(back_font if behind else font)
            p.setPen(quiet if behind else colour)
            for wi, x, _ww in row:
                # as shapes where the word has them: the same shapes a
                # swelling word is drawn from, so a word going into or
                # out of its swell doesn't change by a pixel
                glyphs = self._glyphs(block, wi) if block.kind == "line" else None
                if glyphs is None:
                    p.drawText(QPointF(m + x, base), block.words[wi])
                    continue
                for gx, _w, dy, outline in glyphs:
                    p.fillPath(outline.translated(m + x + gx, base + dy), colour)
        if block.roman:
            rfont = self._font(0.56, QFont.Medium)
            rfm = QFontMetricsF(rfont)
            p.setFont(rfont)
            soft = QColor(colour)
            soft.setAlphaF(colour.alphaF() * 0.8)
            p.setPen(soft)
            text = rfm.elidedText(block.roman, Qt.ElideRight, avail)
            x = m + ((avail - rfm.horizontalAdvance(text)) / 2.0 if self._centered else 0.0)
            p.drawText(QPointF(x, m + block.text_h + rfm.ascent() + rfm.height() * 0.1), text)
        p.end()
        em = {"glow": GLOW_EM, "halo": HALO_EM}.get(
            kind, BLUR_EM[min(level, len(BLUR_EM) - 1)])
        img = _soften(img, em * self._row_h * dpr, colour)
        pix = QPixmap.fromImage(img)
        pix.setDevicePixelRatio(dpr)
        self._pix[key] = pix
        while len(self._pix) > PIX_CACHE:
            self._pix.popitem(last=False)
        return pix

    def _holds(self, block: _Block) -> bool:
        """Whether this line's held words get the swell: real word timing
        only (an estimate spreads words by length and says nothing about
        a hold), and not with motion off."""
        return (block.line is not None and block.line.timing in SWEPT
                and self._sweeps(block)
                and motion_module.intensity() != motion_module.Intensity.OFF)

    def _glyphs(self, block: _Block, wi: int) -> list | None:
        """A word as the shapes of its letters, left to right: (x from
        the word's left, width, y from the line the letters sit on, the
        outline). None when it can't be drawn that way (an emoji has no
        outline), and then the word is drawn like any other."""
        if wi in block.back:
            return None             # background vocals are small type, drawn as text
        key = (block.index, wi)
        if key in self._glyph_cache:
            return self._glyph_cache[key]
        out = self._shape(block.words[wi])
        self._glyph_cache[key] = out
        return out

    def _shape(self, text: str) -> list | None:
        layout = QTextLayout(text, self._font())
        layout.beginLayout()
        line = layout.createLine()
        if not line.isValid():
            layout.endLayout()
            return None
        line.setLineWidth(1e7)
        layout.endLayout()
        ascent = line.ascent()
        found = []
        for run in layout.glyphRuns():
            raw = run.rawFont()
            indexes = list(run.glyphIndexes())
            advances = raw.advancesForGlyphIndexes(indexes)
            for glyph, at, adv in zip(indexes, run.positions(), advances):
                outline = raw.pathForGlyph(glyph)
                if outline.isEmpty():
                    if adv.x() > 0.01:
                        return None
                    continue
                found.append((at.x(), adv.x(), at.y() - ascent, outline))
        found.sort(key=lambda g: g[0])
        out: list[list] = []
        for x, w, dy, outline in found:
            if w <= 0.01 and out:
                # an accent that sits on the letter before it: one shape
                out[-1][3].addPath(outline.translated(x - out[-1][0], dy - out[-1][2]))
                continue
            out.append([x, w, dy, QPainterPath(outline)])
        return [tuple(g) for g in out] or None

    def _letter_glow(self, block: _Block, wi: int, k: int, outline: QPainterPath
                     ) -> tuple[QPixmap, QPointF]:
        """One letter's glow, and where it goes from the letter's own
        origin. The line's glow can't be used under a swelling word: it
        stays where the letters were, and reads as a shadow under them."""
        key = (block.index, wi, k)
        hit = self._glyph_glow.get(key)
        if hit is not None:
            return hit
        dpr = self._ratio()
        pad = GLOW_EM * self._row_h * 3.2
        box = outline.boundingRect().adjusted(-pad, -pad, pad, pad)
        img = QImage(max(1, round(box.width() * dpr)), max(1, round(box.height() * dpr)),
                     QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.scale(dpr, dpr)
        p.translate(-box.left(), -box.top())
        p.fillPath(outline, self._sung)
        p.end()
        pix = QPixmap.fromImage(_soften(img, GLOW_EM * self._row_h * dpr, self._sung))
        pix.setDevicePixelRatio(dpr)
        hit = (pix, QPointF(box.left(), box.top()))
        self._glyph_glow[key] = hit
        return hit

    def _held_words(self, block: _Block) -> list[tuple[int, float, float]]:
        """(word, from, until) for each held word of the line: when its
        letters are drawn one at a time. That runs past the word's end,
        since the last letters set off late and each takes its time."""
        hit = self._held.get(block.index)
        if hit is None:
            hit = []
            if block.line is not None and len(block.line.words) == len(block.words):
                for wi, word in enumerate(block.line.words):
                    span = word.end - word.start
                    if span >= HELD_S and self._glyphs(block, wi) is not None:
                        # until the swell is over, and the glow has gone:
                        # the letters carry their own glow, and handing it
                        # back to the line's while it still shows would jump
                        hit.append((wi, word.start,
                                    max(word.start + SWELL_STAGGER * span + _swell(span)[0],
                                        word.end + GLOW_S + 0.05)))
            self._held[block.index] = hit
        return hit

    def _swelling(self, block: _Block, t: float) -> set[int]:
        """The words of the line drawn letter by letter at ``t``."""
        if block.kind != "line" or not self._holds(block):
            return set()
        return {wi for wi, start, until in self._held_words(block) if start <= t < until}

    def _grown(self, block: _Block, live: set[int]) -> list[QRectF]:
        """Where those words sit, in the block's pixmap coordinates. The
        plain copy of the line leaves them out; their letters are drawn
        over it. A little wider than the word, for letters that lean past
        their own box."""
        m = float(self._margin())
        lean = float(self._px(2))
        return [QRectF(m + x - lean, m + self._row(block, r)[0], ww + 2 * lean, self._row_h)
                for r, row in enumerate(block.rows) for wi, x, ww in row if wi in live]

    # ------------------------------------------------------------ paint

    def _activity(self, i: int, now: float) -> tuple[float, float]:
        """(how much line ``i`` is the sung one, 0..1, eased; how lit its
        sung words still are after it stopped being it)."""
        tr = self._trans.get(i)
        if i == self._lit:
            if tr is None or tr[0] != "in":
                return 1.0, 1.0
            return _ease_out((now - tr[1]) / SCALE_S), 1.0
        if tr is None or tr[0] != "out":
            return 0.0, 0.0
        age = now - tr[1]
        return 1.0 - _ease_out(age / SCALE_S), max(0.0, 1.0 - age / LIT_FADE_S)

    def _sweeps(self, block: _Block) -> bool:
        line = block.line
        if line is None or not line.words or len(line.words) != len(block.words):
            return False
        return line.timing in SWEPT or self._sweep_estimates

    def paintEvent(self, _ev) -> None:
        if not self._blocks:
            return
        self._relayout()
        now = time.monotonic()
        t = self._time(now)
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        height = float(self.height())
        pad, m = self._pad(), self._margin()
        dpr = self._ratio()
        ref = self._lit if self._lit >= 0 else self._anchor_block()
        in_break = self._lit < 0
        edge = float(self._px(self._edge_px))
        still = motion_module.intensity() == motion_module.Intensity.OFF
        swelling = False
        for block in self._blocks:
            y = self._y_of(block, now)
            if y + block.h < -m or y > height + m or block.kind == "blank":
                continue
            i = block.index
            act, lit_left = self._activity(i, now)
            dist = i - ref
            if dist == 0 and in_break:
                opacity, level = COMING[1]          # the line the dots lead to
            elif dist >= 0:
                opacity, level = _ladder(COMING, dist)
            else:
                opacity, level = _ladder(PAST, -dist)
            if i == self._lit:
                # a line change eases its brightness in and out with the
                # rest of the change, it doesn't step
                opacity = COMING[1][0] + (opacity - COMING[1][0]) * act
            elif lit_left > 0.0:
                opacity += (1.0 - opacity) * lit_left
            if not self._following or i == self._hover:
                # scrolled by hand, or pointed at: readable, in focus
                opacity, level = max(opacity, 0.85 if i == self._hover else 0.7), 0
            if block.kind == "note":
                opacity *= 0.7
            # lines sliding in or out at the top and bottom
            opacity *= max(0.0, min(1.0, (y + block.h) / edge, (height - y) / edge))
            if opacity <= 0.01:
                continue
            if block.kind == "note":
                self._paint_note(p, block, y, opacity, t, level)
                continue
            past = dist < 0 and i != self._lit
            live = self._swelling(block, t)
            lit = 1.0 if i == self._lit else lit_left
            s = 1.0 if still else REST_SCALE + (1.0 - REST_SCALE) * act
            # a line at its resting size with nothing going on is copied
            # from a picture made at that size; only one on its way between
            # sizes, or still lit, is the full-size picture stretched
            resting = s < 1.0 and act <= 0.0 and lit <= 0.0 and not live
            origin = QPointF(pad - m, y - m)
            if (resting or s >= 1.0) and self._settled(i, now):
                # onto whole pixels: between them, every letter is smeared
                origin = QPointF(round(origin.x() * dpr) / dpr, round(origin.y() * dpr) / dpr)
            p.save()
            if not resting and s < 1.0:
                ox = pad + (max(60.0, self.width() - 2 * pad) / 2.0 if self._centered else 0.0)
                oy = y + block.h / 2.0
                p.translate(ox, oy)
                p.scale(s, s)
                p.translate(-ox, -oy)
            p.setOpacity(opacity)
            base = self._pixmap(block, "past" if past else "coming", level, resting)
            if live:
                # a swelling word's letters are drawn over the line; leave
                # its plain copy out or it would show around their edges
                swelling = True
                keep = QRegion(QRectF(origin.x(), origin.y(), base.deviceIndependentSize().width(),
                                      base.deviceIndependentSize().height()).toAlignedRect())
                for rect in self._grown(block, live):
                    keep -= QRegion(rect.translated(origin).toAlignedRect())
                p.setClipRegion(keep)
                p.drawPixmap(origin, base)
                p.setClipping(False)
            else:
                p.drawPixmap(origin, base)
            # the sung line, the one just sung while it fades back, and any
            # line with a letter still on its way down: a held word at the
            # end of a line finishes its swell after the next line starts
            if block.kind == "line" and (lit > 0.0 or live):
                self._paint_sung(p, block, origin, t, opacity, lit, live,
                                 self._past if past else self._coming)
            p.restore()
            if i == self._hover and block.kind == "line" and block.line is not None:
                self._paint_time(p, block, y)
        self._paint_dots(p, now, t)
        p.end()
        self._swell_live = swelling

    def _paint_sung(self, p: QPainter, block: _Block, origin: QPointF, t: float,
                    opacity: float, lit: float, live: set[int], base: QColor) -> None:
        """What is sung of a line, over its plain copy. ``lit`` is how
        lit the sung words are (1 for the sung line, falling to 0 on the
        one before it); ``live`` the words drawn letter by letter, in
        ``base`` where they aren't sung yet."""
        line = block.line
        sung = self._pixmap(block, "sung")
        if not self._sweeps(block):
            if lit > 0.0:
                p.setOpacity(opacity * lit)
                p.drawPixmap(origin, sung)
            return
        glow = self._pixmap(block, "glow")
        m = float(self._margin())
        stepped = motion_module.intensity() == motion_module.Intensity.OFF
        holds = self._holds(block)
        feather = 0.0 if stepped else self._row_h * FEATHER_EM
        spill = float(self._px(9))
        whole = feather
        for r, row in enumerate(block.rows):
            row_top, row_h, _down = self._row(block, r)
            top = m + row_top
            behind = r >= block.small           # background vocals: smaller type
            feather = whole * row_h / self._row_h
            for wi, x, ww in row:
                word = line.words[wi]
                if t < word.start or (lit <= 0.0 and wi not in live):
                    continue
                span = max(1e-3, word.end - word.start)
                frac = min(1.0, (t - word.start) / span)
                if stepped:
                    n = max(1, len(word.text))
                    frac = int(frac * n + 1e-6) / n
                # the wipe runs a feather past the word so its end fills too
                reach = (ww + feather) * frac
                solid = max(0.0, min(ww, reach - feather))
                glow_a = lit * (1.0 if t < word.end
                                else max(0.0, 1.0 - (t - word.end) / GLOW_S))
                if holds and not behind and span >= HELD_S and glow_a > 0.0:
                    # the wide glow comes up while the word is held. Its
                    # sides fade out: the pixmap holds every word's glow,
                    # and a straight cut would show as the edge of a box
                    wide = spill * 3.2
                    halo = self._pixmap(block, "halo")
                    strength = opacity * HALO_ALPHA * _ease_in_out(frac) * glow_a
                    x0, x1 = m + x - wide, m + x + min(ww, reach) + wide
                    y0, hh = top - wide, row_h + 2 * wide
                    step = wide / HALO_EDGE_STEPS
                    for k in range(HALO_EDGE_STEPS):
                        p.setOpacity(strength * (k + 0.5) / HALO_EDGE_STEPS)
                        for sx in (x0 + k * step, x1 - (k + 1) * step):
                            src = QRectF(sx, y0, step, hh)
                            _blit(p, origin.x() + sx, origin.y() + y0, halo, src)
                    src = QRectF(x0 + wide, y0, max(0.0, x1 - x0 - 2 * wide), hh)
                    p.setOpacity(strength)
                    _blit(p, origin.x() + src.x(), origin.y() + src.y(), halo, src)
                if glow_a > 0.0 and not stepped and wi not in live:
                    gw = min(ww, reach) + 2 * spill
                    src = QRectF(m + x - spill, top - spill, gw, row_h + 2 * spill)
                    p.setOpacity(opacity * GLOW_ALPHA * glow_a)
                    _blit(p, origin.x() + src.x(), origin.y() + src.y(), glow, src)
                if wi in live:
                    self._paint_letters(p, block, origin, wi, m + x, top, word, t,
                                        reach, feather, opacity, lit, glow_a, base)
                    continue
                if solid > 0.0:
                    src = QRectF(m + x, top, solid, row_h)
                    p.setOpacity(opacity * lit)
                    _blit(p, origin.x() + src.x(), origin.y() + src.y(), sung, src)
                if feather > 0.0 and frac < 1.0 + 1e-6 and reach > solid:
                    step = feather / FEATHER_STEPS
                    for k in range(FEATHER_STEPS):
                        x0 = solid + k * step
                        x1 = min(ww, x0 + step)
                        if x1 <= x0 or x0 >= min(ww, reach):
                            break
                        src = QRectF(m + x + x0, top, x1 - x0, row_h)
                        p.setOpacity(opacity * lit * (1.0 - (k + 0.5) / FEATHER_STEPS))
                        _blit(p, origin.x() + src.x(), origin.y() + src.y(), sung, src)

    def _paint_letters(self, p: QPainter, block: _Block, origin: QPointF, wi: int,
                       left: float, top: float, word, t: float, reach: float,
                       feather: float, opacity: float, lit: float, glow_a: float,
                       base: QColor) -> None:
        """A held word, a letter at a time, as shapes. The wipe runs
        through them as it does through any word. Each letter also swells
        and rises, then eases back (_bump), setting off a little after
        the one before it; the others shift along to make room, so the
        bigger letters don't crowd each other. Each carries its own glow
        with it."""
        glyphs = self._glyphs(block, wi)
        span = max(1e-3, word.end - word.start)
        dur, amount = _swell(span)
        width = max(1.0, glyphs[-1][0] + glyphs[-1][1])
        ups = [_bump((t - word.start - SWELL_STAGGER * span * gx / width) / dur)
               for gx, _w, _dy, _path in glyphs]
        extra = [HELD_GROW * amount * up * w for up, (_gx, w, _dy, _path) in zip(ups, glyphs)]
        total = sum(extra)
        base_y = origin.y() + top + self._base_dy
        solid = reach - feather
        white = QColor(255, 255, 255)
        run = 0.0
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setOpacity(opacity)
        p.setPen(Qt.NoPen)
        for k, ((gx, w, dy, outline), up, more) in enumerate(zip(glyphs, ups, extra)):
            shift = (run + more / 2.0 - total * SWELL_LEFT) * SWELL_SPREAD
            run += more
            size = 1.0 + HELD_GROW * amount * up
            a, b = solid - gx, reach - gx       # the wipe's edge, from this letter's left
            box = outline.boundingRect()
            if lit <= 0.0 or b <= box.left():
                brush = QBrush(base)
            else:
                colour = _mix(base, _mix(self._sung, white, HELD_SHINE * up), lit)
                if a >= box.right():
                    brush = QBrush(colour)
                else:
                    fade = QLinearGradient(a, 0.0, max(b, a + 0.5), 0.0)
                    fade.setColorAt(0.0, colour)
                    fade.setColorAt(1.0, base)
                    brush = QBrush(fade)
            p.save()
            p.translate(origin.x() + left + gx + w / 2.0 + shift,
                        base_y + dy - self._row_h * HELD_LIFT_EM * amount * up)
            p.scale(size, size)
            p.translate(-w / 2.0, 0.0)
            # its glow, as far in as the wipe is through the letter
            through = _ease_in_out((b - box.left()) / max(box.width(), feather, 1.0))
            shine = GLOW_ALPHA * glow_a * through * (1.0 + SWELL_GLOW * up)
            if shine > 0.004:
                pix, at = self._letter_glow(block, wi, k, outline)
                p.setOpacity(opacity * min(1.0, shine))
                p.drawPixmap(at, pix)
                p.setOpacity(opacity)
            p.fillPath(outline, brush)
            p.restore()
        p.restore()

    def _paint_time(self, p: QPainter, block: _Block, y: float) -> None:
        secs = max(0.0, float(block.line.start))
        text = f"{int(secs // 60)}:{int(secs % 60):02d}"
        font = self._font(0.5, QFont.Medium)
        fm = QFontMetricsF(font)
        p.setFont(font)
        colour = QColor(self._coming)
        p.setOpacity(0.7)
        p.setPen(colour)
        x = self.width() - self._pad() - fm.horizontalAdvance(text)
        first = self._row(block, 0)[1] if block.rows else self._row_h
        p.drawText(QPointF(x, y + first / 2.0 + fm.ascent() / 2.0 - fm.descent() / 2.0), text)

    def _dot_fills(self, t: float) -> tuple[float, float, float]:
        """How lit each of the break's three dots is at ``t``: one after
        another across the break, all letting go as it ends."""
        if self._gap is None:
            return 0.0, 0.0, 0.0
        a, b = float(self._gap[1]), float(self._gap[2])
        left = _swing((b - t) / _dot_turn(a, b)[2])
        return tuple(f * left for f in dot_fills(a, b, t))

    def _dot_grow(self, t: float) -> tuple[float, float, float]:
        """How swollen each of the break's dots is at ``t``. Not at all
        with motion off: they only light up then."""
        if self._gap is None or motion_module.intensity() == motion_module.Intensity.OFF:
            return 0.0, 0.0, 0.0
        return dot_grow(float(self._gap[1]), float(self._gap[2]), t)

    def _draw_dots(self, p: QPainter, y: float, t: float, fills, dim: float,
                   size: float = 1.0, *, soft: float = 0.0,
                   grow=(0.0, 0.0, 0.0)) -> None:
        """Three dots centred on ``y``: ``dim`` opaque where unlit, up to
        solid and in the sung colour as each lights. ``grow`` is how much
        bigger than its size each one is right now (the break's count:
        dot_grow). ``soft`` blurs them (px), like a line that far from
        the sung one."""
        d = self._row_h * 0.26
        gap = d * 0.85
        pad = self._pad()
        left = pad + ((max(60.0, self.width() - 2 * pad) - (3 * d + 2 * gap)) / 2.0
                      if self._centered else 0.0)
        p.save()
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setPen(Qt.NoPen)
        for k, fill in enumerate(fills):
            opacity = dim + (1.0 - dim) * fill
            colour = _mix(self._coming, self._sung, fill)
            r = d / 2.0 * size * (1.0 + grow[k])
            if opacity <= 0.004 or r <= 0.05:
                continue
            centre = QPointF(left + d / 2.0 + k * (d + gap), y)
            p.setOpacity(opacity)
            if soft > 0.05:
                # a blurred disc: solid inside, fading out over the blur's
                # reach on both sides of the edge
                reach = 1.5 * soft
                outer = r + reach
                brush = QRadialGradient(centre, outer)
                clear = QColor(colour)
                clear.setAlpha(0)
                brush.setColorAt(0.0, colour)
                brush.setColorAt(max(0.0, (r - reach) / outer), colour)
                brush.setColorAt(1.0, clear)
                p.setBrush(brush)
                p.drawEllipse(centre, outer, outer)
            else:
                p.setBrush(colour)
                p.drawEllipse(centre, r, r)
        p.restore()

    def _paint_note(self, p: QPainter, block: _Block, y: float, opacity: float,
                    t: float, level: int = 0) -> None:
        """A ♪ line: three dots. In the break it sits in, they are the
        break's dots and fill as it passes. Out of focus by ``level``,
        like any line that far from the sung one."""
        mine = block.index == self._gap_note()
        fills = self._dot_fills(t) if mine else (0.0, 0.0, 0.0)
        grow = self._dot_grow(t) if mine else (0.0, 0.0, 0.0)
        soft = BLUR_EM[min(level, len(BLUR_EM) - 1)] * self._row_h
        self._draw_dots(p, y + block.h / 2.0, t, fills, opacity, soft=soft, grow=grow)

    def _paint_dots(self, p: QPainter, now: float, t: float) -> None:
        """A break with no ♪ line of its own: three dots where the next
        line will be, in room that opens for them."""
        if self._gap is None or self._gap_note() >= 0:
            return
        nxt = int(self._gap[0])
        open_ = _swing(self._gap_open(t))
        if open_ <= 0.01 or not (0 <= nxt < len(self._blocks)):
            return
        y = self._y_of(self._blocks[nxt], now) - self._dots_h() * 0.62
        self._draw_dots(p, y, t, self._dot_fills(t), 0.35 * open_, open_,
                        grow=self._dot_grow(t))

    # ------------------------------------------------------------ the mouse

    def _scroll_span(self) -> tuple[float, float]:
        """How far it scrolls by hand: first line at the reading spot to
        last line half-way up."""
        lo = -self.height() * ANCHOR
        return lo, max(lo, getattr(self, "_content_h", 0.0) - self.height() * 0.5)

    def _manual_scroll(self, dy: float) -> None:
        now = time.monotonic()
        if self._following:
            self._manual = self._scroll_now(now)
            self._following = False
        lo, hi = self._scroll_span()
        self._manual = max(lo, min(hi, self._manual + dy))
        self.user_scrolled.emit()
        self.update()

    def wheelEvent(self, ev) -> None:
        # pixel deltas are a touchpad's own distance, but only with a
        # scroll phase: on KDE wayland a mouse wheel carries 15 px a
        # notch too, and following those barely moved the lyrics
        pixels = ev.pixelDelta().y()
        if pixels and ev.phase() != Qt.NoScrollPhase:
            dy = -float(pixels)
        else:
            dy = -ev.angleDelta().y() / 120.0 * self._row_h * 1.6
        if dy:
            self._manual_scroll(dy)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:
        self._point(ev.position())

    def _point(self, pos: QPointF) -> None:
        hit = self.line_at(pos)
        hit = -1 if hit is None else hit
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.PointingHandCursor if hit >= 0 else Qt.ArrowCursor)
            self.update()

    def leaveEvent(self, ev) -> None:
        super().leaveEvent(ev)
        if self._hover != -1:
            self._hover = -1
            self.update()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._press = ev.position()
        super().mousePressEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        press, self._press = self._press, None
        if ev.button() == Qt.LeftButton and press is not None:
            if (ev.position() - press).manhattanLength() < self._px(6):
                hit = self.line_at(ev.position())
                if hit is not None:
                    self.line_clicked.emit(hit)
                    return
        super().mouseReleaseEvent(ev)


def is_sweepable(line: WordLine | None) -> bool:
    """Whether a line carries real word timing (not spread by length)."""
    return line is not None and bool(line.words) and line.timing in SWEPT


__all__ = ["LyricStage", "is_sweepable", "lyric_words"]
