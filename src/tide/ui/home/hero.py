"""The top of the home page (tide 4): what to pick up, and your week.

Two personalities, one set of facts:

  modern     the greeting as the page's title, then two cards side by
             side. Left: where you left off (or, while something plays,
             what's up next). Right: your week, the total big, a bar
             chart, your top songs, and the artists new to you as chips.
             The bars grow in and the total counts up when home opens.
  brutalist  no cards. The same facts in columns under dash rules, like
             a listing: the days as rows of cells with their times, the
             top songs numbered, the new artists as [bracketed] links.
             Nothing moves.

The hero builds itself for the personality in force and rebuilds when it
flips. Everything is local (history, the queue, the saved session), so it
renders instantly for every source.

The left card follows the player live (``set_now``): paused or freshly
restored, it shows the song Resume will play and where it stopped;
playing, it stops repeating the player bar and shows the next songs in
the queue instead.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontInfo, QFontMetrics, QPainter, QPainterPath, QPen,
)
from PySide6.QtWidgets import (
    QBoxLayout, QGridLayout, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget,
)

from ... import glyphs, theming
from .. import art_cache, legibility, motion as motion_module, scale as _scale
from ..flow import FlowLayout
from ..widgets import BracketButton


# ---------- the facts ----------


@dataclass
class NowState:
    """What the player is doing, as the hero needs it (the window's
    ``_home_now`` fills it in)."""
    track: object | None = None          # the queue's current Track
    playing: bool = False                # playing or loading
    position: float = 0.0
    duration: float = 0.0
    index: int = -1                      # the current row in the queue
    count: int = 0                       # songs in the queue
    shuffle: bool = False
    radio: bool = False
    upcoming: list = field(default_factory=list)    # [(row, Track)], in play order
    more: int = 0                        # songs left after ``upcoming``
    # under shuffle only the next pick is known: these are some of the
    # songs still waiting in the shuffle (queue order), ``more`` counts all
    pool: list = field(default_factory=list)        # [(row, Track)]


def _modern(theme) -> bool:
    return getattr(theme, "aesthetic", "") == "modern"


def _tok(theme, key: str, default: str) -> QColor:
    if theme is None:
        return QColor(default)
    return QColor(theme.token(key, default))


def _mmss(seconds: float) -> str:
    s = max(0, int(seconds or 0))
    return f"{s // 60}:{s % 60:02d}"


def fmt_minutes(m: float) -> str:
    m = int(round(m or 0))
    if m >= 60:
        return f"{m // 60}h {m % 60:02d}m"
    return f"{m}m"


def _moving() -> bool:
    """modern's small entrances: off with motion off and under the
    mechanical profile (brutalist, reduced motion)."""
    try:
        return (motion_module.intensity() != motion_module.Intensity.OFF
                and motion_module.profile() != "mechanical")
    except Exception:
        return False


def _pt(widget: QWidget) -> float:
    f = widget.font()
    pt = f.pointSizeF()
    return pt if pt > 0 else QFontInfo(f).pointSizeF()


def _vid(track) -> str:
    return str(getattr(track, "video_id", "") or "")


def _strip_card_radius(theme) -> float:
    """The floating strip's corner: twice the control radius, capped."""
    r = theming.effective_radius_px(theme)
    return float(min(20, r * 2)) if r > 0 else 0.0


# ---------- small painted parts ----------


class _Box(QWidget):
    """A container that never paints: a plain QWidget takes the theme's
    flat background from the sheet and showed as a dark box inside the
    cards. A subclass doesn't, unless asked to."""



class _Themed(QWidget):
    """Base for the hero's painted parts: keeps the live theme."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.updateGeometry()
        self.update()


class _Text(_Themed):
    """One line, elided to the width it gets (a QLabel holds its whole
    text's width open and pushes the hero wider than the page). ``words``
    are tide's own (theming.phrase, ``names`` filled in as written);
    ``name`` is someone else's (a title, an artist: styled_case)."""

    clicked = Signal()

    def __init__(self, *, words: str | None = None, names: tuple = (),
                 name: str | None = None, ink: str = "fg", scale: float = 1.0,
                 weight: int | None = None, align=Qt.AlignLeft,
                 role: str | None = None, parent: QWidget | None = None) -> None:
        self._words, self._names, self._name = words, tuple(names), name
        self._ink, self._scale, self._weight, self._align = ink, scale, weight, align
        # a typography role ("title", "numbers"): its face, as the bar's
        # song title and time readouts wear it (typefaces.font_for)
        self._role = role
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setToolTip(self.text() if (name or names) else "")

    def text(self) -> str:
        if self._words is not None:
            return theming.phrase(self._words, *self._names, theme=self._theme)
        return theming.styled_case(self._name or "", self._theme)

    def set_name(self, name: str) -> None:
        self._name = name
        self.updateGeometry()
        self.update()

    def set_words(self, words: str, *names) -> None:
        self._words, self._names = words, tuple(names)
        self.updateGeometry()
        self.update()

    def _font(self) -> QFont:
        f = QFont(self.font())
        if self._scale != 1.0:
            f.setPointSizeF(max(1.0, _pt(self) * self._scale))
        if self._role:
            from .. import typefaces
            f = typefaces.font_for(self._role, f)
        if self._weight is not None:
            f.setWeight(QFont.Weight(self._weight))
        return f

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self._font())
        return QSize(fm.horizontalAdvance(self.text()) + 2, fm.height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self._font())
        return QSize(min(self.sizeHint().width(), _scale.px(40)), fm.height())

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(ev)

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        f = self._font()
        p.setFont(f)
        fm = QFontMetrics(f)
        text = fm.elidedText(self.text(), Qt.ElideRight, self.width())
        flags = int(self._align | Qt.AlignVCenter)
        colour = _tok(self._theme, self._ink, "#e6e6e6")
        p.setPen(legibility.text_ink(p, colour, self.rect(), flags, text))
        p.drawText(self.rect(), flags, text)


class _Cover(_Themed):
    """A cover at ``px``: rounded with the theme (modern), square with a
    hairline frame (brutalist), or round (``circle``)."""

    clicked = Signal()

    def __init__(self, url: str, px: int, *, framed: bool = False,
                 circle: bool = False, parent: QWidget | None = None) -> None:
        self._url, self._px, self._framed, self._circle = url or "", px, framed, circle
        super().__init__(parent)
        self.setFixedSize(px, px)
        self.setCursor(Qt.PointingHandCursor)
        art_cache.cache().image_loaded.connect(self._on_art)
        if self._url:
            art_cache.cache().request(self._url, None)

    def _on_art(self, url: str, _img) -> None:
        if url == self._url:
            self.update()

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
            ev.accept()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        radius = -1.0 if self._circle else float(theming.effective_radius_px(theme))
        dpr = self.devicePixelRatioF()
        pix = None
        if self._url:
            pix = (art_cache.cache().rounded(self._url, self._px, self._px, dpr, radius)
                   if radius != 0 else
                   art_cache.cache().scaled(self._url, self._px, self._px, dpr))
        rect = QRectF(self.rect())
        if pix is not None:
            p.drawPixmap(self.rect(), pix)
        else:
            path = QPainterPath()
            if radius < 0:
                path.addEllipse(rect)
            else:
                path.addRoundedRect(rect, max(0.0, radius), max(0.0, radius))
            p.setPen(Qt.NoPen)
            p.setBrush(_tok(theme, "surface_1", "#0dffffff") if _modern(theme)
                       else _tok(theme, "bg_alt", "#141414"))
            p.drawPath(path)
        if self._framed:
            p.setRenderHint(QPainter.Antialiasing, False)
            p.setPen(QPen(_tok(theme, "dim", "#6f6f6f"), 1))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))


