"""tide-drawn titlebar (client-side decorations) for the main window.

KWin's server-side titlebar colors follow the *system* color scheme, so a
warm light theme like golden-hour sat under a grey stranger's bar. With
`csd_titlebar` on (the default), the main window goes frameless and this
widget takes the decoration's place via `QMainWindow.setMenuWidget`:

- themed straight from the active theme's tokens (the QSS block lives in
  theming._TITLEBAR_QSS so every theme — including third-party dirs —
  gets it for free, and any theme can override it with its own rules);
- per-theme personality: brutalist themes get bracket buttons and the
  title runs through styled_case ("TIDE" in storm, l33t in synthwave);
- drag-to-move via startSystemMove (compositor-native, so KDE snapping
  and tiling keep working), double-click maximizes;
- edge resize via a hit test on the window's QWindow → startSystemResize
  (frameless windows lose the compositor's resize borders; KDE's
  Meta+drag continues to work as the native fallback). The grab band is
  as wide as a native border's, wider still at the corners, and the
  cursor turns into the resize arrow over it so you can see you're on it.

Dialogs and the settings window keep their native decorations — they're
transient, and the wins here are for the window you live in.

On a mac the controls are where a mac has them and look like a mac's: three
round lights at the top left, close first, with the title in the middle.
4.0.0 went out with the Linux and Windows row at the top right there ("a
grievous sin", 2026-12-07).
"""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QMouseEvent, QPainter, QPen, QWindow
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from .. import theming
from . import scale

# 6px used to need the pointer dead on the edge. Native borders grab
# about this much; the corners get more so a diagonal is easy to catch.
_RESIZE_MARGIN_PX = 10
_RESIZE_CORNER_PX = 20

_CURSORS = {
    Qt.LeftEdge: Qt.SizeHorCursor, Qt.RightEdge: Qt.SizeHorCursor,
    Qt.TopEdge: Qt.SizeVerCursor, Qt.BottomEdge: Qt.SizeVerCursor,
    Qt.TopEdge | Qt.LeftEdge: Qt.SizeFDiagCursor,
    Qt.BottomEdge | Qt.RightEdge: Qt.SizeFDiagCursor,
    Qt.TopEdge | Qt.RightEdge: Qt.SizeBDiagCursor,
    Qt.BottomEdge | Qt.LeftEdge: Qt.SizeBDiagCursor,
}


# Edge names → Qt.Edges for startSystemResize.
def _edges_at(window: QWidget, global_pos: QPoint) -> Qt.Edge:
    if window.isMaximized() or window.isFullScreen():
        return Qt.Edge(0)
    # The app's own rect: with the halo backdrop on, the window carries a
    # glow margin around it (ui/halo.py) that isn't part of the app.
    r = window.contentsRect()
    pos = window.mapFromGlobal(global_pos) - r.topLeft()
    w, h = r.width(), r.height()
    m, c = scale.px(_RESIZE_MARGIN_PX), scale.px(_RESIZE_CORNER_PX)
    x, y = pos.x(), pos.y()
    if not (0 <= x < w and 0 <= y < h):
        return Qt.Edge(0)
    left, right = x <= m, x >= w - m
    top, bottom = y <= m, y >= h - m
    if not (left or right or top or bottom):
        return Qt.Edge(0)
    # Near a corner along either edge counts as the corner.
    left = left or ((top or bottom) and x <= c)
    right = right or ((top or bottom) and x >= w - c)
    top = top or ((left or right) and y <= c)
    bottom = bottom or ((left or right) and y >= h - c)
    edges = Qt.Edge(0)
    if left:
        edges |= Qt.LeftEdge
    elif right:
        edges |= Qt.RightEdge
    if top:
        edges |= Qt.TopEdge
    elif bottom:
        edges |= Qt.BottomEdge
    return edges


