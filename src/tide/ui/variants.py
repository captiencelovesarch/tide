"""Widget variants — the things layouts choose between.

Each slot in the now-playing strip has a default ``v1`` choice (re-export
of the existing widget in ``widgets.py``) and one or more alternative
implementations alongside. A factory per slot returns a concrete widget
based on a slug, all exposing the same minimum surface so the window
doesn't care which it got.

Slot factories:
    make_progress(slug)          → progress widget
    make_volume(slug)            → volume widget
    make_album_art(slug, size)   → album art widget
    make_controls(slug)          → ControlsBundle (prev / play / next / like)
    make_now_label(slug)         → label widget

Adding a new variant: subclass an existing widget (or write fresh), make
sure it exposes the right surface, and register the slug in the matching
factory below.
"""
from __future__ import annotations

import math
from typing import Callable

from PySide6.QtCore import (
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
    QTransform,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QSlider,
    QWidget,
)

from .. import glyphs, theming
from . import legibility
from . import marquee
from . import scale
from .spring_slider import SpringSlider
from .widgets import (
    AlbumArt,
    BracketButton,
    MonoProgress,
    MonoVolume,
    NowPlayingLabel,
    Scrub,
)


def _qcolor(theme, key: str, default: str) -> QColor:
    if theme is None:
        return QColor(default)
    return QColor(theme.token(key, default))


# ============================================================================
# PROGRESS
# ============================================================================