class _Card(_Themed):
    """modern's card: surface 1, a hairline, the strip's corners."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.col = QVBoxLayout(self)
        pad = _scale.px(18)
        self.col.setContentsMargins(pad, pad - _scale.px(2), pad, pad)
        self.col.setSpacing(_scale.px(12))

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = _strip_card_radius(self._theme)
        p.setPen(QPen(_tok(self._theme, "outline", "#1affffff"), 1.0))
        p.setBrush(_tok(self._theme, "surface_1", "#0dffffff"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), r, r)


class _Rule(_Themed):
    """brutalist's section heading: ``── label ─────`` to the column's
    width, whatever that is (a Heading's dashes are a fixed count and
    held narrow columns open)."""

    def __init__(self, words: str, parent: QWidget | None = None) -> None:
        self._words = words
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(120), QFontMetrics(self.font()).height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(60), QFontMetrics(self.font()).height())

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        fm = QFontMetrics(self.font())
        dash = glyphs.glyph("heading_dash") or "─"
        label = theming.phrase(self._words, theme=self._theme)
        head = f"{dash}{dash} {label} "
        dw = max(1, fm.horizontalAdvance(dash))
        tail = dash * max(0, (self.width() - fm.horizontalAdvance(head)) // dw)
        text = fm.elidedText(head + tail, Qt.ElideNone, self.width())
        flags = int(Qt.AlignLeft | Qt.AlignVCenter)
        p.setPen(legibility.text_ink(p, _tok(self._theme, "dim", "#6f6f6f"),
                                     self.rect(), flags, text))
        p.drawText(self.rect(), flags, text)


class _Badge(_Themed):
    """modern's small pill: the streak."""

    def __init__(self, words: str, *names, parent: QWidget | None = None) -> None:
        self._words, self._names = words, names
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)

    def _font(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(1.0, _pt(self) * 0.9))
        f.setWeight(QFont.DemiBold)
        return f

    def _text(self) -> str:
        return theming.phrase(self._words, *self._names, theme=self._theme)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self._font())
        return QSize(fm.horizontalAdvance(self._text()) + _scale.px(18),
                     fm.height() + _scale.px(6))

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(_tok(self._theme, "surface_2", "#17ffffff"))
        p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        p.setFont(self._font())
        p.setPen(_tok(self._theme, "accent", "#d4b95e"))
        p.drawText(self.rect(), Qt.AlignCenter, self._text())


class _SongRow(_Themed):
    """modern: a cover, the title over the artist, and a count at the
    right ("×10") when there is one. Hover lights a surface; click."""

    clicked = Signal()

    def __init__(self, track, *, art: int = 40, badge: str = "",
                 parent: QWidget | None = None) -> None:
        self._track, self._art, self._badge = track, art, badge
        self._hover = False
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip(" — ".join(x for x in (getattr(track, "artists", ""),
                                               getattr(track, "title", "")) if x))
        url = getattr(track, "thumbnail", "") or ""
        art_cache.cache().image_loaded.connect(self._on_art)
        if url:
            art_cache.cache().request(url, None)

    def track(self):
        return self._track

    def _on_art(self, url: str, _img) -> None:
        if url == (getattr(self._track, "thumbnail", "") or ""):
            self.update()

    def _art_px(self) -> int:
        return _scale.px(self._art)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        h = max(self._art_px(), 2 * fm.height()) + _scale.px(8)
        return QSize(_scale.px(240), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(120), self.sizeHint().height())

    def enterEvent(self, ev) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
            ev.accept()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        radius = float(theming.effective_radius_px(theme))
        if self._hover:
            p.setPen(Qt.NoPen)
            p.setBrush(_tok(theme, "surface_2", "#17ffffff"))
            p.drawRoundedRect(QRectF(self.rect()), radius + 2, radius + 2)
        pad = _scale.px(4)
        a = self._art_px()
        art_rect = QRect(pad, (self.height() - a) // 2, a, a)
        url = getattr(self._track, "thumbnail", "") or ""
        pix = art_cache.cache().rounded(url, a, a, self.devicePixelRatioF(),
                                        max(0.0, radius * 0.75)) if url else None
        if pix is not None:
            p.drawPixmap(art_rect, pix)
        else:
            p.setPen(Qt.NoPen)
            p.setBrush(_tok(theme, "surface_2", "#17ffffff"))
            p.drawRoundedRect(QRectF(art_rect), radius * 0.75, radius * 0.75)
        fm = QFontMetrics(self.font())
        x = art_rect.right() + _scale.px(10)
        right = self.width() - pad
        if self._badge:
            bf = QFont(self.font())
            bf.setWeight(QFont.DemiBold)
            bfm = QFontMetrics(bf)
            bw = bfm.horizontalAdvance(self._badge) + _scale.px(14)
            bh = bfm.height() + _scale.px(4)
            br = QRectF(right - bw, (self.height() - bh) / 2.0, bw, bh)
            p.setPen(Qt.NoPen)
            p.setBrush(_tok(theme, "surface_3" if self._hover else "surface_2",
                            "#17ffffff"))
            p.drawRoundedRect(br, bh / 2.0, bh / 2.0)
            p.setFont(bf)
            p.setPen(_tok(theme, "fg", "#e6e6e6"))
            p.drawText(br, Qt.AlignCenter, self._badge)
            p.setFont(self.font())
            right = int(br.left()) - _scale.px(8)
        w = max(10, right - x)
        top = (self.height() - 2 * fm.height()) // 2
        title = fm.elidedText(theming.styled_case(getattr(self._track, "title", ""), theme),
                              Qt.ElideRight, w)
        sub = fm.elidedText(theming.styled_case(getattr(self._track, "artists", ""), theme),
                            Qt.ElideRight, w)
        flags = int(Qt.AlignLeft | Qt.AlignVCenter)
        tr = QRect(x, top, w, fm.height())
        sr = QRect(x, top + fm.height(), w, fm.height())
        p.setPen(legibility.text_ink(p, _tok(theme, "accent" if self._hover else "fg",
                                             "#e6e6e6"), tr, flags, title))
        p.drawText(tr, flags, title)
        p.setPen(legibility.text_ink(p, _tok(theme, "dim", "#6f6f6f"), sr, flags, sub))
        p.drawText(sr, flags, sub)


class _TextRow(_Themed):
    """brutalist: ``01  title — artist          ×10``, one line, a listing.
    Hover lights the title in the accent; click."""

    clicked = Signal()

    def __init__(self, num: int | None, track, right: str = "",
                 parent: QWidget | None = None) -> None:
        # num None: "--", for a song with no place in line (a shuffle's)
        self._num, self._track, self._right = num, track, right
        self._hover = False
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)

    def track(self):
        return self._track

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(240), QFontMetrics(self.font()).lineSpacing() + 2)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(120), self.sizeHint().height())

    def enterEvent(self, ev) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
            ev.accept()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        fm = QFontMetrics(self.font())
        fg, dim, accent = (_tok(theme, "fg", "#e6e6e6"), _tok(theme, "dim", "#6f6f6f"),
                           _tok(theme, "accent", "#d4b95e"))
        flags = int(Qt.AlignLeft | Qt.AlignVCenter)
        h = self.height()
        num = "--  " if self._num is None else f"{self._num:02d}  "
        x = 0
        p.setPen(dim)
        p.drawText(QRect(x, 0, fm.horizontalAdvance(num), h), flags, num)
        x += fm.horizontalAdvance(num)
        right_w = fm.horizontalAdvance(self._right) + _scale.px(8) if self._right else 0
        if self._right:
            p.setPen(fg)
            p.drawText(QRect(self.width() - right_w, 0, right_w, h),
                       int(Qt.AlignRight | Qt.AlignVCenter), self._right)
        room = max(10, self.width() - x - right_w)
        title = theming.styled_case(getattr(self._track, "title", ""), theme)
        artist = theming.styled_case(getattr(self._track, "artists", ""), theme)
        sep = " — "
        tw = fm.horizontalAdvance(title)
        if tw >= room:
            title = fm.elidedText(title, Qt.ElideRight, room)
            artist = ""
        p.setPen(legibility.text_ink(p, accent if self._hover else fg,
                                     QRect(x, 0, room, h), flags, title))
        p.drawText(QRect(x, 0, room, h), flags, title)
        x += fm.horizontalAdvance(title)
        if artist:
            rest = fm.elidedText(sep + artist, Qt.ElideRight, max(0, room - tw))
            p.setPen(dim)
            p.drawText(QRect(x, 0, max(0, room - tw), h), flags, rest)


