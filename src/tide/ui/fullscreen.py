"""Fullscreen mode — the lean-back now-playing surface.

Put on a song, hit F11 (or the [⤢] on the strip), send the audio to the
speakers and go do something else. The screen becomes big album art with
the title and artist under it, and beside it a side pane holding either
the synced lyrics or the queue (the same Queue model the main window
drives), all over the same adaptive backdrop the rest of the app
breathes with. Chrome (transport, seekable progress, the pane tabs) only
exists while the mouse is awake — leave it alone for a beat and it fades
out, cursor included, until only the music is left.

Same skeleton as the mini player (ui/mini.py): a separate top-level the
main window hides behind, riding the app's existing machinery. The
gradient is a `CentralBg`, the palette keeps flowing because
`AdaptiveDriver.set_mini_active` counts us as a consumer, the bass
envelope arrives through `AmbientController` multi-target, and the words
are an embedded `LyricsView` with its type scaled up to read from across
the room.

Behind all of it there can be a visualizer in place of the backdrop
(ui/fs_vis.py): five scenes drawn by the graphics card in the cover's
colours, picked from the right-click menu, the [vis] button or the v key
(shift+v goes back), and remembered. "off" is the window as it was, and
the widget that draws them is not even made until one is picked.

While the window is up and music is actually playing, tide asks the
session's screensaver to hold off (org.freedesktop.ScreenSaver over
D-Bus) — a lean-back display that blanks two minutes into cleaning the
kitchen isn't one. Best-effort: released on pause, hide and quit, and a
compositor without the interface just means the usual screen timeout.
"""
from __future__ import annotations

import math
import sys
import time

from PySide6.QtCore import QEvent, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction, QColor, QFont, QFontMetrics, QGuiApplication, QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect, QHBoxLayout, QLabel, QListView, QMenu,
    QSizePolicy, QStyledItemDelegate, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from .. import audio_capture, backdrops, contrast, glyphs, theming
from ..player import PlayState
from ..queue import Role as QueueRole
from . import (
    art_cache, fs_vis, legibility, motion as motion_module, scale as _scale,
    text_fx,
)
from .central_bg import CentralBg
from .lyrics import LyricsView
from .mini import _BACKDROP_CHOICES
from .speed import SPEED_STEP, SpeedButton
from .variants import ThinProgress, make_volume
from .widgets import AlbumArt, BracketButton

_ZEN_IDLE_MS = 3000
# The visualizer's name stays up this long after a change.
_VIS_NOTE_MS = 2600
# The shared capture can stop under the visualizer (see
# VisualizerView._check_capture, the same watchdog): how long without a
# spectrum before it is nudged, and how often.
_VIS_STALL_S = 2.5
_VIS_RETRY_S = 3.0
# A capture that won't start (macos has none) is asked this many times
# per showing, then left alone: the scenes ride the beat map instead.
_VIS_RESTARTS = 2
_VIS_CONSUMER = "fullscreen-vis"
# Read-from-the-couch multiplier on top of the lyric size step (at the
# default "large" and normal scale: 20pt lines, 25pt active, 40pt karaoke).
_LYRICS_FONT_SCALE = 1.25

# Scoped transparency so the gradient shows through — same story as the
# mini's _MINI_QSS: themes paint `QWidget { background: @bg }` globally
# and would otherwise fill every container with an opaque slab.
_FS_QSS = """
QWidget#fsSurface,
QWidget#fsSurface .QWidget,
QWidget#fsSurface LyricsView,
QWidget#fsSurface QScrollArea,
QWidget#fsSurface QScrollArea > QWidget,
QWidget#fsSurface QScrollArea > QWidget > QWidget,
QWidget#fsSurface QListView,
QWidget#fsSurface QListView::item,
QWidget#fsSurface #lyricsKaraoke {
    background: transparent;
}
"""


def _mmss(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 60}:{s % 60:02d}"


class _IdleInhibitor:
    """Best-effort screensaver hold via org.freedesktop.ScreenSaver.

    KDE and GNOME both serve the interface on the session bus; anywhere
    it's missing (or QtDBus is), every call degrades to a silent no-op.
    Cookie-based like the spec wants: one Inhibit per hold, UnInhibit
    with the same cookie to release.

    macOS has none either: there ``caffeinate`` runs while the hold lasts.

    Windows has no such service. There the calling thread tells the
    system it needs the display (SetThreadExecutionState), and takes
    that back to release. It is per thread, so both calls have to come
    from the GUI thread, which is where set_active is always called.
    """

    _ES_CONTINUOUS = 0x80000000
    _ES_DISPLAY_REQUIRED = 0x00000002

    def __init__(self) -> None:
        self._cookie: int | None = None

    @property
    def active(self) -> bool:
        return self._cookie is not None

    def set_active(self, want: bool) -> None:
        want = bool(want)
        if want == self.active:
            return
        if sys.platform == "win32":
            self._set_windows(want)
            return
        if sys.platform == "darwin":
            self._set_mac(want)
            return
        try:
            from PySide6.QtDBus import QDBusConnection, QDBusInterface
            iface = QDBusInterface(
                "org.freedesktop.ScreenSaver",
                "/org/freedesktop/ScreenSaver",
                "org.freedesktop.ScreenSaver",
                QDBusConnection.sessionBus(),
            )
            if not iface.isValid():
                self._cookie = None
                return
            if want:
                reply = iface.call("Inhibit", "tide", "music playing fullscreen")
                args = reply.arguments() if reply is not None else []
                cookie = args[0] if args else None
                self._cookie = int(cookie) if isinstance(cookie, int) else None
            else:
                cookie, self._cookie = self._cookie, None
                if cookie is not None:
                    iface.call("UnInhibit", cookie)
        except Exception:
            # Losing the inhibit is cosmetic; never let D-Bus trouble
            # reach playback. Drop the cookie so we don't wedge "active".
            self._cookie = None

    def _set_mac(self, want: bool) -> None:
        """macOS: ``caffeinate -d`` holds the display awake for as long as
        it runs, and ``-w`` ends it by itself if tide goes away first."""
        import os
        import subprocess
        proc = getattr(self, "_caffeinate", None)
        if not want:
            self._cookie = None
            self._caffeinate = None
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=2)
                except Exception:
                    pass
            return
        try:
            self._caffeinate = subprocess.Popen(
                ["/usr/bin/caffeinate", "-d", "-w", str(os.getpid())],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL)
            self._cookie = 1
        except Exception:
            self._caffeinate = None
            self._cookie = None

    def _set_windows(self, want: bool) -> None:
        try:
            import ctypes
            call = ctypes.windll.kernel32.SetThreadExecutionState
            call.argtypes = [ctypes.c_uint32]
            call.restype = ctypes.c_uint32
            flags = self._ES_CONTINUOUS | (self._ES_DISPLAY_REQUIRED if want else 0)
            ok = call(flags) != 0
            self._cookie = 1 if (want and ok) else None
        except Exception:
            self._cookie = None


