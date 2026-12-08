"""The plugin host: finds plugins, switches them on and off without a
restart, and hands each one its ``ctx``. design/plugins.md is the why.

Where plugins live (later roots override earlier ones, like themes):
what the store installed in ``<data>/plugins/installed/`` (store.py),
``/usr/share/tide/plugins/`` from packages, and ``~/.config/tide/plugins/``.
A store plugin is on once it's installed (uninstalling is how you switch
it off); anything else starts off until the user switches it on. tide 3
ships no plugins of its own.

A plugin's ``vendor/`` folder (python modules it carries in its zip) goes
first on ``sys.path`` while it runs and comes off when it stops, with
every module imported from it.

Undo by construction: each plugin connects to signals on its own relay
object, never to the player or queue directly. Switching it off deletes
the relay, so every connection goes with it even if the plugin's
``stop()`` forgot one.

Safe mode: before a plugin's ``start()`` the host writes its slug to a
stamp file and removes it afterwards. A stamp found at launch means that
start took the whole process down (a native crash), so that plugin is
switched off and the user told. ``tide --no-plugins`` skips them all.
"""
from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import logging
import os
import re
import sys
import threading
import time
import tomllib
import types
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PySide6.QtCore import QObject, QThread, Signal

from . import config, qthreads
from .plugin_api import (
    API_VERSION, SETTING_KINDS, USES, EffectInfo, ItemInfo, TrackInfo, item_info, shelf_item,
    track_info,
)

log = logging.getLogger("tide.plugins")

SYSTEM_DIR = Path("/usr/share/tide/plugins")
MODULE_ROOT = "tide_plugins"
# this many uncaught errors from one plugin inside the window switches it off
ERROR_LIMIT = 5
ERROR_WINDOW_S = 10.0
ERROR_LOG_BYTES = 256 * 1024   # a plugin's errors.log starts over past this

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ENTRY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$")


def plugin_roots() -> list[tuple[Path, str]]:
    return [(config.PLUGIN_STORE_DIR, "store"), (SYSTEM_DIR, "system"),
            (config.USER_PLUGINS_DIR, "yours")]


# ---------------------------------------------------------------------------
# manifests
# ---------------------------------------------------------------------------

class ManifestError(ValueError):
    pass


@dataclass(frozen=True)
class SettingDesc:
    key: str
    label: str
    kind: str
    default: object = None
    tooltip: str = ""
    choices: tuple[tuple[object, str], ...] | str | None = None
    advanced: bool = False
    secret: bool = False
    help_url: str = ""
    tab: str = "plugins"
    section: str = ""


@dataclass(frozen=True)
class Manifest:
    slug: str
    name: str
    description: str
    version: str
    api: int
    entry: str
    path: Path
    origin: str
    requires: tuple[str, ...] = ()
    uses: tuple[str, ...] = ()
    settings: tuple[SettingDesc, ...] = ()

    @property
    def ident(self) -> str:
        """the slug as a python identifier (module name)."""
        return self.slug.replace("-", "_")

    @property
    def vendor(self) -> Path:
        """python modules the plugin carries with it."""
        return self.path / "vendor"


def _choices(raw, key: str):
    if raw is None or isinstance(raw, str):
        return raw
    if not isinstance(raw, list) or not raw:
        raise ManifestError(f"setting {key}: choices must be a list or a function name")
    rows = []
    for item in raw:
        if isinstance(item, list) and len(item) == 2:
            rows.append((item[0], str(item[1])))
        elif isinstance(item, (str, int, float, bool)):
            rows.append((item, str(item)))
        else:
            raise ManifestError(f"setting {key}: each choice is a value or [value, label]")
    return tuple(rows)


def _type_ok(kind: str, value) -> bool:
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if kind == "action":
        return value is None
    return value is not None       # choice: any scalar, checked against rows


def _setting(raw: dict, plugin_name: str) -> SettingDesc:
    if not isinstance(raw, dict):
        raise ManifestError("each [[setting]] must be a table")
    key = raw.get("key")
    if not isinstance(key, str) or not _KEY_RE.match(key):
        raise ManifestError(f"setting key {key!r} must be lowercase letters, digits and _")
    kind = raw.get("kind")
    if kind not in SETTING_KINDS:
        raise ManifestError(f"setting {key}: kind must be one of {', '.join(SETTING_KINDS)}")
    label = raw.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ManifestError(f"setting {key}: needs a label")
    choices = _choices(raw.get("choices"), key)
    if kind == "choice" and choices is None:
        raise ManifestError(f"setting {key}: a choice needs choices")
    default = raw.get("default")
    if not _type_ok(kind, default):
        raise ManifestError(f"setting {key}: default {default!r} doesn't fit kind {kind}")
    if kind == "choice" and isinstance(choices, tuple) and default not in [v for v, _ in choices]:
        raise ManifestError(f"setting {key}: default {default!r} isn't one of its choices")
    return SettingDesc(
        key=key, label=label, kind=kind, default=default,
        tooltip=str(raw.get("tooltip", "")), choices=choices,
        advanced=bool(raw.get("advanced", False)), secret=bool(raw.get("secret", False)),
        help_url=str(raw.get("help_url", "")), tab=str(raw.get("tab", "plugins")),
        section=str(raw.get("section", plugin_name)),
    )


def parse_manifest(folder: Path, origin: str = "yours") -> Manifest:
    path = folder / "plugin.toml"
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ManifestError("no plugin.toml") from None
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ManifestError(f"plugin.toml doesn't parse: {exc}") from None
    meta = data.get("plugin")
    if not isinstance(meta, dict):
        raise ManifestError("plugin.toml needs a [plugin] table")
    slug = meta.get("slug") or folder.name
    if not isinstance(slug, str) or not _SLUG_RE.match(slug):
        raise ManifestError(f"slug {slug!r} must be lowercase letters, digits and -")
    for key in ("name", "description", "version", "entry"):
        if not isinstance(meta.get(key), str) or not meta[key].strip():
            raise ManifestError(f"[plugin] needs {key}")
    if not _ENTRY_RE.match(meta["entry"]):
        raise ManifestError(f"entry {meta['entry']!r} must look like module:Class")
    api = meta.get("api")
    if not isinstance(api, int) or isinstance(api, bool):
        raise ManifestError("[plugin] needs api = <number>")
    requires = meta.get("requires", [])
    uses = meta.get("uses", [])
    if not all(isinstance(r, str) for r in requires):
        raise ManifestError("requires is a list of module names")
    bad = [u for u in uses if u not in USES]
    if bad:
        raise ManifestError(f"uses: unknown {', '.join(map(str, bad))}")
    settings = tuple(_setting(raw, meta["name"]) for raw in data.get("setting", []))
    keys = [s.key for s in settings]
    if len(keys) != len(set(keys)):
        raise ManifestError("two settings share a key")
    return Manifest(
        slug=slug, name=meta["name"], description=meta["description"],
        version=meta["version"], api=api, entry=meta["entry"], path=folder.resolve(),
        origin=origin, requires=tuple(requires), uses=tuple(uses),
        settings=settings,
    )


@dataclass
class Discovered:
    manifests: dict[str, Manifest] = field(default_factory=dict)
    broken: list[tuple[Path, str]] = field(default_factory=list)
    # slug -> the origin a later root's plugin replaced
    overrides: dict[str, str] = field(default_factory=dict)


def discover(roots: list[tuple[Path, str]] | None = None) -> Discovered:
    out = Discovered()
    for base, origin in roots or plugin_roots():
        if not base.is_dir():
            continue
        for child in sorted(base.iterdir()):
            if not child.is_dir() or child.name.startswith(("_", ".")):
                continue
            try:
                m = parse_manifest(child, origin)
            except ManifestError as exc:
                log.warning("plugin folder %s skipped: %s", child, exc)
                out.broken.append((child, str(exc)))
                continue
            if m.slug in out.manifests:
                out.overrides[m.slug] = out.manifests[m.slug].origin
            out.manifests[m.slug] = m
    return out


# ---------------------------------------------------------------------------
# tiny toml writer (flat scalars and lists), for state and plugin settings
# ---------------------------------------------------------------------------

def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    s = str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{s}"'


def _write_private(path: Path, text: str) -> None:
    from .settings import _atomic_write
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except OSError:
        pass
    _atomic_write(path, text)
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _read_toml(path: Path) -> dict:
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return {}


# ---------------------------------------------------------------------------
# plugin settings
# ---------------------------------------------------------------------------

class PluginSettings:
    """One plugin's settings: only what its plugin.toml declares, stored in
    ``plugin-settings/<slug>.toml`` (0600). An undeclared key raises, so a
    plugin can't keep a setting the settings dialog doesn't show."""

    def __init__(self, manifest: Manifest, path: Path | None = None) -> None:
        self.manifest = manifest
        self.path = path or config.PLUGIN_SETTINGS_DIR / f"{manifest.slug}.toml"
        self._descs = {d.key: d for d in manifest.settings}
        self._values = {d.key: d.default for d in manifest.settings if d.kind != "action"}
        for key, value in _read_toml(self.path).items():
            d = self._descs.get(key)
            if d is not None and d.kind != "action" and self._valid(d, value):
                self._values[key] = value

    def _desc(self, key: str) -> SettingDesc:
        d = self._descs.get(key)
        if d is None:
            raise KeyError(f"plugin {self.manifest.slug} has no setting {key!r}; "
                           "declare it in plugin.toml")
        return d

    @staticmethod
    def _valid(d: SettingDesc, value) -> bool:
        if not _type_ok(d.kind, value):
            return False
        if d.kind == "choice" and isinstance(d.choices, tuple):
            return value in [v for v, _ in d.choices]
        return True

    def __getitem__(self, key: str):
        d = self._desc(key)
        if d.kind == "action":
            raise KeyError(f"{key} is an action, it has no value")
        return self._values[key]

    def desc(self, key: str) -> SettingDesc:
        return self._desc(key)

    def set(self, key: str, value, *, save: bool = True) -> bool:
        """store ``value``; True when it changed. raises on a bad value."""
        d = self._desc(key)
        if d.kind == "action" or not self._valid(d, value):
            raise ValueError(f"{key}: {value!r} doesn't fit a {d.kind} setting")
        if self._values.get(key) == value:
            return False
        self._values[key] = value
        if save:
            self.save()
        return True

    def values(self) -> dict:
        return dict(self._values)

    def save(self) -> None:
        lines = [f"{k} = {_toml_value(v)}" for k, v in self._values.items() if v is not None]
        _write_private(self.path, "\n".join(lines) + "\n")


