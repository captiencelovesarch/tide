"""Motion / animation system.

The single source of truth for animation durations, easing curves, and the
runtime intensity. Every animation in tide should go through one of the
helpers here so the feel stays coherent across surfaces and the user can
turn things up / down / off from one switch.

Design contract:
  * GUI thread only. Qt animation objects must be constructed + started on
    the thread that owns the target widget. Don't call any of this from a
    QRunnable or QThread.
  * Three intensity levels — ``OFF`` snaps every helper to end-state
    synchronously (no QObject created, no timer scheduled, ``on_done``
    fires immediately). ``LITE`` runs signature + everyday helpers. ``FULL``
    additionally enables atmospheric helpers (none ship in P1; intensity
    gates them at the call site in later phases).
  * Reduced-motion detection: env var ``QT_REDUCED_MOTION=1`` or Qt's
    ``QStyleHints.uiEffectsEnabled() == False`` clamps FULL to LITE. An
    explicit OFF is never overridden — the user always wins downward.
  * Motion profiles (P3): durations + easings are data, keyed by
    profile — ``mechanical`` (brutalist; byte-for-byte the pre-P3
    constants) and ``springy`` (modern). The dialect follows the
    PERSONALITY, never the intensity: a brutalist user at FULL gets more
    animation, never bounce. ``bind_preset(settings.preset)`` picks it;
    ``set_profile`` pins one for tests/embedders; unbound falls back to
    following intensity. Callers ask ``dur("short")`` / ``ease("out")``.
  * Idempotent helpers. Each helper takes (or implicitly uses) a target
    widget and registers its in-flight animation under
    ``target._motion_anims[kind]``. A subsequent call with the same
    ``kind`` cancels the prior animation cleanly; the prior's ``on_done``
    is NOT fired (the new caller has taken over). Lifecycle quirks
    specific to ``QGraphicsOpacityEffect`` (which leaves a side-effect
    on the widget) are handled too.
  * Stable callsite shape: ``helper(target, *required, kwargs)``. Every
    optional behavior is keyword-only. The return value is the animation
    handle (or ``None`` if OFF / no-op), in case the caller wants to wire
    additional signals.
"""
from __future__ import annotations

import os
import random
import time
from enum import Enum
from typing import Callable, Optional

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPixmap
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QLabel,
    QStackedWidget,
    QWidget,
)


# ---------- intensity ----------


class Intensity(str, Enum):
    OFF = "off"
    LITE = "lite"
    FULL = "full"

    @classmethod
    def parse(cls, value) -> "Intensity":
        """Best-effort parse from a string or existing Intensity. Falls back
        to LITE when input is unrecognized, since LITE is the safe default."""
        if isinstance(value, cls):
            return value
        if not value:
            return cls.LITE
        v = str(value).strip().lower()
        for it in cls:
            if it.value == v:
                return it
        return cls.LITE


# Module-cached intensity. Reads are cheap (no settings lookup per frame).
_user_intensity: Intensity = Intensity.LITE
_reduced_motion: bool = False
_initialized: bool = False


def initialize(value=Intensity.LITE) -> None:
    """One-time setup. Caches intensity and detects reduced-motion. Safe to
    call multiple times — re-runs detection so an env change between launches
    is picked up.
    """
    global _initialized
    set_intensity(value)
    _refresh_reduced_motion()
    _initialized = True


def set_intensity(value) -> None:
    """Push a new user-selected intensity. In-flight animations finish at
    their current target; only subsequent helper calls observe the new value.
    """
    global _user_intensity
    _user_intensity = Intensity.parse(value)


def intensity() -> Intensity:
    """Effective intensity after the reduced-motion clamp. FULL is downgraded
    to LITE if the user / system has signalled reduced-motion; an explicit
    OFF is never raised.
    """
    if _reduced_motion and _user_intensity == Intensity.FULL:
        return Intensity.LITE
    return _user_intensity


def reduced_motion() -> bool:
    """Whether the reduced-motion clamp is active. Surfaced for callers that
    want to gate their own decorative work (e.g. atmospheric tier)."""
    return _reduced_motion


def _refresh_reduced_motion() -> None:
    global _reduced_motion
    _reduced_motion = _detect_reduced_motion()


