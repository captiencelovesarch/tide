"""The plugin store: the signed index, downloads, install and uninstall.
design/plugin-store.md is the why. It lists two kinds of entry: plugins
(code, installed under <data>/plugins/installed) and themes (a zip with
one theme folder, installed into the user themes dir, never any code).

The index is one json file plus ``index.json.sig``, an ed25519 signature
of its exact bytes. tide has the public key built in and refuses an index
that doesn't check. Everything else the store fetches (zips, banners,
icons, previews) carries a sha256 in that signed index, so one signature
covers all of it.

No qt in here: the store page runs these off the gui thread. Every
``StoreError`` carries a line that can go straight into the ui.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import stat
import tempfile
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Callable

from . import config

INDEX_URL = ("https://github.com/captiencelovesarch/tide-plugins/releases/download/"
             "index/index.json")
# raw ed25519 public key, hex. its private half is offline with the user;
# losing it means a new key and a tide release (design/plugin-store.md)
PUBLIC_KEY = "f77fcd76d92842b317cd66e3772a3c30c2541cd5253547f8299ad816ccbe39c8"
# dev and tests only: point tide at another index and key. anything that
# can set these can already edit ~/.bashrc, so they're no new way in.
INDEX_ENV = "TIDE_STORE_INDEX"
KEY_ENV = "TIDE_STORE_KEY"

FORMAT = 1
CATEGORIES = ("sources", "lyrics", "visuals", "hardware", "tools")
# "installed" is the store's own folder under <data>/plugins/
RESERVED_SLUGS = frozenset({"installed"})

INDEX_MAX_BYTES = 2 * 1024 * 1024
ASSET_MAX_BYTES = 24 * 1024 * 1024
UNPACKED_MAX_BYTES = 400 * 1024 * 1024
UNPACKED_MAX_FILES = 20_000
TIMEOUT_S = 20
UA = "tide-plugin-store"

# a theme is small: a toml, a stylesheet, a few pictures. these caps are
# what stops "a theme" from being a way to fill the disk
THEME_ZIP_MAX_BYTES = 16 * 1024 * 1024       # the download, as the index declares it
THEME_UNPACKED_MAX_BYTES = 24 * 1024 * 1024
THEME_TOML_MAX_BYTES = 128 * 1024
THEME_QSS_MAX_BYTES = 512 * 1024
THEME_IMAGE_MAX_BYTES = 8 * 1024 * 1024
THEME_MAX_FILES = 64
THEME_MAX_DEPTH = 3                          # folders below the theme's own, plus the file
THEME_IMAGE_TYPES = {                        # extension -> what its first bytes must be
    ".png": (b"\x89PNG\r\n\x1a\n",),
    ".jpg": (b"\xff\xd8\xff",),
    ".jpeg": (b"\xff\xd8\xff",),
    ".gif": (b"GIF87a", b"GIF89a"),
    ".webp": (b"RIFF",),
}
# written next to a theme tide installed, so tide knows which folders in
# the themes dir are its own to update and remove. never part of a zip
THEME_MARKER = ".tide-store.json"
THEME_STAGING = ".store-staging"

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
# a version ends up in a file name, so it can't carry a path
_THEME_VERSION_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,31}$")


class StoreError(Exception):
    """something went wrong; ``str()`` is one line for the ui."""


NO_NETWORK = "couldn't reach the store"
BAD_INDEX = "the store's list didn't check out, so tide isn't using it"
NOT_SET_UP = "the store isn't set up in this build"
DAMAGED = "the download was damaged, try again"
ESCAPES = "that plugin's zip tries to write outside its folder. not installed"
MISMATCH = "that plugin doesn't match the store's list. not installed"
THEME_ESCAPES = "that theme's zip tries to write outside its folder. not installed"
THEME_FILES = "that theme has files a theme can't have. not installed"
THEME_TOO_BIG = "that theme is too big. not installed"
THEME_STYLE = "that theme's styling reaches outside the theme. not installed"
THEME_UNREADABLE = "that theme's files can't be read. not installed"
THEME_MISMATCH = "that theme doesn't match the store's list. not installed"


# ---------------------------------------------------------------------------
# the index
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Asset:
    url: str
    sha256: str


@dataclass(frozen=True)
class Need:
    what: str
    check: str = ""
    how: str = ""
    # a hard need greys the install button out ("only works on kde plasma")
    hard: bool = False
    hard_note: str = ""


@dataclass(frozen=True)
class Preview:
    kind: str           # clip / image
    asset: Asset


@dataclass(frozen=True)
class Entry:
    slug: str
    name: str
    blurb: str
    version: str
    api: int
    url: str
    sha256: str
    size: int
    repo: str
    banner: Asset                       # the grid cut, no text
    banner_full: Asset | None = None    # logo + "<plugin> × tide"
    banner_motion: Asset | None = None  # the capture frame moving
    about: str = ""
    min_tide: str = ""
    uses: tuple[str, ...] = ()
    needs: tuple[Need, ...] = ()
    author: str = ""
    official: bool = False
    category: str = "tools"
    icon: Asset | None = None
    icon_filled: Asset | None = None
    previews: tuple[Preview, ...] = ()
    added: str = ""                     # yyyy-mm-dd, for "new"


@dataclass(frozen=True)
class Featured:
    slug: str
    note: str
    until: date | None


@dataclass(frozen=True)
class ThemeEntry:
    """A theme in the index. Its swatch colours are in the signed index so
    the card can be drawn before anything is downloaded."""
    slug: str
    name: str
    blurb: str
    version: str
    url: str
    sha256: str
    size: int
    repo: str
    colors: tuple[str, ...]             # "#rrggbb", background first
    author: str = ""
    official: bool = False
    about: str = ""
    min_tide: str = ""
    aesthetic: str = ""                 # brutalist / modern, or "" when it doesn't say
    added: str = ""


@dataclass
class Index:
    generated: str
    entries: dict[str, Entry] = field(default_factory=dict)
    themes: dict[str, ThemeEntry] = field(default_factory=dict)
    featured: Featured | None = None
    skipped: list[str] = field(default_factory=list)   # entries that didn't parse

    def entry(self, slug: str) -> Entry | None:
        return self.entries.get(slug)

    def theme(self, slug: str) -> ThemeEntry | None:
        return self.themes.get(slug)


def index_url() -> str:
    return os.environ.get(INDEX_ENV, "").strip() or INDEX_URL


def public_key() -> str:
    return os.environ.get(KEY_ENV, "").strip() or PUBLIC_KEY


def verify(data: bytes, sig: bytes, key_hex: str) -> None:
    """raise unless ``sig`` is ``key_hex``'s signature of ``data``."""
    if not key_hex:
        raise StoreError(NOT_SET_UP)
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(key_hex))
    except ValueError:
        raise StoreError(NOT_SET_UP) from None
    sig = sig.strip()
    try:
        # the sig file may be raw (64 bytes) or hex text
        raw = sig if len(sig) == 64 else bytes.fromhex(sig.decode("ascii"))
        key.verify(raw, data)
    except (InvalidSignature, ValueError, UnicodeDecodeError):
        raise StoreError(BAD_INDEX) from None


