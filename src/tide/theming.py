"""Theme system.

A theme is a directory of files. `theme.toml` declares tokens, typography,
and layout flags. `theme.qss` is a Qt stylesheet using @token placeholders
that the loader substitutes at apply-time. Optional `fonts/*.ttf` files are
auto-registered into the Qt font database.

A theme.toml may declare ``uses_base = true`` under ``[meta]``: its
stylesheet becomes the shared ``themes/_base.qss`` (``/*[if brutalist]*/``
/ ``/*[if modern]*/`` … ``/*[endif]*/`` dialect blocks resolved against
the theme's aesthetic) followed by its own theme.qss as a palette overlay
— later rules win. Every bundled theme does this with an EMPTY overlay;
the palette lives in ``[tokens]`` (including the ``banner`` token the
base's header resolves). Composition happens at load, so ``Theme.qss``
is always complete; without the flag a theme ships a full standalone
theme.qss as before.

Themes are discovered from three sources (later wins):
  1. bundled       — src/tide/themes/
  2. system        — /usr/share/tide/themes/
  3. user override — ~/.config/tide/themes/

`ThemeManager.apply(slug)` rebuilds the stylesheet, sets the application
font, and emits `theme_changed(Theme)` so custom-painted widgets can
re-read tokens without a restart.
"""
from __future__ import annotations

import re
import tomllib
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette
from PySide6.QtWidgets import QApplication

from . import config, contrast, material


BUNDLED_THEMES_DIR = Path(__file__).parent / "themes"
SYSTEM_THEMES_DIR = Path("/usr/share/tide/themes")

# Always the bundled copy — a palette-only theme in the user dir composes
# against the structure that ships with the app, not a stray local fork.
BASE_QSS_PATH = BUNDLED_THEMES_DIR / "_base.qss"

# Whole-line `/*[if <name>]*/` … `/*[endif]*/` keeps the block only when
# <name> equals the theme's aesthetic; marker lines are never emitted.
# Anchored so prose mentioning the syntax can't trip it.
_DIALECT_IF_RE = re.compile(r"^\s*/\*\[if ([a-z][a-z0-9_-]*)\]\*/\s*$")
_DIALECT_ENDIF_RE = re.compile(r"^\s*/\*\[endif\]\*/\s*$")


def _select_dialect(text: str, aesthetic: str) -> str:
    """Resolve _base.qss dialect blocks for one aesthetic. Total by
    design: unknown names don't match, a missing endif runs to EOF, a
    stray endif resets to keep — a malformed base degrades to odd
    styling, not a theme that fails to load.
    """
    out: list[str] = []
    keep = True
    for line in text.split("\n"):
        m = _DIALECT_IF_RE.match(line)
        if m:
            keep = m.group(1) == aesthetic
            continue
        if _DIALECT_ENDIF_RE.match(line):
            keep = True
            continue
        if keep:
            out.append(line)
    return "\n".join(out)


def _compose_with_base(overlay_qss: str, aesthetic: str) -> str:
    """Base (dialect-resolved) + palette overlay, in that order so the
    overlay wins the cascade. A missing base degrades to the overlay."""
    try:
        base = BASE_QSS_PATH.read_text(encoding="utf-8")
    except OSError:
        base = ""
    return _select_dialect(base, aesthetic) + overlay_qss


@dataclass(frozen=True)
class Theme:
    slug: str
    name: str
    path: Path
    tokens: dict[str, str] = field(default_factory=dict)
    typography: dict[str, object] = field(default_factory=dict)
    layout: dict[str, object] = field(default_factory=dict)
    # [slots] table — each theme declares preferred widget variants per slot
    # so the layout system can default to them and so theme switches across
    # aesthetics (brutalist ↔ modern) can clear stale user overrides.
    slots: dict[str, str] = field(default_factory=dict)
    # "brutalist" or "modern" — drives the rule above plus a couple of
    # widget choices (BracketButton's bracket-vs-icon render, etc).
    aesthetic: str = "modern"
    # did [meta] say the aesthetic, or did _read_theme guess it from
    # typography.mono? The theme picker needs the difference — a guess is
    # no grounds for hiding a hand-installed theme from half the app
    # (see settings_schema.theme_choices_for)
    aesthetic_declared: bool = False
    qss: str = ""
    dark: bool = True
    # [look] table: the rest of the appearance a theme can bring with it
    # (corners, backdrop, motion, type roles, the bar...). Checked on read
    # (presets.clean_look) and applied when the theme is picked
    # (presets.apply_look), never on a preview.
    look: dict = field(default_factory=dict)

    def token(self, name: str, default: str = "") -> str:
        value = self.tokens.get(name)
        if value is not None:
            return value
        # Material tokens (surface tiers, outline) derive from bg unless
        # the theme declares them — see tide.material. Kept out of
        # ``tokens`` so the theme editor and "save as my theme" only ever
        # see what the author wrote.
        if name in material.SURFACE_KEYS:
            return material.surface_tokens(
                str(self.tokens.get("bg", "")), self.dark).get(name, default)
        return default

    def t(self, kind: str, key: str, default=None):
        bag = {"layout": self.layout, "typography": self.typography,
               "slots": self.slots}[kind]
        return bag.get(key, default)


def _theme_dirs() -> list[Path]:
    return [BUNDLED_THEMES_DIR, SYSTEM_THEMES_DIR, config.USER_THEMES_DIR]


def _read_theme(path: Path) -> Theme | None:
    toml_path = path / "theme.toml"
    qss_path = path / "theme.qss"
    if not toml_path.is_file():
        return None
    try:
        with open(toml_path, "rb") as f:
            data = tomllib.load(f)
    except Exception:
        return None
    meta = data.get("meta", {})
    slug = meta.get("slug") or path.name
    qss_text = qss_path.read_text(encoding="utf-8") if qss_path.is_file() else ""
    # Auto-classify aesthetic when [meta] aesthetic is absent: mono font →
    # brutalist, anything else → modern. Keeps backwards compatibility with
    # third-party themes that pre-date this field. The guess is recorded
    # as a guess (aesthetic_declared) so the theme picker can decline to
    # act on it.
    aesthetic = str(meta.get("aesthetic", "")).strip().lower()
    declared = aesthetic in ("brutalist", "modern")
    if not declared:
        typography = data.get("typography", {}) or {}
        aesthetic = "brutalist" if bool(typography.get("mono", False)) else "modern"
    qss_text = _anchor_urls(qss_text, path)
    if bool(meta.get("uses_base", False)):
        qss_text = _compose_with_base(qss_text, aesthetic)
    return Theme(
        slug=slug,
        name=meta.get("name", slug),
        path=path,
        tokens=dict(data.get("tokens", {})),
        typography=dict(data.get("typography", {})),
        layout=dict(data.get("layout", {})),
        slots=dict(data.get("slots", {})),
        aesthetic=aesthetic,
        aesthetic_declared=declared,
        qss=qss_text,
        dark=bool(meta.get("dark", True)),
        look=_read_look(data.get("look")),
    )


