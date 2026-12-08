"""Eased mouse-wheel scrolling for a scroll area.

A wheel notch used to jump the page 60 px in one frame. With this on, the
notch moves a target and the page glides to it, a frame at a time, on the
screen's own refresh rate. Notches add up, so a fast spin travels far and
still lands softly.

The glide is a critically damped spring: the page picks up speed over the
first few frames, peaks, and settles on the target without passing it. A
notch that lands mid-glide adds to the target and keeps the speed already
there, so spinning the wheel is one continuous motion. (The first version
eased exponentially, which starts at full speed: every notch kicked the
page, and a spin read as a jump per notch.)

    smooth_scroll.install(scroll_area)
    smooth_scroll.glide_by(scroll_area, dx=page)    # arrows, keys

What it leaves alone:
  * touchpads: anything with a scroll phase (fingers down, moving, up),
    or arriving in steps much smaller than a notch. Those are already a
    stream of small steps, and easing them makes the page lag behind the
    fingers. Neither pixel deltas nor the device type say anything: on
    KDE wayland a plain mouse wheel carries pixel deltas and Qt reports
    it as a TouchPad device. Trusting either switched the glide off for
    every wheel there (the user's Razer: 120 a notch, no phase, "TouchPad").
  * ctrl+wheel (zoom) and wheels whose axis the area can't scroll, so a
    wheel over a sideways row inside the page still scrolls the page.
  * the mechanical motion profile (brutalist, reduced motion) and motion
    off: nothing moves there, so the wheel steps like it always did.

Dragging the scrollbar, the keyboard, or code setting the value takes
over at once: the glide stops where it is.
"""
from __future__ import annotations

import math
import os
import sys
import time

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtWidgets import QAbstractScrollArea, QApplication

from . import motion

# The spring's stiffness (rad/s). A notch peaks in speed 1/OMEGA s in
# (~45 ms) and is 90% there at ~175 ms, as quick as the old ease. Stiffer
# lets a spin pulse with every notch again; softer drags behind the wheel.
OMEGA = 22.0
# Closer than this to the target, and slower than _DONE_V px/s, and the
# glide is done.
_DONE_PX = 0.5
_DONE_V = 30.0
# The bars have to sit still this long before scrolling counts as over,
# and each step holds the "moving" state for a little less than that, so
# it has lapsed by the time the settling repaint runs.
_SETTLE_MS = 140
_HOLD_S = 0.12
# A wheel notch is 120. Steps under half of one come from a touchpad or a
# free-spinning wheel: fine-grained already, passed straight through.
_MIN_NOTCH = 60
# The least one line is worth, at ui scale 1. Qt's own 20 px (60 a notch)
# crawls down a page of covers; with three lines a notch this makes ~100.
_LINE_PX = 34
# A stalled frame (the song-change restyle) must not teleport the page.
_MAX_DT = 0.05
# TIDE_SCROLL_DEBUG=1 writes one line per wheel decision and per glide
# (frames, frame times) to stderr: how to see what a real wheel gets.
_DEBUG = bool(os.environ.get("TIDE_SCROLL_DEBUG"))


def _log(area, text: str) -> None:
    print(f"tide: scroll {type(area).__name__}: {text}", file=sys.stderr, flush=True)


def enabled() -> bool:
    """Eased wheels follow the motion dialect: springy pages glide,
    mechanical ones (and motion off) step."""
    try:
        return (motion.intensity() != motion.Intensity.OFF
                and motion.profile() != "mechanical")
    except Exception:
        return False


def _frame_ms(widget) -> int:
    """One frame of the screen the widget is on, in ms (4 on a 240 Hz
    screen, 16 on a 60 Hz one)."""
    hz = 60.0
    try:
        screen = widget.screen()
        if screen is not None and screen.refreshRate() > 1:
            hz = float(screen.refreshRate())
    except Exception:
        pass
    return max(2, int(round(1000.0 / min(hz, 360.0))))


