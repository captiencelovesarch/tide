"""Features that left tide's core for the plugin store, and the people
who had them set up (design/plugin-store.md; listenbrainz was dropped
instead, 2026-10-21, so a token left in settings.toml just goes with the
next save). Discord presence moved out in 3.0 and came back into core in
tide 4, so it is no longer listed: its old settings keys are core settings
again and a user's setup carries over as it is.

At launch, before anything saves settings.toml (Settings drops keys it
no longer has), ``collect()`` copies a moved feature's old keys into that
plugin's settings file and puts the plugin on a pending list. The store
installs what's pending once it can reach the index, says so in a toast,
and tries again next launch when it can't. Onboarding uses the same list
for the integrations a new user picks.

Each feature is looked at once: after that it's on the ``done`` list, so
uninstalling the plugin later sticks.

tide 4 moved spotify and subsonic / navidrome into the extra sources
plugin. Those don't install on their own: a sign-in is something to say
yes to, so someone who had either set up gets one prompt with an
[install] button (the ``offer`` list), and their server, spotify knobs,
spotify sign-in and librespot pairing wait in the plugin's own folders
for it.
"""
from __future__ import annotations

import logging
import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import config

log = logging.getLogger("tide.plugins")


@dataclass(frozen=True)
class Moved:
    slug: str
    name: str
    # was it set up? (reads the raw settings.toml table)
    used: Callable[[dict], bool]
    # old settings key -> the plugin's setting key
    keys: dict[str, str]
    # the done-list name, when one plugin takes features in two moves
    key: str = ""
    # ask before installing (a prompt with a button) instead of installing
    ask: bool = False
    # copies files the feature kept outside settings.toml (a sign-in) to
    # the plugin's data and cache folders: carry(data_dir, cache_dir)
    carry: Callable[[Path, Path], None] | None = None

    @property
    def done_key(self) -> str:
        return self.key or self.slug


def _customised(raw: dict) -> bool:
    """you made something with the editors: a glyph swap, a rebound key, or
    a theme of your own in ~/.config/tide/themes."""
    if raw.get("glyph_overrides") or raw.get("keymap"):
        return True
    try:
        return any(p.is_dir() for p in config.USER_THEMES_DIR.iterdir())
    except OSError:
        return False


_SLOTS_SHOWN = {"single": 1, "split": 2, "stack": 2, "trio": 3, "quad": 4}


def _tile_shown(*kinds: str) -> Callable[[dict], bool]:
    """one of ``kinds`` in a visualizer slot the layout actually shows
    (a quad's fourth tile is no pick when the layout is a stack)."""
    def used(raw: dict) -> bool:
        layout = raw.get("visualizer_layout", "stack")
        shown = _SLOTS_SHOWN.get(layout if isinstance(layout, str) else "", 2)
        return any(raw.get(f"visualizer_tile_{i}") in kinds for i in range(1, shown + 1))
    return used


def _source_on(*slugs: str, needs: str = "") -> Callable[[dict], bool]:
    """one of ``slugs`` switched on in the source panel and, with
    ``needs``, that setting filled in (or the source was the active one:
    local files on the default ~/Music had no folder saved)."""
    def used(raw: dict) -> bool:
        on = raw.get("sources_enabled")
        if not isinstance(on, dict) or not any(on.get(s) is True for s in slugs):
            return False
        if not needs or raw.get("active_source") in slugs:
            return True
        return bool(str(raw.get(needs, "") or "").strip())
    return used


def _legacy_spotify() -> tuple[Path, Path]:
    """where tide 3 kept the spotify sign-in and librespot's pairing."""
    return config.signin_dir() / "spotify.json", config.CACHE_DIR / "librespot"


def _servers_used(raw: dict) -> bool:
    """a subsonic / navidrome server filled in, or a spotify sign-in."""
    if all(str(raw.get(k, "") or "").strip()
           for k in ("subsonic_url", "subsonic_user", "subsonic_pass")):
        return True
    return _legacy_spotify()[0].is_file()


def _copy_private(src: Path, dest: Path) -> None:
    if dest.exists() or not src.is_file():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        dest.parent.chmod(0o700)
    except OSError:
        pass
    shutil.copyfile(src, dest)
    dest.chmod(0o600)


def _carry_spotify(data_dir: Path, cache_dir: Path) -> None:
    """the sign-in and librespot's pairing, copied (tide 3's copies stay
    put, so going back to tide 3 still works)."""
    signin, librespot = _legacy_spotify()
    _copy_private(signin, data_dir / "spotify.json")
    _copy_private(librespot / "credentials.json", cache_dir / "librespot" / "credentials.json")