def _asset(raw, *, required: bool = False) -> Asset | None:
    if raw is None and not required:
        return None
    if isinstance(raw, dict):
        url, sha = raw.get("url"), str(raw.get("sha256", "")).lower()
        if isinstance(url, str) and _url_ok(url) and _SHA_RE.match(sha):
            return Asset(url, sha)
    raise ValueError("an image needs a url and a sha256")


def _url_ok(url: str) -> bool:
    scheme = urllib.parse.urlsplit(url).scheme
    return scheme == "https" or (scheme in ("file", "http") and bool(os.environ.get(INDEX_ENV)))


def _str(raw: dict, key: str, *, required: bool = True) -> str:
    v = raw.get(key, "")
    if not isinstance(v, str) or (required and not v.strip()):
        raise ValueError(f"needs {key}")
    return v


def _entry(raw) -> Entry:
    if not isinstance(raw, dict):
        raise ValueError("not a table")
    slug = _str(raw, "slug")
    if not _SLUG_RE.match(slug) or slug in RESERVED_SLUGS:
        raise ValueError(f"bad slug {slug!r}")
    api, size = raw.get("api"), raw.get("size")
    if not isinstance(api, int) or isinstance(api, bool):
        raise ValueError("needs api")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise ValueError("needs size")
    sha = _str(raw, "sha256").lower()
    if not _SHA_RE.match(sha):
        raise ValueError("bad sha256")
    url = _str(raw, "url")
    repo = _str(raw, "repo")
    if not _url_ok(url):
        raise ValueError("bad url")
    if urllib.parse.urlsplit(repo).scheme != "https":
        raise ValueError("bad repo")
    banner = raw.get("banner")
    if not isinstance(banner, dict):
        raise ValueError("no banner, no store entry")
    needs = []
    for n in raw.get("needs", []) or []:
        if not isinstance(n, dict) or not isinstance(n.get("what"), str):
            raise ValueError("bad need")
        needs.append(Need(what=n["what"], check=str(n.get("check", "")), how=str(n.get("how", "")),
                          hard=bool(n.get("hard", False)), hard_note=str(n.get("hard_note", ""))))
    previews = []
    for p in raw.get("previews", []) or []:
        if not isinstance(p, dict) or p.get("kind") not in ("clip", "image"):
            raise ValueError("bad preview")
        previews.append(Preview(p["kind"], _asset(p, required=True)))
    category = str(raw.get("category", "tools"))
    uses = raw.get("uses", []) or []
    if not all(isinstance(u, str) for u in uses):
        raise ValueError("bad uses")
    return Entry(
        slug=slug, name=_str(raw, "name"), blurb=_str(raw, "blurb"),
        version=_str(raw, "version"), api=api, url=url, sha256=sha, size=size, repo=repo,
        banner=_asset(banner.get("grid"), required=True),
        banner_full=_asset(banner.get("full")), banner_motion=_asset(banner.get("motion")),
        about=_str(raw, "about", required=False), min_tide=_str(raw, "min_tide", required=False),
        uses=tuple(uses), needs=tuple(needs), author=_str(raw, "author", required=False),
        official=bool(raw.get("official", False)),
        category=category if category in CATEGORIES else "tools",
        icon=_asset(raw.get("icon")), icon_filled=_asset(raw.get("icon_filled")),
        previews=tuple(previews), added=_str(raw, "added", required=False),
    )


