"""Headless mpv wrapper exposing Qt signals.

mpv's callbacks fire on its own threads; we marshal everything to the GUI
thread via QueuedConnection-friendly Signals so widgets can bind directly.
"""
from __future__ import annotations

import locale
import re
from enum import Enum

import mpv
from PySide6.QtCore import QObject, QTimer, Signal, Slot

from . import speed_law

# Pause / resume fade: the mpv volume ramps over _FADE_MS in steps of
# _FADE_TICK_MS, on the GUI thread (see Player._fade_tick).
_FADE_MS = 250
_FADE_TICK_MS = 16
_FADE_STEPS = round(_FADE_MS / _FADE_TICK_MS)


# Schemes we hand to libmpv. Legit inputs are remote CDN streams (http/https)
# and local files (a bare filesystem path, or file://). Everything else —
# notably mpv's own meta-protocols like edl://, lavfi://, memory://, av://,
# hex://, null:// — is rejected: a compromised/hostile source (or a stream
# extractor) could return one to make mpv read/compose local files or open
# unexpected devices. A bare path (no scheme) is allowed as a local file.
_ALLOWED_MEDIA_SCHEMES = frozenset({"http", "https", "file"})
_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.\-]*)://")


def _is_safe_media_target(target: str) -> bool:
    if not target:
        return False
    m = _SCHEME_RE.match(target)
    if m is None:
        return True  # no scheme → treated by mpv as a local file path
    return m.group(1).lower() in _ALLOWED_MEDIA_SCHEMES


def _force_c_numeric_locale() -> None:
    """mpv aborts if LC_NUMERIC is non-C. Qt and ytmusicapi both reset it,
    so we defensively re-pin it right before constructing libmpv."""
    try:
        locale.setlocale(locale.LC_NUMERIC, "C")
    except locale.Error:
        pass


# mpv's name for "whatever the system default is".
_AUTO_DEVICE = "auto"


class PlayState(str, Enum):
    IDLE = "idle"
    LOADING = "loading"
    PLAYING = "playing"
    PAUSED = "paused"