_URL_RE = re.compile(r"""url\(\s*(?:"([^"]*)"|'([^']*)'|([^)"'\s]*))\s*\)""", re.IGNORECASE)


def _anchor_urls(qss: str, folder: Path) -> str:
    """A theme's ``url(pic.png)`` names a file in the theme's own folder, but
    Qt would look for it next to wherever tide was started. Each relative
    url that names a file inside ``folder`` becomes that file's full path;
    anything else (absolute, ``..``, not there) is left as written."""
    if "url" not in qss.lower():
        return qss
    base = folder.resolve()

    def anchor(m: re.Match) -> str:
        target = next((g for g in m.groups() if g is not None), "")
        if not target or target.startswith((":", "/", "\\")) or ".." in target:
            return m.group(0)
        path = (base / target).resolve()
        if base not in path.parents or not path.is_file():
            return m.group(0)
        return f'url("{path.as_posix()}")'

    return _URL_RE.sub(anchor, qss)


def _read_look(raw) -> dict:
    if not raw:
        return {}
    try:
        from . import presets
        return presets.clean_look(raw)
    except Exception:
        return {}


def discover_themes() -> dict[str, Theme]:
    """Return {slug: Theme}, with later sources overriding earlier ones."""
    found: dict[str, Theme] = {}
    for base in _theme_dirs():
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir():
                continue
            theme = _read_theme(child)
            if theme is not None:
                found[theme.slug] = theme
    return found


# ---------- token substitution ----------

_TOKEN_RE = re.compile(r"@([a-z_][a-z0-9_]*)", re.IGNORECASE)


# ---------- live colours ----------
#
# The colours a cover moves on every track change. Written into the app
# stylesheet as hex, a new cover meant a new sheet, and
# QApplication.setStyleSheet re-polishes every widget in the app: about
# 0.4 ms each, 300 ms with an empty window and over a second with a full
# one, on every song. The app sheet names a palette role for each instead
# ("color: palette(accent)"), so its text stays the same from song to
# song. Qt reads the role when it polishes a widget and keeps the colour,
# so a change is: set the roles on the app palette, then re-polish the
# widgets those rules can reach (ThemeManager._repolish_live).
#
# The roles are ones unstyled Fusion never draws with (checked across its
# widgets), so borrowing them moves no colour tide doesn't style. Accent
# came in with Qt 6.6; without it accent stays hex and restyles the old
# way.
_LIVE_ROLES: dict[str, tuple[str, "QPalette.ColorRole"]] = {
    "sel_bg": ("link-visited", QPalette.ColorRole.LinkVisited),
    "sel_fg": ("bright-text", QPalette.ColorRole.BrightText),
}
if hasattr(QPalette.ColorRole, "Accent"):
    _LIVE_ROLES["accent"] = ("accent", QPalette.ColorRole.Accent)

# Where a role can stand in for a colour: these properties, outside any
# function call. Anywhere else (a gradient stop, a property not listed)
# the token stays hex, and a sheet that has one restyles the old way
# when that colour moves. Slow, never wrong.
_LIVE_PROPS = frozenset({
    "color", "background", "background-color", "alternate-background-color",
    "selection-color", "selection-background-color",
    "border", "border-color", "outline", "outline-color",
    "border-top", "border-right", "border-bottom", "border-left",
    "border-top-color", "border-right-color", "border-bottom-color",
    "border-left-color",
})
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_RULE_RE = re.compile(r"([^{}]+)\{([^{}]*)\}")
_LIVE_REF_RE = re.compile(
    r"palette\((?:%s)\)" % "|".join(re.escape(n) for n, _ in _LIVE_ROLES.values()))
_ATTR_RE = re.compile(r"\[[^\]]*\]")
_SUBJECT_RE = re.compile(r"^(\*|[A-Za-z_][\w-]*)?((?:[#.][\w-]+)*)$")
# how long one turn of the event loop may spend on widgets nobody can see
_LIVE_SLICE_S = 0.004


def _live_ok(text: str, pos: int) -> bool:
    """Whether the token at ``pos`` sits where QSS takes a palette role."""
    start = max(text.rfind("{", 0, pos), text.rfind(";", 0, pos),
                text.rfind("}", 0, pos)) + 1
    prop, colon, value = _COMMENT_RE.sub("", text[start:pos]).partition(":")
    if not colon or prop.strip().lower() not in _LIVE_PROPS:
        return False
    return value.count("(") == value.count(")")


def _live_colors(theme: "Theme") -> dict[str, str]:
    """The live tokens' colours in ``theme``, for the app palette."""
    out: dict[str, str] = {}
    for token in _LIVE_ROLES:
        value = str(theme.tokens.get(token, ""))
        if value and QColor(value).isValid():
            out[token] = value
    return out


def _live_subjects(qss: str) -> list[tuple[str, str, str]] | None:
    """Who the rules that use a live colour style: (type, object name,
    class) of each selector's last part, ``"*"`` for any type and ``""``
    for no name or class. Attributes and states are left out, which only
    widens the net. None if a selector couldn't be read, meaning every
    widget."""
    found: set[tuple[str, str, str]] = set()
    for selectors, body in _RULE_RE.findall(_COMMENT_RE.sub("", qss)):
        if not _LIVE_REF_RE.search(body):
            continue
        for selector in selectors.split(","):
            selector = _ATTR_RE.sub("", selector).strip()
            if not selector:
                continue
            last = re.split(r"[\s>]+", selector)[-1].split(":", 1)[0]
            match = _SUBJECT_RE.match(last)
            if match is None:
                return None
            names = match.group(2) or ""
            ids = re.findall(r"#([\w-]+)", names)
            classes = re.findall(r"\.([\w-]+)", names)
            found.add((match.group(1) or "*", ids[0] if ids else "",
                       classes[0] if classes else ""))
    return sorted(found)