class BarProgress(Scrub, QWidget):
    """Smooth filled rectangle — accent fill on dim track."""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._theme = theming.manager().current_effective()
        self.setFixedHeight(8)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.update()

    def setDuration(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self._enabled = self._duration > 0
        self.update()

    def setPosition(self, seconds: float) -> None:
        # Position ticks arrive many times a second; repaint only when the
        # fill's end pixel moves.
        if self._scrub_blocks(seconds):
            return
        before = self._painted()
        self._position = max(0.0, min(seconds, self._duration or seconds))
        if self._painted() != before:
            self.update()

    def _painted(self) -> int:
        if self._duration <= 0:
            return -1
        return int(self.shown_position() / self._duration * self.width())

    def reset(self) -> None:
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._scrub = None
        self._scrub_hold = None
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        accent = _qcolor(self._theme, "accent", "#d4b95e")
        dim = _qcolor(self._theme, "border_dim", "#2a2a2a")
        radius = self.height() / 2.0
        rect = self.rect()
        # track
        p.setPen(Qt.NoPen)
        p.setBrush(dim)
        p.drawRoundedRect(rect, radius, radius)
        if self._duration > 0:
            frac = self.shown_position() / self._duration
            fw = int(frac * self.width())
            if fw > 0:
                # The fill's head feathers into the track — no hard
                # accent/track edge at the playhead (2.3).
                p.setBrush(_feathered_brush(accent, dim, fw))
                p.drawRoundedRect(QRect(0, 0, fw, self.height()), radius, radius)


class ThinProgress(Scrub, QWidget):
    """1px line + circle handle at position. Cleanest minimal look."""

    seek_requested = Signal(float)

    HANDLE_R = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._theme = theming.manager().current_effective()
        self.setFixedHeight(self.HANDLE_R * 2 + 4)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.update()

    def setDuration(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self._enabled = self._duration > 0
        self.update()

    def setPosition(self, seconds: float) -> None:
        # Position ticks arrive many times a second; repaint only when the
        # handle's pixel moves.
        if self._scrub_blocks(seconds):
            return
        before = self._painted()
        self._position = max(0.0, min(seconds, self._duration or seconds))
        if self._painted() != before:
            self.update()

    def _painted(self) -> int:
        if self._duration <= 0:
            return -1
        return int(self.shown_position() / self._duration * self.width())

    def reset(self) -> None:
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._scrub = None
        self._scrub_hold = None
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        accent = _qcolor(self._theme, "accent", "#d4b95e")
        dim = _qcolor(self._theme, "dim", "#666")
        cy = self.height() // 2
        # line
        p.setPen(QPen(dim, 1.0))
        p.drawLine(0, cy, self.width(), cy)
        if self._duration <= 0:
            return
        frac = self.shown_position() / self._duration
        x = int(frac * self.width())
        # filled portion in accent, its head feathered into the line (2.3)
        p.setPen(QPen(_feathered_brush(accent, dim, x), 1.6))
        p.drawLine(0, cy, x, cy)
        # handle
        p.setPen(Qt.NoPen)
        p.setBrush(accent)
        p.drawEllipse(QPointF(x, cy), self.HANDLE_R, self.HANDLE_R)


class DottedProgress(Scrub, QWidget):
    """Text-rendered dotted bar: `·····●·····`. Brutalist alt to blocks."""

    seek_requested = Signal(float)

    CELLS = 32

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._theme = theming.manager().current_effective()
        self.setFixedHeight(22)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.update()

    def setDuration(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self._enabled = self._duration > 0
        self.update()

    def setPosition(self, seconds: float) -> None:
        # Position ticks arrive many times a second; repaint only when the
        # lit dot moves.
        if self._scrub_blocks(seconds):
            return
        before = self._painted()
        self._position = max(0.0, min(seconds, self._duration or seconds))
        if self._painted() != before:
            self.update()

    def _painted(self) -> int:
        if self._duration <= 0:
            return -1
        return int(self.shown_position() / self._duration * (self.CELLS - 1))

    def reset(self) -> None:
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._scrub = None
        self._scrub_hold = None
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        accent = legibility.ink(self, _qcolor(self._theme, "accent", "#d4b95e"))
        dim = legibility.ink(self, _qcolor(self._theme, "dim", "#666"))
        p.setFont(self.font())
        fm = QFontMetrics(self.font())
        cell_w = max(1, self.width() // self.CELLS)
        idx = -1
        if self._duration > 0:
            idx = int((self.shown_position() / self._duration) * (self.CELLS - 1))
        for i in range(self.CELLS):
            x = i * cell_w + cell_w // 2
            if i == idx:
                p.setPen(accent)
                ch = "●"
            else:
                p.setPen(dim)
                ch = "·"
            p.drawText(QRect(x - fm.horizontalAdvance(ch) // 2, 0,
                             fm.horizontalAdvance(ch), self.height()),
                       Qt.AlignVCenter | Qt.AlignLeft, ch)


def _feathered_brush(played: QColor, unplayed: QColor, head_x: float):
    """A horizontal gradient: ``played`` up to the fill's last stretch,
    then easing into ``unplayed`` at ``head_x``."""
    from .waveform_seek import FEATHER_PX
    band = float(scale.px(FEATHER_PX))
    start = max(0.0, head_x - band)
    grad = QLinearGradient(QPointF(start, 0), QPointF(max(start + 1.0, head_x), 0))
    grad.setColorAt(0.0, played)
    mid = QColor(played)
    mid.setRedF((played.redF() + unplayed.redF()) / 2)
    mid.setGreenF((played.greenF() + unplayed.greenF()) / 2)
    mid.setBlueF((played.blueF() + unplayed.blueF()) / 2)
    grad.setColorAt(0.7, mid)
    grad.setColorAt(1.0, unplayed)
    return QBrush(grad)


class _SeekSlider(SpringSlider):
    """The volume bar's slider as a seek bar: no detents to catch on, the
    wheel left to whatever is behind it, never the keyboard's focus (the
    arrow keys and space are the player's). ``released`` fires the moment
    the button comes up, before the handle has finished settling."""

    released = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.set_value_bubble(False)

    def wheelEvent(self, ev) -> None:
        ev.ignore()

    def mousePressEvent(self, ev) -> None:
        super().mousePressEvent(ev)
        self.clearFocus()       # the press took it; hand it straight back

    def mouseReleaseEvent(self, ev) -> None:
        was = self._drag
        super().mouseReleaseEvent(ev)
        if was and not self._drag:
            self.released.emit(self._value)

    def dragging(self) -> bool:
        return self._drag

    def groove(self) -> QRectF:
        return self._groove_rect()

    def top(self) -> float:
        """y of the top of the handle: the bar's visual top edge."""
        return self._groove_cy() - self._handle_r()


class SpringProgress(QWidget):
    """The thick seek bar: the volume bar's groove and round handle, the
    whole song across it. Press anywhere to jump there, or take the handle
    and drag; the song seeks where you let go. Same surface as the other
    progress variants."""

    seek_requested = Signal(float)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._hold: tuple | None = None     # see Scrub._scrub_blocks
        self._px = -1
        self._slider = _SeekSlider(self)
        self._slider.set_range(0.0, 1.0, 0.0)
        self._slider.setEnabled(False)
        self._slider.released.connect(self._on_released)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._slider)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._fit()
        theming.manager().theme_changed.connect(self._on_theme)

    def _fit(self) -> None:
        self.setFixedHeight(self._slider.sizeHint().height())

    def _on_theme(self, _theme) -> None:
        self._fit()

    def setDuration(self, seconds: float) -> None:
        self._duration = max(0.0, float(seconds))
        self._slider.setEnabled(self._duration > 0)
        self._slider.set_range(0.0, max(self._duration, 1e-6), 0.0)
        self._slider.set_value(min(self._position, self._duration))
        self._px = -1

    def setPosition(self, seconds: float) -> None:
        import time
        hold = self._hold
        if hold is not None:
            target, until = hold
            if abs(float(seconds) - target) > 2.0 and time.monotonic() <= until:
                return          # the player hasn't caught up with the seek
            self._hold = None
        self._position = max(0.0, min(float(seconds), self._duration or float(seconds)))
        if self._slider.dragging() or self._duration <= 0:
            return
        # ticks arrive many times a second; move only when the handle's
        # pixel does
        px = int(self._position / self._duration * max(1, self.width()))
        if px != self._px:
            self._px = px
            self._slider.set_value(self._position)

    def reset(self) -> None:
        self._position = 0.0
        self._duration = 0.0
        self._hold = None
        self._px = -1
        self._slider.setEnabled(False)
        self._slider.set_range(0.0, 1.0, 0.0)
        self._slider.set_value(0.0)

    def _on_released(self, value: float) -> None:
        import time
        if self._duration <= 0:
            return
        self._position = float(value)
        self._hold = (self._position, time.monotonic() + 0.8)
        self.seek_requested.emit(self._position)

    # ---- for the waveform that stands on the bar ----

    def seek_span(self) -> tuple[int, int]:
        g = self._slider.groove()
        return int(round(g.left())), int(round(g.width()))

    def seek_top(self) -> int:
        return int(self._slider.top())

    def scrubbing(self) -> bool:
        return self._slider.dragging()

    def event_surface(self) -> QWidget:
        """The child that takes the mouse (waveform_seek listens there)."""
        return self._slider


def make_progress(slug: str) -> QWidget:
    slug = (slug or "blocks").lower()
    if slug == "spring":
        return SpringProgress()
    if slug == "bar":
        return BarProgress()
    if slug == "thin":
        return ThinProgress()
    if slug == "dotted":
        return DottedProgress()
    return MonoProgress()   # "blocks" / default


# ============================================================================
# VOLUME
# ============================================================================


class SliderVolume(QWidget):
    """Standard Qt slider in disguise."""

    volume_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._slider = QSlider(Qt.Horizontal, self)
        self._slider.setRange(0, 100)
        self._slider.setFixedWidth(140)
        self._slider.setFixedHeight(20)
        self._slider.valueChanged.connect(self.volume_changed.emit)
        self.setFixedSize(150, 22)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._slider)

    def setVolume(self, value: int, *, emit: bool = True) -> None:
        v = max(0, min(100, int(value)))
        if not emit:
            self._slider.blockSignals(True)
        self._slider.setValue(v)
        if not emit:
            self._slider.blockSignals(False)

    def volume(self) -> int:
        return int(self._slider.value())

    def wheelEvent(self, ev) -> None:
        step = 5 if ev.angleDelta().y() > 0 else -5
        self.setVolume(self.volume() + step)
        ev.accept()


class KnobVolume(QWidget):
    """Round dial. Drag rotates, scroll adjusts."""

    volume_changed = Signal(int)

    SIZE = 48

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._volume = 80
        self._theme = theming.manager().current_effective()
        self.setFixedSize(self.SIZE + 4, self.SIZE + 4)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        theming.say(self, "scroll / drag to adjust volume", setter="setToolTip")
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.update()

    def setVolume(self, value: int, *, emit: bool = True) -> None:
        v = max(0, min(100, int(value)))
        if v == self._volume:
            return
        self._volume = v
        self.update()
        if emit:
            self.volume_changed.emit(v)

    def volume(self) -> int:
        return self._volume

    def wheelEvent(self, ev) -> None:
        step = 5 if ev.angleDelta().y() > 0 else -5
        self.setVolume(self._volume + step)
        ev.accept()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._update_from_event(ev)

    def mouseMoveEvent(self, ev) -> None:
        if ev.buttons() & Qt.LeftButton:
            self._update_from_event(ev)

    def _update_from_event(self, ev) -> None:
        cx, cy = self.width() / 2, self.height() / 2
        dx = ev.position().x() - cx
        dy = ev.position().y() - cy
        # Angle from -135° (left-bottom, volume=0) clockwise to +135° (right-bottom, volume=100).
        angle = math.degrees(math.atan2(dy, dx))   # -180..180
        # Map: angle -135 (=225 mod 360) → 0, angle 135 → 100.
        # We're projecting a 270° arc.
        if angle < -135:
            angle = -135
        if angle > 135:
            angle = 135
        frac = (angle + 135) / 270.0
        self.setVolume(round(frac * 100))

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        bg = _qcolor(theme, "bg_alt", "#141414")
        fg = _qcolor(theme, "fg", "#e6e6e6")
        dim = _qcolor(theme, "dim", "#666")
        accent = _qcolor(theme, "accent", "#d4b95e")

        cx, cy = self.width() / 2, self.height() / 2
        r_outer = self.SIZE / 2
        r_inner = r_outer * 0.65

        # Outer ring (dim track)
        p.setPen(QPen(dim, 2.0))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(cx - r_outer, cy - r_outer, r_outer * 2, r_outer * 2),
                  225 * 16, -270 * 16)
        # Filled arc (accent)
        frac = self._volume / 100.0
        p.setPen(QPen(accent, 2.4, Qt.SolidLine, Qt.RoundCap))
        p.drawArc(QRectF(cx - r_outer, cy - r_outer, r_outer * 2, r_outer * 2),
                  225 * 16, int(-270 * 16 * frac))
        # Inner disc
        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QPointF(cx, cy), r_inner, r_inner)
        # Pointer
        angle_deg = -135 + 270 * frac
        rad = math.radians(angle_deg)
        x2 = cx + math.cos(rad) * (r_inner * 0.85)
        y2 = cy + math.sin(rad) * (r_inner * 0.85)
        p.setPen(QPen(fg, 2.0, Qt.SolidLine, Qt.RoundCap))
        p.drawLine(QPointF(cx, cy), QPointF(x2, y2))


