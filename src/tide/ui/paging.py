"""‹ › arrows for a row that scrolls sideways.

A sideways scrollbar under a row of covers reads as a divider in the
modern looks, not as something to drag. A paged row hides its bar and
hands its shelf header a pair of arrows instead (``[<] [>]`` in
brutalist). Each press slides one page with the wheel's glide and lands
on a tile's edge. A sideways wheel or a swipe still scrolls the row.

    class MyRow(PagedRow, QScrollArea):
        def page_pitch(self): return tile_width + gap
    header.add_tail(row.arrows())
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QWidget

from .. import theming


class PagedRow:
    """Mix in ahead of a QAbstractScrollArea that scrolls sideways. The
    row says how far apart its tiles sit (``page_pitch``); a page is as
    many whole tiles as the viewport shows (``page_count``)."""

    _arrows: QWidget | None = None
    prev_btn = None
    next_btn = None

    def page_pitch(self) -> int:
        """Distance from one tile's left edge to the next one's."""
        raise NotImplementedError

    def page_gap(self) -> int:
        """The space between two tiles."""
        return 0

    def page_count(self) -> int:
        """How many tiles one press moves: the ones that fit whole."""
        pitch = max(1, self.page_pitch())
        return max(1, (self.viewport().width() + self.page_gap()) // pitch)

    def paged(self) -> bool:
        return self._arrows is not None

    def on_paged(self) -> None:
        """The arrows were just made and the bar hidden (rows that kept
        room under the tiles for the bar can give it back here)."""

    def arrows(self) -> QWidget:
        """The pair, made once. Hidden while everything fits; the arrow
        at the end you're on is greyed out."""
        if self._arrows is None:
            from . import scale as _scale, smooth_scroll
            from .widgets import BracketButton
            box = QWidget()
            lay = QHBoxLayout(box)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(_scale.px(4))
            for attr, label, key, tip, way in (
                    ("prev_btn", "<", "chevron_left", "previous page", -1),
                    ("next_btn", ">", "chevron_right", "next page", 1)):
                b = BracketButton(label)
                b.setIconKey(key)
                b.setRole("icon")
                b.setFocusPolicy(Qt.NoFocus)
                theming.say(b, tip, setter="setToolTip")
                b.clicked.connect(lambda _=False, w=way: self.page(w))
                lay.addWidget(b)
                setattr(self, attr, b)
            self._arrows = box
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            smooth_scroll.install(self)
            bar = self.horizontalScrollBar()
            bar.rangeChanged.connect(self._sync_arrows)
            bar.valueChanged.connect(self._sync_arrows)
            self.on_paged()
            self._sync_arrows()
        return self._arrows

    def page(self, way: int) -> None:
        """One page left (-1) or right (+1), landing on a tile's edge."""
        from . import smooth_scroll
        bar = self.horizontalScrollBar()
        pitch = max(1, self.page_pitch())
        glide = smooth_scroll.install(self)
        here = glide.target(horizontal=True)
        tile = round(here / pitch) + way * self.page_count()
        glide.glide_to(x=min(bar.maximum(), max(bar.minimum(), tile * pitch)))

    def _sync_arrows(self, *_args) -> None:
        if self._arrows is None:
            return
        try:
            bar = self.horizontalScrollBar()
            self._arrows.setVisible(bar.maximum() > bar.minimum())
            self.prev_btn.setEnabled(bar.value() > bar.minimum())
            self.next_btn.setEnabled(bar.value() < bar.maximum())
        except RuntimeError:
            pass        # the row went away mid-signal
