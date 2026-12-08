"""Theme-aware custom widgets.

Everything subscribes to ThemeManager.theme_changed so a runtime theme swap
re-paints without a restart. Pure-QSS widgets get their styling from the
stylesheet directly; the custom-painted ones (MonoProgress, AlbumArt) read
tokens and repaint here.
"""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QByteArray, QEvent, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor, QFont, QFontMetrics, QFontMetricsF, QIcon, QImage, QPainter,
    QPainterPath, QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QLabel, QPushButton, QSizePolicy, QWidget

from .. import theming
from . import legibility, marquee
from .marquee import Marquee


def _color(theme, name: str, default: str) -> QColor:
    return QColor(theme.token(name, default)) if theme else QColor(default)


def paint_popover_panel(widget: QWidget, theme) -> None:
    """Paint an opaque, rounded panel with a hairline for a translucent
    top-level popover. A stylesheet ``background`` on a QFrame under
    ``WA_TranslucentBackground`` never reaches the window buffer (the
    speed and fx popovers floated as bare controls over the backdrop),
    so the spring faces paint their own."""
    from .. import material
    fill, line = material.panel_colors(theme)
    radius = float(theming.effective_radius_px(theme))
    p = QPainter(widget)
    p.setRenderHint(QPainter.Antialiasing, True)
    rect = QRectF(widget.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
    p.setPen(QPen(line, 1.0))
    p.setBrush(fill)
    p.drawRoundedRect(rect, radius, radius)
    p.end()


# Rendered SVG pixmaps by (svg text, ink, px). Every modern BracketButton
# re-resolves its icon on each theme_changed, and the adaptive driver emits
# that per track — without this each emission would re-rasterize ~100 SVGs
# twice (normal + disabled). Bounded: a theme flip with a new fg adds one
# entry per icon, so a few hundred covers a long session.
_SVG_PIX_CACHE: dict[tuple[str, str, int], QPixmap] = {}
_SVG_PIX_CACHE_MAX = 512


class BracketButton(QPushButton):
    """Text button rendered like `[play]` — in brutalist. In modern the
    same widget wears a bare label on a translucent surface, or an SVG
    icon when the action has one, styled by the base sheet instead of
    inline (see ``_base.qss``, "BracketButton, the modern face").

    brutalist honors the theme's control_style:
      - "bracket"  -> "[label]"
      - "glyph"    -> uses `glyph` (e.g. "▶") if supplied, else label
      - "icon"     -> falls back to label

    modern ignores control_style. Its face is decided per button:
      - an explicit icon key (``setIconKey``) or a glyph the registry
        knows (``glyphs.key_for``) that has an SVG → that icon
      - a glyph the user retyped in the glyph editor → the glyph text,
        never an icon (the override is the user's face for that button)
      - otherwise the bare label

    ``role`` shapes it: "pill" (text, the default), "icon" (icon only),
    "transport" (the strip's play row), "row" (the nav rail). Auto when
    unset: icon-only for a key-derived icon, pill otherwise. ``primary``
    marks the play button; ``current`` the rail's active view.
    """

    # Icon pixel sizes before ui-scale, by role / size hint. Every
    # transport size sits under PRIMARY_ICON_PX so play stays the biggest
    # thing in the row whichever variant a layout picked.
    _ICON_PX = {"icon": 18, "pill": 16, "row": 18, "transport": 20,
                "large": 24, "compact": 16}
    # Subclasses (LargeButton / CompactButton / IconButton) pin these.
    ICON_SIZE_HINT: str = ""
    DEFAULT_ROLE: str = ""

    def __init__(self, label: str, glyph: str | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._label = label
        self._glyph = glyph
        # Latched "mode is on" look (shuffle / repeat): accent text while
        # set. Purely visual — callers own the actual mode state.
        self._active_state = False
        # Optional decorative icon glyph rendered before the label (e.g. a
        # nav-rail icon set). Distinct from ``_glyph`` which REPLACES the
        # label when the theme's control_style is "glyph".
        self._icon: str | None = None
        # Optional SVG body for an image icon. When set, takes precedence
        # over ``_icon`` and renders via QPushButton's native QIcon slot
        # using the active theme's fg color (substituted for the SVG's
        # ``currentColor`` token).
        self._svg_text: str | None = None
        # modern-only: an icon looked up by key in icons/svg (brutalist
        # ignores it and keeps its text face).
        self._icon_key: str | None = None
        self._role: str = ""
        self._role_applied: str = ""
        self._primary = False
        self._current = False
        self._muted = False
        self._auto_tooltip = False
        # True while the modern face has a key-derived SVG in the native
        # icon slot, so a flip back to brutalist knows to clear it.
        self._modern_icon = False
        # True while the modern row role has widened the size policy.
        self._row_expanded = False
        # modern: show the glyph as text even when an icon exists (the
        # "bracket" transport variant keeps its typed faces).
        self._prefer_text = False
        # Collapsed rail: icon only, label in the tooltip.
        self._label_hidden = False
        # The SVG in the icon slot as (svg, theme ink, px), and the ink it
        # is actually drawn in right now: legibility can move the latter
        # when the backdrop behind the button would swallow the icon.
        self._icon_spec: tuple[str, str, int] | None = None
        self._icon_shown: str = ""
        # The bar's per-control size step (2.3, ui/bar_config.py): scales
        # the icon, the text and the play circle. 1.0 = as designed.
        self._size_factor = 1.0
        self.setFlat(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._apply_theme(theming.manager().current_effective())
        theming.manager().theme_changed.connect(self._apply_theme)

    def setLabel(self, label: str) -> None:
        self._label = label
        self._update_text()

    def setVerbatim(self, on: bool) -> None:
        """The label isn't tide's own words (a name, a title): show it as
        written instead of giving it sentence case under "normal"."""
        self._verbatim = bool(on)
        self._update_text()

    def _say(self, text: str) -> str:
        """A label in the case in force (theming.phrase): tide's words
        get sentence case under "normal", a verbatim label is left be."""
        if not text:
            return text
        if getattr(self, "_verbatim", False):
            return theming.styled_case(text, getattr(self, "_theme", None))
        return theming.phrase(text, theme=getattr(self, "_theme", None))

    def setGlyph(self, glyph: str | None) -> None:
        self._glyph = glyph
        self._update_text()

    def setActiveState(self, on: bool, *, modern_only: bool = False) -> None:
        """Latch/unlatch the accent "mode on" look. QSS reads it via the
        ``activeState`` dynamic property; repolish makes the change land
        immediately instead of on the next style event.

        ``modern_only``: the latch shows in modern themes alone and is
        dropped (and picked up again) as the theme flips. The like button:
        modern says "liked" with the accent, the way it says shuffle is
        on; brutalist says it with the glyph, as it always did."""
        self._active_wish = bool(on)
        self._active_modern_only = bool(modern_only)
        self._sync_active()

    def _sync_active(self) -> None:
        on = bool(getattr(self, "_active_wish", False)) and (
            not getattr(self, "_active_modern_only", False) or self._modern())
        if on == self._active_state:
            return
        self._active_state = on
        self.setProperty("activeState", on)
        self._repolish()
        if self._modern():
            self._update_text()     # icon ink follows the state
        self.update()

    def activeState(self) -> bool:
        return self._active_state

    # ----- modern-only shape controls (no-ops for brutalist's face) -----

    def setIconKey(self, key: str | None) -> None:
        """Name an SVG in icons/svg for the modern face. brutalist keeps
        its text. Pass None to fall back to the glyph / label."""
        self._icon_key = key or None
        self._update_text()

    def iconKey(self) -> str | None:
        return self._icon_key

    def setRole(self, role: str) -> None:
        """Force a shape: "pill" / "icon" / "transport" / "row". Empty
        string returns to automatic."""
        self._role = str(role or "")
        self._update_text()

    def role(self) -> str:
        return self._role_applied

    def setPrimary(self, on: bool) -> None:
        """The play button's filled circle (modern)."""
        on = bool(on)
        if on == self._primary:
            return
        self._primary = on
        self.setProperty("primary", on)
        self._repolish()
        self._update_text()

    def setCta(self, on: bool) -> None:
        """The one thing to press in a group (modern): a filled pill in
        the foreground colour, its text and icon in the background's.
        brutalist keeps its brackets."""
        on = bool(on)
        if on == getattr(self, "_cta", False):
            return
        self._cta = on
        self.setProperty("cta", on)
        self._repolish()
        self._update_text()

    def setCurrent(self, on: bool) -> None:
        """The rail's active view (modern: surface + accent)."""
        on = bool(on)
        if on == self._current:
            return
        self._current = on
        self.setProperty("current", on)
        self._repolish()
        self._update_text()

    def isCurrent(self) -> bool:
        return self._current

    def setPreferText(self, on: bool) -> None:
        """modern: keep the glyph as text instead of swapping in its icon."""
        on = bool(on)
        if on == self._prefer_text:
            return
        self._prefer_text = on
        self._update_text()

    def setLabelHidden(self, on: bool) -> None:
        """Icon-only face with the label as tooltip (the collapsed rail).
        modern: the icon role. brutalist: the glyph prefix alone, or
        nothing but the SVG."""
        on = bool(on)
        if on == self._label_hidden:
            return
        self._label_hidden = on
        self._update_text()

    def setMuted(self, on: bool) -> None:
        """Dim face for a control whose feature is off but clickable (the
        fx rack bypassed). Distinct from disabled: still takes input."""
        on = bool(on)
        if on == self._muted:
            return
        self._muted = on
        self.setProperty("muted", on)
        self._repolish()
        self._update_text()

    def _repolish(self) -> None:
        st = self.style()
        st.unpolish(self)
        st.polish(self)

    # ----- icons -----

    def setIcon(self, icon) -> None:  # type: ignore[override]
        """Polymorphic setter. Strings (or None) set the unicode glyph
        prefix; a QIcon takes the native Qt path. Most callers should use
        ``setIconGlyph`` / ``setSvgIcon`` directly — this exists so
        existing code calling ``btn.setIcon("X")`` keeps compiling."""
        if isinstance(icon, str) or icon is None:
            self.setIconGlyph(icon)
        else:
            super().setIcon(icon)

    def setIconGlyph(self, glyph: str | None) -> None:
        """Set a small unicode glyph rendered before the label. Pass
        ``None`` to remove. Clears any active SVG icon — the two modes
        don't coexist (one or the other, not both)."""
        self._icon = glyph
        if glyph is not None:
            self._svg_text = None
            super().setIcon(QIcon())
            self._icon_spec = None
        self._update_text()

    def setSvgIcon(self, svg_text: str | None) -> None:
        """Set an SVG-rendered image icon (recolored to match the active
        theme's fg). Pass ``None`` to remove. Clears any glyph prefix —
        the modes are mutually exclusive."""
        self._svg_text = svg_text
        if svg_text is not None:
            self._icon = None
        else:
            super().setIcon(QIcon())
            self._icon_spec = None
        self._update_text()

    def setSizeFactor(self, factor: float) -> None:
        """Scale the whole control (the bar's S / M / L). Re-runs the
        theme pass so every face — inline brutalist sheets, the modern
        base sheet, the variants' own sheets — picks it up."""
        factor = max(0.5, min(2.0, float(factor)))
        if abs(factor - self._size_factor) < 1e-6:
            return
        self._size_factor = factor
        self._apply_theme(getattr(self, "_theme", None)
                          or theming.manager().current_effective())
        self.updateGeometry()

    def sizeFactor(self) -> float:
        return self._size_factor

    def setStyleSheet(self, css: str) -> None:  # type: ignore[override]
        """Every face's sheet funnels through here so the size step lands
        on top of whichever one won (subclasses replace the base's)."""
        super().setStyleSheet((css or "") + self._size_css(css or ""))

    def _size_css(self, css: str) -> str:
        f = getattr(self, "_size_factor", 1.0)
        if abs(f - 1.0) < 1e-6:
            return ""
        import re as _re
        m = _re.search(r"font-size:\s*([0-9.]+)pt", css)
        if m:
            base_pt = float(m.group(1))
        else:
            from PySide6.QtWidgets import QApplication as _QA
            app = _QA.instance()
            base_pt = app.font().pointSizeF() if app is not None else 10.0
            if base_pt <= 0:
                base_pt = 10.0
        rule = f"font-size: {base_pt * f:.1f}pt;"
        if self._primary and self._modern():
            rule += f" border-radius: {self._primary_d() // 2}px;"
        return f" QPushButton#BracketButton {{ {rule} }}"

    def _primary_d(self) -> int:
        return int(round(self.primary_diameter() * getattr(self, "_size_factor", 1.0)))

    def _modern(self) -> bool:
        return getattr(self._theme, "aesthetic", "") == "modern"

    def _tok(self, name: str, default: str) -> str:
        theme = getattr(self, "_theme", None)
        return theme.token(name, default) if theme is not None else default

    # The primary (play) circle: icon + padding, one size for every
    # variant so the circle is a circle. ``theming._substitute`` derives
    # @radius_round from the same numbers — keep the two in step.
    PRIMARY_ICON_PX = 24
    PRIMARY_PAD_PX = 10

    @classmethod
    def primary_diameter(cls) -> int:
        from . import scale as _scale
        return _scale.px(cls.PRIMARY_ICON_PX) + 2 * _scale.px(cls.PRIMARY_PAD_PX)

    def _icon_px(self, role: str) -> int:
        from . import scale as _scale
        f = getattr(self, "_size_factor", 1.0)
        if self._primary:
            return int(round(_scale.px(self.PRIMARY_ICON_PX) * f))
        hint = type(self).ICON_SIZE_HINT
        base = self._ICON_PX.get(hint) or self._ICON_PX.get(role) or 18
        return int(round(_scale.px(base) * f))

    def _fit_primary(self) -> None:
        """Pin the primary button square so QSS's round radius fits; let
        it go again when the button stops being primary or leaves modern.
        Qt does not clamp a border-radius wider than the box, it just
        stops drawing it round, so the box has to match the radius."""
        if self._primary and self._modern():
            d = self._primary_d()
            if self.minimumSize() != QSize(d, d):
                self.setFixedSize(d, d)
        elif self.minimumSize() == self.maximumSize() and self.minimumWidth() > 0:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)

    def _render_svg(self, svg_text: str, ink: str, px: int) -> QPixmap | None:
        key = (svg_text, ink, px)
        hit = _SVG_PIX_CACHE.get(key)
        if hit is not None:
            return hit
        try:
            renderer = QSvgRenderer(QByteArray(
                svg_text.replace("currentColor", ink).encode("utf-8")))
        except Exception:
            return None
        pix = QPixmap(px, px)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        try:
            renderer.render(painter)
        finally:
            painter.end()
        if len(_SVG_PIX_CACHE) >= _SVG_PIX_CACHE_MAX:
            _SVG_PIX_CACHE.clear()
        _SVG_PIX_CACHE[key] = pix
        return pix

    def _refresh_svg_icon(self, svg_text: str | None = None, *,
                          ink: str | None = None, px: int | None = None) -> None:
        """Render ``svg_text`` (default: the explicit nav SVG) into the
        native icon slot. brutalist: fg ink at 16px, as it always was.
        modern passes ink / size for the role and gets a dim disabled
        state too, since ``color: @dim`` can't reach a pixmap."""
        svg_text = svg_text if svg_text is not None else self._svg_text
        if not svg_text:
            return
        if ink is None:
            ink = self._tok("fg", "#e6e6e6")
        if px is None:
            try:
                from . import scale as _scale
                px = _scale.px(16)
            except Exception:
                px = 16
        self._icon_spec = (svg_text, ink, px)
        self._set_svg_pixmaps(svg_text, ink, px)
        self.setIconSize(QSize(px, px))

    def _set_svg_pixmaps(self, svg_text: str, ink: str, px: int) -> None:
        pix = self._render_svg(svg_text, ink, px)
        if pix is None:
            return
        icon = QIcon(pix)
        if self._modern():
            dim = self._render_svg(svg_text, self._tok("dim", "#666"), px)
            if dim is not None:
                icon.addPixmap(dim, QIcon.Disabled)
        super().setIcon(icon)
        self._icon_shown = ink

    def _sync_icon_ink(self) -> None:
        """Redraw the SVG in an ink that reads on the backdrop behind the
        button, or back in the theme's ink once it reads again. Runs from
        paintEvent; the swap repaints once more and then settles."""
        spec = self._icon_spec
        if spec is None or not self._svg_live():
            return
        svg_text, base, px = spec
        want = base
        # modern's hover and press faces are translucent; brutalist fills
        # them, so the icon goes back to the ink drawn for the fill.
        on_fill = self._primary or (getattr(self, "_cta", False) and self._modern()) or (
            not self._modern() and (self.isDown() or self.underMouse()))
        if not on_fill and legibility.active():
            r = self.rect()
            if self.text():
                # Icon then label: probe the leading square.
                r = QRect(r.left(), r.top(), min(r.width(), r.height()), r.height())
            want = legibility.ink(self, QColor(base), r).name()
        shown = self._icon_shown
        if want == shown:
            return
        if want != base and shown != base and legibility.near(
                QColor(want), QColor(shown), 4):
            # Both moved: skip re-rendering for drift the eye can't see.
            return
        self._set_svg_pixmaps(svg_text, want, px)

    def _svg_live(self) -> bool:
        """Whether the native icon slot currently holds the spec'd SVG."""
        return bool(self._svg_text) or self._modern_icon

    def paintEvent(self, event) -> None:
        self._sync_icon_ink()
        super().paintEvent(event)

    def _apply_theme(self, theme) -> None:
        self._theme = theme
        # All styling lives in QSS for BracketButton, set as object name so
        # the stylesheet can target it precisely.
        self.setObjectName("BracketButton")
        if getattr(self, "_active_modern_only", False):
            self._sync_active()     # a modern-only latch follows the flip
        if self._modern():
            # The base sheet owns the face (role / primary / current rules).
            self.setStyleSheet("")
            self._update_text()
            self.update()
            return
        self._fit_primary()
        if self._row_expanded:
            self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            self._row_expanded = False
        if self._modern_icon:
            # Back from modern: drop the icon it put here (an explicit nav
            # SVG survives — re-rendered just below) and its tooltip.
            super().setIcon(QIcon())
            self._icon_spec = None
            self._modern_icon = False
            if self._auto_tooltip:
                self.setToolTip("")
                self._auto_tooltip = False
        # Re-render SVG icon (if any) against the new fg color so it tracks
        # theme + adaptive accent changes seamlessly.
        if self._svg_text:
            self._refresh_svg_icon()
        self._update_text()
        bg = theme.token("bg", "#000") if theme else "#000"
        fg = theme.token("fg", "#fff") if theme else "#fff"
        hover_bg = theme.token("sel_bg", fg) if theme else fg
        hover_fg = theme.token("sel_fg", bg) if theme else bg
        dim = theme.token("dim", "#666") if theme else "#666"
        accent = theme.token("accent", "#d4b95e") if theme else "#d4b95e"
        self.setStyleSheet(
            f"QPushButton#BracketButton {{"
            f"  background: transparent;"
            f"  color: {fg};"
            f"  border: none;"
            f"  padding: 4px 8px;"
            f"}}"
            f'QPushButton#BracketButton[activeState="true"] {{ color: {accent}; }}'
            f'QPushButton#BracketButton[current="true"] {{ color: {accent}; }}'
            f"QPushButton#BracketButton:hover {{"
            f"  background: {hover_bg};"
            f"  color: {hover_fg};"
            f"}}"
            f"QPushButton#BracketButton:disabled {{ color: {dim}; }}"
        )
        self.update()

    def _update_text(self) -> None:
        if self._modern():
            self._update_modern_face()
            return
        style = "bracket"
        if getattr(self, "_theme", None) is not None:
            style = str(self._theme.t("layout", "control_style", "bracket"))
        if style == "glyph" and self._glyph:
            base = self._glyph
        elif style == "icon":
            base = self._say(self._label)  # full icon-font mode lands when SVG icons ship
        else:
            base = f"[{self._say(self._label)}]"
        # Decorative icon prefix (nav icon set). Prepended to whatever the
        # style chose so it works in bracket / glyph / icon modes alike.
        if self._label_hidden and (self._icon or self._svg_text):
            # Collapsed rail: the glyph prefix alone, or just the SVG.
            self.setText(self._icon or "")
            if self._label and (self._auto_tooltip or not self.toolTip()):
                self.setToolTip(self._say(self._label))
                self._auto_tooltip = True
        elif self._icon:
            self.setText(f"{self._icon} {base}")
            if self._auto_tooltip:
                self.setToolTip("")
                self._auto_tooltip = False
        else:
            self.setText(base)
            if self._auto_tooltip:
                self.setToolTip("")
                self._auto_tooltip = False

    def _resolve_svg(self) -> tuple[str | None, bool]:
        """(svg text, key_derived). An explicit nav SVG wins; then the
        icon key; then a glyph the registry recognises. A glyph the user
        retyped resolves to no key (glyphs.key_for), so it stays text."""
        if self._svg_text:
            return self._svg_text, False
        if self._prefer_text:
            return None, False
        from .. import glyphs
        from . import nav_icons
        key = self._icon_key or glyphs.key_for(self._glyph or "")
        if key and not glyphs.is_overridden(key):
            svg = nav_icons.svg_text_for(key)
            if svg:
                return svg, True
        return None, False

    def _update_modern_face(self) -> None:
        from .. import glyphs
        svg, key_derived = self._resolve_svg()

        # Text candidate: a glyph without an icon shows as itself (bare); a
        # label shows bare. When the icon carries a glyph face that also
        # leads the label ("zzz 12m" behind a moon), drop that face.
        from_label = not (self._glyph and svg is None)
        base = self._label if from_label else self._glyph
        face_stripped = False
        if svg is not None and self._icon_key in glyphs.DEFAULT_PACK:
            face = glyphs.glyph(self._icon_key)
            if face and base.startswith(face):
                base = base[len(face):].strip()
                face_stripped = True
        if from_label and not face_stripped:
            base = self._say(base)      # tide's words, in the case in force

        role = self._role or type(self).DEFAULT_ROLE
        if not role:
            if svg is not None and key_derived:
                # Icon-only, unless a state suffix survived the face strip
                # (an armed sleep timer: moon + "12m").
                role = "pill" if (face_stripped and base) else "icon"
            else:
                role = "pill"
        if self._label_hidden and (svg is not None or self._icon):
            role = "icon"
        text_hidden = (svg is not None and role in ("icon", "transport")) or (
            self._label_hidden and self._icon is not None and svg is None)

        if svg is not None:
            if self._primary or getattr(self, "_cta", False):
                ink = self._tok("bg", "#000")
            elif self._active_state or self._current:
                ink = self._tok("accent", "#d4b95e")
            elif self._muted:
                ink = self._tok("dim", "#666")
            else:
                ink = self._tok("fg", "#e6e6e6")
            self._refresh_svg_icon(svg, ink=ink, px=self._icon_px(role))
            self._modern_icon = not self._svg_text
        else:
            super().setIcon(QIcon())
            self._icon_spec = None
            self._modern_icon = False

        if text_hidden and self._label_hidden and self._icon and svg is None:
            text = self._icon                      # the glyph alone
        elif text_hidden:
            text = ""
        else:
            text = f"{self._icon} {base}" if (self._icon and svg is None) else base
        self.setText(text)
        self._fit_primary()

        # Icon-only buttons keep their name for the tooltip, unless the
        # caller set a richer one (the strip's shortcut tips).
        if text_hidden and self._label and self._label != self._glyph:
            if not self.toolTip() or self._auto_tooltip:
                self.setToolTip(self._say(self._label))
                self._auto_tooltip = True
        elif self._auto_tooltip:
            self.setToolTip("")
            self._auto_tooltip = False

        # Rail rows fill the rail so the hover / current surface spans it.
        if role == "row" and not self._row_expanded:
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            self._row_expanded = True
        elif role != "row" and self._row_expanded:
            self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            self._row_expanded = False

        if role != self._role_applied:
            self._role_applied = role
            self.setProperty("role", role)
            self._repolish()


class Scrub:
    """Press, drag, release seeking for a progress bar (a mixin, listed
    before QWidget).

    The bars used to seek on the press and nothing else: a drag did
    nothing, so you could click to a spot but not scrub to one. Now the
    bar follows the pointer for as long as the button is down and seeks
    once, where it is let go. The song keeps playing meanwhile: seeking on
    every pixel of a drag makes the audio stutter.

    The host has ``_position`` / ``_duration`` / ``_enabled`` and the
    ``seek_requested`` signal, draws ``shown_position()`` instead of
    ``_position``, and asks ``_scrub_blocks(seconds)`` first thing in
    ``setPosition``. ``seek_span()`` (optional) says which part of the
    widget is the bar."""

    _scrub: float | None = None            # 0..1 while a drag is on
    _scrub_hold: tuple | None = None       # (where we seeked to, until when)

    def _scrub_frac(self, x: float) -> float:
        span = getattr(self, "seek_span", None)
        x0, w = span() if span is not None else (0, self.width())
        return max(0.0, min(1.0, (float(x) - x0) / w)) if w > 0 else 0.0

    def scrubbing(self) -> bool:
        return self._scrub is not None

    def shown_position(self) -> float:
        """What the bar draws: the pointer while dragging, else the song."""
        if self._scrub is not None:
            return self._scrub * self._duration
        return self._position

    def _scrub_blocks(self, seconds: float) -> bool:
        """True for a position report that is still the old spot: for a
        moment after a seek the player goes on reporting where it was,
        and drawing that would bounce the bar back before it catches up."""
        hold = self._scrub_hold
        if hold is None:
            return False
        target, until = hold
        if abs(float(seconds) - target) <= 2.0 or time.monotonic() > until:
            self._scrub_hold = None
            return False
        return True

    def mousePressEvent(self, ev) -> None:  # noqa: N802
        if (ev.button() != Qt.LeftButton or not self._enabled
                or self._duration <= 0):
            return
        self._scrub = self._scrub_frac(ev.position().x())
        ev.accept()
        self.update()

    def mouseMoveEvent(self, ev) -> None:  # noqa: N802
        if self._scrub is None:
            return
        frac = self._scrub_frac(ev.position().x())
        ev.accept()
        if frac != self._scrub:
            self._scrub = frac
            self.update()

    def mouseReleaseEvent(self, ev) -> None:  # noqa: N802
        if self._scrub is None or ev.button() != Qt.LeftButton:
            return
        target = self._scrub_frac(ev.position().x()) * self._duration
        self._scrub = None
        # stay where it was let go until the player gets there
        self._position = target
        self._scrub_hold = (target, time.monotonic() + 0.8)
        ev.accept()
        self.update()
        self.seek_requested.emit(target)


class MonoProgress(Scrub, QWidget):
    """Text-rendered progress bar: `[▮▮▮▮▮▯▯▯▯▯▯▯▯▯▯▯▯▯▯▯]`.

    Click or drag on the bar to seek (Scrub). Emits
    `seek_requested(seconds)`.

    The cells sit on a fixed grid: every cell is as wide as the wider of
    the two glyphs. Drawn as runs of text, a font that takes one of the
    glyphs from a fallback face (they then differ in width) made the bar
    longer or shorter as it filled, and the waveform above it, measured
    for the longest case, hung past its end.
    """

    seek_requested = Signal(float)

    CELLS = 28          # number of cells in the bar; tuned for typical widths
    FILLED_CHAR = "▮"
    EMPTY_CHAR = "▯"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._theme = theming.manager().current_effective()
        from . import scale as _scale
        self.setFixedHeight(_scale.px(22))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        theming.manager().theme_changed.connect(self._on_theme)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        # Theme re-emit fires after a scale change too; re-apply scaled
        # height so this progress bar tracks the new ui_scale live.
        from . import scale as _scale
        self.setFixedHeight(_scale.px(22))
        self.update()

    def setDuration(self, seconds: float) -> None:
        self._duration = max(0.0, seconds)
        self._enabled = self._duration > 0
        self.update()

    def setPosition(self, seconds: float) -> None:
        if self._scrub_blocks(seconds):
            return
        # Position ticks arrive many times a second; repaint only when the
        # filled cell count moves.
        before = self._painted()
        self._position = max(0.0, min(seconds, self._duration or seconds))
        if self._painted() != before:
            self.update()

    def _painted(self) -> int:
        if self._duration <= 0:
            return -1
        return max(0, min(self.CELLS, round(
            self.shown_position() / self._duration * self.CELLS)))

    def reset(self) -> None:
        self._position = 0.0
        self._duration = 0.0
        self._enabled = False
        self._scrub = None
        self._scrub_hold = None
        self.update()

    # ---- where the cells are (seeking and the waveform measure these) ----

    def _cell_w(self) -> float:
        fm = QFontMetricsF(self.font())
        return max(1.0, fm.horizontalAdvance(self.FILLED_CHAR),
                   fm.horizontalAdvance(self.EMPTY_CHAR))

    def _bar_x(self) -> float:
        return QFontMetricsF(self.font()).horizontalAdvance("[")

    def seek_cells(self) -> tuple[float, float, int]:
        """(x of the first cell, one cell's width, how many cells)."""
        return self._bar_x(), self._cell_w(), self.CELLS

    def seek_span(self) -> tuple[int, int]:
        """(x, width) of the cells between the brackets. The text bar is
        only as wide as its cells, not the widget, so seeks and the
        waveform above it (waveform_seek) both measure against this."""
        x, cw, n = self.seek_cells()
        return int(round(x)), max(0, int(round(min(cw * n, self.width() - 2 * x))))

    def _baseline(self) -> float:
        fm = QFontMetricsF(self.font())
        return (self.height() - fm.height()) / 2.0 + fm.ascent()

    def seek_top(self) -> int:
        """y of the top of the cells' ink: what the waveform stands on.
        The widget is taller than its glyphs, by an amount that depends on
        the font, so its own top edge is not the bar's."""
        fm = QFontMetricsF(self.font())
        ink = fm.tightBoundingRect(self.FILLED_CHAR)
        return int(math.floor(self._baseline() + ink.top()))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        # One text bar: its inks read the patch behind the whole widget.
        fg, dim, accent = (legibility.ink(self, _color(theme, k, d))
                           for k, d in (("fg", "#e6e6e6"), ("dim", "#6f6f6f"),
                                        ("accent", "#d4b95e")))
        p.setFont(self.font())
        fm = QFontMetricsF(self.font())
        base = self._baseline()
        x0, cw, cells = self.seek_cells()

        def cell(i: int, ch: str) -> None:
            # centred in its slot, so a narrower glyph doesn't drift left
            p.drawText(QPointF(x0 + i * cw + (cw - fm.horizontalAdvance(ch)) / 2.0,
                               base), ch)

        p.setPen(dim)
        p.drawText(QPointF(0.0, base), "[")
        p.drawText(QPointF(x0 + cells * cw, base), "]")
        if self._duration <= 0:
            for i in range(cells):
                cell(i, self.EMPTY_CHAR)
            return

        frac = self.shown_position() / self._duration
        filled = max(0, min(cells, round(frac * cells)))
        # filled cells in accent; the last few ease toward the empty
        # cells' ink, so the head has no hard switch (2.3). empties in fg.
        from .waveform_seek import blend
        fade = min(3, filled)
        solid = filled - fade
        p.setPen(accent)
        for i in range(solid):
            cell(i, self.FILLED_CHAR)
        for j in range(fade):
            p.setPen(blend(accent, fg, (j + 1) / (fade + 2)))
            cell(solid + j, self.FILLED_CHAR)
        p.setPen(fg)
        for i in range(filled, cells):
            cell(i, self.EMPTY_CHAR)


class MonoVolume(QWidget):
    """Compact volume bar: `[♪ ▮▮▮▮▮▯▯▯▯▯]`.

    Scroll wheel steps ±5. Click + drag sets the level.
    """

    volume_changed = Signal(int)   # 0..100

    CELLS = 10
    FILLED_CHAR = "▮"
    EMPTY_CHAR = "▯"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._volume = 80
        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme)
        from . import scale as _scale
        self.setFixedHeight(_scale.px(22))
        self.setMinimumWidth(_scale.px(150))
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setCursor(Qt.PointingHandCursor)
        theming.say(self, "scroll to adjust volume", setter="setToolTip")

    def _on_theme(self, theme) -> None:
        self._theme = theme
        from . import scale as _scale
        self.setFixedHeight(_scale.px(22))
        self.setMinimumWidth(_scale.px(150))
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

    # ------- input -------

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y()
        step = 5 if delta > 0 else -5
        self.setVolume(self._volume + step)
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        self._set_from_x(event.position().x())

    def mouseMoveEvent(self, event) -> None:
        if event.buttons() & Qt.LeftButton:
            self._set_from_x(event.position().x())

    def _set_from_x(self, x: float) -> None:
        fm = QFontMetrics(self.font())
        prefix = "[♪ "
        suffix = "]"
        prefix_w = fm.horizontalAdvance(prefix)
        suffix_w = fm.horizontalAdvance(suffix)
        usable = max(1, self.width() - prefix_w - suffix_w)
        rel = max(0.0, min(1.0, (x - prefix_w) / usable))
        self.setVolume(round(rel * 100))

    # ------- paint -------

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        theme = self._theme
        fg, dim, accent = (legibility.ink(self, _color(theme, k, d))
                           for k, d in (("fg", "#e6e6e6"), ("dim", "#6f6f6f"),
                                        ("accent", "#d4b95e")))
        p.setFont(self.font())
        rect = self.rect()
        fm = QFontMetrics(self.font())

        filled = round((self._volume / 100.0) * self.CELLS)
        empty = self.CELLS - filled

        x = 0
        # prefix "[♪ "
        p.setPen(dim)
        prefix = "[♪ "
        p.drawText(QRect(x, 0, fm.horizontalAdvance(prefix), rect.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, prefix)
        x += fm.horizontalAdvance(prefix)
        # filled cells
        if filled:
            p.setPen(accent)
            chunk = self.FILLED_CHAR * filled
            w = fm.horizontalAdvance(chunk)
            p.drawText(QRect(x, 0, w, rect.height()),
                       Qt.AlignVCenter | Qt.AlignLeft, chunk)
            x += w
        # empty cells
        if empty:
            p.setPen(fg)
            chunk = self.EMPTY_CHAR * empty
            w = fm.horizontalAdvance(chunk)
            p.drawText(QRect(x, 0, w, rect.height()),
                       Qt.AlignVCenter | Qt.AlignLeft, chunk)
            x += w
        # suffix "]"
        p.setPen(dim)
        p.drawText(QRect(x, 0, fm.horizontalAdvance("]"), rect.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, "]")


class AlbumArt(QLabel):
    """Sharp-scaled album art tile. Empty state shows a `[ no art ]` glyph."""

    # Left-click released inside the tile. Declared on the base class so the
    # circle/polaroid variants inherit it — the now-playing strip uses it to
    # open the mini player, the mini player uses it to come back.
    clicked = Signal()

    def __init__(self, size: int = 96, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._base_size = size
        from . import scale as _scale
        self._size = _scale.px(size)
        self.setFixedSize(self._size, self._size)
        self.setAlignment(Qt.AlignCenter)
        self._pixmap_raw: QPixmap | None = None
        self._radius = 0
        self._pressed = False
        self._press_pos = None
        # The 1px fg border is part of the tile look in lists/strip; big
        # standalone art (the mini player) turns it off via set_framed.
        self._framed = True
        self._theme = theming.manager().current_effective()
        self._apply_theme(self._theme)
        theming.manager().theme_changed.connect(self._apply_theme)
        self._render_empty()

    def set_framed(self, framed: bool) -> None:
        framed = bool(framed)
        if framed != self._framed:
            self._framed = framed
            self._apply_theme(self._theme)

    def set_base_size(self, base: int) -> None:
        """Re-anchor the unscaled base size after construction. The
        fullscreen window re-derives its art size per monitor, so the
        tile can't be pinned to whatever screen it was first built for.
        Goes through _apply_theme so the ui-scale multiply and a
        re-render at the new size both happen."""
        base = max(1, int(base))
        if base == self._base_size:
            return
        self._base_size = base
        self._apply_theme(self._theme)

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self._pressed = True
            self._press_pos = ev.position().toPoint()
            # Accept so the press doesn't propagate to a parent that starts a
            # window drag (the mini player moves itself on body presses).
            ev.accept()
            return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev) -> None:
        # A press that travels is a drag, not a click. Hand it to the window
        # system as a move so the art stays a grabbable surface.
        if self._pressed:
            from PySide6.QtWidgets import QApplication
            moved = (ev.position().toPoint() - self._press_pos).manhattanLength()
            if moved >= QApplication.startDragDistance():
                self._pressed = False
                win = self.window()
                handle = win.windowHandle() if win is not None else None
                if handle is not None:
                    handle.startSystemMove()
                ev.accept()
                return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev) -> None:
        was_pressed = self._pressed
        self._pressed = False
        # Release outside the tile = cancelled press, same as a QPushButton.
        if was_pressed and ev.button() == Qt.LeftButton and self.rect().contains(ev.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(ev)

    def _apply_theme(self, theme) -> None:
        self._theme = theme
        fg = theme.token("fg", "#e6e6e6") if theme else "#e6e6e6"
        bg = theme.token("bg", "#0b0b0b") if theme else "#0b0b0b"
        # The frame color is aesthetic-dependent. Brutalist themes want the
        # hard fg box — it's part of the tile look. On modern themes fg is
        # near-white, which read as a glowing outline around every cover;
        # they frame with their border token instead, like their other cards.
        if theme is not None and getattr(theme, "aesthetic", "modern") == "modern":
            frame_col = theme.token("border_col", theme.token("border_dim", fg))
        else:
            frame_col = fg
        # Use the *effective* radius (corner-style override or theme base) so
        # the tile matches every QSS-styled widget. QSS border-radius only
        # rounds the QLabel's border/background — it never clips the pixmap —
        # so we also mask the art itself to this radius in _shape().
        radius = theming.effective_radius_px(theme)
        self._radius = radius
        # Re-derive scaled size from the base so a ui_scale change picked
        # up via theme_changed resizes the tile.
        from . import scale as _scale
        new_size = _scale.px(self._base_size)
        if new_size != self._size:
            self._size = new_size
            self.setFixedSize(self._size, self._size)
        border = f"1px solid {frame_col}" if self._framed else "none"
        # Unframed art sits on a backdrop (the mini, fullscreen). A bg
        # fill there showed as a dark slab behind a cover mid-flip.
        ground = bg if self._framed else "transparent"
        self.setStyleSheet(
            f"QLabel {{ background: {ground}; border: {border}; "
            f"border-radius: {radius}px; color: {fg}; }}"
        )
        if self._pixmap_raw is None:
            self._render_empty()
        else:
            self._render(self._pixmap_raw)

    def _shape(self, scaled: QPixmap) -> QPixmap:
        """Round the art's corners to the active radius so it sits flush
        inside the rounded border instead of poking square corners through
        it. No-op when corners are sharp (radius 0) — returns the pixmap
        untouched so the brutalist look is bit-for-bit unchanged. Subclasses
        that paint their own shape (circle, polaroid) leave ``_radius`` at 0,
        so their inherited code paths skip this too.
        """
        r = self._radius
        if r <= 0 or scaled.isNull():
            return scaled
        size = self._size
        out = QPixmap(size, size)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing, True)
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, size, size), float(r), float(r))
        painter.setClipPath(path)
        # KeepAspectRatioByExpanding can return a pixmap larger than the
        # tile in one axis; centre it so the crop matches QLabel's own
        # AlignCenter behaviour before the round.
        painter.drawPixmap((size - scaled.width()) // 2,
                           (size - scaled.height()) // 2, scaled)
        painter.end()
        return out

    def setImage(self, image: QImage | None) -> None:
        from . import art_fx

        if image is None or image.isNull():
            art_fx.cancel(self)
            self._pixmap_raw = None
            self._render_empty()
            return
        new_raw = QPixmap.fromImage(image)
        # What is on screen right now is the "from": the last cover, or a
        # frame of a transition that is still running. A null pixmap (the
        # first load, the empty state) makes art_fx snap.
        old_display = self.pixmap()
        self._pixmap_raw = new_raw
        art_fx.play(self, old_display, self._compose(new_raw),
                    on_done=self._settle)

    def _settle(self) -> None:
        # Land on a fresh render, not the frame the transition captured:
        # the song change restyles the app mid-flight (accent, corners,
        # scale), and the cover has to end up in the new look.
        if self._pixmap_raw is None:
            self._render_empty()
        else:
            self._render(self._pixmap_raw)

    def _compose(self, pix: QPixmap) -> QPixmap:
        """The cover as this tile shows it: scaled to the tile and shaped.
        The circle and polaroid variants override this, so a transition
        moves between the covers they actually draw."""
        # brutalist keeps its hard pixels. on a modern theme they read as a
        # broken cover, worst on fine lettering
        modern = getattr(theming.manager().current_effective(), "aesthetic", "") == "modern"
        return self._shape(pix.scaled(
            self._size, self._size,
            Qt.KeepAspectRatioByExpanding,
            Qt.SmoothTransformation if modern else Qt.FastTransformation,
        ))

    def _render(self, pix: QPixmap) -> None:
        from . import art_fx
        if art_fx.running(self):
            # A song change restyles the app (the adaptive accent reads
            # the new cover) while the transition is still on its first
            # frames; painting _pixmap_raw here flashed the NEXT cover
            # before the flip had started. The transition lands on a
            # fresh render of its own (_settle), in whatever look won.
            return
        self.setPixmap(self._compose(pix))

    def _render_empty(self) -> None:
        self.setPixmap(QPixmap())
        # brutalist keeps its bracketed placeholder; modern says it plain.
        modern = getattr(theming.manager().current_effective(), "aesthetic", "") == "modern"
        self.setText(theming.phrase("no art") if modern else "[no art]")


class NowPlayingLabel(QWidget):
    """artist — title  (album)   |   small dim status row underneath.

    Clicking it opens the song page (v1.5) — the label is the one thing on
    the strip that *names* the track, so it's the natural handle for
    "tell me more about this". Cursor advertises it; window wires it.
    """

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._artist = ""
        self._title = ""
        self._album = ""
        self._status = ""
        # v1.5 community numbers ("84.2m plays · 1.1m likes · 2016").
        # Rides in the dim line beside album/status; empty = absent, so
        # sources without insights change nothing about the paint.
        self._insights = ""
        # 2.3: the same numbers split up, so the bar's info lines can pick
        # them one at a time ({"plays": "84.2m plays", ...}), the track's
        # source, and the user's line layout (None = this variant's own;
        # see ui/bar_config.py VARIANT_LINES).
        self._insight_parts: dict[str, str] = {}
        self._source = ""
        self._line_fields: tuple[tuple[str, ...] | None,
                                 tuple[str, ...] | None] = (None, None)
        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumHeight(self._min_height())
        self.setCursor(Qt.PointingHandCursor)
        # A title wider than the strip scrolls instead of losing its tail.
        # The tooltip is the always-available answer underneath it: it
        # works at motion OFF, and it's the only one that works while the
        # marquee is parked at the head of a very long title.
        self._marquee = Marquee(self)
        self._marquee.tick.connect(self.update)
        # Track-change transitions (text_fx): one per painted line, and
        # the text each line last showed, which is what a reveal starts
        # from. The variants paint through _paint_line to get both.
        from . import text_fx as _text_fx
        self._reveal = {"primary": _text_fx.TextReveal(self, "primary"),
                        "secondary": _text_fx.TextReveal(self, "secondary")}
        self._painted = {"primary": "", "secondary": ""}

    def _paint_line(self, p: QPainter, rect, text: str, fm: QFontMetrics, field: str, *,
                    color: QColor, flags=Qt.AlignVCenter | Qt.AlignLeft,
                    scroll: bool = False) -> None:
        """Draw one line, through its transition when one is running."""
        self._painted[field] = text
        color = legibility.text_ink(p, color, rect, flags, text)
        reveal = self._reveal.get(field)
        if reveal is not None and reveal.active():
            accent = _color(self._theme, "accent", "#d4b95e")
            reveal.paint(p, rect, text, fm, fg=color, accent=accent, flags=flags)
            return
        p.setPen(color)
        if scroll:
            marquee.draw_text(p, rect, text, fm, self._marquee, flags=flags)
        else:
            p.drawText(rect, flags, fm.elidedText(text, Qt.ElideRight, rect.width()))

    def _primary_text(self) -> str:
        """The 'artist — title' run — what the marquee scrolls and what
        the tooltip leads with."""
        if self._artist and self._title:
            return f"{self._artist} — {self._title}"
        return self._title or self._artist

    # ----- 2.3 configurable lines -----

    VARIANT = "stacked"

    def set_line_fields(self, line1, line2) -> None:
        """The bar's info-line layout: a field tuple per line (see
        bar_config.FIELDS), or None to keep this variant's own."""
        fields = (tuple(line1) if line1 is not None else None,
                  tuple(line2) if line2 is not None else None)
        if fields == self._line_fields:
            return
        self._line_fields = fields
        self.update()

    def line_fields(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        from .bar_config import VARIANT_LINES
        base1, base2 = VARIANT_LINES.get(self.VARIANT, VARIANT_LINES["stacked"])
        l1, l2 = self._line_fields
        return (l1 if l1 is not None else base1,
                l2 if l2 is not None else base2)

    def setInsightParts(self, parts: dict) -> None:
        """Structured numbers ({"plays", "likes", "year"} → display text).
        Also composes the joined string the tooltip and older callers
        read (a lone year with no counts stays out of it, as before)."""
        parts = {k: str(v) for k, v in dict(parts or {}).items()
                 if k in ("plays", "likes", "year") and v}
        joined = [parts[k] for k in ("plays", "likes") if k in parts]
        if joined and "year" in parts:
            joined.append(parts["year"])
        self.setInsights(", ".join(joined))
        self._insight_parts = parts
        self.update()

    def setSource(self, source: str) -> None:
        source = str(source or "")
        if source != self._source:
            self._source = source
            self.update()

    def _field_text(self, field: str) -> str:
        if field == "title":
            return self._title
        if field == "artist":
            return self._artist
        if field == "album":
            return self._album
        if field == "status":
            return self._status
        if field == "source":
            return self._source
        return self._insight_parts.get(field, "")

    def _compose_line(self, fields, *, primary: bool, skip: str = "") -> str:
        """One line's text from its fields, cased. Line 1 joins with an
        em dash; line 2 is a plain list with commas."""
        # title, artist and album are the song's; status, source and the
        # counts are tide's words.
        def style(t: str, field: str = "") -> str:
            if field in ("title", "artist", "album", ""):
                return theming.styled_case(t, self._theme)
            return theming.phrase(t, theme=self._theme)

        if primary:
            parts = [style(self._field_text(f), f) for f in fields]
            parts = [t for t in parts if t]
            text = " — ".join(parts)
            if not text:
                # The line must never go blank while something plays:
                # fall back to whichever name exists.
                text = style(self._title or self._artist)
            return text
        groups: list[str] = []
        numbers: list[str] = []
        stats = ("plays", "likes", "year")
        has_count_field = any(f in fields for f in ("plays", "likes"))
        raw_used = False

        def flush() -> None:
            if numbers:
                groups.append(style(", ".join(numbers), "plays"))
                numbers.clear()

        for f in fields:
            if f in stats:
                if not self._insight_parts and self._insights:
                    # A caller handed over only the joined string.
                    if not raw_used:
                        numbers.append(self._insights)
                        raw_used = True
                    continue
                t = self._insight_parts.get(f, "")
                if f == "year" and has_count_field and not (
                        self._insight_parts.get("plays")
                        or self._insight_parts.get("likes")):
                    t = ""      # a lone year reads like a typo
                if t:
                    numbers.append(t)
                continue
            flush()
            t = self._field_text(f)
            if t and t != skip:
                groups.append(style(t, f))
        flush()
        return ", ".join(groups)

    def _lines(self) -> tuple[str, str]:
        """(line 1, line 2) for this variant under the current fields."""
        l1, l2 = self.line_fields()
        first = self._compose_line(l1, primary=True)
        # Don't say the same name twice when line 1 fell back to it.
        skip = ""
        if first and not any(self._field_text(f) for f in l1):
            skip = self._title or self._artist
        return first, self._compose_line(l2, primary=False, skip=skip)

    def _role_font(self, role: str, base=None):
        from . import typefaces
        return typefaces.font_for(role, base if base is not None else self.font())

    def _refresh_tooltip(self) -> None:
        parts = [self._primary_text()]
        if self._album:
            parts.append(self._album)
        for extra in (self._insights, self._status):
            if extra:
                parts.append(theming.phrase(extra))
        self.setToolTip("\n".join(p for p in parts if p))

    def hideEvent(self, ev) -> None:
        # Nothing to scroll for while we're off screen.
        self._marquee.stop()
        super().hideEvent(ev)

    def _min_height(self) -> int:
        from . import scale as _scale
        return _scale.px(40)

    def _on_theme(self, theme) -> None:
        self._theme = theme
        self.setMinimumHeight(self._min_height())
        self.update()

    def changeEvent(self, ev) -> None:
        # The ui scale and font overrides land as font changes; a label
        # that sizes from its fonts has to grow with them.
        if ev.type() == QEvent.FontChange:
            self.setMinimumHeight(self._min_height())
        super().changeEvent(ev)

    def mousePressEvent(self, ev) -> None:
        if ev.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(ev)

    def setTrack(self, artist: str, title: str, album: str = "") -> None:
        self._artist = artist
        self._title = title
        self._album = album
        self._refresh_tooltip()
        self.update()

    def setTrackAnimated(self, artist: str, title: str, album: str = "") -> None:
        """Animated variant of ``setTrack``. Decodes the title (and, at
        FULL intensity, the artist + album rows) via a left-to-right scramble.

        Intensity rules:
          * OFF — falls through to ``setTrack`` (no animation).
          * LITE — title decodes only; artist + album snap to new values.
          * FULL — all three decode concurrently with staggered durations so
            the title resolves first, then artist, then album (cascade feel
            without QTimer-based offsets — each scramble is independent).

        Skip-condition: when the new tuple matches the current display,
        falls through to ``setTrack`` (replay-same-track edge — animating
        text that's already on screen would look broken).
        """
        from . import motion as motion_module
        from . import text_fx as _text_fx

        if (
            motion_module.intensity() == motion_module.Intensity.OFF
            or (artist == self._artist and title == self._title and album == self._album)
        ):
            self.setTrack(artist, title, album)
            return

        style = _text_fx.effective_style()
        if style in ("sweep", "rise"):
            # Painted transitions: the line starts from what it last
            # showed. FULL runs both lines; LITE runs the primary only.
            old_primary = self._painted.get("primary", "")
            old_secondary = self._painted.get("secondary", "")
            self._artist, self._title, self._album = artist, title, album
            self._marquee.stop()
            self._refresh_tooltip()
            self._reveal["primary"].start(old_primary)
            if motion_module.intensity() == motion_module.Intensity.FULL:
                self._reveal["secondary"].start(old_secondary, dur=motion_module.dur("med") + 150)
            self.update()
            return
        if style == "off":
            self.setTrack(artist, title, album)
            return

        # Commit the target values up front. The scramble immediately
        # overwrites ``_title`` (and ``_artist`` / ``_album`` in FULL) with
        # its frame-0 paint, so the new real values never flash before the
        # decode begins — but for LITE mode the artist/album rows do need
        # to be set so the paint reads them correctly.
        self._artist = artist
        self._title = title
        self._album = album
        # From the target values, not the scramble frames — the tooltip
        # must read the real title while the decode is still running.
        self._refresh_tooltip()

        # Title always decodes (LITE + FULL).
        motion_module.scramble_text(
            lambda s: self._scramble_frame("title", s),
            title,
            dur=motion_module.dur("med"),
            owner=self,
            kind="scramble/title",
        )

        if motion_module.intensity() == motion_module.Intensity.FULL:
            # Longer durations produce a slower decode → arrives later →
            # cascade feel. No QTimer offsets needed; the scramble's own
            # linear-stagger schedules each char's reveal across its dur.
            motion_module.scramble_text(
                lambda s: self._scramble_frame("artist", s),
                artist,
                dur=motion_module.dur("med") + 150,
                owner=self,
                kind="scramble/artist",
            )
            motion_module.scramble_text(
                lambda s: self._scramble_frame("album", s),
                album,
                dur=motion_module.dur("med") + 300,
                owner=self,
                kind="scramble/album",
            )

    def _scramble_frame(self, field: str, frame: str) -> None:
        """Single per-frame setter for the scramble cascade. Writes into the
        right state slot and triggers a repaint. Inlined as one method so
        the closure captured by ``scramble_text`` is just ``(field, frame)``
        and we avoid creating a lambda per field-call."""
        if field == "title":
            self._title = frame
        elif field == "artist":
            self._artist = frame
        elif field == "album":
            self._album = frame
        self.update()

    def setStatus(self, text: str) -> None:
        self._status = text
        self._refresh_tooltip()
        self.update()

    def setInsights(self, text: str) -> None:
        # A plain string supersedes any structured parts (setInsightParts
        # re-installs its own right after calling this).
        self._insight_parts = {}
        if text == self._insights:
            return
        self._insights = text
        self._refresh_tooltip()
        self.update()

    def clear(self) -> None:
        self._artist = self._title = self._album = self._status = ""
        self._insights = ""
        self._insight_parts = {}
        self._source = ""
        self._marquee.stop()
        self._refresh_tooltip()
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.TextAntialiasing, True)
        fg = _color(self._theme, "fg", "#e6e6e6")
        dim = _color(self._theme, "dim", "#6f6f6f")
        rect = self.rect().adjusted(0, 4, -8, -4)
        fm = QFontMetrics(self.font())

        if not self._title and not self._status:
            idle = theming.phrase("nothing playing", theme=self._theme)
            p.setPen(legibility.text_ink(p, dim, rect, Qt.AlignVCenter | Qt.AlignLeft, idle))
            p.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, idle)
            return

        # line 1 (default artist — title) in the title role's face;
        # line 2 (default album · numbers · status, dim) in the body's.
        # Both are the bar's to choose since 2.3 (set_line_fields).
        line1, line2 = self._lines()
        title_font = self._role_font("title")
        tfm = QFontMetrics(title_font)
        line1_rect = QRect(rect.x(), rect.y(), rect.width(), tfm.height())
        line2_rect = QRect(rect.x(), rect.y() + tfm.height() + 2, rect.width(), fm.height())

        # Scrolls when it overruns the strip; elides (exactly as it
        # always did) at motion OFF.
        p.setFont(title_font)
        self._paint_line(p, line1_rect, line1, tfm, "primary", color=fg, scroll=True)
        p.setFont(self.font())
        if line2:
            self._paint_line(p, line2_rect, line2, fm, "secondary", color=dim)
