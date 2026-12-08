"""Main window: search + results + queue + now-playing strip."""
from __future__ import annotations

import sys
import time
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QThread,
    QTimer,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QImage,
    QKeySequence,
    QShortcut,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from . import smooth_scroll
from .. import api, cache, glyphs, history as history_module, layout as layout_module, qthreads, session as session_module, theming
from ..player import PlayState, Player
from ..playback import PlaybackRouter
from ..playback.prefetch import StreamPrefetch
from ..sources import StreamRef, registry as source_registry
from ..queue import Queue, RepeatMode, Role
from .album import AlbumView
from .artist import ArtistView
from . import legibility
from .headings import Heading, line_heading
from .history import HistoryView
from .library import LibraryView
from .loading_indicator import LoadingIndicator
from .lyrics import LyricsView
from .track_row import TrackRowDelegate
from .variants import (
    make_album_art,
    make_controls,
    make_now_label,
    make_progress,
    make_volume,
)
from .visualizer import VisualizerView
from .widgets import AlbumArt, BracketButton, MonoProgress, MonoVolume, NowPlayingLabel


# ---------- background workers ----------


class _SearchWorker(QObject):
    done = Signal(int, str, list)   # request gen, filter, results
    failed = Signal(int, str)       # request gen, error

    def __init__(self, api_obj: api.Api, query: str, filter_: str, gen: int) -> None:
        super().__init__()
        self.api = api_obj
        self.query = query
        self.filter = filter_
        self.gen = gen

    def run(self) -> None:
        try:
            supports = getattr(self.api, "supports", lambda _c: True)
            if self.filter == "albums":
                if not supports("albums"):
                    self.done.emit(self.gen, self.filter, [])
                    return
                out = self.api.search_albums(self.query)
            elif self.filter == "artists":
                if not supports("artists"):
                    self.done.emit(self.gen, self.filter, [])
                    return
                out = self.api.search_artists(self.query)
            elif self.filter == "videos":
                if not supports("videos"):
                    self.done.emit(self.gen, self.filter, [])
                    return
                out = self.api.search_videos(self.query)
            elif self.filter == "playlists":
                if not supports("playlist_search"):
                    self.done.emit(self.gen, self.filter, [])
                    return
                out = self.api.search_playlists(self.query)
            else:
                out = self.api.search_songs(self.query)
            self.done.emit(self.gen, self.filter, out)
        except Exception as exc:
            self.failed.emit(self.gen, str(exc))


class _FederatedSearchWorker(QObject):
    """Fan-out search across all enabled sources, merge as each returns.

    Songs-only — albums/artists/videos vary too much per source to merge
    meaningfully in v1.2.0 (and several sources don't expose them at all).
    """

    partial = Signal(str, list)         # source slug, tracks
    done = Signal(int, str, list)        # request gen, filter, all_tracks
    failed = Signal(int, str)            # request gen, error

    def __init__(self, query: str, gen: int) -> None:
        super().__init__()
        self.query = query
        self.gen = gen
        self._collected: list = []
        self._remaining: int = 0
        self._lock_remaining = False

    def run(self) -> None:
        from PySide6.QtCore import QRunnable, QThreadPool
        from ..sources import registry as _registry
        sources = _registry().enabled_sources()
        if not sources:
            self.done.emit(self.gen, "songs", [])
            return
        self._remaining = len(sources)

        outer = self

        class _One(QRunnable):
            def __init__(self_inner, source):
                super().__init__()
                self_inner.source = source

            def run(self_inner):
                try:
                    tracks = self_inner.source.search_songs(outer.query, limit=15)
                except Exception:
                    tracks = []
                outer.partial.emit(self_inner.source.slug, tracks)

        # Connect partial → accumulator BEFORE dispatch so we don't miss
        # fast returns.
        self.partial.connect(self._on_partial)
        pool = QThreadPool.globalInstance()
        for s in sources:
            pool.start(_One(s))

    def _on_partial(self, slug: str, tracks: list) -> None:
        self._collected.extend(tracks)
        self._remaining -= 1
        if self._remaining <= 0:
            self.done.emit(self.gen, "songs", list(self._collected))


class _ResolveWorker(QObject):
    # video_id, StreamRef (or its mpv-payload URL for back-compat consumers)
    resolved = Signal(str, object)
    failed = Signal(str, str)

    def __init__(self, track: api.Track) -> None:
        super().__init__()
        self.track = track
        self.video_id = track.video_id

    def run(self) -> None:
        try:
            source = source_registry().get(self.track.source or "ytmusic")
            if source is None:
                from .. import plugin_migrate
                raise RuntimeError(plugin_migrate.missing_source_line(self.track.source or ""))
            ref = source.resolve_stream(self.track)
            self.resolved.emit(self.video_id, ref)
        except Exception as exc:
            self.failed.emit(self.video_id, str(exc))


# Radio leaves out what played this recently (entries in the local
# history), so a long session doesn't loop back to the same songs.
_RADIO_RECENT_EXCLUDE = 150


class _RadioWorker(QObject):
    done = Signal(list, int)         # tracks, generation
    failed = Signal(str, int)        # message, generation

    def __init__(self, api_obj: api.Api, video_id: str, exclude: list[str],
                 depth: int = 0, gen: int = 0, mix: str = "balanced") -> None:
        super().__init__()
        self.api = api_obj
        self.video_id = video_id
        self.exclude = set(exclude)
        self.depth = depth
        self.gen = gen
        self.mix = mix

    def run(self) -> None:
        try:
            try:
                recent = history_module.read_recent(_RADIO_RECENT_EXCLUDE)
                self.exclude.update(e.video_id for e in recent if e.video_id)
            except Exception:
                pass
            tracks = self.api.get_radio(self.video_id, exclude=self.exclude,
                                        depth=self.depth, mix=self.mix)
            self.done.emit(tracks, self.gen)
        except Exception as exc:
            self.failed.emit(str(exc), self.gen)


def _like_status(track) -> bool:
    extras = getattr(track, "extras", None)
    return isinstance(extras, dict) and extras.get("likeStatus") == "LIKE"


class _RateWorker(QObject):
    done = Signal(str, bool)        # video_id, new_liked_state
    failed = Signal(str, str)       # video_id, msg

    def __init__(self, api_obj: api.Api, video_id: str, liked: bool) -> None:
        super().__init__()
        self.api = api_obj
        self.video_id = video_id
        self.liked = liked

    def run(self) -> None:
        try:
            self.api.rate_song(self.video_id, self.liked)
            self.done.emit(self.video_id, self.liked)
        except Exception as exc:
            self.failed.emit(self.video_id, str(exc))


class _LikeStateWorker(QObject):
    """asks the track's source whether it's liked. None = couldn't tell."""
    done = Signal(str, object)      # video_id, bool | None

    def __init__(self, source, video_id: str) -> None:
        super().__init__()
        self.source = source
        self.video_id = video_id

    def run(self) -> None:
        try:
            liked = self.source.is_liked(self.video_id)
        except Exception:
            liked = None
        self.done.emit(self.video_id, liked)


class _PlayStartedWorker(QObject):
    """Off-thread, once per track: fetch community insights for the strip
    when audio starts, and (opt-in, see _maybe_report_play) report the play
    to the source's own history once it has been listened to. One class,
    two moments: the window runs it with ``insights`` at the start and
    with ``report`` at the listen threshold.

    Insights emit before the report call so the strip updates without
    waiting on the second round-trip. Both halves swallow failures — a
    missing insight line or a lost history ping must never surface as a
    playback-adjacent error.
    """
    insights_ready = Signal(str, object)     # video_id, SongInsights
    done = Signal()

    def __init__(self, source, track: api.Track, report: bool,
                 insights: bool = True) -> None:
        super().__init__()
        self.source = source
        self.track = track
        self.report = report
        self.insights = insights

    def run(self) -> None:
        try:
            if self.insights and self.source.supports("insights"):
                ins = self.source.get_song_insights(self.track.video_id)
                if ins is not None:
                    self.insights_ready.emit(self.track.video_id, ins)
        except Exception:
            pass
        try:
            if self.report and self.source.supports("history_sync"):
                self.source.report_play(self.track)
        except Exception:
            pass
        self.done.emit()


class _SuggestWorker(QObject):
    done = Signal(int, str, list)   # gen, query, suggestions

    def __init__(self, api_obj: api.Api, query: str, gen: int) -> None:
        super().__init__()
        self.api = api_obj
        self.query = query
        self.gen = gen

    def run(self) -> None:
        try:
            out = self.api.get_search_suggestions_list(self.query)
        except Exception:
            out = []
        self.done.emit(self.gen, self.query, out)


class _PlaylistMutateWorker(QObject):
    """One-shot playlist write (add / create). ``fn`` returns truthy on
    success; the label is what the status bar says, already in the
    case in force (the caller phrases it)."""
    done = Signal(str)
    failed = Signal(str, str)       # label, why

    def __init__(self, fn, label: str) -> None:
        super().__init__()
        self.fn = fn
        self.label = label

    def run(self) -> None:
        try:
            if self.fn():
                self.done.emit(self.label)
            else:
                self.failed.emit(self.label, "")
        except Exception as exc:
            self.failed.emit(self.label, str(exc))


class _PlaylistFetchWorker(QObject):
    done = Signal(object)           # PlaylistDetail
    failed = Signal(str)

    def __init__(self, api_obj: api.Api, playlist_id: str) -> None:
        super().__init__()
        self.api = api_obj
        self.playlist_id = playlist_id

    def run(self) -> None:
        try:
            self.done.emit(self.api.get_playlist(self.playlist_id))
        except Exception as exc:
            self.failed.emit(str(exc))


class _DislikeWorker(QObject):
    done = Signal(str)              # video_id
    failed = Signal(str, str)       # video_id, msg

    def __init__(self, source, video_id: str) -> None:
        super().__init__()
        self.source = source
        self.video_id = video_id

    def run(self) -> None:
        try:
            self.source.dislike_song(self.video_id)
            self.done.emit(self.video_id)
        except Exception as exc:
            self.failed.emit(self.video_id, str(exc))


# ---------- keyboard shortcut actions ----------


@dataclass(frozen=True)
class ShortcutAction:
    """One rebindable keyboard action. ``run`` resolves its targets at
    fire time (attribute access, never captured widgets) so a strip
    rebuild can't strand a binding on a dead button. ``default`` is
    the shipped Qt-portable sequence; settings.keymap overrides per
    action id (missing id = default, "" = unbound)."""
    id: str
    label: str
    default: str
    group: str
    run: Callable[["MainWindow"], None]


def _nudge_speed(w: "MainWindow", direction: int) -> None:
    # Mirrors the popover's −/+; SpeedButton.set_speed handles clamping
    # + persistence.
    from .speed import SPEED_STEP
    w.speed_btn.set_speed(w.speed_btn.speed() + direction * SPEED_STEP)


# The single source of truth for every keyboard shortcut: the keymap
# editor renders this table, _wire_shortcuts builds from it, and every
# tooltip that advertises a key derives from it (binding_display), so a
# rebind can't leave stale key names in the chrome.
ACTIONS: tuple[ShortcutAction, ...] = (
    # -- navigation. Ctrl+digits mirror the rail's tab order exactly,
    # [settings] included — never skip a number relative to the rail.
    ShortcutAction("search", "focus search", "Ctrl+L", "navigation",
                   lambda w: w.search.setFocus()),
    ShortcutAction("search_alt", "focus search (alt)", "Ctrl+F", "navigation",
                   lambda w: w.search.setFocus()),
    ShortcutAction("toggle_rail", "collapse / expand the rail", "Ctrl+B",
                   "navigation", lambda w: w.toggle_nav_rail()),
    ShortcutAction("view_home", "go to home", "Ctrl+1", "navigation",
                   lambda w: w._switch_view("home")),
    ShortcutAction("view_library", "go to library", "Ctrl+2", "navigation",
                   lambda w: w._switch_view("library")),
    ShortcutAction("view_queue", "go to queue", "Ctrl+3", "navigation",
                   lambda w: w._switch_view("queue")),
    ShortcutAction("view_lyrics", "go to lyrics", "Ctrl+4", "navigation",
                   lambda w: w._switch_view("lyrics")),
    ShortcutAction("view_history", "go to history", "Ctrl+5", "navigation",
                   lambda w: w._switch_view("history")),
    ShortcutAction("view_visualizer", "go to visualizer", "Ctrl+6", "navigation",
                   lambda w: w._switch_view("visualizer")),
    ShortcutAction("view_source", "go to sources", "Ctrl+7", "navigation",
                   lambda w: w._switch_view("source")),
    ShortcutAction("view_audio_fx", "go to audio fx", "Ctrl+8", "navigation",
                   lambda w: w._switch_view("audio_fx")),
    ShortcutAction("open_settings", "open settings", "Ctrl+9", "navigation",
                   lambda w: w.open_settings()),
    ShortcutAction("open_settings_alt", "open settings (alt)", "Ctrl+,",
                   "navigation", lambda w: w.open_settings()),
    # -- playback.
    ShortcutAction("play_pause", "play / pause", "Space", "playback",
                   lambda w: w.player.toggle()),
    ShortcutAction("next_track", "next track", "Ctrl+Right", "playback",
                   lambda w: w._on_next_clicked()),
    ShortcutAction("prev_track", "previous track", "Ctrl+Left", "playback",
                   lambda w: w._on_prev_clicked()),
    ShortcutAction("volume_up", "volume up", "Ctrl+Up", "playback",
                   lambda w: w.volume.setVolume(w.volume.volume() + 5)),
    ShortcutAction("volume_down", "volume down", "Ctrl+Down", "playback",
                   lambda w: w.volume.setVolume(w.volume.volume() - 5)),
    ShortcutAction("like", "like current track", "Ctrl+H", "playback",
                   lambda w: w._on_like_clicked()),
    ShortcutAction("shuffle", "shuffle", "Ctrl+S", "playback",
                   lambda w: w._on_shuffle_clicked()),
    ShortcutAction("repeat", "repeat mode", "Ctrl+R", "playback",
                   lambda w: w._on_repeat_clicked()),
    # Playback speed: [ slower, ] faster, \ reset to 1.0×.
    ShortcutAction("speed_slower", "speed −", "[", "playback",
                   lambda w: _nudge_speed(w, -1)),
    ShortcutAction("speed_faster", "speed +", "]", "playback",
                   lambda w: _nudge_speed(w, +1)),
    ShortcutAction("speed_reset", "speed reset", "\\", "playback",
                   lambda w: w.speed_btn.reset()),
    ShortcutAction("sleep_timer", "sleep timer", "Ctrl+I", "playback",
                   lambda w: w.open_sleep_timer()),
    # -- windows.
    # F11 routes through _on_f11: on the visualizer view it keeps its
    # original meaning (fullscreen the canvas), everywhere else it opens
    # the fullscreen now-playing mode.
    ShortcutAction("fullscreen", "fullscreen mode", "F11", "windows",
                   lambda w: w._on_f11()),
    ShortcutAction("mini_mode", "mini player", "Ctrl+M", "windows",
                   lambda w: w.toggle_mini_mode()),
    # -- session.
    # Same path as settings → sources → [refresh session]. Ctrl+R is
    # taken by repeat.
    ShortcutAction("refresh_session", "refresh yt session", "Ctrl+Shift+R",
                   "session", lambda w: w.refresh_session_manual()),
    # -- lyrics: live only while the lyrics tab is up (_sync_lyrics_keys),
    # so the bare keys don't swallow typing or other views' keys. ","
    # and "." because [ and ] are the speed keys.
    ShortcutAction("lyrics_karaoke", "karaoke mode", "K", "lyrics",
                   lambda w: w.lyrics_view.toggle_karaoke()),
    ShortcutAction("lyrics_earlier", "this song's lyrics earlier", ",", "lyrics",
                   lambda w: w.lyrics_view.nudge_timing(-1)),
    ShortcutAction("lyrics_later", "this song's lyrics later", ".", "lyrics",
                   lambda w: w.lyrics_view.nudge_timing(1)),
    ShortcutAction("lyrics_timing_reset", "reset this song's timing", "", "lyrics",
                   lambda w: w.lyrics_view.reset_timing()),
    ShortcutAction("lyrics_copy", "copy the lyric line", "Ctrl+C", "lyrics",
                   lambda w: w.lyrics_view.copy_line()),
)

LYRICS_ACTION_IDS = frozenset(a.id for a in ACTIONS if a.group == "lyrics")


def default_keymap() -> dict[str, str]:
    """Action id → shipped default key sequence, for every action."""
    return {a.id: a.default for a in ACTIONS}


def effective_keymap(settings) -> dict[str, str]:
    """The defaults with settings.keymap overrides on top. Unknown
    stored ids are ignored — a stale config must never break shortcut
    wiring. ``settings`` may be None (the window is constructed before
    app.py attaches it)."""
    km = default_keymap()
    overrides = getattr(settings, "keymap", None) or {}
    for action_id, seq in overrides.items():
        if action_id in km:
            km[action_id] = str(seq)
    return km


# ---------- main window ----------