def _detect_reduced_motion() -> bool:
    # Explicit env opt-in — standard across many Linux tools.
    if os.environ.get("QT_REDUCED_MOTION") == "1":
        return True
    # Qt's style hint. When KDE / GNOME / a window manager has effects
    # disabled system-wide, this returns False — we honor that as a
    # reduced-motion signal.
    try:
        app = QGuiApplication.instance()
        if app is not None:
            hints = app.styleHints()
            if hints is not None and hasattr(hints, "uiEffectsEnabled"):
                if not hints.uiEffectsEnabled():
                    return True
    except Exception:
        pass
    return False


# ---------- motion profiles ----------


def _curve(curve_type, overshoot: Optional[float] = None) -> QEasingCurve:
    c = QEasingCurve(curve_type)
    if overshoot is not None:
        c.setOvershoot(overshoot)
    return c


# Duration keys (ms): micro — hover/focus;  short — toast, dialog fade,
# crossfade, slides;  med — signature (art crossfade, title scramble);
# long — reserved for atmospherics.
# Easing keys (semantic so a profile can swap curve families): linear;
# out — everyday decelerate, opacity-safe;  out_strong — heavier
# arrival, opacity-safe;  in_out — repositioning;  spring — settles;
# springy's OutBack overshoots: positions/values ONLY, never opacity.
PROFILES: dict = {
    # The brutalist dialect — byte-for-byte the pre-P3 constants, short
    # and decisive, no bounce.
    "mechanical": {
        "dur": {"micro": 120, "short": 200, "med": 350, "long": 600},
        "ease": {
            "linear": _curve(QEasingCurve.Linear),
            "out": _curve(QEasingCurve.OutQuad),
            "out_strong": _curve(QEasingCurve.OutCubic),
            "in_out": _curve(QEasingCurve.InOutQuad),
            "spring": _curve(QEasingCurve.OutQuad),
        },
    },
    # The modern dialect — a touch longer so the overshoot has room to
    # read. 1.70158 is Qt's default overshoot (~10% past target).
    "springy": {
        "dur": {"micro": 150, "short": 260, "med": 420, "long": 700},
        "ease": {
            "linear": _curve(QEasingCurve.Linear),
            "out": _curve(QEasingCurve.OutCubic),
            "out_strong": _curve(QEasingCurve.OutQuint),
            "in_out": _curve(QEasingCurve.InOutCubic),
            "spring": _curve(QEasingCurve.OutBack, 1.70158),
        },
    },
}


# Unlisted preset ids (third-party) speak mechanical — bounce is opt-in.
PRESET_PROFILES: dict = {
    "brutalist": "mechanical",
    "modern": "springy",
}

# None = nothing pinned / nothing bound.
_profile_override: Optional[str] = None
_preset_profile: Optional[str] = None


def set_profile(name: Optional[str]) -> None:
    """Pin the active profile, or ``None`` to follow the bound personality.
    Unknown names raise — a typo would silently change the app's feel."""
    global _profile_override
    if name is not None and name not in PROFILES:
        raise ValueError(f"unknown motion profile: {name!r}")
    _profile_override = name


def bind_preset(preset_id: Optional[str]) -> None:
    """Bind the dialect to the active personality (``presets.apply_preset``
    and the live motion apply call this). ``None``/empty unbinds."""
    global _preset_profile
    if not preset_id:
        _preset_profile = None
        return
    _preset_profile = PRESET_PROFILES.get(str(preset_id), "mechanical")


def bound_profile() -> Optional[str]:
    """The personality-bound dialect, or ``None``. For tests/diagnostics."""
    return _preset_profile


def profile() -> str:
    """Active profile: an explicit pin, else mechanical under reduced
    motion (overshoot is exactly what that signal asks us to drop), else
    the personality's dialect, else intensity's fallback."""
    if _profile_override is not None:
        return _profile_override
    if _reduced_motion:
        return "mechanical"
    if _preset_profile is not None:
        return _preset_profile
    return "springy" if intensity() == Intensity.FULL else "mechanical"


def dur(key: str) -> int:
    """Duration in ms for ``key`` under the active profile."""
    return PROFILES[profile()]["dur"][key]


