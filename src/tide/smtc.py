"""Windows media controls: what mpris.py is on Linux.

System Media Transport Controls (SMTC) is the thing behind the media keys,
the overlay that shows next to the volume flyout, the lock screen's
player and the quick-settings media card. tide tells it what's playing
(song, artist, album, cover, position, speed, shuffle, repeat) and takes
play/pause/next/previous/stop/seek back from it.

A desktop app gets its SMTC from a ``Windows.Media.Playback.MediaPlayer``
that never plays anything: with its command manager switched off, the
controls are ours to drive by hand. The bindings are PyWinRT (``winrt``).

What MPRIS has and SMTC doesn't: volume, raise and quit. Windows has no
place to ask for those.

If SMTC can't be had (no ``winrt`` in the build, or a Windows N edition
without the media feature pack), ``MediaKeyHotkeys`` still makes the
keyboard's media keys work by registering them as plain hotkeys.

SMTC calls back on its own threads. Every callback only emits a Qt
signal, so the real work lands on the GUI thread.
"""
from __future__ import annotations

import sys
import time
from datetime import timedelta
from types import SimpleNamespace

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QObject, QUrl, Signal

from . import art_refs
from .speed_law import SPEED_MAX, SPEED_MIN

# How often the position is re-sent while a song plays. Windows moves the
# overlay's progress bar by itself between updates (it knows the rate), so
# this only corrects drift. Microsoft's guidance is every five seconds.
_TIMELINE_EVERY_S = 5.0
# A position this far from where steady playback would be is a seek.
_SEEK_JUMP_S = 1.5


def _winrt() -> SimpleNamespace:
    """The WinRT types used here, imported on demand (Windows only)."""
    from winrt.windows.foundation import Uri
    from winrt.windows.media import (
        MediaPlaybackAutoRepeatMode,
        MediaPlaybackStatus,
        MediaPlaybackType,
        SystemMediaTransportControlsButton,
        SystemMediaTransportControlsTimelineProperties,
    )
    from winrt.windows.media.playback import MediaPlayer
    from winrt.windows.storage.streams import RandomAccessStreamReference
    return SimpleNamespace(
        Uri=Uri,
        MediaPlayer=MediaPlayer,
        Status=MediaPlaybackStatus,
        Type=MediaPlaybackType,
        Repeat=MediaPlaybackAutoRepeatMode,
        Button=SystemMediaTransportControlsButton,
        Timeline=SystemMediaTransportControlsTimelineProperties,
        StreamReference=RandomAccessStreamReference,
    )


def art_address(thumbnail: str) -> str:
    """The cover as something Windows can fetch: the http(s) thumbnail as
    it is, or the file in the art cache for one of tide's own cover names
    (a local file's art, a subsonic cover behind a sign-in). "" until
    that file exists."""
    if not thumbnail:
        return ""
    if art_refs.is_ref(thumbnail):
        from .ui import art_cache
        path = art_cache.disk_file(thumbnail)
        return QUrl.fromLocalFile(str(path)).toString() if path is not None else ""
    if thumbnail.lower().startswith(("http://", "https://")):
        return thumbnail
    return ""