# Appended to every theme's stylesheet so the adaptive backdrop (painted
# behind the app shell) shows through the *structural container* widgets,
# while real controls stay opaque.
#
# Why this works without recoloring controls: inputs, buttons, menus, and
# item views carry their OWN explicit QSS rules. The selectors below target
# only named shell panes, bare layout-container QWidgets, and QScrollArea
# viewports inside the main content stack. Qt's `.QWidget` selector (leading
# dot) matches ONLY exact QWidget instances — never QListWidget/QPushButton
# subclasses — so it transparentizes containers and leaves controls alone.
# QScrollArea is included because the home/explore page is a scroll area;
# without this it paints a giant flat @bg rectangle over the backdrop.
#
# Harmless when the adaptive background is off: CentralBg just paints the flat
# theme bg behind, so a transparent structural container looks identical to
# an opaque one.
_CONTENT_BACKDROP_QSS = """
QWidget#appShell,
QWidget#appSurface,
QWidget#appUpper,
QFrame#nav,
QFrame#now_playing,
QStackedWidget#contentStack,
QStackedWidget#contentStack > QWidget,
QStackedWidget#contentStack QStackedWidget,
QStackedWidget#contentStack QScrollArea,
QStackedWidget#contentStack QScrollArea > QWidget,
QStackedWidget#contentStack QScrollArea > QWidget > QWidget,
QStackedWidget#contentStack QListView,
QStackedWidget#contentStack QListWidget,
QStackedWidget#contentStack QTreeView,
QStackedWidget#contentStack QListView > QWidget,
QStackedWidget#contentStack QListWidget > QWidget,
QStackedWidget#contentStack QTreeView > QWidget,
QStackedWidget#contentStack #lyricsKaraoke,
QStackedWidget#contentStack .QWidget {
    background: transparent;
}
/* The titlebar + status bar live inside the CentralBg shell so the adaptive
   gradient runs edge to edge — they must not repaint an opaque background
   over it. Themes give QStatusBar a solid fill; this later rule wins. */
QStatusBar { background: transparent; }
/* Size grips are QWidgets, so themes' universal `QWidget { background }`
   rule painted them as an opaque box over the gradient. The main window no
   longer has one, but keep any future grip honest. */
QSizeGrip { background: transparent; }
"""


# Default styling for the tide-drawn titlebar (ui/titlebar.py). PREPENDED to
# every theme's stylesheet — before the theme's own rules — so any theme can
# override any of it just by writing its own #TitleBar rules. Uses @tokens,
# so it inherits each theme's palette with zero per-theme work.
_TITLEBAR_QSS = """
#TitleBar {
    background: transparent;
    border-bottom: @border solid @border_dim;
}
#TitleBarTitle { color: @dim; background: transparent; }
#TitleBar QPushButton {
    background: transparent;
    color: @dim;
    border: 0;
    border-radius: @radius;
    padding: 0;
}
#TitleBar QPushButton:hover { background: @hover_bg; color: @fg; }
#TitleBarClose:hover { background: @accent; color: @bg; }
"""


# status_color + @ok/@warn/@error fallbacks when a theme declares none.
# Dark = the pre-token source_panel.py palette; light = same hues
# darkened to read on paper-ish backgrounds.
_STATUS_FALLBACKS_DARK = {"ok": "#5aaf6a", "warn": "#d4b95e", "error": "#a05a5a"}
_STATUS_FALLBACKS_LIGHT = {"ok": "#3c7d4a", "warn": "#8a6d1e", "error": "#8f4a4a"}


def _substitute(qss: str, theme: Theme, live: dict | None = None) -> str:
    """``qss`` with its @tokens filled in from ``theme``. With ``live``
    (_LIVE_ROLES, for the app's own sheet) those tokens become palette
    roles wherever QSS takes one; see "live colours" above. Without it
    every token is its value, as previews of other themes need."""
    # tokens come from the [tokens] table plus a couple synthetic ones from
    # [layout] (border, radius, spacing) so QSS can reference them uniformly.
    lookups: dict[str, str] = dict(theme.tokens)
    lookups.setdefault("border", f"{int(theme.t('layout', 'border_px', 1))}px")
    lookups.setdefault("radius", f"{int(theme.t('layout', 'radius_px', 0))}px")
    lookups.setdefault("spacing", f"{int(theme.t('layout', 'spacing_px', 8))}px")
    # Material: surface tiers + outline derived from bg (declared wins).
    for name, value in material.derived(theme.tokens, theme.dark).items():
        lookups.setdefault(name, value)
    # status tokens always resolve; missing ones get the polarity fallback
    for kind, color in (
        _STATUS_FALLBACKS_DARK if theme.dark else _STATUS_FALLBACKS_LIGHT
    ).items():
        lookups.setdefault(kind, color)
    lookups.setdefault("font_family", str(theme.t("typography", "family", "monospace")))
    # Pull the scaled font size through scale.round_pt so QSS rules that use
    # @font_size track the active UI scale preset.
    from .ui import scale as _scale
    base_pt = float(theme.t('typography', 'size_pt', 10))
    lookups.setdefault("font_size", f"{_scale.round_pt(base_pt)}pt")
    # Type scale (title / display) rides the same UI scale as body.
    for name, value in material.type_tokens(base_pt).items():
        lookups.setdefault(name, value)
    # A fully round corner for the modern play button: exactly half the
    # square BracketButton pins itself to when primary (same numbers, see
    # BracketButton.primary_diameter). Qt does not clamp an oversized
    # radius, it stops drawing it round — so this must match, not exceed.
    from .ui.widgets import BracketButton as _BB
    lookups.setdefault("radius_round", f"{_BB.primary_diameter() // 2}px")
    # The floating strip's corners: twice the control radius, capped, so
    # the bar reads as a card next to its buttons. Follows the user's
    # corner style through the same @radius (sharp stays square).
    try:
        _r = int(str(lookups.get("radius", "0")).rstrip("px") or 0)
    except ValueError:
        _r = 0
    lookups.setdefault("radius_strip", f"{min(2 * _r, 20)}px")

    def repl(match: re.Match) -> str:
        name = match.group(1)
        if (live and name in live and name in lookups
                and QColor(lookups[name]).isValid()
                and _live_ok(match.string, match.start())):
            return f"palette({live[name][0]})"
        return lookups.get(name, match.group(0))

    # Titlebar defaults go FIRST (theme rules can override); the backdrop
    # block carries no @tokens, so it appends after substitution.
    out = _TOKEN_RE.sub(repl, _TITLEBAR_QSS + qss) + _CONTENT_BACKDROP_QSS
    if theme.aesthetic == "modern":
        # After the backdrop block on purpose: that block transparentizes
        # the rail and strip for both aesthetics, and modern wants them
        # back as translucent panels.
        out += _TOKEN_RE.sub(repl, _MODERN_SHELL_QSS)
    # Typography roles (2.3) last: title / numbers faces beat the
    # theme's own rules for the widgets that carry a role.
    try:
        from .ui import typefaces as _typefaces
        out += _typefaces.extra_qss(_scale.round_pt(
            float(theme.t("typography", "size_pt", 10))))
    except Exception:
        pass
    return out