# ---------------------------------------------------------------------------
# ctx
# ---------------------------------------------------------------------------

class _Relay(QObject):
    """this plugin's copy of tide's signals. deleting it disconnects the
    plugin from everything at once."""
    track_changed = Signal(object)       # TrackInfo | None
    state_changed = Signal(str)          # idle / loading / playing / paused
    position_changed = Signal(float)     # seconds
    duration_changed = Signal(float)
    speed_changed = Signal(float)
    ended = Signal()
    liked_changed = Signal(bool)
    queue_changed = Signal()
    modes_changed = Signal()             # shuffle, repeat or the queue's radio changed
    fx_changed = Signal()                # the sound or an effect changed
    lyrics_changed = Signal(object)      # (times, lines) or None
    pulse = Signal(float)                # the bass envelope, 0..1, ~60 a second
    lyric_words_changed = Signal()       # the sheet's word timing got better
    lyric_line_changed = Signal(object)  # str or None
    lyric_break_changed = Signal(object)  # (begin, end) or None
    theme_changed = Signal()
    settings_changed = Signal(object)    # set of keys
    source_switched = Signal(str, bool)  # a source panel switch: slug, on
    job_done = Signal(int, object, object)


class _Playback:
    def __init__(self, host: "PluginHost", relay: _Relay) -> None:
        self._h, self._r = host, relay
        self._backends: list = []

    def add_backend(self, backend) -> None:
        """a PlaybackBackend (tide.plugin_api) that plays what a source of
        this plugin hands out as StreamRef(backend=<its slug>). it goes when
        the plugin stops."""
        router = self._h.player
        if router is None or not hasattr(router, "register"):
            return
        if not getattr(backend, "slug", "") or backend.slug == "mpv":
            raise ValueError("a backend needs a slug of its own")
        current = router.backend(backend.slug) if hasattr(router, "backend") else None
        if current is not None and current not in self._backends:
            raise ValueError(f"tide already has a backend called {backend.slug}")
        router.register(backend)
        self._backends.append(backend)

    def remove_backend(self, backend) -> None:
        if backend in self._backends:
            self._backends.remove(backend)
            router = self._h.player
            if router is not None and hasattr(router, "unregister"):
                router.unregister(backend)

    def _remove_all(self) -> None:
        for b in list(reversed(self._backends)):
            self.remove_backend(b)

    @property
    def track_changed(self):
        return self._r.track_changed

    @property
    def state_changed(self):
        return self._r.state_changed

    @property
    def position_changed(self):
        return self._r.position_changed

    @property
    def duration_changed(self):
        return self._r.duration_changed

    @property
    def speed_changed(self):
        return self._r.speed_changed

    @property
    def ended(self):
        return self._r.ended

    @property
    def liked_changed(self):
        return self._r.liked_changed

    def current(self) -> TrackInfo | None:
        return self._h.current_track()

    def state(self) -> str:
        return self._h.play_state()

    def position(self) -> float:
        return self._h.position

    def duration(self) -> float:
        return float(getattr(self._h.player, "duration", 0.0) or 0.0)

    def toggle(self) -> None:
        self._h.call_window("_on_play_clicked")

    def play(self) -> None:
        if self.state() != "playing":
            self.toggle()

    def pause(self) -> None:
        if self.state() == "playing":
            self.toggle()

    def next(self) -> None:
        self._h.call_window("_on_next_clicked")

    def previous(self) -> None:
        self._h.call_window("_on_prev_clicked")

    def seek(self, seconds: float) -> None:
        self._h.player.seek(max(0.0, float(seconds)))

    def liked(self) -> bool:
        return bool(getattr(self._h.window, "_liked_current", False))

    def like(self, on: bool = True) -> None:
        if self.current() is not None and self.liked() != bool(on):
            self._h.call_window("_on_like_clicked")

    def speed(self) -> float:
        btn = getattr(self._h.window, "speed_btn", None)
        return float(btn.speed()) if btn is not None else 1.0

    def speed_supported(self) -> bool:
        """false on sources that can't change speed (spotify)"""
        btn = getattr(self._h.window, "speed_btn", None)
        probe = getattr(btn, "backend_supported", None)
        return bool(probe()) if callable(probe) else btn is not None

    def set_speed(self, rate: float) -> None:
        """through the bar's speed button, so mpv, fullscreen and the
        saved speed agree. snapped to tide's 0.05 steps, 0.5×–2.0×."""
        btn = getattr(self._h.window, "speed_btn", None)
        if btn is not None:
            from .speed_law import clamp
            btn.set_speed(clamp(rate))

    def duck(self, fraction: float) -> None:
        """drop the music to ``fraction`` of its volume for a moment (while
        someone talks to a mic) without touching the saved volume."""
        p = self._h.player
        if p is not None and hasattr(p, "set_volume"):
            p.set_volume(int(round(self.volume() * max(0.0, min(1.0, fraction)))))

    def unduck(self) -> None:
        p = self._h.player
        if p is not None and hasattr(p, "set_volume"):
            p.set_volume(self.volume())

    def volume(self) -> int:
        vol = getattr(self._h.window, "volume", None)
        return int(vol.volume()) if vol is not None else 0

    def set_volume(self, percent: int) -> None:
        vol = getattr(self._h.window, "volume", None)
        if vol is not None:
            # through the widget, so the bar, mpv and the saved volume agree
            vol.setVolume(int(percent))


class _Queue:
    def __init__(self, host: "PluginHost", relay: _Relay) -> None:
        self._h, self._r = host, relay

    @property
    def changed(self):
        return self._r.queue_changed

    def _read(self, name: str, default):
        # tracks and current_index are properties of tide's queue. calling
        # them raised, so both of these failed on every tide before 4
        value = getattr(self._h.queue, name, default)
        return value() if callable(value) else value

    def tracks(self) -> list[TrackInfo]:
        return [track_info(t) for t in self._read("tracks", [])]

    def current_index(self) -> int:
        return int(self._read("current_index", -1))

    def play_at(self, index: int) -> None:
        q = self._h.queue
        if q is None:
            return
        tr = q.set_current(int(index))
        if tr is not None:
            self._h.call_window("_play_track", tr)

    def add(self, track: TrackInfo) -> None:
        """to the end of the queue. (after the current song:
        ctx.music.play_next)"""
        if track is not None and track.ref is not None:
            self._h.call_window("_queue_add", track.ref)

    def remove(self, index: int) -> None:
        """take a song out. the one playing: tide skips to the next, or
        stops when there is none."""
        if self._h.queue is not None:
            self._h.queue.remove(int(index))

    def move(self, index: int, to: int) -> None:
        """put the song at ``index`` at place ``to``. what's playing keeps
        playing."""
        if self._h.queue is not None:
            self._h.queue.move(int(index), int(to))

    def clear(self) -> None:
        """empty it, like the queue page's button. the song playing plays
        on to its end."""
        if self._h.queue is not None:
            self._h.queue.clear()

    def radio(self) -> bool:
        """tide adds songs like these when the queue runs low"""
        return bool(getattr(self._h.queue, "radio_enabled", False))

    def set_radio(self, on: bool) -> None:
        if self.radio() != bool(on):
            self._h.call_window("_on_radio_toggle")

    @property
    def modes_changed(self):
        return self._r.modes_changed

    def up_next(self) -> TrackInfo | None:
        q = self._h.queue
        return track_info(q.peek_next()) if q is not None and hasattr(q, "peek_next") else None

    def shuffle(self) -> bool:
        return bool(getattr(self._h.queue, "shuffle_enabled", False))

    def set_shuffle(self, on: bool) -> None:
        # through the window, like the bar's button (it also says so in
        # the status bar)
        if self.shuffle() != bool(on):
            self._h.call_window("_on_shuffle_clicked")

    def repeat(self) -> str:
        """off / all / one"""
        mode = getattr(self._h.queue, "repeat_mode", None)
        return str(getattr(mode, "value", mode) or "off")

    def cycle_repeat(self) -> None:
        """off → all → one → off, like the bar's button."""
        self._h.call_window("_on_repeat_clicked")


class _Fx:
    """the sound page: one-tap sounds ("bass", "slowed + reverb", the ones
    you saved), the effects under them, and the switch over all of it.
    everything goes through the page's own controls, so it, the fx button
    and the saved state agree."""

    def __init__(self, host: "PluginHost", relay: _Relay) -> None:
        self._h, self._r = host, relay

    @property
    def changed(self):
        return self._r.fx_changed

    def _view(self):
        return getattr(self._h.window, "audio_fx_view", None)

    def available(self) -> bool:
        return self._view() is not None

    def on(self) -> bool:
        v = self._view()
        return bool(v is not None and v.state().master_enabled)

    def set_on(self, on: bool) -> None:
        v = self._view()
        if v is not None and self.on() != bool(on):
            v._master_box.setChecked(bool(on))

    def sounds(self) -> list[str]:
        """tide's own first, then yours"""
        v = self._view()
        if v is None:
            return []
        from .audio_fx import SOUNDS
        return list(SOUNDS) + [s.name for s in v.state().saved_sounds]

    def sound(self) -> tuple[str, bool]:
        """(the sound in force, whether a knob has moved since). "" when
        it's none of them."""
        v = self._view()
        label = v.state().sound_label() if v is not None else ""
        return label.removesuffix(" (edited)"), label.endswith(" (edited)")

    def pick(self, sound: str) -> None:
        """put a sound on. switches the effects on, except for "flat"."""
        v = self._view()
        if v is not None:
            v._on_sound(str(sound))

    def effects(self) -> list[EffectInfo]:
        v = self._view()
        if v is None:
            return []
        from .ui.audio_fx_view import TILE_GROUPS
        out = []
        for _group, tiles in TILE_GROUPS:
            for key, name, blurb, _switch, amount in tiles:
                level = None
                if amount is not None:
                    _attr, lo, hi = amount[:3]
                    level = (v._controls[key].value() - lo) / (hi - lo)
                out.append(EffectInfo(key, name, blurb, v._is_on(key), level))
        return out

    def set_effect(self, key: str, on: bool) -> None:
        v = self._view()
        tile = v._tiles.get(key) if v is not None else None
        if tile is not None and v._is_on(key) != bool(on):
            tile.set_on(bool(on))                  # what clicking it does
            tile.toggled.emit(key, bool(on))

    def set_amount(self, key: str, level: float) -> None:
        """how much of it, 0..1. it doesn't switch the effect on."""
        v = self._view()
        ctrl = v._controls.get(key) if v is not None else None
        if ctrl is not None:
            _attr, lo, hi, step = v._specs[key][1][:4]
            value = lo + max(0.0, min(1.0, float(level))) * (hi - lo)
            ctrl.set_value(round(value / step) * step)
            v._on_amount(key, ctrl.value())
            v._tiles[key].refresh_value()


