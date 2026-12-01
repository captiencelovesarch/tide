"""Unison: Better Lyrics' community lyrics service.

People time lyrics there against one exact YouTube video, mostly per word
or per syllable, so a hit needs no matching by title and sits on the
video's own clock. Coverage is small next to LRClib or NetEase (a spot
check in Dec 2026 missed two of three well-known videos), so it is one
more word source, asked before NetEase, and a pick in the lyrics menu.

The lookup is a plain GET with the video id, title, artist, album and
length. No key, no sign-in. Lyric settings has a switch to never ask it.

Unison names who submitted each sheet; ``credit`` hands that back so the
lyrics menu can show it with a link to the song's page.

Cached on disk next to the LRClib cache. A miss is kept for a few days
(the service is still filling up), a hit for a month.
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config
from .lyric_words import (
    WordLine, parse_enhanced_lrc, parse_ttml, sheet_from_payload,
)

API_URL = "https://unison.betterlyrics.org/lyrics"
SONG_URL = "https://unison.betterlyrics.org/song/"
USER_AGENT = "tide/1.0 (https://github.com/captiencelovesarch/tide)"
TIMEOUT_SECONDS = 6.0
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
HIT_TTL_S = 30 * 24 * 3600
MISS_TTL_S = 3 * 24 * 3600


def video_id_of(track) -> str | None:
    """The track's YouTube video id, or None for anything Unison can't
    know (other sources, local files)."""
    if (getattr(track, "source", "") or "ytmusic") != "ytmusic":
        return None
    vid = getattr(track, "video_id", None)
    return vid if isinstance(vid, str) and vid else None


def _cache_file(video_id: str):
    name = "un-" + hashlib.sha1(video_id.encode("utf-8")).hexdigest() + ".json"
    return config.LYRICS_CACHE_DIR / name


def _load(video_id: str) -> tuple[bool, dict | None]:
    """(fresh, entry). A fresh cached miss is (True, None)."""
    try:
        with open(_cache_file(video_id), encoding="utf-8") as f:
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


def _save(video_id: str, entry: dict | None) -> None:
    path = _cache_file(video_id)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            if entry is None:
                json.dump({"miss": True, "at": time.time()}, f)
            else:
                json.dump({"entry": entry, "at": time.time()}, f)
    except OSError:
        pass


def _get(params: dict) -> tuple[int, dict | None]:
    """(http status, body). Status 0 is network trouble."""
    url = API_URL + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES)
            status = resp.status
    except urllib.error.HTTPError as exc:
        return exc.code, None
    except Exception:
        return 0, None
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return status, None
    return status, body if isinstance(body, dict) else None


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def entry_from(data: dict, video_id: str) -> dict | None:
    """One Unison answer (its ``data`` object) as a cache entry: the
    sheet, or plain text, and who submitted it. None when it holds
    nothing tide can show."""
    fmt, lyrics = _text(data.get("format")), data.get("lyrics")
    if not isinstance(lyrics, str) or not lyrics.strip():
        return None
    sheet: list[WordLine] = []
    plain = ""
    if fmt == "ttml":
        sheet = parse_ttml(lyrics)
    elif fmt == "lrc":
        sheet = parse_enhanced_lrc(lyrics)
        if not sheet:
            from .lyrics_provider import parse_lrc
            from .lyric_words import line_sheet
            sheet = line_sheet(parse_lrc(lyrics))
    elif fmt == "plain":
        plain = lyrics.strip()
    if not sheet and not plain:
        return None
    sub = data.get("submitter") if isinstance(data.get("submitter"), dict) else {}
    return {
        "video": _text(data.get("videoId")) or video_id,
        "sheet": [l.payload() for l in sheet],
        "plain": plain,
        "by": _text(sub.get("displayName")),
        "lang": _text(data.get("language")),
    }


def fetch(track) -> dict | None:
    """Unison's entry for the track's video, from the cache or the
    network. None on a miss, a non-YouTube track or network trouble."""
    vid = video_id_of(track)
    if vid is None:
        return None
    fresh, entry = _load(vid)
    if fresh:
        return entry
    params = {
        "v": vid,
        "song": getattr(track, "title", "") or "",
        "artist": getattr(track, "artists", "") or "",
        "duration": str(int(float(getattr(track, "duration_seconds", 0) or 0))),
    }
    album = getattr(track, "album", "") or ""
    if album:
        params["album"] = album
    status, body = _get(params)
    if status == 404:
        _save(vid, None)
        return None
    if status != 200 or body is None:
        return None          # trouble on the way: don't cache, try next time
    data = body.get("data")
    entry = entry_from(data, vid) if isinstance(data, dict) else None
    _save(vid, entry)
    return entry


def sheet_of(entry: dict | None) -> list[WordLine]:
    if not entry:
        return []
    return sheet_from_payload(entry.get("sheet") or []) or []


def fetch_words(track) -> list[WordLine] | None:
    """Unison's sheet for the track when it has word timing, else None."""
    sheet = sheet_of(fetch(track))
    if not any(l.timing == "source" for l in sheet):
        return None
    return sheet


def credit(track) -> tuple[str, str] | None:
    """(who submitted the sheet, the song's page on Unison) for a track
    Unison answered, read from the cache only. The name is "" when the
    sheet has none."""
    vid = video_id_of(track)
    if vid is None:
        return None
    fresh, entry = _load(vid)
    if not fresh or not entry:
        return None
    page = SONG_URL + urllib.parse.quote(str(entry.get("video") or vid), safe="")
    return _text(entry.get("by")), page