# modern only. The strip is a floating bar: the first surface tier over the
# backdrop (translucent, so the gradient reads through it), a hairline all
# round, corners rounded at twice the theme's radius (MainWindow insets it
# from the window edges so the corners show). The rail stays bare on
# purpose: a panel or a divider there puts an edge between rail and
# content, and that edge was cut after a sober test (cc3025d,
# 2026-07-30). One backdrop, no seam. Brutalist keeps its bordered flat
# panes from _base.qss.
_MODERN_SHELL_QSS = """
QFrame#now_playing {
    background: @surface_1;
    border: 1px solid @outline;
    border-radius: @radius_strip;
}
"""


def effective_radius_px(theme: "Theme | None") -> int:
    """The corner radius (px) the QSS ``@radius`` token resolves to for
    ``theme``.

    Mirrors ``_substitute``'s precedence: a sticky ``radius`` token override
    (set by the corner-style picker via ``set_user_override``, and merged
    into ``tokens`` by the manager) wins over the theme's ``[layout]
    radius_px`` base. Custom-painted widgets that round their own content
    (e.g. ``AlbumArt``) must consult this rather than ``t('layout',
    'radius_px')`` directly, or they ignore the user's corner choice and
    drift out of sync with every QSS-styled widget.
    """
    if theme is None:
        return 0
    tok = str(theme.token("radius", "")).strip()
    if tok.endswith("px"):
        tok = tok[:-2].strip()
    if tok:
        try:
            return max(0, int(float(tok)))
        except ValueError:
            pass
    try:
        return max(0, int(theme.t("layout", "radius_px", 0) or 0))
    except (TypeError, ValueError):
        return 0


def status_color(kind: str) -> str:
    """Status color ("ok" / "warn" / "error") for the active theme: a
    ``[tokens]`` value wins (via the effective theme, so overrides can
    retint it), else the polarity fallback. Unknown kinds get neutral
    gray, not a raise — gray beats crashing a paintEvent."""
    theme = manager().current_effective()
    if theme is not None:
        tok = str(theme.token(kind, "")).strip()
        if tok:
            return tok
    dark = theme.dark if theme is not None else True
    fallbacks = _STATUS_FALLBACKS_DARK if dark else _STATUS_FALLBACKS_LIGHT
    return fallbacks.get(kind, "#888888" if dark else "#666666")


# ---------- font registration ----------


_BUNDLED_FONTS_REGISTERED: bool = False


def register_bundled_fonts() -> None:
    """Load tide's bundled fonts (``src/tide/fonts/``) into the Qt font
    database so they're selectable regardless of what the user has
    installed system-wide. Idempotent + safe to call multiple times."""
    global _BUNDLED_FONTS_REGISTERED
    if _BUNDLED_FONTS_REGISTERED:
        return
    pkg_fonts = Path(__file__).resolve().parent / "fonts"
    if pkg_fonts.is_dir():
        for f in pkg_fonts.iterdir():
            if f.suffix.lower() in (".ttf", ".otf"):
                try:
                    QFontDatabase.addApplicationFont(str(f))
                except Exception:
                    pass
    _BUNDLED_FONTS_REGISTERED = True


def _register_fonts(theme: Theme) -> None:
    font_dir = theme.path / "fonts"
    if not font_dir.is_dir():
        return
    for f in font_dir.iterdir():
        if f.suffix.lower() in (".ttf", ".otf"):
            QFontDatabase.addApplicationFont(str(f))


# ---------- manager ----------