class _Sleep:
    """the sleep timer: pause after some minutes, this song or the queue."""

    MODES = {"minutes": "minutes", "song": "after_song", "queue": "after_queue"}

    def __init__(self, host: "PluginHost") -> None:
        self._h = host

    def available(self) -> bool:
        return callable(getattr(self._h.window, "_sleep_start", None))

    def state(self) -> tuple[str, float]:
        """("off" / "minutes" / "song" / "queue", seconds left). seconds are
        0 unless it counts minutes."""
        win = self._h.window
        mode = getattr(win, "_sleep_mode", None)
        mode = getattr(mode, "value", mode)
        name = next((k for k, v in self.MODES.items() if v == mode), "off")
        end = getattr(win, "_sleep_deadline", None)
        return name, max(0.0, end - time.time()) if name == "minutes" and end else 0.0

    def start(self, mode: str, minutes: int = 0) -> None:
        """``mode``: minutes (with ``minutes``), song or queue. replaces a
        timer that's running."""
        from .ui.sleep_timer import SleepMode
        if mode == "minutes" and int(minutes) < 1:
            raise ValueError("the sleep timer needs at least a minute")
        self._h.call_window("_sleep_start", SleepMode(self.MODES[mode]), int(minutes))

    def cancel(self) -> None:
        self._h.call_window("_sleep_cancel")


class _Lyrics:
    """the current song's timed lyrics. nothing is fetched until a plugin
    subscribes; the host shares one tracker between all subscribers."""

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx
        self._on = False

    @property
    def changed(self):
        """the whole timed sheet, (times, lines), or None."""
        return self._ctx._relay.lyrics_changed

    @property
    def line_changed(self):
        return self._ctx._relay.lyric_line_changed

    @property
    def break_changed(self):
        """a break is up (the stretch the lyrics views draw three dots
        over: the intro, an instrumental, a long wait for the next line)
        as (begin, end) in song seconds, or None when it's over."""
        return self._ctx._relay.lyric_break_changed

    def break_at(self, seconds: float):
        """(begin, end) of the break at song time ``seconds``, or None.
        for plugins that look ahead. needs a subscription, like the rest."""
        t = self._ctx._host._lyric_tracker
        return t.break_at(float(seconds)) if (self._on and t is not None) else None

    def subscribe(self) -> None:
        if not self._on:
            self._on = True
            self._ctx._host._lyrics_subscribe(self._ctx.slug)

    def unsubscribe(self) -> None:
        if self._on:
            self._on = False
            self._ctx._host._lyrics_unsubscribe(self._ctx.slug)

    def enable_word_view(self) -> None:
        """show karaoke mode and the word sweep in the lyrics views. without
        a plugin that does, lyrics are plain synced lines. undone when the
        plugin stops."""
        if getattr(self, "_word_view", False):
            return
        from .ui import lyrics as lyrics_ui
        self._word_view = True
        lyrics_ui.set_word_view(True)

        def off() -> None:
            self._word_view = False
            lyrics_ui.set_word_view(False)
        self._ctx.on_stop(off)

    def add_aligner(self, fn: Callable) -> None:
        """precise word timing: ``fn(sheet, stream, should_stop, say)`` gets
        the word sheet tide has (list[WordLine], tide.plugin_api), the
        StreamRef playing (``payload`` is what mpv plays, ``headers`` its
        http headers) and returns a better sheet, or None to keep it.
        it runs off the gui thread; ``should_stop()`` turns true when the
        song changed, ``say(text)`` shows a status line under the lyrics.
        one aligner at a time; it goes when the plugin stops."""
        from . import lyric_timing
        svc = lyric_timing.service()
        ctx = self._ctx

        def run(sheet, ref, should_stop, say):
            if not ctx.alive:
                return None
            return fn(sheet, ref, lambda: should_stop() or not ctx.alive, say)
        svc.set_aligner(run)
        self._aligner = run
        ctx.on_stop(self.remove_aligner)

    def remove_aligner(self) -> None:
        """take this plugin's aligner away (its model is gone, say)."""
        from . import lyric_timing
        svc = lyric_timing.service()
        run = getattr(self, "_aligner", None)
        if run is not None and svc._aligner is run:
            svc.set_aligner(None)
        self._aligner = None

    def sheet(self):
        return self._ctx._host._lyric_sheet

    @property
    def words_changed(self):
        """word timing landed for the sheet that's up: words() is better now."""
        return self._ctx._relay.lyric_words_changed

    def words(self):
        """the sheet with a time for every word: list[WordLine]
        (tide.plugin_api), one a timed line, or None. a line nobody timed
        word by word has its words spread over it (``timing`` is "line"
        then). tide only looks for word timing while something shows it:
        a lyrics view of its own, or one from view()."""
        told = self._ctx._host._word_sheet()
        return told[0] if told else None

    def view(self, parent=None, *, driven: bool = False):
        """tide's own live lyrics as a widget for a window of yours: words
        fill as they're sung, held words swell, the list glides from line
        to line, a break is three dots. it feeds itself (subscribe()
        first) and follows tide's theme, offset and motion settings.

        ``driven``: you paint it yourself, into a picture (a headset, a
        stream). it has no clock of its own then: see LiveLyrics in
        tide/ui/live_lyrics.py. delete it when you're done, it goes with
        the plugin either way. since tide 4."""
        from .ui.live_lyrics import LiveLyrics
        return LiveLyrics(self._ctx, parent, driven=driven)

    def offset(self) -> float:
        """the lyrics offset from settings, in seconds. the line being sung
        at ``position`` is the last one whose time is <= position + offset."""
        from . import lyric_timing
        return float(lyric_timing.offset_s())

    def lines_around(self, position: float) -> tuple[str | None, str | None, str | None]:
        """(the line before, the line being sung, the next line) at
        ``position`` seconds. all None when there are no timed lyrics."""
        sheet = self.sheet()
        if not sheet:
            return None, None, None
        times, lines = sheet
        from bisect import bisect_right
        from . import lyric_timing
        i = bisect_right(times, float(position) + lyric_timing.offset_s()) - 1

        def at(k):
            if 0 <= k < len(lines):
                return lines[k].strip() or None
            return None
        return at(i - 1), at(i), at(i + 1)


class _Beats:
    """tide's bass pulse, the one the backdrop breathes with: beat maps
    plus the live capture. flows while music plays and a plugin
    subscribes, whether or not the backdrop pulse is on."""

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx
        self._on = False

    @property
    def pulse(self):
        return self._ctx._relay.pulse

    def subscribe(self) -> None:
        if not self._on:
            self._on = True
            self._ctx._host._pulse_subscribe(self._ctx.slug)

    def unsubscribe(self) -> None:
        if self._on:
            self._on = False
            self._ctx._host._pulse_unsubscribe(self._ctx.slug)


class _PulseSink(QObject):
    """what the ambient controller pushes to; fans out to the plugins."""

    def __init__(self, host: "PluginHost") -> None:
        super().__init__(host)
        self._host = host

    def set_pulse(self, level: float) -> None:
        self._host._emit("pulse", float(level))


def _first(value) -> dict:
    """the first dict in a song record's ``artists`` list, or its ``album``"""
    if isinstance(value, list) and value:
        value = value[0]
    return value if isinstance(value, dict) else {}