def _theme_entry(raw) -> ThemeEntry:
    if not isinstance(raw, dict):
        raise ValueError("not a table")
    slug = _str(raw, "slug")
    if not _SLUG_RE.match(slug):
        raise ValueError(f"bad slug {slug!r}")
    size = raw.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size <= THEME_ZIP_MAX_BYTES:
        raise ValueError("needs size")
    sha = _str(raw, "sha256").lower()
    if not _SHA_RE.match(sha):
        raise ValueError("bad sha256")
    url, repo = _str(raw, "url"), _str(raw, "repo")
    if not _url_ok(url):
        raise ValueError("bad url")
    if urllib.parse.urlsplit(repo).scheme != "https":
        raise ValueError("bad repo")
    colors = raw.get("colors")
    if (not isinstance(colors, list) or not 3 <= len(colors) <= 6
            or not all(isinstance(c, str) and _HEX_RE.match(c) for c in colors)):
        raise ValueError("needs 3 to 6 colors like #1a1a1a")
    aesthetic = str(raw.get("aesthetic", "")).strip().lower()
    version = _str(raw, "version")
    if not _THEME_VERSION_RE.match(version):
        raise ValueError("bad version")
    return ThemeEntry(
        slug=slug, name=_str(raw, "name"), blurb=_str(raw, "blurb"),
        version=version, url=url, sha256=sha, size=size, repo=repo,
        colors=tuple(c.lower() for c in colors),
        author=_str(raw, "author", required=False), official=bool(raw.get("official", False)),
        about=_str(raw, "about", required=False), min_tide=_str(raw, "min_tide", required=False),
        aesthetic=aesthetic if aesthetic in ("brutalist", "modern") else "",
        added=_str(raw, "added", required=False),
    )


def parse_index(data: bytes, sig: bytes, key_hex: str | None = None) -> Index:
    """check the signature, then read the index. one bad entry is
    skipped, not the whole store."""
    verify(data, sig, public_key() if key_hex is None else key_hex)
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise StoreError(BAD_INDEX) from None
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise StoreError("the store has moved on. update tide to see it")
    out = Index(generated=str(raw.get("generated", "")))
    for item in raw.get("plugins", []) or []:
        try:
            e = _entry(item)
        except ValueError as exc:
            slug = item.get("slug", "?") if isinstance(item, dict) else "?"
            out.skipped.append(f"{slug}: {exc}")
            continue
        out.entries[e.slug] = e
    # themes are their own list, so a tide from before them reads the same
    # index and just sees no themes
    for item in raw.get("themes", []) or []:
        try:
            t = _theme_entry(item)
        except ValueError as exc:
            slug = item.get("slug", "?") if isinstance(item, dict) else "?"
            out.skipped.append(f"theme {slug}: {exc}")
            continue
        out.themes[t.slug] = t
    feat = raw.get("featured")
    if isinstance(feat, dict) and isinstance(feat.get("slug"), str):
        until = None
        try:
            until = date.fromisoformat(str(feat.get("until", "")))
        except ValueError:
            pass
        out.featured = Featured(feat["slug"], str(feat.get("note", "")), until)
    return out


def pick_featured(index: Index, today: date | None = None) -> tuple[Entry, str, str] | None:
    """(entry, label, note) for the tile on top. past ``until`` (a missed
    week) it's the newest plugin, labelled new, never a stale pick."""
    today = today or date.today()
    f = index.featured
    if f is not None and f.until is not None and today <= f.until and f.slug in index.entries:
        return index.entries[f.slug], "plugin of the week", f.note
    if not index.entries:
        return None
    newest = max(index.entries.values(), key=lambda e: (e.added, e.slug))
    return newest, "new", newest.blurb


# ---------------------------------------------------------------------------
# fetching
# ---------------------------------------------------------------------------

def _open(url: str):
    scheme = urllib.parse.urlsplit(url).scheme
    if scheme not in ("https", "http", "file"):
        raise StoreError(NO_NETWORK)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        return urllib.request.urlopen(req, timeout=TIMEOUT_S)
    except (urllib.error.URLError, OSError, ValueError):
        raise StoreError(NO_NETWORK) from None


def _read_capped(url: str, limit: int) -> bytes:
    with _open(url) as resp:
        try:
            data = resp.read(limit + 1)
        except OSError:
            raise StoreError(NO_NETWORK) from None
    if len(data) > limit:
        raise StoreError(BAD_INDEX)
    return data


def index_cache(cache_dir: Path | None = None) -> Path:
    return (cache_dir or config.PLUGIN_CACHE_DIR) / "index"


def fetch_index(cache_dir: Path | None = None, url: str | None = None,
                key_hex: str | None = None) -> Index:
    """the index from the network, checked, and kept for offline use."""
    if not (public_key() if key_hex is None else key_hex):
        raise StoreError(NOT_SET_UP)
    url = url or index_url()
    data = _read_capped(url, INDEX_MAX_BYTES)
    sig = _read_capped(url + ".sig", 4096)
    index = parse_index(data, sig, key_hex)
    folder = index_cache(cache_dir)
    folder.mkdir(parents=True, exist_ok=True)
    _write_atomic(folder / "index.json", data)
    _write_atomic(folder / "index.json.sig", sig)
    return index


def cached_index(cache_dir: Path | None = None, key_hex: str | None = None) -> Index | None:
    """the last index that checked out, checked again (the cache is just
    files; a changed one is refused like a bad download)."""
    folder = index_cache(cache_dir)
    try:
        data = (folder / "index.json").read_bytes()
        sig = (folder / "index.json.sig").read_bytes()
    except OSError:
        return None
    try:
        return parse_index(data, sig, key_hex)
    except StoreError:
        return None


def index_age(cache_dir: Path | None = None) -> float | None:
    """seconds since the cached index was fetched, or None."""
    try:
        return max(0.0, time.time() - (index_cache(cache_dir) / "index.json").stat().st_mtime)
    except OSError:
        return None