# Until when some scroll area counts as on the move (a glide, a touchpad,
# a dragged bar). Tiles ask before they start a hover: the page sliding
# under a still pointer would otherwise pop every tile that passes it. A
# time, not a count, so a scroll area deleted mid-scroll can't leave it on.
_moving_until: list[float] = [0.0]


def gliding() -> bool:
    return _moving_until[0] > time.monotonic()


def _line_px() -> int:
    try:
        from . import scale as _scale
        return _scale.px(_LINE_PX)
    except Exception:
        return _LINE_PX


class _Axis:
    """One scrollbar's glide: where it is (as a float, the bar only holds
    whole pixels), how fast it is going, where it is going, and the last
    value we wrote."""

    def __init__(self, bar) -> None:
        self.bar = bar
        self.pos = float(bar.value())
        self.vel = 0.0
        self.target = self.pos
        self.wrote = bar.value()
        self.active = False

    def push(self, delta_px: float) -> bool:
        """Move the target by ``delta_px``. False when the bar is already
        at that end, so the wheel can go to whoever is behind us."""
        bar = self.bar
        if not self.active:
            self.pos = float(bar.value())
            self.vel = 0.0
            self.target = self.pos
            # from wherever it is now. Without this, once anything but the
            # wheel had moved the bar (a drag, a key, the page itself),
            # every later notch was taken for "someone else moved it" on
            # its first frame and did nothing: a dead wheel on that page
            # (4.0.0, found on windows)
            self.wrote = bar.value()
        want = min(float(bar.maximum()),
                   max(float(bar.minimum()), self.target + delta_px))
        if abs(want - self.pos) < _DONE_PX and not self.active:
            return False
        self.target = want
        self.active = True
        return True

    def step(self, dt: float) -> bool:
        """Advance one frame. True while there is further to go."""
        bar = self.bar
        if bar.value() != self.wrote:
            # someone else moved the bar (a drag, a key, code): theirs now
            self.active = False
            self.vel = 0.0
            return False
        self.target = min(float(bar.maximum()),
                          max(float(bar.minimum()), self.target))
        # the exact critically damped step, so an uneven frame (a slow
        # paint) can't make it wobble: x is the distance past the target
        x = self.pos - self.target
        v = self.vel
        w = OMEGA
        e = math.exp(-w * dt)
        nx = (x + (v + w * x) * dt) * e
        nv = (v - w * (v + w * x) * dt) * e
        if x != 0.0 and (nx == 0.0 or (nx > 0.0) != (x > 0.0)):
            # speed built up by a fast spin would carry it past the
            # target and back: stop on the target instead of bouncing
            nx, nv = 0.0, 0.0
        if abs(nx) < _DONE_PX and abs(nv) < _DONE_V:
            nx, nv = 0.0, 0.0
            self.active = False
        self.pos = self.target + nx
        self.vel = nv
        self.wrote = int(round(self.pos))
        bar.setValue(self.wrote)
        self.wrote = bar.value()
        return self.active