class _Music:
    """search, the library, and playing what they found, through the
    active source. lookups run off the gui thread (ctx.jobs) and answer on
    it; ``on_error`` gets the exception (NotSupportedError when the source
    can't do that)."""

    SEARCH = ("songs", "albums", "artists", "playlists")
    LIBRARY = ("playlists", "liked", "albums", "artists")

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx

    def _source(self, slug: str = ""):
        """the source called ``slug`` while it's there, else the active one"""
        from .sources import registry
        src = (registry().get(slug) if slug else None) or registry().active
        if src is None:
            from .sources.base import NotSupportedError
            raise NotSupportedError("no source")
        return src

    def _run(self, fn, on_done, on_error) -> None:
        self._ctx.jobs.run(fn, on_done, on_error)

    def search(self, query: str, kind: str, on_done, on_error=None, limit: int = 30) -> None:
        """``kind``: songs / albums / artists / playlists."""
        def work():
            src = self._source()
            if kind == "songs":
                return [track_info(t) for t in src.search_songs(query, limit)]
            if kind == "albums":
                return [item_info("album", e) for e in src.search_albums(query, limit)]
            if kind == "artists":
                return [item_info("artist", e) for e in src.search_artists(query, limit)]
            if kind == "playlists":
                return [item_info("playlist", e) for e in src.search_playlists(query, limit)]
            raise ValueError(kind)
        self._run(work, on_done, on_error)

    def library(self, section: str, on_done, on_error=None) -> None:
        """``section``: playlists / liked / albums / artists."""
        def work():
            src = self._source()
            if section == "playlists":
                return [item_info("playlist", e) for e in src.get_library_playlists(200)
                        if getattr(e, "playlist_id", "") != "LM"]
            if section == "liked":
                # "LM" is liked music on youtube music; spotify mirrors it
                return [track_info(t) for t in src.get_playlist("LM", 500).tracks]
            if section == "albums":
                return [item_info("album", e) for e in src.get_library_albums_list(200)]
            if section == "artists":
                return [item_info("artist", e) for e in src.get_library_artists_list(200)]
            raise ValueError(section)
        self._run(work, on_done, on_error)

    def open(self, item: ItemInfo, on_done, on_error=None) -> None:
        """an album's or playlist's songs, or an artist's top songs."""
        def work():
            src = self._source(item.source)
            if item.kind == "playlist":
                tracks = src.get_playlist(item.id, 500).tracks
            elif item.kind == "album":
                detail = src.get_album(item.id)
                tracks = detail.tracks if detail is not None else []
            elif item.kind == "artist":
                detail = src.get_artist(item.id)
                tracks = detail.top_songs if detail is not None else []
            else:
                raise ValueError(item.kind)
            return [track_info(t) for t in tracks]
        self._run(work, on_done, on_error)

    def home(self, on_done, on_error=None) -> None:
        """the source's home page as ``[(title, items)]``, each item a
        TrackInfo or an ItemInfo, in the order tide's own home shows them
        (what you haven't played first)."""
        def work():
            from . import history, home_feed
            src = self._source()
            shelves = src.get_home(15)
            try:
                taste = home_feed.taste(history.read_recent(5000))
                shelves = home_feed.arrange(shelves, taste)
            except Exception:  # noqa: BLE001 - the feed as the source sent it
                pass
            out = []
            for shelf in shelves:
                items = [x for x in (shelf_item(i, src.slug) for i in shelf.items) if x is not None]
                if items:
                    out.append((str(shelf.title or ""), items))
            return out
        self._run(work, on_done, on_error)

    def page(self, item: ItemInfo, on_done, on_error=None) -> None:
        """everything on an artist's page as ``[(title, items)]``: top songs,
        albums, singles, similar artists. an album or a playlist is one
        shelf with its songs."""
        if item.kind != "artist":
            self.open(item, lambda tracks: on_done([("songs", tracks)] if tracks else []), on_error)
            return

        def work():
            src = self._source(item.source)
            d = src.get_artist(item.id)
            if d is None:
                return []
            shelves = [("top songs", [track_info(t) for t in d.top_songs]),
                       ("albums", [item_info("album", e, src.slug) for e in d.albums]),
                       ("singles", [item_info("album", e, src.slug) for e in d.singles]),
                       ("similar artists", [item_info("artist", e, src.slug) for e in d.related])]
            return [(title, items) for title, items in shelves if items]
        self._run(work, on_done, on_error)

    def artist_of(self, track: TrackInfo, on_done, on_error=None) -> None:
        """the first artist of ``track`` as an ItemInfo for ``open`` or
        ``page``, or None. from the song's own record when it names one,
        else the best match for the name."""
        def work():
            src = self._source(track.source)
            who = _first((getattr(track.ref, "extras", None) or {}).get("artists"))
            name = str(who.get("name") or "") or track.artists.split(",")[0].strip()
            if who.get("id"):
                return ItemInfo("artist", str(who["id"]), name, source=src.slug)
            found = src.search_artists(name, 1) if name else []
            return item_info("artist", found[0], src.slug) if found else None
        self._run(work, on_done, on_error)

    def album_of(self, track: TrackInfo, on_done, on_error=None) -> None:
        """the album ``track`` is on as an ItemInfo, or None."""
        def work():
            src = self._source(track.source)
            rec = _first((getattr(track.ref, "extras", None) or {}).get("album"))
            name = track.album or str(rec.get("name") or "")
            if rec.get("id"):
                return ItemInfo("album", str(rec["id"]), name, track.artists, track.art_url,
                                source=src.slug)
            # no id on the song (a restored queue, a video): only an album
            # with that very name will do
            for entry in (src.search_albums(f"{name} {track.artists}", 8) if name else []):
                if (entry.title or "").casefold() == name.casefold():
                    return item_info("album", entry, src.slug)
            return None
        self._run(work, on_done, on_error)

    # ---- your playlists, and "not this" ----

    def _playlist_source(self, track: TrackInfo):
        find = getattr(self._ctx._host.window, "_playlist_edit_source", None)
        if track is None or track.ref is None or not callable(find):
            return None
        return find(track.ref)

    def can_add(self, track: TrackInfo) -> bool:
        """the song's source can put it in one of your playlists"""
        return self._playlist_source(track) is not None

    def playlists_for(self, track: TrackInfo, on_done, on_error=None) -> None:
        """your playlists that ``track`` can go in (liked songs isn't one:
        that's the like button)."""
        src = self._playlist_source(track)

        def work():
            if src is None:
                return []
            return [item_info("playlist", e, src.slug) for e in src.get_library_playlists(200)
                    if e.playlist_id not in ("", "LM")]
        self._run(work, on_done, on_error)

    def add_to_playlist(self, track: TrackInfo, playlist: ItemInfo, on_done=None,
                        on_error=None) -> None:
        src = self._playlist_source(track)

        def work():
            if src is None or not src.add_to_playlist(playlist.id, [track.id]):
                raise RuntimeError("the source refused")
        self._run(work, lambda _r: self._told(on_done, "added to {}", playlist.title), on_error)

    def create_playlist(self, name: str, tracks: list, on_done=None, on_error=None) -> None:
        """a new playlist with ``tracks`` in it. ``on_done(saved)`` with how
        many went in: a playlist lives on one source, and songs from
        another stay out."""
        name = " ".join(str(name).split())
        src, ids = None, []
        for t in tracks:
            s = self._playlist_source(t)
            src = src or s
            if s is not None and s is src:
                ids.append(t.id)

        def work():
            if not name or src is None:
                raise RuntimeError("none of these songs can go in a playlist")
            if not src.create_playlist_remote(name, video_ids=ids):
                raise RuntimeError("the source refused")
            return len(ids)

        def done(saved: int) -> None:
            from . import theming
            # what the window does after its own: the status line, the
            # library and the next add-to menu know about it
            self._ctx._host.call_window("_on_playlist_created",
                                        theming.phrase("created {} ({} tracks)", name, saved))
            if on_done is not None:
                on_done(saved)
        self._run(work, done, on_error)

    def _told(self, on_done, text: str, *args) -> None:
        from . import theming
        self._ctx._host.call_window("_set_status", theming.phrase(text, *args))
        if on_done is not None:
            on_done()

    def can_dislike(self, track: TrackInfo) -> bool:
        can = getattr(self._ctx._host.window, "_track_can_dislike", None)
        return bool(track is not None and track.ref is not None and callable(can) and can(track.ref))

    def dislike(self, track: TrackInfo) -> None:
        """tell the source "not this": it's skipped or taken out of the
        queue, and the radio won't bring it back today."""
        if track is not None and track.ref is not None:
            self._ctx._host.call_window("_dislike_track", track.ref)

    @staticmethod
    def _tracks(infos) -> list:
        return [i.ref for i in infos if i is not None and i.ref is not None]

    def play_now(self, track: TrackInfo, radio: bool | None = None) -> None:
        """play ``track`` on its own. ``radio``: keep going with songs like
        it once it ends. None does what tide does when you play a song from
        search (radio on, unless the user turned that off). without it a
        song from a plugin played once and the queue stopped (2026-10-19)."""
        if track is None or track.ref is None:
            return
        host = self._ctx._host
        seed = (bool(getattr(host.window, "_auto_radio_on_play", True)) if radio is None
                else bool(radio))
        host.call_window("_play_now", track.ref, seed)

    def search_all(self, query: str, limit: int = 10) -> list[tuple[str, TrackInfo]]:
        """songs for ``query`` from every source that's switched on, as
        (source name, track). blocking: call it inside ctx.jobs.run. a
        source that fails is left out."""
        from .sources import registry
        out = []
        for src in registry().enabled_sources():
            try:
                for t in src.search_songs(query, limit) or []:
                    info = track_info(t)
                    if info is not None and info.id:
                        out.append((getattr(src, "name", "") or src.slug, info))
            except Exception:  # noqa: BLE001 - one source down isn't a failed search
                continue
        return out

    def play_at(self, track: TrackInfo, seconds: float) -> None:
        """play ``track`` and jump to ``seconds`` as soon as it's playing
        (a swap that feels like the same song carrying on)."""
        if track is not None and track.ref is not None:
            self._ctx._host.call_window("_play_track_then_seek", track.ref, float(seconds))

    def radio(self, track: TrackInfo) -> None:
        """start a radio from ``track``: it plays now, songs like it follow."""
        if track is not None and track.ref is not None:
            self._ctx._host.call_window("_start_radio", track.ref)

    def play_next(self, track: TrackInfo) -> None:
        if track is not None and track.ref is not None:
            self._ctx._host.call_window("_queue_next", track.ref)

    def play(self, tracks: list, start: int = 0, shuffle: bool = False) -> None:
        """replace the queue with ``tracks`` and play from ``start`` (or a
        shuffled order)."""
        refs = self._tracks(tracks)
        if not refs:
            return
        if shuffle:
            import random
            random.shuffle(refs)
            start = 0
        else:
            start = max(0, min(int(start), len(refs) - 1))
            refs = refs[start:] + refs[:start]
        self._ctx._host.call_window("_play_all", refs)