class WedgeVolume(QWidget):
    """Triangle that fills left-to-right with volume level."""

    volume_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._volume = 80
        self._theme = theming.manager().current_effective()
        self.setFixedSize(120, 22)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.update()

    def setVolume(self, value: int, *, emit: bool = True) -> None:
        v = max(0, min(100, int(value)))
        if v == self._volume:
            return
        self._volume = v
        self.update()
        if emit:
            self.volume_changed.emit(v)

    def volume(self) -> int:
        return self._volume

    def wheelEvent(self, ev) -> None:
        step = 5 if ev.angleDelta().y() > 0 else -5
        self.setVolume(self._volume + step)
        ev.accept()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._set_from_x(ev.position().x())

    def mouseMoveEvent(self, ev) -> None:
        if ev.buttons() & Qt.LeftButton:
            self._set_from_x(ev.position().x())

    def _set_from_x(self, x: float) -> None:
        frac = max(0.0, min(1.0, x / max(1, self.width())))
        self.setVolume(round(frac * 100))

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        dim = _qcolor(theme, "dim", "#444")
        accent = _qcolor(theme, "accent", "#d4b95e")
        # Triangle outline (rises left → right)
        outline = QPainterPath()
        outline.moveTo(0, self.height() - 2)
        outline.lineTo(self.width(), 2)
        outline.lineTo(self.width(), self.height() - 2)
        outline.closeSubpath()
        p.setPen(Qt.NoPen)
        p.setBrush(dim)
        p.drawPath(outline)
        # Filled portion
        frac = self._volume / 100.0
        fill_w = int(frac * self.width())
        if fill_w > 0:
            clip = QPainterPath()
            clip.addRect(QRectF(0, 0, fill_w, self.height()))
            p.setClipPath(clip)
            p.setBrush(accent)
            p.drawPath(outline)


