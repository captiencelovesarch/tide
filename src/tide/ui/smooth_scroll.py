"""Eased mouse-wheel scrolling for a scroll area.

A wheel notch used to jump the page 60 px in one frame. With this on, the
notch moves a target and the page glides to it, a frame at a time, on the
screen's own refresh rate. Notches add up, so a fast spin travels far and
still lands softly.

    smooth_scroll.install(scroll_area)

What it leaves alone:
  * touchpads: anything with a scroll phase (fingers down, moving, up),
    from a touchpad device, or arriving in steps much smaller than a
    notch. Those are already a stream of small steps, and easing them
    makes the page lag behind the fingers. Pixel deltas say nothing: on
    wayland a plain mouse wheel carries them too, and checking for them
    switched the glide off for every wheel there.
  * ctrl+wheel (zoom) and wheels whose axis the area can't scroll, so a
    wheel over a sideways row inside the page still scrolls the page.
  * the mechanical motion profile (brutalist, reduced motion) and motion
    off: nothing moves there, so the wheel steps like it always did.

Dragging the scrollbar, the keyboard, or code setting the value takes
over at once: the glide stops where it is.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QInputDevice
from PySide6.QtWidgets import QAbstractScrollArea, QApplication

from . import motion

# How fast the page closes on its target: each TAU_S it covers ~63% of
# what is left. 0.075 lands a single notch in about a fifth of a second.
TAU_S = 0.075
# Closer than this to the target and the glide is done.
_DONE_PX = 0.5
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
    whole pixels), where it is going, and the last value we wrote."""

    def __init__(self, bar) -> None:
        self.bar = bar
        self.pos = float(bar.value())
        self.target = self.pos
        self.wrote = bar.value()
        self.active = False

    def push(self, delta_px: float) -> bool:
        """Move the target by ``delta_px``. False when the bar is already
        at that end, so the wheel can go to whoever is behind us."""
        bar = self.bar
        if not self.active:
            self.pos = float(bar.value())
            self.target = self.pos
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
            return False
        self.target = min(float(bar.maximum()),
                          max(float(bar.minimum()), self.target))
        left = self.target - self.pos
        if abs(left) < _DONE_PX:
            self.pos = self.target
            self.active = False
        else:
            self.pos += left * (1.0 - math.exp(-dt / TAU_S))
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

    def _wheel(self, ev) -> bool:
        if not enabled():
            return False
        if ev.modifiers() & Qt.ControlModifier:
            return False
        # a touchpad: a begin-update-end phase, or the device says so
        if ev.phase() != Qt.NoScrollPhase:
            return False
        try:
            if ev.pointingDevice().type() == QInputDevice.DeviceType.TouchPad:
                return False
        except Exception:
            pass
        angle = ev.angleDelta()
        horizontal = abs(angle.x()) > abs(angle.y())
        axis = self._h if horizontal else self._v
        delta = angle.x() if horizontal else angle.y()
        if abs(delta) < _MIN_NOTCH:
            return False
        notches = delta / 120.0
        bar = axis.bar
        if bar.maximum() <= bar.minimum():
            return False
        # the distance qt itself would have gone: the system's lines per
        # notch times the bar's line step, or a page with shift held
        if ev.modifiers() & Qt.ShiftModifier:
            step = float(bar.pageStep())
        else:
            step = float(QApplication.wheelScrollLines()
                         * max(bar.singleStep(), _line_px()))
        if not axis.push(-notches * step):
            return False
        if not self._timer.isActive():
            self._last = time.perf_counter()
            self._timer.start(_frame_ms(self._area))
        return True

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
        if not busy:
            self._timer.stop()

    def stop(self) -> None:
        self._timer.stop()
        self._settle.stop()
        self._v.active = self._h.active = False
        self._coast(False)


def install(area: QAbstractScrollArea) -> SmoothScroll:
    """Give ``area`` eased wheel scrolling. Safe to call twice."""
    have = area.findChild(SmoothScroll, options=Qt.FindDirectChildrenOnly)
    return have if have is not None else SmoothScroll(area)
