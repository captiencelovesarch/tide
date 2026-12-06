"""Section headings.

``line_heading`` is the one builder for the ``── heading ────────`` rule
that was copy-pasted across eight views. The dash comes from the glyph
registry so a glyph pack can restyle it; casing rides
``theming.styled_case``.

``Heading`` is the label that wears it. brutalist: the rule, dim, body
size, exactly the string ``line_heading`` builds. modern: the bare label
at the title size (``QLabel.title`` in the base sheet), in the foreground
colour — a heading, not a divider. It re-renders itself on theme change,
so a view that used to rebuild its heading text on every theme signal can
just call ``set_label`` when the words change.

A heading can carry a detail: a count, "loading…", whose list it is.
modern draws it after the title at body size in the theme's dim colour;
brutalist puts it inside the rule two spaces after the title. No glyph
between them either way.
"""
from __future__ import annotations

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from .. import glyphs, theming


# room between a modern heading's title and its detail, in ems of the
# detail's font
_DETAIL_GAP_EM = 0.6


def _detail_tuple(detail) -> tuple:
    """``"loading…"`` or ``("{} songs", 12)`` as ``(words, *names)``."""
    if not detail:
        return ()
    if isinstance(detail, tuple):
        return detail
    return (str(detail),)


def line_heading(label: str, total: int = 60, *, theme=None,
                 dash: str = "", names: tuple = (), detail=()) -> str:
    """Render ``label`` as a section rule: ``── label ────────``.

    ``total`` is the target width in chars; the rule never drops below
    four dashes. ``theme`` / ``dash`` are the PREVIEW escape (the
    chooser's personality panes): the live case override and glyph-pack
    dash are per-personality user state, so a preview reading them would
    dress one personality's pitch in the other's customizations —
    ``theme`` takes casing from that theme's typography (never the
    override); ``dash`` names the rule character. Defaults = live layers.
    """
    dash = dash or glyphs.glyph("heading_dash")
    # ``names`` fill the label's {} as written (theming.phrase): a title
    # or an artist in a heading isn't tide's to re-case
    styled = (theming.phrase(label, *names, theme=theme, allow_override=False)
              if theme is not None else theming.phrase(label, *names))
    detail = _detail_tuple(detail)
    if detail:
        styled += "  " + (theming.phrase(*detail, theme=theme,
                                         allow_override=False)
                          if theme is not None else theming.phrase(*detail))
    line = dash * max(4, total - len(styled) - 6)
    return f"{dash}{dash} {styled} {line}"