class _VolumeSpringSlider(SpringSlider):
    """Volume-flavored SpringSlider: a wheel notch steps ±5 like every
    other volume face (a raw one-step would make a notch a 1% crawl)."""

    WHEEL_STEPS = 5

    def wheelEvent(self, ev) -> None:
        self._wheel_accum += ev.angleDelta().y()
        notches = int(self._wheel_accum / 120)
        if notches == 0:
            ev.ignore()
            return
        self._wheel_accum -= notches * 120
        # Accept only if it moved — a dead notch at 0/100 belongs to
        # whatever scrolls behind us.
        if self._nudge(notches * self.WHEEL_STEPS):
            ev.accept()
        else:
            ev.ignore()


class SpringVolume(QWidget):
    """SpringSlider volume, the modern face: detents at 0/50/100, springy
    settle (motion OFF snaps). Same surface as the other volume variants
    so window wiring doesn't care which it got."""

    volume_changed = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._volume = 80
        self._slider = _VolumeSpringSlider(self)
        self._slider.set_range(0, 100, 1)
        self._slider.set_detents([0, 50, 100])
        self._slider.set_formatter(lambda v: f"{int(round(v))}%")
        self._slider.set_value(self._volume)
        self._slider.value_changed.connect(self._on_slider_changed)
        self.setFixedSize(scale.px(160), scale.px(26))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._slider)

    def _on_slider_changed(self, value: float) -> None:
        v = int(round(float(value)))
        if v == self._volume:
            return
        self._volume = v
        self.volume_changed.emit(v)

    def setVolume(self, value: int, *, emit: bool = True) -> None:
        v = max(0, min(100, int(value)))
        if v == self._volume:
            return
        self._volume = v
        self._slider.set_value(v)   # programmatic — never re-emits
        if emit:
            self.volume_changed.emit(v)

    def volume(self) -> int:
        return self._volume


