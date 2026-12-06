"""Mac media controls: what mpris.py is on Linux and smtc.py on Windows.

macOS has one "now playing" app at a time. It gets the keyboard's media
keys (F7 to F9), AirPods' and headphones' buttons, and the Now Playing
item in Control Center and the menu bar, which shows the song, artist,
album, cover and position. tide tells ``MPNowPlayingInfoCenter`` what's
playing and takes play/pause/next/previous/stop, seeking, shuffle and
repeat back from ``MPRemoteCommandCenter``. The bindings are pyobjc's
MediaPlayer framework.

What MPRIS has and this doesn't: volume, raise and quit.

libmpv keeps out of this on its own: its libmpv profile turns its media
keys off (``input-media-keys=no``), so the commands only reach tide.

macOS calls the handlers on the main thread, which is Qt's GUI thread
here, but every handler only emits a signal all the same, so nothing
of tide runs inside a Cocoa callback.
"""
from __future__ import annotations

import sys
import time
from types import SimpleNamespace

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, Signal

# How often the position is re-sent while a song plays. macOS moves the
# Now Playing bar by itself from the elapsed time and the rate, so this
# only corrects drift.
_POSITION_EVERY_S = 5.0
_SEEK_JUMP_S = 1.5

# MPRemoteCommandHandlerStatus
_SUCCESS, _NO_CONTENT = 0, 100
# MPNowPlayingPlaybackState
_UNKNOWN, _PLAYING, _PAUSED, _STOPPED = 0, 1, 2, 3
# MPShuffleType and MPRepeatType
_SHUFFLE_OFF = 0
_REPEAT_OFF, _REPEAT_ONE, _REPEAT_ALL = 0, 1, 2
_MEDIA_TYPE_AUDIO = 1


def _framework() -> SimpleNamespace:
    """The framework and its two shared objects, imported on demand (Mac only)."""
    import MediaPlayer as mp
    return SimpleNamespace(
        mp=mp,
        info=mp.MPNowPlayingInfoCenter.defaultCenter(),
        remote=mp.MPRemoteCommandCenter.sharedCommandCenter(),
    )


def png_bytes(image) -> bytes:
    """A QImage as PNG bytes, or b"" for none."""
    if image is None or image.isNull():
        return b""
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    image.save(buf, "PNG")
    buf.close()
    return bytes(data.data())


