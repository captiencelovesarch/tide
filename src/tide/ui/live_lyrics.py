"""tide's live lyrics, lent to a plugin (ctx.lyrics.view).

The lyrics tab's painted list (lyric_stage.py) with its feeding built in:
the sheet and its word timing come from the plugin host's lyric tracker,
the playhead from the plugin's own copy of tide's signals, colours from
the theme. In a window it works like any widget.

Driven, it's for a plugin that paints it into pictures of its own: the
steamvr menu, where there is no screen and no window system. Then

  * it has no timer. Render it (QWidget.render) for each picture, call
    :meth:`advance` before each, and go on while that says there's more to
    come, :meth:`pace` ms apart;
  * ``changed`` says when it's worth another picture although nothing was
    moving: a new sheet, the song going on after a pause;
  * it asks for word timing while it's awake (:meth:`wake`), which costs a
    lookup a song, so let it sleep while nobody sees it;
  * the pointer is yours: :meth:`line_at`, :meth:`point`, :meth:`line_rect`,
    :meth:`play`, and for scrolling :meth:`scroll_range`, :meth:`scrolled`,
    :meth:`scroll_to` and ``set_following(True)`` to go back to the song;
  * sizes are pixels of your picture, whatever tide's own scale is: say
    them with :meth:`dress`.
"""
from __future__ import annotations

import time
from bisect import bisect_right

import shiboken6
from PySide6.QtCore import QPointF, QRectF, Signal
from PySide6.QtGui import QColor, QFont

from .. import lyric_breaks, lyric_timing
from .lyric_stage import FRAME_MS, LyricStage

FINE_MS = 10                # driven: how far apart pictures are while something glides
DESIGN_PX = 30.0            # driven: the type size the list's own margins were drawn for