def ease(key: str) -> QEasingCurve:
    """Easing curve for ``key`` under the active profile. Returns a copy —
    QEasingCurve is mutable and the profile tables must stay pristine."""
    return QEasingCurve(PROFILES[profile()]["ease"][key])


# Helpers shadow ``dur``/``easing`` with their keyword parameters; these
# private aliases keep the module functions reachable inside them.
_dur = dur
_ease = ease


# Legacy aliases (external compat) — always mechanical; profile-aware
# code calls dur()/ease() instead.
DUR_MICRO = PROFILES["mechanical"]["dur"]["micro"]
DUR_SHORT = PROFILES["mechanical"]["dur"]["short"]
DUR_MED = PROFILES["mechanical"]["dur"]["med"]
DUR_LONG = PROFILES["mechanical"]["dur"]["long"]

EASE_LINEAR = PROFILES["mechanical"]["ease"]["linear"]
EASE_OUT_QUAD = PROFILES["mechanical"]["ease"]["out"]
EASE_OUT_CUBIC = PROFILES["mechanical"]["ease"]["out_strong"]
EASE_IN_OUT_QUAD = PROFILES["mechanical"]["ease"]["in_out"]


# Default monospace-safe glyph pool for scramble_text. Mixes block fills
# with brutalist punctuation so the decode feels alive without straying
# into "soft" characters (no letters / digits — they'd look like a typo).
DEFAULT_SCRAMBLE_GLYPHS = "█▓▒░#@*/?+"


# ---------- lifecycle book-keeping ----------


def _anim_table(target: QObject) -> dict:
    table = getattr(target, "_motion_anims", None)
    if table is None:
        table = {}
        target._motion_anims = table
    return table


def _cancel_prior(target: Optional[QObject], kind: str) -> None:
    """If there's an in-flight animation of the same kind on ``target``,
    stop it. Also tears down any QGraphicsOpacityEffect we may have attached.
    """
    if target is None:
        return
    table = getattr(target, "_motion_anims", None)
    if table is None:
        return
    prior = table.pop(kind, None)
    if prior is not None:
        try:
            prior.stop()
        except Exception:
            pass
    eff_key = f"_motion_effect_{kind}"
    eff = getattr(target, eff_key, None)
    if eff is not None:
        try:
            # The effect was the widget's only effect — clearing it is safe.
            if isinstance(target, QWidget):
                target.setGraphicsEffect(None)
        except Exception:
            pass
        setattr(target, eff_key, None)


def _register(target: Optional[QObject], kind: str, anim) -> None:
    if target is None:
        return
    _anim_table(target)[kind] = anim


# ---------- fade ----------


def _read_current_opacity(target: QWidget) -> float:
    """Read the widget's current effective opacity. Lets fade_in / fade_out
    pick up gracefully if a prior fade was cancelled mid-flight rather than
    jumping back to 0 / 1."""
    eff = target.graphicsEffect()
    if isinstance(eff, QGraphicsOpacityEffect):
        return float(eff.opacity())
    return 1.0