class ThemeManager(QObject):
    theme_changed = Signal(object)   # Theme

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._themes: dict[str, Theme] = {}
        self._current: Theme | None = None
        # Two override layers. _dynamic_overrides is what the adaptive driver
        # pushes per-track (accent / accent_alt / ambient_bg) — it gets
        # cleared whenever adaptive turns off or a track changes to "no
        # source".
        # _user_overrides is sticky: persisted user settings like the corner
        # radius live here so the adaptive clear doesn't wipe them.
        self._dynamic_overrides: dict[str, str] = {}
        self._user_overrides: dict[str, str] = {}
        # Readability layer: derived, never stored. When on, fg/dim are
        # held above a contrast floor against the surfaces they land on
        # (see tide.contrast). It sits UNDER dynamic and user overrides —
        # correcting a theme's own greys is the point, but silently
        # rewriting a colour someone just picked in the theme editor
        # (which edits exactly these four tokens) would read as a bug.
        # Cached against the four tokens it depends on because
        # current_effective() is a paint-time call.
        self._text_contrast: bool = False
        self._readable_key: tuple | None = None
        self._readable_cache: dict[str, str] = {}
        # Sticky font family override — beats theme.typography.family when
        # set. Empty string means "use the theme's family". Same idea for
        # the size override: 0 means "use the theme's size_pt".
        self._user_font: str = ""
        self._user_font_size: int = 0
        # Deferred-restyle state. QApplication.setStyleSheet repolishes every
        # widget in the process, and the widget style participates in that
        # repolish — running it synchronously inside a signal emission is the
        # PySide6 + py3.14 deadlock that froze the app whenever an adaptive
        # palette landed. All restyles go through _queue_restyle instead.
        self._pending_qss: str | None = None
        self._pending_font: QFont | None = None
        self._restyle_scheduled: bool = False
        self._applied_qss: str | None = None
        # Live colours (see _LIVE_ROLES): what is waiting to go on the app
        # palette, who the applied sheet's live rules can style, and the
        # hidden widgets still holding the last colours.
        self._pending_live: dict[str, str] | None = None
        self._live_subjects_for: str | None = None
        self._live_subjects: list[tuple[str, str, str]] | None = None
        self._live_stale: list = []
        self._live_timer: QTimer | None = None

    def refresh(self) -> None:
        self._themes = discover_themes()

    def list_themes(self) -> list[Theme]:
        if not self._themes:
            self.refresh()
        return list(self._themes.values())

    def current(self) -> Theme | None:
        return self._current

    def current_effective(self) -> Theme | None:
        """The active theme WITH the runtime override layers applied —
        the same view of the tokens that ``theme_changed`` subscribers
        last received. ``current()`` is the base theme: a widget built
        mid-session that anchors its colors from it misses the adaptive
        palette until the next emission, which never comes while the
        same song keeps playing (replace_dynamic_tokens skips no-op
        pushes). Token-painting widgets should anchor from this."""
        if self._current is None:
            return None
        return self._with_overrides(self._current)

    def apply(self, slug: str) -> Theme | None:
        if not self._themes:
            self.refresh()
        theme = self._themes.get(slug)
        if theme is None:
            return None
        _register_fonts(theme)

        # Explicit theme switch — drop the dynamic overrides from the
        # previous theme (adaptive accent etc.). User overrides (corner
        # radius, etc.) survive because they're not specific to a theme's
        # palette. The adaptive driver will re-establish dynamic overrides
        # for the new base palette if it's still enabled.
        prev_slug = self._current.slug if self._current is not None else None
        if slug != prev_slug:
            self._dynamic_overrides.clear()

        # Compose the stylesheet with substituted tokens (overrides win).
        effective_theme = self._with_overrides(theme)
        qss = _substitute(theme.qss, effective_theme, _LIVE_ROLES)

        app = QApplication.instance()
        if app is not None:
            from .ui import scale as _scale
            base_family = str(theme.t("typography", "family", ""))
            # A user-set override beats the theme's family. Stored on the
            # manager (set via ``set_user_font``) so the same instance is
            # consulted on every apply.
            family = self._user_font or base_family
            base_size_pt = float(
                self._user_font_size or theme.t("typography", "size_pt", 10)
            )
            size_pt = _scale.round_pt(base_size_pt)
            weight = int(theme.t("typography", "weight", 400))
            font: QFont | None = None
            if family or self._user_font_size:
                font = QFont(family) if family else QFont()
                font.setPointSize(size_pt)
                font.setWeight(QFont.Weight(weight))
            # The body role's weight + tracking (ui/typefaces.py).
            from .ui import typefaces as _typefaces
            font = _typefaces.apply_to_app_font(font)
            self._queue_restyle(qss, font, _live_colors(effective_theme))

        self._current = theme
        self.theme_changed.emit(effective_theme)
        return effective_theme

    def apply_bundle(self, slug: str | None = None, *,
                     font_family: str | None = None,
                     font_size: int | None = None,
                     case: str | None = None,
                     user_overrides: dict[str, str | None] | None = None,
                     ) -> Theme | None:
        """Set several theming axes with ONE apply — the single setters
        would re-apply the whole theme per axis (four repolish queues,
        four theme_changed emits, half-switched repaints). Writes the
        same state the setters own.

        ``None`` = leave that axis alone; the setters' falsy clears (""
        family, 0 size, "" case) stay meaningful. ``user_overrides``
        merges per key, ``None`` value removes. Applies ``slug``, else
        the current theme; with neither, state is stored and ``None``
        returns. Dynamic overrides keep clear-only-on-slug-change —
        :meth:`apply` owns that.
        """
        if font_family is not None:
            self._user_font = (font_family or "").strip()
        if font_size is not None:
            self._user_font_size = max(0, int(font_size))
        if case is not None:
            # same validation as set_case_override, minus its re-apply —
            # the single apply below re-cases everything.
            global _CASE_OVERRIDE
            _CASE_OVERRIDE = case if case in CASE_MODES else ""
        if user_overrides is not None:
            for key, value in user_overrides.items():
                if value is None:
                    self._user_overrides.pop(key, None)
                else:
                    self._user_overrides[key] = str(value)
        target = slug or (self._current.slug if self._current is not None else "")
        if not target:
            return None
        return self.apply(target)

    # ---------- deferred full-app restyle ----------

    def _queue_live_restyle(self, effective: Theme) -> None:
        """Queue the current theme's sheet and live colours as they stand
        in ``effective``. A change that only moved a live colour leaves
        the sheet's text alone, and the flush then skips the app-wide
        restyle."""
        self._queue_restyle(
            _substitute(self._current.qss, effective, _LIVE_ROLES),
            None, _live_colors(effective))

    def _queue_restyle(self, qss: str, font: QFont | None = None,
                       live: dict[str, str] | None = None) -> None:
        """Schedule the app-wide stylesheet (and optionally font) for the next
        event-loop turn.

        Never call ``QApplication.setStyleSheet`` directly: it repolishes every
        live widget, the widget style runs its own code (connections included)
        during that repolish, and doing all of it inside whatever signal is
        currently emitting is how the Breeze deadlock happened. Deferring also
        coalesces — a burst of adaptive token nudges costs one repolish.
        """
        self._pending_qss = qss
        if font is not None:
            self._pending_font = font
        if live is not None:
            self._pending_live = live
        if self._restyle_scheduled:
            return
        self._restyle_scheduled = True
        QTimer.singleShot(0, self._flush_restyle)

    def _flush_restyle(self) -> None:
        self._restyle_scheduled = False
        qss, self._pending_qss = self._pending_qss, None
        font, self._pending_font = self._pending_font, None
        live, self._pending_live = self._pending_live, None
        app = QApplication.instance()
        if app is None:
            return
        if font is not None:
            app.setFont(font)
        # Palette before sheet: a restyle reads the roles as it polishes.
        moved = self._push_live(app, live)
        if qss is not None and qss != self._applied_qss:
            app.setStyleSheet(qss)
            self._applied_qss = qss
            # every widget was just polished against the new palette
            self._live_stale.clear()
        elif moved:
            self._repolish_live(app)

    # ---------- live colours ----------

    def _push_live(self, app, live: dict[str, str] | None) -> bool:
        """Put the live colours on the app palette. True if any moved.
        Judged against the palette itself, which every manager shares."""
        if not live:
            return False
        groups = (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive,
                  QPalette.ColorGroup.Disabled)
        palette = QPalette(app.palette())
        moved = False
        for token, (_name, role) in _LIVE_ROLES.items():
            color = QColor(live.get(token, ""))
            if not color.isValid():
                continue
            for group in groups:
                if palette.color(group, role) != color:
                    palette.setColor(group, role, color)
                    moved = True
        if moved:
            app.setPalette(palette)
        return moved

    def _repolish_live(self, app) -> None:
        """Re-polish the widgets a live rule can style, so they drop the
        colours they kept from the last palette. The ones on screen go
        now; the rest (other pages, closed dialogs) go a few
        milliseconds at a time over the next turns of the event loop, so
        a full window never stalls on widgets nobody can see."""
        if self._live_subjects_for != self._applied_qss:
            self._live_subjects_for = self._applied_qss
            self._live_subjects = _live_subjects(self._applied_qss or "")
        subjects = self._live_subjects
        by_type: dict[type, list[tuple[str, str]] | None] = {}
        hidden: list = []
        for widget in app.allWidgets():
            if subjects is not None:
                names = by_type.get(type(widget), ())
                if names == ():
                    names = by_type[type(widget)] = [
                        (name, cls) for kind, name, cls in subjects
                        if kind == "*" or widget.inherits(kind)] or None
                if names is None or not _live_named(widget, names):
                    continue
            if widget.isVisible():
                _live_polish(widget)
            else:
                hidden.append(widget)
        self._live_stale = hidden
        if hidden:
            if self._live_timer is None:
                self._live_timer = QTimer(self)
                self._live_timer.setInterval(0)
                self._live_timer.timeout.connect(self._drain_live)
            self._live_timer.start()

    def _drain_live(self) -> None:
        import time as _t
        from shiboken6 import isValid
        deadline = _t.monotonic() + _LIVE_SLICE_S
        stale = self._live_stale
        while stale and _t.monotonic() < deadline:
            widget = stale.pop()
            if isValid(widget):
                _live_polish(widget)
        if not stale and self._live_timer is not None:
            self._live_timer.stop()

    def _readable_layer(self, theme: Theme) -> dict[str, str]:
        """Cached fg/dim contrast corrections for the composed palette.

        Keyed on the four tokens the pass actually reads, resolved
        through the override stack WITHOUT building a merged dict — this
        runs on every ``current_effective()``, which the custom-painted
        widgets call once per paint.
        """
        if not self._text_contrast:
            return {}
        dyn, usr = self._dynamic_overrides, self._user_overrides

        def tok(name: str):
            v = usr.get(name)
            if v is None:
                v = dyn.get(name)
            if v is None:
                v = theme.tokens.get(name)
            return v

        key = (tok("bg"), tok("bg_alt"), tok("fg"), tok("dim"))
        if key != self._readable_key:
            self._readable_key = key
            self._readable_cache = contrast.readable_text_tokens(
                {"bg": key[0], "bg_alt": key[1], "fg": key[2], "dim": key[3]})
        return self._readable_cache

    def _with_overrides(self, theme: Theme) -> Theme:
        """Return a Theme whose tokens have the runtime overrides applied.
        User overrides win over dynamic ones so a user-set radius isn't
        wobbled by adaptive, and both win over the readability layer so an
        explicitly chosen colour is never second-guessed."""
        readable = self._readable_layer(theme)
        # The user's family / size override rides the typography table so
        # the stylesheet's @font_family / @font_size (and the title and
        # display sizes derived from it) say it too. Before 2.3 only the
        # app font carried it, and the sheet's ``*`` rule painted every
        # widget back in the theme's family.
        typography = theme.typography
        if self._user_font or self._user_font_size:
            typography = dict(theme.typography or {})
            if self._user_font:
                typography["family"] = self._user_font
            if self._user_font_size:
                typography["size_pt"] = self._user_font_size
        if not self._dynamic_overrides and not self._user_overrides \
                and not readable and typography is theme.typography:
            return theme
        merged = dict(theme.tokens)
        merged.update(readable)
        merged.update(self._dynamic_overrides)
        merged.update(self._user_overrides)
        return Theme(
            slug=theme.slug, name=theme.name, path=theme.path,
            tokens=merged, typography=typography, layout=theme.layout,
            slots=theme.slots, aesthetic=theme.aesthetic,
            aesthetic_declared=theme.aesthetic_declared,
            qss=theme.qss, dark=theme.dark, look=theme.look,
        )

    def set_text_contrast(self, on: bool) -> None:
        """Turn the readability layer on/off and restyle if it moved.

        Cheap to call with an unchanged value — the settings dialog's
        live-apply chain runs every applier whose keys changed, and this
        one is reached on any appearance edit.
        """
        on = bool(on)
        if on == self._text_contrast:
            return
        self._text_contrast = on
        # The cache key is only valid for one setting state.
        self._readable_key = None
        self._readable_cache = {}
        if self._current is None:
            return
        effective = self._with_overrides(self._current)
        self._queue_live_restyle(effective)
        self.theme_changed.emit(effective)

    def text_contrast(self) -> bool:
        return self._text_contrast

    def set_user_font(self, family: str) -> None:
        """Set or clear the font-family override. Empty string clears.
        Re-applies the current theme so the new font lands immediately."""
        new = (family or "").strip()
        if new == self._user_font:
            return
        self._user_font = new
        if self._current is not None:
            self.apply(self._current.slug)

    def user_font(self) -> str:
        return self._user_font

    def set_user_font_size(self, size_pt: int) -> None:
        """Set or clear the font-size override in points. 0 clears.
        Re-applies the current theme so the new size lands immediately."""
        new = max(0, int(size_pt))
        if new == self._user_font_size:
            return
        self._user_font_size = new
        if self._current is not None:
            self.apply(self._current.slug)

    def user_font_size(self) -> int:
        return self._user_font_size

    def set_user_override(self, key: str, value: str | None) -> None:
        """Set or remove a sticky user override (persists across adaptive
        clear, theme switch, etc.). Pass ``value=None`` to remove."""
        prior = self._user_overrides.get(key)
        if value is None:
            if key not in self._user_overrides:
                return
            self._user_overrides.pop(key, None)
        else:
            if prior == value:
                return
            self._user_overrides[key] = value
        if self._current is None:
            return
        effective = self._with_overrides(self._current)
        self._queue_live_restyle(effective)
        self.theme_changed.emit(effective)

    def override_tokens(self, overrides: dict[str, str]) -> None:
        """Patch one or more *dynamic* token values at runtime (used by the
        adaptive driver). Pushes new QSS to the QApplication every call
        (cheap), but throttles the cascading ``theme_changed`` signal that
        drives custom-painted widgets to repaint — they only need the
        latest value, and emitting 60×/sec triggers a stampede of viewport
        updates across all list views.
        """
        if not overrides:
            return
        self._dynamic_overrides.update(overrides)
        if self._current is None:
            return
        effective = self._with_overrides(self._current)
        self._queue_live_restyle(effective)
        # Throttle: emit at most ~10Hz during a burst of overrides.
        import time as _t
        now = _t.monotonic()
        last = getattr(self, "_last_override_emit", 0.0)
        if now - last >= 0.10:
            self._last_override_emit = now
            self.theme_changed.emit(effective)
        else:
            # Schedule a trailing emit so the final state is delivered.
            from PySide6.QtCore import QTimer as _QT
            if not getattr(self, "_pending_override_emit", False):
                self._pending_override_emit = True
                def _flush():
                    self._pending_override_emit = False
                    if self._current is not None:
                        self._last_override_emit = _t.monotonic()
                        self.theme_changed.emit(self._with_overrides(self._current))
                _QT.singleShot(110, _flush)

    def replace_dynamic_tokens(self, overrides: dict[str, str]) -> None:
        """Set the WHOLE dynamic override layer in one step (empty = clear).

        The adaptive driver needs replace semantics per track:
        ``override_tokens`` merges, so pushing only the keys one cover
        produced left the previous cover's remaining keys standing, and a
        clear-then-set pair emits ``theme_changed`` twice with the base
        palette visible in between — which a color-transitioning backdrop
        renders as a dip toward the theme color on every track change.
        One replace, one restyle, one emit.
        """
        if overrides == self._dynamic_overrides:
            return
        self._dynamic_overrides = dict(overrides)
        if self._current is None:
            return
        effective = self._with_overrides(self._current)
        self._queue_live_restyle(effective)
        self.theme_changed.emit(effective)

    def clear_accent_override(self) -> None:
        """Remove the dynamic accent / ambient backdrop overrides so the base theme
        returns. User overrides (radius etc.) are deliberately preserved —
        they're sticky settings, not per-track."""
        had = bool(self._dynamic_overrides)
        self._dynamic_overrides.clear()
        if had and self._current is not None:
            effective = self._with_overrides(self._current)
            self._queue_live_restyle(effective)
            # Emit with the effective theme (which may still contain user
            # overrides) so subscribers see the actual tokens in play.
            self.theme_changed.emit(effective)


