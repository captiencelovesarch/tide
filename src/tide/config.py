"""XDG paths and where the app keeps its state."""
from __future__ import annotations

import os
import sys
from pathlib import Path


APP_NAME = "tide"

# Set by the flatpak runtime. Inside that sandbox a few things move: the
# single-instance socket, the mpris bus name, the desktop file name, and
# flathub owns updates.
FLATPAK_ID: str | None = os.environ.get("FLATPAK_ID") or None


def in_flatpak() -> bool:
    return FLATPAK_ID is not None


def _xdg(env: str, default: str) -> Path:
    return Path(os.environ.get(env) or Path.home() / default)


if sys.platform == "win32":
    # An XDG variable still wins (tests set them), else the usual Windows
    # spots: config and data roam, cache stays on this machine.
    _roaming = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming")
    _local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    _DEFAULT_CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or _roaming) / APP_NAME
    DATA_DIR: Path = Path(os.environ.get("XDG_DATA_HOME") or _roaming) / APP_NAME
    CACHE_DIR: Path = (
        Path(os.environ["XDG_CACHE_HOME"]) / APP_NAME
        if os.environ.get("XDG_CACHE_HOME")
        else _local / APP_NAME / "cache"
    )
elif sys.platform == "darwin":
    # An XDG variable still wins, else where a Mac keeps an app's files:
    # settings and data in Application Support, cache in Caches. Time
    # Machine skips Caches.
    _support = Path.home() / "Library" / "Application Support"
    _DEFAULT_CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or _support) / APP_NAME
    DATA_DIR: Path = Path(os.environ.get("XDG_DATA_HOME") or _support) / APP_NAME
    CACHE_DIR: Path = (Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / "Library" / "Caches")
                       / APP_NAME)
else:
    _DEFAULT_CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / APP_NAME
    CACHE_DIR: Path = _xdg("XDG_CACHE_HOME", ".cache") / APP_NAME
    DATA_DIR: Path = _xdg("XDG_DATA_HOME", ".local/share") / APP_NAME

# TIDE_CONFIG_DIR moves tide's own config folder (a dev build on a copy of
# your config). Moving XDG_CONFIG_HOME instead hides every browser's
# profile from the cookie import too. Sign-ins stay in the real folder:
# youtube music rotates its cookies, so a copy of them goes stale the
# moment the other tide rotates, and the copy showed "token expired".
_SIGNIN_DIR: Path | None = (_DEFAULT_CONFIG_DIR
                            if os.environ.get("TIDE_CONFIG_DIR") else None)
CONFIG_DIR: Path = (Path(os.environ["TIDE_CONFIG_DIR"]).expanduser()
                    if os.environ.get("TIDE_CONFIG_DIR")
                    else _DEFAULT_CONFIG_DIR)


def signin_dir() -> Path:
    """where sign-ins live: CONFIG_DIR, unless TIDE_CONFIG_DIR moved it."""
    return _SIGNIN_DIR if _SIGNIN_DIR is not None else CONFIG_DIR


OAUTH_FILE: Path = signin_dir() / "oauth.json"
BROWSER_AUTH_FILE: Path = signin_dir() / "browser.json"
WEBVIEW_PROFILE_DIR: Path = DATA_DIR / "webview"
SETTINGS_FILE: Path = CONFIG_DIR / "settings.toml"
STREAM_CACHE_FILE: Path = CACHE_DIR / "streams.json"
ART_CACHE_DIR: Path = CACHE_DIR / "art"
LYRICS_CACHE_DIR: Path = CACHE_DIR / "lyrics"
USER_THEMES_DIR: Path = CONFIG_DIR / "themes"
SESSION_FILE: Path = CACHE_DIR / "session.json"
HISTORY_FILE: Path = CACHE_DIR / "history.jsonl"
# plugins (see design/plugins.md): which are on, each one's settings, its
# own data, and the safe-mode stamp a plugin start leaves behind until it
# finishes
USER_PLUGINS_DIR: Path = CONFIG_DIR / "plugins"
PLUGIN_STATE_FILE: Path = CONFIG_DIR / "plugins.toml"
PLUGIN_SETTINGS_DIR: Path = CONFIG_DIR / "plugin-settings"
# A dev build on a copy of your config (TIDE_CONFIG_DIR) keeps its own
# plugins too: what the store installed, their data, the store's index
# and downloads, the start stamp. Shared, uninstalling a plugin in the
# dev build took it out of your everyday tide as well, and each tide's
# store index overwrote the other's (2026-11-09).
_PLUGIN_STATE: Path | None = (CONFIG_DIR / "plugin-state"
                              if os.environ.get("TIDE_CONFIG_DIR") else None)
PLUGIN_DATA_DIR: Path = (_PLUGIN_STATE / "data" if _PLUGIN_STATE is not None
                         else DATA_DIR / "plugins")
PLUGIN_CACHE_DIR: Path = (_PLUGIN_STATE / "cache" if _PLUGIN_STATE is not None
                          else CACHE_DIR / "plugins")
PLUGIN_START_STAMP: Path = (_PLUGIN_STATE / "starting" if _PLUGIN_STATE is not None
                            else CACHE_DIR / "plugin-starting")
# what the store installed (store.py); its downloads, previews and the
# signed index it read last live under PLUGIN_CACHE_DIR
PLUGIN_STORE_DIR: Path = PLUGIN_DATA_DIR / "installed"
# on windows and macos config and data are one folder, so "plugins" there
# is already the store's (installed/ and each plugin's data). your own go
# beside it, or each of those folders shows up as a plugin that won't read
if USER_PLUGINS_DIR == PLUGIN_DATA_DIR:
    USER_PLUGINS_DIR = CONFIG_DIR / "my-plugins"
# plugins to install once the store answers (plugin_migrate.py)
PLUGIN_PENDING_FILE: Path = CONFIG_DIR / "plugins-pending.toml"


def ensure_dirs() -> None:
    for d in (CONFIG_DIR, CACHE_DIR, DATA_DIR, ART_CACHE_DIR, LYRICS_CACHE_DIR, USER_THEMES_DIR, WEBVIEW_PROFILE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    # Tighten the three top-level state roots to owner-only. CONFIG_DIR holds
    # tokens/passwords; CACHE_DIR and DATA_DIR are just as sensitive — a
    # plugin's helper (the extra sources plugin's librespot) can write a
    # reusable credential file under CACHE_DIR at its own 0644, and a co-user on a distro with 0755 home
    # dirs could read it through a world-traversable cache tree. Hardening
    # the directory boundary (not just per-file modes) closes that whether or
    # not every writer remembers to chmod its own files.
    for d in (CONFIG_DIR, CACHE_DIR, DATA_DIR):
        try:
            d.chmod(0o700)
        except OSError:
            pass