class EdgeResizer(QObject):
    """Turns border presses into system resizes.

    Children cover a frameless window wall to wall, so a filter on the
    window widget never sees presses near the edges. The filter sits on
    the window's QWindow instead, which gets every mouse event for the
    toplevel before Qt routes it to a child. It used to sit on the whole
    application, where it ran for every event of every widget: ~24k calls
    per stylesheet repolish, ~40% of the restyle every song change pays.
    """

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._handle: QWindow | None = None
        self._cursor_on = False      # our resize arrow is overriding
        # (edges, where the press was, the geometry then) while resizing
        # by hand: macOS has no startSystemResize
        self._manual: tuple | None = None
        # the widget's own events are few; this only catches the native
        # window being created or rebuilt, so the filter can follow it
        window.installEventFilter(self)
        self._attach()

    def _attach(self) -> None:
        handle = self._window.windowHandle()
        if handle is self._handle:
            return
        self._release_handle()
        self._handle = handle
        if handle is not None:
            handle.installEventFilter(self)

    def _release_handle(self) -> None:
        if self._handle is not None:
            try:
                self._handle.removeEventFilter(self)
            except RuntimeError:
                pass  # the native window was already torn down
            self._handle = None

    def detach(self) -> None:
        self._set_cursor(Qt.Edge(0))
        self._window.removeEventFilter(self)
        self._release_handle()

    def _set_cursor(self, edges: Qt.Edge) -> None:
        # An override, not setCursor: the child under the pointer would
        # put its own cursor straight back on the next move.
        shape = _CURSORS.get(edges)
        if shape is None:
            if self._cursor_on:
                QApplication.restoreOverrideCursor()
                self._cursor_on = False
            return
        if self._cursor_on:
            QApplication.changeOverrideCursor(QCursor(shape))
        else:
            QApplication.setOverrideCursor(QCursor(shape))
            self._cursor_on = True

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._window:
            if event.type() in (QEvent.WinIdChange, QEvent.Show):
                self._attach()
            elif event.type() == QEvent.Hide:
                self._set_cursor(Qt.Edge(0))
            return False
        t = event.type()
        if t == QEvent.Leave:
            self._set_cursor(Qt.Edge(0))
            return False
        if self._manual is not None and obj is self._handle:
            if t == QEvent.MouseMove and (event.buttons() & Qt.LeftButton):
                self._drag_to(event.globalPosition().toPoint())
                return True
            if t in (QEvent.MouseButtonRelease, QEvent.MouseMove):
                self._manual = None
                self._set_cursor(Qt.Edge(0))
                return t == QEvent.MouseButtonRelease
        if t == QEvent.MouseMove and obj is self._handle:
            if not (event.buttons() & Qt.LeftButton):
                self._set_cursor(_edges_at(
                    self._window, event.globalPosition().toPoint()))
            return False
        if t != QEvent.MouseButtonPress:
            return False
        if not isinstance(event, QMouseEvent) or event.button() != Qt.LeftButton:
            return False
        if obj is not self._handle or not self._window.isVisible():
            return False
        edges = _edges_at(self._window, event.globalPosition().toPoint())
        if not edges:
            return False
        self._set_cursor(Qt.Edge(0))
        if not self._handle.startSystemResize(edges):
            # macOS can't: follow the pointer ourselves until release
            self._manual = (edges, event.globalPosition().toPoint(),
                            self._window.geometry())
            self._set_cursor(edges)
        return True

    def _drag_to(self, pos: QPoint) -> None:
        edges, start, geo = self._manual
        dx, dy = pos.x() - start.x(), pos.y() - start.y()
        w = self._window
        least = w.minimumSize().expandedTo(w.minimumSizeHint())
        g = QRect(geo)
        if edges & Qt.LeftEdge:
            g.setLeft(min(geo.left() + dx, geo.right() - least.width() + 1))
        if edges & Qt.RightEdge:
            g.setRight(max(geo.right() + dx, geo.left() + least.width() - 1))
        if edges & Qt.TopEdge:
            g.setTop(min(geo.top() + dy, geo.bottom() - least.height() + 1))
        if edges & Qt.BottomEdge:
            g.setBottom(max(geo.bottom() + dy, geo.top() + least.height() - 1))
        if g != w.geometry():
            w.setGeometry(g)


