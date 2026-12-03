"""Home pattern renderers (v1.5).

Each pattern is a widget that takes shelf items (or chart entries / mood
chips) and lays them out in one of the home engine's shapes:

    tap_grid    — YT's quick-picks shape: compact rows in 4-row columns,
                  scrolled horizontally
    dense_grid  — small square tiles, two rows ("listen again")
    mosaic      — one featured 2×2 tile + 1×1s beside it, featured pick
                  seeded by day so the page reshuffles daily
    circle_row  — the existing ShelfRow with circular artist cards
    ranked_list — charts: big dim numeral + trend glyph per row
    chip_row    — moods & genres pills
    hero        — the greeting, where you left off, your week (hero.py)

Every item-bearing pattern emits ``item_activated(payload)`` and lets the
HomeView do the dispatching — patterns are layout, not navigation.
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ... import theming
from .. import art_cache, legibility
from ..card import Card, ShelfRow
from ..flow import FlowLayout, ResponsiveGrid
from ..headings import Heading
from ..widgets import BracketButton


def _qcolor(theme, key: str, default: str) -> QColor:
    if theme is None:
        return QColor(default)
    return QColor(theme.token(key, default))


# ---------- compact row (tap grid + ranked list cells) ----------


class CompactTrackRow(QWidget):
    """Small horizontal cell: [thumb] title / subtitle. The quick-picks
    unit. Optional rank+trend prefix turns it into a chart row."""

    clicked = Signal(object)

    THUMB = 40
    WIDTH = 252
    HEIGHT = 48

    def __init__(self, title: str, subtitle: str, thumbnail_url: str, payload,
                 *, rank: int = 0, trend: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .. import scale as _scale
        self._title = title
        self._subtitle = subtitle
        self._thumb_url = thumbnail_url or ""
        self._payload = payload
        self._rank = rank
        self._trend = trend
        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme)
        art_cache.cache().image_loaded.connect(self._on_art)
        self._thumb_px = _scale.px(self.THUMB)
        # A ResponsiveGrid column width, once assigned; wins over WIDTH.
        self._tile_w: int | None = None
        self._hover_t = 0.0                    # see Card._set_hover
        self._lines: tuple | None = None       # see Card._text_lines
        self.setFixedSize(_scale.px(self.WIDTH), _scale.px(self.HEIGHT))
        self.setCursor(Qt.PointingHandCursor)
        if self._thumb_url:
            art_cache.cache().request(self._thumb_url, None)

    # ---- ResponsiveGrid tile protocol ----

    def set_tile_width(self, width: int) -> None:
        from .. import scale as _scale
        self._tile_w = int(width)
        self.setFixedSize(self._tile_w, _scale.px(self.HEIGHT))
        self.update()

    def tile_height(self, width: int) -> int:
        from .. import scale as _scale
        return _scale.px(self.HEIGHT)

    def changeEvent(self, ev) -> None:  # noqa: N802
        if ev.type() == ev.Type.FontChange:
            self._lines = None
        super().changeEvent(ev)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self._lines = None
        from .. import scale as _scale
        self._thumb_px = _scale.px(self.THUMB)
        width = self._tile_w or _scale.px(self.WIDTH)
        self.setFixedSize(width, _scale.px(self.HEIGHT))
        self.update()

    def _on_art(self, url: str, _img) -> None:
        if url == self._thumb_url:
            self.update()

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self.clicked.emit(self._payload)

    def enterEvent(self, ev) -> None:
        self._set_hover(True)
        super().enterEvent(ev)

    def leaveEvent(self, ev) -> None:
        self._set_hover(False)
        super().leaveEvent(ev)

    def _set_hover(self, on: bool) -> None:
        if on:
            from .. import smooth_scroll
            if smooth_scroll.gliding():
                return      # the page is sliding past; see smooth_scroll
        target = 1.0 if on else 0.0
        if getattr(self._theme, "aesthetic", "") != "modern":
            self._hover_t = target
            self.update()
            return
        from .. import motion as motion_module
        motion_module.value_lerp(
            self._hover_t, target, on_update=self._hover_frame,
            dur=motion_module.dur("micro"),
            easing=motion_module.ease("spring" if on else "out"),
            owner=self, kind="hover")

    def _hover_frame(self, v: float) -> None:
        self._hover_t = max(0.0, min(1.3, float(v)))
        self.update()

    def paintEvent(self, _ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        fg = _qcolor(theme, "fg", "#e6e6e6")
        dim = _qcolor(theme, "dim", "#6f6f6f")
        accent = _qcolor(theme, "accent", "#d4b95e")
        bg_alt = _qcolor(theme, "bg_alt", "#141414")
        fm = QFontMetrics(self.font())
        modern = getattr(theme, "aesthetic", "") == "modern"
        radius = theming.effective_radius_px(theme)
        hovered = self.underMouse()
        t = self._hover_t if modern else 0.0

        # modern hover: a surface fades in under the whole row (brutalist
        # keeps its accent halo around the thumbnail, drawn after the art).
        if modern and t > 0.0:
            fill = _qcolor(theme, "surface_2", "#17ffffff")
            fill.setAlphaF(fill.alphaF() * min(1.0, t))
            p.setPen(Qt.NoPen)
            p.setBrush(fill)
            p.drawRoundedRect(QRectF(self.rect()), radius, radius)

        x = 0
        # Rank + trend prefix (charts).
        if self._rank:
            rank_w = fm.horizontalAdvance("00") + 6
            rank_rect = QRect(0, 0, rank_w, self.height())
            rank = str(self._rank)
            p.setPen(legibility.text_ink(
                p, dim, rank_rect, Qt.AlignVCenter | Qt.AlignRight, rank))
            p.drawText(rank_rect, Qt.AlignVCenter | Qt.AlignRight, rank)
            glyph, color = {
                "up": ("↑", accent),
                "down": ("↓", dim),
                "new": ("•", accent),
            }.get(self._trend, ("—", dim))
            trend_rect = QRect(rank_w + 2, 0, 12, self.height())
            p.setPen(legibility.text_ink(
                p, color, trend_rect, Qt.AlignVCenter | Qt.AlignLeft, glyph))
            p.drawText(trend_rect, Qt.AlignVCenter | Qt.AlignLeft, glyph)
            x = rank_w + 16

        thumb_y = (self.height() - self._thumb_px) // 2
        thumb_rect = QRect(x, thumb_y, self._thumb_px, self._thumb_px)
        dpr = self.devicePixelRatioF()
        # the cover with its corners already cut: one blit, no clip path
        resting = art_cache.cache().rounded(
            self._thumb_url, self._thumb_px, self._thumb_px, dpr,
            float(radius)) if self._thumb_url and radius > 0 else None
        pix = resting if resting is not None else (art_cache.cache().scaled(
            self._thumb_url, self._thumb_px, self._thumb_px,
            dpr) if self._thumb_url else None)
        clip = QPainterPath()
        if resting is None:
            clip.addRoundedRect(QRectF(thumb_rect), radius, radius)
        if resting is not None:
            p.drawPixmap(thumb_rect, resting)
        elif pix is None:
            if modern:
                p.setPen(Qt.NoPen)
                p.setBrush(_qcolor(theme, "surface_1", "#0dffffff"))
                p.drawPath(clip)
                p.setPen(_qcolor(theme, "outline", "#1affffff"))
                p.setBrush(Qt.NoBrush)
                p.drawPath(clip)
            else:
                p.fillRect(thumb_rect, bg_alt)
                p.setPen(dim)
                p.drawRect(thumb_rect.adjusted(0, 0, -1, -1))
        else:
            if radius > 0:
                p.setClipPath(clip)
                p.drawPixmap(thumb_rect, pix)
                p.setClipping(False)
            else:
                p.drawPixmap(thumb_rect, pix)
        if hovered and not modern:
            p.setPen(accent)
            p.setBrush(Qt.NoBrush)
            p.drawRect(thumb_rect.adjusted(-1, -1, 0, 0))
        if modern and t > 0.0:
            # A play badge centred on the thumb: these rows always play.
            d = self._thumb_px * 0.55
            p.save()
            p.setOpacity(min(1.0, t))
            p.setPen(Qt.NoPen)
            p.setBrush(fg)
            cx, cy = thumb_rect.center().x() + 0.5, thumb_rect.center().y() + 0.5
            p.drawEllipse(QRectF(cx - d / 2, cy - d / 2, d, d))
            tri = QPainterPath()
            s = d * 0.36
            tri.moveTo(cx - s * 0.42, cy - s * 0.5)
            tri.lineTo(cx + s * 0.58, cy)
            tri.lineTo(cx - s * 0.42, cy + s * 0.5)
            tri.closeSubpath()
            p.setBrush(_qcolor(theme, "bg", "#000000"))
            p.drawPath(tri)
            p.restore()

        text_x = thumb_rect.right() + 8
        text_w = self.width() - text_x - 2
        key = (text_w, id(theme))
        lines = self._lines
        if lines is None or lines[0] != key:
            lines = (key,
                     fm.elidedText(theming.styled_case(self._title, theme),
                                   Qt.ElideRight, text_w),
                     fm.elidedText(theming.styled_case(self._subtitle, theme),
                                   Qt.ElideRight, text_w))
            self._lines = lines
        title, sub = lines[1], lines[2]
        line_h = fm.height()
        top = (self.height() - 2 * line_h) // 2
        flags = Qt.AlignVCenter | Qt.AlignLeft
        title_rect = QRect(text_x, top, text_w, line_h)
        sub_rect = QRect(text_x, top + line_h, text_w, line_h)
        p.setPen(legibility.text_ink(p, fg, title_rect, flags, title))
        p.drawText(title_rect, flags, title)
        p.setPen(legibility.text_ink(p, dim, sub_rect, flags, sub))
        p.drawText(sub_rect, flags, sub)


# ---------- shelf header ----------


class ShelfHeader(QWidget):
    """What sits over a shelf: its title, a dim line on why it's here
    (``note``, optional), and [play all] when the shelf is songs
    (``tracks``). With neither it is the plain Heading it replaced."""

    play_all = Signal(list)         # the shelf's Tracks
    TOP_AIR = 14

    def __init__(self, title: str, *, tracks: list | None = None,
                 note="", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .. import scale as _scale
        self._tracks = list(tracks or [])
        # Heading picks its own face: the title size in modern, the dim
        # dash rule in brutalist
        self.heading = Heading(title)
        self.note = None
        self.play_btn = None

        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(_scale.px(1))
        text.addWidget(self.heading)
        if note:
            # ``note`` is tide's words: a string, or (text, *names) with
            # the names filled in as written (theming.phrase)
            words, names = (note, ()) if isinstance(note, str) else (note[0], note[1:])
            self.note = theming.say(QLabel(), words, *names)
            self.note.setProperty("class", "dim")
            self.note.setTextFormat(Qt.PlainText)
            self.note.setWordWrap(True)
            text.addWidget(self.note)

        row = QHBoxLayout(self)
        self._row = row
        # the air between two shelves lives here, over the title
        row.setContentsMargins(0, _scale.px(self.TOP_AIR), 0, 0)
        row.setSpacing(_scale.px(8))
        row.addLayout(text, stretch=1)
        if self._tracks:
            self.play_btn = BracketButton("play all")
            self.play_btn.setRole("pill")
            theming.say(self.play_btn, "play these {} songs",
                        len(self._tracks), setter="setToolTip")
            self.play_btn.clicked.connect(
                lambda: self.play_all.emit(list(self._tracks)))
            row.addWidget(self.play_btn, alignment=Qt.AlignBottom)

    def add_tail(self, widget: QWidget) -> None:
        """Put ``widget`` at the right end of the row (a shelf's arrows)."""
        self._row.addWidget(widget, alignment=Qt.AlignBottom)


# ---------- patterns ----------


class TapGrid(QScrollArea):
    """Quick-picks: 4-row columns of compact rows, paged sideways. The
    columns are sized so a whole number of them fills the width; the rest
    run past the right edge. ``arrows()`` gives the ‹ › pair for the
    shelf's header, each press one page, landing on a column. There is no
    scrollbar: in the modern looks a thin bar under the rows read as a
    divider, not a scroller. A sideways wheel or swipe still scrolls."""

    item_activated = Signal(object)
    ROWS = 4
    MIN_COL = CompactTrackRow.WIDTH
    MAX_COL = 380

    def __init__(self, items: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .. import scale as _scale
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.NoFrame)
        self._arrows: QWidget | None = None
        self.prev_btn: BracketButton | None = None
        self.next_btn: BracketButton | None = None
        self.grid = ResponsiveGrid(
            min_tile=_scale.px(self.MIN_COL), max_tile=_scale.px(self.MAX_COL),
            gap=_scale.px(14), row_gap=_scale.px(4), rows=self.ROWS)
        for it in items:
            row = CompactTrackRow(it.title, it.subtitle, it.thumbnail, it)
            row.clicked.connect(self.item_activated.emit)
            self.grid.add(row)
        self.setWidget(self.grid)
        self.setFixedHeight(self.block_height())
        from .. import smooth_scroll
        smooth_scroll.install(self)
        bar = self.horizontalScrollBar()
        bar.rangeChanged.connect(self._sync_arrows)
        bar.valueChanged.connect(self._sync_arrows)

    @classmethod
    def block_height(cls) -> int:
        """How tall a tap grid is, whatever is in it."""
        from .. import scale as _scale
        return (cls.ROWS * _scale.px(CompactTrackRow.HEIGHT)
                + (cls.ROWS - 1) * _scale.px(4) + _scale.px(4))

    def resizeEvent(self, ev) -> None:
        super().resizeEvent(ev)
        self.grid.set_avail_width(self.viewport().width())

    # -- paging --

    def arrows(self) -> QWidget:
        """The ‹ › pair (``[<] [>]`` in brutalist), made once. Hidden while
        everything fits; each end's arrow greys out when you're there."""
        if self._arrows is None:
            from .. import scale as _scale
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
            self._sync_arrows()
        return self._arrows

    def _pitch(self) -> int:
        from .. import scale as _scale
        return max(1, self.grid.tile_width() + _scale.px(14))

    def page(self, way: int) -> None:
        """One page left (-1) or right (+1), landing on a column's edge."""
        from .. import smooth_scroll
        bar = self.horizontalScrollBar()
        pitch = self._pitch()
        per_page = max(1, self.grid.columns())
        glide = smooth_scroll.install(self)
        here = glide.target(horizontal=True)
        col = round(here / pitch) + way * per_page
        want = min(bar.maximum(), max(bar.minimum(), col * pitch))
        glide.glide_to(x=want)

    def _sync_arrows(self, *_args) -> None:
        if self._arrows is None:
            return
        bar = self.horizontalScrollBar()
        self._arrows.setVisible(bar.maximum() > bar.minimum())
        self.prev_btn.setEnabled(bar.value() > bar.minimum())
        self.next_btn.setEnabled(bar.value() < bar.maximum())


class DenseGrid(ResponsiveGrid):
    """Listen-again: small square tiles filling the width, wrapping as
    needed. Fourteen at most, so a wide window gets one long row and a
    narrow one gets a few short ones."""

    item_activated = Signal(object)
    MAX_ITEMS = 14
    THUMB = 84
    MAX_THUMB = 180     # eight tiles still fill a wide page in one row

    def __init__(self, items: list, parent: QWidget | None = None) -> None:
        from .. import scale as _scale
        margin = 2 * _scale.px(Card.MARGIN)
        super().__init__(min_tile=_scale.px(self.THUMB) + margin,
                         max_tile=_scale.px(self.MAX_THUMB) + margin,
                         gap=_scale.px(4), parent=parent)
        for it in items[: self.MAX_ITEMS]:
            c = Card(it.title, it.subtitle, it.thumbnail, it,
                     circular=(it.kind == "artist"), thumb_px=self.THUMB)
            c.clicked.connect(self.item_activated.emit)
            self.add(c)


class Mosaic(ResponsiveGrid):
    """One featured 2×2 tile + up to sixteen 1×1s, on a grid whose small
    tiles fill the width. Always two rows: a wide page shows more of the
    small tiles, a narrow one fewer (the rest are hidden, not wrapped).
    ``seed`` picks the featured item, so the arrangement reshuffles with
    the daily seed instead of always crowning items[0]."""

    item_activated = Signal(object)
    SMALL = 108
    MAX_SMALL = 160
    MAX_REST = 16

    def __init__(self, items: list, seed: int = 0,
                 parent: QWidget | None = None) -> None:
        from .. import scale as _scale
        import math
        margin = 2 * _scale.px(Card.MARGIN)
        featured_idx = seed % len(items) if items else 0
        rest = [it for i, it in enumerate(items) if i != featured_idx][:self.MAX_REST]
        # The shape is the point: two rows, the feature on the left, the
        # rest split evenly beside it. So at most 2 + half-the-rest columns,
        # and no row balancing (it would count the feature as two cells).
        super().__init__(min_tile=_scale.px(self.SMALL) + margin,
                         max_tile=_scale.px(self.MAX_SMALL) + margin,
                         gap=_scale.px(4), balance=False,
                         max_columns=2 + max(1, math.ceil(len(rest) / 2)),
                         max_rows=2, parent=parent)
        if not items:
            return
        featured = items[featured_idx]
        big = Card(featured.title, featured.subtitle, featured.thumbnail,
                   featured, circular=(featured.kind == "artist"),
                   thumb_px=self.SMALL)
        big.clicked.connect(self.item_activated.emit)
        self.add(big, span=2)
        for it in rest:
            c = Card(it.title, it.subtitle, it.thumbnail, it,
                     circular=(it.kind == "artist"), thumb_px=self.SMALL)
            c.clicked.connect(self.item_activated.emit)
            self.add(c)


def circle_row(items: list, on_activate) -> ShelfRow:
    """Artists as circular cards in the classic horizontal strip."""
    row = ShelfRow()
    for it in items:
        c = Card(it.title, it.subtitle, it.thumbnail, it, circular=True)
        c.clicked.connect(on_activate)
        row.add_card(c)
    row.end_with_stretch()
    return row


def shelf_row(items: list, on_activate) -> ShelfRow:
    """The v1.4 look — the fallback pattern and the whole page in
    "plain shelves" mode."""
    row = ShelfRow()
    for it in items:
        c = Card(it.title, it.subtitle, it.thumbnail, it,
                 circular=(it.kind == "artist"))
        c.clicked.connect(on_activate)
        row.add_card(c)
    row.end_with_stretch()
    return row


class RankedList(ResponsiveGrid):
    """Chart rows in two balanced columns: 1–5 left, 6–10 right. The
    columns share the width up to a comfortable line length."""

    item_activated = Signal(object)
    PER_COLUMN = 5
    MAX_COL = 480

    def __init__(self, entries: list, parent: QWidget | None = None) -> None:
        from .. import scale as _scale
        super().__init__(min_tile=_scale.px(CompactTrackRow.WIDTH),
                         max_tile=_scale.px(self.MAX_COL),
                         gap=_scale.px(24), row_gap=_scale.px(2),
                         rows=self.PER_COLUMN, parent=parent)
        for e in entries[: self.PER_COLUMN * 2]:
            it = e.item
            row = CompactTrackRow(it.title, it.subtitle, it.thumbnail, it,
                                  rank=e.rank, trend=e.trend)
            row.clicked.connect(self.item_activated.emit)
            self.add(row)


class ChartsBand(QWidget):
    """top songs and the charts artists as one band: side by side once
    both fit at two columns each, stacked under each other below that.
    On their own, either one capped its rows at MAX_COL and left the
    right third of a wide page empty.

    The two lists come from different workers; each lands in its own
    half (``slot`` = "top_songs" | "charts_artists"), always top songs on
    the left, whichever answers first."""

    ORDER = ("top_songs", "charts_artists")
    SPACING = 32

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from PySide6.QtWidgets import QBoxLayout
        self._box = QBoxLayout(QBoxLayout.TopToBottom, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.setSpacing(12)
        self._halves: dict[str, QWidget] = {}
        self._wide = False

    def set_list(self, slot: str, title: str, ranked: QWidget) -> None:
        from .. import scale as _scale
        from ..headings import Heading
        old = self._halves.pop(slot, None)
        if old is not None:
            self._box.removeWidget(old)
            old.deleteLater()
        half = QWidget()
        col = QVBoxLayout(half)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(_scale.px(10))
        heading = Heading(title)
        heading.setProperty("class", "dim")
        col.addWidget(heading)
        col.addWidget(ranked)
        col.addStretch(1)
        half.heading = heading          # type: ignore[attr-defined]
        half.ranked = ranked            # type: ignore[attr-defined]
        rank = self.ORDER.index(slot) if slot in self.ORDER else len(self.ORDER)
        index = sum(1 for s in self._halves
                    if (self.ORDER.index(s) if s in self.ORDER else 99) < rank)
        self._box.insertWidget(index, half, 1)
        self._halves[slot] = half
        self._reflow(force=True)

    def halves(self) -> list[QWidget]:
        return [self._box.itemAt(i).widget() for i in range(self._box.count())]

    def side_by_side(self) -> bool:
        return self._wide

    def _min_wide(self) -> int:
        """Both lists at two columns of the narrowest row, plus the gutter."""
        from .. import scale as _scale
        one = 2 * _scale.px(CompactTrackRow.WIDTH) + _scale.px(24)
        return 2 * one + _scale.px(self.SPACING)

    def _reflow(self, force: bool = False) -> None:
        from PySide6.QtWidgets import QBoxLayout
        from .. import scale as _scale
        wide = len(self._halves) > 1 and self.width() >= self._min_wide()
        if wide == self._wide and not force:
            return
        self._wide = wide
        self._box.setDirection(QBoxLayout.LeftToRight if wide
                               else QBoxLayout.TopToBottom)
        self._box.setSpacing(_scale.px(self.SPACING) if wide else 12)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._reflow()


class ChipRow(QWidget):
    """Moods & genres pills, wrapping to the width. Emits the MoodCategory."""

    chip_activated = Signal(object)

    def __init__(self, categories: list, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        from .. import scale as _scale
        flow = FlowLayout(self, h_gap=_scale.px(4), v_gap=_scale.px(4))
        self.chips: list[BracketButton] = []
        for cat in categories:
            btn = BracketButton(cat.title)
            btn.clicked.connect(lambda _=False, c=cat:
                                self.chip_activated.emit(c))
            flow.addWidget(btn)
            self.chips.append(btn)


class RecentStrip(QWidget):
    """Covers of what you played lately, in rows of small squares (two
    unless ``rows`` says), as many as the width holds (view.recently_played
    picks them, one per cover). Click a cover to play that song; hover
    for its name. The hero runs it one row across the page."""

    track_clicked = Signal(object)      # Track

    TILE = 52
    TILE_MODERN = 60
    ROWS = 2
    GAP = 6
    MAX_GAP = 18

    def __init__(self, tracks: list, parent: QWidget | None = None, *,
                 rows: int | None = None) -> None:
        super().__init__(parent)
        self._tracks = [t for t in tracks if getattr(t, "thumbnail", "")]
        self._theme = theming.manager().current_effective()
        # the hero (tide 4) wants one row across the page
        self.ROWS = int(rows) if rows else type(self).ROWS
        self._hover = -1
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setMinimumWidth(0)
        self._fit()
        art_cache.cache().image_loaded.connect(self._on_art)
        for t in self._tracks:
            art_cache.cache().request(t.thumbnail, None)
        theming.manager().theme_changed.connect(self._on_theme)

    def tracks(self) -> list:
        return list(self._tracks)

    def _tile(self) -> int:
        from .. import scale as _scale
        modern = getattr(self._theme, "aesthetic", "") == "modern"
        return _scale.px(self.TILE_MODERN if modern else self.TILE)

    def _fit(self) -> None:
        from .. import scale as _scale
        self.setFixedHeight(self.ROWS * self._tile()
                            + (self.ROWS - 1) * _scale.px(self.GAP))

    def sizeHint(self):  # noqa: N802
        from PySide6.QtCore import QSize
        from .. import scale as _scale
        tile, gap = self._tile(), _scale.px(self.GAP)
        return QSize(6 * tile + 5 * gap, self.height())

    def cells(self) -> list[QRect]:
        """One rect per cover shown: rows filled left to right, newest
        first, columns spread to the full width once there are covers
        enough to fill it."""
        from .. import scale as _scale
        import math
        tile, gap = self._tile(), _scale.px(self.GAP)
        n = len(self._tracks)
        fit = max(0, (self.width() + gap) // (tile + gap))
        cols = min(fit, math.ceil(n / self.ROWS)) if n else 0
        if cols <= 0:
            return []
        step = tile + gap
        if cols == fit and cols > 1:
            spread = (self.width() - cols * tile) / (cols - 1)
            step = tile + min(spread, _scale.px(self.MAX_GAP))
        out = []
        for i in range(min(n, cols * self.ROWS)):
            r, c = divmod(i, cols)
            out.append(QRect(round(c * step), r * (tile + gap), tile, tile))
        return out

    def _index_at(self, pos) -> int:
        for i, rect in enumerate(self.cells()):
            if rect.contains(pos):
                return i
        return -1

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self._fit()
        self.update()

    def _on_art(self, url: str, _img) -> None:
        if any(t.thumbnail == url for t in self._tracks):
            self.update()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        i = self._index_at(ev.position().toPoint())
        if i != self._hover:
            self._hover = i
            self.update()
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev) -> None:  # noqa: N802
        self._hover = -1
        self.update()
        super().leaveEvent(ev)

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if ev.button() == Qt.LeftButton:
            i = self._index_at(ev.position().toPoint())
            if i >= 0:
                self.track_clicked.emit(self._tracks[i])
                ev.accept()
                return
        super().mousePressEvent(ev)

    def event(self, ev) -> bool:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QToolTip
        if ev.type() == QEvent.ToolTip:
            i = self._index_at(ev.pos())
            if i >= 0:
                t = self._tracks[i]
                text = f"{t.artists} — {t.title}" if t.artists else t.title
                QToolTip.showText(ev.globalPos(), text, self)
            else:
                QToolTip.hideText()
            return True
        return super().event(ev)

    def paintEvent(self, _ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        theme = self._theme
        modern = getattr(theme, "aesthetic", "") == "modern"
        radius = theming.effective_radius_px(theme)
        accent = _qcolor(theme, "accent", "#d4b95e")
        dpr = self.devicePixelRatioF()
        for i, rect in enumerate(self.cells()):
            t = self._tracks[i]
            path = QPainterPath()
            path.addRoundedRect(QRectF(rect), radius, radius)
            pix = art_cache.cache().scaled(t.thumbnail, rect.width(),
                                           rect.height(), dpr)
            if pix is None:
                p.setPen(Qt.NoPen)
                p.setBrush(_qcolor(theme, "surface_1", "#0dffffff") if modern
                           else _qcolor(theme, "bg_alt", "#141414"))
                p.drawPath(path)
            else:
                # Centre-crop: video thumbnails are 16:9, covers square.
                side = min(pix.width(), pix.height())
                src = QRectF((pix.width() - side) / 2, (pix.height() - side) / 2,
                             side, side)
                p.save()
                if radius > 0:
                    p.setClipPath(path)
                p.drawPixmap(QRectF(rect), pix, src)
                p.restore()
            if i == self._hover:
                p.setBrush(Qt.NoBrush)
                if modern:
                    pen = QColor(_qcolor(theme, "fg", "#e6e6e6"))
                    pen.setAlphaF(0.85)
                    p.setPen(pen)
                    p.drawRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5),
                                      radius, radius)
                else:
                    p.setPen(accent)
                    p.drawRect(rect.adjusted(-1, -1, 0, 0))
        p.end()


# The hero lives in its own module now (tide 4); home and the tests reach
# it here as they always did.
from .hero import Hero, NowState, fmt_minutes as _fmt_minutes  # noqa: E402,F401
