"""Playback router: dispatch audio commands to whichever backend handles
the active track.

The router presents the same surface as `tide.player.Player` (load_url,
play, pause, toggle, seek, set_volume + signals) so existing window wiring
keeps compiling. Internally each registered backend's signals are wired to
the router's own, so position/duration/state events bubble up regardless of
which backend is active.

For v1.2.0 only `MpvBackend` is registered. The structure is in place for
v1.2.1 (LibrespotBackend) and v1.2.2 (MusicKitBackend) without further
changes to call sites.
"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal, Slot

from .. import speed_law
from ..player import PlayState
from .base import PlaybackBackend
from .mpv_backend import MpvBackend


class PlaybackRouter(QObject):
    state_changed = Signal(object)
    position_changed = Signal(float)
    duration_changed = Signal(float)
    speed_changed = Signal(float)        # playback rate multiplier (1.0 = normal)
    ended = Signal()
    error = Signal(str)
    output_device_missing = Signal(str)  # saved device name; see Player

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._backends: dict[str, PlaybackBackend] = {}
        self._active: PlaybackBackend | None = None
        self._volume: int = 80
        # Playback speed (mpv `speed` property) + whether mpv's scaletempo
        # filter preserves pitch. Initialized to defaults; app startup pushes
        # the persisted values from Settings after construction.
        self._speed: float = 1.0
        self._pitch_correction: bool = False
        # Pause / resume volume fade (mpv only; see Player.set_fade_on_pause).
        self._fade_on_pause: bool = True
        # Audio FX chain — the mpv `af` filter graph string. Empty means
        # the rack is off / bypassed. Cached so a backend registered
        # mid-session picks up the user's current chain.
        self._audio_filter_chain: str = ""
        # Where music plays ("" = system default); same late-registration rule.
        self._output_device: str = ""

    def register(self, backend: PlaybackBackend) -> None:
        slug = backend.slug
        if not slug:
            raise ValueError("backend missing slug")
        self._backends[slug] = backend
        backend.state_changed.connect(self._on_state)
        backend.position_changed.connect(self._on_position)
        backend.duration_changed.connect(self._on_duration)
        backend.ended.connect(self._on_ended)
        backend.error.connect(self._on_error)
        backend.output_device_missing.connect(self.output_device_missing)
        try:
            backend.set_volume(self._volume)
        except Exception:
            pass
        # Push the current speed + pitch policy so backends registered after
        # app startup (rare but possible — e.g. a hot-plugged source) match
        # the user's settings without a manual nudge.
        try:
            backend.set_speed(self._speed)
        except Exception:
            pass
        try:
            backend.set_pitch_correction(self._pitch_correction)
        except Exception:
            pass
        try:
            backend.set_fade_on_pause(self._fade_on_pause)
        except Exception:
            pass
        try:
            backend.set_audio_filter_chain(self._audio_filter_chain)
        except Exception:
            pass
        if self._output_device:
            try:
                backend.set_output_device(self._output_device)
            except Exception:
                pass
        # First registered backend becomes the implicit default (mpv).
        if self._active is None:
            self._active = backend

    def unregister(self, backend: PlaybackBackend) -> None:
        """take a backend away (its plugin stopped): stopped, shut down,
        and mpv takes over if it was the one playing."""
        slug = backend.slug
        if self._backends.get(slug) is not backend or slug == "mpv":
            return
        del self._backends[slug]
        for sig, slot in ((backend.state_changed, self._on_state),
                          (backend.position_changed, self._on_position),
                          (backend.duration_changed, self._on_duration),
                          (backend.ended, self._on_ended),
                          (backend.error, self._on_error),
                          (backend.output_device_missing, self.output_device_missing)):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        was_active = backend is self._active
        for fn in (backend.stop, backend.shutdown):
            try:
                fn()
            except Exception:
                pass
        if was_active:
            self._active = self._backends.get("mpv") or next(iter(self._backends.values()), None)
            self.state_changed.emit(PlayState.IDLE)

    def backend(self, slug: str) -> PlaybackBackend | None:
        return self._backends.get(slug)

    # ---------- Player-compatible surface ----------

    @Slot(str)
    def load_url(self, url: str) -> None:
        """Back-compat load. v1.1 code paths assume mpv + URL — keep working."""
        self._activate("mpv")
        backend = self._backends.get("mpv")
        if backend is None:
            self.error.emit("no mpv backend registered")
            return
        backend.load(url)

    def load_ref(self, ref) -> None:
        """Load a `StreamRef` — dispatches to the named backend."""
        backend = self._backends.get(ref.backend)
        if backend is None:
            self.error.emit(f"no backend for {ref.backend!r}")
            return
        self._activate(ref.backend)
        backend.load(ref.payload)

    @Slot()
    def play(self) -> None:
        if self._active is not None:
            self._active.play()

    @Slot()
    def pause(self) -> None:
        if self._active is not None:
            self._active.pause()

    @Slot()
    def toggle(self) -> None:
        if self._active is None:
            return
        st = self._active.state
        if st == PlayState.PLAYING:
            self._active.pause()
        elif st == PlayState.PAUSED:
            self._active.play()
        else:
            self._active.play()

    @Slot()
    def stop(self) -> None:
        if self._active is not None:
            self._active.stop()

    @Slot(float)
    def seek(self, seconds: float) -> None:
        if self._active is not None:
            self._active.seek(seconds)

    @Slot(int)
    def set_volume(self, percent: int) -> None:
        self._volume = max(0, min(100, percent))
        for b in self._backends.values():
            try:
                b.set_volume(self._volume)
            except Exception:
                pass

    @Slot(float)
    def set_speed(self, value: float) -> None:
        """Apply to every backend so a speed-change made before a backend
        becomes active still takes effect when it does. Backends that don't
        support speed simply no-op."""
        rate = speed_law.engine_clamp(value)
        changed = rate != self._speed
        self._speed = rate
        for b in self._backends.values():
            try:
                b.set_speed(self._speed)
            except Exception:
                pass
        # Notify listeners (Discord Rich Presence) so wall-clock progress math
        # can rescale — the router is the authoritative speed store.
        if changed:
            self.speed_changed.emit(self._speed)

    @Slot(bool)
    def set_pitch_correction(self, enabled: bool) -> None:
        self._pitch_correction = bool(enabled)
        for b in self._backends.values():
            try:
                b.set_pitch_correction(self._pitch_correction)
            except Exception:
                pass

    @Slot(bool)
    def set_fade_on_pause(self, enabled: bool) -> None:
        self._fade_on_pause = bool(enabled)
        for b in self._backends.values():
            try:
                b.set_fade_on_pause(self._fade_on_pause)
            except Exception:
                pass

    @Slot(str)
    def set_audio_filter_chain(self, chain: str) -> None:
        """Cache + fan out the audio FX filter chain to every backend.
        Backends that don't own audio rendering (librespot, MusicKit)
        no-op via the base-class default."""
        self._audio_filter_chain = chain or ""
        for b in self._backends.values():
            try:
                b.set_audio_filter_chain(self._audio_filter_chain)
            except Exception:
                pass

    def set_output_device(self, name: str) -> bool:
        """Cache + fan out the output device. True when the wanted device
        is in use (or none was asked for)."""
        self._output_device = str(name or "")
        ok = True
        for b in self._backends.values():
            try:
                ok = bool(b.set_output_device(self._output_device)) and ok
            except Exception:
                pass
        return ok

    def list_output_devices(self) -> list[tuple[str, str]]:
        """(name, description) rows from the first backend that has any."""
        for b in self._backends.values():
            try:
                rows = list(b.list_output_devices())
            except Exception:
                continue
            if rows:
                return rows
        return []

    def shutdown(self) -> None:
        for b in self._backends.values():
            try:
                b.shutdown()
            except Exception:
                pass

    # ---------- introspection ----------

    @property
    def state(self) -> PlayState:
        return self._active.state if self._active is not None else PlayState.IDLE

    @property
    def duration(self) -> float:
        return self._active.duration if self._active is not None else 0.0

    @property
    def speed(self) -> float:
        return self._speed

    @property
    def active_slug(self) -> str:
        for slug, b in self._backends.items():
            if b is self._active:
                return slug
        return ""

    def active_supports_speed(self) -> bool:
        """Whether the ACTIVE backend honors ``set_speed``. True when no
        backend is active yet (mpv registers first and supports it) — the
        UI greys the speed control only on a positive "can't"."""
        if self._active is None:
            return True
        return bool(getattr(self._active, "supports_speed", True))

    def capture_suspect_window(self) -> float:
        if self._active is None:
            return 0.0
        return float(self._active.capture_suspect_window())

    # ---------- internals ----------

    def _activate(self, slug: str) -> None:
        new = self._backends.get(slug)
        if new is None or new is self._active:
            return
        # Pause whoever was playing so we don't get double audio when the
        # other backend keeps streaming silently.
        if self._active is not None:
            try:
                self._active.stop()
            except Exception:
                pass
        self._active = new

    def _on_state(self, st) -> None:
        if self.sender() is self._active:
            self.state_changed.emit(st)

    def _on_position(self, secs: float) -> None:
        if self.sender() is self._active:
            self.position_changed.emit(secs)

    def _on_duration(self, secs: float) -> None:
        if self.sender() is self._active:
            self.duration_changed.emit(secs)

    def _on_ended(self) -> None:
        if self.sender() is self._active:
            self.ended.emit()

    def _on_error(self, msg: str) -> None:
        if self.sender() is self._active:
            self.error.emit(msg)


__all__ = ["MpvBackend", "PlaybackBackend", "PlaybackRouter"]