class _WinButton(QPushButton):
    """Window-control button that paints its own min/max/close glyph.

    Font glyphs proved unfixable here: –, □ and ✕ each sit at a different
    height within the line box (measured: the dash and box center a full
    1.5px below the cross in IBM Plex), so no character swap lines all
    three up. Painting puts every glyph on the same geometric center.

    Brutalist themes instead run in text mode ("[_]" and friends) — the
    QSS text path draws those, and this class stays out of the way.
    """

    GLYPH_PX = 9   # side of the square the glyph is drawn in (pre-scale)

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind            # "min" | "max" | "close"
        self._maxed = False
        self._text_mode = False

    def set_text_mode(self, on: bool) -> None:
        self._text_mode = bool(on)
        if not on:
            self.setText("")
        self.update()

    def set_maximized(self, maxed: bool) -> None:
        self._maxed = bool(maxed)
        self.update()

    def paintEvent(self, ev) -> None:
        super().paintEvent(ev)       # QSS background (incl. hover states)
        if self._text_mode:
            return                   # QSS already drew the bracket text
        theme = theming.manager().current_effective()

        def tok(name: str, fallback: str) -> str:
            return theme.token(name, fallback) if theme else fallback

        hover = self.underMouse()
        if not self.isEnabled():
            color = tok("dim", "#666")
        elif hover and self._kind == "close":
            # QSS gives close an accent hover fill; ink flips to bg.
            color = tok("bg", "#0b0b0b")
        elif hover:
            color = tok("fg", "#e6e6e6")
        else:
            color = tok("dim", "#8a8a8a")

        from . import scale as _scale
        s = float(_scale.px(self.GLYPH_PX))
        c = QPointF(self.rect().center()) + QPointF(0.5, 0.5)
        half = s / 2.0
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(color)
        pen.setWidthF(1.2)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.MiterJoin)
        p.setPen(pen)
        if self._kind == "min":
            p.drawLine(QPointF(c.x() - half, c.y()), QPointF(c.x() + half, c.y()))
        elif self._kind == "max" and not self._maxed:
            p.drawRect(QRectF(c.x() - half, c.y() - half, s, s))
        elif self._kind == "max":
            # Restore: front square low-left, back square peeking up-right.
            off = s * 0.3
            front = QRectF(c.x() - half, c.y() - half + off, s - off, s - off)
            p.drawRect(front)
            p.drawLine(QPointF(front.left() + off, front.top() - off),
                       QPointF(front.right() + off, front.top() - off))
            p.drawLine(QPointF(front.right() + off, front.top() - off),
                       QPointF(front.right() + off, front.bottom() - off))
        else:   # close
            p.drawLine(QPointF(c.x() - half, c.y() - half), QPointF(c.x() + half, c.y() + half))
            p.drawLine(QPointF(c.x() - half, c.y() + half), QPointF(c.x() + half, c.y() - half))
        p.end()


def mac_controls() -> bool:
    """The window's buttons go where macOS has them, and look like its own."""
    return sys.platform == "darwin"


class _Light(QPushButton):
    """One of a mac window's three lights. Its sign shows while the pointer
    is over any of the three, and all three go grey while the window isn't
    the one in front, as on every other mac window."""

    SIZE_PX = 12
    COLORS = {"close": "#ff5f57", "min": "#febc2e", "max": "#28c840"}

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        side = scale.px(self.SIZE_PX)
        self.setFixedSize(QSize(side, side))
        self.setFocusPolicy(Qt.NoFocus)
        self.setFlat(True)

    # what the row of them asks of every window button
    def set_text_mode(self, on: bool) -> None:
        pass

    def set_maximized(self, maxed: bool) -> None:
        pass

    def paintEvent(self, ev) -> None:
        row = self.parentWidget()
        over = bool(getattr(row, "over", False))
        front = self.window().isActiveWindow()
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if front or over:
            fill = QColor(self.COLORS[self._kind])
            if self.isDown():
                fill = fill.darker(125)
            edge = fill.darker(118)
        else:
            theme = theming.manager().current_effective()
            fill = QColor(theme.token("dim", "#8a8a8a") if theme else "#8a8a8a")
            fill.setAlphaF(0.45)
            edge = QColor(0, 0, 0, 40)
        p.setPen(QPen(edge, 1.0))
        p.setBrush(fill)
        p.drawEllipse(r)
        if over:
            c = r.center()
            a = r.width() * 0.24
            pen = QPen(QColor(0, 0, 0, 150), max(1.1, r.width() * 0.11))
            pen.setCapStyle(Qt.RoundCap)
            p.setPen(pen)
            if self._kind == "close":
                p.drawLine(QPointF(c.x() - a, c.y() - a), QPointF(c.x() + a, c.y() + a))
                p.drawLine(QPointF(c.x() - a, c.y() + a), QPointF(c.x() + a, c.y() - a))
            else:
                a *= 1.2
                p.drawLine(QPointF(c.x() - a, c.y()), QPointF(c.x() + a, c.y()))
                if self._kind == "max":
                    p.drawLine(QPointF(c.x(), c.y() - a), QPointF(c.x(), c.y() + a))
        p.end()