class MainWindow(QMainWindow):
    # How far [prev] can walk back across queue replacements.
    PLAY_HISTORY_MAX = 100
    # How often to re-check that the active source's session still authenticates.
    AUTH_HEARTBEAT_MS = 10 * 60 * 1000
    # How often to compare the recorded cookie expiry against the clock.
    EXPIRY_WATCH_MS = 30 * 60 * 1000
    # Renew (or, failing that, warn) this far ahead of the recorded expiry.
    EXPIRY_WARN_SECONDS = 3 * 24 * 3600
    # Minimum gap between silent auto-refresh attempts. A fresh import that
    # 401s again within one heartbeat means the browser's own session is dead
    # — re-importing the same corpse forever would just loop SQLite+keyring
    # reads, so after one failed cycle the toast takes over.
    AUTO_REFRESH_COOLDOWN_S = 15 * 60

    # Outcome of a MANUAL session refresh (refresh_session_manual): (ok,
    # message). The settings dialog listens so its inline [refresh session]
    # row can mirror the result without owning any worker bookkeeping.
    session_refresh_finished = Signal(bool, str)

    def statusBar(self):  # shadows QMainWindow.statusBar for Python callers
        """The status bar lives INSIDE the CentralBg shell (not in the native
        QMainWindow slot) so the adaptive gradient runs edge to edge under
        it — same reason the titlebar does. Same object, same API."""
        return self._status

    def __init__(self, api_obj: api.Api, player: PlaybackRouter | Player) -> None:
        super().__init__()
        # Created first: everything below may call self.statusBar().
        self._status = legibility.InkStatusBar()
        # No QSizeGrip: themes paint every bare QWidget with `background:
        # @bg`, so the grip rendered as a small opaque box floating on the
        # adaptive gradient in the bottom-right corner. It's redundant
        # anyway — CSD mode's EdgeResizer covers corner drags, and native
        # decorations bring their own resize borders.
        self._status.setSizeGripEnabled(False)
        self.setWindowTitle("tide")
        # Translucency must be set BEFORE the first show — app.py applies the
        # theme before constructing the window, so the flag is known here.
        current_theme = theming.manager().current()
        if current_theme is not None:
            self._apply_window_translucency(current_theme)
        # The layout's remembered size (settings.window_sizes, per slug)
        # beats its declared default. Settings aren't attached yet —
        # app.py binds after the ctor — so this one read comes straight
        # from disk; bare test windows see the sandboxed (empty) config.
        self._layout_slug = layout_module.manager().current().slug
        self.resize(*self._initial_window_size())
        self.api = api_obj
        self.player = player
        self.queue = Queue(self)

        # thread / worker refs (hold to prevent GC during run())
        self._search_thread: QThread | None = None
        self._search_worker: _SearchWorker | None = None
        # Monotonic id for search requests. Results/failures carry the id of
        # the request that produced them; anything not matching the latest id
        # is a straggler from an abandoned query and gets dropped — otherwise
        # a slow "abba" search lands after a fast "beatles" one and appends
        # its rows into the beatles result list.
        self._search_gen = 0
        self._resolve_thread: QThread | None = None
        self._resolve_worker: _ResolveWorker | None = None
        self._radio_thread: QThread | None = None
        self._radio_worker: _RadioWorker | None = None
        self._rate_thread: QThread | None = None
        self._rate_worker: _RateWorker | None = None
        self._liked_current: bool = False
        # Once-per-track-start latch for the insights + play-report worker.
        # Reset in _play_track, checked on the first PLAYING state — resume
        # from pause must not re-report, repeat-one must.
        self._play_started_fired_for: str | None = None
        # The opt-in history ping for the current track, armed at audio
        # start and fired by _maybe_report_play after a real listen.
        self._report_pending_for: str | None = None
        self._report_listened: float = 0.0
        self._report_last_pos: float | None = None
        self._mini_mode: bool = False
        self._mini = None                   # lazy MiniPlayer window
        self._fs_mode: bool = False
        self._fs = None                     # lazy FullscreenPlayer window
        self._upper_wrap_widget = None

        # Stream-URL prefetch — kicks off while the current track is finishing
        # so the next _play_track sees a warm cache and skips the resolve
        # worker. Best-effort; on miss the normal resolve path runs.
        self._prefetch = StreamPrefetch(self)
        # In-flight join: a click on a track whose prefetch is mid-resolve
        # waits for THAT resolve instead of racing a duplicate yt-dlp round
        # trip. The fallback timer hardens against a prefetch worker that
        # never reports back (hung network call) — after it fires we resolve
        # ourselves like the old code always did.
        self._awaiting_prefetch_vid: str | None = None
        self._await_fallback_timer = QTimer(self)
        self._await_fallback_timer.setSingleShot(True)
        self._await_fallback_timer.setInterval(10_000)
        self._await_fallback_timer.timeout.connect(self._on_prefetch_join_timeout)
        self._prefetch.resolved.connect(self._on_prefetch_join_resolved)
        self._prefetch.failed.connect(self._on_prefetch_join_failed)
        self._prefetch.resolved_track.connect(self._on_prefetch_resolved_track)
        # Click-to-audio timing for the always-on per-play summary line.
        self._perf_t0: float | None = None
        self._perf_vid: str = ""
        self._perf_path: str = "cold"
        self._perf_resolve_ms: float | None = None
        # Position-prefetch trigger threshold (seconds remaining). When the
        # current track's tail crosses this, we request prefetch for the
        # next queued track. Tuned to comfortably exceed a slow yt-dlp call.
        self._prefetch_lead_secs = 15.0
        # Seconds a song plays before its successor is resolved. Skips
        # rarely come sooner, and tapping through a run of songs shouldn't
        # fetch lyrics for the neighbour of each one passed over.
        self._prefetch_settle_secs = 3.0
        # Track-scoped guard: the (video_id, pass) we've already requested
        # for the current playback. Reset when the playing track changes.
        self._prefetch_armed_for: tuple[str, str] | None = None
        self._prefetch_checked_sec = -1

        # Sleep timer state
        self._sleep_mode = None              # SleepMode or None
        self._sleep_deadline: float | None = None
        self._sleep_timer = QTimer(self)
        self._sleep_timer.setInterval(1000)
        self._sleep_timer.timeout.connect(self._on_sleep_tick)

        self._current: api.Track | None = None
        # (video_id, StreamRef) of the track that resolved most recently;
        # current_stream_ref() hands it out only while it matches _current.
        self._current_ref: tuple[str, StreamRef] | None = None
        self._auto_radio_on_play = True   # play-now seeds a radio by default
        self._last_position: float = 0.0
        self._restoring_session: bool = False
        self._session_dirty: bool = False
        # Cross-queue play history for [prev]. queue.back() only walks the
        # current queue array, and _play_now() clears that array on every
        # pick, so this is the only thing that survives a queue replacement.
        self._play_history: list[api.Track] = []
        self._navigating_back: bool = False

        # Debounced session save — fires ~2s after the last change.
        self._session_save_timer = QTimer(self)
        self._session_save_timer.setSingleShot(True)
        self._session_save_timer.setInterval(2000)
        self._session_save_timer.timeout.connect(self._save_session_now)

        self._art_for_video_id: str | None = None

        self._theme = theming.manager().current_effective()
        theming.manager().theme_changed.connect(self._on_theme_changed)

        self._build_ui()
        self._mark_nav_current(self.stack.currentIndex())
        self._wire_player()
        self._wire_queue()
        self._wire_shortcuts()
        # Has to come AFTER _build_ui because hover-prefetch needs all
        # the track-bearing list views to exist on self / its children.
        self._wire_hover_prefetch()

    # ---------- layout ----------

    def _build_ui(self) -> None:
        # ----- nav rail -----
        # The search view doubles as "home" — search bar + explore shelves
        # in one surface. Per-tab [explore] disappears as a separate nav
        # entry; clicking [home] goes there.
        self.nav_home_btn = BracketButton("home")
        self.nav_library_btn = BracketButton("library")
        self.nav_queue_btn = BracketButton("queue")
        self.nav_lyrics_btn = BracketButton("lyrics")
        self.nav_history_btn = BracketButton("history")
        self.nav_visualizer_btn = BracketButton("visualizer")
        self.nav_source_btn = BracketButton("source")
        # youtube music on its own has nothing to pick between; the tab
        # comes back with a plugin that adds sources (_sync_source_nav)
        self.nav_source_btn.setVisible(False)
        # The audio FX panel existed since v1.2.2 but only behind a hotkey —
        # a full view the rail never admitted to. Now a first-class tab.
        self.nav_fx_btn = BracketButton("fx")
        # tide 3: the plugin store, its own page (ui/store_view.py)
        self.nav_plugins_btn = BracketButton("plugins")
        self.nav_settings_btn = BracketButton("settings")
        # Slot map used by _apply_nav_icons to walk both ways (button → slot
        # for picking the icon, slot → button for hot-swap).
        self._nav_buttons: dict[str, "BracketButton"] = {
            "home": self.nav_home_btn,
            "library": self.nav_library_btn,
            "queue": self.nav_queue_btn,
            "lyrics": self.nav_lyrics_btn,
            "history": self.nav_history_btn,
            "visualizer": self.nav_visualizer_btn,
            "source": self.nav_source_btn,
            "audio_fx": self.nav_fx_btn,
            "plugins": self.nav_plugins_btn,
            "settings": self.nav_settings_btn,
        }
        self.nav_home_btn.clicked.connect(lambda: self._switch_view("home"))
        self.nav_library_btn.clicked.connect(lambda: self._switch_view("library"))
        self.nav_queue_btn.clicked.connect(lambda: self._switch_view("queue"))
        self.nav_lyrics_btn.clicked.connect(lambda: self._switch_view("lyrics"))
        self.nav_history_btn.clicked.connect(lambda: self._switch_view("history"))
        self.nav_visualizer_btn.clicked.connect(lambda: self._switch_view("visualizer"))
        self.nav_source_btn.clicked.connect(lambda: self._switch_view("source"))
        self.nav_fx_btn.clicked.connect(lambda: self._switch_view("audio_fx"))
        self.nav_plugins_btn.clicked.connect(lambda: self._switch_view("plugins"))
        self.nav_settings_btn.clicked.connect(lambda: self._switch_view("settings"))
        # Not a view, so not in _nav_buttons: "sign in", or the account's
        # picture with sign out behind it (ui/account_button.py).
        from .account_button import AccountButton
        self.nav_account_btn = AccountButton()
        self.nav_account_btn.setRole("row")
        self.nav_account_btn.sign_in_requested.connect(self._account_sign_in)
        self.nav_account_btn.sign_out_requested.connect(self._account_sign_out)
        self._account_photo_url = ""

        nav_col = QVBoxLayout()
        self._nav_col = nav_col
        nav_col.addWidget(self.nav_home_btn)
        nav_col.addWidget(self.nav_library_btn)
        nav_col.addWidget(self.nav_queue_btn)
        nav_col.addWidget(self.nav_lyrics_btn)
        nav_col.addWidget(self.nav_history_btn)
        nav_col.addWidget(self.nav_visualizer_btn)
        nav_col.addWidget(self.nav_source_btn)
        nav_col.addWidget(self.nav_fx_btn)
        nav_col.addStretch(1)
        nav_col.addWidget(self.nav_plugins_btn)
        nav_col.addWidget(self.nav_settings_btn)
        nav_col.addWidget(self.nav_account_btn)
        # modern: icon + bare label rows (brutalist ignores the role).
        for _btn in self._nav_buttons.values():
            _btn.setRole("row")
        # Fold the rail to icons. Hidden until an icon set is on — a
        # rail of nothing is not a collapsed rail.
        self.nav_collapse_btn = BracketButton("fold")
        self.nav_collapse_btn.setIconKey("rail")
        self.nav_collapse_btn.setRole("icon")
        self.nav_collapse_btn.setVisible(False)
        self.nav_collapse_btn.clicked.connect(self.toggle_nav_rail)
        nav_col.addWidget(self.nav_collapse_btn)
        nav = QFrame()
        nav.setObjectName("nav")
        nav.setLayout(nav_col)
        self._nav_frame = nav
        self._fit_nav_rail(self._theme)

        # ----- search view -----
        self.search = QLineEdit()
        self.search.returnPressed.connect(self._on_search)
        self.search.setClearButtonEnabled(True)
        self._refresh_search_placeholder()

        # v1.5 typeahead — the source's own suggestions under the bar.
        # Unfiltered mode because the server already did the filtering;
        # QCompleter supplies the popup + arrow-key/enter handling.
        from PySide6.QtCore import QStringListModel
        from PySide6.QtWidgets import QCompleter
        self._suggest_model = QStringListModel(self)
        self._suggest_completer = QCompleter(self._suggest_model, self)
        self._suggest_completer.setCompletionMode(
            QCompleter.UnfilteredPopupCompletion)
        self._suggest_completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.search.setCompleter(self._suggest_completer)
        # Picking a suggestion runs the search; the 0-timer lets QCompleter
        # finish writing the text into the line edit first.
        self._suggest_completer.activated.connect(
            lambda _s: QTimer.singleShot(0, self._on_search))
        self._suggest_gen = 0
        self._suggest_timer = QTimer(self)
        self._suggest_timer.setSingleShot(True)
        self._suggest_timer.setInterval(200)
        self._suggest_timer.timeout.connect(self._fetch_suggestions)

        self.heading = Heading("results")
        self.heading.setProperty("class", "dim")
        self.heading.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        # Search filter tabs (songs/videos/albums/artists/playlists —
        # playlists is the community's own curation, v1.5).
        self.search_tab_songs = BracketButton("songs")
        self.search_tab_videos = BracketButton("videos")
        self.search_tab_albums = BracketButton("albums")
        self.search_tab_artists = BracketButton("artists")
        self.search_tab_playlists = BracketButton("playlists")
        self._search_filter = "songs"
        for btn, name in (
            (self.search_tab_songs, "songs"),
            (self.search_tab_videos, "videos"),
            (self.search_tab_albums, "albums"),
            (self.search_tab_artists, "artists"),
            (self.search_tab_playlists, "playlists"),
        ):
            btn.clicked.connect(lambda _=False, n=name: self._set_search_filter(n))

        tabs_row = QHBoxLayout()
        tabs_row.setContentsMargins(0, 0, 0, 0)
        tabs_row.setSpacing(2)
        tabs_row.addWidget(self.search_tab_songs)
        tabs_row.addWidget(self.search_tab_videos)
        tabs_row.addWidget(self.search_tab_albums)
        tabs_row.addWidget(self.search_tab_artists)
        tabs_row.addWidget(self.search_tab_playlists)
        tabs_row.addStretch(1)

        self.results = QListWidget()
        self.results.itemActivated.connect(self._on_result_activated)
        self.results.setUniformItemSizes(True)
        self.results.setContextMenuPolicy(Qt.CustomContextMenu)
        self.results.customContextMenuRequested.connect(self._on_results_menu)
        self._track_delegate = TrackRowDelegate(self)
        self._track_delegate.attach(self.results)
        self.results.setItemDelegate(self._track_delegate)

        # Card grid used by [albums] and [artists] tabs.
        from .card import CardGrid
        self.results_cards = CardGrid()
        self.results_cards.setVisible(False)

        results_scroll = QScrollArea()
        smooth_scroll.install(results_scroll)
        results_scroll.setWidget(self.results_cards)
        results_scroll.setWidgetResizable(True)
        results_scroll.setFrameShape(QScrollArea.NoFrame)
        results_scroll.setVisible(False)
        self._results_card_scroll = results_scroll

        # The search view doubles as "home" — when the search bar is empty,
        # the explore shelves render below it (YT Music site shape). The
        # explore_view widget is constructed further down; we add it to the
        # layout via a placeholder slot and parent it in after it exists.
        self._home_explore_slot = QVBoxLayout()
        self._home_explore_slot.setContentsMargins(0, 0, 0, 0)
        self._home_explore_slot.setSpacing(0)

        # Tabs row stays hidden until the user types something — empty-state
        # home view just shows shelves.
        self._tabs_row_widget = QWidget()
        self._tabs_row_widget.setLayout(tabs_row)
        self._tabs_row_widget.setVisible(False)
        self.heading.setVisible(False)
        self.results.setVisible(False)
        results_scroll.setVisible(False)

        from . import scale as _scale
        search_col = QVBoxLayout()
        search_col.setContentsMargins(*_scale.margins(16, 14, 16, 8))
        search_col.setSpacing(_scale.px(8))
        search_col.addWidget(self.search)
        search_col.addWidget(self._tabs_row_widget)
        search_col.addWidget(self.heading)
        search_col.addWidget(self.results, stretch=1)
        search_col.addWidget(results_scroll, stretch=1)
        search_col.addLayout(self._home_explore_slot, stretch=1)
        search_view = QWidget()
        search_view.setLayout(search_col)
        # Hook the search bar's textChanged so clearing returns to home view.
        self.search.textChanged.connect(self._on_search_text_changed)

        # ----- queue view -----
        self.queue_heading = Heading("queue")
        self.queue_heading.setProperty("class", "dim")

        self.queue_view = QListView()
        self.queue_view.setModel(self.queue)
        self.queue_view.setUniformItemSizes(True)
        self.queue_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.queue_view.customContextMenuRequested.connect(self._on_queue_menu)
        self.queue_view.doubleClicked.connect(self._on_queue_double)
        self.queue_view.setDragDropMode(QListView.InternalMove)
        self.queue_view.setDefaultDropAction(Qt.MoveAction)
        self.queue_view.setSelectionMode(QListView.SingleSelection)
        self.queue_view.setMovement(QListView.Snap)
        self.queue_view.setDragEnabled(True)
        self.queue_view.setAcceptDrops(True)
        self.queue_view.setDropIndicatorShown(True)
        self._track_delegate.attach(self.queue_view)
        self.queue_view.setItemDelegate(self._track_delegate)

        self.radio_btn = BracketButton("radio: off")
        self.radio_btn.clicked.connect(self._on_radio_toggle)
        self.clear_btn = BracketButton("clear queue")
        self.clear_btn.clicked.connect(self.queue.clear)
        # v1.5 — the queue as a draft playlist. Saves the queue's tracks to
        # a new playlist on the source that can hold them.
        self.save_queue_btn = BracketButton("save as playlist")
        self.save_queue_btn.clicked.connect(self._on_save_queue_as_playlist)

        queue_actions = QHBoxLayout()
        queue_actions.addWidget(self.radio_btn)
        queue_actions.addWidget(self.clear_btn)
        queue_actions.addWidget(self.save_queue_btn)
        queue_actions.addStretch(1)

        queue_col = QVBoxLayout()
        queue_col.setContentsMargins(*_scale.margins(16, 14, 16, 8))
        queue_col.setSpacing(_scale.px(8))
        queue_col.addWidget(self.queue_heading)
        queue_col.addLayout(queue_actions)
        queue_col.addWidget(self.queue_view, stretch=1)
        queue_view = QWidget()
        queue_view.setLayout(queue_col)

        # ----- library view -----
        self.library_view = LibraryView(self.api)
        self.library_view.play_now_requested.connect(self._play_now)
        self.library_view.queue_add_requested.connect(self._queue_add)
        self.library_view.queue_next_requested.connect(self._queue_next)
        self.library_view.radio_requested.connect(self._start_radio)
        self.library_view.play_all_requested.connect(self._play_all)
        self.library_view.status_message.connect(self._set_status)

        # ----- lyrics view -----
        # Word timing for every lyrics surface (2.3): reads the settings and,
        # for precise timing, the stream that's playing (lyric_timing).
        from .. import lyric_timing
        lyric_timing.service().set_settings_provider(lambda: self._settings)
        lyric_timing.service().set_stream_provider(self._stream_ref_for)
        self.lyrics_view = LyricsView(self.api, tab=True)
        self.lyrics_view.list_sweep_toggled.connect(self._on_lyrics_list_sweep)
        # Click a lyric line (tab, mini, fullscreen, visualizer tile) to
        # play from it.
        from . import lyrics as lyrics_ui
        lyrics_ui.set_seeker(self.player.seek)
        lyrics_ui.set_romanized_saver(self._on_lyrics_romanized)
        # Used by ctx.music.play_at (the instrumental finder's swap) + by
        # any future feature that needs to load a track and snap to a
        # non-zero start point on first PLAYING (e.g. session-restore
        # mid-track).
        self._pending_seek: float = 0.0

        # v1.5 library tabs route album/artist cards to the shared pages.
        self.library_view.album_requested.connect(self._open_album_entry)
        self.library_view.artist_requested.connect(self._open_artist_entry)

        # ----- history view -----
        self.history_view = HistoryView()
        self.history_view.api = self.api      # for the [youtube] side (v1.5)
        self.history_view.play_now_requested.connect(self._play_now)
        self.history_view.queue_add_requested.connect(self._queue_add)
        self.history_view.radio_requested.connect(self._start_radio)
        self.history_view.status_message.connect(self._set_status)

        # ----- home engine + album + artist views -----
        # v1.5: the pattern-based HomeView replaces ExploreView — same
        # signal surface plus the hero's resume / shuffle-likes hooks. Kept
        # under the explore_view name so every existing reference (source
        # cascade, ensure_loaded, the home slot) stays true.
        from .home import HomeView
        self.explore_view = HomeView(
            self.api,
            settings_provider=lambda: getattr(self, "_settings", None))
        self.explore_view.play_now_requested.connect(self._play_now)
        self.explore_view.queue_add_requested.connect(self._queue_add)
        self.explore_view.radio_requested.connect(self._start_radio)
        self.explore_view.album_requested.connect(self._open_album_entry)
        self.explore_view.artist_requested.connect(self._open_artist_entry)
        self.explore_view.playlist_requested.connect(self._open_playlist_entry)
        self.explore_view.resume_requested.connect(self._on_hero_resume)
        self.explore_view.likes_shuffle_requested.connect(self._on_likes_shuffle)
        self.explore_view.play_all_requested.connect(self._play_all)
        # the hero's left card follows the player: where you left off
        # while paused, the next songs while playing
        self.explore_view.set_now_provider(self._home_now)
        self.explore_view.queue_row_requested.connect(self._play_index)
        self.explore_view.queue_open_requested.connect(
            lambda: self._switch_view("queue"))
        self.explore_view.artist_name_requested.connect(self._open_artist_by_name)
        for sig in (self.queue.current_changed, self.queue.modes_changed,
                    self.queue.radio_state_changed, self.queue.rowsInserted,
                    self.queue.rowsRemoved, self.queue.rowsMoved,
                    self.queue.modelReset, self.player.state_changed):
            sig.connect(self._home_now_changed)
        self.explore_view.status_message.connect(self._set_status)
        # Mount explore as the home-view bottom half, below the search bar.
        self._home_explore_slot.addWidget(self.explore_view, stretch=1)

        self.album_view = AlbumView(self.api)
        self.album_view.back_requested.connect(self._go_back)
        self.album_view.play_now_requested.connect(self._play_now)
        self.album_view.queue_add_requested.connect(self._queue_add)
        self.album_view.queue_next_requested.connect(self._queue_next)
        self.album_view.radio_requested.connect(self._start_radio)
        self.album_view.play_all_requested.connect(self._play_all)
        self.album_view.artist_requested.connect(self._open_artist_by_name)
        self.album_view.status_message.connect(self._set_status)

        self.artist_view = ArtistView(self.api)
        self.artist_view.back_requested.connect(self._go_back)
        self.artist_view.play_now_requested.connect(self._play_now)
        self.artist_view.queue_add_requested.connect(self._queue_add)
        self.artist_view.queue_next_requested.connect(self._queue_next)
        self.artist_view.radio_requested.connect(self._start_radio)
        self.artist_view.play_all_requested.connect(self._play_all)
        self.artist_view.album_requested.connect(self._open_album_entry)
        self.artist_view.artist_requested.connect(self._open_artist_entry)
        self.artist_view.status_message.connect(self._set_status)

        # v1.5 song page — the native watch panel (related/comments/credits).
        from .song_page import SongPage
        self.song_view = SongPage(self.api)
        self.song_view.back_requested.connect(self._go_back)
        self.song_view.play_now_requested.connect(self._play_now)
        self.song_view.queue_add_requested.connect(self._queue_add)
        self.song_view.queue_next_requested.connect(self._queue_next)
        self.song_view.radio_requested.connect(self._start_radio)
        self.song_view.dislike_requested.connect(self._dislike_track)
        self.song_view.album_requested.connect(self._open_album_entry)
        self.song_view.artist_requested.connect(self._open_artist_entry)
        self.song_view.playlist_requested.connect(self._open_playlist_entry)
        self.song_view.seek_requested.connect(self._on_song_page_seek)
        self.song_view.status_message.connect(self._set_status)

        # ----- visualizer view -----
        self.visualizer_view = VisualizerView()
        self.visualizer_view.status_message.connect(self._set_status)
        # the deck reads the beat clock off the ambient controller, which
        # app.py attaches after the window is built: hand over a provider.
        self.visualizer_view.attach(
            player=self.player, queue=self.queue,
            settings=lambda: getattr(self, "_settings", None),
            ambient=lambda: getattr(self, "_ambient", None),
            api=lambda: getattr(self, "api", None),
        )

        # ----- source panel -----
        from .source_panel import SourcePanel
        # _settings is attached by app.py after the window is built. To avoid
        # a chicken-and-egg, fall back to a fresh Settings instance — but the
        # panel is always re-created against the real one when it's set.
        from ..settings import Settings as _Settings
        initial_settings = getattr(self, "_settings", None) or _Settings()
        self.source_view = SourcePanel(initial_settings)
        self.source_view.active_changed.connect(self._on_active_source_changed)
        # and when the registry moves it itself (a source plugin stopped)
        source_registry().active_changed.connect(self._on_active_source_changed)
        self.source_view.enabled_changed.connect(self._on_source_enabled_changed)
        self.source_view.settings_changed.connect(self._persist_settings)
        self.source_view.settings_changed.connect(self._refresh_search_placeholder)
        # Session-death notifications (e.g. imported YT Music cookies started
        # 401ing). Sources report from worker threads; AutoConnection queues
        # delivery onto this (GUI) thread, so the slot may build widgets.
        self._auth_expired_toasted: set[str] = set()
        source_registry().auth_expired.connect(self._on_source_auth_expired)
        source_registry().account_changed.connect(self._refresh_account)
        QTimer.singleShot(0, self._refresh_account)
        # Silent auto-refresh bookkeeping (see _try_auto_refresh).
        self._auto_refresh_inflight = False
        self._auto_refresh_at: float | None = None    # monotonic, last attempt
        self._auto_refresh_trigger = "expired"
        # True while a MANUAL refresh wants the loud finish (see
        # refresh_session_manual). Also covers the piggyback case: a click
        # that lands while a silent attempt is mid-flight starts nothing new
        # but flips that attempt's completion from silent to announced.
        self._manual_refresh_notify = False

        # Auth heartbeat. Cookie death used to surface only when the user
        # happened to touch the API — i.e. mid-session, as songs quietly
        # started resolving to the wrong thing. Poll a cheap authenticated
        # endpoint on a timer so expiry announces itself instead.
        self._auth_heartbeat = QTimer(self)
        self._auth_heartbeat.setInterval(self.AUTH_HEARTBEAT_MS)
        self._auth_heartbeat.timeout.connect(self._run_auth_heartbeat)
        self._auth_heartbeat.start()
        # And warn *before* the recorded cookie expiry lands, so a refresh can
        # happen at a moment of the user's choosing rather than mid-song.
        self._expiry_warned = False
        self._expiry_watch = QTimer(self)
        self._expiry_watch.setInterval(self.EXPIRY_WATCH_MS)
        self._expiry_watch.timeout.connect(self._check_session_expiry)
        self._expiry_watch.start()
        QTimer.singleShot(8000, self._check_session_expiry)

        # ----- audio FX panel -----
        from .audio_fx_view import AudioFxView
        self.audio_fx_view = AudioFxView()
        self.audio_fx_view.state_changed.connect(self._on_audio_fx_state_changed)
        self.audio_fx_view.compare_changed.connect(self._on_fx_compare)

        # ----- stack -----
        # search_view contains both the search bar AND explore shelves, so
        # there's no separate explore index. The old idx 5 slot is held by
        # a hidden placeholder so the existing _switch_view branches that
        # reference idx 5 keep working — they're rerouted to "home" below.
        self.stack = QStackedWidget()
        # The rail marks whichever root view is showing, however it got
        # there (click, digit shortcut, back). Detail pages keep the root
        # they were reached from.
        self.stack.currentChanged.connect(self._mark_nav_current)
        self.stack.currentChanged.connect(self._sync_lyrics_keys)
        # Named so the adaptive-background QSS can transparentize content
        # containers and QScrollArea viewports. See theming._CONTENT_BACKDROP_QSS.
        self.stack.setObjectName("contentStack")
        self.stack.addWidget(search_view)            # 0 — home (search + explore)
        self.stack.addWidget(self.library_view)      # 1
        self.stack.addWidget(queue_view)             # 2
        self.stack.addWidget(self.lyrics_view)       # 3
        self.stack.addWidget(self.history_view)      # 4
        self.stack.addWidget(QWidget())              # 5 — unused placeholder
        self.stack.addWidget(self.album_view)        # 6
        self.stack.addWidget(self.artist_view)       # 7
        self.stack.addWidget(self.visualizer_view)   # 8
        self.stack.addWidget(self.source_view)       # 9
        self.stack.addWidget(self.audio_fx_view)     # 10 — v1.2.2 audio FX rack
        self.stack.addWidget(self.song_view)         # 11 — v1.5 song page
        # 12 — the plugin store. a placeholder until app.py hands over the
        # plugin host (attach_store)
        self.store_view: QWidget = QWidget()
        self.stack.addWidget(self.store_view)
        self._store = None
        # 13 — settings (tide 4: a page, not a dialog). a placeholder;
        # each open builds a fresh SettingsPage here (_show_settings_page)
        self.settings_page: QWidget = QWidget()
        self.stack.addWidget(self.settings_page)
        self._settings_dialog_open = False      # the page is up
        self._settings_before_dialog = None
        self.stack.currentChanged.connect(self._settings_page_left)

        # Simple back stack of previous indices so AlbumView/ArtistView can pop.
        self._view_history: list[int] = []

        upper = QHBoxLayout()
        upper.setContentsMargins(0, 0, 0, 0)
        upper.setSpacing(0)
        upper.addWidget(nav)
        upper.addWidget(self.stack, stretch=1)
        upper_wrap = QWidget()
        upper_wrap.setObjectName("appUpper")
        upper_wrap.setLayout(upper)
        self._upper_wrap_widget = upper_wrap

        # ----- now-playing strip -----
        # Slot variants come from the active layout. Falls back to v1 defaults
        # if no layout has been applied yet.
        layout = layout_module.manager().current()
        self._slot_album_art = layout.slots.get("album_art", "square")
        self._slot_now_label = layout.slots.get("now_label", "stacked")
        self._slot_progress = layout.slots.get("progress", "blocks")
        self._slot_volume = layout.slots.get("volume", "blocks")
        self._slot_controls = layout.slots.get("controls", "bracket")

        self.art = make_album_art(self._slot_album_art, 96)
        self._wire_art_click(self.art)
        self.now_label = make_now_label(self._slot_now_label)
        # Art click opens the mini player (established v1.3 gesture); the
        # label click opens the song page — the text names the track, so
        # the text is the "tell me more" handle.
        if hasattr(self.now_label, "clicked"):
            self.now_label.clicked.connect(
                lambda: self.open_song_page(self._current))
        self.up_next = QLabel("")
        self.up_next.setProperty("class", "dim")
        self.up_next.setVisible(False)
        self.up_next.setContentsMargins(0, 0, 0, 2)
        # Shows remote artist — title of the next track; plain-text so it
        # can't render as HTML (AutoText default).
        self.up_next.setTextFormat(Qt.PlainText)

        self._controls_bundle = make_controls(self._slot_controls)
        self.shuffle_btn = self._controls_bundle.shuffle_btn
        self.prev_btn = self._controls_bundle.prev_btn
        self.play_btn = self._controls_bundle.play_btn
        self.next_btn = self._controls_bundle.next_btn
        self.repeat_btn = self._controls_bundle.repeat_btn
        self.like_btn = self._controls_bundle.like_btn
        self.shuffle_btn.clicked.connect(self._on_shuffle_clicked)
        self.prev_btn.clicked.connect(self._on_prev_clicked)
        self.play_btn.clicked.connect(self._on_play_clicked)
        self.next_btn.clicked.connect(self._on_next_clicked)
        self.repeat_btn.clicked.connect(self._on_repeat_clicked)
        self.like_btn.clicked.connect(self._on_like_clicked)
        self.prev_btn.setEnabled(False)
        self.next_btn.setEnabled(False)
        self.play_btn.setEnabled(False)
        self.like_btn.setEnabled(False)
        # Shuffle/repeat stay enabled — they're modes, not track actions.
        # Tooltip key names derive from the keymap;
        # _refresh_shortcut_tooltips re-derives them after a rebind.
        self.shuffle_btn.setToolTip(self._shortcut_tip("shuffle", "shuffle"))
        self.repeat_btn.setToolTip(
            self._shortcut_tip("repeat: off / all / one", "repeat"))

        self.progress = make_progress(self._slot_progress)
        # 2.3 waveform seek bar: rides whichever progress variant is up,
        # fed the beat map the ambient controller already decodes.
        from .waveform_seek import WaveformSeek
        self._waveform = WaveformSeek(self._waveform_map, self)
        self.progress.seek_requested.connect(self.player.seek)

        self.volume = make_volume(self._slot_volume)
        self.volume.volume_changed.connect(self._on_volume_changed)
        # A speaker beside the volume bar. It says which bar this is (the
        # thick seek bar looks the same), and a click picks where the
        # music plays. It travels with the volume: same place in the bar,
        # shown and sized with it (_bar_rows, _apply_bar_extras).
        self.speaker_btn = BracketButton("out")
        self.speaker_btn.setIconKey("speaker")
        self.speaker_btn.setFocusPolicy(Qt.NoFocus)
        theming.say(self.speaker_btn, "volume. click to pick where music plays",
                    setter="setToolTip")
        self.speaker_btn.clicked.connect(
            lambda _=False: self.show_output_menu(self.speaker_btn))

        # Playback-speed indicator + popover. Shows current speed (e.g.
        # [1.0×]); click to open the popover, right-click to reset. Wired
        # to the player + settings below.
        from .speed import SpeedButton
        self.speed_btn = SpeedButton()
        self.speed_btn.speed_changed.connect(self._on_speed_changed)
        self._refresh_speed_support()

        # Audio FX rack quick-access button — opens the small popover with
        # preset / reverb / bass / treble. Right-click toggles the master
        # rack on/off. The full panel (Ctrl+8 / [fx] nav tab) shares the same state
        # object via app.py.
        from .audio_fx_popover import AudioFxButton
        self.audio_fx_btn = AudioFxButton()
        self.audio_fx_btn.state_changed.connect(self._on_audio_fx_state_changed)

        # Sleep timer entry point. The feature shipped in v1.1 but lived
        # behind Ctrl+I with no visible surface at all — README-only
        # features don't exist. Label doubles as the armed indicator
        # ("zzz 12m" / "zzz song" / "zzz queue"), updated by the tick.
        self.sleep_btn = BracketButton(glyphs.glyph("sleep"))
        # modern: a moon; an armed timer keeps its "12m" beside it.
        self.sleep_btn.setIconKey("sleep")
        self.sleep_btn.setToolTip(self._shortcut_tip("sleep timer", "sleep_timer"))
        self.sleep_btn.clicked.connect(self.open_sleep_timer)

        # Fullscreen mode entry point (v1.6). Keyboard-only features
        # don't exist (see sleep_btn's war story) — the glyph rides the
        # strip's right cluster next to it.
        self.fullscreen_btn = BracketButton("full", glyphs.glyph("fullscreen"))
        self.fullscreen_btn.setToolTip(self._shortcut_tip("fullscreen", "fullscreen"))
        self.fullscreen_btn.clicked.connect(self.toggle_fullscreen_mode)

        self.time_label = QLabel("0:00 / 0:00")
        self.time_label.setProperty("class", "dim")
        self.time_label.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        self.time_label.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self._time_pd = (0.0, 0.0)

        # 2.3: readouts wear the "numbers" typography role, and the bar's
        # shape comes from Settings.bar_layout (ui/bar_config.py). The
        # settings object isn't attached yet — defaults until
        # apply_preset_visuals pushes the saved one.
        from . import bar_config, typefaces
        typefaces.tag(self.time_label, "numbers")
        typefaces.tag(self.speed_btn, "numbers")
        self._bar_cfg = bar_config.normalize({})

        strip_layout = self._build_classic_strip_layout()
        strip = QFrame()
        strip.setObjectName("now_playing")
        strip.setLayout(strip_layout)
        strip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.strip = strip
        # Long-press (or right-click) on empty bar space → the bar's
        # customizer, right there.
        from .bar_customizer import LongPress
        self._bar_press = LongPress(strip, extra=(self.time_label, self.up_next))
        self._bar_press.triggered.connect(self.open_bar_customizer)
        self._apply_bar_extras()

        # ----- assemble -----
        root = QVBoxLayout()
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(upper_wrap, stretch=1)
        # The strip rides in its own row so modern can inset it from the
        # window edges (a floating, rounded bar) without touching the
        # content above. A layout, not a widget: nothing extra to paint.
        strip_row = QHBoxLayout()
        strip_row.setContentsMargins(0, 0, 0, 0)
        strip_row.addWidget(strip)
        self._strip_row = strip_row
        root.addLayout(strip_row)
        self._fit_strip_inset(self._theme)
        central = QWidget()
        central.setObjectName("appSurface")
        central.setLayout(root)

        # Paint the adaptive backdrop behind the whole app surface, not just
        # the content stack. Structural panes are transparentized in
        # theming._CONTENT_BACKDROP_QSS, so nav/content/now-playing read as
        # one clean surface while controls keep their own QSS backgrounds.
        from .central_bg import CentralBg
        # Shell = [titlebar?][content][statusbar] stacked inside ONE CentralBg,
        # so the adaptive gradient is a single canvas from chrome to grip —
        # bars are transparentized in the shared QSS blocks.
        shell = QWidget()
        # Must be transparentized like #appSurface (see _CONTENT_BACKDROP_QSS)
        # or the themes' universal `QWidget { background }` rule paints it
        # opaque directly over CentralBg's gradient.
        shell.setObjectName("appShell")
        shell_lay = QVBoxLayout(shell)
        shell_lay.setContentsMargins(0, 0, 0, 0)
        shell_lay.setSpacing(0)
        shell_lay.addWidget(central, 1)
        shell_lay.addWidget(self._status)
        self._shell_layout = shell_lay
        self.central_bg = CentralBg(shell)
        self.setCentralWidget(self.central_bg)
        self.statusBar().showMessage(theming.phrase("ready"))
        # Loading indicator — drives the status bar with a progress bar while
        # a track resolves + buffers. Style is read from settings at start
        # time so the user can change it without restarting.
        self._loading = LoadingIndicator(self)
        self._loading.updated.connect(self.statusBar().showMessage)

    def _line_heading(self, label: str, total: int = 60) -> str:
        return line_heading(label, total)

    def _set_status(self, msg: str) -> None:
        self.statusBar().showMessage(msg)

    # ---------- multi-source (v1.2) ----------

    def _on_active_source_changed(self, slug: str) -> None:
        """Retarget Search / Library / Explore at the new active source."""
        reg = source_registry()
        new_source = reg.get(slug)
        if new_source is None:
            return
        self.api = new_source
        # Cascade to views that hold their own api ref.
        for view in (self.library_view, self.lyrics_view, self.explore_view,
                     self.album_view, self.artist_view, self.song_view,
                     self.history_view):
            try:
                view.api = new_source
            except Exception:
                pass
        # Clear search results — they're source-specific.
        try:
            self.results.clear()
            self.results_cards.clear()
        except Exception:
            pass
        self._refresh_search_placeholder()
        # Speed support may differ on the new source's backend (a plugin's
        # own player may not do variable speed) — re-grey honestly.
        self._refresh_speed_support()
        self.statusBar().showMessage(theming.phrase(f"active source: {new_source.name}"))

    def _enter_home_mode(self) -> None:
        """Empty-query home: shelves visible, results hidden."""
        self._tabs_row_widget.setVisible(False)
        self.heading.setVisible(False)
        self.results.setVisible(False)
        self._results_card_scroll.setVisible(False)
        self.explore_view.setVisible(True)

    def _enter_results_mode(self) -> None:
        """Active query: shelves hidden, results area shown."""
        self.explore_view.setVisible(False)
        self._tabs_row_widget.setVisible(True)
        self.heading.setVisible(True)
        # Default to the list view while loading — _on_results will swap to
        # the card grid for albums/artists filters.
        self.results.setVisible(True)
        self._results_card_scroll.setVisible(False)

    def _on_search_text_changed(self, txt: str) -> None:
        if not txt.strip():
            self._enter_home_mode()
            self._suggest_timer.stop()
            self._suggest_model.setStringList([])
            return
        # Debounced typeahead; the fetch checks support + staleness itself.
        self._suggest_timer.start()

    def _fetch_suggestions(self) -> None:
        q = self.search.text().strip()
        if len(q) < 2:
            return
        src = self.api
        if not (hasattr(src, "supports") and src.supports("suggest")):
            return
        self._suggest_gen += 1
        thread = QThread()
        worker = _SuggestWorker(src, q, self._suggest_gen)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_suggestions)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._suggest_thread = thread
        self._suggest_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_suggestions(self, gen: int, query: str, suggestions: list) -> None:
        # Stale if another fetch started, or the box has moved on/emptied.
        if gen != self._suggest_gen or not suggestions:
            return
        if self.search.text().strip() != query:
            return
        self._suggest_model.setStringList([str(s) for s in suggestions[:8]])
        if self.search.hasFocus():
            self._suggest_completer.complete()

    def _refresh_search_placeholder(self) -> None:
        federated = (
            getattr(self, "_settings", None) is not None
            and bool(self._settings.federated_search)
        )
        if federated:
            theming.say(self.search, "search all sources…", setter="setPlaceholderText")
            return
        src = getattr(self, "api", None)
        name = getattr(src, "name", "") or "youtube music"
        theming.say(self.search, f"search {name}…", setter="setPlaceholderText")

    # ---------- the account button ----------

    def _refresh_account(self, *_args) -> None:
        """Put youtube music's signed-in state, name and picture on the
        rail's account button."""
        btn = getattr(self, "nav_account_btn", None)
        if btn is None:
            return
        source = source_registry().get("ytmusic")
        try:
            signed_in = bool(source is not None and source.is_authenticated())
        except Exception:
            signed_in = False
        name = str(getattr(source, "account_name", "") or "") if signed_in else ""
        photo = str(getattr(source, "account_photo", "") or "") if signed_in else ""
        btn.set_account(signed_in, name)
        self._account_photo_url = photo
        if not photo:
            btn.set_picture(None)
            return
        from . import art_cache

        def ready(image, url=photo) -> None:
            try:
                if image is not None and self._account_photo_url == url:
                    self.nav_account_btn.set_picture(image)
            except RuntimeError:
                pass        # the window went away first

        image = art_cache.cache().request(photo, ready)
        if image is not None:
            btn.set_picture(image)

    def _account_sign_in(self) -> None:
        # off the click: the sign-in dialog is modal
        QTimer.singleShot(0, self._do_account_sign_in)

    def _do_account_sign_in(self) -> None:
        ok = False
        try:
            ok = bool(self.source_view.reauth_source("ytmusic"))
        except Exception:
            ok = False
        self._refresh_account()
        if ok:
            self._auth_expired_toasted.discard("ytmusic")
            # one round-trip brings the name and the picture
            self._run_auth_heartbeat()

    def _account_sign_out(self) -> None:
        try:
            self.source_view._sign_out_source("ytmusic")
        except Exception:
            pass
        self._refresh_account()
        from .toast import show_toast
        try:
            show_toast(self.toast_host(), "signed out of youtube music.")
        except Exception:
            pass

    def _run_auth_heartbeat(self) -> None:
        """Fire one cheap authenticated round-trip off-thread.

        The source's own sentinel classifies the result: an auth-shaped
        failure flips its expired flag and emits through the registry, which
        lands on _on_source_auth_expired. Network blips raise non-auth errors
        and are swallowed — a dead wifi link must never look like expiry."""
        from PySide6.QtCore import QRunnable, QThreadPool
        reg = source_registry()
        for slug in ("ytmusic",):
            source = reg.get(slug)
            if source is None or not reg.is_enabled(slug):
                continue
            probe = getattr(source, "probe_auth", None)
            if probe is None:
                continue
            try:
                if not source.is_authenticated():
                    continue          # already known-dead; don't re-probe
            except Exception:
                continue

            class _Probe(QRunnable):
                # Bind through __init__, not the enclosing scope: a closure
                # over the loop variable would resolve at run() time, so
                # every probe would hit the last source in the loop.
                def __init__(self_inner, fn) -> None:
                    super().__init__()
                    self_inner._fn = fn

                def run(self_inner) -> None:
                    try:
                        self_inner._fn()
                    except Exception:
                        pass

            QThreadPool.globalInstance().start(_Probe(probe))

    def _check_session_expiry(self) -> None:
        """Renew ahead of the recorded YT Music cookie expiry.

        The deadline approaching is the calmest possible moment to run the
        silent re-import — nothing has failed yet — so try that first and
        only warn when silence can't help (no live browser session).

        Unknown expiry (None) means we simply have no data — an older import,
        or session-scoped cookies — and must NOT be read as 'expiring'."""
        if self._expiry_warned:
            return
        from .. import auth as auth_module
        try:
            remaining = auth_module.seconds_until_expiry()
        except Exception:
            return
        if remaining is None or remaining > self.EXPIRY_WARN_SECONDS:
            return
        reg = source_registry()
        if not reg.is_enabled("ytmusic"):
            return
        if "ytmusic" in self._auth_expired_toasted:
            return      # already shouting about a dead session; don't pile on
        if self._try_auto_refresh("ytmusic", trigger="expiring"):
            return
        self._warn_session_expiring(remaining)

    def _warn_session_expiring(self, remaining: float) -> None:
        self._expiry_warned = True
        from .toast import show_toast
        if remaining <= 0:
            text = "youtube music: token has expired"
        else:
            days = int(remaining // 86400)
            hours = int(remaining // 3600)
            if days >= 1:
                when = f"{days}d"
            elif hours >= 1:
                when = f"{hours}h"
            else:
                # Under an hour "0h" reads like a bug — count minutes,
                # and round anything under one up so it never says "0m".
                when = f"{max(1, int(remaining // 60))}m"
            text = f"youtube music: token expires in {when}"
        show_toast(
            self.toast_host(),
            text,
            action_label="refresh token",
            on_action=lambda: self._begin_source_reauth("ytmusic"),
        )

    def _on_source_auth_expired(self, slug: str) -> None:
        """A source's saved session stopped authenticating (expired cookies).

        For YT Music, run the same silent cookie re-import the toast's
        [refresh token] button runs — but without waiting for the click. The
        browser is nearly always still signed in, so most expiries heal with
        zero interaction; the toast survives only as the fallback for the
        cases silence can't fix."""
        if slug in self._auth_expired_toasted:
            return
        if not source_registry().is_enabled(slug):
            # A disabled source's dead session isn't actionable — no toast.
            # Still sync the Sources tab, and DON'T mark it toasted: if the
            # user re-enables the source, the next failure should shout.
            try:
                self.source_view.refresh_statuses()
                self.source_view._refresh_dot_for(slug)
            except Exception:
                pass
            return
        if slug == "ytmusic" and self._try_auto_refresh(slug, trigger="expired"):
            return
        self._toast_auth_expired(slug)

    def _toast_auth_expired(self, slug: str) -> None:
        """ONE sticky toast with a [refresh token] action instead of letting
        search / library / home silently degrade into empty views — that
        silence was the old behavior and it made expiry look like random
        breakage."""
        if slug in self._auth_expired_toasted:
            return
        self._auth_expired_toasted.add(slug)
        source = source_registry().get(slug)
        name = getattr(source, "name", slug) or slug
        from .toast import show_toast
        # Short on purpose. The old three-sentence version explained the
        # whole failure mode in a 420px box, and "sign in" undersold what
        # actually happens — the browser is nearly always still signed in,
        # so one click re-imports the cookies with no interaction at all.
        show_toast(
            self.toast_host(),
            f"{name}: token expired",
            action_label="refresh token",
            on_action=lambda: self._begin_source_reauth(slug),
        )
        # Keep the Sources tab honest too (dot → warn, status → expired).
        try:
            self.source_view.refresh_statuses()
            self.source_view._refresh_dot_for(slug)
        except Exception:
            pass

    def _try_auto_refresh(self, slug: str, trigger: str) -> bool:
        """Start a silent cookie re-import with no user action involved.

        Returns True iff an attempt is running — the caller must then stay
        quiet and let the completion callbacks decide whether anything is
        worth telling the user. False means the caller should fall back to
        its toast: the last attempt was recent enough that its cookies are
        evidently not sticking, so silence has had its chance.

        ``trigger`` records why we started ("expired" = a request 401'd,
        "expiring" = the recorded deadline is near) so the fallback can show
        the matching toast. A 401 arriving mid-attempt upgrades the trigger:
        the session is now dead regardless of why we began.
        """
        if self._auto_refresh_inflight:
            if trigger == "expired":
                self._auto_refresh_trigger = trigger
            return True
        if (
            self._auto_refresh_at is not None
            and time.monotonic() - self._auto_refresh_at < self.AUTO_REFRESH_COOLDOWN_S
        ):
            return False
        from .wizard import refresh_token_async
        self._auto_refresh_inflight = True
        self._auto_refresh_at = time.monotonic()
        self._auto_refresh_trigger = trigger
        self._refresh_slug = slug
        self.statusBar().showMessage(theming.phrase("refreshing youtube music token…"))
        refresh_token_async(self._on_auto_refresh_done, self._on_auto_refresh_failed)
        return True

    def _on_auto_refresh_done(self, profile_label: str) -> None:
        """Bound method (never a lambda) — see refresh_token_async."""
        if self._manual_refresh_notify:
            # The user hit [refresh session] while this silent attempt was
            # already in flight. Dedup kept it to one worker, but the click
            # bought a loud answer — finish through the manual path.
            self._on_manual_refresh_done(profile_label)
            return
        self._auto_refresh_inflight = False
        slug = getattr(self, "_refresh_slug", "ytmusic")
        if not profile_label:
            # No browser holds a live session — the user genuinely has to go
            # sign in. Now the toast has earned its interruption.
            self.statusBar().clearMessage()
            self._auto_refresh_fallback(slug)
            return
        source = source_registry().get(slug)
        try:
            rebuilt = bool(source.reload_client())
        except Exception:
            rebuilt = False
        self._auth_expired_toasted.discard(slug)
        self._expiry_warned = False      # fresh cookies → watch the new deadline
        if not rebuilt:
            from .toast import show_toast
            show_toast(self.toast_host(), "token refreshed. restart tide to use it")
            return
        # Success is deliberately quiet: the whole point is that the user
        # never has to look at this. Status bar only, no toast.
        self.statusBar().showMessage(
            theming.phrase("youtube music token refreshed from {}", profile_label))
        try:
            self.source_view.refresh_statuses()
            self.source_view._refresh_dot_for(slug)
        except Exception:
            pass
        self._refresh_after_reauth(slug)
        # A renewal that didn't actually move the deadline (the browser's own
        # jar is near-expiry too) would otherwise re-attempt every expiry
        # tick forever. Warn once instead — only the user can extend it, by
        # touching YT Music in the browser.
        if self._auto_refresh_trigger == "expiring":
            from .. import auth as auth_module
            try:
                remaining = auth_module.seconds_until_expiry()
            except Exception:
                remaining = None
            if remaining is not None and remaining <= self.EXPIRY_WARN_SECONDS:
                self._warn_session_expiring(remaining)

    def _on_auto_refresh_failed(self, message: str) -> None:
        """Bound method (never a lambda) — see refresh_token_async."""
        if self._manual_refresh_notify:
            # Same piggyback as _on_auto_refresh_done: the user asked.
            self._on_manual_refresh_failed(message)
            return
        self._auto_refresh_inflight = False
        slug = getattr(self, "_refresh_slug", "ytmusic")
        self.statusBar().showMessage(theming.phrase("token refresh failed: {}", message))
        self._auto_refresh_fallback(slug)

    def _auto_refresh_fallback(self, slug: str) -> None:
        """Silent renewal couldn't help — surface the toast the click path
        used to lead with, matched to why the attempt started."""
        if self._auto_refresh_trigger == "expired":
            self._toast_auth_expired(slug)
            return
        from .. import auth as auth_module
        try:
            remaining = auth_module.seconds_until_expiry()
        except Exception:
            return
        if remaining is not None:
            self._warn_session_expiring(remaining)

    # ---------- manual session refresh ----------

    def refresh_session_manual(self, slug: str = "ytmusic") -> bool:
        """User-asked session refresh — the settings button, Ctrl+Shift+R
        and the expiry toast's [refresh token] action all land here.

        Same worker as the silent auto path, opposite manners. No cooldown:
        the cooldown exists to stop a *machine* from re-importing a dead
        cookie jar in a loop, and a human clicking refresh IS the signal to
        try again right now. And the outcome is never swallowed: success
        toasts and reloads the stale views exactly like a healed auto
        attempt; failure says so and points at sign-in.

        In-flight dedup is shared with the auto path — a click while any
        attempt is running starts nothing new, it just flips that attempt's
        finish from silent to loud (via _manual_refresh_notify). Completion
        also emits session_refresh_finished(ok, message) for inline UI (the
        settings row) that can't watch toasts from behind a modal.

        Returns True iff this call started a new attempt.
        """
        if source_registry().get(slug) is None:
            # Nothing registered to hand refreshed cookies to. Two ways to
            # get here: the wizard never ran (genuinely not set up), or it
            # ran but the source is toggled off — app startup only builds
            # the YT source when it's enabled. Saved auth tells them apart,
            # and the settings row right above this button says "signed in"
            # in the second case, so "isn't set up" would read as a lie.
            from .. import auth as auth_module
            try:
                signed_in = bool(auth_module.have_auth())
            except Exception:
                signed_in = False
            if signed_in:
                msg = "youtube music is turned off. enable it in settings → sources"
            else:
                msg = "youtube music isn't set up"
            self.statusBar().showMessage(theming.phrase(msg))
            self.session_refresh_finished.emit(False, msg)
            return False
        self._manual_refresh_notify = True
        self._refresh_slug = slug
        self.statusBar().showMessage(theming.phrase("refreshing youtube music session…"))
        if self._auto_refresh_inflight:
            return False
        from .wizard import refresh_token_async
        self._auto_refresh_inflight = True
        # A manual attempt still counts against the AUTO cooldown: if this
        # import doesn't stick, the heartbeat shouldn't burn cycles retrying
        # the same jar seconds later. The manual path itself never checks it.
        self._auto_refresh_at = time.monotonic()
        refresh_token_async(self._on_manual_refresh_done, self._on_manual_refresh_failed)
        return True

    def _on_manual_refresh_done(self, profile_label: str) -> None:
        """Bound method (never a lambda) — see refresh_token_async."""
        self._auto_refresh_inflight = False
        self._manual_refresh_notify = False
        slug = getattr(self, "_refresh_slug", "ytmusic")
        from .toast import show_toast
        if not profile_label:
            # Every profile came back signed out. A refresh can only copy a
            # live session, not mint one — the user has to sign in first.
            self.statusBar().showMessage(theming.phrase("no signed-in browser found"))
            show_toast(
                self.toast_host(),
                "no signed-in browser found",
                action_label="sign in",
                on_action=lambda: self._open_source_reauth(slug),
            )
            try:
                self.source_view.refresh_statuses()
                self.source_view._refresh_dot_for(slug)
            except Exception:
                pass
            self.session_refresh_finished.emit(
                False, "no signed-in browser found. sign in from the sources tab"
            )
            return
        source = source_registry().get(slug)
        try:
            rebuilt = bool(source.reload_client())
        except Exception:
            rebuilt = False
        self._auth_expired_toasted.discard(slug)
        self._expiry_warned = False      # fresh cookies → watch the new deadline
        if not rebuilt:
            show_toast(self.toast_host(), "session refreshed. restart tide to use it")
            self.session_refresh_finished.emit(
                True, "session refreshed. restart tide to use it"
            )
            return
        self.statusBar().showMessage(theming.phrase("session refreshed from {}", profile_label))
        show_toast(self.toast_host(),
                   theming.phrase("session refreshed from {}", profile_label),
                   cased=True)
        try:
            self.source_view.refresh_statuses()
            self.source_view._refresh_dot_for(slug)
        except Exception:
            pass
        self._refresh_after_reauth(slug)
        self.session_refresh_finished.emit(
            True, f"session refreshed from {profile_label}"
        )

    def _on_manual_refresh_failed(self, message: str) -> None:
        """Bound method (never a lambda) — see refresh_token_async."""
        self._auto_refresh_inflight = False
        self._manual_refresh_notify = False
        self.statusBar().showMessage(theming.phrase("session refresh failed: {}", message))
        from .toast import show_toast
        show_toast(self.toast_host(),
                   theming.phrase("session refresh failed: {}", message),
                   cased=True)
        self.session_refresh_finished.emit(False, f"session refresh failed: {message}")

    def _begin_source_reauth(self, slug: str) -> None:
        """Toast-action handler for [refresh token].

        For YT Music, delegate to refresh_session_manual: the user clicked,
        so the loud finish is exactly right, and going through the manual
        path keeps the in-flight dedup honest — a click landing while the
        silent auto attempt (or an earlier click's attempt) is still running
        must not start a second cookie harvest, with its second keyring
        prompt. The browser is usually still signed in, so the whole thing
        resolves in one click with no dialog; only when no browser holds a
        live session does the completion toast point at sign-in, which is
        the case where the user genuinely has to go log in again."""
        if slug == "ytmusic":
            self.refresh_session_manual(slug)
            return
        self._open_source_reauth(slug)

    def _refresh_after_reauth(self, slug: str) -> None:
        if source_registry().active_slug != slug:
            return
        # Reload the views that went stale/empty under the dead session.
        try:
            self.explore_view.reload()
        except Exception:
            pass
        try:
            self.library_view.reload_playlists()
        except Exception:
            pass
        try:
            self.source_view.refresh_statuses()
        except Exception:
            pass

    def _open_source_reauth(self, slug: str) -> None:
        """Fallback path: open the source's own sign-in flow. The modal must
        NOT open inside the click handler (PySide6 + py3.14 segfault) — defer
        a tick, then run the source panel's shared re-auth flow."""
        def _open() -> None:
            try:
                ok = self.source_view.reauth_source(slug)
            except Exception:
                ok = False
            # Either way, allow a future expiry to re-notify: on success the
            # source's flag was reset; on cancel the user said "not now" and
            # the Sources tab keeps showing the expired state.
            self._auth_expired_toasted.discard(slug)
            if not ok:
                return
            source = source_registry().get(slug)
            from .toast import show_toast
            show_toast(self.toast_host(), f"{getattr(source, 'name', slug)}: signed back in")
            self._refresh_after_reauth(slug)
        QTimer.singleShot(0, _open)

    def _on_source_enabled_changed(self, slug: str, enabled: bool) -> None:
        if slug == "local" and enabled:
            reg = source_registry()
            local = reg.get("local")
            if local is not None:
                self._rescan_local_in_background(local)

    def _persist_settings(self) -> None:
        """Persist hook for the source panel's settings_changed signal —
        field-scoped to exactly what the panel can change, so it can't
        revert another saver's (mini, preset flip) work."""
        if not hasattr(self, "_settings") or self._settings is None:
            return
        try:
            from .. import settings as _settings_module
            _settings_module.save_fields(
                self._settings,
                "sources_enabled", "active_source", "federated_search",
            )
        except Exception:
            pass

    # ---------- nav ----------

    def _ui_sound(self, key: str) -> None:
        """Forward to the optional UiSoundPlayer attached by app.py. No-op
        in headless/test contexts where it was never bound, or when the
        master toggle / music-playing mute is in effect (the player's
        own guards handle those)."""
        player = getattr(self, "ui_sounds", None)
        if player is not None:
            try:
                player.play(key)
            except Exception:
                pass

    # stack index → rail slot, for the current-view marker. 5 (unused),
    # 6 album, 7 artist and 11 song page are detail pages: no entry, so
    # the marker stays on the root they were opened from.
    _NAV_ROOT_VIEWS: dict[int, str] = {
        0: "home", 1: "library", 2: "queue", 3: "lyrics", 4: "history",
        8: "visualizer", 9: "source", 10: "audio_fx", 12: "plugins",
        13: "settings",
    }

    def _mark_nav_current(self, index: int) -> None:
        slot = self._NAV_ROOT_VIEWS.get(int(index))
        if slot is None:
            return
        for name, btn in self._nav_buttons.items():
            btn.setCurrent(name == slot)

    def _fit_nav_rail(self, theme, *, animate: bool = False, on_done=None) -> None:
        """Rail geometry per aesthetic. brutalist: the 140px column it has
        always been. modern: wider, rows that fill it and breathe. With
        ``animate`` the width eases to its target through the motion
        profile (a fold / unfold); theme and scale changes snap."""
        from . import scale as _scale
        modern = getattr(theme, "aesthetic", "") == "modern"
        collapsed = self._rail_collapsed()
        if modern:
            target = _scale.px(56 if collapsed else 176)
            self._nav_col.setSpacing(_scale.px(3))
            h, v = _scale.px(8), _scale.px(12)
            self._nav_col.setContentsMargins(h, v, h, v)
        else:
            target = _scale.px(56) if collapsed else 140
            self._nav_col.setSpacing(2)
            self._nav_col.setContentsMargins(10, 14, 10, 14)
        nav = self._nav_frame
        if not animate or not nav.isVisible() or nav.width() == target:
            from . import motion as motion_module
            motion_module._cancel_prior(nav, "rail-width")
            nav.setFixedWidth(target)
            if on_done:
                on_done()
            return
        from . import motion as motion_module
        motion_module.value_lerp(
            float(nav.width()), float(target),
            on_update=lambda v: nav.setFixedWidth(int(round(v))),
            dur=motion_module.dur("short"), easing=motion_module.ease("out"),
            on_done=on_done, owner=nav, kind="rail-width")

    def _fit_strip_inset(self, theme) -> None:
        """modern floats the strip: inset from the sides and the bottom so
        its rounded corners and hairline read against the backdrop
        (theming._MODERN_SHELL_QSS draws them). brutalist keeps the bar
        flush, edge to edge, as it always was."""
        from . import scale as _scale
        row = getattr(self, "_strip_row", None)
        if row is None:
            return
        modern = getattr(theme, "aesthetic", "") == "modern"
        if modern:
            side, top, bottom = _scale.px(12), _scale.px(4), _scale.px(10)
            row.setContentsMargins(side, top, side, bottom)
        else:
            row.setContentsMargins(0, 0, 0, 0)
        self._place_up_next(modern)

    def _place_up_next(self, modern: bool) -> None:
        """Classic strip only: "next" above the title in brutalist, under
        it in modern. The compact strip centres its own stack."""
        col = getattr(self, "_strip_right_col", None)
        if col is None or col.indexOf(self.up_next) < 0:
            return
        mode = (getattr(self, "_bar_cfg", None) or {}).get("next", "auto")
        if mode == "above":
            modern = False
        elif mode == "below":
            modern = True
        want = 1 if modern else 0
        if col.indexOf(self.up_next) == want:
            return
        col.removeWidget(self.up_next)
        col.insertWidget(want, self.up_next)

    def _set_stack_index(self, target: int) -> None:
        """Switch the central stack with a motion-aware crossfade. The
        motion module short-circuits to a synchronous index swap when
        intensity is 'off', so this is one line for all three settings."""
        if self.stack.currentIndex() == target:
            return
        from . import motion as motion_module
        try:
            # dur() is profile-aware; overshoot is the springy
            # dialect's snapshot lift, gated inside crossfade_stack —
            # mechanical and OFF keep exactly the old behavior.
            motion_module.crossfade_stack(
                self.stack, target, dur=motion_module.dur("short"),
                overshoot=True,
            )
        except Exception:
            self.stack.setCurrentIndex(target)

    def _switch_view(self, name: str) -> None:
        # Recording the previous root view for the back-stack — never push
        # transient detail pages.
        prev = self.stack.currentIndex()
        self._ui_sound("nav")
        if name in ("home", "search", "explore"):
            self._set_stack_index(0)
            self.explore_view.ensure_loaded()
            if name == "search":
                self.search.setFocus()
        elif name == "library":
            self._set_stack_index(1)
            if self.library_view.playlist_count() == 0:
                self.library_view.reload_playlists()
        elif name == "queue":
            self._set_stack_index(2)
        elif name == "lyrics":
            self._set_stack_index(3)
            self.lyrics_view.show_for(self._current)
        elif name == "history":
            self._set_stack_index(4)
            self.history_view.reload()
        elif name == "visualizer":
            self._set_stack_index(8)
        elif name == "source":
            if self.nav_source_btn.isHidden():
                return
            self._set_stack_index(9)
            self.source_view.refresh_statuses()
        elif name == "audio_fx":
            self._set_stack_index(10)
        elif name == "plugins":
            self._ensure_store_view()
            self._set_stack_index(12)
            shown = getattr(self.store_view, "shown", None)
            if callable(shown):
                shown()
        elif name == "settings":
            self._show_settings_page()
        # Reset back-stack on root-level navigation so [back] doesn't
        # bounce between top-level views.
        if prev in (6, 7, 11) and self.stack.currentIndex() not in (6, 7, 11):
            self._view_history.clear()

    def _push_view(self, target_index: int) -> None:
        if self.stack.currentIndex() != target_index:
            self._view_history.append(self.stack.currentIndex())
            self._set_stack_index(target_index)

    def _go_back(self) -> None:
        self._ui_sound("back")
        if self._view_history:
            self._set_stack_index(self._view_history.pop())
        else:
            # Fallback: go to search.
            self._set_stack_index(0)

    # ---------- search ----------

    def _on_search(self) -> None:
        # Invalidate any in-flight search first — even on the empty-query
        # path, so a straggler can't paint results over the home screen.
        self._search_gen += 1
        gen = self._search_gen
        q = self.search.text().strip()
        if not q:
            self._enter_home_mode()
            return
        self._enter_results_mode()
        self.heading.set_label("searching “{}”", q)
        self.results.clear()
        self.results_cards.clear()

        # Federated mode: songs filter only, fan out to every enabled source.
        federated = (
            getattr(self, "_settings", None) is not None
            and bool(self._settings.federated_search)
            and self._search_filter == "songs"
        )

        if federated:
            self.statusBar().showMessage(theming.phrase("federated search: {}", q))
            worker = _FederatedSearchWorker(q, gen)
            # Federated worker uses QThreadPool internally — no QThread needed.
            worker.done.connect(self._on_results)
            worker.failed.connect(self._on_search_failed)
            self._search_worker = worker
            worker.run()
            return

        self.statusBar().showMessage(
            theming.phrase("searching {}: {}", self._search_filter, q))
        thread = QThread()
        worker = _SearchWorker(self.api, q, self._search_filter, gen)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_results)
        worker.failed.connect(self._on_search_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._search_thread = thread
        self._search_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _set_search_filter(self, name: str) -> None:
        if name == self._search_filter:
            return
        self._search_filter = name
        # Re-run with the new filter if there's an active query.
        if self.search.text().strip():
            self._on_search()

    def _on_results(self, gen: int, filter_: str, items: list) -> None:
        if gen != self._search_gen:
            return   # straggler from an abandoned query
        # Filter could have changed since this query started — discard stale.
        # (Still needed alongside the gen: switching filters with an empty
        # search box doesn't start a new search, so it doesn't bump the gen.)
        if filter_ != self._search_filter:
            return
        if not items:
            self.heading.set_label("no results")
            self.statusBar().showMessage(theming.phrase("no results"))
            return
        self.heading.set_label("results", detail=str(len(items)))
        self.statusBar().showMessage(theming.phrase(f"{len(items)} results"))

        is_cards = filter_ in ("albums", "artists", "playlists")
        self.results.setVisible(not is_cards)
        self._results_card_scroll.setVisible(is_cards)

        if not is_cards:
            marker = self._list_marker()
            federated = (
                getattr(self, "_settings", None) is not None
                and bool(self._settings.federated_search)
                and filter_ == "songs"
            )
            reg = source_registry()
            for tr in items:
                artist = theming.styled_case(tr.artists or "")
                title = theming.styled_case(tr.title or "")
                dur = tr.duration or ""
                tag = ""
                if federated:
                    src = reg.get(getattr(tr, "source", "") or "")
                    if src is not None and src.short_tag:
                        tag = f"[{src.short_tag}] "
                label = f"{marker}{tag}{artist} — {title}"
                if dur:
                    gap = max(2, 60 - len(label) - len(dur))
                    label = f"{label}{' ' * gap}{dur}"
                item = QListWidgetItem(label)
                item.setData(Qt.UserRole, tr)
                self.results.addItem(item)
            n = int(getattr(getattr(self, "_settings", None),
                            "prefetch_warm_results", 3) or 0)
            if n > 0:
                try:
                    self._prefetch.warm(items, limit=n)
                except Exception:
                    pass
            return

        # Cards (albums, artists, or community playlists).
        from .card import Card
        for entry in items:
            if filter_ == "albums":
                c = Card(entry.title, entry.artists, entry.thumbnail, entry)
                c.clicked.connect(self._open_album_entry)
            elif filter_ == "playlists":
                c = Card(entry.title, entry.description, entry.thumbnail, entry)
                c.clicked.connect(self._open_playlist_entry)
            else:
                c = Card(entry.name, "artist", entry.thumbnail, entry, circular=True)
                c.clicked.connect(self._open_artist_entry)
            self.results_cards.add_card(c)

    def _on_search_failed(self, gen: int, msg: str) -> None:
        if gen != self._search_gen:
            return   # a newer search is running/done — don't clobber it
        self.heading.set_label("search failed")
        self.statusBar().showMessage(theming.phrase("search failed: {}", msg))

    # ---------- result interactions ----------

    def _on_result_activated(self, item: QListWidgetItem) -> None:
        tr: api.Track = item.data(Qt.UserRole)
        if tr:
            self._play_now(tr, seed_radio=self._auto_radio_on_play)

    def _on_results_menu(self, pos) -> None:
        item = self.results.itemAt(pos)
        if not item:
            return
        tr: api.Track = item.data(Qt.UserRole)
        if not tr:
            return
        menu = QMenu(self.results)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        a_play = QAction(theming.phrase("play now"), menu)
        a_next = QAction(theming.phrase("play next"), menu)
        a_add  = QAction(theming.phrase("add to queue"), menu)
        a_radio = QAction(theming.phrase("start radio from here"), menu)
        a_artist = QAction(theming.phrase("view artist"), menu)
        for a in (a_play, a_next, a_add, a_radio, a_artist):
            menu.addAction(a)
        a_play.triggered.connect(lambda: self._play_now(tr, seed_radio=False))
        a_next.triggered.connect(lambda: self._queue_next(tr))
        a_add.triggered.connect(lambda: self._queue_add(tr))
        a_radio.triggered.connect(lambda: self._start_radio(tr))
        a_artist.triggered.connect(lambda: self._open_artist_by_name(tr.artists))
        a_info = QAction(theming.phrase("song info"), menu)
        menu.addAction(a_info)
        a_info.triggered.connect(lambda: self.open_song_page(tr))
        self._attach_playlist_menu(menu, tr)
        if self._track_can_dislike(tr):
            menu.addSeparator()
            a_less = QAction(theming.phrase("dislike"), menu)
            menu.addAction(a_less)
            a_less.triggered.connect(lambda: self._dislike_track(tr))
        menu.exec(self.results.viewport().mapToGlobal(pos))

    def _track_can_dislike(self, tr: api.Track) -> bool:
        """True when the track's source actually implements a dislike — a
        negative-signal write, not just the like toggle. Checked as an
        override (not a capability key) so a source that grows ``rating``
        without a dislike path never shows a dead menu item."""
        from ..sources.base import MusicSource
        src = source_registry().get(tr.source or "ytmusic")
        return (src is not None
                and type(src).dislike_song is not MusicSource.dislike_song)

    # ---------- queue interactions ----------

    def _on_queue_double(self, index) -> None:
        if not index.isValid():
            return
        self._play_index(index.row())

    def _on_queue_menu(self, pos) -> None:
        idx = self.queue_view.indexAt(pos)
        if not idx.isValid():
            return
        row = idx.row()
        tr: api.Track | None = self.queue.data(idx, Role.Track)
        if not tr:
            return
        menu = QMenu(self.queue_view)
        menu.setAttribute(Qt.WA_DeleteOnClose)
        a_play = QAction(theming.phrase("play now"), menu)
        a_radio = QAction(theming.phrase("start radio from here"), menu)
        a_remove = QAction(theming.phrase("remove"), menu)
        for a in (a_play, a_radio, a_remove):
            menu.addAction(a)
        a_play.triggered.connect(lambda: self._play_index(row))
        a_radio.triggered.connect(lambda: self._start_radio(tr))
        a_remove.triggered.connect(lambda: self.queue.remove(row))
        a_info = QAction(theming.phrase("song info"), menu)
        menu.addAction(a_info)
        a_info.triggered.connect(lambda: self.open_song_page(tr))
        self._attach_playlist_menu(menu, tr)
        if self._track_can_dislike(tr):
            menu.addSeparator()
            a_less = QAction(theming.phrase("dislike"), menu)
            menu.addAction(a_less)
            a_less.triggered.connect(lambda: self._dislike_track(tr))
        menu.exec(self.queue_view.viewport().mapToGlobal(pos))

    def _on_radio_toggle(self) -> None:
        if self.queue.radio_enabled:
            self.queue.disable_radio()
        else:
            seed = self._current.video_id if self._current else None
            if not seed and self.queue.current:
                seed = self.queue.current.video_id
            self.queue.enable_radio(seed)

    # ---------- queue actions ----------

    def _play_now(self, track: api.Track, seed_radio: bool = False) -> None:
        # Replace queue with just this track, set current, play it. If
        # seed_radio is true, also turn radio on so the queue refills.
        self.queue.blockSignals(True)
        self.queue.clear()
        self.queue.blockSignals(False)
        self.queue.add(track)
        self.queue.set_current(0)
        if seed_radio:
            self.queue.enable_radio(track.video_id)
        self._play_track(track)

    def _queue_add(self, track: api.Track) -> None:
        self.queue.add(track)
        self.statusBar().showMessage(theming.phrase(
            f"added to queue ({self.queue.upcoming_count} upcoming)"))
        if self.queue.current is None:
            self.queue.set_current(self.queue.rowCount() - 1)
            self._play_track(track)

    def _queue_next(self, track: api.Track) -> None:
        self.queue.add_next(track)
        self.statusBar().showMessage(theming.phrase(
            f"queued next ({self.queue.upcoming_count} upcoming)"))
        if self.queue.current is None:
            self.queue.set_current(0)
            self._play_track(self.queue.current)

    def _start_radio(self, track: api.Track) -> None:
        self._play_now(track, seed_radio=True)
        self.statusBar().showMessage(theming.phrase("radio started"))

    def _on_f11(self) -> None:
        # On the visualizer view F11 keeps its original meaning
        # (fullscreen the canvas); everywhere else it opens the
        # fullscreen now-playing mode.
        if self.stack.currentIndex() == 8:
            self.visualizer_view._toggle_fullscreen()
        else:
            self.toggle_fullscreen_mode()

    # ---------- discovery navigation ----------

    def _open_album_entry(self, entry: api.AlbumEntry) -> None:
        if not entry:
            return
        self.album_view.open_album(entry.browse_id, title_hint=entry.title, thumbnail_hint=entry.thumbnail)
        self._push_view(6)

    def _open_album_browse_id(self, browse_id: str) -> None:
        if not browse_id:
            return
        self.album_view.open_album(browse_id)
        self._push_view(6)

    def _open_artist_entry(self, entry: api.ArtistEntry) -> None:
        if not entry:
            return
        self.artist_view.open_artist(entry.channel_id, name_hint=entry.name, thumbnail_hint=entry.thumbnail)
        self._push_view(7)

    def _open_artist_by_id(self, channel_id: str) -> None:
        if not channel_id:
            return
        self.artist_view.open_artist(channel_id)
        self._push_view(7)

    def _open_artist_by_name(self, name: str) -> None:
        """Album view and the home hero fire this with an artist name. Look
        up the top match in the background and open the first hit."""
        if not name:
            return
        from PySide6.QtCore import QObject as _QO, QThread as _QT, Signal as _QSig
        class _LookupWorker(_QO):
            found = _QSig(object, str)
            failed = _QSig(str)
            def __init__(self, api_obj, name):
                super().__init__()
                self.api = api_obj
                self.name = name
            def run(self):
                try:
                    arts = self.api.search_artists(self.name, limit=1)
                    self.found.emit(arts[0] if arts else None, self.name)
                except Exception as e:
                    self.failed.emit(str(e))
        thread = _QT()
        worker = _LookupWorker(self.api, name)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        # Bound methods, not closures: a closure tied to a worker signal runs
        # on the worker's thread, and opening the artist page from there
        # crashed tide (its cover fetch touches the GUI thread's network).
        worker.found.connect(self._on_artist_lookup_found)
        worker.failed.connect(self._on_artist_lookup_failed)
        worker.found.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        # Hold refs so they don't GC.
        self._artist_lookup_thread = thread
        self._artist_lookup_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_artist_lookup_found(self, entry, name: str) -> None:
        if entry is not None:
            self._open_artist_entry(entry)
        else:
            self.statusBar().showMessage(
                theming.phrase("no artist found for {!r}", name))

    def _on_artist_lookup_failed(self, message: str) -> None:
        self.statusBar().showMessage(
            theming.phrase("artist lookup failed: {}", message))

    def open_song_page(self, track: api.Track | None) -> None:
        """The v1.5 watch panel. Reachable from the now-playing label and
        the per-track "song info" menu item — works for any track, playing
        or not."""
        if track is None or not track.video_id:
            return
        self.song_view.open_track(track)
        self._push_view(11)

    def _on_song_page_seek(self, track: api.Track, secs: float) -> None:
        """Timestamp link inside a comment. Same track that's playing →
        plain seek; anything else starts the track through the normal play
        path with a pending seek that lands on first PLAYING (the same
        mechanism the karaoke swap uses)."""
        if self._current and self._current.video_id == track.video_id:
            try:
                self.player.seek(secs)
            except Exception:
                pass
            return
        self._pending_seek = max(0.0, float(secs or 0.0))
        self._play_now(track, False)

    def _open_playlist_entry(self, entry: api.PlaylistEntry) -> None:
        # Hand off to the library view's detail page, then switch to it.
        if not entry:
            return
        self.library_view.open_playlist(entry)
        # Keep library nav highlighted; LibraryView handles internal detail.
        self.stack.setCurrentIndex(1)

    def _play_all(self, tracks: list[api.Track]) -> None:
        """Replace queue with `tracks`, start the first one. No radio seed —
        the playlist itself is the timeline."""
        if not tracks:
            return
        # Rebuild queue from scratch.
        self.queue.disable_radio()
        self.queue.blockSignals(True)
        self.queue.clear()
        self.queue.blockSignals(False)
        self.queue.add_many(tracks)
        first = self.queue.set_current(0)
        if first:
            self._play_track(first)
        self.statusBar().showMessage(theming.phrase(f"playing {len(tracks)} tracks"))

    def _play_index(self, row: int) -> None:
        tr = self.queue.set_current(row)
        if tr:
            self._play_track(tr)

    # ---------- engine ----------

    def _play_track(self, track: api.Track) -> None:
        if track is None:
            return
        # Remember what we're leaving so [prev] can come back to it even when
        # the queue got replaced underneath us. Skipped while navigating back
        # (that would just re-push what we popped) and while restoring a
        # session (nothing was actually "played" yet).
        if (self._current is not None
                and not self._navigating_back
                and not self._restoring_session
                and self._current.video_id != track.video_id):
            self._push_play_history(self._current)
        # Any new play supersedes a pending in-flight join.
        self._awaiting_prefetch_vid = None
        self._await_fallback_timer.stop()
        self._current_ref = None
        self._perf_t0 = time.monotonic()
        self._perf_vid = track.video_id
        self._perf_path = "cold"
        self._perf_resolve_ms = None
        # Stop the previous track immediately. Otherwise its audio keeps
        # playing for the 1–3s the resolve worker takes, which feels broken
        # on a manual skip.
        self.player.stop()
        self._current = track
        self.now_label.setTrackAnimated(track.artists, track.title, track.album)
        self.now_label.setSource(_SOURCE_NAMES.get(track.source, track.source))
        self.now_label.setStatus("loading")
        # Stale numbers from the previous track must not ride into this one;
        # fresh ones arrive via _on_insights_ready after audio starts.
        self.now_label.setInsights("")
        self._play_started_fired_for = None
        self._report_pending_for = None
        self.progress.reset()
        self._waveform.track_changed()
        self._waveform.set_duration(float(getattr(track, "duration_seconds", 0) or 0))
        self._update_time_label(0.0, 0.0)
        style = getattr(self._settings, "loading_indicator_style", "blocks") \
            if hasattr(self, "_settings") and self._settings is not None else "blocks"
        self._loading.set_style(style)
        self._loading.start(theming.phrase("resolving stream"))
        self._fetch_art(track)
        # Log to history. Skip if we're restoring a session — that's a resume,
        # not a fresh play.
        if not self._restoring_session:
            try:
                history_module.append(track)
            except Exception:
                pass

        # The next-track prefetch armer is keyed on what's playing; new track
        # → fresh window to arm for whatever comes after it.
        self._prefetch_armed_for = None

        # Cache hit? Skip the resolve worker entirely — load straight into
        # the player. This is the happy path for "user pressed next while the
        # current track was nearly done."
        cached = self._prefetch.lookup(track.video_id)
        if cached is not None:
            self._perf_path = "prefetch-hit"
            self._on_resolved(track.video_id, cached)
            return

        if self._prefetch.is_inflight(track.video_id):
            # A hover/press/warm prefetch is already resolving this exact
            # track — join it instead of racing a duplicate yt-dlp round
            # trip. prefetch.resolved/failed land on the GUI thread and
            # continue in _on_prefetch_join_*.
            self._perf_path = "inflight-join"
            self._awaiting_prefetch_vid = track.video_id
            self._await_fallback_timer.start()
            return

        self._spawn_resolve_worker(track)

    def _spawn_resolve_worker(self, track: api.Track) -> None:
        thread = QThread()
        worker = _ResolveWorker(track)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.resolved.connect(self._on_resolved)
        worker.failed.connect(self._on_resolve_failed)
        worker.resolved.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._resolve_thread = thread
        self._resolve_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    # ---------- in-flight prefetch join ----------

    def _on_prefetch_join_resolved(self, video_id: str) -> None:
        if video_id != self._awaiting_prefetch_vid:
            return
        self._awaiting_prefetch_vid = None
        self._await_fallback_timer.stop()
        if not self._current or self._current.video_id != video_id:
            return
        ref = self._prefetch.lookup(video_id)
        if ref is not None:
            self._on_resolved(video_id, ref)
        else:
            # Resolved but already expired/invalidated (edge) — do it ourselves.
            self._spawn_resolve_worker(self._current)

    def _on_prefetch_join_failed(self, video_id: str, _msg: str) -> None:
        if video_id != self._awaiting_prefetch_vid:
            return
        self._awaiting_prefetch_vid = None
        self._await_fallback_timer.stop()
        if self._current and self._current.video_id == video_id:
            # One explicit retry — parity with the duplicate worker the old
            # code effectively raced here. A second failure surfaces through
            # _on_resolve_failed as before.
            self._spawn_resolve_worker(self._current)

    def _stream_ref_for(self, track) -> StreamRef | None:
        """The playing StreamRef if ``track`` is what's playing. Called
        from the word-timing worker thread: reads only, never touches Qt."""
        cur = self._current
        if cur is None or track is None or getattr(track, "video_id", None) != cur.video_id:
            return None
        return self.current_stream_ref()

    def current_stream_ref(self) -> StreamRef | None:
        """The StreamRef playing now, or None until the current track has
        resolved. What the ambient controller hands the beat analyzer."""
        cur, held = self._current, self._current_ref
        if cur is None or held is None or held[0] != cur.video_id:
            return None
        return held[1]

    def _on_prefetch_resolved_track(self, track, ref) -> None:
        ambient = getattr(self, "_ambient", None)
        if ambient is not None and isinstance(ref, StreamRef):
            try:
                ambient.prefetch_beats(track, ref)
            except Exception:
                pass

    def _on_prefetch_join_timeout(self) -> None:
        vid = self._awaiting_prefetch_vid
        self._awaiting_prefetch_vid = None
        if vid and self._current and self._current.video_id == vid:
            self._spawn_resolve_worker(self._current)

    def _on_resolved(self, video_id: str, ref: object) -> None:
        if not self._current or self._current.video_id != video_id:
            return
        if self._perf_t0 is not None and self._perf_vid == video_id:
            self._perf_resolve_ms = (time.monotonic() - self._perf_t0) * 1000.0
        if isinstance(ref, StreamRef):
            self._current_ref = (video_id, ref)
            self.player.load_ref(ref)
        else:
            # Defensive: handle a bare URL if some path still emits one.
            self.player.load_url(str(ref))
        # The active backend flips inside load_ref (router._activate) —
        # re-evaluate whether the speed control is honest for it.
        self._refresh_speed_support()
        self.now_label.setStatus("")
        # Resolve done — switch the indicator's leading text. PLAYING state
        # (which fires when mpv actually starts audio) finishes the indicator.
        self._loading.update_message("buffering")
        self.play_btn.setEnabled(True)
        # Like only when the track's source supports rating. Same for radio.
        cur_source = source_registry().get(self._current.source or "ytmusic") if self._current else None
        can_like = bool(cur_source and cur_source.supports("rating"))
        can_radio = bool(cur_source and cur_source.supports("radio"))
        self.like_btn.setEnabled(can_like)
        for w in self._companions():
            w.set_like_enabled(can_like)
        self.radio_btn.setEnabled(can_radio)
        # Like state: the track's own likeStatus when it came with one
        # (playlists, liked songs, radio), then the source's answer.
        self._liked_current = _like_status(self._current)
        self._refresh_like_button()
        if can_like and self._current is not None:
            self._lookup_like(cur_source, self._current.video_id)
        self._refresh_nav_buttons()
        # The song's own lyric timing nudge, for every lyric reader (the
        # views, discord's line, plugins), open lyrics view or not.
        from . import lyrics as lyrics_ui
        lyrics_ui.song_changed(self._current)
        # If lyrics is the active view, refresh it for the new track.
        if self.stack.currentIndex() == 3:
            self.lyrics_view.show_for(self._current)

    def _lookup_like(self, source, video_id: str) -> None:
        if not video_id:
            return
        thread = QThread()
        worker = _LikeStateWorker(source, video_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_like_state)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        qthreads.retain(thread, worker)
        thread.start()

    def _on_like_state(self, video_id: str, liked) -> None:
        if liked is None or not self._current or self._current.video_id != video_id:
            return
        if not self.like_btn.isEnabled():
            return          # a like click is in flight; it has the say
        if bool(liked) != self._liked_current:
            self._liked_current = bool(liked)
            self._refresh_like_button()

    def _on_resolve_failed(self, video_id: str, msg: str) -> None:
        self._loading.cancel()
        # Sibling of the "tide: play" summary line — failures were invisible
        # in the journal, which made "some songs error" undiagnosable after
        # the fact. Always on for the same reason the play line is.
        print(f"tide: resolve-failed {video_id} msg={msg}", file=sys.stderr)
        self.statusBar().showMessage(theming.phrase("couldn't resolve: {}", msg))
        self.now_label.setStatus("error")
        from .toast import show_toast
        show_toast(self.toast_host(),
                   theming.phrase("couldn't get audio: {}", msg[:80]),
                   cased=True)

    def _on_play_clicked(self) -> None:
        self.player.toggle()

    def _on_like_clicked(self) -> None:
        if not self._current:
            return
        target = not self._liked_current
        # Optimistic UI flip.
        self._liked_current = target
        self._refresh_like_button()
        self.like_btn.setEnabled(False)
        for w in self._companions():
            w.set_like_enabled(False)

        thread = QThread()
        worker = _RateWorker(self.api, self._current.video_id, target)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_rate_done)
        worker.failed.connect(self._on_rate_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._rate_thread = thread
        self._rate_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_rate_done(self, video_id: str, liked: bool) -> None:
        if self._current and self._current.video_id == video_id:
            self.statusBar().showMessage(
                theming.phrase("liked" if liked else "removed like"))
            self.like_btn.setEnabled(True)
            for w in self._companions():
                w.set_like_enabled(True)

    def _on_rate_failed(self, video_id: str, msg: str) -> None:
        # Revert optimistic flip.
        if self._current and self._current.video_id == video_id:
            self._liked_current = not self._liked_current
            self._refresh_like_button()
            self.like_btn.setEnabled(True)
            for w in self._companions():
                w.set_like_enabled(True)
        self.statusBar().showMessage(theming.phrase("couldn't update like: {}", msg))

    def _refresh_like_button(self) -> None:
        glyph = glyphs.glyph("like_on" if self._liked_current else "like_off")
        self.like_btn.setLabel(glyph)
        self.like_btn.setGlyph(glyph)
        # modern: a liked song's heart takes the accent, like shuffle on
        self.like_btn.setActiveState(self._liked_current, modern_only=True)
        for w in self._companions():
            w.set_liked(self._liked_current)
        from .. import plugin_host
        host = plugin_host.host()
        if host is not None:
            host.notify_liked(self._liked_current)

    # ---------- v1.5 insights + play reporting ----------

    def _spawn_play_started_worker(self, track: api.Track, *,
                                   report: bool = False,
                                   insights: bool = True) -> None:
        source = source_registry().get(track.source or "ytmusic")
        if source is None:
            return
        report = report and source.supports("history_sync")
        insights = insights and source.supports("insights")
        if not (report or insights):
            return
        thread = QThread()
        worker = _PlayStartedWorker(source, track, report, insights)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.insights_ready.connect(self._on_insights_ready)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._play_started_thread = thread
        self._play_started_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_insights_ready(self, video_id: str, insights: object) -> None:
        if not self._current or self._current.video_id != video_id:
            return
        from ..sources.base import human_count
        views = human_count(getattr(insights, "views", 0))
        likes = human_count(getattr(insights, "likes", 0))
        # Structured, so the bar's info lines can pick them one by one;
        # the label composes the joined form (a lone year with no counts
        # still stays out of it — it reads like a typo).
        self.now_label.setInsightParts({
            "plays": f"{views} plays" if views else "",
            "likes": f"{likes} likes" if likes else "",
            "year": str(getattr(insights, "year", "") or ""),
        })

    # ---------- v1.5 add-to-playlist ----------

    PLAYLIST_CACHE_TTL = 600.0

    def _playlist_edit_source(self, tr: api.Track):
        """The track's source, iff it can hold this track in a playlist."""
        src = source_registry().get(tr.source or "ytmusic")
        if src is not None and src.supports("playlist_edit") \
                and src.supports("library"):
            return src
        return None

    def _attach_playlist_menu(self, menu: QMenu, tr: api.Track) -> None:
        src = self._playlist_edit_source(tr)
        if src is None:
            return
        sub = menu.addMenu(theming.phrase("add to playlist"))
        cached = getattr(self, "_playlist_menu_cache", None)
        fresh = (cached is not None and
                 time.monotonic() - getattr(self, "_playlist_cache_at", 0.0)
                 < self.PLAYLIST_CACHE_TTL)
        a_new = QAction(theming.phrase("new playlist…"), sub)
        a_new.triggered.connect(lambda: self._create_playlist_with(src, tr))
        sub.addAction(a_new)
        if not fresh:
            loading = QAction(theming.phrase("loading playlists…"), sub)
            loading.setEnabled(False)
            sub.addAction(loading)
            self._warm_playlist_cache(src)
            return
        sub.addSeparator()
        for p in cached:
            if p.playlist_id in ("", "LM"):
                continue        # liked songs isn't an add target — that's ♥
            a = QAction(p.title or p.playlist_id, sub)
            a.triggered.connect(
                lambda _=False, pid=p.playlist_id, title=p.title:
                self._add_track_to_playlist(src, tr, pid, title))
            sub.addAction(a)

    def _warm_playlist_cache(self, src) -> None:
        if getattr(self, "_playlist_cache_warming", False):
            return
        self._playlist_cache_warming = True

        class _W(QObject):
            done = Signal(list)
            failed = Signal(str)

            def run(self_inner) -> None:
                try:
                    self_inner.done.emit(src.get_library_playlists())
                except Exception as exc:
                    self_inner.failed.emit(str(exc))

        thread = QThread()
        worker = _W()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_playlist_cache)
        worker.failed.connect(lambda _m: self._on_playlist_cache(None))
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._plcache_thread = thread
        self._plcache_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_playlist_cache(self, items) -> None:
        self._playlist_cache_warming = False
        if items is None:
            return
        self._playlist_menu_cache = items
        self._playlist_cache_at = time.monotonic()

    def _add_track_to_playlist(self, src, tr: api.Track,
                               playlist_id: str, title: str) -> None:
        thread = QThread()
        worker = _PlaylistMutateWorker(
            lambda: src.add_to_playlist(playlist_id, [tr.video_id]),
            theming.phrase("added to {}", title))
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self.statusBar().showMessage)
        worker.failed.connect(self._on_playlist_mutate_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._plmut_thread = thread
        self._plmut_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _create_playlist_with(self, src, tr: api.Track | None,
                              video_ids: list[str] | None = None) -> None:
        from PySide6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(
            self, theming.phrase("new playlist"), theming.phrase("name:"))
        name = (name or "").strip()
        if not ok or not name:
            return
        ids = list(video_ids or ([] if tr is None else [tr.video_id]))
        thread = QThread()
        worker = _PlaylistMutateWorker(
            lambda: bool(src.create_playlist_remote(name, video_ids=ids)),
            theming.phrase("created {} ({} tracks)", name, len(ids)) if ids
            else theming.phrase("created {}", name))
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_playlist_created)
        worker.failed.connect(self._on_playlist_mutate_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._plmut_thread = thread
        self._plmut_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_playlist_mutate_failed(self, label: str, why: str) -> None:
        # label is already cased; the rest is tide's words or the error
        self.statusBar().showMessage(
            f"{label} — {why or theming.phrase('source refused')}")

    def _on_playlist_created(self, text: str) -> None:
        self.statusBar().showMessage(text)
        # New playlist must show up in the next add-to menu + library.
        self._playlist_menu_cache = None
        try:
            self.library_view.reload_playlists()
        except Exception:
            pass

    def _on_save_queue_as_playlist(self) -> None:
        """The queue as a draft playlist. Mixed-source queues save the
        tracks the target source can hold and say how many that was."""
        tracks = list(self.queue.tracks)
        if not tracks:
            self.statusBar().showMessage(theming.phrase("queue is empty"))
            return
        src = None
        ids: list[str] = []
        for tr in tracks:
            s = self._playlist_edit_source(tr)
            if s is None:
                continue
            if src is None:
                src = s
            if s is src:
                ids.append(tr.video_id)
        if src is None or not ids:
            self.statusBar().showMessage(
                theming.phrase("none of these tracks can be saved to a playlist"))
            return
        kept = len(ids)
        total = len(tracks)
        if kept < total:
            self.statusBar().showMessage(
                theming.phrase(f"saving {kept} of {total} tracks ({src.name})"))
        self._create_playlist_with(src, None, video_ids=ids)

    def _home_now(self):
        """What the home hero needs from the player and the queue."""
        from .home.hero import NowState
        q = self.queue
        cur = q.current
        state = getattr(self.player, "state", None)
        playing = state in (PlayState.PLAYING, PlayState.LOADING)
        upcoming: list = []
        pool: list = []
        more = 0
        # the hero lists as many of these as its card has room for
        LIST = 12
        if cur is not None:
            tracks = q.tracks
            if q.shuffle_enabled:
                nxt = q.peek_next()     # commits the pick, like the up-next line
                if nxt is not None:
                    upcoming = [(q.row_of(nxt.video_id), nxt)]
                played = getattr(q, "_played_vids", set())
                taken = {nxt.video_id} if nxt is not None else set()
                n = len(tracks)
                waiting = []
                # the rows after this one first, wrapping round: songs
                # still to come in the shuffle, in queue order
                for k in range(1, n):
                    i = (q.current_index + k) % n
                    t = tracks[i]
                    if t.video_id in played or t.video_id in taken:
                        continue
                    waiting.append((i, t))
                pool = waiting[:LIST]
                more = len(waiting)
            else:
                start = q.current_index + 1
                upcoming = [(i, tracks[i]) for i in range(start, min(len(tracks), start + 1 + LIST))]
                more = max(0, len(tracks) - start - len(upcoming))
        duration = 0.0
        try:
            duration = float(self.player.duration or 0.0)
        except Exception:
            pass
        if cur is not None and duration <= 0:
            duration = float(getattr(cur, "duration_seconds", 0) or 0)
        return NowState(track=cur, playing=playing,
                        position=float(getattr(self, "_last_position", 0.0) or 0.0),
                        duration=duration, index=q.current_index, count=q.rowCount(),
                        shuffle=q.shuffle_enabled, radio=q.radio_enabled,
                        upcoming=upcoming, more=more, pool=pool)

    def _home_now_changed(self, *_args) -> None:
        view = getattr(self, "explore_view", None)
        if view is not None:
            view.now_changed()

    def _on_hero_resume(self) -> None:
        """Hero [resume]: the session was already restored into the queue at
        startup, so resuming is just pressing play; with nothing restored,
        fall back to playing the queue's current or the last history track."""
        if self._current is not None:
            self.player.play()
            return
        if self.queue.current is not None:
            self._play_index(self.queue.current_index)
            return
        try:
            recent = history_module.read_recent(1)
        except Exception:
            recent = []
        if recent:
            self._play_now(recent[0].to_track(), False)

    def _on_likes_shuffle(self) -> None:
        """Hero [shuffle likes]: fetch the liked-songs playlist and play it
        shuffled. YT-only today (playlist id "LM"); the hero shows the
        button only for that source."""
        thread = QThread()
        worker = _PlaylistFetchWorker(self.api, "LM")
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_likes_ready)
        worker.failed.connect(
            lambda msg: self.statusBar().showMessage(
                theming.phrase("couldn't load likes: {}", msg)))
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._likes_thread = thread
        self._likes_worker = worker
        qthreads.retain(thread, worker)
        thread.start()
        self.statusBar().showMessage(theming.phrase("loading likes…"))

    def _on_likes_ready(self, detail: object) -> None:
        import random
        tracks = list(getattr(detail, "tracks", []) or [])
        if not tracks:
            self.statusBar().showMessage(theming.phrase("no liked songs yet"))
            return
        random.shuffle(tracks)
        self._play_all(tracks)
        self.statusBar().showMessage(
            theming.phrase(f"shuffling {len(tracks)} liked songs"))

    def _dislike_track(self, track: api.Track) -> None:
        source = source_registry().get(track.source or "ytmusic")
        if source is None or not source.supports("rating"):
            return
        # A dislike means "not this": radio won't bring it back this
        # session, a queued copy goes, and the playing one is skipped,
        # like the youtube music player does.
        self.queue.block_from_radio(track.video_id)
        cur = self.queue.current
        if cur is not None and cur.video_id == track.video_id:
            self._on_next_clicked()
        else:
            row = self.queue.row_of(track.video_id)
            if row > self.queue.current_index:
                self.queue.remove(row)
        thread = QThread()
        worker = _DislikeWorker(source, track.video_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_dislike_done)
        worker.failed.connect(self._on_dislike_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._dislike_thread = thread
        self._dislike_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_dislike_done(self, _video_id: str) -> None:
        self.statusBar().showMessage(theming.phrase("dislike sent"))

    def _on_dislike_failed(self, _video_id: str, msg: str) -> None:
        self.statusBar().showMessage(theming.phrase("couldn't send dislike: {}", msg))

    def _on_next_clicked(self) -> None:
        tr = self.queue.advance()
        if tr:
            self._play_track(tr)

    # ---------- shuffle / repeat ----------

    def _on_shuffle_clicked(self) -> None:
        on = self.queue.toggle_shuffle()
        self.statusBar().showMessage(
            theming.phrase("shuffle on" if on else "shuffle off"))

    def _on_repeat_clicked(self) -> None:
        mode = self.queue.cycle_repeat()
        msg = {
            RepeatMode.OFF: "repeat off",
            RepeatMode.ALL: "repeat all",
            RepeatMode.ONE: "repeat one",
        }[mode]
        self.statusBar().showMessage(theming.phrase(msg))

    def _refresh_mode_buttons(self) -> None:
        """Paint the queue's shuffle/repeat state onto the transport
        buttons (and the companion windows, when they exist)."""
        shuffle_on = self.queue.shuffle_enabled
        mode = self.queue.repeat_mode
        self.shuffle_btn.setActiveState(shuffle_on)
        self.repeat_btn.setActiveState(mode is not RepeatMode.OFF)
        # Repeat-one carries a superscript marker so the latched accent
        # color alone doesn't have to say WHICH repeat is on.
        if mode is RepeatMode.ONE:
            self.repeat_btn.setLabel("repeat¹")
            self.repeat_btn.setGlyph(glyphs.glyph("repeat_one"))
        else:
            self.repeat_btn.setLabel("repeat")
            self.repeat_btn.setGlyph(glyphs.glyph("repeat"))
        for w in self._companions():
            w.set_modes(shuffle_on, mode)

    def _on_queue_modes_changed(self) -> None:
        self._refresh_mode_buttons()
        # Modes change what "next" means and whether one exists.
        self._refresh_nav_buttons()
        self._refresh_up_next()
        self._schedule_session_save()

    def _on_prev_clicked(self) -> None:
        # If we're more than 3s into the song, restart it. Else go back.
        if self.player.duration > 0 and self._last_position > 3:
            self.player.seek(0)
            # Reset eagerly instead of waiting for mpv's next position tick.
            # Without this, a quick second press re-read the stale pre-seek
            # position and restarted the track again instead of going back.
            self._last_position = 0.0
            self.progress.setPosition(0)
            return
        tr = self.queue.back()
        if tr:
            self._play_track(tr)
            return
        # Nothing before us *in the queue* — but "play now" replaces the queue
        # wholesale, so picking tracks one at a time leaves current at row 0
        # forever and queue.back() never has anywhere to go. Fall back to the
        # cross-queue play history, which is what "previous track" means to
        # anyone who isn't thinking about tide's queue model.
        prev = self._pop_play_history()
        if prev is not None:
            self._play_from_history(prev)

    # ---------- cross-queue play history ----------

    def _push_play_history(self, track: api.Track) -> None:
        if track is None:
            return
        if self._play_history and self._play_history[-1].video_id == track.video_id:
            return
        self._play_history.append(track)
        del self._play_history[:-self.PLAY_HISTORY_MAX]

    def _pop_play_history(self) -> api.Track | None:
        return self._play_history.pop() if self._play_history else None

    def _play_from_history(self, track: api.Track) -> None:
        """Play a track pulled off the history stack without re-recording it
        (that would make prev/next ping-pong between two songs forever)."""
        # Keep the queue's idea of "current" in step, or the queue view stays
        # highlighting the track we just left and up-next reads wrong.
        row = next(
            (i for i, t in enumerate(self.queue.tracks) if t.video_id == track.video_id),
            -1,
        )
        if row < 0:
            self.queue.add_prev(track)
            row = max(0, self.queue.current_index - 1)
        self._navigating_back = True
        try:
            self.queue.set_current(row)
            self._play_track(track)
        finally:
            self._navigating_back = False

    def _refresh_nav_buttons(self) -> None:
        self.next_btn.setEnabled(self.queue.can_advance() or self.queue.radio_enabled)
        self.prev_btn.setEnabled(
            self.queue.can_go_back()
            or bool(self._play_history)
            or self.player.duration > 0
        )
        for w in self._companions():
            w.set_nav_enabled(self.prev_btn.isEnabled(),
                              self.next_btn.isEnabled())

    # ---------- queue / radio plumbing ----------

    def _wire_queue(self) -> None:
        self.queue.current_changed.connect(self._on_queue_current_changed)
        self.queue.current_removed.connect(self._on_queue_current_removed)
        self.queue.refill_requested.connect(self._on_radio_refill_requested)
        self.queue.radio_state_changed.connect(self._on_radio_state_changed)
        self.queue.rowsInserted.connect(self._on_queue_size_changed)
        self.queue.rowsRemoved.connect(self._on_queue_size_changed)
        self.queue.modelReset.connect(lambda: self._on_queue_size_changed(None, 0, 0))
        self.queue.modes_changed.connect(self._on_queue_modes_changed)
        # Persist session on any meaningful queue change.
        self.queue.current_changed.connect(lambda _t: self._schedule_session_save())
        self.queue.rowsInserted.connect(lambda *_a: self._schedule_session_save())
        self.queue.rowsRemoved.connect(lambda *_a: self._schedule_session_save())
        self.queue.modelReset.connect(self._schedule_session_save)
        self.queue.radio_state_changed.connect(lambda _e: self._schedule_session_save())

    def _on_queue_size_changed(self, *_args) -> None:
        self.queue_heading.set_label("queue", detail=str(self.queue.rowCount()))
        self._refresh_nav_buttons()
        self._refresh_up_next()

    def _on_queue_current_removed(self, track) -> None:
        """The playing row was removed from the queue. The model already
        moved the current pointer; here we reconcile the *audio*. If a track
        took the removed slot, skip to it (only when the removed row was the
        one actually playing — otherwise a stopped/paused queue shouldn't
        spontaneously start). If nothing shifted in, stop."""
        was_playing = self.player.state in (PlayState.PLAYING, PlayState.LOADING, PlayState.PAUSED)
        if track is not None:
            if was_playing:
                self._play_track(track)
        else:
            # Nothing to advance to — halt playback and drop the now-stale
            # now-playing track ref.
            try:
                self.player.stop()
            except Exception:
                pass
            self._current = None

    def _on_queue_current_changed(self, _track) -> None:
        self._refresh_nav_buttons()
        self._refresh_up_next()
        # Neighborhood prefetch — keep the next two and the previous one
        # warm on every queue transition so back/next/queue-jump feel
        # instant. The position-tick prefetch only arms one track at a
        # time, near end-of-current; this catches the "user jumps to a
        # random queue slot mid-song" case the tick-based logic misses.
        self._arm_neighborhood_prefetch()

    def _play_track_then_seek(self, track, seek_secs: float) -> None:
        """Play ``track`` and snap to ``seek_secs`` the moment the
        stream is live (ctx.music.play_at: the instrumental finder's swap
        feels like a crossfade-in-place rather than a track restart)."""
        self._pending_seek = max(0.0, float(seek_secs or 0.0))
        self._play_track(track)
        # The seek itself fires in _on_state_changed when state goes to
        # PLAYING — see _maybe_apply_pending_seek.

    def _maybe_apply_pending_seek(self, state) -> None:
        """Companion to _play_track_then_seek — fires on first PLAYING
        after the seek was requested, then clears the pending value."""
        from ..player import PlayState
        if getattr(self, "_pending_seek", 0.0) <= 0.0:
            return
        if state != PlayState.PLAYING:
            return
        try:
            self.player.seek(float(self._pending_seek))
        except Exception:
            pass
        self._pending_seek = 0.0

    def _wire_hover_prefetch(self) -> None:
        """Hover-prefetch every track-bearing view in the app. Mouseover
        a row in any of these → its URL resolves in the background after
        a 300ms debounce, so the next click is a cache hit."""
        views: list = [self.results, self.queue_view]
        for child_view, attr in (
            (getattr(self, "library_view", None), "tracks_list"),
            (getattr(self, "history_view", None), "list"),
            (getattr(self, "album_view", None), "tracks"),
            (getattr(self, "artist_view", None), "songs"),
        ):
            if child_view is None:
                continue
            v = getattr(child_view, attr, None)
            if v is not None:
                views.append(v)
        for v in views:
            try:
                self._prefetch.attach_hover(v)
                self._prefetch.attach_press(v)
            except Exception:
                pass

    def _arm_neighborhood_prefetch(self) -> None:
        candidates: list = []
        if self.queue.shuffle_enabled:
            # Row neighbors mean nothing shuffled — warm the pre-committed
            # random pick (what advance() will actually play) instead.
            candidates.append(self.queue.peek_next())
        else:
            idx = self.queue.current_index
            tracks = self.queue.tracks
            for offset in (1, 2, -1):
                i = idx + offset
                if 0 <= i < len(tracks):
                    candidates.append(tracks[i])
        seen: set[str] = set()
        for tr in candidates:
            if not tr or not tr.video_id or tr.video_id in seen:
                continue
            seen.add(tr.video_id)
            try:
                self._prefetch.request(tr)
            except Exception:
                pass

    def _refresh_up_next(self) -> None:
        # peek_next() speaks for the active modes (shuffle pre-commit,
        # repeat-all wrap), so the label promises what advance() will do.
        # Repeat-one overrides: the next thing playing is this thing again.
        if self.queue.repeat_mode is RepeatMode.ONE and self.queue.current is not None:
            tr = self.queue.current
        else:
            tr = self.queue.peek_next() if self.queue.current_index >= 0 else None
        if (getattr(self, "_bar_cfg", None) or {}).get("next") == "off":
            self.up_next.setVisible(False)
            return
        if tr is not None:
            self.up_next.setText(theming.phrase(
                "next:  {} — {}", tr.artists or "", tr.title or ""))
            self.up_next.setVisible(True)
        elif self.queue.radio_enabled:
            self.up_next.setText(theming.phrase("next:  radio"))
            self.up_next.setVisible(True)
        else:
            self.up_next.setVisible(False)

    def _on_radio_state_changed(self, enabled: bool) -> None:
        self.radio_btn.setLabel("radio: on" if enabled else "radio: off")
        self._refresh_nav_buttons()
        self._refresh_up_next()

    def _on_radio_refill_requested(self, seed_video_id: str, exclude: list,
                                   depth: int = 0, gen: int = 0) -> None:
        # Sources without the "radio" capability can't refill — most
        # commonly Spotify in Dev Mode, whose recommendations + artist-
        # top-tracks endpoints were locked behind Extended Quota in Feb
        # 2026. Skip silently here so the queue doesn't enter a tight
        # 403-loop trying to refill from an unsupported source.
        if not self.api.supports("radio"):
            self.queue.disable_radio()
            return
        thread = QThread()
        mix = getattr(getattr(self, "_settings", None), "radio_mix",
                      "") or "balanced"
        worker = _RadioWorker(self.api, seed_video_id, list(exclude),
                              depth, gen, mix)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._on_radio_done)
        worker.failed.connect(self._on_radio_failed)
        worker.done.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._radio_thread = thread
        self._radio_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_radio_done(self, tracks: list, gen: int | None = None) -> None:
        added = self.queue.absorb_radio(tracks, gen)
        if added:
            self.statusBar().showMessage(theming.phrase(f"radio added {added} tracks"))

    def _on_radio_failed(self, msg: str, gen: int | None = None) -> None:
        if gen is not None and gen != self.queue.radio_generation:
            return      # an old pick's refill; the new one is on its way
        self.queue.absorb_radio([], gen)
        self.statusBar().showMessage(theming.phrase("radio refill failed: {}", msg))

    # ---------- album art ----------

    def _fetch_art(self, track: api.Track) -> None:
        """Stale-tolerant art fetch.

        We track `_art_for_video_id` and discard any delivery that doesn't
        match the currently-playing track when it lands.

        We deliberately do NOT clear the existing art at the top: keeping
        the prior cover visible until the new one lands gives AlbumArt's
        crossfade something to fade from. Only when the new track has no
        thumbnail at all do we wipe to the empty state.
        """
        from .art_cache import is_loadable, cache as art_cache

        # Same guard as the shared art cache: a remote-supplied thumbnail
        # URL is untrusted, so reject anything but http(s) and tide's own
        # cover names (file:// / data:) before it reaches QNAM, and treat a
        # bad URL as "no art".
        if not track.thumbnail or not is_loadable(track.thumbnail):
            self.art.setImage(None)
            self._art_for_video_id = None
            return
        self._art_for_video_id = track.video_id
        target_video_id = track.video_id

        # Through the shared cache, which the adaptive palette reads the
        # same cover from: one download and one decode per track instead
        # of two, and a replay comes off disk.
        def deliver(img) -> None:
            if img is None or self._art_for_video_id != target_video_id:
                return
            self.art.setImage(img)

        img = art_cache().request(track.thumbnail, deliver)
        if img is not None:
            deliver(img)

    # ---------- player state ----------

    def _wire_player(self) -> None:
        speed_changed = getattr(self.player, "speed_changed", None)
        if speed_changed is not None:
            speed_changed.connect(lambda _rate: self._sync_backdrop_speed())
        self.player.state_changed.connect(self._on_state)
        self.player.position_changed.connect(self._on_position)
        self.player.duration_changed.connect(self._on_duration)
        self.player.ended.connect(self._on_track_ended)
        self.player.error.connect(self._on_player_error)
        missing = getattr(self.player, "output_device_missing", None)
        if missing is not None:
            missing.connect(self._on_output_device_missing)

    def _on_state(self, s: PlayState) -> None:
        # First chance to apply a pending karaoke-swap seek — the player
        # ignores seek() in LOADING because there's no demuxer yet, so
        # we wait for PLAYING.
        self._maybe_apply_pending_seek(s)
        self._waveform.set_playing(s == PlayState.PLAYING)
        if s == PlayState.PLAYING:
            self.play_btn.setLabel("pause")
            # ▮▮ not ⏸ — the baseline war story lives in glyphs.py now.
            self.play_btn.setGlyph(glyphs.glyph("pause"))
            # Audio actually started — stop the loading indicator.
            self._loading.finish(theming.phrase("playing"))
            # First PLAYING for this track: fetch insights + (opt-in) report
            # the play. Anchored here, not at resolve, so a track that never
            # produced audio never claims a listen.
            cur = self._current
            if cur and cur.video_id != self._play_started_fired_for:
                self._play_started_fired_for = cur.video_id
                self._spawn_play_started_worker(cur)
                # The history ping waits for a real listen (see
                # _maybe_report_play); arm it for this track.
                self._report_pending_for = (
                    cur.video_id
                    if (getattr(getattr(self, "_settings", None),
                                "report_plays", False)
                        and not self._restoring_session)
                    else None)
                self._report_listened = 0.0
                self._report_last_pos = None
            # One summary line per play (not per pause/resume — t0 clears).
            # This is the ground truth for tuning instant-play behavior.
            if self._perf_t0 is not None:
                total_ms = (time.monotonic() - self._perf_t0) * 1000.0
                resolve = (
                    f"{self._perf_resolve_ms:.0f}"
                    if self._perf_resolve_ms is not None else "-"
                )
                audio_ms = total_ms - (self._perf_resolve_ms or 0.0)
                print(
                    f"tide: play {self._perf_vid} path={self._perf_path} "
                    f"resolve={resolve}ms audio={audio_ms:.0f}ms "
                    f"total={total_ms:.0f}ms",
                    file=sys.stderr,
                )
                self._perf_t0 = None
        elif s == PlayState.PAUSED:
            self.play_btn.setLabel("play")
            self.play_btn.setGlyph(glyphs.glyph("play"))
        elif s == PlayState.LOADING:
            self.play_btn.setLabel(glyphs.glyph("loading"))
            self.play_btn.setGlyph(glyphs.glyph("loading"))
        else:
            self.play_btn.setLabel("play")
            self.play_btn.setGlyph(glyphs.glyph("play"))

    def _on_position(self, secs: float) -> None:
        self._last_position = secs
        if self.explore_view.isVisible():
            self.explore_view.now_position(secs, float(self.player.duration or 0.0))
        self.progress.setPosition(secs)
        self._waveform.set_position(secs)
        self._update_time_label(secs, self.player.duration)
        # Throttle the heavier side-effects: lyrics line lookup + session
        # dirty marking don't need to run at mpv's ~60Hz position rate.
        last = getattr(self, "_last_heavy_position", -10.0)
        if abs(secs - last) >= 0.25:
            self._last_heavy_position = secs
            try:
                self.lyrics_view.update_position(secs)
            except Exception:
                pass
            if not self._restoring_session:
                self._session_dirty = True
                if not self._session_save_timer.isActive():
                    self._session_save_timer.start()
        # Prefetch the next track once the tail of the current one is within
        # the lead window. Idempotent (StreamPrefetch.request dedupes), but
        # the armed-for guard keeps us from hitting it every position tick.
        self._maybe_arm_prefetch(secs)
        self._maybe_report_play(secs)

    # A play counts for the source's history after this much listening, or
    # half the song if that's shorter (the ListenBrainz rule). Reporting on
    # the first second of audio put every skip into the account's history,
    # and the history is what the account's recommendations learn from.
    _REPORT_AFTER_S = 30.0

    def _maybe_report_play(self, secs: float) -> None:
        vid = getattr(self, "_report_pending_for", None)
        cur = self._current
        if not vid or cur is None or cur.video_id != vid:
            return
        last = self._report_last_pos
        self._report_last_pos = secs
        if last is not None and 0.0 < secs - last < 2.0:
            # Only time actually heard; a seek jumps and doesn't count.
            self._report_listened += secs - last
        duration = float(self.player.duration or 0.0)
        need = self._REPORT_AFTER_S
        if duration > 0.0:
            need = min(need, 0.5 * duration)
        if self._report_listened < need:
            return
        self._report_pending_for = None
        self._spawn_play_started_worker(cur, report=True, insights=False)

    def _next_prefetch_pass(self, position_secs: float, duration: float) -> str:
        """Which pass at warming the next song the current one is in, given
        how far into it we are (seconds, duration > 0): "" before any,
        "early" once it has played a few seconds, "tail" in its last
        stretch. Each pass asks once per next song.

        The warm-up on a queue change (_arm_neighborhood_prefetch) only
        sees the queue as it stood when this song started. A radio's songs
        land a moment later, and so does anything added, moved or shuffled
        since, so a skip a few seconds in waited 4-8 s on a cold resolve.
        The early pass covers those. The tail pass is the second try, for
        an early resolve that failed or went stale over a long pause."""
        if duration - position_secs <= self._prefetch_lead_secs:
            return "tail"
        if position_secs >= self._prefetch_settle_secs:
            return "early"
        return ""

    def _maybe_arm_prefetch(self, position_secs: float) -> None:
        duration = float(self.player.duration or 0.0)
        if duration <= 0.0:
            return
        phase = self._next_prefetch_pass(position_secs, duration)
        if not phase:
            return
        # Positions arrive at mpv's ~60 Hz and what's next can change at
        # any point in the song; asking the queue once a second is plenty
        # (under shuffle the answer scans every row).
        sec = int(position_secs)
        if sec == self._prefetch_checked_sec:
            return
        self._prefetch_checked_sec = sec
        nxt = self.queue.peek_next()
        if nxt is None or not nxt.video_id:
            return
        armed = self._prefetch_armed_for
        if armed == (nxt.video_id, phase):
            return
        self._prefetch_armed_for = (nxt.video_id, phase)
        self._prefetch.request(nxt)
        if armed is None or armed[0] != nxt.video_id:
            # and its lyrics, so they're up the moment it starts
            from . import lyrics as lyrics_ui
            lyrics_ui.prefetch(self.api, nxt)

    def _on_duration(self, secs: float) -> None:
        self.progress.setDuration(secs)
        self._waveform.set_duration(secs)
        self._update_time_label(0.0, secs)

    def _update_time_label(self, pos: float, dur: float) -> None:
        self._time_pd = (pos, dur)
        mode = (getattr(self, "_bar_cfg", None) or {}).get("time", "both")
        from .bar_config import format_time
        self.time_label.setText(format_time(mode, pos, dur, _mmss))

    def _on_track_ended(self) -> None:
        from .sleep_timer import SleepMode
        if self._sleep_mode == SleepMode.AFTER_SONG:
            self.player.pause()
            self._sleep_cancel(silent=True)
            self.statusBar().showMessage(theming.phrase("sleep: paused after current song"))
            return
        # Repeat-one traps natural track-ends only — a manual [next] goes
        # through _on_next_clicked and always moves on.
        if self.queue.repeat_mode is RepeatMode.ONE:
            cur = self.queue.current
            if cur is not None:
                self._play_track(cur)
                return
        tr = self.queue.advance()
        if tr:
            self._play_track(tr)
        else:
            self.now_label.setStatus("queue empty")
            self.statusBar().showMessage(theming.phrase("queue empty"))
            if self._sleep_mode == SleepMode.AFTER_QUEUE:
                self._sleep_cancel(silent=True)
                self.statusBar().showMessage(theming.phrase("sleep: paused (queue ended)"))

    def _on_player_error(self, msg: str) -> None:
        self._loading.cancel()
        # The failing URL may have come from the prefetch cache (stale CDN
        # signature, expired session). Drop it from BOTH cache layers —
        # resolve_stream_url consults the disk cache first, so clearing only
        # the prefetch layer still replays the same dead URL until its TTL.
        cur = self._current
        if cur is not None and getattr(cur, "video_id", ""):
            self._prefetch.invalidate(cur.video_id)
            cache.remove_stream_url(cur.source or "ytmusic", cur.video_id)
        print(f"tide: player-error {cur.video_id if cur else '?'} msg={msg}",
              file=sys.stderr)
        self.statusBar().showMessage(theming.phrase("player error: {}", msg))

    # ---------- theme + shortcuts ----------

    def set_csd_titlebar(self, on: bool) -> None:
        """Swap between the tide-drawn titlebar and the system decoration.

        Called by app.py before the first show (clean path), and by the
        settings-apply hook for live flips — those need the same native
        re-map as the translucency flag, deferred out of any emission.
        """
        on = bool(on)
        current = getattr(self, "_titlebar", None) is not None
        frameless = bool(self.windowFlags() & Qt.FramelessWindowHint)
        if on == current and on == frameless:
            return
        # Sample BEFORE the flag flip: setWindowFlag hides a mapped window
        # synchronously, so reading isVisible() afterwards always says False
        # and the re-show below would never fire.
        was_visible = self.isVisible()
        from .titlebar import EdgeResizer, TitleBar
        if on:
            self.setWindowFlag(Qt.FramelessWindowHint, True)
            if getattr(self, "_titlebar", None) is None:
                # Inside the CentralBg shell (index 0) — NOT setMenuWidget —
                # so the adaptive gradient paints under the chrome too.
                self._titlebar = TitleBar(self)
                self._shell_layout.insertWidget(0, self._titlebar)
            if getattr(self, "_edge_resizer", None) is None:
                self._edge_resizer = EdgeResizer(self)
        else:
            self.setWindowFlag(Qt.FramelessWindowHint, False)
            bar = getattr(self, "_titlebar", None)
            if bar is not None:
                self._shell_layout.removeWidget(bar)
                bar.deleteLater()
                self._titlebar = None
            resizer = getattr(self, "_edge_resizer", None)
            if resizer is not None:
                resizer.detach()
                self._edge_resizer = None
        if was_visible:
            # setWindowFlag on a shown window hides it; re-show deferred
            # (same emission rule as the translucency remap below).
            def _remap() -> None:
                geo = self.saveGeometry()
                self.restoreGeometry(geo)
                self.show()
            QTimer.singleShot(0, _remap)

    def _apply_window_translucency(self, theme) -> None:
        """Honor a theme's `[layout] window_translucent` flag (seaglass),
        and give the tide-drawn titlebar real rounded window corners.

        With CSD on and a corner radius set, the backdrop clips a rounded
        path — but on an opaque window the clipped-out corner shows the flat
        QSS bg as a dark bite. An ARGB window makes those pixels genuinely
        transparent, same recipe the mini player uses unconditionally.
        CentralBg.paintEvent checks this attribute and paints square when
        it's unset — that's the degradation path for configs that never
        turn translucency on (system decorations, or sharp corners). With
        CSD + rounded corners the attribute is set unconditionally; there
        is no compositing detection, so what an ARGB window looks like on
        compositor-less X11 is up to the platform (in practice the corners
        render black, same as v1.5).

        The attribute only takes effect on map, so a live flip needs one
        hide/show — visually covered by the restyle that lands the same
        instant. No-ops when the flag already matches."""
        try:
            want = bool(theme.t("layout", "window_translucent", False))
        except Exception:
            want = False
        self._sync_halo()
        # halo paints its glow into a see-through margin around the app
        want = want or self._halo_wanted()
        if not want:
            try:
                from .central_bg import corner_radius as _corner_radius
                csd = bool(self.windowFlags() & Qt.FramelessWindowHint)
                radius = _corner_radius(
                    getattr(self._settings, "corner_style", "sharp"))
                want = csd and radius > 0
            except Exception:
                pass
        if want == self.testAttribute(Qt.WA_TranslucentBackground):
            return
        self.setAttribute(Qt.WA_TranslucentBackground, want)
        if self.isVisible():
            # A live flip needs the NATIVE window rebuilt — the original
            # Wayland surface was created without an alpha channel, and a
            # plain hide/show reuses it: the compositor renders "alpha" as
            # black and the backing store never clears (the text-ghosting
            # bug). Deferred out of theme_changed's emission (a top-level
            # remap inside an emission is the PySide6 + py3.14 crash
            # pattern).
            QTimer.singleShot(0, self._rebuild_native_window)

    def _rebuild_native_window(self) -> None:
        """Throw the native window away and show a new one, so it is made
        with (or without) the alpha channel WA_TranslucentBackground now
        asks for. This used to be setWindowFlags(self.windowFlags()), but
        Qt returns early when the flags are the ones it already has, so
        nothing was rebuilt: a look switched live to halo or rounded
        corners kept its opaque surface, which is the black margin with
        old frames and a piled-up glow in it."""
        if not self.isVisible():
            return
        # The plain rect, set by hand: saveGeometry / restoreGeometry
        # came back at the minimum size across a rebuild.
        maximized, full = self.isMaximized(), self.isFullScreen()
        rect = self.normalGeometry() if (maximized or full) else self.geometry()
        self.hide()
        handle = self.windowHandle()
        if handle is not None:
            handle.destroy()
        self.setGeometry(rect)
        if full:
            self.showFullScreen()
        elif maximized:
            self.showMaximized()
        else:
            self.show()

    def _halo_wanted(self) -> bool:
        """The halo backdrop needs tide's own titlebar: under a system
        decoration the margin would sit inside the frame."""
        s = getattr(self, "_settings", None)
        return (s is not None and bool(s.adaptive_background)
                and (s.adaptive_background_style or "") == "halo"
                and bool(self.windowFlags() & Qt.FramelessWindowHint))

    def _backdrop_style(self) -> str:
        """The backdrop the main window draws. Normally the one picked in
        settings. halo is the exception: its light is outside the window,
        in the margin around it, and a maximized or fullscreen window has
        no outside (nor has one under the system's own titlebar). The
        window would be flat and unlit, so it wears rim light until there
        is room for the halo again."""
        s = getattr(self, "_settings", None)
        style = (getattr(s, "adaptive_background_style", "") or "field")
        if style == "halo" and (self.isMaximized() or self.isFullScreen()
                                or not self._halo_wanted()):
            return "rimlight"
        return style

    def _sync_backdrop_style(self) -> None:
        if hasattr(self, "central_bg") and getattr(self, "_settings", None) is not None:
            self.central_bg.set_style(self._backdrop_style())

    def changeEvent(self, ev) -> None:  # noqa: N802
        super().changeEvent(ev)
        if ev.type() == QEvent.WindowStateChange:
            # maximized / fullscreen and back: halo <-> rim light
            self._sync_backdrop_style()

    def _sync_halo(self) -> None:
        if not hasattr(self, "central_bg"):
            return
        glow = getattr(self, "_halo", None)
        want = self._halo_wanted()
        if glow is None:
            if not want:
                return
            from .halo import HaloGlow
            glow = self._halo = HaloGlow(
                self, self.central_bg,
                card=lambda: self.central_bg.geometry(),
                apply_margin=lambda m: self.setContentsMargins(m, m, m, m))
        glow.set_active(want)

    def _on_theme_changed(self, theme) -> None:
        prior = self._theme
        self._theme = theme
        self._apply_window_translucency(theme)
        self._fit_nav_rail(theme)
        self._fit_strip_inset(theme)
        self.apply_app_icon_setting()
        self.heading.set_label("results")
        self.queue_heading.set_label("queue", detail=str(self.queue.rowCount()))
        self._refresh_shortcut_tooltips()
        # If the theme's aesthetic flipped (brutalist ↔ modern), stale slot
        # overrides from the previous aesthetic should reset to the new
        # theme's [slots] prefs so e.g. a "blocks" progress bar from
        # brutalist-mono doesn't leak into ambient. Only run on actual slug
        # changes (theming.override_tokens re-emits theme_changed too).
        try:
            new_slug = getattr(theme, "slug", None)
            old_slug = getattr(prior, "slug", None)
            if new_slug and new_slug != old_slug:
                self._maybe_apply_theme_slot_prefs(theme, prior)
        except Exception:
            pass

    def _maybe_apply_theme_slot_prefs(self, new_theme, prior_theme) -> None:
        """A theme pick just landed (settings preview, chooser). NEVER
        wipes layout_overrides — the old wipe made theme browsing lossy.

        - programmatic flip in progress → nothing; the stash owns it.
        - settings page open → nothing: flipping from here turned
          arrow-key browsing into persisted flips. The save path
          reconciles instead.
        - same-personality pick → already applied; slot picks stay.
        - cross-personality pick → file the theme into the target's
          stash, then switch_preset — DEFERRED out of this
          theme_changed emission: a nested apply would resume THIS
          emission after, delivering the stale pre-flip theme to every
          subscriber connected after MainWindow.
        """
        if getattr(self, "_switching_preset", False):
            return
        if getattr(self, "_settings_dialog_open", False):
            return
        settings = getattr(self, "_settings", None)
        if settings is None or not settings.preset:
            return
        from .. import presets
        new_slug = str(getattr(new_theme, "slug", "") or "")
        target = str(getattr(new_theme, "aesthetic", "") or "")
        if (not new_slug or target not in presets.BUILTINS
                or target == settings.preset):
            return

        def _deferred_flip() -> None:
            if getattr(self, "_switching_preset", False):
                return
            if getattr(self, "_settings_dialog_open", False):
                return
            live = getattr(self, "_settings", None)
            if live is None or not live.preset or live.preset == target:
                return
            # Superseded pick: another theme landed before this turn ran.
            # Its own emission schedules its own flip (or none) — flipping
            # onto OUR captured slug now would fight it.
            current = theming.manager().current()
            if current is None or str(getattr(current, "slug", "")) != new_slug:
                return
            self._seed_cross_pick(live, target, new_slug, new_theme)
            self.switch_preset(target)

        QTimer.singleShot(0, _deferred_flip)

    @staticmethod
    def _seed_cross_pick(settings, target: str, new_slug: str, new_theme) -> None:
        """File a picked theme into ``target``'s stash so the flip
        lands ON it. First visit also seeds the theme's [slots] prefs
        as overrides (restore() backfills the rest); an existing stash
        keeps every remembered tweak — only its theme updates."""
        stashed = settings.preset_state.get(target)
        if stashed is None:
            stashed = settings.preset_state[target] = {
                "theme": new_slug,
                "layout_overrides": dict(
                    getattr(new_theme, "slots", None) or {}),
            }
        else:
            stashed["theme"] = new_slug
        # A theme that brings a look ([look], presets.apply_look) lands
        # wearing it: into the stash for what the flip restores, straight
        # onto the settings for the fields a flip leaves alone.
        import copy as _copy
        from .. import presets
        for name, value in (getattr(new_theme, "look", None) or {}).items():
            if name in presets.STASH_FIELDS:
                stashed[name] = _copy.deepcopy(value)
            else:
                setattr(settings, name, _copy.deepcopy(value))

    # ---------- personality flip (v2.0) ----------

    def switch_preset(self, preset_id: str) -> None:
        """Mid-session personality flip: presets.apply_preset stashes
        the outgoing side, restores the incoming, and pushes the
        managers (ONE apply_bundle → one queued restyle); then one
        apply_layout pass lands the effective layout. Reentry-guarded:
        apply_bundle's theme_changed emission re-enters
        _on_theme_changed, and without the flag the slot-prefs handler
        would clobber the overrides the stash just restored."""
        if getattr(self, "_switching_preset", False):
            return
        settings = getattr(self, "_settings", None)
        if settings is None:
            return
        from .. import presets
        if (preset_id != settings.preset
                and preset_id not in settings.preset_state):
            # First visit via a direct flip: seed the incoming builtin
            # theme's [slots] as overrides — slot prefs aren't observed
            # during a programmatic flip (guard above), so without this
            # modern's first visit would wear brutalist slot variants
            # and stash them forever. Same seeding as the wizard handoff
            # and the cross-personality pick.
            try:
                theme_slug = presets.builtin(preset_id).theme
                for t in theming.manager().list_themes():
                    if t.slug == theme_slug and getattr(t, "slots", None):
                        settings.preset_state[preset_id] = {
                            "layout_overrides": dict(t.slots),
                        }
                        break
            except KeyError:
                pass   # non-builtin id — restore() handles/raises below
        self._switching_preset = True
        try:
            presets.apply_preset(settings, preset_id, window=self)
            # apply_preset already pushed the layout manager; one pass
            # here rebuilds the slots/visibility/size on this window.
            self.apply_layout(layout_module.manager().current())
        finally:
            self._switching_preset = False

    def apply_preset_visuals(self) -> None:
        """Push every preset-owned visual from self._settings onto the
        live widgets and drivers — mirrors the settings-dialog apply
        block. Called by presets.apply_preset when handed a window, and
        at startup from app.py, which runs BEFORE ui_sounds exists —
        hence the getattr guards throughout."""
        s = getattr(self, "_settings", None)
        if s is None:
            return
        # Adaptive accent + backdrop drivers (constructed by app.py;
        # absent on bare test windows).
        adaptive = getattr(self, "_adaptive", None)
        if adaptive is not None:
            adaptive.set_enabled(s.adaptive_accent)
            adaptive.set_background_enabled(s.adaptive_background)
        from .central_bg import corner_radius as _corner_radius
        if hasattr(self, "central_bg"):
            self.central_bg.set_enabled(s.adaptive_background)
            self.central_bg.set_style(self._backdrop_style())
            self.central_bg.set_motion(s.motion or "lite")
            self.central_bg.set_radius(_corner_radius(s.corner_style))
        ambient = getattr(self, "_ambient", None)
        if ambient is not None:
            ambient.set_pulse_enabled(s.adaptive_pulse and s.adaptive_background)
        # Corner style may change whether the window needs an alpha
        # channel. Presets never touch the CSD flag, so the CSD-before-
        # translucency ordering holds without a set_csd_titlebar call.
        self._apply_window_translucency(self._theme)
        # Companion windows re-read settings live if they're up.
        self._apply_mini_backdrop()
        if self._fs is not None and self._fs_mode:
            try:
                self._fs.apply_settings()
            except Exception:
                pass
        self.apply_nav_icons(s.nav_icon_set or "off")
        from . import art_fx, lyrics, text_fx
        text_fx.set_style(getattr(s, "text_transition", "") or "scramble")
        art_fx.set_style(getattr(s, "art_transition", "") or "flip")
        lyrics.set_size(getattr(s, "lyrics_size", "") or "large")
        lyrics.set_layout_pref(getattr(s, "lyrics_layout", "") or "theme")
        lyrics.set_romanized(bool(getattr(s, "lyrics_romanized", False)), save=False)
        self.apply_lyrics_timing_setting()
        self.apply_app_icon_setting()
        # Thumbnails are preset-owned (brutalist keeps them ON).
        from .track_row import set_thumbnail_override
        set_thumbnail_override(s.show_thumbnails or "theme")
        # UI-sounds master toggle + pack. Not built yet at the startup
        # call site (app.py re-runs _apply_sound_pack once it binds one).
        ui_sounds = getattr(self, "ui_sounds", None)
        if ui_sounds is not None:
            ui_sounds.set_enabled(bool(s.ui_sounds_enabled))
        self._apply_sound_pack()
        # Per-glyph overrides are a STASH_FIELD: re-push the incoming
        # set and repaint every transport label so a brutalist ▶ swap
        # can't leak into modern.
        glyphs.set_overrides(dict(s.glyph_overrides or {}))
        self.refresh_glyphs()
        # 2.3: the bar's shape (presets.push_chrome_state already swapped
        # the type / icon / glyph registries; the rail re-push above ran
        # in the restored icon set).
        self.apply_bar_layout_setting()
        from . import typefaces
        for w in (getattr(self, "time_label", None), getattr(self, "speed_btn", None)):
            if w is not None:
                typefaces.retint(w)

    def _apply_sound_pack(self) -> None:
        """Point the UI-sound player at the active personality's pack.

        Deliberately NOT a Settings/STASH field: no GUI knob, and
        deriving it from the preset id keeps a flip atomic.
        Unknown/pre-adoption ids wear the default pack. No-op until
        app.py binds ui_sounds; set_pack skips when nothing changed."""
        ui_sounds = getattr(self, "ui_sounds", None)
        if ui_sounds is None:
            return
        from .. import presets
        s = getattr(self, "_settings", None)
        try:
            pack = presets.builtin(getattr(s, "preset", "") or "").sound_pack
        except KeyError:
            pack = "default"
        if ui_sounds.pack != pack:
            ui_sounds.set_pack(pack)

    def _refresh_play_button(self) -> None:
        """Play, pause or loading, as the player is right now: _on_state's
        mapping without its side effects (loading-indicator finish,
        play-started reporting, perf summary), which must not re-fire on a
        cosmetic repaint."""
        play_btn = getattr(self, "play_btn", None)
        if play_btn is None:
            return
        state = self.player.state
        if state == PlayState.PLAYING:
            play_btn.setLabel("pause")
            play_btn.setGlyph(glyphs.glyph("pause"))
        elif state == PlayState.LOADING:
            play_btn.setLabel(glyphs.glyph("loading"))
            play_btn.setGlyph(glyphs.glyph("loading"))
        else:
            play_btn.setLabel("play")
            play_btn.setGlyph(glyphs.glyph("play"))

    def refresh_glyphs(self) -> None:
        """Re-push current state to every transport label so a changed
        glyph shows immediately. Cheap and idempotent by contract — the
        glyph editor calls this on EVERY keystroke and on cancel-revert:
        existing refresh paths only, no restyle, no saves."""
        # Static glyphs the controls bundle / strip set at construction.
        for attr, key in (("shuffle_btn", "shuffle"),
                          ("prev_btn", "prev"),
                          ("next_btn", "next")):
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setGlyph(glyphs.glyph(key))
        fs_btn = getattr(self, "fullscreen_btn", None)
        if fs_btn is not None:
            fs_btn.setGlyph(glyphs.glyph("fullscreen"))
        self._refresh_play_button()
        # Shuffle/repeat/like ride their existing refresh paths (which
        # also mirror mode state to the companions).
        self._refresh_mode_buttons()
        self._refresh_like_button()
        self._refresh_sleep_label()
        # Companions redraw their play/like glyphs through the same
        # sync_now push that opening them performs.
        for w in self._companions():
            try:
                w.sync_now(self._current, self.player.duration,
                           self._last_position, self.player.state,
                           self._liked_current)
            except Exception:
                pass

    def rebase_settings_snapshot(self, settings) -> None:
        """The open settings page just COMMITTED a personality flip
        (route b3): re-base the snapshot the save-time reconcile reads
        (the page re-bases its own half). Without
        it: flip brutalist→modern, tick "show all themes", pick a
        brutalist theme, accept — the reconcile files the BRUTALIST
        slug as modern's remembered theme. A flip is a commit, so
        post-flip values are the new baseline. No-op when no dialog is
        open."""
        if getattr(self, "_settings_before_dialog", None) is None:
            return
        import copy as _copy
        self._settings_before_dialog = _copy.copy(settings)

    def _reconcile_preset_after_dialog(self, before, new) -> None:
        """Preset bookkeeping for a settings page save
        (cross-personality previews are suppressed while it's open).
        Same-personality accept: refresh the active stash so the next
        flip round-trips the dialog's tweaks. Theme from the OTHER
        personality: the same flip a live cross-pick performs — widget
        edits stay with the outgoing personality, the flip lands ON the
        picked theme with the target's remembered state. Never adopt
        the accepted bundle as the target's state wholesale — that
        clobbers the target's tweaks. ``before`` must describe the
        personality the dialog CLOSED on (see rebase_settings_snapshot).
        """
        from .. import presets
        if new is None or not getattr(new, "preset", ""):
            return
        target = ""
        picked = None
        try:
            for t in theming.manager().list_themes():
                if t.slug == new.theme:
                    picked = t
                    target = str(getattr(t, "aesthetic", "") or "")
                    break
        except Exception:
            target = ""
        if target in presets.BUILTINS and target != new.preset:
            self._seed_cross_pick(new, target, new.theme, picked)
            # The pick rides to the target; the outgoing personality
            # keeps the theme it wore when the dialog opened (_on_save
            # already wrote the pick onto new.theme).
            if before is not None:
                new.theme = before.theme
            self.switch_preset(target)
            return
        look = getattr(picked, "look", None) if picked is not None else None
        if look and before is not None and new.theme != before.theme:
            # the pick is a theme that brings its whole look: put it on
            # (this stashes and saves too)
            presets.apply_look(new, look, window=self)
            return
        presets.stash(new)
        try:
            from .. import settings as settings_module
            settings_module.save_fields(new, "preset_state")
        except Exception:
            pass

    def _list_marker(self) -> str:
        return str(self._theme.t("layout", "list_marker", "> ")) if self._theme else "> "

    def _wire_shortcuts(self) -> None:
        """Build one QShortcut per ShortcutAction, kept on
        self._shortcuts so rebind_shortcuts can re-key them live. Runs
        at construction, BEFORE app.py attaches window._settings — a
        saved custom keymap needs the rebind_shortcuts() call app boot
        makes after the attach."""
        old = getattr(self, "_shortcuts", None)
        if old:
            # Defensive idempotence: a rewire must not leave the previous
            # generation alive as ambiguous duplicates.
            for sc in old.values():
                sc.setKey(QKeySequence())
                sc.setParent(None)
                sc.deleteLater()
        self._shortcuts: dict[str, QShortcut] = {}
        km = effective_keymap(getattr(self, "_settings", None))
        for action in ACTIONS:
            sc = QShortcut(QKeySequence(km.get(action.id, action.default)),
                           self, lambda a=action: a.run(self))
            self._shortcuts[action.id] = sc
        self._sync_lyrics_keys()
        self._refresh_shortcut_tooltips()

    def _sync_lyrics_keys(self, *_args) -> None:
        """The lyrics keys work on the lyrics tab and nowhere else."""
        stack = getattr(self, "stack", None)
        on = stack is not None and stack.currentIndex() == 3
        for action_id in LYRICS_ACTION_IDS:
            sc = getattr(self, "_shortcuts", {}).get(action_id)
            if sc is not None:
                sc.setEnabled(on)

    def rebind_shortcuts(self) -> None:
        """Apply settings.keymap to the live QShortcuts — no restart.
        Also refreshes the binding tooltips and re-keys the companion
        windows: their QShortcuts have per-window context, so re-keying
        ours alone would leave the old defaults live there."""
        shortcuts = getattr(self, "_shortcuts", None)
        if not shortcuts:
            return
        km = effective_keymap(getattr(self, "_settings", None))
        for action in ACTIONS:
            sc = shortcuts.get(action.id)
            if sc is not None:
                sc.setKey(QKeySequence(km.get(action.id, action.default)))
        self._refresh_shortcut_tooltips()
        for w in self._companions():
            if hasattr(w, "rebind_shortcuts"):
                w.rebind_shortcuts()

    def binding_display(self, action_id: str) -> str:
        """Human text for the action's CURRENT binding ("" when unbound)
        — lowercased to match the chrome voice ("ctrl+s", "f11").
        Tooltips and the audio-fx popover hint derive from this instead
        of hardcoding key names that a rebind would orphan."""
        km = effective_keymap(getattr(self, "_settings", None))
        seq = QKeySequence(km.get(action_id, ""))
        if seq.isEmpty():
            return ""
        return seq.toString(QKeySequence.NativeText).lower()

    def _shortcut_tip(self, base: str, action_id: str) -> str:
        """``base (key)`` — or just ``base`` when the action is unbound,
        so the chrome never advertises a key that does nothing."""
        key = self.binding_display(action_id)
        return theming.phrase(f"{base} ({key})" if key else base)

    def _refresh_shortcut_tooltips(self) -> None:
        """Re-derive every tooltip that advertises a key binding.
        hasattr-guarded — runs from __init__ and rebind_shortcuts; the
        strip rebuild copies tooltips onto replacement buttons."""
        pairs = (
            ("shuffle_btn", "shuffle", "shuffle"),
            ("repeat_btn", "repeat: off / all / one", "repeat"),
            ("sleep_btn", "sleep timer", "sleep_timer"),
            ("fullscreen_btn", "fullscreen", "fullscreen"),
        )
        for attr, base, action_id in pairs:
            btn = getattr(self, attr, None)
            if btn is not None:
                btn.setToolTip(self._shortcut_tip(base, action_id))

    def apply_nav_icons(self, set_name: str) -> None:
        """Update every nav button's icon based on the named set. Called at
        startup (from app.py) and on settings save. The "svg" set renders
        bundled brutalist SVG icons recolored to match the theme; other
        sets render unicode glyphs inline before the label."""
        from . import nav_icons
        for slot, btn in self._nav_buttons.items():
            if set_name == "svg":
                btn.setSvgIcon(nav_icons.svg_text_for(slot))
            else:
                btn.setSvgIcon(None)
                btn.setIconGlyph(nav_icons.icon_for(set_name, slot))
        from .account_button import GLYPHS as _account_glyphs
        if set_name == "svg":
            self.nav_account_btn.setSvgIcon(nav_icons.svg_text_for("account"))
        else:
            self.nav_account_btn.setSvgIcon(None)
            self.nav_account_btn.setIconGlyph(_account_glyphs.get(set_name))
        self._nav_icon_set = set_name
        self._apply_nav_rail()

    # ---------- collapsible rail ----------

    def _rail_can_collapse(self) -> bool:
        return bool(getattr(self, "_nav_icon_set", "off") not in ("", "off"))

    def _rail_collapsed(self) -> bool:
        s = getattr(self, "_settings", None)
        return bool(getattr(s, "nav_rail_collapsed", False)) and self._rail_can_collapse()

    def toggle_nav_rail(self) -> None:
        """Ctrl+B / the chevron: fold the rail to icons, or open it."""
        if not self._rail_can_collapse():
            self.statusBar().showMessage(theming.phrase(
                "the rail folds to icons. pick nav icons in settings → appearance first."))
            return
        s = getattr(self, "_settings", None)
        if s is None:
            return
        s.nav_rail_collapsed = not bool(s.nav_rail_collapsed)
        try:
            from .. import settings as settings_module
            settings_module.save_fields(s, "nav_rail_collapsed")
        except Exception:
            pass
        self._apply_nav_rail(animate=True)

    def _apply_nav_rail(self, *, animate: bool = False) -> None:
        collapsed = self._rail_collapsed()
        chevron = getattr(self, "nav_collapse_btn", None)
        if chevron is not None:
            chevron.setVisible(self._rail_can_collapse())
            # modern shows the icon; brutalist reads the word.
            chevron.setLabel("unfold" if collapsed else "fold")
            theming.say(chevron, "expand the rail" if collapsed
                        else "collapse the rail", setter="setToolTip")

        def _labels() -> None:
            for btn in self._nav_buttons.values():
                btn.setLabelHidden(collapsed)
            self.nav_account_btn.setLabelHidden(collapsed)

        if not animate:
            _labels()
            self._fit_nav_rail(self._theme)
            return
        # Folding: the labels go first, then the width eases down.
        # Unfolding: the width eases open, then the labels come back —
        # they would elide against a half-open rail otherwise.
        from . import motion as motion_module
        if collapsed:
            _labels()
        self._fit_nav_rail(self._theme, animate=True,
                           on_done=None if collapsed else _labels)

    def _sync_speaker_icon(self, value: int | None = None) -> None:
        """The speaker is crossed out at volume 0."""
        try:
            value = self.volume.volume() if value is None else int(value)
        except Exception:
            return
        key = "speaker_off" if value <= 0 else "speaker"
        for btn in (getattr(self, "speaker_btn", None),
                    getattr(getattr(self, "_fs", None), "speaker_btn", None)):
            if btn is not None and btn.iconKey() != key:
                btn.setIconKey(key)

    def show_output_menu(self, anchor: QWidget | None = None) -> None:
        """Where the music plays, as a menu under ``anchor`` (the speaker):
        the system default, then every output device, the one in use
        ticked. A pick is saved and applied at once; the song keeps
        going."""
        from . import settings_schema
        s = getattr(self, "_settings", None)
        if s is None:
            return
        try:
            devices = list(self.player.list_output_devices())
        except Exception:
            devices = []
        saved = str(s.output_device or "")
        # mpv lists every route to the same hardware, some fifty entries
        # on an ordinary desktop. The menu shows the sound server's own
        # devices; the rest sit under "more devices". A saved pick from
        # the rest stays in the main list, so it is always in sight.
        main, rest = settings_schema.everyday_output_devices(devices)
        picked = [d for d in rest if d[0] == saved]
        rest = [d for d in rest if d[0] != saved]
        rows = settings_schema.output_device_rows(
            main + picked, saved, str(s.output_device_label or ""))
        menu = QMenu(self)
        head = menu.addAction(theming.phrase("play on"))
        head.setEnabled(False)
        menu.addSeparator()

        def add(to, name: str, label: str) -> None:
            # "system default" and "(not connected)" are tide's words; a
            # device's own name is shown as written
            text = (theming.phrase(label) if not name
                    else theming.styled_case(label))
            act = to.addAction(text)
            act.setCheckable(True)
            act.setChecked(name == saved)
            act.triggered.connect(lambda _=False, n=name: self._pick_output_device(n))

        for name, label in rows:
            add(menu, name, label)
        if rest:
            menu.addSeparator()
            more = menu.addMenu(theming.phrase("more devices"))
            for name, label in settings_schema.output_device_rows(rest)[1:]:
                add(more, name, label)
        anchor = anchor or getattr(self, "speaker_btn", None) or self
        # above the speaker: the bar sits at the bottom of the window
        height = menu.sizeHint().height()
        menu.exec(anchor.mapToGlobal(anchor.rect().topLeft())
                  - QPoint(0, height + 4))

    def _pick_output_device(self, name: str) -> None:
        s = getattr(self, "_settings", None)
        if s is None or str(s.output_device or "") == name:
            return
        s.output_device = name
        try:
            from .. import settings as settings_module
            settings_module.save_fields(s, "output_device")
        except Exception:
            pass
        self.apply_output_device_setting()

    def _on_volume_changed(self, value: int) -> None:
        self.player.set_volume(value)
        self._sync_speaker_icon(value)
        if self._fs is not None:
            self._fs.set_volume(value)
        # Persist debounced (see _schedule_settings_save) — a wheel spin
        # or slider drag writes the TOML once, not per tick. Falls back
        # gracefully if settings injection didn't happen.
        current = getattr(self, "_settings", None)
        if current is None:
            return
        if current.volume == value:
            return
        current.volume = value
        self._schedule_settings_save("volume")

    def apply_initial_volume(self, value: int) -> None:
        """Called once at startup so the widget + mpv start in sync without
        triggering a re-save."""
        self.volume.setVolume(value, emit=False)
        self._sync_speaker_icon(value)
        self.player.set_volume(value)

    def _refresh_speed_support(self) -> None:
        """Grey the speed button when the active backend can't do
        variable speed (librespot no-ops set_speed). The backend flips
        inside player.load_ref, so this re-runs after every track load
        and source switch; a plain Player (tests) has no probe and
        counts as supporting."""
        probe = getattr(self.player, "active_supports_speed", None)
        supported = True if probe is None else bool(probe())
        self.speed_btn.set_backend_supported(supported)
        if getattr(self, "_fs", None) is not None:
            self._fs.set_speed_supported(supported)
        self._sync_backdrop_speed()

    def _sync_backdrop_speed(self) -> None:
        """Every backdrop runs at the song's speed: the main one, the
        mini's, fullscreen's. A source that can't change speed (Spotify)
        plays at 1x whatever the stored speed says, so its backdrop does
        too."""
        rate = float(getattr(self.player, "speed", 1.0) or 1.0)
        speed_btn = getattr(self, "speed_btn", None)
        if speed_btn is not None and not speed_btn.backend_supported():
            rate = 1.0
        for owner in (self, getattr(self, "_mini", None),
                      getattr(self, "_fs", None)):
            bg = getattr(owner, "central_bg", None) if owner is not None else None
            if bg is not None:
                bg.set_speed(rate)

    def _on_speed_changed(self, value: float) -> None:
        # Non-supporting backends no-op set_speed; the button greys via
        # _refresh_speed_support.
        self.player.set_speed(value)
        if self._fs is not None:
            self._fs.set_speed(value)
        # Persist debounced, same shared timer as volume — a held [ or ]
        # key repeats fast enough to matter. Skipped until settings attach.
        current = getattr(self, "_settings", None)
        if current is None:
            return
        if abs(current.playback_speed - value) < 1e-4:
            return
        current.playback_speed = float(value)
        self._schedule_settings_save("playback_speed")

    def _schedule_settings_save(self, *names: str) -> None:
        """Trailing-edge debounce for high-frequency fields (volume
        wheel, speed nudges). One shared timer + a pending name-set;
        the flush writes only those fields via save_fields, so a stale
        in-memory Settings can't revert another saver's work.
        closeEvent flushes so the last tick before quit isn't lost."""
        from PySide6.QtCore import QTimer as _QT
        timer = getattr(self, "_settings_save_timer", None)
        if timer is None:
            timer = _QT(self)
            timer.setInterval(300)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_settings_save)
            self._settings_save_timer = timer
        pending = getattr(self, "_pending_settings_fields", None)
        if pending is None:
            pending = set()
            self._pending_settings_fields = pending
        pending.update(names)
        timer.start()

    def _flush_settings_save(self) -> None:
        pending = getattr(self, "_pending_settings_fields", None)
        current = getattr(self, "_settings", None)
        if not pending or current is None:
            return
        names = tuple(sorted(pending))
        pending.clear()
        try:
            from .. import settings as settings_module
            settings_module.save_fields(current, *names)
        except Exception:
            pass

    def _on_audio_fx_state_changed(self, state) -> None:
        """Fan a state change from either FX widget out to: (a) the
        playback router, which pushes the rebuilt filter chain into mpv
        (debounced — see _schedule_audio_fx_push), (b) the OTHER FX
        widget so its controls reflect the same state, (c) the persisted
        Settings.audio_fx_state JSON (debounced to avoid a TOML write on
        every EQ-slider tick)."""
        self._apply_sound_speed(state)
        # 1. apply (debounced).
        self._schedule_audio_fx_push(state)
        # 2. mirror — the two widgets share the dataclass instance, but
        # their bound widgets still need to repaint to reflect mutations
        # the OTHER widget made. blockSignals inside sync_from_state /
        # sync prevents a re-emit loop.
        sender = self.sender()
        if sender is not self.audio_fx_view:
            self.audio_fx_view.sync_from_state()
        if sender is not self.audio_fx_btn:
            self.audio_fx_btn.set_state(state, emit=False)
        else:
            # The button forwards from its popover — refresh its own label
            # in case the master toggled.
            self.audio_fx_btn._refresh_label()
        # 3. persist (debounced).
        self._schedule_audio_fx_save(state)

    def _schedule_audio_fx_push(self, state) -> None:
        # Building the chain string is cheap; handing it to mpv is not.
        # With the convolution reverb loaded, one af set costs 34-62 ms
        # ON THE GUI THREAD and restarts the reverb tail — and a slider
        # drag emits a state change per pixel. Trailing-edge debounce
        # (same shape as the settings-save one below): mpv gets a single
        # push shortly after the knob stops moving.
        from PySide6.QtCore import QTimer as _QT
        timer = getattr(self, "_audio_fx_push_timer", None)
        if timer is None:
            timer = _QT(self)
            timer.setInterval(120)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_audio_fx_push)
            self._audio_fx_push_timer = timer
        self._pending_audio_fx_push = state
        timer.start()

    def _apply_sound_speed(self, state) -> None:
        """A picked sound may ask for a speed (slowed + reverb). Leaving
        it puts 1x back, but only if the speed is still the one it set."""
        from ..audio_fx import sound_speed
        last = getattr(self, "_fx_last_sound", state.sound)
        self._fx_last_sound = state.sound
        if state.sound == last:
            return
        new, old = sound_speed(state.sound), sound_speed(last)
        try:
            if new is not None:
                self.speed_btn.set_speed(new)
            elif old is not None and abs(self.speed_btn.speed() - old) < 1e-3:
                self.speed_btn.set_speed(1.0)
        except Exception:
            pass

    def _on_fx_compare(self, held: bool) -> None:
        """[hold to compare]: no rack while held, the rack back on release.
        Level matching makes this a fair listen."""
        self._fx_comparing = bool(held)
        if held:
            try:
                self.player.set_audio_filter_chain("")
            except Exception:
                return
            self._last_audio_fx_chain = ""
        else:
            self._pending_audio_fx_push = self.audio_fx_view.state()
            self._flush_audio_fx_push()

    def _flush_audio_fx_push(self) -> None:
        state = getattr(self, "_pending_audio_fx_push", None)
        if state is None or getattr(self, "_fx_comparing", False):
            return
        from ..audio_fx import build_filter_chain
        try:
            chain = build_filter_chain(state)
        except Exception:
            return
        # Plenty of ticks rebuild the exact chain mpv is already running
        # (toggling a bypassed section, re-picking the same preset). A
        # re-push would buy nothing and still cut the reverb tail.
        if chain == getattr(self, "_last_audio_fx_chain", None):
            return
        try:
            self.player.set_audio_filter_chain(chain)
        except Exception:
            return
        self._last_audio_fx_chain = chain

    def _schedule_audio_fx_save(self, state) -> None:
        # Lazy-init the QTimer so we don't pay the construction cost on
        # every state change. 250 ms debounce — feels instant to the user
        # and means dragging an EQ slider writes the TOML twice instead
        # of 60 times a second.
        from PySide6.QtCore import QTimer as _QT
        timer = getattr(self, "_audio_fx_save_timer", None)
        if timer is None:
            timer = _QT(self)
            timer.setInterval(250)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_audio_fx_state)
            self._audio_fx_save_timer = timer
        self._pending_audio_fx_state = state
        timer.start()

    def _flush_audio_fx_state(self) -> None:
        state = getattr(self, "_pending_audio_fx_state", None)
        current = getattr(self, "_settings", None)
        if state is None or current is None:
            return
        try:
            current.audio_fx_state = state.to_json()
        except Exception:
            return
        try:
            from .. import settings as settings_module
            settings_module.save_fields(current, "audio_fx_state")
        except Exception:
            pass

    # ---------- sleep timer ----------

    def open_sleep_timer(self) -> None:
        from .sleep_timer import SleepTimerDialog, SleepMode
        default_minutes = 30
        settings = getattr(self, "_settings", None)
        if settings is not None and getattr(settings, "sleep_preset_minutes", None):
            default_minutes = int(settings.sleep_preset_minutes)
        dlg = SleepTimerDialog(default_minutes=default_minutes,
                               active_mode=self._sleep_mode, parent=self)
        dlg.started.connect(self._sleep_start)
        dlg.cancelled.connect(self._sleep_cancel)
        self._ui_sound("modal_open")
        dlg.exec()
        self._ui_sound("modal_close")

    def _sleep_start(self, mode, minutes: int) -> None:
        from .sleep_timer import SleepMode
        import time as _t
        self._sleep_cancel(silent=True)
        self._sleep_mode = mode
        if mode == SleepMode.MINUTES:
            self._sleep_deadline = _t.time() + minutes * 60
            self._sleep_timer.start()
            self.sleep_btn.setLabel(f"{glyphs.glyph('sleep')} {minutes}m")
            self.statusBar().showMessage(
                theming.phrase("sleep: pausing in {} min", minutes))
            if hasattr(self, "_settings") and self._settings is not None:
                self._settings.sleep_preset_minutes = minutes
                try:
                    from .. import settings as settings_module
                    settings_module.save_fields(
                        self._settings, "sleep_preset_minutes")
                except Exception:
                    pass
        elif mode == SleepMode.AFTER_SONG:
            self.sleep_btn.setLabel(f"{glyphs.glyph('sleep')} song")
            self.statusBar().showMessage(theming.phrase("sleep: will pause after current song"))
        elif mode == SleepMode.AFTER_QUEUE:
            self.sleep_btn.setLabel(f"{glyphs.glyph('sleep')} queue")
            self.statusBar().showMessage(theming.phrase("sleep: will pause after current queue"))

    def _sleep_cancel(self, silent: bool = False) -> None:
        was_active = self._sleep_mode is not None
        self._sleep_mode = None
        self._sleep_deadline = None
        self._sleep_timer.stop()
        self.sleep_btn.setLabel(glyphs.glyph("sleep"))
        if was_active and not silent:
            self.statusBar().showMessage(theming.phrase("sleep timer cancelled"))

    def _refresh_sleep_label(self) -> None:
        """Repaint the sleep button's label from the current timer state
        — the glyph-refresh path (refresh_glyphs). Mirrors the labels
        _sleep_start/_on_sleep_tick/_sleep_cancel write, minus their
        status-bar messages: a cosmetic repaint must stay silent."""
        from .sleep_timer import SleepMode
        btn = getattr(self, "sleep_btn", None)
        if btn is None:
            return
        g = glyphs.glyph("sleep")
        mode = getattr(self, "_sleep_mode", None)
        deadline = getattr(self, "_sleep_deadline", None)
        if mode == SleepMode.AFTER_SONG:
            btn.setLabel(f"{g} song")
        elif mode == SleepMode.AFTER_QUEUE:
            btn.setLabel(f"{g} queue")
        elif mode == SleepMode.MINUTES and deadline is not None:
            import time as _t
            mins, secs = divmod(max(0, int(deadline - _t.time())), 60)
            # Ceil, same as the tick — never "zzz 0m" mid-minute.
            btn.setLabel(f"{g} {mins + (1 if secs else 0)}m")
        else:
            btn.setLabel(g)

    def _on_sleep_tick(self) -> None:
        if self._sleep_deadline is None:
            return
        import time as _t
        remaining = self._sleep_deadline - _t.time()
        if remaining <= 0:
            self.statusBar().showMessage(theming.phrase("sleep: paused"))
            self.player.pause()
            self._sleep_cancel(silent=True)
            return
        mins, secs = divmod(int(remaining), 60)
        # Ceil so the label never reads "zzz 0m" while a minute still runs.
        self.sleep_btn.setLabel(
            f"{glyphs.glyph('sleep')} {mins + (1 if secs else 0)}m")
        self.statusBar().showMessage(theming.phrase("sleep: {}:{}", mins, f"{secs:02d}"))

    # ---------- strip layout builders ----------

    # ---------- 2.3 bar customization ----------

    def _bar_widget(self, item: str):
        """The live widget behind a bar_config item id."""
        return getattr(self, {
            "shuffle": "shuffle_btn", "prev": "prev_btn", "play": "play_btn",
            "next": "next_btn", "repeat": "repeat_btn", "like": "like_btn",
            "fx": "audio_fx_btn", "speed": "speed_btn", "sleep": "sleep_btn",
            "fullscreen": "fullscreen_btn", "volume": "volume",
        }.get(item, ""), None)

    def _bar_rows(self) -> tuple[list, list]:
        """(left cluster, right cluster) widgets in the configured order.
        Hidden controls stay IN the rows (a layout skips hidden widgets)
        so a show/hide never needs a rebuild."""
        from . import bar_config
        order = list(getattr(self, "_bar_cfg", None) and self._bar_cfg["order"]
                     or bar_config.DEFAULT_ORDER)
        gap = order.index(bar_config.GAP)

        def widgets(items) -> list:
            out = []
            for item in items:
                w = self._bar_widget(item)
                if w is None:
                    continue
                if item == "volume" and getattr(self, "speaker_btn", None) is not None:
                    out.append(self.speaker_btn)    # the speaker leads its bar
                out.append(w)
            return out

        return widgets(order[:gap]), widgets(order[gap + 1:])

    def _strip_mode(self) -> str:
        return "compact" if getattr(self, "_layout_mode", "classic") == "compact" \
            else "classic"

    def _apply_bar_extras(self) -> None:
        """Push the bar config onto the live widgets: visibility, size
        steps, art size, time readout, info lines, "next:" placement,
        density. Idempotent; runs after every rebuild / slot swap."""
        from . import bar_config
        cfg = getattr(self, "_bar_cfg", None)
        if cfg is None or getattr(self, "strip", None) is None:
            return
        hidden = set(cfg["hidden"])
        for item in bar_config.ITEMS:
            w = self._bar_widget(item)
            if w is None:
                continue
            try:
                w.setVisible(item not in hidden)
                self._size_bar_widget(w, bar_config.SIZE_FACTORS[
                    cfg["sizes"].get(item, "m")])
                if item == "volume" and getattr(self, "speaker_btn", None) is not None:
                    self.speaker_btn.setVisible(item not in hidden)
                    self.speaker_btn.setSizeFactor(bar_config.SIZE_FACTORS[
                        cfg["sizes"].get(item, "m")])
            except RuntimeError:
                pass
        art_px = bar_config.ART_SIZES.get(cfg["art"], 96)
        try:
            self.art.setVisible(art_px > 0)
            if art_px > 0 and hasattr(self.art, "set_base_size"):
                self.art.set_base_size(art_px)
        except RuntimeError:
            pass
        self.time_label.setVisible(cfg["time"] != "off")
        wf = getattr(self, "_waveform", None)
        if wf is not None:
            if wf._progress is not self.progress:
                wf.attach(self.progress)
            wf.set_mode(cfg["waveform"])
            room = getattr(self, "_waveform_room", None)
            if room is not None:
                from . import scale as _scale
                from .waveform_seek import ROOM_PX
                want = _scale.px(ROOM_PX) if cfg["waveform"] != "off" else 0
                if room.sizeHint().height() != want:
                    room.changeSize(0, want, QSizePolicy.Minimum, QSizePolicy.Fixed)
                    for lay_ in (getattr(self, "_strip_right_col", None),
                                 self.strip.layout()):
                        if lay_ is not None:
                            lay_.invalidate()
            ambient = getattr(self, "_ambient", None)
            if ambient is not None and hasattr(ambient, "set_watching"):
                # hold the beat map even with the backdrop pulse off
                ambient.set_watching("waveform", cfg["waveform"] != "off")
        self._update_time_label(*getattr(self, "_time_pd", (0.0, 0.0)))
        try:
            self.now_label.set_line_fields(cfg["line1"], cfg["line2"])
        except (RuntimeError, AttributeError):
            pass
        lay = self.strip.layout()
        if self._strip_mode() == "classic" and lay is not None:
            mh, mv, gap = bar_config.DENSITIES[cfg["density"]]
            lay.setContentsMargins(mh, mv, mh, mv)
            col = getattr(self, "_strip_right_col", None)
            if col is not None:
                col.setSpacing(gap)
        self._place_up_next(getattr(self._theme, "aesthetic", "") == "modern")
        if hasattr(self, "queue"):
            self._refresh_up_next()

    def _waveform_map(self):
        """The current track's beat map (partial while it decodes)."""
        ambient = getattr(self, "_ambient", None)
        if ambient is None or not hasattr(ambient, "beat_clock"):
            return None
        clock = ambient.beat_clock()
        return clock.beat_map if clock is not None else None

    def _size_bar_widget(self, w, factor: float) -> None:
        if hasattr(w, "setSizeFactor"):
            w.setSizeFactor(factor)
            return
        # Volume faces: scale the width they were built at (remembered
        # on first sight, so M always returns to exactly that).
        base = getattr(w, "_bar_base", None)
        if base is None:
            base = (w.minimumWidth(), w.minimumWidth() == w.maximumWidth())
            w._bar_base = base
        width, fixed = base
        if width <= 0:
            width = max(0, w.sizeHint().width())
        if width <= 0:
            return
        target = max(24, int(round(width * factor)))
        if fixed:
            w.setFixedWidth(target)
        else:
            w.setMinimumWidth(target)

    def apply_bar_layout_setting(self) -> None:
        """Settings.bar_layout → the strip (one rebuild)."""
        from . import bar_config
        s = getattr(self, "_settings", None)
        self._bar_cfg = bar_config.normalize(
            getattr(s, "bar_layout", None) if s is not None else None)
        self._rebuild_strip(self._strip_mode())

    def set_bar_layout(self, cfg, *, persist: bool = True) -> None:
        """The customizer popover's live path: adopt, rebuild, save the
        one field (save_fields — never clobbers a concurrent saver).
        A default bar persists as ``{}``."""
        from . import bar_config
        cfg = bar_config.normalize(cfg)
        order_changed = cfg["order"] != self._bar_cfg["order"]
        self._bar_cfg = cfg
        if order_changed:
            self._rebuild_strip(self._strip_mode())
        else:
            self._apply_bar_extras()
        s = getattr(self, "_settings", None)
        if s is None:
            return
        s.bar_layout = {} if bar_config.is_default(cfg) else cfg
        if persist:
            try:
                from .. import settings as settings_module
                settings_module.save_fields(s, "bar_layout")
            except Exception:
                pass

    def open_bar_customizer(self, global_pos=None) -> None:
        """The bar's customizer popover, anchored over the bar where the
        long-press landed. Deferred: reached from a timer inside a mouse
        sequence (the PySide6 + py3.14 popup-in-handler crash class)."""
        QTimer.singleShot(0, lambda: self._open_bar_customizer_now(global_pos))

    def _open_bar_customizer_now(self, global_pos=None) -> None:
        from .bar_customizer import BarCustomizerPopover
        old = getattr(self, "_bar_popover", None)
        if old is not None:
            try:
                old.close()
                old.deleteLater()
            except RuntimeError:
                pass
        pop = BarCustomizerPopover(
            self._bar_cfg, self.now_label.VARIANT
            if hasattr(self.now_label, "VARIANT") else "stacked", self)
        pop.changed.connect(self.set_bar_layout)
        pop.open_settings_requested.connect(self.open_settings)
        self._bar_popover = pop
        pop.show_over(self.strip, global_pos)

    def _build_classic_strip_layout(self) -> QHBoxLayout:
        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(2)
        left, right = self._bar_rows()
        for w in left:
            controls_row.addWidget(w)
        controls_row.addStretch(1)
        for w in right:
            controls_row.addWidget(w)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(8)
        progress_row.addWidget(self.progress, stretch=1)
        progress_row.addWidget(self.time_label)

        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(6)
        # brutalist reads top-down: what's next, then what's on. modern
        # leads with the song and files "next" under it (_place_up_next
        # moves it live on a personality flip).
        modern = getattr(self._theme, "aesthetic", "") == "modern"
        if modern:
            right_col.addWidget(self.now_label, stretch=1)
            right_col.addWidget(self.up_next)
        else:
            right_col.addWidget(self.up_next)
            right_col.addWidget(self.now_label, stretch=1)
        # Room for the waveform that stands on the progress bar (sized by
        # _apply_bar_extras: zero when the waveform is set to never).
        self._waveform_room = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        right_col.addSpacerItem(self._waveform_room)
        right_col.addLayout(progress_row)
        right_col.addLayout(controls_row)
        self._strip_right_col = right_col

        strip_layout = QHBoxLayout()
        strip_layout.setContentsMargins(16, 12, 16, 12)
        strip_layout.setSpacing(14)
        strip_layout.addWidget(self.art)
        strip_layout.addLayout(right_col, stretch=1)
        return strip_layout

    def _build_compact_strip_layout(self) -> QVBoxLayout:
        """Vertical phone-style stack — art centered up top, controls below."""
        # Wrap art in an h-box to center horizontally.
        art_row = QHBoxLayout()
        art_row.addStretch(1)
        art_row.addWidget(self.art)
        art_row.addStretch(1)

        progress_row = QHBoxLayout()
        progress_row.setContentsMargins(0, 0, 0, 0)
        progress_row.setSpacing(8)
        progress_row.addWidget(self.progress, stretch=1)
        progress_row.addWidget(self.time_label)

        # The bar config's two clusters become the two centred rows.
        left, right = self._bar_rows()
        controls_row = QHBoxLayout()
        controls_row.setContentsMargins(0, 0, 0, 0)
        controls_row.setSpacing(4)
        controls_row.addStretch(1)
        for w in left:
            controls_row.addWidget(w)
        controls_row.addStretch(1)

        volume_row = QHBoxLayout()
        volume_row.setContentsMargins(0, 0, 0, 0)
        volume_row.addStretch(1)
        for w in right:
            volume_row.addWidget(w)
        volume_row.addStretch(1)

        strip_layout = QVBoxLayout()
        strip_layout.setContentsMargins(28, 24, 28, 24)
        strip_layout.setSpacing(14)
        strip_layout.addStretch(1)
        strip_layout.addLayout(art_row)
        strip_layout.addWidget(self.up_next, alignment=Qt.AlignHCenter)
        strip_layout.addWidget(self.now_label, alignment=Qt.AlignHCenter)
        self._waveform_room = QSpacerItem(0, 0, QSizePolicy.Minimum, QSizePolicy.Fixed)
        strip_layout.addSpacerItem(self._waveform_room)
        strip_layout.addLayout(progress_row)
        strip_layout.addLayout(controls_row)
        strip_layout.addLayout(volume_row)
        strip_layout.addStretch(1)
        return strip_layout

    def _rebuild_strip(self, mode: str) -> None:
        """Replace the strip's layout. Re-parents existing widgets so refs survive.

        Widgets to keep:
            self.art, self.up_next, self.now_label, self.progress,
            self.time_label, self.shuffle_btn, self.prev_btn, self.play_btn,
            self.next_btn, self.repeat_btn, self.like_btn, self.volume,
            self.audio_fx_btn, self.speed_btn, self.sleep_btn
        """
        keep = [self.art, self.up_next, self.now_label, self.progress,
                self.time_label, self.shuffle_btn, self.prev_btn, self.play_btn,
                self.next_btn, self.repeat_btn, self.like_btn, self.volume,
                # Previously absent from this list, these two only survived a
                # mode switch because the new layout re-claimed them from the
                # throwaway host before its deferred deleteLater fired. Keep
                # them explicitly — survival shouldn't hinge on event-loop
                # timing or on every layout variant re-including them.
                self.audio_fx_btn, self.speed_btn, self.sleep_btn,
                self.fullscreen_btn, getattr(self, "speaker_btn", None)]
        # Pull our widgets out of the old layout so the layout deletion
        # doesn't take them with it.
        for w in keep:
            if w is None:
                continue
            try:
                w.setParent(None)
                w.hide()
            except RuntimeError:
                pass
        # The Qt idiom for swapping a layout on a widget: transfer the old
        # layout to a temp QWidget which then GCs.
        old_layout = self.strip.layout()
        if old_layout is not None:
            temp = QWidget()
            temp.setLayout(old_layout)
            temp.deleteLater()
        # Build + install the new layout.
        if mode == "compact":
            new_layout = self._build_compact_strip_layout()
            self.strip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        else:
            new_layout = self._build_classic_strip_layout()
            self.strip.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.strip.setLayout(new_layout)
        # Re-parent each widget to the strip and show.
        for w in keep:
            if w is None:
                continue
            try:
                w.setParent(self.strip)
                w.show()
            except RuntimeError:
                pass
        # ...then hide what the bar config hides (and re-size, re-place).
        self._apply_bar_extras()

    # ---------- layout ----------

    def _sane_size(self, entry, fallback) -> tuple[int, int]:
        """A window_sizes [w, h] entry validated into a usable size —
        missing/malformed/absurd values fall back to the layout default."""
        try:
            w, h = int(entry[0]), int(entry[1])
        except Exception:
            return (int(fallback[0]), int(fallback[1]))
        if 320 <= w <= 16384 and 240 <= h <= 16384:
            return (w, h)
        return (int(fallback[0]), int(fallback[1]))

    def _initial_window_size(self) -> tuple[int, int]:
        """Ctor-time window size: the active layout's remembered size from
        the on-disk settings (window._settings isn't attached yet), else
        the layout's declared default."""
        layout = layout_module.manager().current()
        remembered = None
        try:
            from .. import settings as settings_module
            remembered = (settings_module.load().window_sizes or {}).get(
                layout.slug)
        except Exception:
            remembered = None
        return self._sane_size(remembered, layout.window_default)

    def _remember_window_size(self) -> None:
        """File the current window size under the layout slug this window
        is showing. In-memory only — closeEvent persists the dict (a
        crash loses at most a size)."""
        settings = getattr(self, "_settings", None)
        slug = getattr(self, "_layout_slug", "")
        if settings is None or not slug:
            return
        if self.isMaximized() or self.isFullScreen():
            # size() is the screen here; restoring it later would produce
            # a screen-sized-but-normal window.
            return
        size = self.size()
        if size.width() > 0 and size.height() > 0:
            settings.window_sizes[slug] = [int(size.width()),
                                           int(size.height())]

    def apply_layout(self, layout) -> None:
        """Apply a new layout: swap slot variants in the now-playing strip,
        toggle nav/status visibility, resize window per the layout's
        remembered size (settings.window_sizes) or its window_default.

        Structural mode changes (classic/compact/stage) are partially handled
        — compact triggers mini-mode style hiding; stage is currently treated
        like classic (TODO: side-by-side art + lyrics).
        """
        # Remember the outgoing layout's window size FIRST, keyed by
        # the slug this window is currently showing — the layout
        # manager may already point at the incoming layout (the
        # settings dialog applies there before calling here).
        self._remember_window_size()
        # Slot swap — rebuild whichever widgets changed.
        new_progress = layout.slots.get("progress", "blocks")
        new_volume   = layout.slots.get("volume", "blocks")
        new_art      = layout.slots.get("album_art", "square")
        new_controls = layout.slots.get("controls", "bracket")
        new_label    = layout.slots.get("now_label", "stacked")

        if new_progress != self._slot_progress:
            self._slot_progress = new_progress
            self._swap_progress(new_progress)
        if new_volume != self._slot_volume:
            self._slot_volume = new_volume
            self._swap_volume(new_volume)
        if new_art != self._slot_album_art:
            self._slot_album_art = new_art
            self._swap_album_art(new_art)
        if new_controls != self._slot_controls:
            self._slot_controls = new_controls
            self._swap_controls(new_controls)
        if new_label != self._slot_now_label:
            self._slot_now_label = new_label
            self._swap_now_label(new_label)

        # Visibility
        if hasattr(self, "_upper_wrap_widget") and self._upper_wrap_widget is not None:
            self._upper_wrap_widget.setVisible(layout.visibility.get("nav_rail", True))
        self.statusBar().setVisible(layout.visibility.get("status_bar", True))
        # Show/hide nav buttons for views the layout doesn't want.
        self.nav_queue_btn.setVisible(layout.visibility.get("queue_view", True))
        self.nav_lyrics_btn.setVisible(layout.visibility.get("lyrics", True))
        self.nav_history_btn.setVisible(layout.visibility.get("history", True))
        self.nav_visualizer_btn.setVisible(layout.visibility.get("visualizer", True))

        # Mode-based structural rebuild + window size.
        new_mode = layout.mode
        prev_mode = getattr(self, "_layout_mode", "classic")
        self._layout_mode = new_mode
        if new_mode != prev_mode:
            # Chrome hiding is fully covered by the visibility flags above;
            # compact layouts only need the strip re-oriented. (They used to
            # also call set_mini_mode, which now opens a separate window —
            # and whose old behavior was redundant here anyway.)
            self._rebuild_strip("compact" if new_mode == "compact" else "classic")
        # Remembered size wins over the declared default — a layout (or
        # personality) switch shouldn't stomp a window the user already
        # sized. (The old code forced window_default on every same-
        # layout slot tweak.)
        settings = getattr(self, "_settings", None)
        remembered = ((settings.window_sizes or {}).get(layout.slug)
                      if settings is not None else None)
        self.resize(*self._sane_size(remembered, layout.window_default))
        self._layout_slug = layout.slug
        # Swapped slot widgets come in at default size / visibility.
        self._apply_bar_extras()

        self.statusBar().showMessage(theming.phrase("layout: {}", layout.name))

    def apply_strip_overrides(self, overrides: dict) -> None:
        """The strip builder's accept path — the ONE sanctioned route
        for its payload (the dialog never applies or persists). Adopts
        the overrides wholesale: an empty dict deliberately CLEARS to
        the layout's defaults (update_overrides replaces, never
        merges). The rebuild rides apply_layout; the save is
        field-scoped so it can't clobber a satellite saver."""
        payload = {str(k): str(v) for k, v in dict(overrides or {}).items()}
        settings = getattr(self, "_settings", None)
        if settings is not None:
            settings.layout_overrides = dict(payload)
        self.apply_layout(layout_module.manager().update_overrides(payload))
        if settings is not None:
            try:
                from .. import settings as settings_module
                settings_module.save_fields(settings, "layout_overrides")
            except Exception:
                pass

    def _swap_progress(self, slug: str) -> None:
        new = make_progress(slug)
        new.seek_requested.connect(self.player.seek)
        if self.player.duration > 0:
            new.setDuration(self.player.duration)
            new.setPosition(self._last_position)
        self._replace_in_layout(self.progress, new)
        self.progress = new

    def _swap_volume(self, slug: str) -> None:
        new = make_volume(slug)
        new.volume_changed.connect(self._on_volume_changed)
        try:
            new.setVolume(self.volume.volume(), emit=False)
        except Exception:
            pass
        self._replace_in_layout(self.volume, new)
        self.volume = new

    def _swap_album_art(self, slug: str) -> None:
        new = make_album_art(slug, 96)
        self._wire_art_click(new)
        # Carry the cover over: the new tile otherwise sat on "no art"
        # until the next track fetched one.
        raw = getattr(self.art, "_pixmap_raw", None)
        self._replace_in_layout(self.art, new)
        self.art = new
        if raw is not None and not raw.isNull():
            new.setImage(raw.toImage())

    def _swap_controls(self, slug: str) -> None:
        new_bundle = make_controls(slug)
        # Snapshot prev state defensively — buttons may be in any state.
        def _safe_enabled(btn) -> bool:
            try:
                return btn.isEnabled()
            except (RuntimeError, AttributeError):
                return False
        prev_enabled = _safe_enabled(self.prev_btn)
        play_enabled = _safe_enabled(self.play_btn)
        next_enabled = _safe_enabled(self.next_btn)
        like_enabled = _safe_enabled(self.like_btn)
        new_bundle.prev_btn.setEnabled(prev_enabled)
        new_bundle.play_btn.setEnabled(play_enabled)
        new_bundle.next_btn.setEnabled(next_enabled)
        new_bundle.like_btn.setEnabled(like_enabled)
        new_bundle.shuffle_btn.clicked.connect(self._on_shuffle_clicked)
        new_bundle.prev_btn.clicked.connect(self._on_prev_clicked)
        new_bundle.play_btn.clicked.connect(self._on_play_clicked)
        new_bundle.next_btn.clicked.connect(self._on_next_clicked)
        new_bundle.repeat_btn.clicked.connect(self._on_repeat_clicked)
        new_bundle.like_btn.clicked.connect(self._on_like_clicked)
        new_bundle.shuffle_btn.setToolTip(self.shuffle_btn.toolTip())
        new_bundle.repeat_btn.setToolTip(self.repeat_btn.toolTip())
        # Swap each button in its layout slot.
        self._replace_in_layout(self.shuffle_btn, new_bundle.shuffle_btn)
        self._replace_in_layout(self.prev_btn, new_bundle.prev_btn)
        self._replace_in_layout(self.play_btn, new_bundle.play_btn)
        self._replace_in_layout(self.next_btn, new_bundle.next_btn)
        self._replace_in_layout(self.repeat_btn, new_bundle.repeat_btn)
        self._replace_in_layout(self.like_btn, new_bundle.like_btn)
        self.shuffle_btn = new_bundle.shuffle_btn
        self.prev_btn = new_bundle.prev_btn
        self.play_btn = new_bundle.play_btn
        self.next_btn = new_bundle.next_btn
        self.repeat_btn = new_bundle.repeat_btn
        self.like_btn = new_bundle.like_btn
        self._controls_bundle = new_bundle
        # Fresh buttons need the current state painted onto them: a swap
        # mid-song left "play" on the button until the next pause.
        self._refresh_mode_buttons()
        self._refresh_play_button()
        self._refresh_like_button()

    def _swap_now_label(self, slug: str) -> None:
        new = make_now_label(slug)
        if self._current is not None:
            new.setTrack(self._current.artists, self._current.title, self._current.album)
        old = self.now_label
        parts = dict(getattr(old, "_insight_parts", {}) or {})
        if parts:
            new.setInsightParts(parts)
        elif getattr(old, "_insights", ""):
            new.setInsights(old._insights)
        if getattr(old, "_source", ""):
            new.setSource(old._source)
        self._replace_in_layout(self.now_label, new)
        self.now_label = new

    def _replace_in_layout(self, old, new) -> None:
        """Recursively find ``old``'s containing layout (even when nested
        several levels deep) and swap it for ``new`` at the same index.

        Defensively tolerates already-deleted Qt objects; in that case the
        new widget is just left orphan (Python ref keeps it alive).
        """
        try:
            parent = old.parentWidget()
        except RuntimeError:
            new.deleteLater()
            return
        if parent is None:
            new.deleteLater()
            return
        try:
            top_layout = parent.layout()
        except RuntimeError:
            new.deleteLater()
            return
        if top_layout is None:
            new.deleteLater()
            return

        containing_layout, idx = self._find_widget_in_layout_tree(top_layout, old)
        if containing_layout is None:
            new.deleteLater()
            return

        try:
            containing_layout.removeWidget(old)
            old.hide()
            old.setParent(None)
            old.deleteLater()
        except RuntimeError:
            pass
        # Reparent new to the same QWidget that owned old's containing layout.
        owner = containing_layout.parentWidget() or parent
        new.setParent(owner)
        try:
            containing_layout.insertWidget(idx, new)
        except Exception:
            containing_layout.addWidget(new)
        new.show()

    @staticmethod
    def _find_widget_in_layout_tree(layout, target):
        """DFS through nested layouts. Returns (containing_layout, index) or (None, -1)."""
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item is None:
                continue
            try:
                w = item.widget()
            except RuntimeError:
                continue
            if w is target:
                return layout, i
            sub = item.layout()
            if sub is not None:
                found_layout, found_idx = MainWindow._find_widget_in_layout_tree(sub, target)
                if found_layout is not None:
                    return found_layout, found_idx
        return None, -1

    # ---------- mini-mode ----------

    def _wire_art_click(self, art) -> None:
        """Single click on the now-playing art opens the mini player."""
        art.clicked.connect(self.toggle_mini_mode)
        art.setCursor(Qt.PointingHandCursor)
        theming.say(art, "mini player", setter="setToolTip")

    def toggle_mini_mode(self) -> None:
        # Deferred: reached from mouse handlers (art click) and shortcuts —
        # window show/hide inside the emission is the PySide6 + py3.14 crash
        # pattern (see open_settings below).
        QTimer.singleShot(0, self._toggle_mini_now)

    def _toggle_mini_now(self) -> None:
        self.set_mini_mode(not self._mini_mode)

    def exit_mini_mode(self) -> None:
        self.set_mini_mode(False)

    def set_mini_mode(self, on: bool) -> None:
        """Swap between the main window and the dedicated mini player.

        The mini is a separate frameless top-level (ui/mini.py) — the old
        shrink-the-main-window mini died in v1.2.7's redo.
        """
        if on == self._mini_mode:
            return
        if on and self._fs_mode:
            # The companion modes are exclusive. Both swaps land in the
            # same event-loop turn, so nothing paints between them.
            self.set_fullscreen_mode(False)
        self._mini_mode = on
        adaptive = getattr(self, "_adaptive", None)
        ambient = getattr(self, "_ambient", None)
        if on:
            if self._mini is None:
                from .mini import MiniPlayer
                self._mini = MiniPlayer(self)
                self._sync_backdrop_speed()
            if adaptive is not None:
                adaptive.set_mini_active(True)
            if ambient is not None:
                # The mini itself is the target — it fans the envelope into
                # its backdrop and (optionally) the bass-resize breathing.
                ambient.add_target(self._mini)
            self._mini.sync_now(
                self._current,
                self.player.duration,
                self._last_position,
                self.player.state,
                self._liked_current,
            )
            self._mini.show()
            self._mini.raise_()
            self._mini.activateWindow()
            self.hide()
        else:
            if self._mini is not None:
                if ambient is not None:
                    ambient.remove_target(self._mini)
                self._mini.hide()
            if adaptive is not None:
                adaptive.set_mini_active(False)
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _apply_mini_backdrop(self) -> None:
        """Live-apply mini_* settings to an open mini (settings-dialog save)."""
        if self._mini is not None and self._mini_mode:
            self._mini.apply_settings()

    # ---------- fullscreen mode (v1.6) ----------

    def toggle_fullscreen_mode(self) -> None:
        # Deferred for the same reason as toggle_mini_mode: reached from
        # mouse handlers and shortcuts, and window show/hide inside the
        # emission is the PySide6 + py3.14 crash pattern.
        QTimer.singleShot(0, self._toggle_fullscreen_now)

    def _toggle_fullscreen_now(self) -> None:
        self.set_fullscreen_mode(not self._fs_mode)

    def exit_fullscreen_mode(self) -> None:
        self.set_fullscreen_mode(False)

    def set_fullscreen_mode(self, on: bool) -> None:
        """Swap between the main window and the fullscreen now-playing
        surface (ui/fullscreen.py). Same shape as set_mini_mode — a
        dedicated top-level, main hidden while it's up — and the two
        companion modes are exclusive."""
        if on == self._fs_mode:
            return
        if on and self._mini_mode:
            # Capture the monitor before the mini goes away — fullscreen
            # belongs on the screen the user was actually looking at.
            target_screen = (self._mini.screen() if self._mini is not None
                             else self.screen())
            self.set_mini_mode(False)
        else:
            target_screen = self.screen()
        self._fs_mode = on
        adaptive = getattr(self, "_adaptive", None)
        ambient = getattr(self, "_ambient", None)
        if on:
            if self._fs is None:
                from .fullscreen import FullscreenPlayer
                self._fs = FullscreenPlayer(self)
                self._sync_backdrop_speed()
                if adaptive is not None:
                    # Full-res cover for the liquid style — the same
                    # wiring app.py gives the main backdrop. Without it
                    # liquid melted the cover on the main surface but
                    # fell back to plain fields in fullscreen.
                    adaptive.art_ready.connect(self._fs.central_bg.set_art)
            if adaptive is not None:
                adaptive.set_mini_active(True)
            if ambient is not None:
                # The fullscreen surface fans the envelope into its own
                # backdrop, same as the mini.
                ambient.add_target(self._fs)
            self._fs.prepare_for_screen(target_screen)
            if target_screen is not None:
                # setScreen picks the fullscreen output on Wayland; the
                # geometry push is what lands it there on X11.
                try:
                    self._fs.setScreen(target_screen)
                except AttributeError:
                    pass
                self._fs.setGeometry(target_screen.geometry())
            self._fs.sync_now(
                self._current,
                self.player.duration,
                self._last_position,
                self.player.state,
                self._liked_current,
            )
            self._fs.showFullScreen()
            self._fs.raise_()
            self._fs.activateWindow()
            self.hide()
        else:
            if adaptive is not None:
                adaptive.set_mini_active(False)
            if self._fs is not None:
                if ambient is not None:
                    ambient.remove_target(self._fs)
                if sys.platform == "darwin" and self._fs.isFullScreen():
                    self._leave_mac_fullscreen(self._fs)
                    return
                self._fs.hide()
            self.showNormal()
            self.raise_()
            self.activateWindow()

    def _leave_mac_fullscreen(self, fs) -> None:
        """macOS puts a fullscreen window in a Space of its own. Hidden
        while it's there, the Space stays behind, black, and the Mac looks
        stuck in fullscreen. So: leave fullscreen first, wait for macOS to
        finish sliding back, then hide it and bring the main window up."""
        handle = fs.windowHandle()
        done = [False]

        def finish() -> None:
            if done[0]:
                return
            done[0] = True
            if handle is not None:
                try:
                    handle.windowStateChanged.disconnect(on_state)
                except (RuntimeError, TypeError):
                    pass
            if self._fs_mode:
                return          # went back into fullscreen meanwhile
            fs.hide()
            self.showNormal()
            self.raise_()
            self.activateWindow()

        def on_state(state) -> None:
            if not (state & Qt.WindowFullScreen):
                # the state flips as the slide ends; give it a moment
                QTimer.singleShot(120, finish)

        if handle is not None:
            handle.windowStateChanged.connect(on_state)
        fs.showNormal()
        # in case macOS never says (a window on a screen that went away)
        QTimer.singleShot(1500, finish)

    # ---------- multi-window helpers (tray / MPRIS) ----------

    def _companions(self) -> list:
        """The other now-playing windows (mini, fullscreen) that mirror
        like/nav/mode state. Constructed lazily, so 0–2 entries."""
        return [w for w in (self._mini, self._fs) if w is not None]

    def active_app_window(self) -> QWidget:
        """The window the user currently interacts with — fullscreen,
        mini or main."""
        if self._fs_mode and self._fs is not None:
            return self._fs
        if self._mini_mode and self._mini is not None:
            return self._mini
        return self

    def present_active(self) -> None:
        w = self.active_app_window()
        if w is self:
            self.showNormal()
        else:
            w.show()
        w.raise_()
        w.activateWindow()

    def toast_host(self) -> QWidget:
        """Where toasts should render — the hidden main window can't show
        them while a companion window is up."""
        if self._fs_mode and self._fs is not None and self._fs.isVisible():
            return self._fs
        if self._mini_mode and self._mini is not None and self._mini.isVisible():
            return self._mini
        return self

    # ---------- the live-apply chain (v2.0 settings engine) ----------
    #
    # One NILADIC applier per settings axis, each reading
    # self._settings. The accept path writes the accepted values first;
    # run_live_appliers then runs the appliers whose descriptor keys
    # changed, each once, in THIS order:
    #
    #   · apply_ui_scale_setting BEFORE apply_theme_bundle_setting — a
    #     scale change re-applies the theme, and the final bundle must
    #     land after it (scale→theme);
    #   · apply_corner_setting BEFORE apply_csd_setting, and the csd
    #     applier ALSO runs on a corner-only change (extra trigger) —
    #     corners decide whether the window needs an alpha channel, and
    #     the translucency re-check must see the final frameless flag
    #     (CSD→translucency);
    #   · apply_pitch_setting LAST — set_pitch_correction re-applies
    #     the scaletempo chain the current speed rides on (pitch→speed).
    LIVE_APPLY_ORDER: tuple[str, ...] = (
        "apply_ui_scale_setting",
        # roles before the bundle: its one restyle then carries the rules
        "apply_font_roles_setting",
        "apply_theme_bundle_setting",
        "apply_app_icon_setting",
        "apply_layout_setting",
        "apply_thumbnails_setting",
        "apply_adaptive_setting",
        "apply_text_contrast_setting",
        "apply_corner_setting",
        "apply_csd_setting",
        "apply_nav_icons_setting",
        "apply_icon_set_setting",
        "apply_glyph_pack_setting",
        "apply_bar_layout_setting",
        "apply_motion_setting",
        "apply_text_transition_setting",
        "apply_art_transition_setting",
        "apply_lyrics_size_setting",
        "apply_lyrics_layout_setting",
        "apply_lyrics_timing_setting",
        "apply_loading_setting",
        "apply_ui_sounds_setting",
        "apply_mini_setting",
        "apply_fullscreen_setting",
        "apply_prefetch_setting",
        "apply_output_device_setting",
        "apply_audio_device_setting",
        "apply_discord_setting",
        "apply_visualizer_setting",
        "apply_fade_setting",
        "apply_pitch_setting",
    )

    # Applier → extra trigger keys beyond the descriptors that name it as
    # their `live` (settings_schema.REGISTRY). The one entry is the
    # corner→csd dependency as data: a corner-only change still needs the
    # window-translucency re-check that rides the csd applier.
    LIVE_APPLY_EXTRA_TRIGGERS: dict[str, tuple[str, ...]] = {
        "apply_csd_setting": ("corner_style",),
    }

    def run_live_appliers(self, changed) -> None:
        """Run the appliers whose settings keys are in ``changed`` — each
        once, in LIVE_APPLY_ORDER. Which keys feed which applier comes
        from the descriptor table plus LIVE_APPLY_EXTRA_TRIGGERS; nothing
        here re-derives ordering."""
        changed = set(changed)
        if not changed or getattr(self, "_settings", None) is None:
            return
        from . import settings_schema
        triggers: dict[str, set[str]] = {}
        for desc in settings_schema.REGISTRY:
            if desc.live is not None:
                triggers.setdefault(desc.live, set()).add(desc.key)
        for name, extra in self.LIVE_APPLY_EXTRA_TRIGGERS.items():
            triggers.setdefault(name, set()).update(extra)
        for name in self.LIVE_APPLY_ORDER:
            if triggers.get(name, set()) & changed:
                getattr(self, name)()

    def apply_ui_scale_setting(self) -> None:
        """UI scale preset. Re-applies the active theme so the app font
        + QSS pick up the new size_pt and theme_changed listeners
        re-derive their scaled pixel sizes. Must run BEFORE
        apply_theme_bundle_setting (scale→theme)."""
        from . import scale as scale_module
        s = self._settings
        if scale_module.current().value != (s.ui_scale or "normal"):
            scale_module.set_factor(s.ui_scale or "normal")
            current_theme = theming.manager().current()
            if current_theme is not None:
                theming.manager().apply(current_theme.slug)

    def apply_font_roles_setting(self) -> None:
        """Typography roles (ui/typefaces.py): install, then one restyle
        of the current theme — its sheet carries the role rules and
        theme_changed repaints every painted title / readout."""
        from . import typefaces
        if typefaces.set_roles(getattr(self._settings, "font_roles", None) or {}):
            self._restyle_for_type()

    def _restyle_for_type(self) -> None:
        from . import typefaces
        current = theming.manager().current()
        if current is not None:
            theming.manager().apply(current.slug)
        for w in (getattr(self, "time_label", None), getattr(self, "speed_btn", None)):
            if w is not None:
                typefaces.retint(w)

    def apply_icon_set_setting(self) -> None:
        """modern's icon set: every BracketButton re-resolves its SVG on
        theme_changed, the rail's explicit SVGs are re-pushed."""
        from . import icon_sets
        if icon_sets.set_active(getattr(self._settings, "icon_set", "") or "regular"):
            self.apply_nav_icons(self._settings.nav_icon_set or "off")
            theming.manager().theme_changed.emit(theming.manager().current_effective())

    def apply_glyph_pack_setting(self) -> None:
        """brutalist's glyph pack: swap the registry's pack, repaint."""
        try:
            glyphs.set_pack(getattr(self._settings, "glyph_pack", "") or "default")
        except KeyError:
            glyphs.set_pack("default")
        self.refresh_glyphs()
        theming.manager().theme_changed.emit(theming.manager().current_effective())

    def apply_theme_bundle_setting(self) -> None:
        """Theme + font family + font size + text case in ONE
        theming.apply_bundle call — one queued restyle for all four axes,
        never the serial set_user_font / set_user_font_size /
        set_case_override pushes (each of which re-applies the theme)."""
        s = self._settings
        theming.manager().apply_bundle(
            slug=s.theme,
            font_family=s.font_family_override or "",
            font_size=int(s.font_size_override_pt or 0),
            case=s.text_case_override or "",
        )

    def apply_layout_setting(self) -> None:
        """Layout preset (per-slot overrides ride along from settings —
        the strip builder owns editing them)."""
        s = self._settings
        effective = layout_module.manager().apply(
            s.layout or "classic", dict(s.layout_overrides or {})
        )
        if effective is not None:
            self.apply_layout(effective)

    def apply_thumbnails_setting(self) -> None:
        """Track-row thumbnail mode; re-emits theme_changed so attached
        delegates repaint with the new mode."""
        from .track_row import set_thumbnail_override
        set_thumbnail_override(self._settings.show_thumbnails or "theme")
        current = theming.manager().current_effective()
        if current is not None:
            theming.manager().theme_changed.emit(current)

    def apply_adaptive_setting(self) -> None:
        """Adaptive accent + backdrop drivers and the central-area
        gradient (enabled/style), plus the ambient bass pulse."""
        s = self._settings
        adaptive = getattr(self, "_adaptive", None)
        if adaptive is not None:
            adaptive.set_enabled(s.adaptive_accent)
            adaptive.set_background_enabled(s.adaptive_background)
        if hasattr(self, "central_bg"):
            self.central_bg.set_enabled(s.adaptive_background)
            self.central_bg.set_style(self._backdrop_style())
        ambient = getattr(self, "_ambient", None)
        if ambient is not None:
            ambient.set_pulse_enabled(s.adaptive_pulse and s.adaptive_background)
        # halo flips the window's alpha channel and its glow margin
        self._apply_window_translucency(self._theme)

    def apply_text_contrast_setting(self) -> None:
        """The readability layer on the theming manager. Restyles itself
        when the flag actually moves, so this is safe to run on any
        appearance edit."""
        theming.manager().set_text_contrast(
            bool(self._settings.adaptive_text_contrast))

    def apply_corner_setting(self) -> None:
        """Corner softness: the CentralBg paint radius plus the sticky
        @radius token override on the theming manager so every QSS widget
        matches. The window-translucency consequence rides
        apply_csd_setting (extra-trigger on corner_style)."""
        from .central_bg import corner_radius as _corner_radius
        radius_px = _corner_radius(self._settings.corner_style)
        if hasattr(self, "central_bg"):
            self.central_bg.set_radius(radius_px)
        theming.manager().set_user_override(
            "radius", f"{radius_px}px" if radius_px > 0 else None
        )

    def apply_csd_setting(self) -> None:
        """Titlebar mode, THEN the window-translucency re-check —
        csd→translucency: the re-check must read the final frameless
        flag. Also runs on a corner-only change (rounded corners on a
        CSD window need an alpha channel)."""
        self.set_csd_titlebar(bool(self._settings.csd_titlebar))
        self._apply_window_translucency(self._theme)

    def apply_nav_icons_setting(self) -> None:
        self.apply_nav_icons(self._settings.nav_icon_set or "off")

    def apply_motion_setting(self) -> None:
        """Motion intensity — helpers consult the cached value per
        call. Also re-binds the dialect from the active personality:
        intensity is independent, so brutalist at full gets more
        mechanical motion, never the modern bounce."""
        from . import motion as motion_module
        motion_module.set_intensity(self._settings.motion or "lite")
        motion_module.bind_preset(getattr(self._settings, "preset", "") or "")
        if hasattr(self, "central_bg"):
            self.central_bg.set_motion(self._settings.motion or "lite")

    def apply_text_transition_setting(self) -> None:
        from . import text_fx
        text_fx.set_style(getattr(self._settings, "text_transition", "") or "scramble")

    def apply_app_icon_setting(self) -> None:
        """Window icon in the active theme's colours (or the classic one),
        then the tray's. Runs on every theme_changed, which also fires per
        song for the adaptive overrides; the base theme and the svg string
        compare make those free."""
        from PySide6.QtWidgets import QApplication
        from . import app_icon
        mode = getattr(getattr(self, "_settings", None), "app_icon", "") or "theme"
        theme = theming.manager().current() if mode == "theme" else None
        try:
            svg = app_icon.svg_for(theme)
        except Exception:
            svg = None
        if svg is not None and svg != getattr(self, "_app_icon_svg", None):
            self._app_icon_svg = svg
            QApplication.setWindowIcon(app_icon.icon_for(theme))
        self.apply_tray_icon()

    def apply_tray_icon(self) -> None:
        """The tray's icon: the one-colour glyph in the panel's ink, or the
        window icon. Also run when the system flips light/dark."""
        from PySide6.QtWidgets import QApplication
        from . import app_icon
        tray = getattr(self, "_tray", None)
        if tray is None:
            return
        mode = getattr(getattr(self, "_settings", None), "tray_icon", "") or "mono"
        if mode == "app":
            key = ("app", getattr(self, "_app_icon_svg", None))
        else:
            key = ("mono", app_icon.tray_ink())
        if key == getattr(self, "_tray_icon_key", None):
            return
        self._tray_icon_key = key
        tray.set_icon(QApplication.windowIcon() if mode == "app"
                      else app_icon.tray_icon(key[1]))

    def apply_art_transition_setting(self) -> None:
        from . import art_fx
        art_fx.set_style(getattr(self._settings, "art_transition", "") or "flip")

    def apply_lyrics_size_setting(self) -> None:
        from . import lyrics
        lyrics.set_size(getattr(self._settings, "lyrics_size", "") or "large")

    def _on_lyrics_romanized(self, on: bool) -> None:
        """The lyrics menu's [show romanized]: keep it."""
        s = getattr(self, "_settings", None)
        if s is None:
            return
        s.lyrics_romanized = bool(on)
        try:
            from .. import settings as settings_module
            settings_module.save_fields(s, "lyrics_romanized")
        except Exception:
            pass

    def apply_lyrics_layout_setting(self) -> None:
        from . import lyrics
        lyrics.set_layout_pref(getattr(self._settings, "lyrics_layout", "") or "theme")

    def _on_lyrics_list_sweep(self, on: bool) -> None:
        """The lyrics tab's [sweep words] checkbox: persist + apply."""
        from . import lyrics
        s = getattr(self, "_settings", None)
        if s is not None:
            s.lyrics_list_sweep = bool(on)
            try:
                from .. import settings as settings_module
                settings_module.save_fields(s, "lyrics_list_sweep")
            except Exception:
                pass
        lyrics.set_list_sweep(bool(on))

    def apply_lyrics_timing_setting(self) -> None:
        from . import karaoke_line, lyrics
        s = self._settings
        karaoke_line.set_style(getattr(s, "lyrics_sweep", "") or "sweep")
        lyrics.set_list_sweep(bool(getattr(s, "lyrics_list_sweep", True)))
        lyrics.set_offset_ms(getattr(s, "lyrics_offset_ms", 0) or 0)
        # sources / netease / precise feed the sheet: ask again
        lyrics.refresh_timing()

    def apply_loading_setting(self) -> None:
        if hasattr(self, "_loading"):
            self._loading.set_style(self._settings.loading_indicator_style)

    def apply_ui_sounds_setting(self) -> None:
        ui_sounds = getattr(self, "ui_sounds", None)
        if ui_sounds is not None:
            ui_sounds.set_enabled(bool(self._settings.ui_sounds_enabled))

    def apply_mini_setting(self) -> None:
        """Live-apply mini_* prefs to an open mini — its apply_settings
        re-reads backdrop/progress/ticker/zen/pulse from settings."""
        self._apply_mini_backdrop()

    def apply_fullscreen_setting(self) -> None:
        """Push backdrop/pulse prefs to a live fullscreen window (it
        reads settings at open; a closed window is a no-op)."""
        if self._fs is not None and self._fs_mode:
            try:
                self._fs.apply_settings()
            except Exception:
                pass

    def apply_prefetch_setting(self) -> None:
        """Hover/press prefetch is checked at fire time, so flipping the
        attr is the whole live apply. warm_results is read per-search."""
        self._prefetch.hover_enabled = bool(self._settings.prefetch_hover)

    def apply_output_device_setting(self) -> None:
        """Where music plays: the chosen mpv device, or the system default.
        Live, the song keeps going. Also remembers the device's readable
        name for the day it's unplugged and the notice has to say which."""
        name = str(self._settings.output_device or "")
        try:
            present = self.player.set_output_device(name)
        except Exception:
            return
        if not name or not present:
            return
        label = ""
        try:
            label = dict(self.player.list_output_devices()).get(name, "")
        except Exception:
            pass
        if label and label != self._settings.output_device_label:
            self._settings.output_device_label = label
            try:
                from .. import settings as settings_module
                settings_module.save_fields(self._settings, "output_device_label")
            except Exception:
                pass

    def _on_output_device_missing(self, name: str) -> None:
        """Once per unplug, not per song. The choice stays saved."""
        label = self._settings.output_device_label or name
        from .toast import show_toast
        show_toast(
            self.toast_host(),
            theming.phrase(
                "{} is not connected, playing on the system default", label),
            cased=True,
        )

    def apply_discord_setting(self) -> None:
        """Discord presence on/off, the id, the hide switches (tide.discord_presence)."""
        svc = getattr(self, "_discord", None)
        if svc is not None:
            svc.apply(self._settings)

    def apply_audio_device_setting(self) -> None:
        """Audio device override for the visualizer feed (restarts the
        capture if it's running)."""
        try:
            self.visualizer_view._set_audio_source(
                self._settings.audio_device or None
            )
        except Exception:
            pass

    def apply_visualizer_setting(self) -> None:
        """Scene / look / deck / flash / bars / fps / caption for the
        visualizer tab. Repaints in place; capture is untouched."""
        try:
            self.visualizer_view.apply_settings(self._settings)
        except Exception:
            pass

    def apply_fade_setting(self) -> None:
        """Pause / resume fade. The player reads the flag on each press, so
        the change lands on the next pause or resume."""
        try:
            self.player.set_fade_on_pause(bool(self._settings.fade_on_pause))
        except Exception:
            pass

    def apply_pitch_setting(self) -> None:
        """Pitch correction — re-applies the scaletempo filter immediately
        so the change is audible without restarting mpv. Runs last in the
        chain (pitch→speed ordering contract)."""
        try:
            self.player.set_pitch_correction(
                bool(self._settings.preserve_pitch)
            )
        except Exception:
            pass

    # ---------- plugin store / settings page ----------

    def attach_store(self, host) -> None:
        """the plugin store, once the plugin host exists. the page itself is
        built the first time you open it (ten banners decoded at launch
        made tide lag); the daily check and the update dot start now."""
        from .store_view import StoreController, UpdateDot
        self._store = StoreController(host, parent=self)
        self._store_dot = UpdateDot(self.nav_plugins_btn)
        self._store.updates_changed.connect(self._store_dot.set_count)
        self._store_dot.set_count(self._store.update_count())
        self._store.start_daily()
        self._plugin_host = host
        host.listing_changed.connect(self._sync_source_nav)
        host.changed.connect(self._sync_source_nav)
        reg = source_registry()
        reg.listing_changed.connect(self._sync_source_nav)
        reg.enabled_changed.connect(self._sync_source_nav)
        self._sync_source_nav()

    # plugins whose sources need the source panel (local files keeps its
    # folder picker there)
    _SOURCE_PLUGINS = ("extra-sources", "local-files")

    def _sync_source_nav(self, *_args) -> None:
        host = getattr(self, "_plugin_host", None)
        show = host is not None and any(
            host.record(slug) is not None and host.is_enabled(slug)
            for slug in self._SOURCE_PLUGINS)
        # any other source that's on needs the tab too
        reg = source_registry()
        show = show or any(s.slug != "ytmusic" for s in reg.enabled_sources())
        self.nav_source_btn.setVisible(show)
        if not show and self.stack.currentIndex() == 9:
            self._switch_view("home")

    def _ensure_store_view(self) -> None:
        if self._store is None or hasattr(self.store_view, "shown"):
            return
        from .store_view import StoreView
        view = StoreView(self._store)
        old = self.store_view
        self.stack.insertWidget(12, view)
        self.stack.removeWidget(old)
        old.deleteLater()
        self.store_view = view

    def open_settings(self) -> None:
        # Deferred: callers include a toast's action and a popover's
        # signal, and building the page inside their emission is asking
        # for trouble.
        QTimer.singleShot(0, self._do_open_settings)

    def _do_open_settings(self) -> None:
        self._switch_view("settings")

    def _show_settings_page(self) -> None:
        """Bring up the settings page (stack slot 13). Each open builds
        a fresh page on the live Settings, so plugin buttons, key
        bindings and the session line are current; while it's up it
        stays put. The page edits the live Settings in place and saves
        the field-diff itself; ``committed`` runs the window's half."""
        import copy as _copy
        from .settings import SettingsPage
        page = self.settings_page
        if isinstance(page, SettingsPage) and getattr(
                self, "_settings_dialog_open", False):
            self._set_stack_index(self.stack.indexOf(page))
            return
        current = getattr(self, "_settings", None)
        if current is None:
            # Settings injection from app.py hasn't happened (e.g. tests).
            from .. import settings as settings_module
            current = settings_module.load()
            self._settings = current
        # Pre-commit values for the preset reconcile (shallow copy — it
        # only reads scalars). Route b3 can flip the personality from
        # the page; rebase_settings_snapshot keeps this describing the
        # personality the page is on. The flag keeps
        # _maybe_apply_theme_slot_prefs from turning a theme preview
        # into a personality flip; the commit reconciles the pick.
        self._settings_before_dialog = _copy.copy(current)
        self._settings_dialog_open = True
        new = SettingsPage(current, parent=self)
        new.committed.connect(self._on_settings_committed)
        index = self.stack.indexOf(page)
        self.stack.insertWidget(index, new)
        self.stack.removeWidget(page)
        page.deleteLater()
        self.settings_page = new
        self._set_stack_index(index)

    def _on_settings_committed(self, changed) -> None:
        """The page saved: reconcile the personality bookkeeping, run
        the live appliers, and re-base for the next save."""
        import copy as _copy
        current = self._settings
        before = getattr(self, "_settings_before_dialog", None)
        self._reconcile_preset_after_dialog(before, current)
        self.run_live_appliers(tuple(changed))
        if self._settings_dialog_open:
            self._settings_before_dialog = _copy.copy(current)
            page = self.settings_page
            if hasattr(page, "resync"):
                # the reconcile can move settings again (a cross-
                # personality theme flips, a theme's [look] lands)
                page.resync()

    def _settings_page_left(self, index: int) -> None:
        if (getattr(self, "_settings_dialog_open", False)
                and self.stack.widget(index) is not self.settings_page):
            # out of the stack's emission: the save can restyle
            QTimer.singleShot(0, self._close_settings_page)

    def _close_settings_page(self) -> None:
        """Leaving the page saves what's pending, the same as [save].
        Previews you didn't want are what [revert] / Esc are for."""
        if not getattr(self, "_settings_dialog_open", False):
            return
        if self.stack.currentWidget() is self.settings_page:
            return      # came straight back
        self._settings_dialog_open = False
        page = self.settings_page
        try:
            if hasattr(page, "is_dirty") and page.is_dirty():
                page._on_save()
        finally:
            self._settings_before_dialog = None

    # ---------- session persistence ----------

    def _schedule_session_save(self) -> None:
        if self._restoring_session:
            return
        self._session_dirty = True
        self._session_save_timer.start()

    def _save_session_now(self) -> None:
        if self._restoring_session:
            return
        try:
            snap = session_module.snapshot_from(
                self.queue, self.player.state, self._last_position
            )
            session_module.save(snap)
            self._session_dirty = False
        except Exception:
            pass

    def restore_session(self, snapshot: "session_module.Snapshot") -> None:
        """Re-populate queue + start current track paused at saved position.

        Called from app.py after the window is constructed but before show().
        """
        tracks = session_module.tracks_from_snapshot(snapshot)
        if not tracks or snapshot.current_index < 0 or snapshot.current_index >= len(tracks):
            return

        self._restoring_session = True
        try:
            self.queue.clear()
            self.queue.add_many(tracks)
            # Modes before set_current so the shuffle cycle seeds from the
            # restored track (set_current marks it played + starts the trail).
            self.queue.set_shuffle(snapshot.shuffle)
            self.queue.set_repeat(snapshot.repeat)
            if snapshot.radio_enabled:
                seed = tracks[snapshot.current_index].video_id
                self.queue.enable_radio(seed)
            current = self.queue.set_current(snapshot.current_index)
            if current is None:
                return
            # Pre-fill the now-playing strip so the user sees state immediately.
            self._current = current
            self.now_label.setTrack(current.artists, current.title, current.album)
            self.now_label.setStatus("paused")
            self.statusBar().showMessage(theming.phrase(
            "session restored, paused at {}", _mmss(snapshot.position_seconds)))
            self._fetch_art(current)

            # A song from a plugin's source (soundcloud, local files) can't
            # resolve yet: plugins start after the window. Wait for the
            # source to show up, then load it; if it never does, say why.
            if source_registry().get(current.source or "ytmusic") is None:
                self._restore_when_source_arrives(snapshot)
                return
            # Resolve + load, then seek + pause. Failures fall back to "just loaded".
            self._load_restored(snapshot)
        finally:
            self._restoring_session = False

    def _restore_when_source_arrives(self, snapshot) -> None:
        reg = source_registry()
        slug = self._current.source if self._current is not None else ""

        def arrived() -> None:
            if reg.get(slug) is None:
                return
            try:
                reg.listing_changed.disconnect(arrived)
            except (RuntimeError, TypeError):
                pass
            # still the song you left on, not one you picked since
            if self._current is not None and self._current.source == slug \
                    and self.player.state != PlayState.PLAYING:
                self._load_restored(snapshot)

        reg.listing_changed.connect(arrived)
        from .. import plugin_migrate
        self.statusBar().showMessage(
            theming.phrase(plugin_migrate.missing_source_line(slug or "")))

    def _load_restored(self, snapshot) -> None:
        current = self._current
        thread = QThread()
        worker = _ResolveWorker(current)
        worker.moveToThread(thread)
        self._restore_pos = snapshot.position_seconds
        thread.started.connect(worker.run)
        # Bound methods so the stream loads on the GUI thread; a closure
        # here would run on the worker's thread.
        worker.resolved.connect(self._on_restore_resolved)
        worker.failed.connect(self._on_restore_failed)
        worker.resolved.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self._resolve_thread = thread
        self._resolve_worker = worker
        qthreads.retain(thread, worker)
        thread.start()

    def _on_restore_resolved(self, video_id: str, ref: object) -> None:
        if not self._current or self._current.video_id != video_id:
            return
        saved_pos = getattr(self, "_restore_pos", 0.0)
        if isinstance(ref, StreamRef):
            self.player.load_ref(ref)
        else:
            self.player.load_url(str(ref))
        self._refresh_speed_support()
        self.player.pause()
        if saved_pos > 1.0:
            QTimer.singleShot(300, lambda: self.player.seek(saved_pos))
        self.play_btn.setEnabled(True)
        self._refresh_nav_buttons()
        self.statusBar().showMessage(
            theming.phrase("session restored, paused at {}", _mmss(saved_pos)))

    def _on_restore_failed(self, _video_id: str, message: str) -> None:
        self.statusBar().showMessage(
            theming.phrase("couldn't restore stream: {}", message))

    # ---------- lifecycle ----------

    def request_quit(self) -> None:
        """Mark this close as a real quit (vs. a hide-to-tray)."""
        self._wants_quit = True
        self.close()

    def closeEvent(self, event) -> None:
        wants_quit = getattr(self, "_wants_quit", False)
        tray = getattr(self, "_tray", None)
        # If we have a tray and the user didn't explicitly request quit,
        # hide-to-tray instead of closing.
        if tray is not None and not wants_quit:
            event.ignore()
            self.hide()
            return
        # Real quit: the companion windows are separate top-levels and
        # would outlive super().closeEvent, leaving the app idling
        # headless with a dead player. Commit to quitting (their own
        # closeEvents reroute compositor closes to exit-mode unless
        # _wants_quit says otherwise), then close them before the player
        # goes down.
        self._wants_quit = True
        for w in self._companions():
            try:
                w.close()
            except RuntimeError:
                pass
        # Flush the debounced settings savers — the last volume/speed/FX
        # tick before quit must land, not die on a stopped timer. The fx
        # commit drain is stopped rather than run: the explicit
        # _flush_audio_fx_state below already saves the pending state,
        # and its other half would push a filter chain at a player that's
        # going down.
        for timer_attr in ("_settings_save_timer", "_audio_fx_save_timer",
                           "_audio_fx_commit_timer"):
            timer = getattr(self, timer_attr, None)
            if timer is not None and timer.isActive():
                timer.stop()
        self._flush_settings_save()
        self._flush_audio_fx_state()
        # quitting leaves the settings page too: what's pending saves
        if getattr(self, "_settings_dialog_open", False):
            self.stack.setCurrentIndex(0)
            try:
                self._close_settings_page()
            except Exception:
                pass
        # Remember + persist the final window size for the active layout.
        self._remember_window_size()
        settings = getattr(self, "_settings", None)
        if settings is not None:
            try:
                from .. import settings as settings_module
                settings_module.save_fields(settings, "window_sizes")
            except Exception:
                pass
        if self._session_dirty:
            self._save_session_now()
        else:
            try:
                snap = session_module.snapshot_from(
                    self.queue, self.player.state, self._last_position
                )
                session_module.save(snap)
            except Exception:
                pass
        self.player.shutdown()
        super().closeEvent(event)


def _mmss(seconds: float) -> str:
    s = int(max(0, seconds))
    return f"{s // 60}:{s % 60:02d}"


# The bar's "source" info field: what each source slug reads as.
_SOURCE_NAMES: dict[str, str] = {
    "ytmusic": "youtube music",
    "local": "local files",
}


# Module-level views of the live-apply chain (tests + tools import these;
# the class attributes on MainWindow are the single source).
LIVE_APPLY_ORDER = MainWindow.LIVE_APPLY_ORDER
LIVE_APPLY_EXTRA_TRIGGERS = MainWindow.LIVE_APPLY_EXTRA_TRIGGERS
