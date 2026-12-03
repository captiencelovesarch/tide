"""The account button at the foot of the nav rail.

Signed out it reads "sign in" and opens the sign-in dialog. Signed in it
shows the account's picture and first name; a click opens a small menu
with the full name and "sign out".

It is a BracketButton so it wears whatever the rail wears (brackets in
brutalist, an icon row in modern, icon-only when the rail is folded). The
picture goes in the button's icon slot, over the icon-set face.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QImage, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QMenu, QPushButton, QWidget

from .. import theming
from .widgets import BracketButton

# Rail glyphs for the text icon sets (ui/nav_icons.py holds the views';
# this isn't a view, so it keeps its own).
GLYPHS = {"classic": "@", "emoji": "👤"}
SIGNED_OUT_LABEL = "sign in"
NAMELESS_LABEL = "account"
MAX_NAME_CHARS = 14
# the picture, against the rail's icon size
PICTURE_SCALE = 1.25


def short_name(name: str) -> str:
    """What fits in the rail: the first name, cut if it's very long."""
    first = (name or "").strip().split(" ")[0]
    if not first:
        return NAMELESS_LABEL
    first = first.lower()
    return first if len(first) <= MAX_NAME_CHARS else first[:MAX_NAME_CHARS - 1] + "…"


class AccountButton(BracketButton):
    sign_in_requested = Signal()
    sign_out_requested = Signal()

    # class defaults: BracketButton's __init__ already runs the face code
    _signed_in = False
    _name = ""
    _picture: QImage | None = None
    _picture_shown = False

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(SIGNED_OUT_LABEL, parent=parent)
        self.clicked.connect(self._on_click)
        self._sync_tip()

    # ---------- state ----------

    def set_account(self, signed_in: bool, name: str = "") -> None:
        """Signed in or out, and whose account. A sign-out drops the
        picture too."""
        signed_in = bool(signed_in)
        name = (name or "").strip() if signed_in else ""
        changed = (signed_in, name) != (self._signed_in, self._name)
        if not signed_in and self._picture is not None:
            self._picture = None
            changed = True
        if not changed:
            return
        self._signed_in, self._name = signed_in, name
        # a first name is not tide's words, "account" and "sign in" are
        self.setVerbatim(bool(signed_in and name))
        self.setLabel(short_name(name) if signed_in else SIGNED_OUT_LABEL)
        self._sync_tip()
        self._restyle()

    def set_picture(self, image: QImage | None) -> None:
        """The account's picture, or None for the icon-set face."""
        if image is not None and image.isNull():
            image = None
        self._picture = image if self._signed_in else None
        self._restyle()

    def signed_in(self) -> bool:
        return self._signed_in

    def account_name(self) -> str:
        return self._name

    def has_picture(self) -> bool:
        return self._picture_shown

    def _sync_tip(self) -> None:
        if self._signed_in:
            if self._name:
                tip = theming.phrase("signed in as {}", self._name)
            else:
                tip = theming.phrase("signed in to youtube music")
        else:
            tip = theming.phrase("sign in to youtube music")
        self.setToolTip(tip)

    # ---------- face ----------

    def _restyle(self) -> None:
        # the whole theme pass: it also puts the icon-set face back when
        # the picture goes away
        self._apply_theme(getattr(self, "_theme", None)
                          or theming.manager().current_effective())

    def _update_text(self) -> None:
        super()._update_text()
        self._show_picture()

    def _svg_live(self) -> bool:
        # with the picture up there is no svg to re-ink on paint
        return False if self._picture_shown else super()._svg_live()

    def _show_picture(self) -> None:
        image = self._picture
        if not self._signed_in or image is None:
            if self._picture_shown:
                self._picture_shown = False
                if not self._svg_live():
                    QPushButton.setIcon(self, QIcon())
            return
        px = max(12, round(self._icon_px("row") * PICTURE_SCALE))
        QPushButton.setIcon(self, QIcon(self._picture_pixmap(image, px)))
        self.setIconSize(QSize(px, px))
        self._icon_spec = None
        self._picture_shown = True
        if not self._modern():
            # brutalist text faces put the icon-set glyph before the
            # label; the picture stands in for it
            text = self.text()
            glyph = self._icon or ""
            if self._label_hidden:
                text = ""
            elif glyph and text.startswith(glyph + " "):
                text = text[len(glyph) + 1:]
            self.setText(text)

    def _picture_pixmap(self, image: QImage, px: int) -> QPixmap:
        """The picture cropped square at ``px``: round in modern, square
        in brutalist."""
        dpr = max(1.0, float(self.devicePixelRatioF()))
        side = max(1, round(px * dpr))
        scaled = image.scaled(side, side, Qt.KeepAspectRatioByExpanding,
                              Qt.SmoothTransformation)
        x = max(0, (scaled.width() - side) // 2)
        y = max(0, (scaled.height() - side) // 2)
        out = QPixmap(side, side)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            if self._modern():
                path = QPainterPath()
                path.addEllipse(QRectF(0, 0, side, side))
                painter.setClipPath(path)
            painter.drawImage(QPoint(0, 0), scaled.copy(x, y, side, side))
        finally:
            painter.end()
        out.setDevicePixelRatio(dpr)
        return out

    # ---------- clicks ----------

    def _on_click(self) -> None:
        if not self._signed_in:
            self.sign_in_requested.emit()
            return
        menu = self.build_menu()
        menu.setAttribute(Qt.WA_DeleteOnClose)
        # beside the button, growing upward: it sits at the rail's foot
        height = menu.sizeHint().height()
        menu.popup(self.mapToGlobal(QPoint(self.width(), self.height() - height)))

    def build_menu(self) -> QMenu:
        """The signed-in menu: who this is, and sign out."""
        menu = QMenu(self)
        who = QAction(theming.styled_case(self._name) if self._name
                      else theming.phrase("youtube music"), menu)
        who.setEnabled(False)
        menu.addAction(who)
        menu.addSeparator()
        out = QAction(theming.phrase("sign out"), menu)
        out.triggered.connect(lambda _c=False: self.sign_out_requested.emit())
        menu.addAction(out)
        return menu