MOVED: tuple[Moved, ...] = (
    Moved("extra-sources", "extra sources", _source_on("soundcloud", "bandcamp", "mixcloud"), {}),
    Moved("powertools", "tide powertools", _customised, {}),
    # precise lyric timing left the store with tide 4: word timing comes
    # from the lyric sources now, so lyrics_precise brings nothing back
    Moved("vis-tiles", "more visualizer tiles",
          _tile_shown("river", "spectrogram", "halo", "tapper"), {
              "visualizer_river_view": "river_view",
              "visualizer_spectrogram_history": "spectrogram_history",
              "visualizer_spectrogram_contrast": "spectrogram_contrast",
              "visualizer_halo_spokes": "halo_spokes",
              "visualizer_halo_punch": "halo_punch",
              "visualizer_tapper_target": "tapper_target",
              "visualizer_tapper_window": "tapper_window",
              "visualizer_tapper_offset": "tapper_offset",
          }),
    Moved("local-files", "local files", _source_on("local", needs="local_music_dir"), {
        "local_music_dir": "folder",
        "local_auto_index": "watch",
    }),
    # tide 4: spotify and your own server join soundcloud & co.
    Moved("extra-sources", "extra sources", _servers_used, {
        "subsonic_url": "subsonic_url",
        "subsonic_user": "subsonic_user",
        "subsonic_pass": "subsonic_pass",
        "subsonic_auth_style": "subsonic_auth_style",
        "spotify_bitrate": "spotify_bitrate",
        "spotify_audio_device": "spotify_device",
        "spotify_connect_enabled": "spotify_connect",
    }, key="extra-sources:servers", ask=True, carry=_carry_spotify),
)
_BY_SLUG = {m.slug: m for m in MOVED}

# the first version of a plugin that has what a prompt offers: an older
# index (the new version not out yet) leaves the prompt for later
OFFER_VERSION: dict[str, str] = {"extra-sources": "2.0.0"}

# sources that left core, and the plugin that brings each back
SOURCE_PLUGINS: dict[str, str] = {
    "soundcloud": "extra-sources",
    "bandcamp": "extra-sources",
    "mixcloud": "extra-sources",
    "subsonic": "extra-sources",
    "spotify": "extra-sources",
    "local": "local-files",
}


@dataclass
class Pending:
    install: list[str]
    moved: list[str]       # installs that get the "is a plugin now" toast
    done: list[str]
    offer: list[str] = None  # plugins to ask about once (Moved.ask)

    def __post_init__(self) -> None:
        if self.offer is None:
            self.offer = []


def _read_pending(path: Path) -> Pending:
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        raw = {}

    def strs(key: str) -> list[str]:
        v = raw.get(key, [])
        return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
    return Pending(strs("install"), strs("moved"), strs("done"), strs("offer"))


def _write_pending(path: Path, p: Pending) -> None:
    from .plugin_host import _toml_value, _write_private
    lines = [f"{k} = {_toml_value(v)}" for k, v in
             (("install", p.install), ("moved", p.moved), ("done", p.done),
              ("offer", p.offer))]
    _write_private(path, "# plugins tide will install from the store once it can\n"
                   + "\n".join(lines) + "\n")


def _write_settings(path: Path, values: dict) -> None:
    """seed a plugin's settings file with ``values``. a key the file has
    already keeps its value (a reinstall after a downgrade mustn't
    overwrite what the user set since); the rest are added."""
    from .plugin_host import _toml_value, _write_private
    if not values:
        return
    have: dict = {}
    if path.exists():
        try:
            with open(path, "rb") as f:
                have = tomllib.load(f)
        except (OSError, tomllib.TOMLDecodeError):
            return
    merged = {**values, **have}
    if merged == have:
        return
    _write_private(path, "\n".join(f"{k} = {_toml_value(v)}" for k, v in merged.items()) + "\n")