class Heading(QLabel):
    """A section heading that renders per aesthetic. See module doc."""

    def __init__(self, label: str = "", total: int = 60,
                 parent: QWidget | None = None, *, names: tuple = (),
                 detail=()) -> None:
        super().__init__(parent)
        self._label = str(label)
        # what fills the label's {}: names and titles, shown as written.
        # Heading("{}", names=(album.title,), detail="loading…")
        self._names = tuple(names)
        # after the title: words, or (words, *names) like the label
        self._detail = _detail_tuple(detail)
        self._detail_text = ""
        self._total = int(total)
        self._class = ""
        self.setTextFormat(Qt.PlainText)
        self._apply(theming.manager().current_effective())
        theming.manager().theme_changed.connect(self._apply)

    def set_label(self, label: str, *names, detail=()) -> None:
        """New words. ``names`` fill the label's {} and are shown as
        written: ``set_label("{}", playlist.title, detail="loading…")``.
        ``detail`` follows the title, dimmer: ``detail="12"`` or
        ``detail=("{} songs", n)``."""
        self._label = str(label)
        self._names = tuple(names)
        self._detail = _detail_tuple(detail)
        self._render()

    def label(self) -> str:
        """The heading as plain text, names filled in, detail after it."""
        text = self._label.format(*self._names) if self._names else self._label
        if self._detail:
            words, *names = self._detail
            text += "  " + (words.format(*names) if names else words)
        return text

    def detail_text(self) -> str:
        """The detail as shown (modern), or "" when there is none."""
        return self._detail_text

    def _modern(self) -> bool:
        return getattr(self._theme, "aesthetic", "") == "modern"

    def _apply(self, theme) -> None:
        self._theme = theme
        klass = "title" if self._modern() else "dim"
        if klass != self._class:
            self._class = klass
            self.setProperty("class", klass)
            st = self.style()
            st.unpolish(self)
            st.polish(self)
        if self._modern():
            from . import scale as _scale
            self.setContentsMargins(0, _scale.px(6), 0, 0)
        else:
            self.setContentsMargins(0, 0, 0, 0)
        self._render()

    def _render(self) -> None:
        if self._modern():
            title = theming.phrase(self._label, *self._names)
            self._detail_text = (theming.phrase(*self._detail)
                                 if self._detail else "")
            self.setText(title)
            self.setAccessibleName(f"{title} {self._detail_text}".strip())
            self.updateGeometry()
            self.update()
        else:
            self._detail_text = ""
            self.setText(line_heading(self._label, self._total,
                                      names=self._names, detail=self._detail))
            self.setAccessibleName("")

    # ---- the modern detail, drawn after the title ----

    def _detail_font(self) -> QFont:
        """The title's face at body size and weight."""
        font = QFont(self.font())
        body = QApplication.font()
        if body.pixelSize() > 0:
            font.setPixelSize(body.pixelSize())
        elif body.pointSizeF() > 0:
            font.setPointSizeF(body.pointSizeF())
        font.setWeight(QFont.Weight.Normal)
        return font

    def _detail_extra(self) -> int:
        if not self._detail_text:
            return 0
        fm = QFontMetrics(self._detail_font())
        gap = round(fm.height() * _DETAIL_GAP_EM)
        return gap + fm.horizontalAdvance(self._detail_text) + 2

    def sizeHint(self) -> QSize:
        size = super().sizeHint()
        return QSize(size.width() + self._detail_extra(), size.height())

    def minimumSizeHint(self) -> QSize:
        size = super().minimumSizeHint()
        return QSize(size.width() + self._detail_extra(), size.height())

    def _dim(self) -> QColor:
        theme = getattr(self, "_theme", None)
        token = theme.token("dim") if theme is not None else ""
        color = QColor(token) if token else QColor()
        if not color.isValid():
            color = QColor(self.palette().color(self.foregroundRole()))
            color.setAlpha(150)
        return color

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._detail_text:
            return
        cr = self.contentsRect()
        m = self.margin()
        cr.adjust(m, m, -m, -m)
        fm = self.fontMetrics()
        align = self.alignment()
        title_w = fm.horizontalAdvance(self.text())
        if align & Qt.AlignHCenter:
            x0 = cr.left() + (cr.width() - title_w - self._detail_extra()) // 2
        elif align & Qt.AlignRight:
            x0 = cr.right() - title_w - self._detail_extra()
        else:
            x0 = cr.left()
        if align & Qt.AlignTop:
            top = cr.top()
        elif align & Qt.AlignBottom:
            top = cr.bottom() - fm.height() + 1
        else:
            top = cr.top() + (cr.height() - fm.height()) // 2
        baseline = top + fm.ascent()
        small = self._detail_font()
        sfm = QFontMetrics(small)
        gap = round(sfm.height() * _DETAIL_GAP_EM)
        rect = QRect(x0 + title_w + gap, baseline - sfm.ascent(),
                     sfm.horizontalAdvance(self._detail_text) + 2, sfm.height())
        pal = QPalette(self.palette())
        pal.setColor(QPalette.ColorRole.WindowText, self._dim())
        painter = QPainter(self)
        painter.setFont(small)
        # through the style, so the readable-text proxy can move its ink
        self.style().drawItemText(painter, rect,
                                  int(Qt.AlignLeft | Qt.AlignTop), pal,
                                  self.isEnabled(), self._detail_text,
                                  QPalette.ColorRole.WindowText)
        painter.end()