class SmoothScroll(QObject):
    """The wheel filter for one scroll area. Lives as the area's child."""

    def __init__(self, area: QAbstractScrollArea) -> None:
        super().__init__(area)
        self._area = area
        self._v = _Axis(area.verticalScrollBar())
        self._h = _Axis(area.horizontalScrollBar())
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        # any scrolling counts, not only the glide: a touchpad, a dragged
        # scrollbar and the keyboard move the page under the text too.
        # "scrolling" lasts until the bars have been still for a moment.
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(_SETTLE_MS)
        self._settle.timeout.connect(lambda: self._coast(False))
        self._v.bar.valueChanged.connect(self._moved)
        self._h.bar.valueChanged.connect(self._moved)
        # wheels over the content reach the viewport on their way up
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.Wheel and self._wheel(ev):
            ev.accept()
            return True
        return False

    def _skip(self, ev, why: str) -> bool:
        if _DEBUG and why != "nothing to scroll":
            try:
                kind = ev.pointingDevice().type().name
            except Exception:
                kind = "?"
            _log(self._area, f"passed on ({why}): angle {ev.angleDelta().toTuple()} "
                             f"pixel {ev.pixelDelta().toTuple()} phase {ev.phase().name} "
                             f"device {kind}")
        return False

    def _wheel(self, ev) -> bool:
        if not enabled():
            return self._skip(ev, f"motion {motion.intensity().value} / {motion.profile()}")
        if ev.modifiers() & Qt.ControlModifier:
            return self._skip(ev, "ctrl")
        # a touchpad: a begin-update-end phase (fingers), or steps much
        # finer than a notch (below). Not the device type: KDE wayland
        # reports a mouse wheel as a TouchPad.
        if ev.phase() != Qt.NoScrollPhase:
            return self._skip(ev, "scroll phase, a touchpad")
        angle = ev.angleDelta()
        horizontal = abs(angle.x()) > abs(angle.y())
        axis = self._h if horizontal else self._v
        delta = angle.x() if horizontal else angle.y()
        if abs(delta) < _MIN_NOTCH:
            return self._skip(ev, "step under half a notch")
        notches = delta / 120.0
        bar = axis.bar
        if bar.maximum() <= bar.minimum():
            return self._skip(ev, "nothing to scroll")
        # the distance qt itself would have gone: the system's lines per
        # notch times the bar's line step, or a page with shift held
        if ev.modifiers() & Qt.ShiftModifier:
            step = float(bar.pageStep())
        else:
            step = float(QApplication.wheelScrollLines()
                         * max(bar.singleStep(), _line_px()))
        if not axis.push(-notches * step):
            return self._skip(ev, "at the end")
        if _DEBUG:
            _log(self._area, f"notch {notches:+.2f} -> {-notches * step:+.0f} px")
        self._run()
        return True

    def _run(self) -> None:
        if not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start(_frame_ms(self._area))
            if _DEBUG:
                self._stats = [self._last, 0, 0.0, float(self._v.bar.value()),
                               float(self._h.bar.value())]

    def glide(self, dx: float = 0.0, dy: float = 0.0) -> None:
        """Move by (dx, dy) px the way a wheel would: a glide where motion
        is on, one step where it isn't. Moves queue up like notches."""
        for axis, delta in ((self._h, dx), (self._v, dy)):
            if not delta:
                continue
            if not enabled():
                axis.active = False
                axis.vel = 0.0
                axis.bar.setValue(axis.bar.value() + int(round(delta)))
            elif axis.push(delta):
                self._run()

    def glide_to(self, x: float | None = None, y: float | None = None) -> None:
        """Glide to an absolute bar value (None leaves that axis)."""
        for axis, want in ((self._h, x), (self._v, y)):
            if want is None:
                continue
            here = axis.target if axis.active else float(axis.bar.value())
            self.glide(*((want - here, 0.0) if axis is self._h else (0.0, want - here)))

    def target(self, horizontal: bool = False) -> float:
        """Where the bar is heading (its value when nothing glides)."""
        axis = self._h if horizontal else self._v
        return axis.target if axis.active else float(axis.bar.value())

    def _moved(self, _value: int = 0) -> None:
        self._coast(True)
        self._settle.start()        # restarts: 140 ms after the last step

    def _coast(self, on: bool) -> None:
        """Tell the text-ink pass and the tiles the page is moving. The
        ink pass holds each run's ink instead of re-reading the backdrop
        under every title on every frame (a third of a scroll frame); one
        repaint when the bars go still puts everything on the ink for
        where it landed."""
        hold = _HOLD_S if on else 0.0
        _moving_until[0] = (max(_moving_until[0], time.monotonic() + hold)
                            if on else 0.0)
        try:
            from . import legibility
            legibility.coast(hold)
        except Exception:
            pass
        if not on:
            self._area.viewport().update()
            self._rehover()

    def _rehover(self) -> None:
        """The glide is over: the tile the pointer came to rest on gets
        the hover it was refused on the way."""
        try:
            from PySide6.QtGui import QCursor
            viewport = self._area.viewport()
            w = viewport.childAt(viewport.mapFromGlobal(QCursor.pos()))
            while w is not None and w is not viewport:
                start = getattr(w, "_set_hover", None)
                if callable(start):
                    if w.underMouse():
                        start(True)
                    return
                w = w.parentWidget()
        except Exception:
            pass

    def _tick(self) -> None:
        now = time.perf_counter()
        dt = min(_MAX_DT, max(0.0, now - self._last))
        self._last = now
        busy = False
        for axis in (self._v, self._h):
            if axis.active and axis.step(dt):
                busy = True
        stats = getattr(self, "_stats", None) if _DEBUG else None
        if stats is not None:
            stats[1] += 1
            stats[2] = max(stats[2], now - (stats[0] if stats[1] == 1 else self._prev_tick))
            self._prev_tick = now
        if not busy:
            self._timer.stop()
            if stats is not None:
                took = now - stats[0]
                moved = (self._v.bar.value() - stats[3]) + (self._h.bar.value() - stats[4])
                _log(self._area, f"glide {moved:+.0f} px in {stats[1]} frames over "
                                 f"{took * 1000:.0f} ms (avg {took * 1000 / max(1, stats[1]):.1f} ms, "
                                 f"worst {stats[2] * 1000:.1f} ms; timer {_frame_ms(self._area)} ms)")
                self._stats = None

    def stop(self) -> None:
        self._timer.stop()
        self._settle.stop()
        self._v.active = self._h.active = False
        self._v.vel = self._h.vel = 0.0
        self._coast(False)