def collect(settings_file: Path | None = None, settings_dir: Path | None = None,
            pending_file: Path | None = None, data_dir: Path | None = None,
            cache_dir: Path | None = None) -> list[str]:
    """carry moved features' settings over; returns the slugs it queued
    (to install, or to ask about)."""
    settings_file = settings_file or config.SETTINGS_FILE
    settings_dir = settings_dir or config.PLUGIN_SETTINGS_DIR
    pending_file = pending_file or config.PLUGIN_PENDING_FILE
    data_dir = data_dir or config.PLUGIN_DATA_DIR
    cache_dir = cache_dir or config.PLUGIN_CACHE_DIR
    try:
        with open(settings_file, "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    p = _read_pending(pending_file)
    queued = []
    looked = False
    for m in MOVED:
        if m.done_key in p.done:
            continue
        p.done.append(m.done_key)
        looked = True
        try:
            used = m.used(raw)
        except Exception:  # noqa: BLE001 - a bad check mustn't stop the launch
            log.exception("couldn't tell whether %s was set up", m.done_key)
            used = False
        if not used:
            continue
        values = {new: raw[old] for old, new in m.keys.items() if old in raw}
        _write_settings(settings_dir / f"{m.slug}.toml", values)
        if m.carry is not None:
            try:
                m.carry(data_dir / m.slug, cache_dir / m.slug)
            except OSError:
                log.exception("couldn't carry %s's files over", m.done_key)
        if m.ask:
            if m.slug not in p.offer:
                p.offer.append(m.slug)
            queued.append(m.slug)
            log.info("%s moved to the plugin store; tide will offer it", m.done_key)
            continue
        if m.slug not in p.install:
            p.install.append(m.slug)
            p.moved.append(m.slug)
        queued.append(m.slug)
        log.info("%s moved to the plugin store; it'll be installed", m.slug)
    if looked:
        _write_pending(pending_file, p)
    return queued


def queue_install(slug: str, values: dict | None = None, *, settings_dir: Path | None = None,
                  pending_file: Path | None = None) -> None:
    """install ``slug`` from the store as soon as it can (onboarding's
    integrations step). ``values`` seed its settings."""
    settings_dir = settings_dir or config.PLUGIN_SETTINGS_DIR
    pending_file = pending_file or config.PLUGIN_PENDING_FILE
    p = _read_pending(pending_file)
    if slug not in p.install:
        p.install.append(slug)
    if slug not in p.done:
        p.done.append(slug)
    _write_settings(settings_dir / f"{slug}.toml", dict(values or {}))
    _write_pending(pending_file, p)


def pending(pending_file: Path | None = None) -> Pending:
    return _read_pending(pending_file or config.PLUGIN_PENDING_FILE)


def finished(slug: str, pending_file: Path | None = None) -> None:
    """``slug`` is installed (or was already): off the list."""
    pending_file = pending_file or config.PLUGIN_PENDING_FILE
    p = _read_pending(pending_file)
    if slug in p.install or slug in p.moved:
        p.install = [s for s in p.install if s != slug]
        p.moved = [s for s in p.moved if s != slug]
        _write_pending(pending_file, p)


def offered(slug: str, pending_file: Path | None = None) -> None:
    """the prompt for ``slug`` was shown (or isn't needed): never again."""
    pending_file = pending_file or config.PLUGIN_PENDING_FILE
    p = _read_pending(pending_file)
    if slug in p.offer:
        p.offer = [s for s in p.offer if s != slug]
        _write_pending(pending_file, p)


def offer_line(slug: str) -> str:
    """what the one-time prompt says."""
    if slug == "extra-sources":
        return ("spotify and subsonic moved to the extra sources plugin. "
                "your server and sign-in are kept for it.")
    m = _BY_SLUG.get(slug)
    return f"{m.name if m else slug} is a plugin now. your setup is kept for it."


def missing_source_line(source: str) -> str:
    """what to say when a song's source isn't here: which plugin plays it."""
    plugin = SOURCE_PLUGINS.get(source)
    m = _BY_SLUG.get(plugin or "")
    if m is None:
        return f"nothing here plays {source} songs"
    return f"that song needs the {m.name} plugin. it's in the store"


def toast_for(slug: str, moved: bool, name: str) -> str:
    if moved and slug in _BY_SLUG:
        return f"{_BY_SLUG[slug].name} is a plugin now. we installed it for you."
    return f"installed {name}"


# the discord plugin's settings -> the core settings that replaced them
_DISCORD_KEYS = {
    "app_id": "discord_app_id",
    "lyrics": "discord_lyrics_enabled",
    "censor": "discord_censor",
    "details_template": "discord_details_template",
    "state_template": "discord_state_template",
    "show_paused": "discord_show_paused",
    "show_progress": "discord_show_progress",
    "activity_type": "discord_activity_type",
    "status_display": "discord_status_display",
    "links": "discord_links",
    "hidden": "discord_hidden",
    "hide_local": "discord_hide_local",
}


def adopt_discord_plugin(s, settings_dir: Path | None = None, stamp: Path | None = None) -> list[str]:
    """Discord presence is core again and the store plugin no longer
    starts (plugin_host.CORE_OWNED). Someone who had set the plugin up
    keeps what they had: its settings file becomes core settings, once,
    and presence is on if it was working (an id was set). Changes ``s`` and
    returns the field names it set, for the caller to save. Does nothing
    when the core settings already say something about discord."""
    settings_dir = settings_dir or config.PLUGIN_SETTINGS_DIR
    stamp = stamp or (config.CONFIG_DIR / "discord-adopted")
    if stamp.exists():
        return []
    try:
        stamp.parent.mkdir(parents=True, exist_ok=True)
        stamp.write_text("the discord plugin's settings were looked at once\n", encoding="utf-8")
    except OSError:
        return []
    if s.discord_enabled or s.discord_app_id:
        return []
    try:
        with open(settings_dir / "discord.toml", "rb") as f:
            raw = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    app_id = str(raw.get("app_id", "") or "").strip()
    if not app_id:
        return []
    changed = []
    for old, new in _DISCORD_KEYS.items():
        if old in raw and isinstance(raw[old], type(getattr(s, new))):
            setattr(s, new, raw[old])
            changed.append(new)
    s.discord_enabled = True
    changed.append("discord_enabled")
    log.info("the discord plugin's setup became tide's own discord settings")
    return changed