def _write_atomic(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _download(url: str, sha256: str, dest: Path, limit: int,
              on_progress: Callable[[int, int], None] | None = None,
              total: int = 0) -> Path:
    """stream ``url`` to ``dest``, refusing anything over ``limit`` bytes
    or whose sha256 isn't ``sha256``."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h = hashlib.sha256()
    done = 0
    try:
        with _open(url) as resp, open(part, "wb") as out:
            while True:
                try:
                    chunk = resp.read(64 * 1024)
                except OSError:
                    raise StoreError(NO_NETWORK) from None
                if not chunk:
                    break
                done += len(chunk)
                if done > limit:
                    raise StoreError(DAMAGED)
                h.update(chunk)
                out.write(chunk)
                if on_progress is not None:
                    on_progress(done, total or limit)
        if h.hexdigest() != sha256:
            raise StoreError(DAMAGED)
        os.replace(part, dest)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    return dest


def download(entry: Entry | ThemeEntry, downloads_dir: Path | None = None,
             on_progress: Callable[[int, int], None] | None = None) -> Path:
    """the plugin's (or theme's) zip, checked against the signed index."""
    folder = downloads_dir or (config.PLUGIN_CACHE_DIR / "downloads")
    # a plugin and a theme can share a slug and a version
    kind = "theme-" if isinstance(entry, ThemeEntry) else ""
    dest = folder / f"{kind}{entry.slug}-{entry.version}.zip"
    path = _download(entry.url, entry.sha256, dest, entry.size, on_progress, entry.size)
    if path.stat().st_size != entry.size:
        path.unlink(missing_ok=True)
        raise StoreError(DAMAGED)
    return path


def asset_path(asset: Asset, cache_dir: Path | None = None) -> Path | None:
    """a cached banner / icon / preview, if it's here already."""
    folder = (cache_dir or config.PLUGIN_CACHE_DIR) / "previews"
    suffix = PurePosixPath(urllib.parse.urlsplit(asset.url).path).suffix[:8] or ".bin"
    path = folder / f"{asset.sha256}{suffix}"
    return path if path.is_file() else None


def fetch_asset(asset: Asset, cache_dir: Path | None = None) -> Path:
    """a banner, icon or preview, fetched once and kept by its checksum."""
    hit = asset_path(asset, cache_dir)
    if hit is not None:
        return hit
    folder = (cache_dir or config.PLUGIN_CACHE_DIR) / "previews"
    suffix = PurePosixPath(urllib.parse.urlsplit(asset.url).path).suffix[:8] or ".bin"
    return _download(asset.url, asset.sha256, folder / f"{asset.sha256}{suffix}", ASSET_MAX_BYTES)


# ---------------------------------------------------------------------------
# unpacking, installing, uninstalling
# ---------------------------------------------------------------------------

def _safe_names(zf: zipfile.ZipFile, *, escapes: str = ESCAPES, too_big: str = DAMAGED,
                too_many: str = ESCAPES,
                max_files: int = UNPACKED_MAX_FILES, max_bytes: int = UNPACKED_MAX_BYTES,
                ) -> list[tuple[zipfile.ZipInfo, PurePosixPath]]:
    """every member with its path, or StoreError if any of them could land
    outside the plugin's folder (``..``, absolute, a symlink, a device)."""
    out = []
    total = 0
    infos = zf.infolist()
    if len(infos) > max_files:
        raise StoreError(too_many)
    for info in infos:
        name = info.filename
        if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
            raise StoreError(escapes)
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise StoreError(escapes)
        mode = info.external_attr >> 16
        kind = stat.S_IFMT(mode)
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
            raise StoreError(escapes)          # symlinks, devices, fifos
        total += info.file_size
        if total > max_bytes:
            raise StoreError(too_big)
        out.append((info, path))
    return out