class _ArtistChip(_Themed):
    """modern: a pill with the artist's round cover and name. Click to
    open the artist."""

    clicked = Signal(str)

    def __init__(self, name: str, art: str, parent: QWidget | None = None) -> None:
        self._name, self._art_url = name, art or ""
        self._hover = False
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        theming.say(self, "open {}", name, setter="setToolTip")
        art_cache.cache().image_loaded.connect(self._on_art)
        if self._art_url:
            art_cache.cache().request(self._art_url, None)

    def name(self) -> str:
        return self._name

    def _on_art(self, url: str, _img) -> None:
        if url == self._art_url:
            self.update()

    def _dot(self) -> int:
        return _scale.px(20)

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = QFontMetrics(self.font())
        text = theming.styled_case(self._name, self._theme)
        return QSize(_scale.px(4) + self._dot() + _scale.px(8)
                     + fm.horizontalAdvance(text) + _scale.px(12),
                     self._dot() + _scale.px(8))

    def enterEvent(self, ev) -> None:  # noqa: N802
        self._hover = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover = False
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            self.clicked.emit(self._name)
            ev.accept()

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.NoPen)
        p.setBrush(_tok(theme, "surface_3" if self._hover else "surface_2", "#17ffffff"))
        p.drawRoundedRect(r, r.height() / 2.0, r.height() / 2.0)
        d = self._dot()
        dot = QRect(_scale.px(4), (self.height() - d) // 2, d, d)
        pix = (art_cache.cache().rounded(self._art_url, d, d, self.devicePixelRatioF(), -1.0)
               if self._art_url else None)
        if pix is not None:
            p.drawPixmap(dot, pix)
        else:
            p.setBrush(_tok(theme, "surface_3", "#22ffffff"))
            p.drawEllipse(QRectF(dot))
        x = dot.right() + _scale.px(8)
        p.setPen(_tok(theme, "accent" if self._hover else "fg", "#e6e6e6"))
        p.drawText(QRect(x, 0, self.width() - x, self.height()),
                   int(Qt.AlignLeft | Qt.AlignVCenter),
                   theming.styled_case(self._name, theme))


class _ProgressLine(_Themed):
    """modern: where the song stopped, a slim line and the times."""

    def __init__(self, pos: float, dur: float, parent: QWidget | None = None) -> None:
        self._pos, self._dur = float(pos), float(dur)
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set(self, pos: float, dur: float) -> None:
        if (round(pos), round(dur)) != (round(self._pos), round(self._dur)):
            self._pos, self._dur = float(pos), float(dur)
            self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(200), QFontMetrics(self.font()).height())

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        fm = QFontMetrics(self.font())
        text = f"{_mmss(self._pos)} / {_mmss(self._dur)}"
        tw = fm.horizontalAdvance(text)
        p.setPen(_tok(theme, "dim", "#6f6f6f"))
        p.drawText(QRect(self.width() - tw, 0, tw, self.height()),
                   int(Qt.AlignRight | Qt.AlignVCenter), text)
        bar_w = max(10.0, self.width() - tw - _scale.px(12))
        h = float(_scale.px(4))
        y = (self.height() - h) / 2.0
        track = QRectF(0, y, bar_w, h)
        p.setPen(Qt.NoPen)
        p.setBrush(_tok(theme, "surface_3", "#22ffffff"))
        p.drawRoundedRect(track, h / 2.0, h / 2.0)
        frac = max(0.0, min(1.0, self._pos / self._dur)) if self._dur > 0 else 0.0
        if frac > 0:
            p.setBrush(_tok(theme, "accent", "#d4b95e"))
            p.drawRoundedRect(QRectF(0, y, max(h, bar_w * frac), h), h / 2.0, h / 2.0)


def text_bar(pos: float, dur: float, cells: int = 14) -> str:
    """brutalist's progress: ``[▮▮▮▮▯▯▯▯▯▯▯▯▯▯]  1:44 / 4:24``."""
    frac = max(0.0, min(1.0, pos / dur)) if dur > 0 else 0.0
    filled = round(frac * cells)
    return (f"[{'▮' * filled}{'▯' * (cells - filled)}]  "
            f"{_mmss(pos)} / {_mmss(dur)}")


