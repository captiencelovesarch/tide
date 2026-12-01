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
  * a break in the singing as three dots that fill in turn where the
    next line will be.

Painting is from cached pixmaps (a line is drawn as text once per colour
and focus level, then blitted), so a frame is a handful of blits. The
timer only runs while something moves: a word being sung, a glide, a
fade. Paused, it costs nothing.

It keeps its own clock between position reports (karaoke_line.PlayClock)
and knows nothing about fetching, sources or menus: LyricsView feeds it
a sheet, the playhead and which line is lit, and listens for a click on
a line and for the user scrolling.
"""
from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import lyric_words
from ..lyric_words import WordLine
from . import motion as motion_module, scale as _scale
from .karaoke_line import PlayClock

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
DOT_IN_S, DOT_OUT_S = 0.25, 0.35
PIX_CACHE = 96
# (opacity, focus level) by lines away from the sung one; the last entry
# holds for everything further. Focus: 0 sharp, 1 soft, 2 softer.
COMING = ((1.0, 0), (0.78, 0), (0.60, 1), (0.46, 1), (0.36, 2))
PAST = ((1.0, 0), (0.62, 0), (0.44, 1), (0.34, 2))
BLUR_DIV = (1, 2, 3)        # focus level -> downscale factor
GLOW_DIV = 5
SWEPT = ("source", "aligned")


def _ease_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - t) ** 4


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 4 * t * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def _ladder(table, dist: int) -> tuple[float, int]:
    return table[min(max(0, dist), len(table) - 1)]


@dataclass
class _Block:
    index: int
    kind: str                      # "line" | "blank" | "note"
    line: WordLine | None
    words: list[str]
    rows: list[list[tuple[int, float, float]]] = field(default_factory=list)   # word, x, width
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
        # look
        self._sung = QColor("#ffffff")
        self._coming = QColor("#c8c8c8")
        self._past = QColor("#7a7a7a")
        self._pt = 22.0
        self._centered = False
        self._sweep_estimates = True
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
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)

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
            self.update()
            return
        self._roman = []
        self._layout_key = None
        self._pix.clear()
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
        self._pix.clear()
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
        self._pix.clear()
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

    def _pad(self) -> float:
        return float(_scale.px(22))

    def _relayout(self) -> None:
        width = float(self.width())
        key = (len(self._sheet), round(width), round(self._pt, 2), self._centered,
               self.font().family(), len(self._roman))
        if key == self._layout_key:
            return
        self._layout_key = key
        self._pix.clear()
        fm = QFontMetricsF(self._font())
        rfm = QFontMetricsF(self._font(0.56, QFont.Medium))
        space = fm.horizontalAdvance(" ")
        row_h = fm.height() * 1.16
        gap = fm.height() * 0.46
        avail = max(60.0, width - 2 * self._pad())
        blocks: list[_Block] = []
        y = 0.0
        for i, line in enumerate(self._sheet):
            text = " ".join((line.text or "").split())
            bare = text.strip("♪♫ \t")
            if not text:
                block = _Block(i, "blank", line, [], y=y, h=row_h * 0.38)
            else:
                kind = "line" if bare else "note"
                words = ([w.text for w in line.words] if (line.words and kind == "line")
                         else (text.split() if kind == "line" else ["•", "•", "•"]))
                rows: list[list[tuple[int, float, float]]] = []
                row: list[tuple[int, float, float]] = []
                x = 0.0
                for wi, word in enumerate(words):
                    ww = fm.horizontalAdvance(word)
                    if row and x + ww > avail:
                        rows.append(row)
                        row, x = [], 0.0
                    row.append((wi, x, ww))
                    x += ww + space
                if row:
                    rows.append(row)
                if self._centered:
                    rows = [[(wi, x0 + (avail - (r[-1][1] + r[-1][2])) / 2.0, ww)
                             for wi, x0, ww in r] for r in rows]
                text_h = len(rows) * row_h
                roman = ""
                if kind == "line" and i < len(self._roman) and self._roman[i]:
                    roman = str(self._roman[i])
                h = text_h + (rfm.height() * 1.25 if roman else 0.0)
                block = _Block(i, kind, line, words, rows, y, h, text_h,
                               max((r[-1][1] + r[-1][2] for r in rows), default=0.0), roman)
            blocks.append(block)
            y += block.h + gap
        self._blocks = blocks
        self._row_h = row_h
        self._content_h = y

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._relayout()
        self._jump()

    def sizeHint(self) -> QSize:
        return QSize(_scale.px(420), _scale.px(320))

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

    def _y_of(self, block: _Block, now: float) -> float:
        shift = 0.0
        if self._gap is not None and block.index >= int(self._gap[0]):
            shift = self._dots_h() * _ease_in_out(self._gap_open(self.clock.now(now)))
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
        return self._lit >= 0 or self._gap is not None

    def _sync_timer(self) -> None:
        want = self.isVisible() and bool(self._blocks) and self._busy(time.monotonic())
        if want and not self._timer.isActive():
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        for i in [i for i, (_k, t) in self._trans.items() if now - t > max(SCALE_S, LIT_FADE_S)]:
            if i != self._lit:
                del self._trans[i]
        self.update()
        if not self._busy(now):
            self._timer.stop()

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._jump()
        self._sync_timer()

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        self._timer.stop()

    # ------------------------------------------------------------ pixmaps

    def _margin(self) -> int:
        return _scale.px(14)

    def _pixmap(self, block: _Block, kind: str, level: int = 0) -> QPixmap:
        """The block drawn as text in one colour ("sung" | "coming" |
        "past") at one focus level, or the sung colour's glow."""
        key = (block.index, kind, level)
        hit = self._pix.get(key)
        if hit is not None:
            self._pix.move_to_end(key)
            return hit
        dpr = max(1.0, float(self.devicePixelRatioF()))
        m = self._margin()
        w = int(max(60.0, self.width() - 2 * self._pad()) + 2 * m + 1)
        h = int(block.h + 2 * m + 1)
        img = QImage(max(1, round(w * dpr)), max(1, round(h * dpr)),
                     QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.transparent)
        colour = {"sung": self._sung, "glow": self._sung,
                  "coming": self._coming, "past": self._past}[kind]
        p = QPainter(img)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        font = self._font()
        fm = QFontMetricsF(font)
        p.setFont(font)
        p.setPen(colour)
        for r, row in enumerate(block.rows):
            base = m + r * self._row_h + fm.ascent() + (self._row_h - fm.height()) / 2.0
            for wi, x, _ww in row:
                p.drawText(QPointF(m + x, base), block.words[wi])
        if block.roman:
            rfont = self._font(0.56, QFont.Medium)
            rfm = QFontMetricsF(rfont)
            p.setFont(rfont)
            soft = QColor(colour)
            soft.setAlphaF(colour.alphaF() * 0.8)
            p.setPen(soft)
            avail = w - 2 * m
            text = rfm.elidedText(block.roman, Qt.ElideRight, avail)
            x = m + ((avail - rfm.horizontalAdvance(text)) / 2.0 if self._centered else 0.0)
            p.drawText(QPointF(x, m + block.text_h + rfm.ascent() + rfm.height() * 0.1), text)
        p.end()
        div = GLOW_DIV if kind == "glow" else BLUR_DIV[min(level, len(BLUR_DIV) - 1)]
        if div > 1:
            small = img.scaled(max(1, img.width() // div), max(1, img.height() // div),
                               Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            img = small.scaled(img.width(), img.height(),
                               Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            img.setDevicePixelRatio(dpr)
        pix = QPixmap.fromImage(img)
        pix.setDevicePixelRatio(dpr)
        self._pix[key] = pix
        while len(self._pix) > PIX_CACHE:
            self._pix.popitem(last=False)
        return pix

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
        t = self.clock.now(now)
        p = QPainter(self)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)
        height = float(self.height())
        pad, m = self._pad(), self._margin()
        ref = self._lit if self._lit >= 0 else self._anchor_block()
        in_break = self._lit < 0
        edge = float(_scale.px(56))
        still = motion_module.intensity() == motion_module.Intensity.OFF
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
            if not self._following or i == self._hover:
                # scrolled by hand, or pointed at: readable, in focus
                opacity, level = max(opacity, 0.85 if i == self._hover else 0.7), 0
            if block.kind == "note":
                opacity *= 0.7
            # lines sliding in or out at the top and bottom
            opacity *= max(0.0, min(1.0, (y + block.h) / edge, (height - y) / edge))
            if opacity <= 0.01:
                continue
            past = dist < 0 and i != self._lit
            s = 1.0 if still else REST_SCALE + (1.0 - REST_SCALE) * act
            ox = pad + (max(60.0, self.width() - 2 * pad) / 2.0 if self._centered else 0.0)
            oy = y + block.h / 2.0
            p.save()
            p.translate(ox, oy)
            p.scale(s, s)
            p.translate(-ox, -oy)
            origin = QPointF(pad - m, y - m)
            p.setOpacity(opacity)
            p.drawPixmap(origin, self._pixmap(block, "past" if past else "coming", level))
            if i == self._lit and block.kind == "line":
                self._paint_sung(p, block, origin, t, opacity)
            elif lit_left > 0.0 and block.kind == "line":
                p.setOpacity(opacity * lit_left)
                p.drawPixmap(origin, self._pixmap(block, "sung"))
            p.restore()
            if i == self._hover and block.kind == "line" and block.line is not None:
                self._paint_time(p, block, y)
        self._paint_dots(p, now, t)
        p.end()

    def _paint_sung(self, p: QPainter, block: _Block, origin: QPointF, t: float,
                    opacity: float) -> None:
        line = block.line
        sung = self._pixmap(block, "sung")
        if not self._sweeps(block):
            p.setOpacity(opacity)
            p.drawPixmap(origin, sung)
            return
        glow = self._pixmap(block, "glow")
        m = float(self._margin())
        stepped = motion_module.intensity() == motion_module.Intensity.OFF
        feather = 0.0 if stepped else self._row_h * FEATHER_EM
        spill = float(_scale.px(9))
        for r, row in enumerate(block.rows):
            top = m + r * self._row_h
            for wi, x, ww in row:
                word = line.words[wi]
                if t < word.start:
                    continue
                span = max(1e-3, word.end - word.start)
                frac = min(1.0, (t - word.start) / span)
                if stepped:
                    n = max(1, len(word.text))
                    frac = int(frac * n + 1e-6) / n
                # the wipe runs a feather past the word so its end fills too
                reach = (ww + feather) * frac
                solid = max(0.0, min(ww, reach - feather))
                glow_a = 1.0 if t < word.end else max(0.0, 1.0 - (t - word.end) / GLOW_S)
                if glow_a > 0.0 and not stepped:
                    gw = min(ww, reach) + 2 * spill
                    src = QRectF(m + x - spill, top - spill, gw, self._row_h + 2 * spill)
                    p.setOpacity(opacity * GLOW_ALPHA * glow_a)
                    p.drawPixmap(QPointF(origin.x() + src.x(), origin.y() + src.y()), glow, src)
                if solid > 0.0:
                    src = QRectF(m + x, top, solid, self._row_h)
                    p.setOpacity(opacity)
                    p.drawPixmap(QPointF(origin.x() + src.x(), origin.y() + src.y()), sung, src)
                if feather > 0.0 and frac < 1.0 + 1e-6 and reach > solid:
                    step = feather / FEATHER_STEPS
                    for k in range(FEATHER_STEPS):
                        x0 = solid + k * step
                        x1 = min(ww, x0 + step)
                        if x1 <= x0 or x0 >= min(ww, reach):
                            break
                        src = QRectF(m + x + x0, top, x1 - x0, self._row_h)
                        p.setOpacity(opacity * (1.0 - (k + 0.5) / FEATHER_STEPS))
                        p.drawPixmap(QPointF(origin.x() + src.x(), origin.y() + src.y()),
                                     sung, src)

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
        p.drawText(QPointF(x, y + self._row_h / 2.0 + fm.ascent() / 2.0 - fm.descent() / 2.0), text)

    def _paint_dots(self, p: QPainter, now: float, t: float) -> None:
        """A break: three dots where the next line will be, filling in
        turn across the break and breathing a little."""
        if self._gap is None:
            return
        nxt, a, b = int(self._gap[0]), float(self._gap[1]), float(self._gap[2])
        open_ = _ease_in_out(self._gap_open(t))
        if open_ <= 0.01 or not (0 <= nxt < len(self._blocks)):
            return
        block = self._blocks[nxt]
        y = self._y_of(block, now) - self._dots_h() * 0.62
        d = self._row_h * 0.26
        gap = d * 0.75
        total = 3 * d + 2 * gap
        pad = self._pad()
        left = pad + ((max(60.0, self.width() - 2 * pad) - total) / 2.0 if self._centered else 0.0)
        q = max(0.0, min(1.0, (t - a) / max(1e-3, b - a)))
        breath = 1.0 if motion_module.intensity() == motion_module.Intensity.OFF else \
            1.0 + 0.06 * (1.0 - abs(((t * 0.8) % 2.0) - 1.0) * 2.0)
        p.setPen(Qt.NoPen)
        for k in range(3):
            fill = max(0.0, min(1.0, q * 3.0 - k))
            colour = QColor(self._sung if fill > 0 else self._coming)
            p.setOpacity(open_ * (0.35 + 0.65 * fill))
            p.setBrush(colour)
            r = d / 2.0 * open_ * (breath if fill < 1.0 and fill > 0.0 else 1.0)
            cx = left + d / 2.0 + k * (d + gap)
            p.drawEllipse(QPointF(cx, y), r, r)

    # ------------------------------------------------------------ the mouse

    def _manual_scroll(self, dy: float) -> None:
        now = time.monotonic()
        if self._following:
            self._manual = self._scroll_now(now)
            self._following = False
        lo = -self.height() * ANCHOR
        hi = max(lo, getattr(self, "_content_h", 0.0) - self.height() * 0.5)
        self._manual = max(lo, min(hi, self._manual + dy))
        self.user_scrolled.emit()
        self.update()

    def wheelEvent(self, ev) -> None:
        pixels = ev.pixelDelta().y()
        if pixels:
            dy = -float(pixels)
        else:
            dy = -ev.angleDelta().y() / 120.0 * self._row_h * 1.6
        if dy:
            self._manual_scroll(dy)
        ev.accept()

    def mouseMoveEvent(self, ev) -> None:
        hit = self.line_at(ev.position())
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
            if (ev.position() - press).manhattanLength() < _scale.px(6):
                hit = self.line_at(ev.position())
                if hit is not None:
                    self.line_clicked.emit(hit)
                    return
        super().mouseReleaseEvent(ev)


def is_sweepable(line: WordLine | None) -> bool:
    """Whether a line carries real word timing (not spread by length)."""
    return line is not None and bool(line.words) and line.timing in SWEPT


__all__ = ["LyricStage", "is_sweepable", "lyric_words"]