def _live_named(widget, names: list[tuple[str, str]]) -> bool:
    """Whether ``widget`` answers to one of the (object name, class) pairs
    left after its type matched; an empty string asks for nothing."""
    for name, cls in names:
        if name and widget.objectName() != name:
            continue
        if cls:
            # QSS: ".x" reads the "class" property, else the class's own name
            declared = widget.property("class")
            if declared:
                if cls not in str(declared).split():
                    continue
            elif widget.metaObject().className() != cls:
                continue
        return True
    return False


def _live_polish(widget) -> None:
    try:
        widget.style().polish(widget)
        widget.update()
    except RuntimeError:            # deleted under us
        pass


# Process-global theme manager. UI code uses `manager()` to subscribe to
# theme_changed without juggling its own instance.
_manager: ThemeManager | None = None


def manager() -> ThemeManager:
    global _manager
    if _manager is None:
        _manager = ThemeManager()
    return _manager


# ---------- text-case transforms ----------

# Sticky user override for typography.case. Empty = follow the active theme.
# Kept module-level beside styled_case (its only consumer) rather than on the
# manager: casing is a text transform, not a token.
_CASE_OVERRIDE: str = ""

CASE_MODES = ("lower", "upper", "normal", "leet", "zalgo")


def set_case_override(case: str) -> None:
    """Set or clear ("" ) the user's text-case override. Re-applies the
    current theme so widgets listening to theme_changed re-case their text
    the same way a theme switch would."""
    global _CASE_OVERRIDE
    new = case if case in CASE_MODES else ""
    if new == _CASE_OVERRIDE:
        return
    _CASE_OVERRIDE = new
    mgr = manager()
    current = mgr.current()
    if current is not None:
        mgr.apply(current.slug)