class Player(QObject):
    state_changed = Signal(PlayState)
    position_changed = Signal(float)     # seconds
    duration_changed = Signal(float)     # seconds
    speed_changed = Signal(float)        # playback rate multiplier (1.0 = normal)
    ended = Signal()
    error = Signal(str)
    # The saved output device isn't there (unplugged); music plays on the
    # system default until it comes back. Fires once per disappearance.
    output_device_missing = Signal(str)
    # mpv's own thread tells us the device list changed; handled on ours.
    _devices_changed = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        _force_c_numeric_locale()
        self._state = PlayState.IDLE
        self._duration = 0.0
        self._speed = 1.0
        # Volume is held in two parts. `_volume` is the user's number (settings
        # and the slider) and the fade never writes it. `_fade_level` is the
        # fade's own 0..1 multiplier; mpv gets volume * level.
        self._volume = 100
        self._fade_level = 1.0
        self._fade_dir = 0          # 0 idle, -1 ramping down, +1 ramping up
        self._fade_from = 1.0
        self._fade_step = 0
        self._fade_on_pause = True
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(_FADE_TICK_MS)
        self._fade_timer.timeout.connect(self._fade_tick)
        # The wanted output device ("" = system default) and what mpv was
        # last told, so a re-check only touches mpv when something moved.
        self._output_device = ""
        self._applied_device: str | None = None
        self._device_missing_told = False
        # Cache + readahead tuned for "tide stays smooth when you skip
        # mid-song". mpv plays as soon as the demuxer has its first
        # packet, so the perceived latency is dominated by network round
        # trips. `cache_secs=20` keeps ~20s ahead in memory so seeking
        # within that window costs nothing; `demuxer_readahead_secs=10`
        # makes the demuxer pull aggressively rather than the default 1s
        # trickle; `demuxer_max_bytes` is bumped to 150MB so high-bitrate
        # FLACs / long mixes don't churn the cache. The back buffer (mpv
        # keeps everything already played, 50MB by default) is capped
        # low: a backward seek past it re-reads, which is rare and cheap
        # next to holding a whole hour-long mix in memory.
        self._mpv = mpv.MPV(
            ytdl=False,
            video=False,
            audio_display=False,
            vid="no",
            input_default_bindings=False,
            input_vo_keyboard=False,
            cache="yes",
            cache_secs="20",
            demuxer_readahead_secs="10",
            demuxer_max_bytes=str(150 * 1024 * 1024),
            demuxer_max_back_bytes=str(12 * 1024 * 1024),
            audio_buffer="0.1",
            audio_client_name="tide",
        )

        # property observers — mpv calls these on its own thread
        @self._mpv.property_observer("time-pos")
        def _on_time(_name, value):
            if value is not None:
                self.position_changed.emit(float(value))

        @self._mpv.property_observer("duration")
        def _on_dur(_name, value):
            if value is not None and value != self._duration:
                self._duration = float(value)
                self.duration_changed.emit(self._duration)

        @self._mpv.property_observer("pause")
        def _on_pause(_name, value):
            if self._state in (PlayState.PLAYING, PlayState.PAUSED):
                new = PlayState.PAUSED if value else PlayState.PLAYING
                self._set_state(new)

        @self._mpv.property_observer("core-idle")
        def _on_idle(_name, value):
            # core-idle goes False when actually playing audio
            if self._state == PlayState.LOADING and value is False:
                self._set_state(PlayState.PLAYING)

        @self._mpv.property_observer("audio-device-list")
        def _on_devices(_name, _value):
            # a headset (un)plugged; only matters while one is chosen
            if self._output_device:
                self._devices_changed.emit()

        self._devices_changed.connect(self._reconcile_output_device)

        # MpvEventEndFile reasons: EOF=0, RESTARTED=1, ABORTED=2, QUIT=3, ERROR=4, REDIRECT=5
        _END_EOF = mpv.MpvEventEndFile.EOF
        _END_ERROR = mpv.MpvEventEndFile.ERROR

        @self._mpv.event_callback("end-file")
        def _on_end(event):
            reason = None
            try:
                reason = int(event.data.reason)
            except Exception:
                pass
            if reason == _END_EOF:
                self._set_state(PlayState.IDLE)
                self.ended.emit()
            elif reason == _END_ERROR:
                self._set_state(PlayState.IDLE)
                self.error.emit("playback error")
            # Other reasons (RESTARTED, ABORTED, QUIT, REDIRECT) are bookkeeping
            # noise from loadfile-replace or shutdown — don't signal end-of-track.

    # ---------- public api ----------

    @Slot(str)
    def load_url(self, url: str) -> None:
        # Reject mpv meta-protocols / unexpected schemes before they reach
        # libmpv. Only http(s), file://, and bare local paths are valid media
        # targets; anything else is a hostile-source SSRF/local-read attempt.
        if not _is_safe_media_target(url):
            self._set_state(PlayState.IDLE)
            self.error.emit("unsupported stream url")
            return
        if self._fade_dir:
            self._settle_fade(pause=False)
        self._duration = 0.0
        if self._output_device:
            # the chosen device may have come or gone since the last song
            self._reconcile_output_device()
        self._set_state(PlayState.LOADING)
        # Use the high-level helper — mpv >=0.38 needs 4 positional args
        # (filename, mode, index, options) which python-mpv handles internally.
        self._mpv.loadfile(url, mode="replace")
        self._mpv["pause"] = False

    @Slot()
    def play(self) -> None:
        if self._state == PlayState.PAUSED:
            if self._fade_dir < 0:
                # Still audible: turn the fade-out round from where it is.
                self._set_state(PlayState.PLAYING)
                self._start_fade(1)
            elif not self._fade_allowed():
                self._mpv["pause"] = False
            else:
                # Silence first, then unpause, then ramp up.
                self._fade_level = 0.0
                self._apply_volume()
                self._mpv["pause"] = False
                self._set_state(PlayState.PLAYING)
                self._start_fade(1)

    @Slot()
    def pause(self) -> None:
        if self._state == PlayState.PLAYING:
            if not self._fade_allowed():
                # A fade-in still running (motion was switched off under it)
                # is dropped first, so the ramp can't fight the pause.
                if self._fade_dir:
                    self._settle_fade(pause=False)
                self._mpv["pause"] = True
            else:
                # PAUSED now, so the transport and toggle agree with the
                # request; mpv pauses once the ramp reaches silence.
                self._set_state(PlayState.PAUSED)
                self._start_fade(-1)

    @Slot()
    def toggle(self) -> None:
        if self._state == PlayState.PLAYING:
            self.pause()
        elif self._state == PlayState.PAUSED:
            self.play()

    @Slot()
    def stop(self) -> None:
        if self._fade_dir:
            self._settle_fade(pause=False)
        self._mpv.command("stop")
        self._set_state(PlayState.IDLE)

    @Slot(float)
    def seek(self, seconds: float) -> None:
        if self._fade_dir:
            self._settle_fade(pause=True)
        try:
            self._mpv.command("seek", str(seconds), "absolute")
        except Exception:
            pass

    @Slot(int)
    def set_volume(self, percent: int) -> None:
        self._volume = max(0, min(100, percent))
        if self._fade_dir:
            # The slider wins over a running fade; a fade-out still pauses.
            self._settle_fade(pause=True)
        else:
            self._apply_volume()

    @Slot(bool)
    def set_fade_on_pause(self, enabled: bool) -> None:
        """Whether pause / resume ramp the volume instead of cutting."""
        self._fade_on_pause = bool(enabled)

    @Slot(float)
    def set_speed(self, value: float) -> None:
        """Change playback speed. With pitch-correction disabled (the
        default for tide's slowed/sped aesthetic), this also shifts pitch.
        Clamped to speed_law's engine range (0.25–4.0) — mpv accepts wider
        but anything outside this is unintelligible."""
        rate = speed_law.engine_clamp(value)
        try:
            self._mpv["speed"] = rate
        except Exception:
            return
        # Publish the effective rate so listeners (e.g. Discord Rich Presence)
        # can rescale their wall-clock progress math — a 0.5x song really
        # takes twice as long, so a naive start+duration end timestamp drifts.
        if rate != self._speed:
            self._speed = rate
            self.speed_changed.emit(rate)

    @Slot(bool)
    def set_pitch_correction(self, enabled: bool) -> None:
        """Toggle mpv's scaletempo audio filter. When False (the default),
        speed changes shift pitch — the 'slowed + reverb' / 'nightcore' look.
        When True, pitch is preserved (utility mode for audiobooks etc.)."""
        try:
            self._mpv["audio-pitch-correction"] = bool(enabled)
        except Exception:
            pass

    @Slot(str)
    def set_audio_filter_chain(self, chain: str) -> bool:
        """Push a comma-separated ffmpeg filter chain into mpv's user
        ``af`` slot. mpv layers its internal scaletempo + volume around
        this chain, so speed + EQ + reverb + loudness all compose.

        Returns True on success, False if mpv rejected the chain (e.g. a
        typo in a filter name). On rejection the previous chain is left
        intact and a stderr line surfaces what mpv said.
        """
        try:
            self._mpv["af"] = chain or ""
            return True
        except Exception as exc:
            # The previous chain is still active because mpv only swaps
            # on successful parse. Tell the caller so the UI can revert.
            try:
                import sys
                print(f"tide: af parse rejected: {exc}", file=sys.stderr)
            except Exception:
                pass
            return False

    def audio_devices(self) -> list[tuple[str, str]]:
        """Output devices mpv can open right now, as (name, description).
        The names are mpv's own and go back to it untouched on every
        platform; "auto" (mpv's pick) is left out, the caller offers the
        system default itself. Empty when mpv can't enumerate."""
        try:
            rows = list(self._mpv.audio_device_list or [])
        except Exception:
            return []
        out: list[tuple[str, str]] = []
        for row in rows:
            try:
                name = str(row.get("name") or "")
                desc = str(row.get("description") or "") or name
            except Exception:
                continue
            if name and name != _AUTO_DEVICE:
                out.append((name, desc))
        return out

    @Slot(str)
    def set_output_device(self, name: str) -> bool:
        """Play on ``name`` (an mpv device name), or on the system default
        for "". Takes effect on the running stream without restarting the
        song. A device that isn't there falls back to the default, and the
        choice is kept so it comes back with the device. Returns whether
        the wanted device is in use."""
        self._output_device = str(name or "").strip()
        self._device_missing_told = False
        return self._reconcile_output_device()

    @Slot()
    def _reconcile_output_device(self) -> bool:
        want = self._output_device
        present = True
        target = _AUTO_DEVICE
        if want:
            target = want
            devices = self.audio_devices()
            # an empty list means mpv couldn't enumerate, not that every
            # device is gone: try the wanted one and say nothing
            if devices and want not in {n for n, _d in devices}:
                present = False
                target = _AUTO_DEVICE
        if target != self._applied_device:
            try:
                self._mpv["audio-device"] = target
                self._applied_device = target
            except Exception:
                pass
        if present:
            self._device_missing_told = False
        elif not self._device_missing_told:
            self._device_missing_told = True
            self.output_device_missing.emit(want)
        return present

    def shutdown(self) -> None:
        if self._fade_dir:
            try:
                self._settle_fade(pause=False)
            except Exception:
                pass
        try:
            self._mpv.terminate()
        except Exception:
            pass

    # ---------- state ----------

    @property
    def state(self) -> PlayState:
        return self._state

    @property
    def duration(self) -> float:
        return self._duration

    @property
    def speed(self) -> float:
        return self._speed

    def _set_state(self, s: PlayState) -> None:
        if s != self._state:
            self._state = s
            self.state_changed.emit(s)

    # ---------- pause / resume fade ----------

    def _fade_allowed(self) -> bool:
        if not self._fade_on_pause:
            return False
        try:
            from .ui import motion
            return motion.intensity() != motion.Intensity.OFF
        except Exception:
            return True

    def _apply_volume(self) -> None:
        self._mpv["volume"] = int(round(self._volume * self._fade_level))

    def _start_fade(self, direction: int) -> None:
        self._fade_dir = direction
        self._fade_from = self._fade_level
        self._fade_step = 0
        self._fade_timer.start()

    def _fade_tick(self) -> None:
        if self._state not in (PlayState.PLAYING, PlayState.PAUSED):
            # The track ended or was torn down under the ramp.
            self._settle_fade(pause=False)
            return
        self._fade_step += 1
        if self._fade_step >= _FADE_STEPS:
            self._settle_fade(pause=True)
            return
        t = self._fade_step / _FADE_STEPS
        eased = t * t * (3 - 2 * t)
        target = 0.0 if self._fade_dir < 0 else 1.0
        self._fade_level = self._fade_from + (target - self._fade_from) * eased
        self._apply_volume()

    def _settle_fade(self, pause: bool) -> None:
        """Stop any running ramp and put mpv back on the user's number. A
        fade-out that is cut short still pauses when `pause` is set, since
        the user asked for that; a fade-in just stays playing."""
        self._fade_timer.stop()
        was_out = self._fade_dir < 0
        self._fade_dir = 0
        if was_out and pause:
            self._fade_level = 0.0
            self._apply_volume()
            self._mpv["pause"] = True
        self._fade_level = 1.0
        self._apply_volume()