def make_volume(slug: str) -> QWidget:
    slug = (slug or "blocks").lower()
    if slug == "slider":
        return SliderVolume()
    if slug == "knob":
        return KnobVolume()
    if slug == "wedge":
        return WedgeVolume()
    if slug == "spring":
        return SpringVolume()
    return MonoVolume()


# ============================================================================
# ALBUM ART
# ============================================================================


class CircleAlbumArt(AlbumArt):
    """Round-masked album art."""

    def _compose(self, pix: QPixmap) -> QPixmap:
        scaled = pix.scaled(
            self._size, self._size,
            Qt.KeepAspectRatioByExpanding,
            Qt.SmoothTransformation,
        )
        # Apply circular mask via a transparent QPixmap canvas.
        out = QPixmap(self._size, self._size)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addEllipse(0, 0, self._size, self._size)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, scaled)
        painter.end()
        return out

    def _apply_theme(self, theme) -> None:
        # Override: no border on circle; ring is implicit.
        bg = theme.token("bg", "#0b0b0b") if theme else "#0b0b0b"
        self.setStyleSheet(f"QLabel {{ background: {bg}; color: {theme.token('fg', '#e6e6e6') if theme else '#e6e6e6'}; }}")
        if self._pixmap_raw is None:
            self._render_empty()
        else:
            self._render(self._pixmap_raw)