def install(area: QAbstractScrollArea) -> SmoothScroll:
    """Give ``area`` eased wheel scrolling. Safe to call twice."""
    have = area.findChild(SmoothScroll, options=Qt.FindDirectChildrenOnly)
    return have if have is not None else SmoothScroll(area)


class _LeaveWheel(QObject):
    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.Wheel:
            ev.ignore()             # on to whatever is behind it: the page
            return True
        return False


def leave_wheel(w):
    """A dropdown or number box on a scrolling page: the wheel is the
    page's. Qt gives it to whichever one slides under the pointer, so the
    page stopped there, and each notch changed that setting instead. The
    open list still scrolls (it is a window of its own). Returns ``w``."""
    w.installEventFilter(_LeaveWheel(w))
    return w


class _StayPut(QObject):
    """A page stays where it is when the button you pressed goes away.

    Press play on the home page's card, or install in the store, and that
    button is replaced. It had the keyboard focus, so Qt hands the focus to
    the next thing that can take it, wherever on the page that is, and a
    scroll area scrolls to whatever gets the focus that way: the page ended
    up at its bottom (4.0.0). Tab still scrolls to where it lands: there
    the old widget is still on screen."""

    def __init__(self, app) -> None:
        super().__init__(app)
        app.focusChanged.connect(self._changed)

    def _changed(self, old, new) -> None:
        try:
            if old is None or new is None or old.isVisible():
                return
            bars = []
            w = new.parentWidget()
            while w is not None:
                if isinstance(w, QAbstractScrollArea):
                    bars += [(b, b.value()) for b in (w.verticalScrollBar(), w.horizontalScrollBar())]
                w = w.parentWidget()
        except RuntimeError:
            return                  # one of them is already gone
        if bars:
            # the scroll comes right after this signal, in the same call
            QTimer.singleShot(0, lambda: self._back(bars))

    @staticmethod
    def _back(bars) -> None:
        for bar, value in bars:
            try:
                if bar.value() != value:
                    bar.setValue(value)
            except RuntimeError:
                pass


def stay_put(app) -> None:
    """Install ``_StayPut`` once for the whole app."""
    if app.findChild(_StayPut, options=Qt.FindDirectChildrenOnly) is None:
        _StayPut(app)


def glide_by(area: QAbstractScrollArea, dx: float = 0.0, dy: float = 0.0) -> None:
    """Move ``area`` by (dx, dy) px with the wheel's glide (installs it)."""
    install(area).glide(dx, dy)
