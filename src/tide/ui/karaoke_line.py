"""The karaoke's sung line: words light up as they're sung, the light
sweeping across each word through its own [start, end].

Painted by hand (a QLabel can only colour whole spans): words are laid
out in centred rows that wrap to the width, drawn in the body colour, and
the sung part is drawn over in the accent. Both personalities sweep:

  * **modern** — a soft edge: the word is drawn with a gradient pen whose
    accent → body crossover sits at the sweep point, feathered over
    ~0.4 em, so the light flows through the word.
  * **brutalist** — a hard edge that advances a whole letter at a time
    (the sweep is quantised to character cells, like the waveform's 2 px
    cells), no blending.

Motion OFF turns the modern edge into the brutalist letter steps; "word"
style lights each word whole at its start instead of sweeping.

Timing: the lyrics view only hears the playhead four times a second, so
the line keeps its own clock — the last position plus wall time at the
rate the position has been moving — and repaints at frame rate while a
word is being sung. A playhead that stops moving (pause) stops the clock.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import QSizePolicy, QWidget

from .. import lyric_words, theming
from ..lyric_words import WordLine
from . import legibility, motion as motion_module

STYLES: tuple[tuple[str, str], ...] = (
    ("sweep", "sweep\nthe light runs through each word as it's sung"),
    ("word", "word\neach word lights up whole"),
)
DEFAULT_STYLE = "sweep"
FRAME_MS = 16
FEATHER_EM = 0.4
# how long past the last playhead report the clock keeps running on its
# own; position reports arrive every ~0.25 s while playing
MAX_COAST_S = 0.75
# Background vocals, the words a sheet has in round brackets
# (lyric_words.back_vocals): their own smaller, quieter rows under the
# line they belong to, without the brackets. The line itself reads whole.
# The lyrics tab's painted list (lyric_stage) draws them by the same
# numbers.
BACK_SCALE = 0.62           # of the line's type size
BACK_REST = 0.72            # how solid they are next to the line's words
BACK_SUNG = 0.9             # and once sung
BACK_RUN_GAP = 2.4          # spaces between two bracketed runs on one row

_style = DEFAULT_STYLE


def set_style(name: str) -> None:
    global _style
    name = str(name or "").strip().lower()
    _style = name if name in dict(STYLES) else DEFAULT_STYLE


def style() -> str:
    return _style


def style_choices() -> tuple[tuple[str, str], ...]:
    return STYLES


class PlayClock:
    """Media time between sparse position reports."""

    def __init__(self) -> None:
        self.pos = 0.0
        self.wall: float | None = None
        self.rate = 0.0

    def report(self, pos: float, wall: float | None = None) -> None:
        wall = time.monotonic() if wall is None else wall
        if self.wall is None:
            self.rate = 1.0
            self.pos, self.wall = float(pos), wall
            return
        dt, dp = wall - self.wall, pos - self.pos
        if 0.0 <= dt <= 0.05 and abs(dp) < 0.5:
            # reports at frame rate (the visualizer tile): too close to
            # measure a rate from; keep the one we have
            if self.rate <= 0.05 and dp > 0:
                self.rate = 1.0
        elif 0.05 < dt < 2.0 and 0.0 <= dp < 4.0 * dt:
            inst = dp / dt
            if inst < 0.05:
                self.rate = 0.0                       # paused in place
            elif self.rate <= 0.05:
                self.rate = inst
            else:
                self.rate = 0.6 * self.rate + 0.4 * inst
        else:
            # a seek or a long gap: assume playing until the next report
            self.rate = 1.0
        self.pos, self.wall = float(pos), wall

    def now(self, wall: float | None = None) -> float:
        wall = time.monotonic() if wall is None else wall
        if self.wall is None:
            return self.pos
        coast = min(max(0.0, wall - self.wall), MAX_COAST_S)
        return self.pos + coast * self.rate

    def running(self, wall: float | None = None) -> bool:
        """Moving, and heard from recently (mpv stops reporting while
        paused, so silence means stopped)."""
        wall = time.monotonic() if wall is None else wall
        return (self.wall is not None and self.rate > 0.05
                and wall - self.wall < MAX_COAST_S)


class SweepLine(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._line: WordLine | None = None
        self.clock = PlayClock()
        self._fg = QColor("#e6e6e6")
        self._accent = QColor("#d4b95e")
        self._modern = False
        self._pt = 24.0
        self._layout_key: tuple | None = None
        self._rows: list[list[tuple[int, float, float]]] = []   # (word idx, x, width)
        self._row_h = 0.0
        # rows from _small on are background vocals; _tops is each row's
        # top from the first one's, _text_h what they take together
        self._small = 0
        self._tops: list[float] = []
        self._back_h = 0.0
        self._text_h = 0.0
        self._back_rows = True
        self._given: list[int] | None = None    # the sheet's word on which words are background
        self._shown: list[str] = []             # the words as drawn
        self._runs: list[int] = []              # 0 = the line's own, else its bracketed run
        self._timer = QTimer(self)
        self._timer.setInterval(FRAME_MS)
        self._timer.timeout.connect(self._tick)
        self._last_state: tuple | None = None
        self._left = False
        # centred but snug: the lyrics list's centre layout (no karaoke air)
        self._snug = False
        # the face: karaoke's bold with a little air between letters, or
        # the plain weight of the text around it (the mini's ticker)
        self._plain = False
        self._opacity = 1.0
        self._apply_font()

    # ---------- configuration ----------

    def set_look(self, *, fg: QColor, accent: QColor, modern: bool, pt: int) -> None:
        self._fg, self._accent, self._modern = QColor(fg), QColor(accent), bool(modern)
        if pt != self._pt:
            self._pt = float(pt)
            self._apply_font()
        self._last_state = None
        self.update()

    def set_pt(self, pt: float) -> None:
        """Just the size, fractional allowed: the lyrics list grows its
        sung line into place a frame at a time."""
        pt = float(pt)
        if pt != self._pt:
            self._pt = pt
            self._apply_font()
            self.update()

    def set_left_aligned(self, left: bool) -> None:
        """Left-aligned and snug (the lyrics list's active line) instead of
        centred with breathing room (karaoke's big line)."""
        self._left = bool(left)
        self._layout_key = None
        self.updateGeometry()
        self.update()

    def set_snug(self, snug: bool) -> None:
        """Centred rows without karaoke's breathing room above and below
        (the lyrics list in its centre layout)."""
        self._snug = bool(snug)
        self._layout_key = None
        self.updateGeometry()
        self.update()

    def set_plain(self, plain: bool) -> None:
        """Regular weight, no extra letter spacing: a line that sits in
        running text and must look like it until it is sung."""
        if bool(plain) != self._plain:
            self._plain = bool(plain)
            self._apply_font()
            self.update()

    def set_back_rows(self, on: bool) -> None:
        """Whether background vocals (words in round brackets) get their
        own small rows under the line. Off, they stay where they are
        written, brackets and all: a one-line ticker has no room below."""
        if bool(on) != self._back_rows:
            self._back_rows = bool(on)
            self._read_words()
            self._layout_key = None
            self.updateGeometry()
            self.update()

    def set_opacity(self, value: float) -> None:
        """Fade the whole line (a new line easing in)."""
        value = max(0.0, min(1.0, float(value)))
        if value != self._opacity:
            self._opacity = value
            self.update()

    def _face(self, f: QFont) -> QFont:
        f.setPointSizeF(max(1.0, float(self._pt)))
        if self._plain:
            f.setWeight(QFont.Normal)
            f.setLetterSpacing(QFont.PercentageSpacing, 100)
        else:
            f.setWeight(QFont.Bold)
            f.setLetterSpacing(QFont.PercentageSpacing, 102)
        return f

    def _apply_font(self) -> None:
        self.setFont(self._face(QFont(self.font())))
        self._layout_key = None
        self.updateGeometry()

    def _back_f(self) -> QFont:
        """The smaller face background vocals are in."""
        f = self._f()
        f.setPointSizeF(max(1.0, float(self._pt) * BACK_SCALE))
        if not self._plain:
            f.setWeight(QFont.DemiBold)
        return f

    def _f(self) -> QFont:
        """The font the line is measured and painted in: the widget's own
        family (the theme's, through the app stylesheet) at this line's
        size and weight. Not font() as it stands: under a stylesheet with
        a font-size rule that comes back at the sheet's size after the
        next polish, whatever setFont said, and the sung line drew at
        body size (brutalist)."""
        return self._face(QFont(self.font()))

    def set_line(self, line: WordLine | None, runs: list[int] | None = None) -> None:
        """The line to sing. ``runs`` is the sheet's word on which of its
        words are background vocals (lyric_words.sheet_back_vocals: it
        knows about a bracket the line before left open); without it the
        line's own brackets decide."""
        runs = list(runs) if runs is not None else None
        if line == self._line and runs == self._given:
            return
        self._line = line
        self._given = runs
        self._read_words()
        self._layout_key = None
        self._last_state = None
        self.updateGeometry()
        self.update()
        self._sync_timer()

    def line(self) -> WordLine | None:
        return self._line

    def report_position(self, secs: float) -> None:
        self.clock.report(float(secs))
        self._sync_timer()
        self._tick()

    # ---------- layout ----------

    def _read_words(self) -> None:
        """The line's words as they are drawn, and which are background
        vocals: those lose their brackets."""
        if self._line is None:
            self._shown, self._runs = [], []
            return
        if self._line.words:
            words = [w.text for w in self._line.words]
        else:
            words = lyric_words.split_words(self._line.text)
        if not self._back_rows:
            runs = [0] * len(words)
        elif self._given is not None and len(self._given) == len(words):
            runs = self._given
        else:
            runs = lyric_words.back_vocals(words)[0]
        self._runs = list(runs)
        self._shown = [lyric_words.bare_back(w) if run else w for w, run in zip(words, runs)]

    def _words(self) -> list[str]:
        return self._shown

    def _relayout(self, width: float) -> None:
        key = (id(self._line), self._line.text if self._line else "", round(width),
               self._f().key(), tuple(self._runs))
        if key == self._layout_key:
            return
        self._layout_key = key
        fm, bfm = QFontMetricsF(self._f()), QFontMetricsF(self._back_f())
        self._row_h = fm.height() * 1.12
        self._back_h = bfm.height() * 1.15
        m = self.contentsMargins()
        avail = max(40.0, width - 8.0 - m.left() - m.right())

        def flow(items, metrics, run_gap=0.0):
            rows: list[list[tuple[int, float, float]]] = []
            row: list[tuple[int, float, float]] = []
            space = metrics.horizontalAdvance(" ")
            x, last = 0.0, None
            for i, word, run in items:
                ww = metrics.horizontalAdvance(word)
                if row and last is not None and run != last:
                    x += space * run_gap
                if row and x + ww > avail:
                    rows.append(row)
                    row, x = [], 0.0
                row.append((i, x, ww))
                x += ww + space
                last = run
            if row:
                rows.append(row)
            return rows

        words = list(zip(range(len(self._shown)), self._shown, self._runs))
        rows = flow([w for w in words if not w[2]], fm)
        small = len(rows)
        rows += flow([w for w in words if w[2] and w[1]], bfm, BACK_RUN_GAP)
        # centre each row (or start it at the left margin)
        placed = []
        for r in rows:
            total = r[-1][1] + r[-1][2]
            off = float(m.left()) if self._left else (width - total) / 2.0
            placed.append([(i, off + x0, ww) for i, x0, ww in r])
        self._rows, self._small = placed, small
        behind = len(rows) - small
        self._tops = ([r * self._row_h for r in range(small)]
                      + [small * self._row_h + r * self._back_h for r in range(behind)])
        self._text_h = small * self._row_h + behind * self._back_h
        if behind and not small and self._text_h < self._row_h:
            # a line that is all background vocals keeps a line's height,
            # its small rows in the middle of it
            shift = (self._row_h - self._text_h) / 2.0
            self._tops = [top + shift for top in self._tops]
            self._text_h = self._row_h

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        self._relayout(float(width))
        fm = QFontMetricsF(self._f())
        m = self.contentsMargins()
        air = 0.0 if (self._left or self._snug) else fm.height() * 0.5
        return int(max(self._row_h, self._text_h) + air + m.top() + m.bottom() + 0.999)

    def sizeHint(self) -> QSize:
        w = max(200, self.width())
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(80, self.heightForWidth(max(200, self.width())))

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self._layout_key = None
        self.updateGeometry()

    # ---------- timing ----------

    def _progress(self, t: float) -> tuple[int, float]:
        line = self._line
        if line is None or not line.words:
            return -1, 0.0
        idx, frac = lyric_words.word_progress(line, t)
        if t < line.words[0].start:
            return -1, 0.0
        return idx, frac

    def _stepped(self) -> bool:
        return (not self._modern) or motion_module.intensity() == motion_module.Intensity.OFF

    def _sync_timer(self) -> None:
        want = (self.isVisible() and self._line is not None and bool(self._line.words)
                and self.clock.running() and _style == "sweep")
        if want and not self._timer.isActive():
            self._timer.start()
        elif not want and self._timer.isActive():
            self._timer.stop()

    def _tick(self) -> None:
        idx, frac = self._progress(self.clock.now())
        if _style == "word" or idx < 0:
            state = (idx, 0 if frac <= 0.0 else 1)
        elif self._stepped():
            n = max(1, len(self._words()[idx]) if idx < len(self._words()) else 1)
            state = (idx, int(frac * n + 1e-6))
        else:
            state = (idx, round(frac * 240))
        if state != self._last_state:
            self._last_state = state
            self.update()
        if not self.clock.running():
            self._sync_timer()

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        self._sync_timer()

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        self._timer.stop()

    # ---------- painting ----------

    def paintEvent(self, _ev) -> None:
        words = self._words()
        if not words:
            return
        self._relayout(float(self.width()))
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        p.setOpacity(self._opacity)
        faces = (self._f(), self._back_f())
        metrics = (QFontMetricsF(faces[0]), QFontMetricsF(faces[1]))
        total_h = self._text_h
        m = self.contentsMargins()
        inner_h = self.height() - m.top() - m.bottom()
        top = m.top() + (0.0 if (self._left or self._snug) else (inner_h - total_h) / 2.0)
        inks = (legibility.ink(self, self._fg), legibility.ink(self, self._accent))
        # background vocals: the same two colours, quieter
        quiet = (QColor(inks[0]), QColor(inks[1]))
        quiet[0].setAlphaF(inks[0].alphaF() * BACK_REST)
        quiet[1].setAlphaF(inks[1].alphaF() * BACK_SUNG)
        idx, frac = self._progress(self.clock.now())
        stepped = self._stepped()
        whole = _style == "word"
        for r, row in enumerate(self._rows):
            behind = r >= self._small
            fm = metrics[behind]
            row_h = self._back_h if behind else self._row_h
            fg, accent = quiet if behind else inks
            feather = max(2.0, fm.height() * FEATHER_EM)
            p.setFont(faces[behind])
            base_y = top + self._tops[r] + fm.ascent() + (row_h - fm.height()) / 2.0
            for i, x, ww in row:
                text = words[i]
                at = QPointF(x, base_y)
                if i < idx or (i == idx and (frac >= 1.0 or (whole and frac > 0.0))):
                    p.setPen(accent)
                    p.drawText(at, text)
                    continue
                if i > idx or frac <= 0.0:
                    p.setPen(fg)
                    p.drawText(at, text)
                    continue
                # the word being sung
                if stepped:
                    lit = int(frac * len(text) + 1e-6)
                    edge = x + fm.horizontalAdvance(text[:lit])
                    p.setPen(fg)
                    p.drawText(at, text)
                    if lit > 0:
                        p.save()
                        p.setClipRect(QRectF(x - 2.0, 0.0, edge - x + 2.0, float(self.height())))
                        p.setPen(accent)
                        p.drawText(at, text)
                        p.restore()
                else:
                    edge = x + ww * frac
                    grad = QLinearGradient(edge - feather / 2.0, 0.0, edge + feather / 2.0, 0.0)
                    grad.setColorAt(0.0, accent)
                    grad.setColorAt(1.0, fg)
                    p.setPen(QPen(grad, 1.0))
                    p.drawText(at, text)
        p.end()