class _FsQueueDelegate(QStyledItemDelegate):
    """Text-only queue rows over the gradient. The main app's
    TrackRowDelegate paints thumbnails and an opaque row fill, which is
    the wrong look for this surface — here the rows read like the lyric
    lines beside them: past rows dim, the current one accent + bold."""

    FONT_SCALE = 1.25

    def _font(self, option) -> QFont:
        f = QFont(option.font)
        f.setPointSize(max(1, round(f.pointSize() * self.FONT_SCALE)))
        return f

    def sizeHint(self, option, index) -> QSize:
        fm = QFontMetrics(self._font(option))
        return QSize(max(120, option.rect.width()),
                     fm.height() + _scale.px(10))

    def paint(self, painter, option, index) -> None:
        theme = theming.manager().current_effective()
        fg = QColor(theme.token("fg", "#e6e6e6") if theme else "#e6e6e6")
        dim = QColor(theme.token("dim", "#6f6f6f") if theme else "#6f6f6f")
        accent = QColor(
            theme.token("accent", "#d4b95e") if theme else "#d4b95e")
        is_current = bool(index.data(int(QueueRole.IsCurrent)))
        try:
            past = index.row() < int(index.model().current_index)
        except Exception:
            past = False
        text = str(index.data(Qt.DisplayRole) or "")
        # The model bakes a "* " current marker into the display line for
        # the plain main view; the accent + bold already say it here.
        if text[:2] in ("* ", "  "):
            text = text[2:]
        f = self._font(option)
        f.setBold(is_current)
        painter.save()
        painter.setFont(f)
        rect = option.rect.adjusted(_scale.px(6), 0, -_scale.px(6), 0)
        elided = QFontMetrics(f).elidedText(text, Qt.ElideRight, rect.width())
        painter.setPen(legibility.text_ink(
            painter, accent if is_current else (dim if past else fg), rect,
            Qt.AlignVCenter | Qt.AlignLeft, elided))
        painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, elided)
        painter.restore()