class _Lights(QWidget):
    """The three of them, in a mac's order."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.over = False
        self.close_btn = _Light("close", self)
        self.min_btn = _Light("min", self)
        self.max_btn = _Light("max", self)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(scale.px(8))
        for b in (self.close_btn, self.min_btn, self.max_btn):
            lay.addWidget(b)

    def enterEvent(self, ev) -> None:
        self.over = True
        self.update()
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self.over = False
        self.update()
        super().leaveEvent(ev)


class TitleBar(QWidget):
    """The bar itself: themed title on the left, window controls right. On
    a mac: the lights on the left, the title in the middle."""

    HEIGHT_PX = 34

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._press_pos: QPoint | None = None
        self.setObjectName("TitleBar")
        # Plain QWidgets don't paint QSS backgrounds without this.
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(self.HEIGHT_PX)

        self.title = QLabel("tide", self)
        self.title.setObjectName("TitleBarTitle")

        self.mac = mac_controls()
        self._lights: _Lights | None = None
        if self.mac:
            self._lights = _Lights(self)
            self.min_btn, self.max_btn, self.close_btn = (
                self._lights.min_btn, self._lights.max_btn, self._lights.close_btn)
        else:
            self.min_btn = _WinButton("min", self)
            self.max_btn = _WinButton("max", self)
            self.close_btn = _WinButton("close", self)
            for name, btn in (
                ("TitleBarMin", self.min_btn),
                ("TitleBarMax", self.max_btn),
                ("TitleBarClose", self.close_btn),
            ):
                btn.setObjectName(name)
                btn.setProperty("class", "TitleBarBtn")
                btn.setFixedSize(38, self.HEIGHT_PX - 6)
                btn.setFocusPolicy(Qt.NoFocus)
                btn.setCursor(Qt.PointingHandCursor)

        self.min_btn.clicked.connect(self._window.showMinimized)
        self.max_btn.clicked.connect(self.toggle_maximized)
        self.close_btn.clicked.connect(self._window.close)

        lay = QHBoxLayout(self)
        if self._lights is not None:
            lay.setContentsMargins(scale.px(13), 0, scale.px(13), 0)
            lay.setSpacing(0)
            lay.addWidget(self._lights)
            lay.addStretch(1)
            lay.addWidget(self.title)
            lay.addStretch(1)
            # as much room as the lights take, so the title is in the middle
            lay.addSpacing(self._lights.sizeHint().width())
        else:
            lay.setContentsMargins(12, 0, 6, 0)
            lay.setSpacing(4)
            lay.addWidget(self.title)
            lay.addStretch(1)
            lay.addWidget(self.min_btn)
            lay.addWidget(self.max_btn)
            lay.addWidget(self.close_btn)

        theming.manager().theme_changed.connect(self._on_theme)
        self._window.installEventFilter(self)   # WindowStateChange → glyphs
        self._on_theme(theming.manager().current_effective())

    # ---------- theming ----------

    def _on_theme(self, theme) -> None:
        # (a mac's lights are a mac's lights, whatever the theme)
        brutalist = bool(theme is not None and not self.mac
                         and getattr(theme, "aesthetic", "") == "brutalist")
        maxed = self._window.isMaximized()
        for btn in (self.min_btn, self.max_btn, self.close_btn):
            btn.set_text_mode(brutalist)
        self.max_btn.set_maximized(maxed)
        if brutalist:
            # Text mode keeps the bracket personality; the deliberate
            # baseline-underscore look is part of the aesthetic there.
            self.min_btn.setText("[_]")
            self.max_btn.setText("[❐]" if maxed else "[□]")
            self.close_btn.setText("[✕]")
        try:
            self.title.setText(theming.phrase("tide"))
        except Exception:
            self.title.setText("tide")

    # ---------- window plumbing ----------

    def toggle_maximized(self) -> None:
        if self._window.isMaximized():
            self._window.showNormal()
        else:
            self._window.showMaximized()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self._window and event.type() == QEvent.WindowStateChange:
            self._on_theme(theming.manager().current_effective())
        elif obj is self._window and self._lights is not None and event.type() in (
                QEvent.WindowActivate, QEvent.WindowDeactivate):
            self._lights.update()   # grey while another window is in front
        return False

    # ---------- mouse: drag to move, double-click to maximize ----------

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._press_pos = ev.globalPosition().toPoint()
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        if self._press_pos is not None:
            moved = (ev.globalPosition().toPoint() - self._press_pos).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._press_pos = None
                handle = self._window.windowHandle()
                if handle is not None:
                    handle.startSystemMove()
                    ev.accept()
                    return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        self._press_pos = None
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._press_pos = None
            self.toggle_maximized()
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)