def case_override() -> str:
    return _CASE_OVERRIDE


_LEET_MAP = str.maketrans({
    "a": "4", "A": "4",
    "e": "3", "E": "3",
    "i": "1", "I": "1",
    "o": "0", "O": "0",
    "s": "5", "S": "5",
    "t": "7", "T": "7",
    "l": "1", "L": "1",
    "z": "2", "Z": "2",
})

_ZALGO_MARKS = (
    "̀", "́", "̂", "̃", "̄", "̆", "̇",
    "̈", "̊", "̋", "̌", "̐", "̒", "̓",
    "̔", "̚", "̼", "͏", "͛",
)


def _to_zalgo(s: str, intensity: int = 2) -> str:
    import random
    rng = random.Random(hash(s) & 0xFFFFFFFF)
    out: list[str] = []
    for ch in s:
        out.append(ch)
        if ch.isalpha():
            for _ in range(rng.randint(0, intensity)):
                out.append(rng.choice(_ZALGO_MARKS))
    return "".join(out)


def case_mode(theme: "Theme | None" = None, *,
              allow_override: bool = True) -> str:
    """The text case in force: the user's override, else the theme's
    typography.case, else "lower"."""
    case = _CASE_OVERRIDE if allow_override else ""
    if not case:
        t = theme if theme is not None else manager().current()
        case = "lower"
        if t is not None:
            case = str(t.t("typography", "case", "lower"))
    return case


# ---------- tide's own words ----------
#
# tide's own text is written lowercase in the source, which is how the
# lowercase themes show it. Under "normal" (as written, in settings) that
# used to come out lowercase too: "good to see you", "new for you", next to
# song titles in their proper capitals. ``phrase`` is styled_case for those
# words: every other mode treats them like any text, and "normal" gives
# them sentence case and the capitals names need. Text that isn't tide's
# (a title, an artist, your name) keeps going through styled_case, which
# leaves it exactly as written.

# Names, as their owners write them. Matched as whole words, lowercase.
_NAMES = {
    "youtube music": "YouTube Music", "youtube": "YouTube",
    "google": "Google", "discord": "Discord", "spotify": "Spotify",
    "soundcloud": "SoundCloud", "bandcamp": "Bandcamp",
    "mixcloud": "Mixcloud", "subsonic": "Subsonic",
    "navidrome": "Navidrome", "lrclib": "LRCLIB", "netease": "NetEase",
    "better lyrics": "Better Lyrics", "last.fm": "Last.fm",
    "unison": "Unison", "apple music": "Apple Music",
    "kde": "KDE", "plasma": "Plasma", "gnome": "GNOME",
    "openrgb": "OpenRGB", "wled": "WLED", "steamvr": "SteamVR",
    "firefox": "Firefox", "chromium": "Chromium", "safari": "Safari",
    "linux": "Linux", "macos": "macOS", "wayland": "Wayland",
    "x11": "X11", "pipewire": "PipeWire", "github": "GitHub",
    "flatpak": "Flatpak", "appimage": "AppImage", "aur": "AUR",
    "webkitgtk": "WebKitGTK", "webview2": "WebView2", "qt": "Qt",
    "eq": "EQ", "fx": "FX", "ui": "UI", "vr": "VR", "rgb": "RGB",
    "cpu": "CPU", "gpu": "GPU", "url": "URL", "api": "API", "ok": "OK",
    "lrc": "LRC", "mpris": "MPRIS", "id": "ID", "yt": "YT",
    "hz": "Hz", "khz": "kHz", "db": "dB", "bpm": "BPM",
    "monday": "Monday", "tuesday": "Tuesday", "wednesday": "Wednesday",
    "thursday": "Thursday", "friday": "Friday", "saturday": "Saturday",
    "sunday": "Sunday",
}
_NAMES_RE = re.compile(
    r"(?<![\w.])(" + "|".join(
        re.escape(k) for k in sorted(_NAMES, key=len, reverse=True))
    + r")(?![\w])")
