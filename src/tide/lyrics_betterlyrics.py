"""Better Lyrics' public API: word-synced lyrics for most well-known songs.

Better Lyrics (the browser extension for YouTube Music) keeps a lyrics
database timed per word and per syllable. Its API says other apps may
use it ("you can use it in your own apps too", docs.betterlyrics.org),
and answers without a key for any song it already has cached, which in
practice is most of what people play. A song it hasn't cached answers
401 and tide moves on to the next source; keys aren't being handed out.

This is what gives ytm-rs its karaoke. ytm-rs asks through the
extension's own endpoint, which sits behind a Cloudflare check it passes
in a hidden webview. tide uses the documented door instead: same
lyrics, no check to get past, fewer songs on a cold cache.

The lookup sends the title, artist, album, length and video id. The
answer is Apple-style TTML (lyric_words.parse_ttml). It is timed against
the album recording, not this exact video, so callers line it up with
the video's own lines like NetEase's (lyric_words.adopt_source_words).

Their rate limit is per IP and small (15 at the time of writing; the
docs say not to hardcode it), so: one request per song, the answer kept
on disk, and when the server says stop, tide stops asking for a while.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .lyric_words import WordLine, parse_ttml, sheet_from_payload

API_URL = "https://api.betterlyrics.org/getLyrics"
# where the docs ask for a link back
HOME_URL = "https://better-lyrics.boidu.dev/"
USER_AGENT = "tide/1.0 (https://github.com/captiencelovesarch/tide)"
TIMEOUT_SECONDS = 8.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
HIT_TTL_S = 30 * 24 * 3600
# not cached on their side yet, or not known at all: ask again in a few days
MISS_TTL_S = 3 * 24 * 3600
# after a 429, or when the last answer said no requests are left
BACKOFF_S = 120.0
MAX_BACKOFF_S = 1800.0

_blocked_until = 0.0


def _cache_file(key: str):
    name = "bl-" + hashlib.sha1(key.encode("utf-8")).hexdigest() + ".json"
    return config.LYRICS_CACHE_DIR / name


def _key(track) -> str | None:
    title = (getattr(track, "title", "") or "").strip()
    artist = (getattr(track, "artists", "") or "").strip()
    if not title or not artist:
        return None
    vid = getattr(track, "video_id", "") or ""
    return f"v1|{getattr(track, 'source', '') or 'ytmusic'}|{vid}|{title}|{artist}"


def _load(key: str) -> tuple[bool, dict | None]:
    """(fresh, entry). A fresh cached miss is (True, None)."""
    try:
        with open(_cache_file(key), encoding="utf-8") as f:
            data = json.load(f)
        age = time.time() - float(data.get("at", 0) or 0)
    except Exception:
        return False, None
    if data.get("miss"):
        return (True, None) if age < MISS_TTL_S else (False, None)
    entry = data.get("entry")
    if not isinstance(entry, dict) or age >= HIT_TTL_S:
        return False, None
    return True, entry


def _save(key: str, entry: dict | None) -> None:
    path = _cache_file(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            if entry is None:
                json.dump({"miss": True, "at": time.time()}, f)
            else:
                json.dump({"entry": entry, "at": time.time()}, f)
    except OSError:
        pass


def _get(params: dict) -> tuple[int, dict | None, dict]:
    """(http status, body, headers). Status 0 is network trouble."""
    url = API_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES)
            status, headers = resp.status, dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        return exc.code, None, dict(exc.headers.items()) if exc.headers else {}
    except Exception:
        return 0, None, {}
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return status, None, headers
    return status, (body if isinstance(body, dict) else None), headers


def _header(headers: dict, name: str) -> str:
    for key, value in headers.items():
        if key.lower() == name:
            return str(value)
    return ""


def _back_off(headers: dict, *, refused: bool) -> None:
    """Stop asking for a while when the server refused (429) or its
    last answer said the allowance is used up."""
    global _blocked_until
    wait = 0.0
    if refused:
        wait = BACKOFF_S
        try:
            wait = max(wait, float(_header(headers, "retry-after")))
        except ValueError:
            pass
    elif _header(headers, "x-ratelimit-remaining") == "0":
        wait = BACKOFF_S / 4
    if wait > 0:
        _blocked_until = max(_blocked_until, time.monotonic() + min(wait, MAX_BACKOFF_S))


def resting() -> bool:
    """Whether tide is holding off asking (the rate limit)."""
    return time.monotonic() < _blocked_until


def fetch(track) -> dict | None:
    """Better Lyrics' entry for the track: ``{"sheet": [...]}``, from the
    cache or the network. None on a miss, while resting, or on trouble."""
    key = _key(track)
    if key is None:
        return None
    fresh, entry = _load(key)
    if fresh:
        return entry
    if resting():
        return None          # not cached either way: ask next time
    params = {"s": getattr(track, "title", "") or "",
              "a": getattr(track, "artists", "") or ""}
    album = getattr(track, "album", "") or ""
    if album:
        params["al"] = album
    try:
        duration = int(float(getattr(track, "duration_seconds", 0) or 0))
    except (TypeError, ValueError):
        duration = 0
    if duration > 0:
        params["d"] = str(duration)
    vid = getattr(track, "video_id", "") or ""
    if vid and (getattr(track, "source", "") or "ytmusic") == "ytmusic":
        params["videoId"] = vid
    status, body, headers = _get(params)
    _back_off(headers, refused=status == 429)
    if status in (401, 404, 422):
        # 401: they have it only behind a key (not cached yet). The others:
        # not known, or not enough to look up.
        _save(key, None)
        return None
    if status != 200 or body is None:
        return None          # trouble or told to wait: don't cache
    ttml = body.get("ttml")
    sheet = parse_ttml(ttml) if isinstance(ttml, str) else []
    entry = {"sheet": [l.payload() for l in sheet]} if sheet else None
    _save(key, entry)
    return entry


def sheet_of(entry: dict | None) -> list[WordLine]:
    if not entry:
        return []
    return sheet_from_payload(entry.get("sheet") or []) or []


def fetch_words(track) -> list[WordLine] | None:
    """The track's sheet when it has word timing, else None."""
    sheet = sheet_of(fetch(track))
    if not any(l.timing == "source" for l in sheet):
        return None
    return sheet