class _Speech:
    """push-to-talk: ``listen()`` opens the default mic, ``finish()`` closes
    it and turns what it heard into text, on this computer only, with
    whisper (speech_whisper.py). its model is a ~77 MB download on request:
    ``download()``; until then ``available()`` says what's missing."""

    RATE = 16000

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx
        self._proc = None
        self._buf = bytearray()
        self._thread = None
        ctx.on_stop(self.cancel)

    def available(self) -> tuple[bool, str]:
        from . import speech_whisper
        if not speech_whisper.runtime_available():
            return False, "voice needs onnxruntime (python-onnxruntime-cpu)"
        if not speech_whisper.installed():
            return False, "voice needs its speech model first"
        return True, ""

    def model_size_mb(self) -> int:
        from . import speech_whisper
        return round(speech_whisper.total_bytes() / 1e6)

    def download(self, on_progress=None, on_done=None, on_error=None) -> None:
        """fetch the speech model off the gui thread. ``on_progress(done,
        total)`` may arrive from the download thread: keep it cheap."""
        from . import speech_whisper
        self._ctx.jobs.run(lambda: speech_whisper.download(on_progress), on_done, on_error)

    def listening(self) -> bool:
        return self._proc is not None

    def listen(self) -> None:
        import subprocess
        import threading
        if self._proc is not None:
            return
        self._buf = bytearray()
        if sys.platform == "win32":
            # the default microphone through tide's own capture child:
            # the same raw 16-bit mono parec gives on linux
            from . import wasapi_capture
            argv = wasapi_capture.mic_command(self.RATE, "s16")
        elif sys.platform == "darwin":
            # the default mic through the bundled ffmpeg (avfoundation).
            # macOS asks the user once; tide.app says why in its Info.plist
            argv = ["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "avfoundation",
                    "-i", ":default", "-ac", "1", "-ar", str(self.RATE),
                    "-f", "s16le", "-"]
        else:
            argv = ["parec", "--raw", "--format=s16le", f"--rate={self.RATE}",
                    "--channels=1", "--latency-msec=20"]
        self._proc = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        proc = self._proc

        def pump():
            while proc.stdout is not None:
                chunk = proc.stdout.read(3200)
                if not chunk:
                    return
                self._buf.extend(chunk)
        self._thread = threading.Thread(target=pump, daemon=True)
        self._thread.start()

    def seconds(self) -> float:
        return len(self._buf) / (2 * self.RATE)

    def _close(self) -> bytes:
        proc, self._proc = self._proc, None
        if proc is None:
            return b""
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001 - kill it then
            proc.kill()
        if self._thread is not None:
            self._thread.join(timeout=2)
        return bytes(self._buf)

    def cancel(self) -> None:
        self._close()

    def finish(self, on_done, on_error=None) -> None:
        """stop listening; ``on_done(text)`` with what was said ("" for
        nothing)."""
        pcm = self._close()

        def work():
            import numpy as np
            from . import speech_whisper
            if len(pcm) < self.RATE:            # under half a second: nothing said
                return ""
            audio = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
            return speech_whisper.transcribe(audio)
        self._ctx.jobs.run(work, on_done, on_error)


class _Track:
    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx

    def current(self) -> TrackInfo | None:
        return self._ctx._host.current_track()

    def art(self, url_or_track, callback: Callable) -> None:
        """the cover as a QImage, now if cached, else later. ``callback``
        gets the image (or None); never called after the plugin stops."""
        url = getattr(url_or_track, "art_url", url_or_track) or ""
        from .ui import art_cache
        ctx = self._ctx

        def deliver(img) -> None:
            if ctx.alive:
                ctx._call(callback, img)

        img = art_cache.cache().request(url, deliver)
        if img is not None:
            deliver(img)


class _Theme:
    def __init__(self, relay: _Relay) -> None:
        self._r = relay

    @property
    def changed(self):
        return self._r.theme_changed

    def _current(self):
        from . import theming
        return theming.manager().current_effective() or theming.manager().current()

    def token(self, name: str, default: str = "") -> str:
        t = self._current()
        return t.token(name, default) if t is not None else default

    def aesthetic(self) -> str:
        t = self._current()
        return str(getattr(t, "aesthetic", "") or "brutalist")

    def dark(self) -> bool:
        t = self._current()
        return bool(getattr(t, "dark", True))

    def font(self) -> tuple[str, bool]:
        """(family, mono) of the theme's ui font."""
        t = self._current()
        typo = getattr(t, "typography", {}) or {}
        return str(typo.get("family", "") or ""), bool(typo.get("mono", False))

    def fonts(self) -> dict[str, dict]:
        """the user's type roles (settings, type roles): "ui" (body text),
        "title" (song titles, headings), "numbers" (times, the speed).
        each is {family, weight, size, spacing}: family is never empty
        (a role with none uses the body face), weight 0 means the theme's
        own, size is a percent of the body size, spacing a percent added
        to normal tracking. theme.changed fires when any of it changes."""
        from PySide6.QtWidgets import QApplication
        from .ui import typefaces
        app = QApplication.instance()
        body = app.font().family() if app is not None else ""
        body = body or self.font()[0]
        out = {}
        for name in typefaces.ROLES:
            r = typefaces.role(name)
            if name == "ui" or not r.get("family"):
                r["family"] = body
            out[name] = r
        return out

    def case(self, text: str) -> str:
        """text in the theme's letter case, like tide's own labels."""
        from . import theming
        return theming.styled_case(text)

    def phrase(self, text: str, *args) -> str:
        """a label of your own, written lowercase, the way tide writes its
        labels: sentence case when the letter case is "as written", where
        ``case`` would leave it lowercase. names and titles go in as
        arguments (``phrase("added to {}", title)``) and keep their case."""
        from . import theming
        return theming.phrase(text, *args)

    def icon(self, key: str, px: int, color: str = ""):
        """one of tide's icons from the user's icon set, as a ``px``-square
        QPixmap in ``color`` (default: the theme's fg). None for a key the
        set doesn't have."""
        from PySide6.QtCore import QByteArray, Qt
        from PySide6.QtGui import QPainter, QPixmap
        from PySide6.QtSvg import QSvgRenderer
        from .ui import icon_sets
        svg = icon_sets.svg_for(key)
        if not svg:
            return None
        ink = color or self.token("fg", "#e6e6e6")
        renderer = QSvgRenderer(QByteArray(svg.replace("currentColor", ink).encode("utf-8")))
        pix = QPixmap(px, px)
        pix.fill(Qt.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.Antialiasing)
        renderer.render(p)
        p.end()
        return pix

    def glyph(self, key: str) -> str:
        """one of tide's control glyphs (play, pause, prev, next, like_on,
        like_off, ...), from the user's glyph pack."""
        from . import glyphs
        return glyphs.glyph(key)


class _Motion:
    """tide's motion rules. intensity off means nothing animates."""

    def intensity(self) -> str:
        from .ui import motion
        return motion.intensity().value

    def off(self) -> bool:
        return self.intensity() == "off"

    def profile(self) -> str:
        from .ui import motion
        return motion.profile()

    def dur(self, key: str) -> int:
        from .ui import motion
        return motion.dur(key)

    def ease(self, key: str):
        from .ui import motion
        return motion.ease(key)


class _JobWorker(QObject):
    done = Signal(int, object, object)

    def __init__(self, job_id: int, fn: Callable) -> None:
        super().__init__()
        self._id, self._fn = job_id, fn

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001 - handed to on_error
            self.done.emit(self._id, None, exc)
            return
        self.done.emit(self._id, result, None)


class _Jobs:
    """blocking work off the gui thread; callbacks come back on it."""

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx
        self._next = 0
        self._pending: dict[int, tuple[Callable | None, Callable | None]] = {}
        # the relay lives on the gui thread, so a worker's signal into it
        # is queued there
        ctx._relay.job_done.connect(self._finish)

    @property
    def group(self) -> str:
        return f"plugin:{self._ctx.slug}"

    def run(self, fn: Callable, on_done: Callable | None = None,
            on_error: Callable | None = None) -> None:
        self._next += 1
        job_id = self._next
        self._pending[job_id] = (on_done, on_error)
        thread = QThread()
        worker = _JobWorker(job_id, fn)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.done.connect(self._ctx._relay.job_done)
        worker.done.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        qthreads.retain(thread, worker, self.group)
        thread.start()

    def _finish(self, job_id: int, result, error) -> None:
        on_done, on_error = self._pending.pop(job_id, (None, None))
        if not self._ctx.alive:
            return
        if error is not None:
            if on_error is not None:
                self._ctx._call(on_error, error)
            else:
                self._ctx.log.warning("job failed: %r", error)
        elif on_done is not None:
            self._ctx._call(on_done, result)

    def _dispose(self) -> None:
        self._pending.clear()
        qthreads.join(self.group, wait_ms=1000)


class _TrayAction:
    """what add_tray_action hands back: change it later, or read it."""

    def __init__(self, action) -> None:
        self._a = action

    def set_label(self, text: str) -> None:
        self._a.setText(str(text))

    def set_checked(self, on: bool) -> None:
        # a plugin setting its own item mustn't call its own handler back
        self._a.blockSignals(True)
        self._a.setChecked(bool(on))
        self._a.blockSignals(False)

    def checked(self) -> bool:
        return self._a.isChecked()

    def set_visible(self, on: bool) -> None:
        self._a.setVisible(bool(on))