def unpack(zip_path: Path, dest: Path) -> Path:
    """unpack into ``dest`` (which mustn't exist yet). the zip's root is the
    plugin's folder: plugin.toml at the top."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise StoreError(DAMAGED) from None
    with zf:
        members = _safe_names(zf)
        dest.mkdir(parents=True, exist_ok=False)
        root = dest.resolve()
        for info, path in members:
            target = (root / Path(*path.parts)).resolve()
            if target != root and root not in target.parents:
                raise StoreError(ESCAPES)
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 64 * 1024)
            except (zipfile.BadZipFile, OSError, RuntimeError):
                raise StoreError(DAMAGED) from None
    return dest


def install(entry: Entry, root: Path | None = None, *, downloads_dir: Path | None = None,
            trash_dir: Path | None = None, tide_version: str | None = None,
            api_version: int | None = None,
            on_progress: Callable[[int, int], None] | None = None) -> Path:
    """download, check, unpack into ``<root>/<slug>/``. an update swaps
    the folder only once the new one is whole. on any failure nothing of
    the new version is left behind."""
    from .plugin_api import API_VERSION
    from .plugin_host import ManifestError, parse_manifest
    why = cant_install(entry, tide_version, API_VERSION if api_version is None else api_version)
    if why:
        raise StoreError(why)
    root = root or config.PLUGIN_STORE_DIR
    root.mkdir(parents=True, exist_ok=True)
    zip_path = download(entry, downloads_dir, on_progress)
    staging = Path(tempfile.mkdtemp(dir=str(root), prefix=f".{entry.slug}."))
    try:
        staging.rmdir()
        unpack(zip_path, staging)
        try:
            m = parse_manifest(staging, "store")
        except ManifestError:
            raise StoreError(MISMATCH) from None
        if m.slug != entry.slug or m.version != entry.version or m.api != entry.api:
            raise StoreError(MISMATCH)
        final = root / entry.slug
        if final.exists():
            # an update: the old folder steps aside, then goes
            old = _trash_target(trash_dir, entry.slug, "old")
            os.replace(final, old)
            os.replace(staging, final)
            shutil.rmtree(old.parent, ignore_errors=True)
        else:
            os.replace(staging, final)
        return final
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        zip_path.unlink(missing_ok=True)


def _trash_target(trash_dir: Path | None, slug: str, tag: str) -> Path:
    folder = trash_dir or (config.PLUGIN_CACHE_DIR / "trash")
    folder.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=str(folder), prefix=f"{slug}.{tag}.")) / "x"


@dataclass
class Removed:
    """what an uninstall moved aside, so undo can put it back."""
    slug: str
    holder: Path                 # the trash folder holding all of it
    folder: Path                 # where the plugin was
    settings: Path | None        # its settings file, when forgotten
    data: Path | None            # its data folder, when forgotten


def uninstall(slug: str, root: Path | None = None, *, settings_dir: Path | None = None,
              data_dir: Path | None = None, trash_dir: Path | None = None,
              forget: bool = False) -> Removed:
    """move ``<root>/<slug>`` to the trash. its settings stay unless
    ``forget``; its errors.log goes either way. stop the plugin first."""
    root = root or config.PLUGIN_STORE_DIR
    settings_dir = settings_dir or config.PLUGIN_SETTINGS_DIR
    data_dir = data_dir or config.PLUGIN_DATA_DIR
    folder = root / slug
    if not _SLUG_RE.match(slug) or slug in RESERVED_SLUGS or not folder.is_dir():
        raise StoreError("that plugin isn't installed")
    holder = _trash_target(trash_dir, slug, "removed").parent
    os.replace(folder, holder / "plugin")
    (data_dir / slug / "errors.log").unlink(missing_ok=True)
    settings = data = None
    if forget:
        sfile = settings_dir / f"{slug}.toml"
        if sfile.exists():
            os.replace(sfile, holder / "settings.toml")
            settings = sfile
        dfolder = data_dir / slug
        if dfolder.is_dir():
            os.replace(dfolder, holder / "data")
            data = dfolder
    else:
        # an empty data folder (only errors.log was there) goes too
        try:
            (data_dir / slug).rmdir()
        except OSError:
            pass
    return Removed(slug=slug, holder=holder, folder=folder, settings=settings, data=data)


def undo_uninstall(removed: Removed) -> Path:
    """put an uninstalled plugin back where it was, settings and all."""
    if removed.folder.exists():
        raise StoreError("it's back already")
    removed.folder.parent.mkdir(parents=True, exist_ok=True)
    os.replace(removed.holder / "plugin", removed.folder)
    if removed.settings is not None and (removed.holder / "settings.toml").exists():
        removed.settings.parent.mkdir(parents=True, exist_ok=True)
        os.replace(removed.holder / "settings.toml", removed.settings)
    if removed.data is not None and (removed.holder / "data").exists() \
            and not removed.data.exists():
        removed.data.parent.mkdir(parents=True, exist_ok=True)
        os.replace(removed.holder / "data", removed.data)
    shutil.rmtree(removed.holder, ignore_errors=True)
    return removed.folder


def empty_trash(trash_dir: Path | None = None, keep: Path | None = None) -> None:
    """delete what uninstalls moved aside (``keep``: one still undoable)."""
    folder = trash_dir or (config.PLUGIN_CACHE_DIR / "trash")
    if not folder.is_dir():
        return
    for child in folder.iterdir():
        if keep is not None and child == keep:
            continue
        shutil.rmtree(child, ignore_errors=True)


# ---------------------------------------------------------------------------
# themes
#
# A theme is someone else's file, and tide reads its stylesheet and puts
# its settings on, so a theme zip is held to a much smaller shape than a
# plugin's: one folder, a theme.toml, maybe a theme.qss, maybe pictures.
# Nothing in it is ever run. The checks, in the order they happen:
#   1. the download matches the signed index (size and sha256, as always)
#   2. read_theme_zip: names, kinds and sizes, before a byte is written
#   3. check_theme: the toml parses and is the theme the index says, and
#      neither it nor the stylesheet can point outside the theme
#   4. only then are the files written, into a staging folder, and the
#      folder is moved into the themes dir in one step
# ---------------------------------------------------------------------------

# names Windows won't let a file have, whatever its extension
_WIN_RESERVED = frozenset({"con", "prn", "aux", "nul", "clock$",
                           *(f"com{i}" for i in range(1, 10)),
                           *(f"lpt{i}" for i in range(1, 10))})
# one path part of a file in a theme zip: plain characters only, so there
# is no ':' (drive letters, streams), no '*' or '?' (windows), no spaces
# that a path gets trimmed at, and no leading '.' (our own marker file)
_THEME_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# a '..' that is a path step
_DOTDOT_RE = re.compile(r"(^|[\\/])\.\.($|[\\/])")
_URL_START_RE = re.compile(r"url\s*\(", re.IGNORECASE)
_URL_FULL_RE = re.compile(
    r"""url\s*\(\s*(?:"([^"\\]*)"|'([^'\\]*)'|([^)"'\s\\]*))\s*\)""", re.IGNORECASE)


def _theme_part_ok(part: str) -> bool:
    if not _THEME_PART_RE.match(part) or part.endswith("."):
        return False
    return part.split(".")[0].lower() not in _WIN_RESERVED