class FullscreenPlayer(QWidget):
    """See module docstring. Constructed once, lazily, by MainWindow."""

    def __init__(self, window) -> None:
        super().__init__(None)
        self._window = window
        self.setWindowTitle("tide — fullscreen")
        self.setStyleSheet(_FS_QSS)
        self.setMouseTracking(True)

        self._raw_title = ""
        self._raw_artist = ""
        self._art_url: str | None = None
        # Which side pane is up: "lyrics" | "queue" | "off". showEvent
        # applies the remembered setting.
        self._pane = "off"
        # Open/close geometry animation (host width + art size together).
        self._pane_anim = None
        # Per-screen metrics, filled by prepare_for_screen.
        self._pane_w = 700
        self._art_base = 320
        self._art_base_solo = 346
        self._last_lyrics_pos = -10.0
        self._zen_asleep = False
        self._menu: QMenu | None = None
        self._inhibitor = _IdleInhibitor()
        # The visualizer behind everything (ui/fs_vis.py). Made the first
        # time one is picked: a window that never shows one stays exactly
        # the plain-painted window it was.
        self._vis = None
        self._vis_failed = False
        self._vis_feeding = False
        self._vis_ink: tuple | None = None
        # What the picture is told sits on top of it, kept until a
        # widget moves, resizes, shows or hides.
        self._vis_boxes: tuple | None = None
        self._vis_bands_at = 0.0
        self._vis_retry_at = -math.inf
        self._vis_restarts = 0
        self._art_image = None
        self._vis_watchdog = QTimer(self)
        self._vis_watchdog.setInterval(1000)
        self._vis_watchdog.timeout.connect(self._check_vis_capture)
        self._vis_note_timer = QTimer(self)
        self._vis_note_timer.setSingleShot(True)
        self._vis_note_timer.setInterval(_VIS_NOTE_MS)
        self._vis_note_timer.timeout.connect(self._clear_vis_note)

        # ---------- content ----------
        content = QWidget()
        content.setObjectName("fsSurface")
        content.setMouseTracking(True)
        col = QVBoxLayout(content)
        col.setContentsMargins(*_scale.margins(36, 20, 36, 20))
        col.setSpacing(_scale.px(10))

        # Top chrome (fades in zen): the side-pane tabs + exit, kept to
        # the right where the sketchy little icons live.
        self.lyrics_btn = BracketButton("lyrics", "♫")
        self.lyrics_btn.setIconKey("lyrics")
        theming.say(self.lyrics_btn, "lyrics pane (l)", setter="setToolTip")
        self.queue_btn = BracketButton("queue", "≡")
        self.queue_btn.setIconKey("queue")
        theming.say(self.queue_btn, "queue pane (q)", setter="setToolTip")
        self.exit_btn = BracketButton("exit", "✕")
        self.exit_btn.setIconKey("close")
        theming.say(self.exit_btn, "back to the full window (esc)", setter="setToolTip")
        self.vis_btn = BracketButton("vis", "≈")
        theming.say(self.vis_btn, "next visualizer (v)", setter="setToolTip")
        for btn in (self.vis_btn, self.lyrics_btn, self.queue_btn,
                    self.exit_btn):
            btn.setFocusPolicy(Qt.NoFocus)
        # Says which visualizer just came up, then clears.
        self._vis_note = QLabel("")
        self._vis_note.setTextFormat(Qt.PlainText)
        self._vis_note.setProperty("class", "dim")
        self._top_bar = QWidget()
        self._top_bar.setMouseTracking(True)
        top = QHBoxLayout(self._top_bar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(_scale.px(8))
        top.addWidget(self._vis_note)
        top.addStretch(1)
        top.addWidget(self.vis_btn)
        top.addWidget(self.lyrics_btn)
        top.addWidget(self.queue_btn)
        top.addSpacing(_scale.px(16))
        top.addWidget(self.exit_btn)
        col.addWidget(self._top_bar)

        # Center: art + title/artist on the left, lyrics on the right.
        # The lyrics HOST stays in the layout even when the pane is
        # hidden so the art block never jumps on toggle — an empty right
        # half over the backdrop reads as intentional in fullscreen.
        # Nominal size; prepare_for_screen re-derives it per monitor.
        self.art = AlbumArt(320)
        self.art.set_framed(False)
        self.art.setCursor(Qt.PointingHandCursor)
        theming.say(self.art, "back to the full window", setter="setToolTip")
        self.art.clicked.connect(self._request_exit)

        self.title_lbl = text_fx.RevealLabel("nothing playing")
        self.title_lbl.setTextFormat(Qt.PlainText)
        self.title_lbl.setAlignment(Qt.AlignHCenter)
        self.artist_lbl = text_fx.RevealLabel("")
        self.artist_lbl.setTextFormat(Qt.PlainText)
        self.artist_lbl.setAlignment(Qt.AlignHCenter)

        left_host = QWidget()
        left_host.setMouseTracking(True)
        left = QVBoxLayout(left_host)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(_scale.px(8))
        left.addStretch(1)
        left.addWidget(self.art, alignment=Qt.AlignHCenter)
        left.addSpacing(_scale.px(10))
        left.addWidget(self.title_lbl)
        left.addWidget(self.artist_lbl)
        left.addStretch(1)

        self.lyrics_panel = LyricsView(window.api,
                                       font_scale=_LYRICS_FONT_SCALE)
        # Chrome that belongs to the in-app panel, not this surface.
        for chrome in (self.lyrics_panel.heading,
                       self.lyrics_panel.karaoke_check,
                       self.lyrics_panel.plugin_row,
                       self.lyrics_panel.plugin_status):
            chrome.hide()
        self.lyrics_panel.setSizePolicy(QSizePolicy.Expanding,
                                        QSizePolicy.Expanding)
        # right-click a line: the lyric items, then this surface's own
        self.lyrics_panel.set_menu_extra(self._fill_menu)
        # Start hidden to match _pane="off"; showEvent applies the
        # remembered pane.
        self.lyrics_panel.hide()

        # The queue pane: the same Queue model the main window drives,
        # rendered as plain text rows over the gradient. Double-click a
        # row to jump to it, like the main queue view.
        self.queue_view = QListView()
        self.queue_view.setModel(window.queue)
        self.queue_view.setItemDelegate(_FsQueueDelegate(self))
        self.queue_view.setFrameShape(QListView.NoFrame)
        self.queue_view.setSelectionMode(QListView.NoSelection)
        self.queue_view.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.queue_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.queue_view.setFocusPolicy(Qt.NoFocus)
        self.queue_view.doubleClicked.connect(window._on_queue_double)
        self.queue_view.hide()

        # Both panes sit centered between stretches, pinned by
        # prepare_for_screen to the art column's band, so whichever is
        # up reads as parallel with the art instead of hugging the top.
        # The host itself is fixed-width and starts collapsed; the pane
        # open/close animates that one width.
        lyrics_host = QWidget()
        lyrics_host.setMouseTracking(True)
        lyrics_host.setFixedWidth(0)
        lyrics_host.hide()
        lh = QVBoxLayout(lyrics_host)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.addStretch(1)
        lh.addWidget(self.lyrics_panel)
        lh.addWidget(self.queue_view)
        lh.addStretch(1)
        self._lyrics_host = lyrics_host

        # No trailing stretch: the pane hugs the right margin, and with
        # the host collapsed the two equal stretches center the art
        # block on the screen — the open/close slide falls out of the
        # host width alone, no stretch juggling.
        center = QHBoxLayout()
        center.setContentsMargins(0, 0, 0, 0)
        center.setSpacing(0)
        center.addStretch(1)
        center.addWidget(left_host)
        center.addStretch(1)
        center.addWidget(lyrics_host)
        col.addLayout(center, stretch=1)

        # Bottom chrome (fades in zen): transport + seekable progress.
        _g = glyphs.glyph
        self.shuffle_btn = BracketButton(_g("shuffle"), _g("shuffle"))
        self.prev_btn = BracketButton("prev", _g("prev"))
        self.play_btn = BracketButton("play", _g("play"))
        self.next_btn = BracketButton("next", _g("next"))
        self.repeat_btn = BracketButton(_g("repeat"), _g("repeat"))
        self.like_btn = BracketButton(_g("like_off"), _g("like_off"))
        theming.say(self.shuffle_btn, "shuffle", setter="setToolTip")
        theming.say(self.repeat_btn, "repeat: off / all / one", setter="setToolTip")
        for btn in (self.shuffle_btn, self.prev_btn, self.play_btn,
                    self.next_btn, self.repeat_btn, self.like_btn):
            btn.setFocusPolicy(Qt.NoFocus)
        self.progress = ThinProgress()
        self.progress.seek_requested.connect(self._on_seek_requested)
        self.time_lbl = QLabel("0:00 / 0:00")
        self.time_lbl.setTextFormat(Qt.PlainText)
        self.time_lbl.setProperty("class", "dim")
        # Speed + volume: the couch needs them as much as skip does. Both
        # hand their changes to the main window's controls, which own the
        # player calls and the saved values; the main window pushes every
        # change back through set_volume / set_speed.
        self.speed_btn = SpeedButton()
        self.speed_btn.setFocusPolicy(Qt.NoFocus)
        self.speed_btn.speed_changed.connect(self._on_speed_picked)
        self._volume_slug = getattr(window, "_slot_volume", "") or "blocks"
        self.volume = make_volume(self._volume_slug)
        self.volume.volume_changed.connect(self._on_volume_picked)
        # the main bar's speaker: names the volume bar, picks the output
        self.speaker_btn = BracketButton("out")
        self.speaker_btn.setIconKey("speaker")
        self.speaker_btn.setFocusPolicy(Qt.NoFocus)
        theming.say(self.speaker_btn, "volume. click to pick where music plays",
                    setter="setToolTip")
        self.speaker_btn.clicked.connect(
            lambda _=False: self._window.show_output_menu(self.speaker_btn))

        self._bottom_bar = QWidget()
        self._bottom_bar.setMouseTracking(True)
        bottom = QHBoxLayout(self._bottom_bar)
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(_scale.px(6))
        bottom.addWidget(self.shuffle_btn)
        bottom.addWidget(self.prev_btn)
        bottom.addWidget(self.play_btn)
        bottom.addWidget(self.next_btn)
        bottom.addWidget(self.repeat_btn)
        bottom.addWidget(self.like_btn)
        bottom.addSpacing(_scale.px(18))
        bottom.addWidget(self.progress, stretch=1)
        bottom.addSpacing(_scale.px(10))
        bottom.addWidget(self.time_lbl)
        bottom.addSpacing(_scale.px(18))
        bottom.addWidget(self.speed_btn)
        bottom.addSpacing(_scale.px(6))
        bottom.addWidget(self.speaker_btn)
        bottom.addWidget(self.volume)
        self._bottom_layout = bottom
        col.addWidget(self._bottom_bar)

        self.central_bg = CentralBg(content)
        # Edge-to-edge — a fullscreen surface has no corners to round.
        self.central_bg.set_radius(0)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self.central_bg)

        # Chrome fade: one animation drives both bars' opacity effects.
        self._top_eff = QGraphicsOpacityEffect(self._top_bar)
        self._top_eff.setOpacity(1.0)
        self._top_bar.setGraphicsEffect(self._top_eff)
        self._bottom_eff = QGraphicsOpacityEffect(self._bottom_bar)
        self._bottom_eff.setOpacity(1.0)
        self._bottom_bar.setGraphicsEffect(self._bottom_eff)
        self._zen_anim = None
        self._zen_timer = QTimer(self)
        self._zen_timer.setSingleShot(True)
        self._zen_timer.setInterval(_ZEN_IDLE_MS)
        self._zen_timer.timeout.connect(self._zen_sleep)

        self._apply_text_styles()
        self._pin_label_widths()

        # ---------- wiring ----------
        self.shuffle_btn.clicked.connect(window._on_shuffle_clicked)
        self.prev_btn.clicked.connect(window._on_prev_clicked)
        self.play_btn.clicked.connect(window._on_play_clicked)
        self.next_btn.clicked.connect(window._on_next_clicked)
        self.repeat_btn.clicked.connect(window._on_repeat_clicked)
        self.like_btn.clicked.connect(window._on_like_clicked)
        self.set_modes(window.queue.shuffle_enabled, window.queue.repeat_mode)
        # Not connected straight to the toggles: clicked(checked) would
        # land its bool in the keyword parameters.
        self.vis_btn.clicked.connect(self._next_visualizer)
        self.lyrics_btn.clicked.connect(self._on_lyrics_btn)
        self.queue_btn.clicked.connect(self._on_queue_btn)
        self.exit_btn.clicked.connect(self._request_exit)

        window.queue.current_changed.connect(self._on_track_changed)
        window.player.state_changed.connect(self._on_state)
        window.player.position_changed.connect(self._on_position)
        window.player.duration_changed.connect(self._on_duration)
        theming.manager().theme_changed.connect(self._on_theme)

        # Escape is a fixed exit affordance — deliberately NOT rebindable.
        # L/Q/K are this surface's own pane keys, not ACTIONS ids.
        QShortcut(QKeySequence(Qt.Key_Escape), self, self._request_exit)
        # Same rebindable-keymap pattern as the mini (see mini.py);
        # volume resolves at fire time so a strip rebuild can't strand it.
        self._keymap_handlers = {
            "fullscreen": self._request_exit,
            "mini_mode": self._request_mini,
            "play_pause": window._on_play_clicked,
            "next_track": window._on_next_clicked,
            "prev_track": window._on_prev_clicked,
            "like": window._on_like_clicked,
            "volume_up": lambda: window.volume.setVolume(
                window.volume.volume() + 5),
            "volume_down": lambda: window.volume.setVolume(
                window.volume.volume() - 5),
            "speed_slower": lambda: window.speed_btn.set_speed(
                window.speed_btn.speed() - SPEED_STEP),
            "speed_faster": lambda: window.speed_btn.set_speed(
                window.speed_btn.speed() + SPEED_STEP),
            "speed_reset": lambda: window.speed_btn.reset(),
            # the lyrics keys, on the pane's lyrics (karaoke stays K below)
            "lyrics_earlier": lambda: self.lyrics_panel.nudge_timing(-1),
            "lyrics_later": lambda: self.lyrics_panel.nudge_timing(1),
            "lyrics_timing_reset": lambda: self.lyrics_panel.reset_timing(),
            "lyrics_copy": lambda: self.lyrics_panel.copy_line(),
        }
        self._keymap_shortcuts: dict[str, QShortcut] = {
            action_id: QShortcut(QKeySequence(), self, handler)
            for action_id, handler in self._keymap_handlers.items()
        }
        self.rebind_shortcuts()
        QShortcut(QKeySequence("L"), self, self._on_lyrics_btn)
        QShortcut(QKeySequence("Q"), self, self._on_queue_btn)
        QShortcut(QKeySequence("K"), self, self._toggle_karaoke)
        QShortcut(QKeySequence("V"), self, self._next_visualizer)
        QShortcut(QKeySequence("Shift+V"), self, self._prev_visualizer)

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._on_context_menu)

        # Default metrics until MainWindow hands over the real target
        # monitor right before showing.
        self.prepare_for_screen(QGuiApplication.primaryScreen())

        self._install_wake_filters()

    def rebind_shortcuts(self) -> None:
        """Re-key from the effective keymap — at construction and from
        MainWindow.rebind_shortcuts' companion walk. Unbound ("") = inert."""
        from .window import effective_keymap
        km = effective_keymap(getattr(self._window, "_settings", None))
        for action_id, sc in self._keymap_shortcuts.items():
            sc.setKey(QKeySequence(km.get(action_id, "")))

    def prepare_for_screen(self, screen) -> None:
        """Size the fixed pieces for the monitor we're about to fill.
        MainWindow calls this with the screen the active window sits on,
        so a fullscreen opened on the second monitor gets that monitor's
        numbers instead of the primary's. AlbumArt multiplies its base
        by the ui scale, so divide it back out to land on the wanted
        pixels."""
        if self._pane_anim is not None:
            self._pane_anim.stop()
            self._pane_anim = None
        # A saved visualizer is made now, before the window is on screen:
        # adding the first gpu-drawn widget to a window that is already
        # up makes Qt rebuild that window, which can blink.
        if not self.isVisible() and self._wants_visualizer():
            self._ensure_visualizer()
        geo = screen.geometry() if screen is not None else None
        sw = geo.width() if geo is not None else 1920
        sh = geo.height() if geo is not None else 1080
        art_px = min(int(sh * 0.50), int(sw * 0.38))
        self._art_base = max(200, int(art_px / _scale.factor()))
        # With no pane up the art takes the middle of the screen and a
        # little more room.
        self._art_base_solo = max(self._art_base + 1,
                                  int(self._art_base * 1.08))
        self._pane_w = int(sw * 0.40)
        solo = self._pane not in ("lyrics", "queue")
        self.art.set_base_size(self._art_base_solo if solo
                               else self._art_base)
        self._lyrics_host.setFixedWidth(0 if solo else self._pane_w)
        self._lyrics_host.setVisible(not solo)
        # Pin the side panes to the art column's visual band (art plus
        # its caption) so lyrics/queue sit parallel with the art instead
        # of running from the top edge. Fixed, not max: between the
        # host's centering stretches a max-height pane collapses to its
        # sizeHint (a squeezed strip). Derived from the same numbers as
        # the art tile — its width() is stale until the next layout pass.
        band = _scale.px(self._art_base) + _scale.px(120)
        self.lyrics_panel.setFixedHeight(band)
        self.queue_view.setFixedHeight(band)
        self._pin_label_widths()
        # Re-elide against the new art width.
        if self._raw_title:
            self._set_label(self.title_lbl, self._raw_title,
                            "scramble/fs-title", False)
        if self._raw_artist:
            self._set_label(self.artist_lbl, self._raw_artist,
                            "scramble/fs-artist", False)

    # ---------- settings plumbing ----------

    def _settings(self):
        s = getattr(self._window, "_settings", None)
        if s is None:
            # Bare test construction — defaults, not a disk read per call.
            s = getattr(self, "_fallback_settings", None)
            if s is None:
                from .. import settings as settings_module
                s = settings_module.Settings()
                self._fallback_settings = s
        return s

    def _set_setting(self, field: str, value) -> None:
        s = getattr(self._window, "_settings", None)
        if s is not None:
            setattr(s, field, value)
            try:
                from .. import settings as settings_module
                settings_module.save(s)
            except Exception:
                pass
        else:
            setattr(self._settings(), field, value)
        self.apply_settings()

    def resolved_backdrop_style(self) -> str:
        # backdrops.resolve owns follow: this surface mirrors the main
        # window's whole look, backdrop toggle included (mini diverges).
        s = self._settings()
        return backdrops.resolve(
            s.fullscreen_backdrop_style,
            adaptive_on=bool(s.adaptive_background),
            surface="fullscreen",
            main_style=s.adaptive_background_style,
        )

    def apply_settings(self) -> None:
        """Push fullscreen_* settings into the widgets. Called on every
        show and after every context-menu change."""
        s = self._settings()
        # A visualizer takes the backdrop's place: it covers all of it,
        # so the backdrop underneath stops drawing and stops pulsing.
        vis_on = self._sync_visualizer()
        style = self.resolved_backdrop_style()
        if style == "off" or vis_on:
            self.central_bg.set_enabled(False)
        else:
            self.central_bg.set_style(style)
            self.central_bg.set_enabled(True)
        self.central_bg.set_motion(s.motion or "lite")

        # The pulse consumer is only held while we're actually on screen.
        # Modes are exclusive, so sharing the mini's gate is safe.
        ambient = getattr(self._window, "_ambient", None)
        if ambient is not None:
            ambient.set_mini_active(
                bool(s.fullscreen_pulse)
                and style != "off"
                and not vis_on
                and self.isVisible()
            )

    # ---------- lifecycle ----------

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.apply_settings()
        # Snap, don't animate — the remembered pane should simply be
        # there when the mode opens.
        self._apply_pane(self._settings().fullscreen_pane or "lyrics",
                         persist=False, animate=False)
        self._zen_wake(snap=True)
        self._zen_timer.start()
        self._reconcile_inhibit()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._zen_timer.stop()
        self._zen_wake(snap=True)
        ambient = getattr(self._window, "_ambient", None)
        if ambient is not None:
            ambient.set_mini_active(False)
        self._reconcile_visualizer()
        self._reconcile_inhibit()

    def closeEvent(self, event) -> None:
        # A compositor close means "give me tide back", not "quit" —
        # never leave the app running headless. Same rule as the mini.
        self._inhibitor.set_active(False)
        if not getattr(self._window, "_wants_quit", False) and self._window.isHidden():
            event.ignore()
            self._request_exit()
            return
        super().closeEvent(event)

    # ---------- data slots (queue / player / theme) ----------

    def refresh_glyphs(self) -> None:
        """The mini's refresh_glyphs contract — re-derive the
        construction-time static glyphs so a personality flip lands. The
        pane tabs and exit (♫ / ≡ / ✕) are surface literals, not keys."""
        _g = glyphs.glyph
        # Glyph-only button: the glyph doubles as the bracket label.
        self.shuffle_btn.setLabel(_g("shuffle"))
        self.shuffle_btn.setGlyph(_g("shuffle"))
        self.prev_btn.setGlyph(_g("prev"))
        self.next_btn.setGlyph(_g("next"))

    def sync_now(self, track, duration, position, state, liked) -> None:
        """Full refresh, called right before every show so a fullscreen
        opened mid-song is correct on frame one."""
        self.refresh_glyphs()
        self._sync_volume_face()
        self._sync_playback_controls()
        self._apply_track(track, animate=False)
        self.progress.setDuration(duration or 0.0)
        self.progress.setPosition(position or 0.0)
        self._update_time(position or 0.0, duration or 0.0)
        self._on_state(state)
        self.set_liked(liked)
        try:
            self.set_nav_enabled(self._window.prev_btn.isEnabled(),
                                 self._window.next_btn.isEnabled())
            self.set_like_enabled(self._window.like_btn.isEnabled())
        except RuntimeError:
            pass
        if self._pane == "lyrics":
            self.lyrics_panel.show_for(track)
            self.lyrics_panel.update_position(position or 0.0)
        elif self._pane == "queue":
            self._scroll_queue_to_current()

    def _on_track_changed(self, track) -> None:
        if not self.isVisible():
            return
        if self._vis is not None:
            self._vis.new_song()
        self._apply_track(track, animate=True)
        if self._pane == "lyrics":
            self.lyrics_panel.show_for(track)
        elif self._pane == "queue":
            # Rows repaint via the model's own dataChanged; just keep
            # the current one in the middle of the band.
            self._scroll_queue_to_current()

    def _apply_track(self, track, animate: bool = True) -> None:
        if track is None:
            self._raw_title = ""
            self._raw_artist = ""
            self._art_url = None
            self._art_image = None
            self.title_lbl.setText(theming.phrase("nothing playing"))
            self.artist_lbl.setText("")
            self.art.setImage(None)
            self.central_bg.set_art(None)
            self._dress_visualizer()
            self.progress.reset()
            self._update_time(0.0, 0.0)
            return
        self._raw_title = track.title or ""
        self._raw_artist = track.artists or ""
        self._set_label(self.title_lbl, self._raw_title, "scramble/fs-title",
                        animate)
        self._set_label(self.artist_lbl, self._raw_artist,
                        "scramble/fs-artist", animate)
        url = track.thumbnail or ""
        self._art_url = url or None
        if not url:
            self._art_image = None
            self.art.setImage(None)
            self.central_bg.set_art(None)
            self._dress_visualizer()
        else:
            img = art_cache.cache().request(
                url, lambda image, url=url: self._on_art_ready(url, image)
            )
            if img is not None:
                self._on_art_ready(url, img)

    def _on_art_ready(self, url: str, image) -> None:
        if url != self._art_url:
            return
        self.art.setImage(image)
        # The liquid backdrop melts the cover itself; harmless for the rest.
        self.central_bg.set_art(image)
        # The visualizer paints in the cover's colours.
        self._art_image = image
        self._dress_visualizer()

    def _set_label(self, label: QLabel, text: str, kind: str,
                   animate: bool) -> None:
        shown = self._elide(label, theming.styled_case(text))  # the song's, not tide's
        # Pinned to the art width like the mini's — same rescue.
        label.setToolTip(text)
        if animate:
            text_fx.animate_label(label, shown, owner=self, kind=kind)
        else:
            label.setText(shown)

    def _elide(self, label: QLabel, text: str) -> str:
        fm = QFontMetrics(label.font())
        return fm.elidedText(text, Qt.ElideRight, self.art.width())

    def _pin_label_widths(self) -> None:
        # Pinned to the art so a long title elides instead of shoving the
        # lyrics pane around (see the mini's window-spazz war story).
        w = self.art.width()
        for lbl in (self.title_lbl, self.artist_lbl):
            lbl.setFixedWidth(w)

    def _on_state(self, state) -> None:
        if state == PlayState.PLAYING:
            self.play_btn.setLabel("pause")
            # ▮▮ not ⏸ — same-font baseline alignment; see glyphs.py.
            self.play_btn.setGlyph(glyphs.glyph("pause"))
        elif state == PlayState.LOADING:
            self.play_btn.setLabel(glyphs.glyph("loading"))
            self.play_btn.setGlyph(glyphs.glyph("loading"))
        else:
            self.play_btn.setLabel("play")
            self.play_btn.setGlyph(glyphs.glyph("play"))
        self._reconcile_visualizer()
        self._reconcile_inhibit()

    def _on_position(self, secs: float) -> None:
        if not self.isVisible():
            return
        duration = self._window.player.duration
        self.progress.setPosition(secs)
        self._update_time(secs, duration)
        if self._pane != "lyrics":
            return
        # Karaoke interpolates the active word per tick, so it gets every
        # update; the line list only needs ~4 Hz.
        if self.lyrics_panel._karaoke_mode:
            self._last_lyrics_pos = secs
            self.lyrics_panel.update_position(secs)
        elif abs(secs - self._last_lyrics_pos) >= 0.25:
            self._last_lyrics_pos = secs
            self.lyrics_panel.update_position(secs)

    def _on_duration(self, secs: float) -> None:
        if not self.isVisible():
            return
        self.progress.setDuration(secs)
        self._update_time(self._window._last_position, secs)

    def _update_time(self, pos: float, dur: float) -> None:
        self.time_lbl.setText(f"{_mmss(pos)} / {_mmss(dur)}")

    def _on_theme(self, _theme) -> None:
        # Art rescales on ui_scale changes (its own theme handler runs
        # first, so its width is current here) — keep the pins in step.
        self._pin_label_widths()
        self._apply_text_styles()
        if self._raw_title:
            self._set_label(self.title_lbl, self._raw_title,
                            "scramble/fs-title", False)
        if self._raw_artist:
            self._set_label(self.artist_lbl, self._raw_artist,
                            "scramble/fs-artist", False)
        if self._visualizer_on():
            # Its fallback colours and the veil behind the controls are
            # the theme's; so are the numbers the text-colour pass reads.
            self._theme_visualizer()
            self._dress_visualizer()

    def _apply_text_styles(self) -> None:
        # Big glanceable type, themed by token. Per-widget styles (not
        # `class` properties) because the sizes here are this surface's
        # own, like the karaoke widget does it.
        theme = theming.manager().current_effective()
        fg = theme.token("fg", "#e6e6e6") if theme else "#e6e6e6"
        dim = theme.token("dim", "#6f6f6f") if theme else "#6f6f6f"
        self.title_lbl.setStyleSheet(
            f"color: {fg}; background: transparent; "
            f"font-size: {_scale.round_pt(19)}pt; font-weight: 700;"
        )
        self.artist_lbl.setStyleSheet(
            f"color: {dim}; background: transparent; "
            f"font-size: {_scale.round_pt(13)}pt;"
        )

    # ---------- volume / speed ----------

    def _sync_volume_face(self) -> None:
        """Follow the strip's volume variant (blocks, spring, knob …); the
        strip builder can change it while this window is hidden."""
        slug = getattr(self._window, "_slot_volume", "") or "blocks"
        if slug == self._volume_slug:
            return
        new = make_volume(slug)
        new.volume_changed.connect(self._on_volume_picked)
        self._bottom_layout.replaceWidget(self.volume, new)
        self.volume.deleteLater()
        self.volume = new
        self._volume_slug = slug
        self._install_wake_filters()

    def _sync_playback_controls(self) -> None:
        try:
            self.set_volume(self._window.volume.volume())
            self.set_speed(self._window.speed_btn.speed())
            self.set_speed_supported(
                self._window.speed_btn.backend_supported())
        except (AttributeError, RuntimeError):
            pass

    def set_volume(self, value: int) -> None:
        """Main window → here. Display only, never re-emits."""
        self.volume.setVolume(int(value), emit=False)
        key = "speaker_off" if int(value) <= 0 else "speaker"
        if self.speaker_btn.iconKey() != key:
            self.speaker_btn.setIconKey(key)

    def set_speed(self, value: float) -> None:
        self.speed_btn.set_speed(float(value), emit=False)

    def set_speed_supported(self, supported: bool) -> None:
        self.speed_btn.set_backend_supported(bool(supported))

    def _on_volume_picked(self, value: int) -> None:
        self._window.volume.setVolume(int(value))

    def _on_speed_picked(self, value: float) -> None:
        self._window.speed_btn.set_speed(float(value))

    # ---------- like / nav state pushed by MainWindow ----------

    def set_liked(self, liked: bool) -> None:
        glyph = glyphs.glyph("like_on" if liked else "like_off")
        self.like_btn.setLabel(glyph)
        self.like_btn.setGlyph(glyph)
        # modern: a liked song's heart takes the accent, like shuffle on
        self.like_btn.setActiveState(bool(liked), modern_only=True)

    def set_like_enabled(self, enabled: bool) -> None:
        self.like_btn.setEnabled(bool(enabled))

    def set_nav_enabled(self, prev_ok: bool, next_ok: bool) -> None:
        self.prev_btn.setEnabled(bool(prev_ok))
        self.next_btn.setEnabled(bool(next_ok))

    def set_modes(self, shuffle_on: bool, repeat_mode) -> None:
        from ..queue import RepeatMode
        mode = RepeatMode.parse(repeat_mode)
        self.shuffle_btn.setActiveState(bool(shuffle_on))
        self.repeat_btn.setActiveState(mode is not RepeatMode.OFF)
        glyph = glyphs.glyph(
            "repeat_one" if mode is RepeatMode.ONE else "repeat")
        self.repeat_btn.setLabel(glyph)
        self.repeat_btn.setGlyph(glyph)

    # ---------- ambient pulse fan-in ----------

    def set_pulse(self, level: float) -> None:
        """AmbientController target hook — the backdrop swells with the
        actual bass envelope, same as the mini and the main surface."""
        self.central_bg.set_pulse(level)

    # ---------- visualizer ----------

    def _visualizer_slug(self) -> str:
        return fs_vis.normalise(self._settings().fullscreen_visualizer)

    def _wants_visualizer(self) -> bool:
        return (self._visualizer_slug() != fs_vis.OFF and fs_vis.available()
                and not self._vis_failed)

    def _visualizer_on(self) -> bool:
        return self._vis is not None and self._wants_visualizer()

    def _next_visualizer(self) -> None:
        self._set_visualizer(fs_vis.step(self._visualizer_slug(), 1))

    def _prev_visualizer(self) -> None:
        self._set_visualizer(fs_vis.step(self._visualizer_slug(), -1))

    def _set_visualizer(self, slug: str) -> None:
        print(f"[fullscreen] visualizer: {self._visualizer_slug()} -> "
              f"{fs_vis.normalise(slug)}", file=sys.stderr)
        self._set_setting("fullscreen_visualizer", fs_vis.normalise(slug))
        self._announce_visualizer()

    def _announce_visualizer(self) -> None:
        """Name what just came up, where the eye already is when the
        controls are showing, and bring the controls up to show it."""
        slug = self._visualizer_slug()
        if slug == fs_vis.OFF:
            text = "visualizer off"
        elif not fs_vis.available():
            text = "visualizers need qt 6.7 or newer"
        elif self._vis_failed:
            text = "this graphics card can't draw visualizers"
        else:
            text = f"{slug}: {fs_vis.blurb(slug)}"
        self._vis_note.setText(theming.phrase(text))
        self._vis_note_timer.start()
        self._zen_wake()
        if self.isVisible():
            self._zen_timer.start()

    def _clear_vis_note(self) -> None:
        self._vis_note.setText("")

    def _ensure_visualizer(self):
        if self._vis is not None:
            return self._vis
        # Made with no parent and then given one. Qt only switches a
        # window that is already up over to gpu compositing when a widget
        # it already knows to be gpu-drawn is moved into it; a widget
        # built straight into the window is seen too early for that, and
        # then can never draw.
        vis = fs_vis.FsVisualizer()
        vis.hide()
        vis.setParent(self.central_bg)
        vis.overlay_provider = self._vis_overlay
        vis.failed.connect(self._on_vis_failed)
        vis.audio.set_clock_provider(self._beat_clock)
        feed = audio_capture.feed()
        feed.bands_updated.connect(self._on_vis_bands)
        feed.waveform_updated.connect(self._on_vis_wave)
        feed.pulse_updated.connect(self._on_vis_pulse)
        self._vis = vis
        return vis

    def _beat_clock(self):
        ambient = getattr(self._window, "_ambient", None)
        return ambient.beat_clock() if ambient is not None else None

    def _sync_visualizer(self) -> bool:
        """Bring the visualizer in line with the setting. True when one
        is (now) up and has taken the backdrop's place."""
        self.vis_btn.setActiveState(self._wants_visualizer())
        if not self._wants_visualizer():
            if self._vis is not None:
                self._vis.stop()
                self._vis.hide()
                self.central_bg.set_ink_cover(None)
            self._reconcile_visualizer()
            return False
        vis = self._ensure_visualizer()
        fresh = not vis.isVisible()
        vis.set_scene(self._visualizer_slug(), fade=not fresh)
        vis.set_motion(self._settings().motion or "lite")
        self._theme_visualizer()
        self._dress_visualizer(snap=fresh)
        vis.setGeometry(self.central_bg.rect())
        # Under the content, over the backdrop's own paint.
        vis.lower()
        vis.show()
        self._reconcile_visualizer()
        return True

    def _theme_visualizer(self) -> None:
        """The theme's part: the colour behind the control bars, and what
        text over the picture is told about its brightness."""
        theme = theming.manager().current_effective()
        bg = QColor(theme.token("bg", "#0b0b0b") if theme else "#0b0b0b")
        if not bg.isValid():
            bg = QColor("#0b0b0b")
        self._vis.set_veil(bg)
        v = fs_vis.VEIL
        rest = 1.0 - v
        low = QColor.fromRgbF(bg.redF() * v, bg.greenF() * v, bg.blueF() * v)
        high = QColor.fromRgbF(bg.redF() * v + rest, bg.greenF() * v + rest,
                               bg.blueF() * v + rest)
        cap = QColor.fromRgbF(fs_vis.TEXT_CAP, fs_vis.TEXT_CAP, fs_vis.TEXT_CAP)
        self._vis_ink = (
            # behind the control bars: the theme's bg with some picture in it
            (contrast.apca_y(low), contrast.apca_y(high)),
            # behind the lyrics and the title: black up to the cap
            (0.0, contrast.apca_y(cap)),
        )
        self.central_bg.set_ink_cover(self._vis_ink_range)

    def _vis_ink_range(self, rect):
        """CentralBg.ink_range, answered for the visualizer: how dark and
        how bright the picture can be under ``rect``. The shader holds
        itself to the same numbers (fs_vis.TEXT_CAP / VEIL)."""
        if self._vis_ink is None:
            return None
        y = rect.center().y()
        top = self._top_bar.mapTo(self.central_bg, QPoint(0, 0)).y() \
            + self._top_bar.height()
        bottom = self._bottom_bar.mapTo(self.central_bg, QPoint(0, 0)).y()
        return self._vis_ink[0] if (y <= top or y >= bottom) else self._vis_ink[1]

    def _vis_overlay(self):
        """What sits on top of the picture right now, for its shader:
        the pane, the title block and the cover as (x0, y0, x1, y1), the
        two bars' depths, and how visible the bars are."""
        if self._vis_boxes is not None:
            return (*self._vis_boxes, float(self._top_eff.opacity()))
        host = self.central_bg

        def box(*widgets):
            x0 = y0 = math.inf
            x1 = y1 = -math.inf
            for w in widgets:
                if not w.isVisible() or w.width() <= 0:
                    continue
                at = w.mapTo(host, QPoint(0, 0))
                x0, y0 = min(x0, at.x()), min(y0, at.y())
                x1, y1 = max(x1, at.x() + w.width()), max(y1, at.y() + w.height())
            return (x0, y0, x1, y1) if x1 > x0 else None

        pane = None
        if self._lyrics_host.isVisible() and self._lyrics_host.width() > 8:
            pane = box(self.lyrics_panel, self.queue_view)
        top = self._top_bar.mapTo(host, QPoint(0, 0)).y() + self._top_bar.height()
        bottom = host.height() - self._bottom_bar.mapTo(host, QPoint(0, 0)).y()
        self._vis_boxes = (
            (pane, box(self.title_lbl, self.artist_lbl), box(self.art)),
            float(top), float(bottom))
        return (*self._vis_boxes, float(self._top_eff.opacity()))

    def _dress_visualizer(self, snap: bool = False) -> None:
        """Colours: the cover's, or the theme's accents when there is no
        cover or it is grey."""
        if self._vis is None:
            return
        theme = theming.manager().current_effective()
        accent = QColor(theme.token("accent", "#d4b95e") if theme else "#d4b95e")
        alt = QColor(theme.token("accent_alt", "") if theme else "")
        if not accent.isValid():
            accent = QColor("#d4b95e")
        if not alt.isValid():
            alt = accent.lighter(135)
        self._vis.set_art(self._art_image, (accent, alt), snap=snap)

    def _reconcile_visualizer(self) -> None:
        """Hold the capture and the beat clock only while a visualizer is
        on screen, and run its frames only while music plays."""
        on = self._visualizer_on() and self.isVisible()
        feed = audio_capture.feed()
        if on and not self._vis_feeding and audio_capture.CAN_CAPTURE:
            source = getattr(self._settings(), "audio_device", "") or None
            feed.add_consumer(_VIS_CONSUMER, source=source)
            self._vis_feeding = True
            self._vis_bands_at = time.monotonic()
            self._vis_retry_at = self._vis_bands_at
            self._vis_restarts = 0
        elif not on and self._vis_feeding:
            feed.remove_consumer(_VIS_CONSUMER)
            self._vis_feeding = False
        ambient = getattr(self._window, "_ambient", None)
        if ambient is not None and hasattr(ambient, "set_watching"):
            ambient.set_watching(_VIS_CONSUMER, on)
        try:
            playing = self._window.player.state == PlayState.PLAYING
        except Exception:
            playing = False
        if self._vis is not None:
            self._vis.set_running(on and playing)
        if on and playing:
            if not self._vis_watchdog.isActive():
                self._vis_bands_at = time.monotonic()
                self._vis_watchdog.start()
        else:
            self._vis_watchdog.stop()

    def _check_vis_capture(self) -> None:
        """Once a second while a visualizer plays: restart a capture that
        stopped, nudge one that has gone quiet. With no capture at all
        the scenes carry on from the beat map."""
        if not self._vis_feeding:
            return
        now = time.monotonic()
        feed = audio_capture.feed()
        if not feed.running:
            if (now - self._vis_retry_at >= _VIS_RETRY_S
                    and self._vis_restarts < _VIS_RESTARTS):
                self._vis_restarts += 1
                self._vis_retry_at = now
                self._vis_bands_at = now
                source = getattr(self._settings(), "audio_device", "") or None
                feed.add_consumer(_VIS_CONSUMER, source=source)
            return
        if (now - self._vis_bands_at >= _VIS_STALL_S
                and now - self._vis_retry_at >= _VIS_RETRY_S):
            self._vis_retry_at = now
            self._vis_bands_at = now
            try:
                feed.retarget()
            except Exception:
                pass

    def _on_vis_bands(self, bands) -> None:
        if self._vis_feeding:
            now = time.monotonic()
            self._vis_bands_at = now
            self._vis.audio.push_bands(bands, now)

    def _on_vis_wave(self, wave) -> None:
        if self._vis_feeding:
            self._vis.audio.push_wave(wave, time.monotonic())

    def _on_vis_pulse(self, level: float) -> None:
        if self._vis_feeding:
            self._vis.audio.push_pulse(level, time.monotonic())

    def _on_vis_failed(self, _why: str) -> None:
        """The card (or its driver) can't draw it. Carry on as if it were
        off, keep the saved choice, and say so once."""
        self._vis_failed = True
        # Not from inside the widget's own paint.
        QTimer.singleShot(0, self._after_vis_failed)

    def _after_vis_failed(self) -> None:
        self.apply_settings()
        self._announce_visualizer()

    # ---------- side panes (lyrics / queue) ----------

    def _on_lyrics_btn(self) -> None:
        self._apply_pane("off" if self._pane == "lyrics" else "lyrics")

    def _on_queue_btn(self) -> None:
        self._apply_pane("off" if self._pane == "queue" else "queue")

    def _apply_pane(self, pane: str, persist: bool = True,
                    animate: bool = True) -> None:
        pane = pane if pane in ("lyrics", "queue", "off") else "lyrics"
        was_open = self._pane in ("lyrics", "queue")
        self._pane = pane
        # Hide first, show second. Both panes are pinned to the band
        # height; an instant with both visible stacks them and spikes
        # the layout minimum past the screen, which grew the window and
        # shoved the whole surface down (the reported shift).
        if pane != "lyrics":
            self.lyrics_panel.hide()
        if pane != "queue":
            self.queue_view.hide()
        if pane == "lyrics":
            self.lyrics_panel.show()
        elif pane == "queue":
            self.queue_view.show()
        self.lyrics_btn.setActiveState(pane == "lyrics")
        self.queue_btn.setActiveState(pane == "queue")
        open_ = pane in ("lyrics", "queue")
        if open_ != was_open or self._lyrics_host.isVisible() != open_:
            self._animate_pane(open_, animate=animate)
        if pane == "lyrics":
            self.lyrics_panel.show_for(getattr(self._window, "_current", None))
            self.lyrics_panel.update_position(
                getattr(self._window, "_last_position", 0.0))
        elif pane == "queue":
            self._scroll_queue_to_current()
        if persist and (self._settings().fullscreen_pane or "lyrics") != pane:
            self._set_setting("fullscreen_pane", pane)

    def _animate_pane(self, open_: bool, animate: bool = True) -> None:
        """Slide the pane host open/closed and let the art follow: pane
        gone, the art glides to the true center and grows a touch; pane
        back, it returns. One animated width drives the whole move — the
        center row has no trailing stretch, so the collapsing host IS
        the centering."""
        if self._pane_anim is not None:
            self._pane_anim.stop()
            self._pane_anim = None
        start_w = self._lyrics_host.width() if self._lyrics_host.isVisible() else 0
        end_w = self._pane_w if open_ else 0
        start_a = self.art._base_size
        end_a = self._art_base if open_ else self._art_base_solo
        if open_:
            self._lyrics_host.show()
        if (not animate
                or motion_module.intensity() == motion_module.Intensity.OFF):
            self._lyrics_host.setFixedWidth(end_w)
            self.art.set_base_size(end_a)
            if not open_:
                self._lyrics_host.hide()
            self._finish_pane_move()
            return

        def _tick(t) -> None:
            t = float(t)
            self._lyrics_host.setFixedWidth(
                round(start_w + (end_w - start_w) * t))
            self.art.set_base_size(round(start_a + (end_a - start_a) * t))
            self._pin_label_widths()

        def _done() -> None:
            self._pane_anim = None
            if not open_:
                self._lyrics_host.hide()
            self._finish_pane_move()

        # out_strong, never the spring: this width drives the art size,
        # and an overshoot would poke the art past its band.
        self._pane_anim = motion_module.value_lerp(
            0.0, 1.0,
            on_update=_tick,
            dur=motion_module.dur("med"),
            easing=motion_module.ease("out_strong"),
            on_done=_done,
            owner=self, kind="pane",
        )

    def _finish_pane_move(self) -> None:
        # Re-pin and re-elide against the settled art width.
        self._pin_label_widths()
        if self._raw_title:
            self._set_label(self.title_lbl, self._raw_title,
                            "scramble/fs-title", False)
        if self._raw_artist:
            self._set_label(self.artist_lbl, self._raw_artist,
                            "scramble/fs-artist", False)

    def _scroll_queue_to_current(self) -> None:
        q = self._window.queue
        row = q.current_index
        if 0 <= row < q.rowCount():
            self.queue_view.scrollTo(q.index(row), QListView.PositionAtCenter)

    def _toggle_karaoke(self) -> None:
        # Route through the panel's own (hidden) checkbox so the mode
        # state lives in exactly one place. Turning it on wants the
        # lyrics on screen, so the pane follows.
        check = self.lyrics_panel.karaoke_check
        turning_on = not check.isChecked()
        if turning_on and self._pane != "lyrics":
            self._apply_pane("lyrics")
        check.setChecked(turning_on)

    # ---------- zen (chrome + cursor fade away) ----------

    def _install_wake_filters(self) -> None:
        for w in [self] + self.findChildren(QWidget):
            w.removeEventFilter(self)
            w.installEventFilter(self)
            w.setMouseTracking(True)

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if kind in (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.Hide):
            self._vis_boxes = None
            if (kind == QEvent.Resize and obj is self.central_bg
                    and self._vis is not None):
                self._vis.setGeometry(self.central_bg.rect())
        if event.type() in (QEvent.MouseMove, QEvent.Enter,
                            QEvent.MouseButtonPress, QEvent.Wheel,
                            QEvent.HoverMove):
            self._zen_wake()
            if self.isVisible():
                self._zen_timer.start()
        return super().eventFilter(obj, event)

    def _animate_chrome(self, to: float) -> None:
        # Same cancel + OFF-snap fade as the mini's _animate_zen.
        self._zen_anim = motion_module.value_lerp(
            float(self._top_eff.opacity()), float(to),
            on_update=self._on_chrome_opacity,
            dur=motion_module.dur("med"),
            owner=self, kind="chrome",
        )

    def _on_chrome_opacity(self, value) -> None:
        self._top_eff.setOpacity(float(value))
        self._bottom_eff.setOpacity(float(value))

    def _zen_sleep(self) -> None:
        # the menu deletes itself on close, and asking a deleted one raises
        if self._menu is not None and isValid(self._menu) and self._menu.isVisible():
            return
        popover = getattr(self.speed_btn, "_popover", None)
        if popover is not None and popover.isVisible():
            return
        if self._zen_asleep:
            return
        self._zen_asleep = True
        self._animate_chrome(0.0)
        # The cursor goes with the chrome — a parked arrow over the art
        # ruins the whole "ambient display" read.
        self.setCursor(Qt.BlankCursor)
        self.art.setCursor(Qt.BlankCursor)

    def _zen_wake(self, snap: bool = False) -> None:
        if not self._zen_asleep and self._zen_anim is None:
            return
        self._zen_asleep = False
        self.unsetCursor()
        self.art.setCursor(Qt.PointingHandCursor)
        if snap:
            if self._zen_anim is not None:
                self._zen_anim.stop()
                self._zen_anim = None
            self._top_eff.setOpacity(1.0)
            self._bottom_eff.setOpacity(1.0)
        else:
            self._animate_chrome(1.0)

    # ---------- interaction ----------

    def _request_exit(self) -> None:
        # Deferred: reached from mouse handlers / shortcuts; hiding
        # windows inside the emission is the PySide6+py3.14 crash pattern.
        QTimer.singleShot(0, self._window.exit_fullscreen_mode)

    def _request_mini(self) -> None:
        QTimer.singleShot(0, lambda: self._window.set_mini_mode(True))

    def _on_seek_requested(self, seconds: float) -> None:
        self._window.player.seek(seconds)

    def _reconcile_inhibit(self) -> None:
        try:
            playing = self._window.player.state == PlayState.PLAYING
        except Exception:
            playing = False
        self._inhibitor.set_active(self.isVisible() and playing)

    # ---------- context menu ----------

    def _on_context_menu(self, pos) -> None:
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        self._fill_menu(menu)
        self._menu = menu
        # popup() is non-blocking — no modal-from-handler hazard.
        menu.popup(self.mapToGlobal(pos))

    def _fill_menu(self, menu: QMenu) -> None:
        """This surface's own items. The lyrics pane's menu adds them
        under its lyric items (LyricsView.set_menu_extra)."""
        s = self._settings()

        backdrop = menu.addMenu(theming.phrase("backdrop"))
        current_style = s.fullscreen_backdrop_style or "follow"
        for label, slug in _BACKDROP_CHOICES:
            act = QAction(theming.phrase(label), backdrop)
            act.setCheckable(True)
            act.setChecked(slug == current_style)
            act.triggered.connect(
                lambda _checked=False, slug=slug:
                self._set_setting("fullscreen_backdrop_style", slug)
            )
            backdrop.addAction(act)

        vis_menu = menu.addMenu(theming.phrase("visualizer"))
        vis_menu.setToolTipsVisible(True)
        current_vis = self._visualizer_slug()
        can_draw = fs_vis.available() and not self._vis_failed
        for slug in fs_vis.slugs():
            act = QAction(theming.phrase(slug), vis_menu)
            act.setCheckable(True)
            act.setChecked(slug == current_vis)
            act.setToolTip(theming.phrase(fs_vis.blurb(slug)))
            act.setEnabled(can_draw or slug == fs_vis.OFF)
            act.triggered.connect(
                lambda _checked=False, slug=slug: self._set_visualizer(slug)
            )
            vis_menu.addAction(act)
        vis_menu.addSeparator()
        nxt = QAction(theming.phrase("next (v)"), vis_menu)
        nxt.setEnabled(can_draw)
        nxt.triggered.connect(lambda _checked=False: self._next_visualizer())
        vis_menu.addAction(nxt)

        menu.addSeparator()
        lyr = QAction(theming.phrase("lyrics pane"), menu)
        lyr.setCheckable(True)
        lyr.setChecked(self._pane == "lyrics")
        lyr.triggered.connect(lambda _checked=False: self._on_lyrics_btn())
        menu.addAction(lyr)
        que = QAction(theming.phrase("queue pane"), menu)
        que.setCheckable(True)
        que.setChecked(self._pane == "queue")
        que.triggered.connect(lambda _checked=False: self._on_queue_btn())
        menu.addAction(que)
        kar = QAction(theming.phrase("karaoke mode"), menu)
        kar.setCheckable(True)
        kar.setChecked(self.lyrics_panel.karaoke_check.isChecked())
        kar.triggered.connect(lambda _checked=False: self._toggle_karaoke())
        menu.addAction(kar)
        pulse = QAction(theming.phrase("bass pulse"), menu)
        pulse.setCheckable(True)
        pulse.setChecked(bool(s.fullscreen_pulse))
        pulse.triggered.connect(
            lambda checked=False:
            self._set_setting("fullscreen_pulse", bool(checked))
        )
        menu.addAction(pulse)

        menu.addSeparator()
        exit_act = QAction(theming.phrase("exit fullscreen"), menu)
        exit_act.triggered.connect(self._request_exit)
        menu.addAction(exit_act)