def fade_in(
    widget: QWidget,
    *,
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
) -> Optional[QPropertyAnimation]:
    """Fade ``widget`` to fully opaque. Calls ``widget.show()`` first so the
    caller doesn't have to. Uses a ``QGraphicsOpacityEffect`` which is
    detached when the animation finishes (otherwise the widget pays a
    permanent offscreen-pixmap cost)."""
    _cancel_prior(widget, "fade")
    if intensity() == Intensity.OFF:
        widget.show()
        if on_done:
            on_done()
        return None
    dur = _dur("short") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    start_opacity = _read_current_opacity(widget) if widget.graphicsEffect() else 0.0
    eff = QGraphicsOpacityEffect(widget)
    eff.setOpacity(start_opacity)
    widget.setGraphicsEffect(eff)
    widget._motion_effect_fade = eff
    widget.show()
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(dur)
    anim.setStartValue(start_opacity)
    anim.setEndValue(1.0)
    anim.setEasingCurve(easing)

    def _finish() -> None:
        try:
            widget.setGraphicsEffect(None)
        except Exception:
            pass
        widget._motion_effect_fade = None
        # Drop our registration so a subsequent fade isn't blocked by us.
        table = getattr(widget, "_motion_anims", None)
        if table is not None and table.get("fade") is anim:
            table.pop("fade", None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(widget, "fade", anim)
    anim.start()
    return anim


def fade_out(
    widget: QWidget,
    *,
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    hide_on_done: bool = True,
    on_done: Optional[Callable[[], None]] = None,
) -> Optional[QPropertyAnimation]:
    """Fade ``widget`` to transparent. ``hide_on_done`` hides it after the
    animation so it stops eating mouse events — set False if the caller is
    about to destroy the widget itself."""
    _cancel_prior(widget, "fade")
    if intensity() == Intensity.OFF:
        if hide_on_done:
            widget.hide()
        if on_done:
            on_done()
        return None
    dur = _dur("short") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    start_opacity = _read_current_opacity(widget)
    eff = QGraphicsOpacityEffect(widget)
    eff.setOpacity(start_opacity)
    widget.setGraphicsEffect(eff)
    widget._motion_effect_fade = eff
    anim = QPropertyAnimation(eff, b"opacity", widget)
    anim.setDuration(dur)
    anim.setStartValue(start_opacity)
    anim.setEndValue(0.0)
    anim.setEasingCurve(easing)

    def _finish() -> None:
        try:
            widget.setGraphicsEffect(None)
        except Exception:
            pass
        widget._motion_effect_fade = None
        if hide_on_done:
            widget.hide()
        table = getattr(widget, "_motion_anims", None)
        if table is not None and table.get("fade") is anim:
            table.pop("fade", None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(widget, "fade", anim)
    anim.start()
    return anim


# ---------- slide ----------


def slide(
    widget: QWidget,
    from_pos: QPoint,
    to_pos: QPoint,
    *,
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
) -> Optional[QPropertyAnimation]:
    """Animate ``widget.pos`` between two points. Caller is responsible for
    ensuring the widget's parent layout doesn't override the position
    (typically: call ``widget.move(from_pos)`` first or use absolute
    positioning)."""
    _cancel_prior(widget, "slide")
    if intensity() == Intensity.OFF:
        widget.move(to_pos)
        if on_done:
            on_done()
        return None
    dur = _dur("short") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    anim = QPropertyAnimation(widget, b"pos", widget)
    anim.setDuration(dur)
    anim.setStartValue(from_pos)
    anim.setEndValue(to_pos)
    anim.setEasingCurve(easing)

    def _finish() -> None:
        table = getattr(widget, "_motion_anims", None)
        if table is not None and table.get("slide") is anim:
            table.pop("slide", None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(widget, "slide", anim)
    anim.start()
    return anim


# ---------- color ----------


def color_lerp(
    start: QColor,
    end: QColor,
    *,
    on_update: Callable[[QColor], None],
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
    kind: str = "color",
) -> Optional[QVariantAnimation]:
    """Interpolate from ``start`` to ``end`` QColor, calling ``on_update`` per
    frame with the interpolated value. ``owner`` is required for cancellation
    of a prior in-flight color animation of the same ``kind``; multiple
    color animations on the same owner can coexist by using distinct kinds
    (e.g. ``"color/accent"`` vs ``"color/bg_alt"``)."""
    _cancel_prior(owner, kind)
    if intensity() == Intensity.OFF:
        on_update(QColor(end))
        if on_done:
            on_done()
        return None
    dur = _dur("med") if dur is None else dur
    easing = _ease("out_strong") if easing is None else easing
    anim = QVariantAnimation(owner)
    anim.setDuration(dur)
    anim.setStartValue(QColor(start))
    anim.setEndValue(QColor(end))
    anim.setEasingCurve(easing)

    def _frame(v) -> None:
        if isinstance(v, QColor):
            on_update(v)

    anim.valueChanged.connect(_frame)

    def _finish() -> None:
        if owner is not None:
            table = getattr(owner, "_motion_anims", None)
            if table is not None and table.get(kind) is anim:
                table.pop(kind, None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(owner, kind, anim)
    anim.start()
    return anim


# ---------- numeric lerp ----------


def value_lerp(
    start: float,
    end: float,
    *,
    on_update: Callable[[float], None],
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
    kind: str = "value",
) -> Optional[QVariantAnimation]:
    """Interpolate a float, calling ``on_update`` per frame — the numeric
    sibling of ``color_lerp``. OFF snaps: ``on_update(end)`` synchronously."""
    _cancel_prior(owner, kind)
    if intensity() == Intensity.OFF:
        on_update(float(end))
        if on_done:
            on_done()
        return None
    dur = _dur("short") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    anim = QVariantAnimation(owner)
    anim.setDuration(dur)
    anim.setStartValue(float(start))
    anim.setEndValue(float(end))
    anim.setEasingCurve(easing)

    def _frame(v) -> None:
        try:
            on_update(float(v))
        except (TypeError, ValueError):
            pass

    anim.valueChanged.connect(_frame)

    def _finish() -> None:
        if owner is not None:
            table = getattr(owner, "_motion_anims", None)
            if table is not None and table.get(kind) is anim:
                table.pop(kind, None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(owner, kind, anim)
    anim.start()
    return anim


# The longest single step a Tween takes, in ms: one frame at 60 Hz, the
# rate its timer runs at. A longer gap between ticks was the GUI thread
# busy (a song change resolves, analyzes and recolours all at once), and
# stepping on by the time lost skips the frames that belonged there. The
# eased curves start steep, so at the 40 ms this used to allow, two late
# ticks threw a cover half way through its move and it read as a snap.
# A busy moment now plays the move a little late, and whole.
_TWEEN_MAX_STEP_MS = 1000.0 / 60.0
# How long a Tween holds a frame that hasn't been painted before it moves
# on regardless. A window the compositor has stopped drawing (covered, on
# another desktop) never paints, and the move still has to land.
_TWEEN_PAINT_WAIT_MS = 50.0


class Tween(QObject):
    """A value_lerp that shows every frame. It advances on its own clock,
    one frame's worth at most per tick, so a frozen event loop pauses the
    motion instead of skipping it. When its parent is a widget it also
    waits for each frame to be painted before composing the next: a tick
    that lands ahead of the paint would replace a frame nobody saw. Same
    stop() surface as a QVariantAnimation, so the kind table can cancel
    it."""

    def __init__(self, start: float, end: float, dur: int,
                 easing: QEasingCurve,
                 on_update: Callable[[float], None],
                 on_done: Optional[Callable[[], None]],
                 parent: Optional[QObject]) -> None:
        super().__init__(parent)
        self._start = float(start)
        self._end = float(end)
        self._dur = max(1.0, float(dur))
        self._easing = easing
        self._on_update = on_update
        self._on_done = on_done
        self._elapsed = 0.0
        self._last = 0.0
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        # The widget whose paint puts each frame on screen, if there is one.
        self._canvas = parent if isinstance(parent, QWidget) else None
        self._painted = True
        self._held_since: Optional[float] = None
        # Takes the tick a late paint held up, as soon as that paint is
        # through, instead of a whole interval later.
        self._catch_up = QTimer(self)
        self._catch_up.setSingleShot(True)
        self._catch_up.setInterval(0)
        self._catch_up.timeout.connect(self._tick)

    def start(self) -> None:
        self._last = time.monotonic()
        if self._canvas is not None:
            self._canvas.installEventFilter(self)
        self._timer.start()
        self._emit(0.0)

    def stop(self) -> None:
        self._timer.stop()
        self._catch_up.stop()
        if self._canvas is not None:
            try:
                self._canvas.removeEventFilter(self)
            except RuntimeError:
                pass

    def eventFilter(self, obj, event) -> bool:
        if event.type() == QEvent.Type.Paint and not self._painted:
            self._painted = True
            if self._held_since is not None:
                self._catch_up.start()
        return False

    def _showing(self) -> bool:
        """Whether the canvas is somewhere a paint can be expected."""
        canvas = self._canvas
        try:
            if canvas is None or not canvas.isVisible():
                return False
            handle = canvas.window().windowHandle()
            return handle is not None and handle.isExposed()
        except RuntimeError:
            return False

    def state(self) -> QAbstractAnimation.State:
        return (QAbstractAnimation.Running if self._timer.isActive()
                else QAbstractAnimation.Stopped)

    def _emit(self, progress: float) -> None:
        eased = self._easing.valueForProgress(progress)
        self._painted = False
        try:
            self._on_update(self._start + (self._end - self._start) * eased)
        except RuntimeError:
            # The target died mid-flight (C++ side deleted); nothing to
            # draw on anymore.
            self._timer.stop()
            self._catch_up.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        if not self._painted and self._showing():
            # The frame composed last tick isn't on screen yet. Hold it:
            # the paint calls us back (eventFilter), or we give up waiting.
            if self._held_since is None:
                self._held_since = now
                return
            if (now - self._held_since) * 1000.0 < _TWEEN_PAINT_WAIT_MS:
                return
        self._held_since = None
        step = min(_TWEEN_MAX_STEP_MS, max(0.0, (now - self._last) * 1000.0))
        self._last = now
        self._elapsed += step
        progress = min(1.0, self._elapsed / self._dur)
        self._emit(progress)
        if progress >= 1.0:
            self.stop()
            if self._on_done is not None:
                self._on_done()


def tween(
    start: float,
    end: float,
    *,
    on_update: Callable[[float], None],
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
    kind: str = "tween",
) -> Optional[Tween]:
    """value_lerp for motion that has to be seen whole (the album-art
    transitions): a stall pauses it rather than skipping frames. OFF
    snaps, like every helper."""
    _cancel_prior(owner, kind)
    if intensity() == Intensity.OFF:
        on_update(float(end))
        if on_done:
            on_done()
        return None
    dur = _dur("med") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    anim: Optional[Tween] = None

    def _finish() -> None:
        if owner is not None:
            table = getattr(owner, "_motion_anims", None)
            if table is not None and table.get(kind) is anim:
                table.pop(kind, None)
        if on_done:
            on_done()

    anim = Tween(start, end, dur, easing, on_update, _finish, owner)
    _register(owner, kind, anim)
    anim.start()
    return anim


def spring_settle(
    start: float,
    end: float,
    *,
    on_update: Callable[[float], None],
    dur: Optional[int] = None,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
    kind: str = "spring",
) -> Optional[QVariantAnimation]:
    """Settle a value with the profile's ``spring`` curve (the
    SpringSlider's release). OFF snaps; springy overshoots — ``on_update``
    may see values past ``end``, so positions/values only, never opacity."""
    return value_lerp(
        start,
        end,
        on_update=on_update,
        dur=_dur("short") if dur is None else dur,
        easing=_ease("spring"),
        on_done=on_done,
        owner=owner,
        kind=kind,
    )


def nudge(
    widget: QWidget,
    *,
    dx: int = 0,
    dy: int = 3,
    dur: Optional[int] = None,
    on_done: Optional[Callable[[], None]] = None,
) -> Optional[QPropertyAnimation]:
    """Decorative press bump: shift by ``(dx, dy)`` and spring straight
    back. Atmospheric tier — a no-op below FULL (``on_done`` still fires)."""
    _cancel_prior(widget, "nudge")
    if intensity() != Intensity.FULL:
        if on_done:
            on_done()
        return None
    dur = _dur("micro") * 2 if dur is None else dur
    home = widget.pos()
    anim = QPropertyAnimation(widget, b"pos", widget)
    anim.setDuration(dur)
    anim.setKeyValueAt(0.0, home)
    anim.setKeyValueAt(0.35, home + QPoint(dx, dy))
    anim.setKeyValueAt(1.0, home)
    anim.setEasingCurve(_ease("out"))

    def _finish() -> None:
        widget.move(home)   # belt + suspenders: land exactly home
        table = getattr(widget, "_motion_anims", None)
        if table is not None and table.get("nudge") is anim:
            table.pop("nudge", None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(widget, "nudge", anim)
    anim.start()
    return anim


# ---------- pixmap crossfade ----------


def crossfade_pixmap(
    setter: Callable[[QPixmap], None],
    old_pixmap: Optional[QPixmap],
    new_pixmap: QPixmap,
    *,
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
) -> Optional[QVariantAnimation]:
    """Alpha-blend from ``old_pixmap`` to ``new_pixmap``, calling
    ``setter(frame)`` each tick with a freshly composited pixmap. Falls back
    to a clean swap when intensity is OFF, no old pixmap is provided, or
    either pixmap is null."""
    _cancel_prior(owner, "crossfade_pixmap")
    if (
        intensity() == Intensity.OFF
        or old_pixmap is None
        or old_pixmap.isNull()
        or new_pixmap.isNull()
    ):
        setter(new_pixmap)
        if on_done:
            on_done()
        return None
    dur = _dur("med") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    # Match sizes so the blend lines up. Scale the older to the new size —
    # the new pixmap defines the final visual.
    if old_pixmap.size() != new_pixmap.size():
        old_pixmap = old_pixmap.scaled(
            new_pixmap.size(),
            Qt.IgnoreAspectRatio,
            Qt.SmoothTransformation,
        )
    anim = QVariantAnimation(owner)
    anim.setDuration(dur)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(easing)

    def _frame(t) -> None:
        try:
            tf = float(t)
        except (TypeError, ValueError):
            return
        result = QPixmap(new_pixmap.size())
        result.fill(Qt.transparent)
        p = QPainter(result)
        try:
            p.setOpacity(1.0 - tf)
            p.drawPixmap(0, 0, old_pixmap)
            p.setOpacity(tf)
            p.drawPixmap(0, 0, new_pixmap)
        finally:
            p.end()
        setter(result)

    anim.valueChanged.connect(_frame)

    def _finish() -> None:
        # Force the final frame to the exact new pixmap (avoids any rounding
        # residue from compositing).
        setter(new_pixmap)
        if owner is not None:
            table = getattr(owner, "_motion_anims", None)
            if table is not None and table.get("crossfade_pixmap") is anim:
                table.pop("crossfade_pixmap", None)
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    _register(owner, "crossfade_pixmap", anim)
    anim.start()
    return anim


# ---------- stacked-widget crossfade ----------


def crossfade_stack(
    stack: QStackedWidget,
    target_idx: int,
    *,
    dur: Optional[int] = None,
    easing: Optional[QEasingCurve] = None,
    overshoot: bool = False,
    on_done: Optional[Callable[[], None]] = None,
) -> Optional[QPropertyAnimation]:
    """Crossfade between two pages of a ``QStackedWidget``. The current page
    is grabbed into a snapshot pixmap, the stack switches to the target
    page, and the snapshot fades out over it. Cheap (one snapshot, one
    opacity animation) and works for any QStackedWidget children — no
    requirement that pages implement a paint-friendly base class.

    ``overshoot=True``: springy-only — the outgoing snapshot lifts away
    with a spring while it fades; mechanical stays plain.
    """
    if stack.currentIndex() == target_idx:
        if on_done:
            on_done()
        return None
    if intensity() == Intensity.OFF:
        stack.setCurrentIndex(target_idx)
        if on_done:
            on_done()
        return None
    current = stack.currentWidget()
    target = stack.widget(target_idx)
    if current is None or target is None:
        stack.setCurrentIndex(target_idx)
        if on_done:
            on_done()
        return None
    dur = _dur("short") if dur is None else dur
    easing = _ease("out") if easing is None else easing
    snap = current.grab()
    stack.setCurrentIndex(target_idx)
    # The snapshot belongs to the stack, not the incoming page: springy
    # slides the page in underneath it, and a child would slide along.
    overlay = QLabel(stack)
    overlay.setPixmap(snap)
    overlay.setGeometry(target.geometry())
    overlay.setAttribute(Qt.WA_TransparentForMouseEvents, True)
    overlay.show()
    overlay.raise_()
    eff = QGraphicsOpacityEffect(overlay)
    eff.setOpacity(1.0)
    overlay.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", overlay)
    anim.setDuration(dur)
    anim.setStartValue(1.0)
    anim.setEndValue(0.0)
    anim.setEasingCurve(easing)

    if overshoot and profile() == "springy":
        lift = QPropertyAnimation(overlay, b"pos", overlay)
        lift.setDuration(dur)
        lift.setStartValue(overlay.pos())
        lift.setEndValue(overlay.pos() - QPoint(0, max(8, overlay.height() // 12)))
        lift.setEasingCurve(_ease("spring"))
        # Parented to the overlay: Qt keeps it alive for the overlay's
        # lifetime and tears both down together in _finish's deleteLater.
        overlay._motion_overshoot_anim = lift
        lift.start()
        # And the incoming page rises into place under the fading
        # snapshot, overshooting a touch on the spring curve. Without it
        # the switch was a fade and nothing else — a page arriving from
        # somewhere reads as a change of place.
        home = target.pos()
        rise = max(16, target.height() // 14)
        target.move(home + QPoint(0, rise))
        slide = QPropertyAnimation(target, b"pos", overlay)
        slide.setDuration(int(dur * 1.25))
        slide.setStartValue(home + QPoint(0, rise))
        slide.setEndValue(home)
        slide.setEasingCurve(_ease("spring"))
        slide.finished.connect(lambda t=target, h=home: t.move(h))
        overlay._motion_slide_anim = slide
        slide.start()

    def _finish() -> None:
        overlay.hide()
        overlay.deleteLater()
        if on_done:
            on_done()

    anim.finished.connect(_finish)
    anim.start()
    return anim


# ---------- text scramble ----------


class _ScrambleAnim(QObject):
    """Drives a text-scramble decode via a QTimer.

    The target text's characters are revealed left-to-right on a linear
    stagger over the first 75% of the duration; the remaining 25% is just
    settling time. Non-revealed positions show a random glyph from the
    pool, re-rolled every tick so the unsolved text feels alive. Whitespace
    is preserved (never scrambled) — keeps word boundaries readable.
    """

    _TICK_MS = 16  # ~60 fps

    def __init__(
        self,
        setter: Callable[[str], None],
        target_text: str,
        dur: int,
        glyphs: str,
        on_done: Optional[Callable[[], None]],
        parent: Optional[QObject],
    ) -> None:
        super().__init__(parent)
        self._setter = setter
        self._target = target_text
        self._glyphs = glyphs or DEFAULT_SCRAMBLE_GLYPHS
        self._on_done = on_done
        self._dur = max(int(dur), self._TICK_MS)
        self._t = 0
        n = len(target_text)
        if n == 0:
            self._reveal_at: list[int] = []
        else:
            # Linear stagger across 75% of the duration. The +1 guarantees
            # the last character only reveals at 0.75·dur, never at 0.
            scaled = self._dur * 0.75
            self._reveal_at = [int((i + 1) * scaled / n) for i in range(n)]
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._tick)

    # --- public API expected by _cancel_prior ---

    def start(self) -> None:
        if not self._target:
            self._setter("")
            if self._on_done:
                self._on_done()
            self.deleteLater()
            return
        # Paint frame 0 immediately so there's no flicker between start and
        # the first timer tick.
        self._paint(0)
        self._t = 0
        self._timer.start()

    def stop(self) -> None:
        """Cancel mid-flight. Does NOT call on_done — caller superseded."""
        self._timer.stop()
        self.deleteLater()

    # --- internals ---

    def _tick(self) -> None:
        self._t += self._TICK_MS
        if self._t >= self._dur:
            self._timer.stop()
            self._setter(self._target)
            if self._on_done:
                self._on_done()
            self.deleteLater()
            return
        self._paint(self._t)

    def _paint(self, t_ms: int) -> None:
        chars = []
        for i, ch in enumerate(self._target):
            if ch.isspace() or t_ms >= self._reveal_at[i]:
                chars.append(ch)
            else:
                chars.append(random.choice(self._glyphs))
        self._setter("".join(chars))


def scramble_text(
    setter: Callable[[str], None],
    new_text: str,
    *,
    dur: Optional[int] = None,
    glyphs: str = DEFAULT_SCRAMBLE_GLYPHS,
    on_done: Optional[Callable[[], None]] = None,
    owner: Optional[QObject] = None,
    kind: str = "scramble",
) -> Optional[_ScrambleAnim]:
    """Reveal ``new_text`` character by character with random glyphs filling
    the unrevealed positions. ``setter`` receives the current frame's text
    string (length == len(new_text)). Designed for single-line monospace
    labels — passing a multi-line target works but column alignment isn't
    preserved across the decode.

    ``kind`` distinguishes co-existing scrambles on the same owner — pass
    ``"scramble/title"``, ``"scramble/artist"``, etc. so concurrent scrambles
    don't cancel each other.
    """
    _cancel_prior(owner, kind)
    if intensity() == Intensity.OFF or not new_text:
        setter(new_text)
        if on_done:
            on_done()
        return None
    dur = _dur("med") if dur is None else dur
    anim = _ScrambleAnim(setter, new_text, dur, glyphs, on_done, owner)
    _register(owner, kind, anim)
    anim.start()
    return anim