class PolaroidAlbumArt(AlbumArt):
    """White border + slight rotation. Looks like a polaroid stuck on the wall."""

    BORDER = 6
    ROT_DEG = -3.0

    def _compose(self, pix: QPixmap) -> QPixmap:
        inner = self._size - self.BORDER * 2
        if inner <= 0:
            return QPixmap()
        scaled = pix.scaled(
            inner, inner,
            Qt.KeepAspectRatioByExpanding,
            Qt.SmoothTransformation,
        )
        out = QPixmap(self._size, self._size)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing, True)
        # White border
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#f4f1e6"))
        painter.drawRoundedRect(0, 0, self._size, self._size, 3, 3)
        painter.drawPixmap(self.BORDER, self.BORDER, scaled)
        painter.end()
        # Rotate around center.
        t = QTransform()
        t.translate(self._size / 2, self._size / 2)
        t.rotate(self.ROT_DEG)
        t.translate(-self._size / 2, -self._size / 2)
        return out.transformed(t, Qt.SmoothTransformation)

    def _apply_theme(self, theme) -> None:
        # No frame — the polaroid speaks for itself.
        self.setStyleSheet("QLabel { background: transparent; }")
        if self._pixmap_raw is None:
            self._render_empty()
        else:
            self._render(self._pixmap_raw)


def make_album_art(slug: str, size: int = 96) -> AlbumArt:
    slug = (slug or "square").lower()
    if slug == "circle":
        return CircleAlbumArt(size)
    if slug == "polaroid":
        return PolaroidAlbumArt(size)
    # "ambient" backdrop handled at strip-layout level — falls back to square here.
    return AlbumArt(size)


# ============================================================================
# CONTROLS
# ============================================================================