class SmtcService(QObject):
    """Keeps Windows' media controls in step with the player and queue."""

    # from SMTC's threads to the GUI thread
    _pressed = Signal(int)
    _seek_asked = Signal(float)
    _rate_asked = Signal(float)
    _shuffle_asked = Signal(bool)
    _repeat_asked = Signal(int)

    def __init__(self, player, queue, window, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._player = player
        self._queue = queue
        self._window = window
        self._rt: SimpleNamespace | None = None
        self._media_player = None
        self._controls = None
        self._tokens: list[tuple[str, object]] = []
        self._track = None
        self._duration = 0.0
        self._position = 0.0
        self._playing = False
        self._sent_at = 0.0             # monotonic time of the last timeline push
        self._sent_position = 0.0
        self._art = ""
        self._pressed.connect(self._on_pressed)
        self._seek_asked.connect(self._on_seek_asked)
        self._rate_asked.connect(self._on_rate_asked)
        self._shuffle_asked.connect(self._on_shuffle_asked)
        self._repeat_asked.connect(self._on_repeat_asked)

    # ---------- lifecycle ----------

    def start(self) -> bool:
        try:
            rt = _winrt()
            media_player = rt.MediaPlayer()
            # off: or Windows answers the keys itself, by playing the
            # nothing this MediaPlayer holds
            media_player.command_manager.is_enabled = False
            controls = media_player.system_media_transport_controls
            controls.is_enabled = True
            controls.is_play_enabled = True
            controls.is_pause_enabled = True
            controls.is_stop_enabled = True
            controls.is_next_enabled = True
            controls.is_previous_enabled = True
            self._tokens = [
                ("button_pressed", controls.add_button_pressed(self._from_button)),
                ("playback_position_change_requested",
                 controls.add_playback_position_change_requested(self._from_seek)),
                ("playback_rate_change_requested",
                 controls.add_playback_rate_change_requested(self._from_rate)),
                ("shuffle_enabled_change_requested",
                 controls.add_shuffle_enabled_change_requested(self._from_shuffle)),
                ("auto_repeat_mode_change_requested",
                 controls.add_auto_repeat_mode_change_requested(self._from_repeat)),
            ]
        except Exception as exc:  # noqa: BLE001 - any failure means "no SMTC here"
            print(f"tide: no system media controls ({exc!r})", file=sys.stderr)
            self._rt = self._media_player = self._controls = None
            return False
        self._rt, self._media_player, self._controls = rt, media_player, controls
        self._wire_signals()
        self._on_current_changed(self._queue.current)
        self._on_state_changed(self._player.state)
        self._on_modes_changed()
        self._on_speed_changed(getattr(self._player, "speed", 1.0) or 1.0)
        return True

    def stop(self) -> None:
        controls, self._controls = self._controls, None
        media_player, self._media_player = self._media_player, None
        if controls is None:
            return
        for name, token in self._tokens:
            try:
                getattr(controls, f"remove_{name}")(token)
            except Exception:
                pass
        self._tokens = []
        try:
            controls.display_updater.clear_all()
            controls.display_updater.update()
            controls.is_enabled = False
        except Exception:
            pass
        try:
            media_player.close()
        except Exception:
            pass

    def _wire_signals(self) -> None:
        self._player.state_changed.connect(self._on_state_changed)
        self._player.position_changed.connect(self._on_position_changed)
        self._player.duration_changed.connect(self._on_duration_changed)
        self._player.speed_changed.connect(self._on_speed_changed)
        self._queue.current_changed.connect(self._on_current_changed)
        self._queue.rowsInserted.connect(self._on_queue_changed)
        self._queue.rowsRemoved.connect(self._on_queue_changed)
        self._queue.modelReset.connect(self._on_queue_changed)
        self._queue.modes_changed.connect(self._on_modes_changed)
        from .ui import art_cache
        art_cache.cache().image_loaded.connect(self._on_art_loaded)

    # ---------- SMTC's threads: emit and leave ----------

    def _from_button(self, _sender, args) -> None:
        self._pressed.emit(int(args.button))

    def _from_seek(self, _sender, args) -> None:
        self._seek_asked.emit(args.requested_playback_position.total_seconds())

    def _from_rate(self, _sender, args) -> None:
        self._rate_asked.emit(float(args.requested_playback_rate))

    def _from_shuffle(self, _sender, args) -> None:
        self._shuffle_asked.emit(bool(args.requested_shuffle_enabled))

    def _from_repeat(self, _sender, args) -> None:
        self._repeat_asked.emit(int(args.requested_auto_repeat_mode))

    # ---------- what Windows asked for ----------

    def _on_pressed(self, button: int) -> None:
        if self._rt is None:
            return
        b = self._rt.Button
        if button == int(b.PLAY):
            self._player.play()
        elif button == int(b.PAUSE):
            self._player.pause()
        elif button == int(b.STOP):
            self._player.stop()
        elif button == int(b.NEXT):
            self._window._on_next_clicked()
        elif button == int(b.PREVIOUS):
            self._window._on_prev_clicked()

    def _on_seek_asked(self, seconds: float) -> None:
        if self._track is None:
            return
        target = max(0.0, float(seconds))
        self._player.seek(target)
        self._position = target
        self._send_timeline()

    def _on_rate_asked(self, value: float) -> None:
        """Same rules as MPRIS's Rate: zero or less pauses, the rest is
        clamped to what the speed control allows and goes through it."""
        if value <= 0.0:
            self._player.pause()
            return
        rate = max(SPEED_MIN, min(SPEED_MAX, value))
        button = getattr(self._window, "speed_btn", None)
        try:
            if button is None:
                raise AttributeError
            button.set_speed(rate)
        except (AttributeError, RuntimeError):
            self._player.set_speed(rate)
        self._on_speed_changed(getattr(self._player, "speed", rate) or rate)

    def _on_shuffle_asked(self, on: bool) -> None:
        self._queue.set_shuffle(bool(on))

    def _on_repeat_asked(self, mode: int) -> None:
        if self._rt is None:
            return
        from .queue import RepeatMode
        r = self._rt.Repeat
        wanted = {int(r.NONE): RepeatMode.OFF, int(r.LIST): RepeatMode.ALL,
                  int(r.TRACK): RepeatMode.ONE}.get(mode)
        if wanted is not None:
            self._queue.set_repeat(wanted)

    # ---------- what tide tells Windows ----------

    def _set(self, name: str, value) -> None:
        """One property on the controls. A dead SMTC must never reach
        playback, so every write is guarded."""
        if self._controls is None:
            return
        try:
            setattr(self._controls, name, value)
        except Exception:
            pass

    def _on_current_changed(self, track) -> None:
        self._track = track
        self._duration = 0.0
        self._position = 0.0
        self._art = ""
        self._send_display()
        self._on_queue_changed()
        self._send_timeline()

    def _send_display(self) -> None:
        controls, rt = self._controls, self._rt
        if controls is None or rt is None:
            return
        track = self._track
        try:
            updater = controls.display_updater
            if track is None:
                updater.clear_all()
                updater.update()
                return
            updater.type = rt.Type.MUSIC
            music = updater.music_properties
            music.title = track.title or ""
            music.artist = track.artists or ""
            music.album_title = track.album or ""
            art = art_address(getattr(track, "thumbnail", "") or "")
            if art and art != self._art:
                updater.thumbnail = rt.StreamReference.create_from_uri(rt.Uri(art))
            self._art = art
            updater.update()
        except Exception:
            pass

    def _on_art_loaded(self, url: str, _image) -> None:
        # one of tide's own cover names has no address until it's on disk
        track = self._track
        if (track is not None and url == getattr(track, "thumbnail", None)
                and art_refs.is_ref(url) and not self._art):
            self._send_display()

    def _on_state_changed(self, state) -> None:
        if self._rt is None:
            return
        from .player import PlayState
        s = self._rt.Status
        status = {
            PlayState.PLAYING: s.PLAYING,
            PlayState.PAUSED: s.PAUSED,
            PlayState.LOADING: s.PLAYING,
            PlayState.IDLE: s.STOPPED,
        }.get(state, s.STOPPED)
        if self._track is None:
            status = s.CLOSED
        self._playing = state == PlayState.PLAYING
        self._set("playback_status", status)
        self._send_timeline()

    def _on_duration_changed(self, seconds: float) -> None:
        if abs(seconds - self._duration) < 0.01:
            return
        self._duration = max(0.0, float(seconds))
        self._send_timeline()

    def _on_position_changed(self, seconds: float) -> None:
        self._position = max(0.0, float(seconds))
        now = time.monotonic()
        elapsed = now - self._sent_at
        expected = self._sent_position + (elapsed * self._rate() if self._playing else 0.0)
        if elapsed >= _TIMELINE_EVERY_S or abs(self._position - expected) > _SEEK_JUMP_S:
            self._send_timeline()

    def _send_timeline(self) -> None:
        controls, rt = self._controls, self._rt
        if controls is None or rt is None:
            return
        self._sent_at = time.monotonic()
        self._sent_position = self._position
        try:
            props = rt.Timeline()
            end = timedelta(seconds=self._duration)
            props.start_time = timedelta(0)
            props.min_seek_time = timedelta(0)
            props.end_time = end
            props.max_seek_time = end
            props.position = timedelta(seconds=min(self._position, self._duration)
                                       if self._duration > 0 else 0.0)
            controls.update_timeline_properties(props)
        except Exception:
            pass

    def _rate(self) -> float:
        try:
            return float(getattr(self._player, "speed", 1.0) or 1.0)
        except (TypeError, ValueError):
            return 1.0

    def _on_speed_changed(self, rate: float) -> None:
        self._set("playback_rate", float(rate))

    def _on_queue_changed(self, *_args) -> None:
        has_track = self._track is not None
        self._set("is_play_enabled", has_track)
        self._set("is_pause_enabled", has_track)
        self._set("is_stop_enabled", has_track)
        self._set("is_next_enabled",
                  bool(self._queue.can_advance() or self._queue.radio_enabled))
        self._set("is_previous_enabled", bool(self._queue.can_go_back()))

    def _on_modes_changed(self) -> None:
        if self._rt is None:
            return
        from .queue import RepeatMode
        r = self._rt.Repeat
        self._set("shuffle_enabled", bool(self._queue.shuffle_enabled))
        self._set("auto_repeat_mode", {
            RepeatMode.OFF: r.NONE, RepeatMode.ALL: r.LIST, RepeatMode.ONE: r.TRACK,
        }.get(self._queue.repeat_mode, r.NONE))
        self._on_queue_changed()


# ---------- fallback: the media keys as plain hotkeys ----------

_WM_HOTKEY = 0x0312
_MOD_NOREPEAT = 0x4000
# virtual-key codes of the four media keys, and the id each registers under
_MEDIA_KEYS = {
    0xB3: "play_pause",
    0xB0: "next",
    0xB1: "previous",
    0xB2: "stop",
}
_HOTKEY_BASE = 0x7D00       # ids from here up; anything in 0..0xBFFF is ours to pick


class MediaKeyHotkeys(QAbstractNativeEventFilter):
    """Media keys without SMTC: each one registered with RegisterHotKey,
    its WM_HOTKEY picked out of the GUI thread's message queue. No
    overlay and no cover this way, but the keys work.

    A key another program already holds can't be registered; that one is
    skipped."""

    def __init__(self, player, window, *, user32=None) -> None:
        super().__init__()
        self._player = player
        self._window = window
        self._user32 = user32
        self._ids: dict[int, str] = {}

    def start(self) -> bool:
        if self._user32 is None:
            try:
                import ctypes
                self._user32 = ctypes.windll.user32
            except (AttributeError, OSError):
                return False
        for offset, (vk, action) in enumerate(_MEDIA_KEYS.items()):
            ident = _HOTKEY_BASE + offset
            try:
                if self._user32.RegisterHotKey(None, ident, _MOD_NOREPEAT, vk):
                    self._ids[ident] = action
            except Exception:
                pass
        if not self._ids:
            return False
        app = QCoreApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self)
        return True

    def stop(self) -> None:
        app = QCoreApplication.instance()
        if app is not None and self._ids:
            app.removeNativeEventFilter(self)
        for ident in list(self._ids):
            try:
                self._user32.UnregisterHotKey(None, ident)
            except Exception:
                pass
        self._ids.clear()

    def nativeEventFilter(self, event_type, message):  # noqa: N802 - Qt's name
        if self._ids and bytes(event_type) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            try:
                import ctypes
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == _WM_HOTKEY:
                    return self.handle(int(msg.wParam)), 0
            except Exception:
                pass
        return False, 0

    def handle(self, ident: int) -> bool:
        """Run the action a hotkey id stands for. True if it was ours."""
        action = self._ids.get(ident)
        if action is None:
            return False
        if action == "play_pause":
            self._player.toggle()
        elif action == "next":
            self._window._on_next_clicked()
        elif action == "previous":
            self._window._on_prev_clicked()
        elif action == "stop":
            self._player.stop()
        return True


def start_media_controls(player, queue, window):
    """SMTC if this Windows has it, the hotkeys if not, None if neither
    took. Whatever comes back has ``stop()``, like MprisService."""
    service = SmtcService(player, queue, window, parent=window)
    if service.start():
        return service
    # let go of here, not with deleteLater: it can hold the last reference
    # to its own parent, which then dies in the middle of its destructor
    service.setParent(None)
    keys = MediaKeyHotkeys(player, window)
    if keys.start():
        return keys
    return None