def _read_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo, cap: int) -> bytes:
    """a member's bytes, at most ``cap``. the size in a zip's header is
    only a claim, so the limit is on what actually comes out."""
    try:
        with zf.open(info) as src:
            data = src.read(cap + 1)
    except (zipfile.BadZipFile, OSError, RuntimeError, NotImplementedError, EOFError, zlib.error):
        raise StoreError(DAMAGED) from None
    if len(data) > cap:
        raise StoreError(THEME_TOO_BIG)
    return data


def _is_image(ext: str, data: bytes) -> bool:
    """is it the picture its extension says (not a script renamed)?"""
    heads = THEME_IMAGE_TYPES.get(ext)
    if heads is None or not any(data.startswith(h) for h in heads):
        return False
    return ext != ".webp" or data[8:12] == b"WEBP"


def read_theme_zip(zip_path: Path) -> dict[str, bytes]:
    """a theme zip's files as {path inside the theme: bytes}, or StoreError.

    The zip must hold exactly one top-level folder, and in it only
    ``theme.toml``, ``theme.qss`` and pictures (png, jpeg, gif, webp, whose
    first bytes must say so). Everything else is refused: scripts, fonts,
    svg (it can pull in other files), archives, a second folder, a file
    loose at the top. Nothing is written here."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError):
        raise StoreError(DAMAGED) from None
    with zf:
        # '..', absolute paths, backslashes, drive letters, symlinks and
        # devices, and the file count and declared size
        members = _safe_names(zf, escapes=THEME_ESCAPES, too_big=THEME_TOO_BIG,
                              too_many=THEME_TOO_BIG, max_files=THEME_MAX_FILES,
                              max_bytes=THEME_UNPACKED_MAX_BYTES)
        tops: set[str] = set()
        seen: set[str] = set()
        files: dict[str, bytes] = {}
        total = 0
        for info, path in members:
            parts = path.parts
            tops.add(parts[0])
            # plain names only, and not deep: a hostile name can't be
            # one that only means something on one filesystem
            if len(parts) > THEME_MAX_DEPTH + 1 or not all(_theme_part_ok(x) for x in parts):
                raise StoreError(THEME_FILES)
            if info.is_dir():
                continue
            if len(parts) < 2:
                raise StoreError(THEME_FILES)          # a file loose at the top
            key = "/".join(parts[1:])
            # 'Theme.TOML' and 'theme.toml' are one file on windows and
            # macos: two of them is a way to swap a file after the checks
            if key.lower() in seen:
                raise StoreError(THEME_FILES)
            seen.add(key.lower())
            ext = PurePosixPath(key).suffix.lower()
            if key == "theme.toml":
                cap = THEME_TOML_MAX_BYTES
            elif key == "theme.qss":
                cap = THEME_QSS_MAX_BYTES
            elif ext in THEME_IMAGE_TYPES:
                cap = THEME_IMAGE_MAX_BYTES
            else:
                raise StoreError(THEME_FILES)
            data = _read_member(zf, info, cap)
            if ext in THEME_IMAGE_TYPES and key not in ("theme.toml", "theme.qss") \
                    and not _is_image(ext, data):
                raise StoreError(THEME_FILES)
            total += len(data)
            if total > THEME_UNPACKED_MAX_BYTES:
                raise StoreError(THEME_TOO_BIG)
            files[key] = data
    if len(tops) != 1 or "theme.toml" not in files:
        raise StoreError(THEME_FILES)
    return files


def _style_text_ok(text: str) -> bool:
    """can this string from theme.toml be spliced into a stylesheet
    without closing a rule, opening one, or fetching something? tokens
    are pasted into the qss as they are."""
    if any(c in text for c in "{};\\"):
        return False
    low = text.lower()
    if "://" in text or "@import" in low or "qproperty" in low or _URL_START_RE.search(text):
        return False
    return not _DOTDOT_RE.search(text)


def _strings_ok(value) -> bool:
    if isinstance(value, str):
        return _style_text_ok(value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _style_text_ok(k) and _strings_ok(v)
                   for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return all(_strings_ok(v) for v in value)
    return True


def qss_stays_inside(text: str, images: set[str]) -> bool:
    """does this stylesheet only touch the theme's own pictures? ``images``
    are the picture paths in the theme's folder. Refused, outright:
    - ``url(...)`` to anything but one of those (so no absolute path, no
      ``..``, no drive letter, no ``:/resource``, no ``file:`` or network
      address: each of them fails 'is one of the theme's own pictures')
    - a ``url`` that isn't plainly ``url(path)`` or ``url("path")``
    - ``://`` anywhere, ``@import``, and ``qproperty-`` (which sets
      properties on widgets, some of which load things)
    - a backslash, which css can use to spell any of the above
    Comments count too: whatever tide's parser takes for code is checked,
    not what this check thinks a comment is."""
    low = text.lower()
    if "\\" in text or "://" in text or "@import" in low or "qproperty" in low:
        return False
    for m in _URL_START_RE.finditer(text):
        full = _URL_FULL_RE.match(text, m.start())
        if full is None:
            return False
        target = next((g for g in full.groups() if g is not None), "")
        if target.startswith("./"):
            target = target[2:]
        if target not in images:
            return False
    return True


def check_theme(files: dict[str, bytes], slug: str) -> None:
    """step 3: the theme.toml and theme.qss in ``files`` are readable, say
    they are ``slug`` (if they say anything), and reach nowhere else."""
    try:
        data = tomllib.loads(files["theme.toml"].decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise StoreError(THEME_UNREADABLE) from None
    meta = data.get("meta", {})
    if not isinstance(meta, dict):
        raise StoreError(THEME_UNREADABLE)
    if meta.get("slug") is not None and meta.get("slug") != slug:
        raise StoreError(THEME_MISMATCH)
    # [meta] is only ever shown. every other table can end up in the qss
    # (tokens) or in a font name, so none of it may carry qss of its own
    if not all(_strings_ok(v) for k, v in data.items() if k != "meta"):
        raise StoreError(THEME_STYLE)
    qss = files.get("theme.qss")
    if qss is not None:
        try:
            text = qss.decode("utf-8")
        except UnicodeDecodeError:
            raise StoreError(THEME_UNREADABLE) from None
        images = {k for k in files if PurePosixPath(k).suffix.lower() in THEME_IMAGE_TYPES}
        if not qss_stays_inside(text, images):
            raise StoreError(THEME_STYLE)


def _theme_slugs(base: Path) -> dict[Path, str]:
    """{folder: the slug its theme.toml gives it} for the themes in ``base``."""
    out: dict[Path, str] = {}
    try:
        children = sorted(base.iterdir())
    except OSError:
        return out
    for child in children:
        if child.name.startswith(".") or not (child / "theme.toml").is_file():
            continue
        try:
            with open(child / "theme.toml", "rb") as f:
                meta = tomllib.load(f).get("meta", {})
            slug = meta.get("slug") if isinstance(meta, dict) else None
        except (OSError, tomllib.TOMLDecodeError):
            slug = None
        out[child] = str(slug or child.name)
    return out


def _tide_theme_slugs() -> set[str]:
    """the themes that come with tide, which a store theme must not shadow."""
    here = Path(__file__).parent / "themes"
    slugs: set[str] = set()
    for base in (here, Path("/usr/share/tide/themes")):
        slugs.update(_theme_slugs(base).values())
    return slugs


def theme_marker(slug: str, root: Path | None = None) -> dict | None:
    """what tide wrote when it installed ``slug``, or None: the theme isn't
    in the themes dir, or it is yours (tide never touches those)."""
    root = root or config.USER_THEMES_DIR
    folder = root / slug
    if not _SLUG_RE.match(slug) or folder.is_symlink():
        return None
    try:
        data = json.loads((folder / THEME_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("slug") == slug else None


def installed_theme_version(slug: str, root: Path | None = None) -> str | None:
    marker = theme_marker(slug, root)
    return str(marker.get("version", "")) if marker is not None else None


def cant_install_theme(entry: ThemeEntry, root: Path | None = None,
                       tide_version: str | None = None) -> str:
    """why ``entry`` can't be installed here, or ""."""
    root = root or config.USER_THEMES_DIR
    if tide_version is None:
        from . import __version__ as tide_version
    if entry.min_tide and newer(entry.min_tide, tide_version):
        return f"needs tide {entry.min_tide}"
    if entry.slug in _tide_theme_slugs():
        return "tide has a theme with that name already"
    folder = root / entry.slug
    if folder.exists() or folder.is_symlink():
        if theme_marker(entry.slug, root) is None:
            return "you have your own theme with that name"
    for other, slug in _theme_slugs(root).items():
        if slug == entry.slug and other.name != entry.slug:
            return "you have your own theme with that name"
    return ""