class _BarChart(_Themed):
    """modern: the week as seven bars, today in the accent. The busiest
    day carries its time over its bar; pointing at a bar shows that
    day's instead. The bars grow in when home opens (``grow``)."""

    H = 96

    def __init__(self, minutes: list, days: list, parent: QWidget | None = None) -> None:
        self._minutes = [float(m or 0) for m in minutes][-7:]
        self._days = list(days)[-7:]
        self._hover = -1
        self._grow = 1.0
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(_scale.px(self.H))

    def grow_in(self) -> None:
        if not _moving():
            return
        self._grow = 0.0
        motion_module.value_lerp(0.0, 1.0, on_update=self._set_grow,
                                 dur=motion_module.dur("long"),
                                 easing=motion_module.ease("out"),
                                 owner=self, kind="hero-bars")

    def _set_grow(self, v: float) -> None:
        self._grow = max(0.0, min(1.2, float(v)))
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(240), _scale.px(self.H))

    def _slot(self) -> float:
        return self.width() / 7.0

    def _index_at(self, x: float) -> int:
        i = int(x // max(1.0, self._slot()))
        return i if 0 <= i < 7 else -1

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        i = self._index_at(ev.position().x())
        if i != self._hover:
            self._hover = i
            self.update()

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover = -1
        self.update()
        super().leaveEvent(ev)

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        fg, dim, accent = (_tok(theme, "fg", "#e6e6e6"), _tok(theme, "dim", "#6f6f6f"),
                           _tok(theme, "accent", "#d4b95e"))
        fm = QFontMetrics(self.font())
        small = QFont(self.font())
        small.setPointSizeF(max(1.0, _pt(self) * 0.86))
        sfm = QFontMetrics(small)
        label_h = fm.height()
        top_room = sfm.height() + _scale.px(4)
        chart_h = self.height() - label_h - _scale.px(6) - top_room
        slot = self._slot()
        bar_w = min(float(_scale.px(28)), slot * 0.6)
        peak = max(max(self._minutes, default=0.0), 1.0)
        busiest = max(range(7), key=lambda i: self._minutes[i]) if any(self._minutes) else -1
        tag = self._hover if self._hover >= 0 else busiest
        r = min(bar_w / 2.0, float(_scale.px(5)))
        base_y = top_room + chart_h
        for i, m in enumerate(self._minutes):
            cx = slot * i + slot / 2.0
            h = max(float(_scale.px(3)), chart_h * (m / peak) * self._grow) if m > 0 \
                else float(_scale.px(3))
            rect = QRectF(cx - bar_w / 2.0, base_y - h, bar_w, h)
            if i == 6:
                col = QColor(accent)
            else:
                col = QColor(fg)
                col.setAlphaF(0.55 if i == self._hover else (0.28 if m > 0 else 0.12))
            p.setPen(Qt.NoPen)
            p.setBrush(col)
            path = QPainterPath()
            path.addRoundedRect(rect, r, r)
            p.drawPath(path)
            if i == tag and m > 0 and self._grow > 0.6:
                text = fmt_minutes(m)
                tw = sfm.horizontalAdvance(text)
                p.setFont(small)
                p.setPen(accent if i == 6 else fg)
                p.drawText(QRectF(cx - tw / 2.0 - 2, rect.top() - sfm.height() - _scale.px(2),
                                  tw + 4, sfm.height()), Qt.AlignCenter, text)
                p.setFont(self.font())
            day = theming.phrase(self._days[i] if i < len(self._days) else "", theme=theme)
            dr = QRectF(cx - slot / 2.0, base_y + _scale.px(6), slot, label_h)
            p.setPen(fg if i == 6 else dim)
            p.drawText(dr, Qt.AlignHCenter | Qt.AlignTop, day)


class _DayBars(_Themed):
    """brutalist: the week as seven text rows, oldest first::

        thu ▮▮▮▮▮▯▯▯▯▯▯▯▯▯▯▯   48m
        ...
        wed ▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮▮ 2h 40m  today

    Every day says its own time: no chart to point at."""

    def __init__(self, minutes: list, now: float | None = None,
                 parent: QWidget | None = None) -> None:
        self._minutes = [float(m or 0) for m in minutes][-7:]
        today = _dt.date.fromtimestamp(now) if now else _dt.date.today()
        self._names = [(today - _dt.timedelta(days=6 - i)).strftime("%a").lower()
                       for i in range(7)]
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def _line(self) -> int:
        return QFontMetrics(self.font()).lineSpacing()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(260), 7 * self._line())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(180), 7 * self._line())

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        fg, dim, accent = (_tok(theme, "fg", "#e6e6e6"), _tok(theme, "dim", "#6f6f6f"),
                           _tok(theme, "accent", "#d4b95e"))
        fm = QFontMetrics(self.font())
        line = self._line()
        flags = int(Qt.AlignLeft | Qt.AlignVCenter)
        names = [theming.phrase(n, theme=theme) for n in self._names]
        name_w = max(fm.horizontalAdvance(n) for n in names) + fm.horizontalAdvance(" ")
        today_tag = theming.phrase("today", theme=theme)
        val_w = fm.horizontalAdvance("00h 00m") + fm.horizontalAdvance("  " + today_tag)
        cell = max(1, fm.horizontalAdvance("▮"), fm.horizontalAdvance("▯"))
        cells = max(4, (self.width() - name_w - val_w - fm.horizontalAdvance(" ")) // cell)
        peak = max(max(self._minutes, default=0.0), 1.0)
        busiest = max(range(7), key=lambda i: self._minutes[i]) if any(self._minutes) else -1
        for i, m in enumerate(self._minutes):
            y = i * line
            today = i == 6
            p.setPen(fg if today else dim)
            p.drawText(QRect(0, y, name_w, line), flags, names[i])
            filled = round(m / peak * cells) if m > 0 else 0
            filled = max(1, filled) if m > 0 else 0
            x = name_w
            p.setPen(accent if today else fg)
            for _c in range(filled):
                p.drawText(QRect(x, y, cell, line), int(Qt.AlignCenter), "▮")
                x += cell
            p.setPen(dim)
            for _c in range(cells - filled):
                p.drawText(QRect(x, y, cell, line), int(Qt.AlignCenter), "▯")
                x += cell
            value = fmt_minutes(m) if m > 0 else "·"
            p.setPen(fg if (i == busiest or today) else dim)
            vx = x + fm.horizontalAdvance(" ")
            vw = fm.horizontalAdvance("00h 00m")
            p.drawText(QRect(vx, y, vw, line), int(Qt.AlignRight | Qt.AlignVCenter), value)
            if today:
                p.setPen(accent)
                p.drawText(QRect(vx + vw, y, self.width() - vx - vw, line), flags,
                           "  " + today_tag)


# ---------- the zones ----------


class _FitList(_Box):
    """A dim label over as many rows as the room allows. The continue
    card is as tall as the week beside it; this is what fills it, rather
    than air. Rows that don't fit hide; ``fitted`` says how many show."""

    fitted = Signal(int)

    def __init__(self, words: str, rows: list, *, modern: bool,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = _Text(words=words, ink="dim", parent=self)
        self._rows = list(rows)
        for r in self._rows:
            r.setParent(self)
        self._gap = _scale.px(2) if modern else 0
        self._under_label = _scale.px(4) if modern else _scale.px(2)
        self._shown = -1
        self._want = 2
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_want(self, rows: int) -> None:
        """How many rows it asks room for when nothing beside it is taller."""
        if rows != self._want:
            self._want = rows
            self.updateGeometry()

    def shown(self) -> int:
        return max(0, self._shown)

    def _heights(self) -> list[int]:
        return [r.sizeHint().height() for r in self._rows]

    def sizeHint(self) -> QSize:  # noqa: N802
        # on its own (nothing taller beside it): two rows stacked, three
        # when it sits beside the song in a wide card
        hs = self._heights()[:self._want]
        h = self._label.sizeHint().height() + self._under_label
        h += sum(hs) + self._gap * max(0, len(hs) - 1)
        return QSize(_scale.px(240), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(_scale.px(120), 0)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._place()

    def showEvent(self, ev) -> None:  # noqa: N802
        super().showEvent(ev)
        self._place()

    def _place(self) -> None:
        w, room = self.width(), self.height()
        lh = self._label.sizeHint().height()
        y = lh + self._under_label
        shown = 0
        for r, h in zip(self._rows, self._heights()):
            if y + h <= room:
                r.setGeometry(0, y, w, h)
                r.show()
                y += h + self._gap
                shown += 1
            else:
                r.hide()
        self._label.setGeometry(0, 0, w, lh)
        self._label.setVisible(shown > 0)
        if shown != self._shown:
            self._shown = shown
            self.fitted.emit(shown)


def _button(words: str, *, icon: str | None = None, cta: bool = False,
            modern: bool = True) -> BracketButton:
    b = BracketButton(words)
    if icon and modern:
        b.setIconKey(icon)
    if modern:
        b.setRole("pill")
        if cta:
            b.setCta(True)
    return b


class _Continue(QWidget):
    """The left zone: where you left off, or what's up next while
    something plays, or the last song played when the queue is empty."""

    resume = Signal()
    play = Signal(object)           # Track
    radio = Signal(object)          # Track
    row = Signal(int)               # a queue row
    open_queue = Signal()

    ART = 72
    ART_MODERN = 128

    def __init__(self, modern: bool, last_track, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._modern = modern
        self._last = last_track
        self._mode = ""
        self._key: tuple | None = None
        self._progress = None
        self._col = QVBoxLayout(self)
        self._col.setContentsMargins(0, 0, 0, 0)
        self._col.setSpacing(0)
        self._body: QWidget | None = None
        self.rows: list = []
        self.footer = None
        self._split = None
        self._main = self._side = self._side_col = self._fit = None
        self._listed = False
        self._wide: bool | None = None

    def mode(self) -> str:
        return self._mode

    # Wider than this (the card alone across the page) and the list goes
    # beside the song instead of under it: under it, half the card was air.
    WIDE = 600

    def is_split(self) -> bool:
        return bool(self._wide)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._arrange()

    def _arrange(self, force: bool = False) -> None:
        split = self._split
        if split is None:
            return
        wide = self._listed and self.width() >= _scale.px(self.WIDE)
        if not force and wide == self._wide:
            return
        self._wide = wide
        modern = self._modern
        if wide:
            split.setDirection(QBoxLayout.LeftToRight)
            split.setSpacing(_scale.px(28) if modern else _scale.px(16))
            split.setStretchFactor(self._main, 1)
            split.setStretchFactor(self._side, 1)
            self._side_col.setContentsMargins(0, 0, 0, 0)
        else:
            split.setDirection(QBoxLayout.TopToBottom)
            split.setSpacing(0)
            split.setStretchFactor(self._main, 0 if self._listed else 1)
            split.setStretchFactor(self._side, 1 if self._listed else 0)
            self._side_col.setContentsMargins(
                0, _scale.px(16) if modern else _scale.px(8), 0, 0)
        if self._fit is not None:
            self._fit.set_want(3 if wide else 2)

    def art_px(self) -> int:
        return _scale.px(self.ART_MODERN if self._modern else self.ART)

    def set_now(self, now: NowState | None) -> None:
        track = getattr(now, "track", None)
        if track is not None and now.playing:
            mode = "next"
        elif track is not None:
            mode = "resume"
        elif self._last is not None:
            mode = "last"
        else:
            mode = "empty"
        key = (mode, _vid(track) or _vid(self._last),
               tuple(_vid(t) for _r, t in (now.upcoming if now else ())),
               tuple(r for r, _t in (now.upcoming if now else ())),
               tuple(_vid(t) for _r, t in (getattr(now, "pool", ()) if now else ())),
               getattr(now, "shuffle", False), getattr(now, "radio", False),
               getattr(now, "count", 0), getattr(now, "index", -1),
               getattr(now, "more", 0),
               round(getattr(now, "duration", 0.0) or 0.0) if mode == "resume" else 0)
        if key == self._key:
            if mode == "resume" and now is not None:
                self.set_position(now.position, now.duration)
            return
        self._key = key
        self._mode = mode
        self._rebuild(now)

    def set_position(self, pos: float, dur: float) -> None:
        bar = self._progress
        if bar is None:
            return
        if isinstance(bar, _ProgressLine):
            bar.set(pos, dur)
        else:
            bar.set_name(text_bar(pos, dur))

    # ---- building ----

    def _rebuild(self, now: NowState | None) -> None:
        if self._body is not None:
            self._col.removeWidget(self._body)
            self._body.hide()
            self._body.deleteLater()
        self._progress = None
        self.rows = []
        self.footer = None
        self._fit = None
        gap = _scale.px(10) if self._modern else _scale.px(4)
        body = _Box(self)
        # the song (main) and the songs after it (side): stacked in a
        # narrow card, side by side in a wide one (_arrange)
        split = QBoxLayout(QBoxLayout.TopToBottom, body)
        split.setContentsMargins(0, 0, 0, 0)
        main, side = _Box(), _Box()
        col = QVBoxLayout(main)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(gap)
        self._side_col = QVBoxLayout(side)
        self._side_col.setContentsMargins(0, 0, 0, 0)
        self._side_col.setSpacing(gap)
        split.addWidget(main)
        split.addWidget(side)
        build = {"next": self._build_next, "resume": self._build_resume,
                 "last": self._build_resume, "empty": self._build_empty}[self._mode]
        # True: the builder put a list in, which takes the spare room
        self._listed = bool(build(col, now))
        col.addStretch(1)
        if not self._listed:
            side.hide()
        self._split, self._main, self._side = split, main, side
        self._body = body
        self._col.addWidget(body)
        self._arrange(force=True)

    def _head(self, col: QVBoxLayout, words: str) -> None:
        if self._modern:
            col.addWidget(_Text(words=words, ink="dim"))
        else:
            col.addWidget(_Rule(words))

    def _build_empty(self, col, _now) -> bool:
        self._head(col, "your music")
        col.addWidget(_Text(words="play something and it shows up here", ink="dim"))
        return False

    def _add_list(self, col, words: str, entries: list, *, first_num: int | None,
                  left_after: int, shuffle: bool, radio: bool) -> bool:
        """The songs to come under the featured one, as many as fit, and
        a line under them for the rest. ``entries`` [(row, Track)];
        ``left_after`` the songs beyond them. True when the list is in
        (it takes the card's spare height)."""
        modern = self._modern
        rows = []
        for i, (row, track) in enumerate(entries):
            num = None if first_num is None else first_num + i
            w = _SongRow(track, art=36) if modern else _TextRow(num, track)
            w.clicked.connect(lambda r=row: self.row.emit(r))
            self.rows.append(w)
            rows.append(w)
        fit = None
        side = self._side_col if self._side_col is not None else col
        if rows:
            fit = _FitList(words, rows, modern=modern)
            side.addWidget(fit, stretch=1)
            self._fit = fit
        footer = _Text(words="", ink="dim")
        # a hidden footer keeps its line, so showing it never moves rows
        policy = footer.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        footer.setSizePolicy(policy)

        def say(shown: int) -> None:
            left = left_after + len(rows) - shown
            if left > 0:
                footer.set_words("{} more in the shuffle" if shuffle
                                 else "{} more in the queue", left)
                footer.show()
            elif radio:
                footer.set_words("radio keeps it going after these")
                footer.show()
            else:
                footer.hide()

        say(min(len(rows), 2))
        if fit is not None:
            fit.fitted.connect(say)
            self.footer = footer
        if rows or left_after > 0 or radio:
            (side if fit is not None else col).addWidget(footer)
        return fit is not None

    def _build_resume(self, col, now) -> bool:
        modern = self._modern
        resume = self._mode == "resume"
        track = now.track if resume else self._last
        self._head(col, "pick up where you left off" if resume else "last played")
        after = (list(now.upcoming) + list(now.pool)) if (resume and now is not None) else []
        if modern and not after:
            # the card is as tall as the week beside it: with nothing to
            # list under it, the song sits in the middle of what's left
            col.addStretch(1)
        elif modern:
            col.addSpacing(_scale.px(6))
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(_scale.px(16) if modern else _scale.px(12))
        cover = _Cover(getattr(track, "thumbnail", ""), self.art_px(), framed=not modern)
        cover.clicked.connect(self.resume.emit if resume else (lambda: self.play.emit(track)))
        theming.say(cover, "resume" if resume else "play", setter="setToolTip")
        row.addWidget(cover, alignment=Qt.AlignTop)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(_scale.px(3) if modern else 0)
        text.addWidget(_Text(name=getattr(track, "title", ""),
                             scale=1.3 if modern else 1.0,
                             weight=650 if modern else None,
                             role="title" if modern else None))
        text.addWidget(_Text(name=getattr(track, "artists", ""), ink="dim"))
        if resume:
            dur = now.duration or float(getattr(track, "duration_seconds", 0) or 0)
            if modern:
                text.addSpacing(_scale.px(6))
                self._progress = _ProgressLine(now.position, dur)
            else:
                self._progress = _Text(name=text_bar(now.position, dur), ink="fg")
            text.addWidget(self._progress)
            bits = ["song {} of {}"]
            names = [now.index + 1, now.count]
            if now.shuffle:
                bits.append("shuffle")
            if now.radio:
                bits.append("radio")
            text.addWidget(_Text(words=" · ".join(bits), names=tuple(names), ink="dim"))
        text.addStretch(1)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(_scale.px(6) if modern else _scale.px(2))
        main = _button("resume" if resume else "play", icon="play", cta=True,
                       modern=modern)
        main.clicked.connect(self.resume.emit if resume else (lambda: self.play.emit(track)))
        buttons.addWidget(main)
        radio = _button("radio", modern=modern)
        radio.clicked.connect(lambda: self.radio.emit(track))
        buttons.addWidget(radio)
        buttons.addStretch(1)
        text.addSpacing(_scale.px(6) if modern else _scale.px(2))
        text.addLayout(buttons)
        row.addLayout(text, stretch=1)
        col.addLayout(row)
        if not after:
            return False
        if now.shuffle:
            return self._add_list(col, "still in the shuffle", after, first_num=None,
                                  left_after=max(0, now.more - len(now.pool)),
                                  shuffle=True, radio=now.radio)
        return self._add_list(col, "after this one", after, first_num=1,
                              left_after=now.more, shuffle=False, radio=now.radio)

    def _build_next(self, col, now) -> bool:
        """While something plays: the next song as big as the resume card
        shows its song (the bar below already shows what's playing), with
        Play now and the way to the queue, then the songs after it, as
        many as the card has room for. Under shuffle only the next pick
        is known: under it go songs still waiting in the shuffle."""
        modern = self._modern
        self._head(col, "up next")
        if not now.upcoming:
            if modern:
                col.addStretch(1)
            col.addWidget(_Text(words="nothing queued after this one",
                                scale=1.15 if modern else 1.0))
            col.addWidget(_Text(words="radio can keep it going from this song", ink="dim"))
            col.addSpacing(_scale.px(6))
            line = QHBoxLayout()
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(_scale.px(6) if modern else _scale.px(2))
            start = _button("start radio", cta=True, modern=modern)
            start.clicked.connect(lambda: self.radio.emit(now.track))
            line.addWidget(start)
            queue = _button("open queue", modern=modern)
            queue.clicked.connect(self.open_queue.emit)
            line.addWidget(queue)
            line.addStretch(1)
            col.addLayout(line)
            return False
        if modern:
            col.addSpacing(_scale.px(6))
        first_row, first = now.upcoming[0]
        feature = QHBoxLayout()
        feature.setContentsMargins(0, 0, 0, 0)
        feature.setSpacing(_scale.px(16) if modern else _scale.px(12))
        cover = _Cover(getattr(first, "thumbnail", ""), self.art_px(), framed=not modern)
        cover.clicked.connect(lambda r=first_row: self.row.emit(r))
        theming.say(cover, "play now", setter="setToolTip")
        self.rows.append(cover)
        feature.addWidget(cover, alignment=Qt.AlignTop)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(_scale.px(3) if modern else 0)
        text.addWidget(_Text(name=getattr(first, "title", ""),
                             scale=1.3 if modern else 1.0,
                             weight=650 if modern else None,
                             role="title" if modern else None))
        text.addWidget(_Text(name=getattr(first, "artists", ""), ink="dim"))
        if now.shuffle:
            text.addWidget(_Text(words="picked by shuffle", ink="dim"))
        elif first_row >= 0:
            text.addWidget(_Text(words="song {} of {}", names=(first_row + 1, now.count),
                                 ink="dim"))
        text.addStretch(1)
        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(_scale.px(6) if modern else _scale.px(2))
        play = _button("play now", icon="next", cta=True, modern=modern)
        # clicked(checked) hands its bool first; the row rides the default
        play.clicked.connect(lambda _=False, r=first_row: self.row.emit(r))
        buttons.addWidget(play)
        queue = _button("open queue", modern=modern)
        queue.clicked.connect(self.open_queue.emit)
        buttons.addWidget(queue)
        buttons.addStretch(1)
        text.addSpacing(_scale.px(6) if modern else _scale.px(2))
        text.addLayout(buttons)
        feature.addLayout(text, stretch=1)
        col.addLayout(feature)

        if now.shuffle:
            return self._add_list(col, "still in the shuffle", list(now.pool),
                                  first_num=None,
                                  left_after=max(0, now.more - len(now.pool)),
                                  shuffle=True, radio=now.radio)
        return self._add_list(col, "after that", list(now.upcoming[1:]), first_num=2,
                              left_after=now.more, shuffle=False, radio=now.radio)


class _Week(QWidget):
    """Your week. modern: one card, the total big with the streak badge,
    the chart, your top songs beside it, the new artists under both.
    brutalist: the lines and the day rows (the top songs and the new
    artists are their own column there: ``_Listing``)."""

    track_clicked = Signal(object)
    artist_clicked = Signal(str)

    def __init__(self, week: dict, modern: bool, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._week = week
        self._modern = modern
        self.repeat_rows: list = []
        self.chips: list = []
        self.chart = None
        self.total_label = None
        self._wide: bool | None = None
        total = float(week.get("total") or sum(week.get("minutes") or []))
        self._total = total
        if modern:
            self._build_modern(total)
        else:
            self._build_brutalist(total)

    # ---- modern ----

    def _build_modern(self, total: float) -> None:
        week = self._week
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_scale.px(28))
        self._grid.setVerticalSpacing(_scale.px(16))

        left = _Box()
        lc = QVBoxLayout(left)
        lc.setContentsMargins(0, 0, 0, 0)
        lc.setSpacing(_scale.px(2))
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(_scale.px(10))
        self.total_label = _Text(name=fmt_minutes(total), scale=2.1, weight=700,
                                 role="numbers")
        self.total_label.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        head.addWidget(self.total_label, alignment=Qt.AlignVCenter)
        streak = int(week.get("streak") or 0)
        if streak >= 2:
            head.addWidget(_Badge("{} days in a row", streak), alignment=Qt.AlignVCenter)
        head.addStretch(1)
        lc.addLayout(head)
        top = str(week.get("top") or "")
        lc.addWidget(_Text(words="this week · mostly {}" if top else "this week",
                           names=(top,) if top else (), ink="dim"))
        lc.addSpacing(_scale.px(10))
        self.chart = _BarChart(week.get("minutes") or [0.0] * 7,
                               week.get("days") or [""] * 7)
        lc.addWidget(self.chart)
        lc.addStretch(1)
        self._left = left

        self._right = None
        repeat = list(week.get("repeat") or [])
        if repeat:
            right = _Box()
            rc = QVBoxLayout(right)
            rc.setContentsMargins(0, 0, 0, 0)
            rc.setSpacing(_scale.px(2))
            rc.addWidget(_Text(words="your top this week", ink="dim"))
            rc.addSpacing(_scale.px(4))
            for track, plays in repeat:
                r = _SongRow(track, art=36, badge=f"×{plays}")
                r.clicked.connect(lambda t=track: self.track_clicked.emit(t))
                self.repeat_rows.append(r)
                rc.addWidget(r)
            rc.addStretch(1)
            self._right = right

        self._new = None
        new = list(week.get("new") or [])
        if new:
            box = _Box()
            nc = QVBoxLayout(box)
            nc.setContentsMargins(0, 0, 0, 0)
            nc.setSpacing(_scale.px(8))
            nc.addWidget(_Text(words="new to you this week", ink="dim"))
            holder = _Box()
            flow = FlowLayout(holder, h_gap=_scale.px(6), v_gap=_scale.px(6))
            arts = week.get("new_art") or {}
            for name in new:
                chip = _ArtistChip(name, arts.get(name, ""))
                chip.clicked.connect(self.artist_clicked.emit)
                self.chips.append(chip)
                flow.addWidget(chip)
            nc.addWidget(holder)
            self._new = box
        self._arrange(True)

    def _arrange(self, wide: bool) -> None:
        if not self._modern or wide == self._wide:
            return
        self._wide = wide
        g = self._grid
        for w in (self._left, self._right, self._new):
            if w is not None:
                g.removeWidget(w)
        for c in range(2):
            g.setColumnStretch(c, 0)
        g.addWidget(self._left, 0, 0)
        g.setColumnStretch(0, 5)
        row = 1
        if self._right is not None:
            if wide:
                g.addWidget(self._right, 0, 1)
                g.setColumnStretch(1, 4)
            else:
                g.addWidget(self._right, 1, 0, 1, 2)
                row = 2
        if self._new is not None:
            g.addWidget(self._new, row, 0, 1, 2)
            row += 1
        # a card made taller by the one beside it keeps its rows together
        # and leaves the room at the bottom, not between the chart and
        # the new artists
        for r in range(4):
            g.setRowStretch(r, 0)
        g.setRowStretch(row, 1)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        if self._modern:
            self._arrange(self.width() >= _scale.px(560))

    def count_up(self) -> None:
        """The total climbs to its value and the bars grow in as home
        opens (modern). brutalist: nothing moves."""
        if not (self._modern and _moving() and self.total_label is not None
                and self._total > 0):
            return
        label, total = self.total_label, self._total
        label.set_name(fmt_minutes(0))
        motion_module.value_lerp(0.0, total, on_update=lambda v: label.set_name(fmt_minutes(v)),
                                 dur=motion_module.dur("long"),
                                 easing=motion_module.ease("out"),
                                 owner=self, kind="hero-count")
        if self.chart is not None:
            self.chart.grow_in()

    # ---- brutalist ----

    def _build_brutalist(self, total: float) -> None:
        week = self._week
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        col.addWidget(_Rule("your week"))
        col.addSpacing(_scale.px(4))
        self.total_label = _Text(words="{} this week", names=(fmt_minutes(total),))
        col.addWidget(self.total_label)
        bits, names = [], []
        top = str(week.get("top") or "")
        if top:
            bits.append("mostly {}")
            names.append(top)
        streak = int(week.get("streak") or 0)
        if streak >= 2:
            bits.append("{} days in a row")
            names.append(streak)
        if bits:
            col.addWidget(_Text(words=" · ".join(bits), names=tuple(names), ink="dim"))
        col.addSpacing(_scale.px(6))
        self.chart = _DayBars(week.get("minutes") or [0.0] * 7)
        col.addWidget(self.chart)
        col.addStretch(1)


class _Listing(QWidget):
    """brutalist's third column: your top songs, numbered, and the
    artists new to you as [bracketed] links."""

    track_clicked = Signal(object)
    artist_clicked = Signal(str)

    def __init__(self, week: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.repeat_rows: list = []
        self.chips: list = []
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        repeat = list(week.get("repeat") or [])
        if repeat:
            col.addWidget(_Rule("top this week"))
            col.addSpacing(_scale.px(4))
            for i, (track, plays) in enumerate(repeat):
                r = _TextRow(i + 1, track, f"×{plays}")
                r.clicked.connect(lambda t=track: self.track_clicked.emit(t))
                self.repeat_rows.append(r)
                col.addWidget(r)
            col.addSpacing(_scale.px(12))
        new = list(week.get("new") or [])
        if new:
            col.addWidget(_Rule("new to you"))
            col.addSpacing(_scale.px(4))
            holder = _Box()
            flow = FlowLayout(holder, h_gap=0, v_gap=0)
            for name in new:
                b = BracketButton(name)
                b.setVerbatim(True)
                b.clicked.connect(lambda _=False, n=name: self.artist_clicked.emit(n))
                self.chips.append(b)
                flow.addWidget(b)
            col.addWidget(holder)
        col.addStretch(1)

    def empty(self) -> bool:
        return not (self.repeat_rows or self.chips)


# ---------- the hero ----------


class Hero(QWidget):
    """The greeting, the left zone (``_Continue``), your week, and the
    recently played row. See the module doc."""

    resume_clicked = Signal()
    track_clicked = Signal(object)      # Track: play it
    radio_clicked = Signal(object)      # Track
    likes_clicked = Signal()
    artist_clicked = Signal(str)        # an artist's name
    queue_row_clicked = Signal(int)
    queue_open_clicked = Signal()

    ART = _Continue.ART
    ART_MODERN = _Continue.ART_MODERN

    def __init__(self, greeting: str, stats_line="", last_track=None,
                 *, can_resume: bool = False, show_likes: bool = False,
                 week: dict | None = None, recent: list | None = None,
                 name: str = "", now: NowState | None = None,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._greeting, self._name = greeting, name
        self._last = last_track
        self._show_likes = show_likes
        self._week_data = week
        self._recent = list(recent or [])
        self._now = now
        self._corner: list[QWidget] = []
        self._theme = theming.manager().current_effective()
        self._modern = _modern(self._theme)
        self._inner: QWidget | None = None
        self._entered = False
        self._layout_mode: str | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self._outer = outer
        self._build()
        theming.manager().theme_changed.connect(self._on_theme)

    # ---- public ----

    def set_now(self, now: NowState | None) -> None:
        self._now = now
        self.continue_zone.set_now(now)

    def set_position(self, pos: float, dur: float) -> None:
        if self.continue_zone.mode() == "resume":
            self.continue_zone.set_position(pos, dur)

    def mode(self) -> str:
        return self.continue_zone.mode()

    def repeat_rows(self) -> list:
        """The top-this-week rows, wherever this personality puts them."""
        for zone in (self.week_panel, self.listing):
            if zone is not None and zone.repeat_rows:
                return list(zone.repeat_rows)
        return []

    def artist_chips(self) -> list:
        """The new-to-you artists (modern chips, brutalist [links])."""
        for zone in (self.week_panel, self.listing):
            if zone is not None and zone.chips:
                return list(zone.chips)
        return []

    def is_wide(self) -> bool:
        return self._layout_mode in ("two", "three")

    def set_corner(self, widget: QWidget) -> None:
        """Seat ``widget`` at the right end of the greeting's line (the
        page's [refresh], when the hero is the page's title)."""
        if self.has_corner(widget):
            return
        if widget not in self._corner:
            self._corner.append(widget)
        self._head.addWidget(widget, alignment=Qt.AlignVCenter)
        widget.show()

    def has_corner(self, widget: QWidget) -> bool:
        return widget in self._corner and self._head.indexOf(widget) >= 0

    def release_corner(self, widget: QWidget) -> None:
        """Let go of a widget set_corner seated, before it moves on (and
        before a rebuild could take it down with the old greeting line)."""
        if widget in self._corner:
            self._corner.remove(widget)
            self._head.removeWidget(widget)
            # out of the greeting line's widget too: a rebuild deletes it
            widget.setParent(None)

    @property
    def _art_px(self) -> int:
        return self.continue_zone.art_px()

    # ---- building ----

    def _build(self) -> None:
        if self._inner is not None:
            for w in self._corner:          # they belong to the page
                self._head.removeWidget(w)
                w.setParent(None)
            self._outer.removeWidget(self._inner)
            self._inner.hide()
            self._inner.deleteLater()
        self._layout_mode = None
        modern = self._modern
        inner = _Box(self)
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(_scale.px(16) if modern else _scale.px(10))
        self._inner = inner
        self._col = col

        # the greeting line
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(_scale.px(8) if modern else _scale.px(2))
        title = QLabel()
        title.setTextFormat(Qt.PlainText)
        if modern:
            # the theme's display size and the titles face (typefaces)
            title.setProperty("class", "display")
        else:
            title.setStyleSheet(
                f"font-weight: bold; font-size: {round(_pt(self) + 6)}pt;")
        theming.say(title, self._greeting + ", {}" if self._name else self._greeting,
                    *((self._name,) if self._name else ()))
        title.setMinimumWidth(_scale.px(80))
        title.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self._title = title
        head.addWidget(title, stretch=1)
        self.likes_btn = None
        if self._show_likes:
            b = _button("shuffle likes", icon="shuffle", modern=modern)
            b.clicked.connect(self.likes_clicked.emit)
            head.addWidget(b, alignment=Qt.AlignVCenter)
            self.likes_btn = b
        self._head = head
        col.addLayout(head)

        # the zones
        self.continue_zone = _Continue(modern, self._last)
        self.continue_zone.resume.connect(self.resume_clicked.emit)
        self.continue_zone.play.connect(self.track_clicked.emit)
        self.continue_zone.radio.connect(self.radio_clicked.emit)
        self.continue_zone.row.connect(self.queue_row_clicked.emit)
        self.continue_zone.open_queue.connect(self.queue_open_clicked.emit)
        self.continue_zone.set_now(self._now)
        self.week_panel = None
        self.listing = None
        if self._week_data:
            self.week_panel = _Week(self._week_data, modern)
            self.week_panel.track_clicked.connect(self.track_clicked.emit)
            self.week_panel.artist_clicked.connect(self.artist_clicked.emit)
            if not modern:
                listing = _Listing(self._week_data)
                if not listing.empty():
                    listing.track_clicked.connect(self.track_clicked.emit)
                    listing.artist_clicked.connect(self.artist_clicked.emit)
                    self.listing = listing
                else:
                    listing.deleteLater()
        if modern:
            self._cont_box = _Card()
            self._cont_box.col.addWidget(self.continue_zone)
            self._week_box = None
            if self.week_panel is not None:
                self._week_box = _Card()
                self._week_box.col.addWidget(self.week_panel)
        else:
            self._cont_box = self.continue_zone
            self._week_box = self.week_panel
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(_scale.px(14) if modern else _scale.px(28))
        self._grid.setVerticalSpacing(_scale.px(14) if modern else _scale.px(16))
        col.addLayout(self._grid)

        # recently played
        self.recent_strip = None
        if self._recent:
            from .patterns import RecentStrip
            box = QVBoxLayout()
            box.setContentsMargins(0, _scale.px(4) if modern else 0, 0, 0)
            box.setSpacing(_scale.px(8) if modern else _scale.px(4))
            box.addWidget(_Text(words="recently played", ink="dim") if modern
                          else _Rule("recently played"))
            self.recent_strip = RecentStrip(self._recent, rows=1)
            self.recent_strip.track_clicked.connect(self.track_clicked.emit)
            box.addWidget(self.recent_strip)
            col.addLayout(box)

        self._outer.addWidget(inner)
        for w in self._corner:
            head.addWidget(w, alignment=Qt.AlignVCenter)
            w.show()
        self._place(self.width() or _scale.px(1200))

    def _place(self, width: int) -> None:
        """Seat the zones for ``width``. modern: the two cards side by
        side, or stacked when narrow. brutalist: three columns, two, or
        one."""
        modern = self._modern
        if modern:
            mode = "two" if (width >= _scale.px(860) and self._week_box is not None) else "one"
        else:
            if self.listing is not None and width >= _scale.px(1120):
                mode = "three"
            elif self._week_box is not None and width >= _scale.px(700):
                mode = "two"
            else:
                mode = "one"
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        g = self._grid
        zones = [w for w in (self._cont_box, self._week_box, self.listing) if w is not None]
        for w in zones:
            g.removeWidget(w)
        for c in range(3):
            g.setColumnStretch(c, 0)
        if mode == "three":
            g.addWidget(self._cont_box, 0, 0)
            g.addWidget(self._week_box, 0, 1)
            g.addWidget(self.listing, 0, 2)
            for c, s in enumerate((4, 3, 3)):
                g.setColumnStretch(c, s)
        elif mode == "two":
            g.addWidget(self._cont_box, 0, 0)
            g.addWidget(self._week_box, 0, 1)
            g.setColumnStretch(0, 2 if modern else 1)
            g.setColumnStretch(1, 3 if modern else 1)
            if self.listing is not None:
                g.addWidget(self.listing, 1, 0, 1, 2)
        else:
            row = 0
            for w in zones:
                g.addWidget(w, row, 0)
                row += 1
            g.setColumnStretch(0, 1)
        if modern and self._week_box is None:
            # alone, the card would stretch across the page
            self._cont_box.setMaximumWidth(_scale.px(640))
        else:
            self._cont_box.setMaximumWidth(16777215)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._place(self.width())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        hint = super().minimumSizeHint()
        return QSize(min(hint.width(), _scale.px(320)), hint.height())

    def showEvent(self, ev) -> None:  # noqa: N802
        super().showEvent(ev)
        if not self._entered:
            self._entered = True
            if self.week_panel is not None:
                self.week_panel.count_up()

    def _on_theme(self, theme) -> None:
        self._theme = theme
        modern = _modern(theme)
        if modern != self._modern:
            # the other personality: built again in its own face
            self._modern = modern
            self._build()