class _Ui:
    def __init__(self, host: "PluginHost", ctx: "PluginContext | None" = None) -> None:
        self._h = host
        self._ctx = ctx

    def add_tray_action(self, label: str, fn: Callable, checkable: bool = False,
                        checked: bool = False) -> _TrayAction:
        """an item in the tray menu, above quit. ``fn()`` when clicked, or
        ``fn(on)`` for a checkable one. it goes when the plugin stops. no
        tray (some desktops have none): the item exists, nobody sees it."""
        from PySide6.QtGui import QAction
        ctx = self._ctx
        action = QAction(str(label))
        action.setCheckable(bool(checkable))
        action.setChecked(bool(checked))
        if checkable:
            action.toggled.connect(lambda on: ctx._call(fn, bool(on)))
        else:
            action.triggered.connect(lambda _c=False: ctx._call(fn))
        tray = getattr(self._h.window, "_tray", None)
        if tray is not None and hasattr(tray, "add_plugin_action"):
            tray.add_plugin_action(action)
            ctx.on_stop(lambda: tray.remove_plugin_action(action))
        ctx.adopt(action)
        return _TrayAction(action)

    def add_lyrics_toggle(self, label: str, fn: Callable):
        """a checkable [label] in the lyrics view's row of toggles (karaoke,
        sweep...). ``fn(on, track)`` runs on a click with the song the view
        shows. returns a handle: ``set_checked(on)``, ``set_status(text)``
        (one line under the toggles). it goes when the plugin stops."""
        from .ui import lyrics as lyrics_ui
        ctx = self._ctx
        entry = lyrics_ui.LyricsToggle(label, lambda on, track: ctx._call(fn, on, track))
        lyrics_ui.add_toggle(entry)
        ctx.on_stop(lambda: lyrics_ui.remove_toggle(entry))
        return entry

    def add_settings_button(self, section: str, label: str, fn: Callable,
                            tooltip: str = "") -> None:
        """a button in the settings dialog's ``section`` ("power tools",
        "shortcuts"). ``fn(dialog)`` runs a turn after the click, with the
        settings dialog to parent a window of your own to. it goes when the
        plugin stops (an open dialog keeps its button until it closes)."""
        from .ui import settings as settings_ui
        ctx = self._ctx
        entry = settings_ui.add_plugin_button(section, label,
                                              lambda dialog: ctx._call(fn, dialog), tooltip)
        ctx.on_stop(lambda: settings_ui.remove_plugin_button(entry))

    def add_visualizer_tile(self, kind: str, label: str, factory: Callable,
                            knobs: tuple[str, ...] = ()) -> None:
        """a tile each visualizer slot can show. ``factory(engine)`` builds
        one (subclass tide.plugin_vis.PlayTile); ``knobs`` are this plugin's
        choice settings that the tile's menu offers. it goes when the
        plugin stops; a slot showing it keeps the pick for next time."""
        from .ui import vis_play
        ctx = self._ctx
        if not kind or kind in vis_play.KIND_LABELS:
            raise ValueError(f"tide already has a tile called {kind!r}")
        for key in knobs:
            ctx.settings.desc(key)          # KeyError for an undeclared knob

        def set_knob(key, value) -> None:
            if ctx.alive and ctx.settings.set(key, value):
                ctx._host.apply_settings(ctx.slug, {key})

        vis_play.register_tile(vis_play.PluginTile(kind, label, factory, knobs,
                                                   ctx.settings, set_knob))
        ctx.on_stop(lambda: vis_play.unregister_tile(kind))

    def toast(self, text: str, action_label: str | None = None,
              on_action: Callable | None = None) -> None:
        win = self._h.window
        if win is None or not hasattr(win, "toast_host"):
            log.info("toast: %s", text)
            return
        from .ui.toast import show_toast
        # the plugin's own words: an argument, so "as written" leaves them be
        show_toast(win.toast_host(), "{}", text, action_label=action_label,
                   on_action=on_action)


class _Sources:
    """music sources a plugin adds (soundcloud, local files...). they sit
    in the source panel like tide's own, with the same on switch, and go
    when the plugin stops."""

    def __init__(self, ctx: "PluginContext") -> None:
        self._ctx = ctx
        self._mine: list[str] = []
        ctx.on_stop(self._unregister_all)
        from .sources import registry
        registry().enabled_changed.connect(ctx._relay.source_switched)

    @property
    def switched(self):
        """(slug, on): a source was switched on or off in the source panel."""
        return self._ctx._relay.source_switched

    def auth_expired(self, slug: str) -> None:
        """one of this plugin's sources lost its sign-in: tide says so and
        offers to sign in again. any thread."""
        from .sources import registry
        registry().notify_auth_expired(slug)

    def account_changed(self, slug: str) -> None:
        """who is signed in to one of this plugin's sources changed. any thread."""
        from .sources import registry
        registry().notify_account_changed(slug)

    def _settings(self):
        return getattr(self._ctx._host.window, "_settings", None)

    def register(self, source, on: bool = True) -> None:
        """add ``source`` to tide. ``on``: whether it starts switched on when
        tide has never had a switch for it; one from before (tide 2's own
        soundcloud, or the source panel since) is kept."""
        from .sources import registry
        slug = getattr(source, "slug", "")
        if not slug:
            raise ValueError("a source needs a slug")
        reg = registry()
        if reg.get(slug) is not None and slug not in self._mine:
            raise ValueError(f"tide already has a source called {slug}")
        s = self._settings()
        enabled_map = dict(getattr(s, "sources_enabled", {}) or {})
        if slug not in enabled_map:
            enabled_map[slug] = bool(on)
            if s is not None:
                s.sources_enabled = enabled_map
                try:
                    from . import settings as settings_module
                    settings_module.save_fields(s, "sources_enabled")
                except Exception:  # noqa: BLE001 - tests run without a file
                    pass
        reg.register(source, enabled=bool(enabled_map.get(slug, True)))
        self._mine.append(slug)
        # the user's active source comes back when its plugin does
        if s is not None and getattr(s, "active_source", "") == slug and reg.is_enabled(slug):
            reg.set_active(slug)

    def is_on(self, slug: str) -> bool:
        """is that source switched on in the source panel?"""
        from .sources import registry
        return registry().is_enabled(slug)

    def _unregister_all(self) -> None:
        from .sources import registry
        reg = registry()
        for slug in reversed(self._mine):
            reg.unregister(slug)
        self._mine.clear()