class ControlsBundle(QWidget):
    """Container for shuffle / prev / play / next / repeat / like buttons.

    The window wires .clicked on each. Visual style depends on the variant
    used at construction time. The bundle exposes the six buttons as
    public attributes so existing wiring stays unchanged.
    """

    def __init__(self, *, variant: str = "bracket", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.variant = variant
        cls = {"large": LargeButton, "compact": CompactButton,
               "icons": IconButton}.get(variant, BracketButton)
        self.shuffle_btn = cls("shuffle", glyph=glyphs.glyph("shuffle"))
        self.prev_btn = cls("prev", glyph=glyphs.glyph("prev"))
        self.play_btn = cls("play", glyph=glyphs.glyph("play"))
        self.next_btn = cls("next", glyph=glyphs.glyph("next"))
        self.repeat_btn = cls("repeat", glyph=glyphs.glyph("repeat"))
        like = glyphs.glyph("like_off")
        self.like_btn = cls(like, glyph=like)
        buttons = (self.shuffle_btn, self.prev_btn, self.play_btn,
                   self.next_btn, self.repeat_btn, self.like_btn)
        # modern faces, one per variant so the strip builder's picker
        # shows four different rows and not one row at three sizes:
        #   icons   — 20px icons, play in a filled circle
        #   large   — 24px icons, play in a circle, roomier
        #   compact — 16px icons, no circle, tight
        #   bracket — the typed glyphs (▶ ⇋ ♡) as text pills
        # brutalist's inline face has no rule for any of this; inert there.
        if variant == "bracket":
            for b in buttons:
                b.setPreferText(True)
        if variant in ("icons", "large"):
            self.play_btn.setPrimary(True)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing({"large": 8, "icons": 4}.get(variant, 2))
        row.addWidget(self.shuffle_btn)
        row.addWidget(self.prev_btn)
        row.addWidget(self.play_btn)
        row.addWidget(self.next_btn)
        row.addWidget(self.repeat_btn)
        row.addWidget(self.like_btn)


class LargeButton(BracketButton):
    """Big soft glyphs for the walkman / focused layouts.

    Used to be bordered 16pt boxes with a full accent fill on hover — a
    wall of chunky form buttons that fought the "soft controls" brief (and
    six of them no longer fit walkman's 480px window). Now: transparent,
    borderless, glyph-forward, accent text on hover/active.

    modern: the base sheet's transport face with a 24px icon.
    """

    ICON_SIZE_HINT = "large"
    DEFAULT_ROLE = "transport"

    def _apply_theme(self, theme) -> None:
        super()._apply_theme(theme)
        if self._modern():
            return
        fg = theme.token("fg", "#e6e6e6") if theme else "#e6e6e6"
        dim = theme.token("dim", "#666") if theme else "#666"
        accent = theme.token("accent", "#d4b95e") if theme else "#d4b95e"
        self.setStyleSheet(
            f"QPushButton#BracketButton {{"
            f"  background: transparent; color: {fg};"
            f"  border: none; padding: 6px 10px; font-size: 15pt;"
            f"}}"
            f'QPushButton#BracketButton[activeState="true"] {{ color: {accent}; }}'
            f"QPushButton#BracketButton:hover {{ color: {accent}; }}"
            f"QPushButton#BracketButton:disabled {{ color: {dim}; }}"
        )

    def _update_text(self) -> None:
        if self._modern():
            super()._update_text()
            return
        # Large is glyph-forward: the size carries the weight, not a box.
        self.setText(self._glyph or self._label)


class CompactButton(BracketButton):
    """Tiny icon-only buttons for the dj-deck / dense layouts.

    modern: the base sheet's transport face with a 16px icon, no circle."""

    ICON_SIZE_HINT = "compact"
    DEFAULT_ROLE = "transport"

    def _apply_theme(self, theme) -> None:
        super()._apply_theme(theme)
        if self._modern():
            return
        fg = theme.token("fg", "#e6e6e6") if theme else "#e6e6e6"
        dim = theme.token("dim", "#666") if theme else "#666"
        accent = theme.token("accent", "#d4b95e") if theme else "#d4b95e"
        self.setStyleSheet(
            f"QPushButton#BracketButton {{"
            f"  background: transparent; color: {fg};"
            f"  border: none; padding: 4px 6px; font-size: 12pt;"
            f"}}"
            f'QPushButton#BracketButton[activeState="true"] {{ color: {accent}; }}'
            f"QPushButton#BracketButton:hover {{ color: {accent}; }}"
            f"QPushButton#BracketButton:disabled {{ color: {dim}; }}"
        )

    def _update_text(self) -> None:
        if self._modern():
            super()._update_text()
            return
        # Compact always uses glyph (no brackets).
        self.setText(self._glyph or self._label)


class IconButton(BracketButton):
    """The modern personality's transport: SVG icons at 20px, play as a
    filled circle. Picked by every modern theme's [slots]. In brutalist
    it has no face of its own and degrades to the bracket button."""

    ICON_SIZE_HINT = "transport"
    DEFAULT_ROLE = "transport"


def make_controls(slug: str) -> ControlsBundle:
    return ControlsBundle(variant=(slug or "bracket").lower())


# ============================================================================
# NOW LABEL
# ============================================================================


class InlineNowLabel(NowPlayingLabel):
    """Single-line 'artist — title' rendering."""

    VARIANT = "inline"

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        fg = _qcolor(self._theme, "fg", "#e6e6e6")
        dim = _qcolor(self._theme, "dim", "#666")
        rect = self.rect().adjusted(0, 4, -8, -4)
        fm = QFontMetrics(self.font())
        if not self._title and not self._status:
            p.setPen(dim)
            p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft,
                       theming.phrase("nothing playing", theme=self._theme))
            return
        primary, _ = self._lines()
        font = self._role_font("title")
        p.setFont(font)
        self._paint_line(p, rect, primary, QFontMetrics(font), "primary",
                         color=fg, scroll=True)


class CenteredNowLabel(NowPlayingLabel):
    """Stacked but center-aligned. Good for compact / walkman layouts."""

    VARIANT = "centered"

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        fg = _qcolor(self._theme, "fg", "#e6e6e6")
        dim = _qcolor(self._theme, "dim", "#666")
        rect = self.rect().adjusted(0, 4, 0, -4)
        fm = QFontMetrics(self.font())
        if not self._title and not self._status:
            p.setPen(dim)
            p.drawText(rect, Qt.AlignCenter,
                       theming.phrase("nothing playing", theme=self._theme))
            return
        # line1 (default title) · line2 (default artist · album)
        line1, line2 = self._lines()
        title_font = self._role_font("title")
        tfm = QFontMetrics(title_font)
        line1_rect = QRect(rect.x(), rect.y(), rect.width(), tfm.height())
        p.setFont(title_font)
        self._paint_line(p, line1_rect, line1, tfm, "primary", color=fg, scroll=True,
                         flags=Qt.AlignHCenter | Qt.AlignVCenter)
        p.setFont(self.font())
        if line2:
            line2_rect = QRect(rect.x(), rect.y() + tfm.height() + 2,
                               rect.width(), fm.height())
            self._paint_line(p, line2_rect, line2, fm, "secondary", color=dim,
                             flags=Qt.AlignHCenter | Qt.AlignVCenter)