class MacMediaService(QObject):
    """Keeps macOS's Now Playing in step with the player and queue."""

    _command = Signal(str)
    _seek_asked = Signal(float)
    _shuffle_asked = Signal(int)
    _repeat_asked = Signal(int)

    def __init__(self, player, queue, window, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._player = player
        self._queue = queue
        self._window = window
        self._fw: SimpleNamespace | None = None
        self._targets: list[tuple[object, object]] = []
        self._track = None
        self._duration = 0.0
        self._position = 0.0
        self._playing = False
        self._sent_at = 0.0
        self._sent_position = 0.0
        self._art_url = ""
        self._artwork = None        # MPMediaItemArtwork for the current cover
        self._art_handler = None    # kept alive while macOS may call it
        self._command.connect(self._on_command)
        self._seek_asked.connect(self._on_seek_asked)
        self._shuffle_asked.connect(self._on_shuffle_asked)
        self._repeat_asked.connect(self._on_repeat_asked)

    # ---------- lifecycle ----------

    def start(self) -> bool:
        try:
            fw = _framework()
            remote = fw.remote
            simple = {
                "toggle": remote.togglePlayPauseCommand(),
                "play": remote.playCommand(),
                "pause": remote.pauseCommand(),
                "stop": remote.stopCommand(),
                "next": remote.nextTrackCommand(),
                "previous": remote.previousTrackCommand(),
            }
            for name, command in simple.items():
                command.setEnabled_(True)
                self._targets.append((command, command.addTargetWithHandler_(
                    self._handler(lambda _event, n=name: self._command.emit(n)))))
            seek = remote.changePlaybackPositionCommand()
            seek.setEnabled_(True)
            self._targets.append((seek, seek.addTargetWithHandler_(self._handler(
                lambda event: self._seek_asked.emit(float(event.positionTime()))))))
            shuffle = remote.changeShuffleModeCommand()
            shuffle.setEnabled_(True)
            self._targets.append((shuffle, shuffle.addTargetWithHandler_(self._handler(
                lambda event: self._shuffle_asked.emit(int(event.shuffleType()))))))
            repeat = remote.changeRepeatModeCommand()
            repeat.setEnabled_(True)
            self._targets.append((repeat, repeat.addTargetWithHandler_(self._handler(
                lambda event: self._repeat_asked.emit(int(event.repeatType()))))))
        except Exception as exc:  # noqa: BLE001 - any failure means "no media controls"
            print(f"tide: no system media controls ({exc!r})", file=sys.stderr)
            self._remove_targets()
            return False
        self._fw = fw
        self._wire_signals()
        self._on_current_changed(self._queue.current)
        self._on_state_changed(self._player.state)
        self._on_modes_changed()
        return True

    def stop(self) -> None:
        fw, self._fw = self._fw, None
        self._remove_targets()
        if fw is None:
            return
        try:
            fw.info.setNowPlayingInfo_(None)
            fw.info.setPlaybackState_(_STOPPED)
        except Exception:
            pass

    def _remove_targets(self) -> None:
        for command, target in self._targets:
            try:
                command.removeTarget_(target)
            except Exception:
                pass
        self._targets = []

    def _handler(self, act):
        """A command handler: do ``act(event)``, tell macOS it worked."""
        def handle(event):
            try:
                act(event)
            except Exception:
                return _NO_CONTENT
            return _SUCCESS
        return handle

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

    # ---------- what macOS asked for ----------

    def _on_command(self, name: str) -> None:
        if name == "toggle":
            self._player.toggle()
        elif name == "play":
            self._player.play()
        elif name == "pause":
            self._player.pause()
        elif name == "stop":
            self._player.stop()
        elif name == "next":
            self._window._on_next_clicked()
        elif name == "previous":
            self._window._on_prev_clicked()

    def _on_seek_asked(self, seconds: float) -> None:
        if self._track is None:
            return
        target = max(0.0, float(seconds))
        self._player.seek(target)
        self._position = target
        self._send_info()

    def _on_shuffle_asked(self, kind: int) -> None:
        self._queue.set_shuffle(kind != _SHUFFLE_OFF)

    def _on_repeat_asked(self, kind: int) -> None:
        from .queue import RepeatMode
        wanted = {_REPEAT_OFF: RepeatMode.OFF, _REPEAT_ALL: RepeatMode.ALL,
                  _REPEAT_ONE: RepeatMode.ONE}.get(kind)
        if wanted is not None:
            self._queue.set_repeat(wanted)

    # ---------- what tide tells macOS ----------

    def _on_current_changed(self, track) -> None:
        self._track = track
        self._duration = 0.0
        self._position = 0.0
        self._art_url = ""
        self._artwork = self._art_handler = None
        self._send_info()
        self._on_queue_changed()
        self._request_art()

    def _request_art(self) -> None:
        track = self._track
        url = (getattr(track, "thumbnail", "") or "") if track is not None else ""
        if not url:
            return
        from .ui import art_cache
        image = art_cache.cache().request(url, lambda img, u=url: self._on_art(u, img))
        if image is not None:
            self._on_art(url, image)

    def _on_art(self, url: str, image) -> None:
        track = self._track
        if self._fw is None or track is None or url != getattr(track, "thumbnail", None):
            return
        if url == self._art_url:
            return
        raw = png_bytes(image)
        if not raw:
            return
        try:
            from AppKit import NSImage
            from Foundation import NSData, NSMakeSize
            ns_image = NSImage.alloc().initWithData_(NSData.dataWithBytes_length_(raw, len(raw)))
            if ns_image is None:
                return
            size = ns_image.size()

            def give(_size, img=ns_image):
                return img

            self._art_handler = give
            self._artwork = self._fw.mp.MPMediaItemArtwork.alloc() \
                .initWithBoundsSize_requestHandler_(NSMakeSize(size.width, size.height), give)
        except Exception:
            return
        self._art_url = url
        self._send_info()

    def _send_info(self) -> None:
        fw = self._fw
        if fw is None:
            return
        self._sent_at = time.monotonic()
        self._sent_position = self._position
        track = self._track
        try:
            if track is None:
                fw.info.setNowPlayingInfo_(None)
                return
            mp = fw.mp
            info = {
                mp.MPMediaItemPropertyTitle: track.title or "",
                mp.MPMediaItemPropertyArtist: track.artists or "",
                mp.MPMediaItemPropertyAlbumTitle: track.album or "",
                mp.MPNowPlayingInfoPropertyMediaType: _MEDIA_TYPE_AUDIO,
                mp.MPNowPlayingInfoPropertyElapsedPlaybackTime:
                    min(self._position, self._duration) if self._duration > 0 else self._position,
                mp.MPNowPlayingInfoPropertyPlaybackRate: self._rate() if self._playing else 0.0,
                mp.MPNowPlayingInfoPropertyDefaultPlaybackRate: 1.0,
            }
            if self._duration > 0:
                info[mp.MPMediaItemPropertyPlaybackDuration] = self._duration
            if self._artwork is not None:
                info[mp.MPMediaItemPropertyArtwork] = self._artwork
            fw.info.setNowPlayingInfo_(info)
        except Exception:
            pass

    def _on_state_changed(self, state) -> None:
        if self._fw is None:
            return
        from .player import PlayState
        value = {
            PlayState.PLAYING: _PLAYING,
            PlayState.PAUSED: _PAUSED,
            PlayState.LOADING: _PLAYING,
            PlayState.IDLE: _STOPPED,
        }.get(state, _UNKNOWN)
        if self._track is None:
            value = _STOPPED
        self._playing = state == PlayState.PLAYING
        try:
            self._fw.info.setPlaybackState_(value)
        except Exception:
            pass
        self._send_info()

    def _on_duration_changed(self, seconds: float) -> None:
        if abs(seconds - self._duration) < 0.01:
            return
        self._duration = max(0.0, float(seconds))
        self._send_info()

    def _on_position_changed(self, seconds: float) -> None:
        self._position = max(0.0, float(seconds))
        now = time.monotonic()
        elapsed = now - self._sent_at
        expected = self._sent_position + (elapsed * self._rate() if self._playing else 0.0)
        if elapsed >= _POSITION_EVERY_S or abs(self._position - expected) > _SEEK_JUMP_S:
            self._send_info()

    def _rate(self) -> float:
        try:
            return float(getattr(self._player, "speed", 1.0) or 1.0)
        except (TypeError, ValueError):
            return 1.0

    def _on_speed_changed(self, _rate: float) -> None:
        self._send_info()

    def _enable(self, name: str, on: bool) -> None:
        if self._fw is None:
            return
        try:
            getattr(self._fw.remote, name)().setEnabled_(bool(on))
        except Exception:
            pass

    def _on_queue_changed(self, *_args) -> None:
        self._enable("nextTrackCommand",
                     bool(self._queue.can_advance() or self._queue.radio_enabled))
        self._enable("previousTrackCommand", bool(self._queue.can_go_back()))

    def _on_modes_changed(self) -> None:
        fw = self._fw
        if fw is None:
            return
        from .queue import RepeatMode
        try:
            fw.remote.changeShuffleModeCommand().setCurrentShuffleType_(
                1 if self._queue.shuffle_enabled else _SHUFFLE_OFF)
            fw.remote.changeRepeatModeCommand().setCurrentRepeatType_({
                RepeatMode.OFF: _REPEAT_OFF, RepeatMode.ALL: _REPEAT_ALL,
                RepeatMode.ONE: _REPEAT_ONE,
            }.get(self._queue.repeat_mode, _REPEAT_OFF))
        except Exception:
            pass
        self._on_queue_changed()


def probe() -> str:
    """For the build's self test: the calls tide makes, once each, with
    nothing playing afterwards. Raises if pyobjc can't make one."""
    fw = _framework()
    command = fw.remote.playCommand()
    target = command.addTargetWithHandler_(lambda _event: _SUCCESS)
    command.removeTarget_(target)
    from AppKit import NSImage
    from Foundation import NSMakeSize
    image = NSImage.alloc().initWithSize_(NSMakeSize(8, 8))
    artwork = fw.mp.MPMediaItemArtwork.alloc().initWithBoundsSize_requestHandler_(
        NSMakeSize(8, 8), lambda _size: image)
    fw.info.setNowPlayingInfo_({fw.mp.MPMediaItemPropertyTitle: "tide self test",
                                fw.mp.MPMediaItemPropertyArtwork: artwork})
    fw.info.setPlaybackState_(_PAUSED)
    fw.info.setNowPlayingInfo_(None)
    fw.info.setPlaybackState_(_STOPPED)
    return "now playing and remote commands"


def start_media_controls(player, queue, window):
    """The Now Playing service, or None if macOS's MediaPlayer framework
    can't be had. Whatever comes back has ``stop()``, like MprisService."""
    service = MacMediaService(player, queue, window, parent=window)
    if service.start():
        return service
    # let go of here, not with deleteLater: it can hold the last reference
    # to its own parent, which then dies in the middle of its destructor
    service.setParent(None)
    return None