def _write_theme(files: dict[str, bytes], dest: Path) -> None:
    root = dest.resolve()
    for key, data in files.items():
        target = (root / Path(*key.split("/"))).resolve()
        # the names were checked already; this is the last look, at the
        # place each file is really going
        if root not in target.parents:
            raise StoreError(THEME_ESCAPES)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def install_theme(entry: ThemeEntry, root: Path | None = None, *,
                  downloads_dir: Path | None = None, tide_version: str | None = None,
                  on_progress: Callable[[int, int], None] | None = None) -> Path:
    """download a theme, check it, and put it in ``<root>/<slug>/`` (root:
    the user themes dir). an update swaps the folder only once the new one
    is whole; on any failure the old theme is as it was and nothing of the
    new one is left behind."""
    root = root or config.USER_THEMES_DIR
    why = cant_install_theme(entry, root, tide_version)
    if why:
        raise StoreError(why)
    zip_path = download(entry, downloads_dir, on_progress)
    try:
        files = read_theme_zip(zip_path)
        check_theme(files, entry.slug)
        # staging is inside the themes dir (so the final move can't cross
        # a disk) but under a dot name with no theme.toml of its own, so
        # a theme list read meanwhile doesn't see a half-written theme
        staging = root / THEME_STAGING
        staging.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(dir=str(staging), prefix=f"{entry.slug}."))
        try:
            fresh = work / entry.slug
            _write_theme(files, fresh)
            (fresh / THEME_MARKER).write_text(json.dumps({
                "slug": entry.slug, "version": entry.version, "sha256": entry.sha256,
            }), encoding="utf-8")
            final = root / entry.slug
            aside = work / "old"
            had = final.exists() or final.is_symlink()
            if had:
                os.replace(final, aside)
            try:
                os.replace(fresh, final)
            except OSError:
                if had:
                    os.replace(aside, final)
                raise StoreError(DAMAGED) from None
            return final
        finally:
            shutil.rmtree(work, ignore_errors=True)
            try:
                staging.rmdir()
            except OSError:
                pass
    finally:
        zip_path.unlink(missing_ok=True)


def uninstall_theme(slug: str, root: Path | None = None) -> None:
    """take a store theme out of the themes dir. only a folder tide itself
    installed (it has the marker); a theme of yours is never touched. the
    caller moves the app off it first if it's in use."""
    root = root or config.USER_THEMES_DIR
    if theme_marker(slug, root) is None:
        raise StoreError("that theme isn't from the store")
    staging = root / THEME_STAGING
    staging.mkdir(parents=True, exist_ok=True)
    holder = Path(tempfile.mkdtemp(dir=str(staging), prefix=f"{slug}.removed."))
    try:
        os.replace(root / slug, holder / "x")
    except OSError:
        shutil.rmtree(holder, ignore_errors=True)
        raise StoreError("couldn't remove that theme") from None
    shutil.rmtree(holder, ignore_errors=True)
    try:
        staging.rmdir()
    except OSError:
        pass