class _Paths:
    def __init__(self, slug: str) -> None:
        self._slug = slug

    @staticmethod
    def _private(path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        try:
            path.chmod(0o700)
        except OSError:
            pass
        return path

    @property
    def data_dir(self) -> Path:
        return self._private(config.PLUGIN_DATA_DIR / self._slug)

    @property
    def cache_dir(self) -> Path:
        return self._private(config.PLUGIN_CACHE_DIR / self._slug)


class PluginContext:
    """everything a plugin gets. see tide.plugin_api for the rules."""

    def __init__(self, host: "PluginHost", manifest: Manifest, settings: PluginSettings) -> None:
        self._host = host
        self.alive = True
        self.slug = manifest.slug
        self.manifest = manifest
        from . import __version__
        self.tide_version = __version__
        self.log = logging.getLogger(f"tide.plugin.{manifest.slug}")
        self._relay = _Relay()
        self.settings = settings
        self.playback = _Playback(host, self._relay)
        self.queue = _Queue(host, self._relay)
        self.fx = _Fx(host, self._relay)
        self.sleep = _Sleep(host)
        self.track = _Track(self)
        self.lyrics = _Lyrics(self)
        self.beats = _Beats(self)
        self.music = _Music(self)
        self.theme = _Theme(self._relay)
        self.motion = _Motion()
        self.jobs = _Jobs(self)
        self.ui = _Ui(host, self)
        self.paths = _Paths(manifest.slug)
        self._on_stop: list[Callable] = []
        self.on_stop(self.playback._remove_all)
        self.sources = _Sources(self)
        self._adopted: list = []
        self.speech = _Speech(self)

    @property
    def settings_changed(self):
        return self._relay.settings_changed

    def set_status(self, text: str) -> None:
        """a short line the plugin list shows under this plugin's name
        ("waiting for steamvr", "connected")."""
        if self.alive:
            self._host._set_detail(self.slug, str(text)[:120])

    def on_stop(self, fn: Callable) -> None:
        """run ``fn`` when the plugin is switched off (after its stop())."""
        self._on_stop.append(fn)

    def adopt(self, obj):
        """hand a parentless qt object (a widget, timer, surface...) to tide:
        it's deleted when the plugin is switched off, right after stop().
        without this, a lambda connected to one of its signals that
        captures the plugin keeps it alive until python exits, when qt is
        half gone and deleting it crashes. returns ``obj``."""
        self._adopted.append(obj)
        return obj

    def _call(self, fn: Callable, *args) -> None:
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 - counted against the plugin
            self._host._plugin_error(self.slug, sys.exc_info())

    def _dispose(self) -> None:
        if not self.alive:
            return
        self.alive = False
        for fn in reversed(self._on_stop):
            try:
                fn()
            except Exception:  # noqa: BLE001 - teardown keeps going
                log.exception("%s: on_stop callback failed", self.slug)
        self._on_stop.clear()
        self.lyrics.unsubscribe()
        self.beats.unsubscribe()
        self.jobs._dispose()
        import shiboken6
        for obj in reversed(self._adopted):
            try:
                if shiboken6.isValid(obj):
                    shiboken6.delete(obj)
            except Exception:  # noqa: BLE001 - teardown keeps going
                log.exception("%s: couldn't delete an adopted object", self.slug)
        self._adopted.clear()
        self._relay.blockSignals(True)
        self._relay.deleteLater()


# ---------------------------------------------------------------------------
# the host
# ---------------------------------------------------------------------------

@dataclass
class PluginRecord:
    manifest: Manifest
    settings: PluginSettings
    status: str = "off"
    instance: object = None
    ctx: PluginContext | None = None
    errors: deque = field(default_factory=deque)
    overrides: str = ""            # the origin this one replaced, if any
    detail: str = ""               # the plugin's own status line, while it runs
    stamp: float = 0.0             # plugin.toml's mtime when it was read

    def __post_init__(self) -> None:
        self.stamp = _toml_stamp(self.manifest)

    @property
    def running(self) -> bool:
        return self.instance is not None

    def missing(self) -> list[str]:
        out = []
        vendor = self.manifest.vendor
        for name in self.manifest.requires:
            try:
                found = (vendor.is_dir() and importlib.machinery.PathFinder.find_spec(
                    name.split(".")[0], [str(vendor)]) is not None) \
                    or importlib.util.find_spec(name) is not None
            except (ImportError, ValueError):
                found = False
            if not found:
                out.append(name)
        return out

    def blocked(self) -> str:
        """why it can't be switched on, or ""."""
        if self.manifest.api != API_VERSION:
            return "built for a different tide"
        missing = self.missing()
        if missing:
            return "needs " + ", ".join(missing)
        return ""


def _toml_stamp(m: Manifest) -> float:
    try:
        return (m.path / "plugin.toml").stat().st_mtime
    except OSError:
        return 0.0


# Plugins whose job tide does itself now. The plugin stays listed, but never
# starts, so the two can't both do it. discord presence: tide.discord_presence
# (tide 4) is core, and two clients publishing under one Discord would trade
# the profile back and forth. Core wins; the plugin goes from the store at
# release time.
CORE_OWNED: dict[str, str] = {
    "discord": "off: tide does discord presence itself now. you can remove this plugin",
}


class PluginHost(QObject):
    notice = Signal(str)        # a line for a toast
    changed = Signal(str)       # a plugin's status or switch changed
    listing_changed = Signal()  # a plugin was installed or removed
    _too_many = Signal(str)     # crosses threads: errors from plugin threads

    def __init__(self, window=None, player=None, queue=None, *,
                 roots: list[tuple[Path, str]] | None = None,
                 state_file: Path | None = None,
                 settings_dir: Path | None = None,
                 stamp: Path | None = None,
                 data_dir: Path | None = None,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.window, self.player, self.queue = window, player, queue
        self.state_file = state_file or config.PLUGIN_STATE_FILE
        self.data_dir = data_dir or config.PLUGIN_DATA_DIR
        self.settings_dir = settings_dir or config.PLUGIN_SETTINGS_DIR
        self.stamp = stamp or config.PLUGIN_START_STAMP
        self.position = 0.0
        self._lyric_tracker = None
        self._lyric_subs: set[str] = set()
        self._lyric_sheet = None
        self._word_wants: set[int] = set()      # the live lyrics that are on show
        self._pulse_subs: set[str] = set()
        self._pulse_sink: _PulseSink | None = None
        self._roots = roots
        self._hooks_installed = False
        self._prev_excepthook = None
        self._prev_thread_hook = None
        self._logged: set[str] = set()
        self._too_many.connect(self._switch_off_for_errors)
        self._vendor_paths: dict[str, str] = {}
        # tide --no-plugins: nothing starts this run, not even a fresh
        # install (it starts next launch)
        self.paused_run = False
        found = discover(roots)
        self.broken = found.broken
        self._records: dict[str, PluginRecord] = {}
        for slug, m in found.manifests.items():
            rec = PluginRecord(m, PluginSettings(m, self.settings_dir / f"{slug}.toml"))
            rec.overrides = found.overrides.get(slug, "")
            self._records[slug] = rec
        self._enabled = self._load_state()
        self._wire_core()

    # ---- state ----

    def _load_state(self) -> dict[str, bool]:
        raw = _read_toml(self.state_file).get("enabled", {})
        return {k: bool(v) for k, v in raw.items() if isinstance(k, str)}

    def _save_state(self) -> None:
        lines = ["[enabled]"] + [f'"{k}" = {_toml_value(v)}' for k, v in sorted(self._enabled.items())]
        _write_private(self.state_file, "\n".join(lines) + "\n")

    def is_enabled(self, slug: str) -> bool:
        rec = self._records.get(slug)
        if rec is None:
            return False
        # installed from the store = on, unless safe mode or too many
        # errors switched it off since
        return self._enabled.get(slug, rec.manifest.origin == "store")

    def records(self) -> list[PluginRecord]:
        return sorted(self._records.values(), key=lambda r: r.manifest.name.lower())

    def record(self, slug: str) -> PluginRecord | None:
        return self._records.get(slug)

    # ---- core signals -> every live relay ----

    def _relays(self):
        return [r.ctx._relay for r in self._records.values() if r.ctx is not None and r.ctx.alive]

    def _emit(self, name: str, *args) -> None:
        for relay in self._relays():
            getattr(relay, name).emit(*args)

    def _wire_core(self) -> None:
        p, q = self.player, self.queue
        if p is not None:
            p.state_changed.connect(lambda st: self._emit("state_changed", self.play_state(st)))
            p.position_changed.connect(self._on_position)
            p.duration_changed.connect(lambda s: self._emit("duration_changed", float(s)))
            if hasattr(p, "speed_changed"):
                p.speed_changed.connect(lambda r: self._emit("speed_changed", float(r)))
            p.ended.connect(lambda: self._emit("ended"))
        if q is not None:
            q.current_changed.connect(lambda tr: self._emit("track_changed", track_info(tr)))
            if hasattr(q, "modes_changed"):
                q.modes_changed.connect(lambda: self._emit("modes_changed"))
            if hasattr(q, "radio_state_changed"):
                q.radio_state_changed.connect(lambda _on: self._emit("modes_changed"))
            for sig in ("rowsInserted", "rowsRemoved", "rowsMoved", "modelReset"):
                if hasattr(q, sig):
                    getattr(q, sig).connect(lambda *_: self._emit("queue_changed"))
        # the page and the button on the bar each tell when they changed it
        for name in ("audio_fx_view", "audio_fx_btn"):
            w = getattr(self.window, name, None)
            if w is not None and hasattr(w, "state_changed"):
                w.state_changed.connect(lambda *_: self._emit("fx_changed"))
        try:
            from . import theming
            theming.manager().theme_changed.connect(lambda *_: self._emit("theme_changed"))
        except Exception:  # noqa: BLE001 - no theme manager in some tests
            pass

    def _on_position(self, seconds: float) -> None:
        self.position = float(seconds)
        self._emit("position_changed", self.position)

    def _set_detail(self, slug: str, text: str) -> None:
        rec = self._records.get(slug)
        if rec is not None and rec.detail != text:
            rec.detail = text
            self.changed.emit(slug)

    # ---- lyrics, shared ----

    def _lyrics_subscribe(self, slug: str) -> None:
        self._lyric_subs.add(slug)
        if self._lyric_tracker is None and self.player is not None and self.queue is not None:
            from .lyric_tracker import LyricTracker
            t = LyricTracker(getattr(self.window, "api", None), self.player, self.queue, self)
            t.start_wire()
            t.timeline_changed.connect(self._on_lyric_sheet)
            t.sheet_changed.connect(lambda: self._emit("lyric_words_changed"))
            t.want_words(bool(self._word_wants))
            t.lyric_changed.connect(lambda line: self._emit("lyric_line_changed", line))
            t.break_changed.connect(lambda span: self._emit("lyric_break_changed", span))
            self._lyric_tracker = t
        if self._lyric_tracker is not None:
            self._lyric_tracker.set_enabled(True)

    def _lyrics_unsubscribe(self, slug: str) -> None:
        self._lyric_subs.discard(slug)
        if not self._lyric_subs and self._lyric_tracker is not None:
            self._lyric_tracker.set_enabled(False)

    def _want_words(self, who: int, on: bool) -> None:
        """live lyrics of a plugin's came up or went away"""
        (self._word_wants.add if on else self._word_wants.discard)(who)
        if self._lyric_tracker is not None:
            self._lyric_tracker.want_words(bool(self._word_wants))

    def _word_sheet(self):
        """(list[WordLine], line ends) for the sheet plugins have, or None"""
        if not self._lyric_sheet:
            return None
        told = self._lyric_tracker.word_sheet() if self._lyric_tracker is not None else None
        if told is not None and len(told[0]) == len(self._lyric_sheet[0]):
            return told
        from . import lyric_breaks, lyric_words
        sheet = lyric_words.line_sheet(list(zip(*self._lyric_sheet)), [])
        return sheet, lyric_breaks.real_line_ends(sheet, None)

    def _ambient(self):
        return getattr(self.window, "_ambient", None)

    def _pulse_subscribe(self, slug: str) -> None:
        first = not self._pulse_subs
        self._pulse_subs.add(slug)
        amb = self._ambient()
        if first and amb is not None:
            if self._pulse_sink is None:
                self._pulse_sink = _PulseSink(self)
            amb.add_listener(self._pulse_sink)

    def _pulse_unsubscribe(self, slug: str) -> None:
        self._pulse_subs.discard(slug)
        amb = self._ambient()
        if not self._pulse_subs and amb is not None and self._pulse_sink is not None:
            amb.remove_listener(self._pulse_sink)

    def _on_lyric_sheet(self, sheet) -> None:
        self._lyric_sheet = sheet
        self._emit("lyrics_changed", sheet)

    def notify_liked(self, liked: bool) -> None:
        """the window calls this when the like state of the current song
        settles (a click, or a new song's state arriving)."""
        self._emit("liked_changed", bool(liked))

    # ---- what ctx reads ----

    def play_state(self, st=None) -> str:
        st = st if st is not None else getattr(self.player, "state", None)
        return str(getattr(st, "value", st) or "idle")

    def current_track(self) -> TrackInfo | None:
        tr = getattr(self.window, "_current", None)
        if tr is None and self.queue is not None:
            tr = self.queue.current
        return track_info(tr)

    def call_window(self, name: str, *args) -> None:
        fn = getattr(self.window, name, None)
        if callable(fn):
            fn(*args)

    # ---- lifecycle ----

    def start_enabled(self) -> None:
        """at launch: deal with a leftover safe-mode stamp, then start
        everything that's switched on."""
        crashed = self._read_stamp()
        if crashed:
            self._clear_stamp()
            rec = self._records.get(crashed)
            if rec is not None and self.is_enabled(crashed):
                self._enabled[crashed] = False
                self._save_state()
                rec.status = "off: it crashed tide last time"
                self.notice.emit(f"{rec.manifest.name} crashed tide last time. it's off for now")
        for rec in self.records():
            if self.is_enabled(rec.manifest.slug):
                self._start(rec)

    def set_enabled(self, slug: str, on: bool) -> bool:
        """switch a plugin on or off, live. False if it couldn't start."""
        rec = self._records.get(slug)
        if rec is None:
            return False
        self._enabled[slug] = bool(on)
        self._save_state()
        if on and not rec.running:
            ok = self._start(rec)
            if not ok:
                self._enabled[slug] = False
                self._save_state()
            return ok
        if not on and rec.running:
            self._stop(rec)
        elif not on:
            rec.status = "off"
            self.changed.emit(slug)
        return True

    def reload(self, slug: str) -> bool:
        """stop, forget its modules, start again. for plugin authors."""
        rec = self._records.get(slug)
        if rec is None:
            return False
        if rec.running:
            self._stop(rec)
        try:
            m = parse_manifest(rec.manifest.path, rec.manifest.origin)
        except ManifestError as exc:
            rec.status = f"broken: {exc}"
            self.changed.emit(slug)
            return False
        rec.manifest = m
        rec.stamp = _toml_stamp(m)
        rec.settings = PluginSettings(m, self.settings_dir / f"{slug}.toml")
        self.changed.emit(slug)
        return self._start(rec) if self.is_enabled(slug) else True

    def apply_settings(self, slug: str, keys) -> None:
        rec = self._records.get(slug)
        if rec is not None and rec.ctx is not None and rec.ctx.alive:
            rec.ctx._relay.settings_changed.emit(set(keys))

    def shutdown(self) -> None:
        for rec in self.records():
            if rec.running:
                self._stop(rec)
        self.uninstall_hooks()

    # ---- the store adds and removes plugins while tide runs ----

    def rescan(self) -> list[str]:
        """read the roots again: start what's new and switched on, stop and
        forget what's gone, restart what changed folder (an update) or had
        its plugin.toml edited. returns the slugs that came, went or
        changed."""
        found = discover(self._roots)
        broken_changed = found.broken != self.broken
        self.broken = found.broken
        touched = []
        for slug in [s for s in self._records if s not in found.manifests]:
            rec = self._records.pop(slug)
            if rec.running:
                self._stop(rec)
            touched.append(slug)
        for slug, m in found.manifests.items():
            rec = self._records.get(slug)
            if rec is not None and rec.manifest.path == m.path \
                    and rec.manifest.version == m.version and rec.stamp == _toml_stamp(m):
                rec.overrides = found.overrides.get(slug, "")
                continue
            was_running = rec is not None and rec.running
            if was_running:
                self._stop(rec)
            new = PluginRecord(m, PluginSettings(m, self.settings_dir / f"{slug}.toml"))
            new.overrides = found.overrides.get(slug, "")
            self._records[slug] = new
            touched.append(slug)
            if self.is_enabled(slug):
                self._start(new)
        if touched or broken_changed:
            self.listing_changed.emit()
        return touched

    def installed(self, slug: str) -> bool:
        """after the store unpacked ``slug``: pick it up and switch it on.
        False if it didn't start (its status says why)."""
        self._enabled.pop(slug, None)      # installing is switching it on
        self._save_state()
        self.rescan()
        rec = self._records.get(slug)
        if rec is None:
            return False
        if not rec.running and self.is_enabled(slug):
            return self._start(rec)
        return rec.running

    def release(self, slug: str) -> None:
        """before the store moves ``slug``'s folder: stop it."""
        rec = self._records.get(slug)
        if rec is not None and rec.running:
            self._stop(rec)

    def uninstalled(self, slug: str) -> None:
        """after the store removed ``slug``'s folder."""
        self._enabled.pop(slug, None)
        self._save_state()
        self.rescan()

    # ---- start / stop ----

    def _module_prefix(self, m: Manifest) -> str:
        return f"{MODULE_ROOT}.{m.ident}"

    def _import_entry(self, m: Manifest):
        if m.vendor.is_dir():
            path = str(m.vendor)
            if path not in sys.path:
                sys.path.insert(0, path)
            self._vendor_paths[m.slug] = path
        if MODULE_ROOT not in sys.modules:
            root = types.ModuleType(MODULE_ROOT)
            root.__path__ = []
            sys.modules[MODULE_ROOT] = root
        prefix = self._module_prefix(m)
        pkg = types.ModuleType(prefix)
        pkg.__path__ = [str(m.path)]
        pkg.__package__ = prefix
        sys.modules[prefix] = pkg
        mod_name, cls_name = m.entry.split(":")
        mod = importlib.import_module(f"{prefix}.{mod_name}")
        return getattr(mod, cls_name)

    def _purge_modules(self, m: Manifest) -> None:
        prefix = self._module_prefix(m)
        for name in [n for n in sys.modules if n == prefix or n.startswith(prefix + ".")]:
            del sys.modules[name]
        vendor = self._vendor_paths.pop(m.slug, None)
        if vendor is not None:
            while vendor in sys.path:
                sys.path.remove(vendor)
            sys.path_importer_cache.pop(vendor, None)
            under = vendor + os.sep
            for name, mod in list(sys.modules.items()):
                where = getattr(mod, "__file__", None) or ""
                if where.startswith(under):
                    del sys.modules[name]
        importlib.invalidate_caches()

    def _start(self, rec: PluginRecord) -> bool:
        m = rec.manifest
        if self.paused_run:
            rec.status = "off for this run (tide --no-plugins)"
            self.changed.emit(m.slug)
            return False
        why = CORE_OWNED.get(m.slug) or rec.blocked()
        if why:
            rec.status = why
            self.changed.emit(m.slug)
            return False
        rec.errors.clear()
        ctx = PluginContext(self, m, rec.settings)
        self._write_stamp(m.slug)
        try:
            cls = self._import_entry(m)
            instance = cls()
            rec.ctx = ctx
            instance.start(ctx)
        except Exception as exc:  # noqa: BLE001 - a broken plugin can't take tide down
            log.exception("plugin %s failed to start", m.slug)
            ctx._dispose()
            rec.ctx = None
            rec.instance = None
            self._purge_modules(m)
            self._clear_stamp()
            rec.status = f"crashed: {exc}"[:200]
            self.changed.emit(m.slug)
            self.notice.emit(f"{m.name} didn't start: {exc}"[:160])
            return False
        self._clear_stamp()
        rec.instance = instance
        rec.status = "on"
        self.changed.emit(m.slug)
        log.info("plugin %s on", m.slug)
        return True

    def _stop(self, rec: PluginRecord, *, status: str = "off") -> None:
        m = rec.manifest
        stop = getattr(rec.instance, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:  # noqa: BLE001 - still tear it down
                log.exception("plugin %s failed to stop cleanly", m.slug)
        if rec.ctx is not None:
            rec.ctx._dispose()
        rec.ctx = None
        rec.instance = None
        rec.detail = ""
        self._purge_modules(m)
        rec.status = status
        self.changed.emit(m.slug)
        log.info("plugin %s off", m.slug)

    # ---- safe mode ----

    def _write_stamp(self, slug: str) -> None:
        try:
            self.stamp.parent.mkdir(parents=True, exist_ok=True)
            self.stamp.write_text(slug, encoding="utf-8")
        except OSError:
            pass

    def _clear_stamp(self) -> None:
        try:
            self.stamp.unlink(missing_ok=True)
        except OSError:
            pass

    def _read_stamp(self) -> str:
        try:
            return self.stamp.read_text(encoding="utf-8").strip()
        except OSError:
            return ""

    # ---- errors ----

    def install_hooks(self) -> None:
        """count uncaught exceptions from plugin code (qt slots, timers and
        threads end up here) against the plugin they came from."""
        if self._hooks_installed:
            return
        self._hooks_installed = True
        self._prev_excepthook = sys.excepthook
        self._prev_thread_hook = threading.excepthook

        def hook(exc_type, exc, tb):
            if not self._attribute(exc_type, exc, tb):
                self._prev_excepthook(exc_type, exc, tb)

        def thread_hook(args):
            if not self._attribute(args.exc_type, args.exc_value, args.exc_traceback):
                self._prev_thread_hook(args)

        sys.excepthook = hook
        threading.excepthook = thread_hook

    def uninstall_hooks(self) -> None:
        if not self._hooks_installed:
            return
        sys.excepthook = self._prev_excepthook
        threading.excepthook = self._prev_thread_hook
        self._hooks_installed = False

    def _owner(self, tb) -> PluginRecord | None:
        paths = [(str(r.manifest.path) + os.sep, r) for r in self._records.values() if r.running]
        while tb is not None:
            fname = tb.tb_frame.f_code.co_filename
            for prefix, rec in paths:
                if fname.startswith(prefix):
                    return rec
            tb = tb.tb_next
        return None

    def _attribute(self, exc_type, exc, tb) -> bool:
        rec = self._owner(tb)
        if rec is None:
            return False
        self._plugin_error(rec.manifest.slug, (exc_type, exc, tb))
        return True

    def _plugin_error(self, slug: str, exc_info) -> None:
        """one uncaught error from a plugin: logged the first time, counted
        always. any thread may call this."""
        rec = self._records.get(slug)
        if rec is None:
            return
        exc_type, exc, tb = exc_info
        key = f"{slug}:{exc_type.__name__}:{exc}"
        if key not in self._logged:
            self._logged.add(key)
            log.error("plugin %s: %s: %s", slug, exc_type.__name__, exc, exc_info=exc_info)
        self._write_error(slug, exc_info)
        now = time.monotonic()
        rec.errors.append(now)
        while rec.errors and now - rec.errors[0] > ERROR_WINDOW_S:
            rec.errors.popleft()
        if len(rec.errors) >= ERROR_LIMIT:
            rec.errors.clear()
            self._too_many.emit(slug)

    def error_log(self, slug: str) -> Path:
        return self.data_dir / slug / "errors.log"

    def _write_error(self, slug: str, exc_info) -> None:
        """every error with its traceback, in the plugin's data folder.
        tide's own log goes to whatever terminal started it, which is
        often none, and then a plugin switching itself off left no trace
        (2026-10-19)."""
        import traceback
        path = self.error_log(slug)
        text = (time.strftime("%Y-%m-%d %H:%M:%S ") + threading.current_thread().name + "\n"
                + "".join(traceback.format_exception(*exc_info)) + "\n")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            mode = "a"
            if path.exists() and path.stat().st_size > ERROR_LOG_BYTES:
                mode = "w"
            with open(path, mode, encoding="utf-8") as f:
                f.write(text)
        except OSError:
            pass

    def _switch_off_for_errors(self, slug: str) -> None:
        rec = self._records.get(slug)
        if rec is None or not rec.running:
            return
        self._enabled[slug] = False
        self._save_state()
        self._stop(rec, status="off: it kept failing")
        self.notice.emit(f"{rec.manifest.name} kept failing. turned it off "
                         f"(what went wrong is in {self.error_log(slug)})")


_host: PluginHost | None = None


def host() -> PluginHost | None:
    """the app's host, once app.run made one."""
    return _host


def set_host(h: PluginHost | None) -> None:
    global _host
    _host = h