# Key names in a shortcut: "ctrl+7", "shift+f11", a lone "f11" or "esc".
_KEYS_RE = re.compile(
    r"(?<![\w])(?:(?:ctrl|shift|alt|meta|cmd|super)\+)+[a-z0-9]+"
    r"|(?<![\w])(?:f\d{1,2}|esc)(?![\w])")
# Words that open a sentence and stay small: names written lowercase.
_SMALL = ("tide", "mpv", "yt-dlp", "librespot", "ffmpeg", "http", "https")
# A full stop that isn't the end of a sentence.
_ABBREV = ("e.g.", "i.e.", "vs.", "feat.", "ft.", "etc.", "approx.")
# the start (after spaces only: "♥ by {}" and "[no art]" keep their small
# letter), after a full stop, after a line break
_SENTENCE_RE = re.compile(r"(^|[.!?]\s+|\n\s*)(\s*)([a-z])")


def _keys(match) -> str:
    return "+".join(part.capitalize() if len(part) > 1 or part.isalpha()
                    else part for part in match.group(0).split("+"))


def sentence_case(text: str) -> str:
    """``text`` (tide's own lowercase words) in sentence case: a capital
    at the start and after a full stop, names and key names as they are
    written. Capitals already there are left alone, and so is anything in
    ``{}``: placeholders are filled in afterwards, untouched."""
    if not text:
        return text
    # placeholders out of the way, so a name inside one is never re-cased
    held: list[str] = []

    def hold(m) -> str:
        held.append(m.group(0))
        return f"\x00{len(held) - 1}\x00"

    out = _PLACEHOLDER_RE.sub(hold, text)
    out = _NAMES_RE.sub(lambda m: _NAMES[m.group(1)], out)
    out = _KEYS_RE.sub(_keys, out)

    def cap(m) -> str:
        lead, gap, letter = m.group(1), m.group(2), m.group(3)
        rest = out[m.start(3):]
        for small in _SMALL:
            if rest.startswith(small) and not rest[len(small):len(small) + 1].isalnum():
                return m.group(0)
        if lead.startswith(".") and out[:m.start(1) + 1].endswith(_ABBREV):
            return m.group(0)
        return lead + gap + letter.upper()

    out = _SENTENCE_RE.sub(cap, out)
    if held:
        out = re.sub(r"\x00(\d+)\x00", lambda m: held[int(m.group(1))], out)
    return out


_PLACEHOLDER_RE = re.compile(r"\{[^{}]*\}")
_PHRASES: dict[str, str] = {}


def phrase(text: str, *args, theme: "Theme | None" = None,
           allow_override: bool = True, **kwargs) -> str:
    """tide's own words in the case in force. See the note above.

    ``text`` is written lowercase. Anything that isn't tide's (a title, a
    name, a count) goes in as an argument and is ``str.format``-ed in
    after the casing, so "normal" never touches it::

        phrase("new for you")
        phrase("{}, {}", greeting, name)      # no: greeting is tide's
        phrase("good to see you, {}", name)   # yes
        phrase("radio of {}", track.title)
    """
    if not text:
        return text
    mode = case_mode(theme, allow_override=allow_override)
    if mode == "normal":
        cased = _PHRASES.get(text)
        if cased is None:
            if len(_PHRASES) > 4096:
                _PHRASES.clear()
            cased = _PHRASES[text] = sentence_case(text)
        return cased.format(*args, **kwargs) if (args or kwargs) else cased
    if args or kwargs:
        text = text.format(*args, **kwargs)
    return styled_case(text, theme, allow_override=allow_override)


# widget -> {setter name: (text, args, kwargs, what was last set)}
_SAID: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_said_hooked: list[bool] = [False]


def say(widget, text: str, *args, setter: str = "setText", **kwargs):
    """Put tide's own words on ``widget`` (``phrase``) and keep them in the
    case in force: a theme or text-case change re-cases them, which a
    plain ``QLabel(phrase(...))`` never would. Returns the widget::

        row.addWidget(theming.say(QLabel(), "keep listening"))
        theming.say(button, "refresh, and draw other new songs",
                    setter="setToolTip")

    Saying something new to the same setter replaces the old words."""
    shown = phrase(text, *args, **kwargs)
    getattr(widget, setter)(shown)
    try:
        _SAID.setdefault(widget, {})[setter] = (text, args, kwargs, shown)
    except TypeError:
        return widget               # not weak-referenceable: set once
    if not _said_hooked[0]:
        _said_hooked[0] = True
        manager().theme_changed.connect(_resay)
    return widget


def _resay(_theme=None) -> None:
    for widget, setters in list(_SAID.items()):
        for setter, (text, args, kwargs, shown) in list(setters.items()):
            now = phrase(text, *args, **kwargs)
            if now == shown:
                continue
            try:
                getattr(widget, setter)(now)
            except RuntimeError:            # the Qt side is gone
                _SAID.pop(widget, None)
                break
            setters[setter] = (text, args, kwargs, now)


def styled_case(text: str, theme: "Theme | None" = None, *,
                allow_override: bool = True) -> str:
    """Apply the active theme's typography.case to ``text``. A user
    override set via :func:`set_case_override` beats the theme.

    Modes:
      - "lower"  → all lowercase
      - "upper"  → ALL UPPERCASE
      - "normal" → keep input casing
      - "leet"   → L1K3 TH1Z!1
      - "zalgo"  → text with combining diacritics

    ``allow_override=False`` ignores the sticky user override and takes
    the case from ``theme`` alone — for PREVIEWS of another theme. The
    chooser's panes render a personality as it SHIPS; the live user's
    "upper" would put NOW PLAYING over a bullet promising lowercase mono.
    """
    if not text:
        return text
    case = case_mode(theme, allow_override=allow_override)
    if case == "upper":
        return text.upper()
    if case == "normal":
        return text
    if case == "leet":
        return text.translate(_LEET_MAP)
    if case == "zalgo":
        return _to_zalgo(text)
    return text.lower()