def swatch_of(tokens: dict) -> tuple[str, ...]:
    """(bg, bg_alt, fg, accent) from a theme's [tokens], a fallback for
    any that isn't a plain #rrggbb."""
    def pick(key: str, default: str) -> str:
        v = tokens.get(key)
        return v.lower() if isinstance(v, str) and _HEX_RE.match(v) else default
    bg = pick("bg", "#101010")
    return (bg, pick("bg_alt", bg), pick("fg", "#e6e6e6"), pick("accent", "#d4b95e"))


# ---------------------------------------------------------------------------
# versions and needs
# ---------------------------------------------------------------------------

def version_key(text: str) -> tuple[int, ...]:
    nums = []
    for part in str(text).split("."):
        m = re.match(r"\d+", part)
        nums.append(int(m.group(0)) if m else 0)
    return tuple(nums + [0] * (3 - len(nums)))


def newer(a: str, b: str) -> bool:
    """is version ``a`` newer than ``b``?"""
    return version_key(a) > version_key(b)


def cant_install(entry: Entry, tide_version: str | None = None,
                 api_version: int | None = None) -> str:
    """why this tide can't install ``entry``, or ""."""
    if tide_version is None:
        from . import __version__ as tide_version
    if api_version is None:
        from .plugin_api import API_VERSION as api_version
    if entry.min_tide and newer(entry.min_tide, tide_version):
        return f"needs tide {entry.min_tide}"
    if entry.api != api_version:
        return "built for a different tide"
    for need in entry.needs:
        if need.hard and check_need(need) is False:
            return need.hard_note or f"needs {need.what}"
    return ""


_WINDOWS = os.name == "nt"


def _windows_process_names() -> set[str]:
    """Lower-case names, without ".exe", of everything running: a
    toolhelp snapshot walked through ctypes."""
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):          # PROCESSENTRY32W
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(Entry)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)       # TH32CS_SNAPPROCESS
    if not snapshot or snapshot == ctypes.c_void_p(-1).value:
        return set()
    names: set[str] = set()
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(Entry)
        more = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            name = entry.szExeFile.lower()
            names.add(name[:-4] if name.endswith(".exe") else name)
            more = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)
    return names


def _process_running(name: str) -> bool:
    if _WINDOWS:
        try:
            return name.lower() in _windows_process_names()
        except Exception:
            return False
    if sys.platform == "darwin":
        # no /proc on a Mac: ps lists every process's name
        try:
            import subprocess
            out = subprocess.run(["/bin/ps", "-axco", "comm="], capture_output=True,
                                 text=True, timeout=5).stdout
        except Exception:
            return False
        return name in {line.strip() for line in out.splitlines()}
    try:
        procs = os.listdir("/proc")
    except OSError:
        return False
    for pid in procs:
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/comm", encoding="utf-8") as f:
                if f.read().strip() == name:
                    return True
        except OSError:
            continue
    return False


def _steamvr_installed() -> bool:
    home = Path.home()
    if _WINDOWS:
        # steamvr writes this file the first time it runs, wherever steam
        # and its libraries are installed
        local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        if (Path(local) / "openvr" / "openvrpaths.vrpath").is_file():
            return True
        roots = [os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")]
        return any((Path(root) / "Steam" / "steamapps" / "common" / "SteamVR").is_dir()
                   for root in roots if root)
    for steam in (home / ".steam" / "steam", home / ".local" / "share" / "Steam",
                  home / ".var" / "app" / "com.valvesoftware.Steam" / ".local" / "share" / "Steam"):
        if (steam / "steamapps" / "common" / "SteamVR").is_dir():
            return True
    return False


def _plasma() -> bool:
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "") + ":" + os.environ.get("DESKTOP_SESSION", "")
    return "kde" in desktop.lower() and shutil.which("plasma-apply-colorscheme") is not None


def _openrgb_installed() -> bool:
    if shutil.which("openrgb") is not None:
        return True
    if not _WINDOWS:
        return False
    # its windows installer doesn't touch PATH
    roots = [os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
             os.environ.get("LOCALAPPDATA")]
    if any((Path(root) / "OpenRGB" / "OpenRGB.exe").is_file() for root in roots if root):
        return True
    return _process_running("openrgb")


_CHECKS: dict[str, Callable[[], bool]] = {
    "steamvr": _steamvr_installed,
    "openrgb": _openrgb_installed,
    "plasma": _plasma,
}


def check_need(need: Need) -> bool | None:
    """True when it's there, False when it isn't, None when tide can't
    tell (no check, or one this tide doesn't know)."""
    check = need.check.strip()
    if not check:
        return None
    fn = _CHECKS.get(check)
    if fn is not None:
        return bool(fn())
    kind, _, arg = check.partition(":")
    if not arg:
        return None
    if kind == "program":
        return shutil.which(arg) is not None
    if kind == "process":
        return _process_running(arg)
    if kind == "desktop":
        return arg.lower() in os.environ.get("XDG_CURRENT_DESKTOP", "").lower()
    if kind == "module":
        import importlib.util
        try:
            return importlib.util.find_spec(arg) is not None
        except (ImportError, ValueError):
            return False
    return None