class LiveLyrics(LyricStage):
    changed = Signal()

    def __init__(self, ctx, parent=None, *, driven: bool = False) -> None:
        self._driven = bool(driven)
        self._type: QFont | None = None
        self._awake = False
        super().__init__(parent)
        self._ctx = ctx
        self._host = ctx._host
        self._starts: list[float] = []
        self._ends: list = []
        self._blank: list[bool] = []
        self._next: list = []
        ctx._relay.lyrics_changed.connect(self._take)
        ctx._relay.lyric_words_changed.connect(self._take)
        ctx._relay.position_changed.connect(self._heard)
        ctx._relay.theme_changed.connect(self._tone)
        who = id(self)
        host = self._host
        self.destroyed.connect(lambda: host._want_words(who, False))
        ctx.on_stop(self._gone)
        self.line_clicked.connect(self.play)
        self._tone()
        self._take()

    def _gone(self) -> None:
        if shiboken6.isValid(self):
            self.wake(False)

    # ---- how it looks ----

    def _tone(self) -> None:
        if not self._driven:
            from .lyrics import STAGE_TYPE, line_tones, type_pt
            sung, coming, past = line_tones(self._ctx.theme)
            self.set_look(sung=sung, coming=coming, past=past, pt=type_pt("active") * STAGE_TYPE)

    def dress(self, *, font: QFont, sung, coming, past, pad: int = 18, edge: int = 60,
              centered: bool = False) -> None:
        """Your own type and inks. ``font`` has a pixel size; ``pad`` is the
        room at the sides, ``edge`` how far in the lines fade at the top
        and bottom, in pixels."""
        if self._type is None or font != self._type:
            self._type = QFont(font)
            self._layout_key = None
        self._pad_px, self._edge_px = pad, edge
        self.set_look(sung=QColor(sung), coming=QColor(coming), past=QColor(past),
                      pt=float(font.pixelSize()), centered=centered)
        if self._layout_key is None:
            self._relayout()
            self._jump()
            self.update()

    def _font(self, scale: float = 1.0, weight=QFont.Bold) -> QFont:
        if self._type is None:
            return super()._font(scale, weight)
        f = QFont(self._type)
        f.setPixelSize(max(1, round(self._type.pixelSize() * scale)))
        f.setWeight(weight)
        return f

    def _px(self, n: float) -> int:
        if self._type is None:
            return LyricStage._px(n)
        return max(1, round(n * self._type.pixelSize() / DESIGN_PX))

    def _pad(self) -> float:
        return super()._pad() if self._type is None else float(self._pad_px)

    def _ratio(self) -> float:
        return 1.0 if self._driven else super()._ratio()

    # ---- the song ----

    def _take(self, _sheet=None) -> None:
        """A new sheet, better timing for the one that's up, or none."""
        told = self._host._word_sheet()
        sheet, ends = told if told else ([], [])
        self._starts = list(self._host._lyric_sheet[0]) if sheet else []
        self._ends = list(ends)
        self._blank = [lyric_breaks.is_blank(line.text) for line in sheet]
        self._next = lyric_breaks.next_sung(self._blank)
        from .lyrics import list_sweep
        self.set_sweep_estimates(list_sweep())
        self.set_sheet(sheet)
        self._resync()

    def _live(self) -> bool:
        return self._awake if self._driven else self.isVisible()

    def _heard(self, secs: float) -> None:
        if self._starts and self._live():
            self._at(float(secs))

    def _at(self, secs: float) -> None:
        pos = secs + lyric_timing.offset_s()
        idx = bisect_right(self._starts, pos) - 1
        lit, gap = lyric_breaks.visual(idx, pos, self._starts, self._ends, self._blank, self._next)
        if gap is not None and self._gap is not None and gap[0] == self._gap[0]:
            gap = self._gap         # the same break: its dots keep their start
        self.set_state(idx, lit, gap)
        self.set_position(pos)

    def _resync(self) -> None:
        """It hasn't heard the playhead lately."""
        if not self._starts or not self._live():
            return
        self.clock.wall = None
        self._drawn = None
        self._at(float(self._host.position))
        if self._host.play_state() != "playing":
            self.clock.rate = 0.0
        self._trans.clear()
        self._jump()
        self.update()

    def lines(self) -> int:
        return len(self._blocks)

    def line_start(self, i: int) -> float:
        return self._starts[i]

    def play(self, i: int) -> None:
        """Play from line ``i``."""
        if 0 <= i < len(self._starts):
            # a hair past its start, so it's that line and not the one before
            self._ctx.playback.seek(max(0.0, self._starts[i] - lyric_timing.offset_s() + 0.02))
            self.set_following(True)

    # ---- on show or not ----

    def wake(self, on: bool) -> None:
        """Driven: whether anybody sees it."""
        on = bool(on)
        if on == self._awake:
            return
        self._awake = on
        self._host._want_words(id(self), on)
        if on:
            self._resync()

    def showEvent(self, ev) -> None:
        super().showEvent(ev)
        if not self._driven:
            self.wake(True)

    def hideEvent(self, ev) -> None:
        super().hideEvent(ev)
        if not self._driven:
            self.wake(False)

    # ---- driven ----

    def update(self, *args) -> None:
        if self._driven:
            self.changed.emit()
        else:
            super().update(*args)

    def _sync_timer(self) -> None:
        if not self._driven:
            super()._sync_timer()
        elif self._awake and self._blocks and self._busy(time.monotonic()):
            self.changed.emit()

    def advance(self) -> bool:
        """Call it before each picture. True while there's more to come."""
        now = time.monotonic()
        if not self._blocks or not self._awake or not self._busy(now):
            return False
        self._settle(now)
        self._warm(now)
        return True

    def pace(self) -> int:
        """How many ms to the next picture."""
        return FINE_MS if self._fine(time.monotonic()) else FRAME_MS

    # ---- the pointer and scrolling ----

    def line_rect(self, i: int) -> QRectF:
        """Where line ``i`` is right now, half the room to its neighbours
        included."""
        block, now = self._blocks[i], time.monotonic()
        y = self._y_of(block, now)
        room = (self._blocks[i + 1].y - block.y - block.h if i + 1 < len(self._blocks)
                else self._row_h * 0.4)
        return QRectF(0.0, y - room / 2.0, self.width(), block.h + room)

    def point(self, pos: QPointF | None) -> int:
        """What's pointed at is bright and in focus. The line, or -1."""
        self._point(QPointF(-1.0, -1e6) if pos is None else pos)
        return self._hover

    def pointed(self) -> int:
        return self._hover

    def scroll_range(self) -> tuple[float, float]:
        return self._scroll_span()

    def scrolled(self) -> float:
        return self._scroll_now(time.monotonic())

    def scroll_to(self, value: float) -> None:
        """By hand: it stays there until ``set_following(True)``."""
        self._manual_scroll(float(value) - self.scrolled())