class HeadlineNowLabel(NowPlayingLabel):
    """Title on top at the title size, artist beneath in dim body text.

    The modern strip's label: the song is the headline, the artist the
    byline. Album, plays/likes and the status ride the byline after the
    artist, dim and elided, so nothing the stacked label showed is lost.
    The title scrolls when it overruns the strip, like the others.
    """

    VARIANT = "headline"

    def _title_font(self) -> QFont:
        from .. import material
        f = QFont(self.font())
        # From the live font, not the theme's size_pt: the app font already
        # carries the ui scale and any user size override.
        f.setPointSizeF(max(1.0, self.font().pointSizeF() * material.TITLE_SCALE))
        f.setWeight(QFont.Weight.Medium)
        return self._role_font("title", f)

    def _min_height(self) -> int:
        # The headline runs 1.25x the body, so the flat 40px the other
        # labels use is too short for it plus the byline: the byline's
        # bottom ran past the widget and got clipped.
        need = (QFontMetrics(self._title_font()).height() + 2
                + QFontMetrics(self.font()).height() + 4)
        return max(super()._min_height(), need)

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        fg = _qcolor(self._theme, "fg", "#e6e6e6")
        dim = _qcolor(self._theme, "dim", "#666")
        rect = self.rect().adjusted(0, 2, -8, -2)
        body_fm = QFontMetrics(self.font())
        if not self._title and not self._status:
            p.setPen(dim)
            p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft,
                       theming.phrase("nothing playing", theme=self._theme))
            return

        title_font = self._title_font()
        title_fm = QFontMetrics(title_font)
        # headline (default title) · byline (default artist · album ·
        # numbers · status) — the bar's to choose since 2.3.
        headline, byline = self._lines()

        block_h = title_fm.height() + (2 + body_fm.height() if byline else 0)
        top = rect.y() + max(0, (rect.height() - block_h) // 2)
        line1_rect = QRect(rect.x(), top, rect.width(), title_fm.height())
        p.setFont(title_font)
        self._paint_line(p, line1_rect, headline, title_fm, "primary", color=fg, scroll=True)

        if byline:
            line2_rect = QRect(rect.x(), top + title_fm.height() + 2,
                               rect.width(), body_fm.height())
            p.setFont(self.font())
            self._paint_line(p, line2_rect, byline, body_fm, "secondary", color=dim)


def make_now_label(slug: str) -> NowPlayingLabel:
    slug = (slug or "stacked").lower()
    if slug == "inline":
        return InlineNowLabel()
    if slug == "centered":
        return CenteredNowLabel()
    if slug == "headline":
        return HeadlineNowLabel()
    return NowPlayingLabel()


# ============================================================================
# slug enumeration (for settings UI)
# ============================================================================


PROGRESS_VARIANTS = ["blocks", "bar", "thin", "dotted", "spring"]
VOLUME_VARIANTS = ["blocks", "slider", "knob", "wedge", "spring"]
ALBUM_ART_VARIANTS = ["square", "circle", "polaroid"]
CONTROLS_VARIANTS = ["bracket", "large", "compact", "icons"]
NOW_LABEL_VARIANTS = ["stacked", "inline", "centered", "headline"]


def all_variant_slugs() -> dict[str, list[str]]:
    return {
        "progress":  PROGRESS_VARIANTS,
        "volume":    VOLUME_VARIANTS,
        "album_art": ALBUM_ART_VARIANTS,
        "controls":  CONTROLS_VARIANTS,
        "now_label": NOW_LABEL_VARIANTS,
    }
