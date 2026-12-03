"""What the home page does with the source's feed before showing it.

The feed youtube sends has plenty you haven't heard (a daily discover
shelf, a discover mix, new releases), but it leads with "listen again",
and tide put that first, under a hero that already shows what you played
last. So the top of the page was the same songs every day. This module
turns the feed around, using the local play history to tell old from new:

  arrange     shelves of songs you mostly haven't played come first, the
              ones you mostly have ("listen again") after them, the rest
              keep the source's order. inside a shelf the unplayed songs
              lead; a repeat shelf starts with what you haven't played in
              the longest time. a song shows once on the page.

  gather      a pool of songs for the "new for you" shelf: the mixes the
              source made for you (found in the feed's fresh shelves) and
              the discover radios of two songs you had on repeat lately.

  pick_fresh  that pool minus everything you've played, a new draw each
              time the page loads, songs the shelf showed before last.

No Qt in here: the view runs gather on a worker and the rest is plain
data, so the tests don't need a window.
"""
from __future__ import annotations

import random
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import cache
from .queue import song_key
from .sources.base import Shelf, ShelfItem, Track

# A shelf needs this many items we can judge (songs, albums) before its
# played share means anything.
_MIN_JUDGED = 3
# Under this share of played items a song shelf is "fresh", from this
# share up a shelf is "repeat".
_FRESH_BELOW = 0.5
_REPEAT_FROM = 0.7
# An album counts as played once this many of its songs are in the history.
_ALBUM_SONGS = 3

# The new-for-you shelf.
FRESH_COUNT = 24
_PER_ARTIST = 2
_POOL_PER_SOURCE = 150
_POOL_NS = "home_fresh"
_POOL_TTL = 26 * 3600
_SEEN_NS = "home_seen"
_SEEN_TTL = 30 * 86400
_SEEN_KEEP_DAYS = 21
_SEEN_CAP = 3000
# Songs on repeat in this window seed the discover radios.
_SEED_WINDOW = 14 * 86400
_SEED_POOL = 6
_SEED_COUNT = 2

_NON_WORD = re.compile(r"[^0-9a-z]+")


def _norm(text: str) -> str:
    return _NON_WORD.sub("", (text or "").lower())


@dataclass
class Taste:
    """What the local history says you've played."""
    ids: Counter = field(default_factory=Counter)       # video id -> plays
    keys: Counter = field(default_factory=Counter)      # song_key -> plays
    last: dict = field(default_factory=dict)            # song_key -> when
    albums: dict = field(default_factory=dict)          # title -> song keys

    def plays(self, track: Track) -> int:
        return max(self.ids.get(track.video_id, 0),
                   self.keys.get(song_key(track), 0))

    def last_played(self, track: Track) -> float:
        return float(self.last.get(song_key(track), 0.0))


def taste(entries) -> Taste:
    """Build a Taste from history entries (any order)."""
    t = Taste()
    for e in entries:
        if not e.video_id:
            continue
        tr = e.to_track()
        key = song_key(tr)
        t.ids[e.video_id] += 1
        t.keys[key] += 1
        when = float(e.played_at or 0.0)
        if when > t.last.get(key, 0.0):
            t.last[key] = when
        album = _norm(e.album)
        if album:
            t.albums.setdefault(album, set()).add(key)
    return t


def played(item: ShelfItem, t: Taste):
    """True / False for a song or an album, None when the history can't
    say (a playlist, an artist)."""
    if item.track is not None:
        return t.plays(item.track) > 0
    if item.kind == "album":
        # one song off an album isn't having played the album
        return len(t.albums.get(_norm(item.title), ())) >= _ALBUM_SONGS
    return None


def _share(items: list, t: Taste):
    """(played share, judged count, song count) for a shelf's items."""
    judged = [p for p in (played(it, t) for it in items) if p is not None]
    songs = sum(1 for it in items if it.track is not None)
    if len(judged) < _MIN_JUDGED:
        return None, len(judged), songs
    return sum(judged) / len(judged), len(judged), songs


def shelf_class(shelf: Shelf, t: Taste) -> str:
    """"fresh" (songs you mostly haven't played), "repeat" (things you
    mostly have), or "other"."""
    share, _judged, songs = _share(shelf.items, t)
    if share is None:
        return "other"
    if share >= _REPEAT_FROM:
        return "repeat"
    if songs >= _MIN_JUDGED and share < _FRESH_BELOW:
        return "fresh"
    return "other"


_ORDER = {"fresh": 0, "repeat": 1, "other": 2}


def arrange(shelves: list, t: Taste) -> list:
    """The feed in the order home shows it. See the module doc. Returns
    new Shelf objects; the ones passed in are left alone."""
    classed = [(shelf_class(s, t), s) for s in shelves]

    def rank(pair) -> tuple:
        klass, shelf = pair
        # quick picks stays the first shelf, like it always was
        if "quick picks" in (shelf.title or "").lower():
            return (-1, 0.0)
        # among the fresh shelves, the one with the most you haven't heard
        share = _share(shelf.items, t)[0] if klass == "fresh" else 0.0
        return (_ORDER[klass], share or 0.0)

    out: list = []
    shown: set = set()
    for klass, shelf in sorted(classed, key=rank):       # stable
        items = []
        for it in shelf.items:
            if it.track is not None:
                key = song_key(it.track)
                if key in shown:
                    continue
                shown.add(key)
            items.append(it)
        if not items:
            continue
        if klass == "repeat":
            # the ones you haven't touched in the longest time lead; a
            # mix or a playlist keeps its place at the front
            items.sort(key=lambda it: (t.last_played(it.track)
                                       if it.track is not None else 0.0))
        else:
            items.sort(key=lambda it: played(it, t) is True)
        out.append(Shelf(title=shelf.title, items=items))
    return out


def shown_keys(shelves: list) -> set:
    """song keys of every song on these shelves."""
    return {song_key(it.track) for s in shelves for it in s.items
            if it.track is not None}


# ---------- the new-for-you pool ----------


def mix_ids(shelves: list, t: Taste) -> list:
    """(playlist id, title) of the made-for-you mixes worth reading for new
    songs: a mix playlist ("RD…") sitting in a shelf that isn't a repeat
    shelf and has something we could judge. On youtube that finds the
    discover mix and the new release mix, and skips the replay mix."""
    out: list = []
    for shelf in shelves:
        share, judged, _songs = _share(shelf.items, t)
        if share is None or share >= _FRESH_BELOW:
            continue
        for it in shelf.items:
            pl = it.playlist
            if pl is not None and str(pl.playlist_id).startswith("RD"):
                out.append((pl.playlist_id, it.title))
    return out


def radio_seeds(entries, day: int, now: float | None = None) -> list:
    """Two songs you had on repeat in the last two weeks, a different pair
    on different days. [(video id, title)]."""
    now = time.time() if now is None else float(now)
    counts: Counter = Counter()
    titles: dict = {}
    for e in entries:
        if not e.video_id or float(e.played_at or 0) < now - _SEED_WINDOW:
            continue
        if (e.source or "ytmusic") != "ytmusic":
            continue
        counts[e.video_id] += 1
        titles.setdefault(e.video_id, e.title)
    top = [vid for vid, n in counts.most_common(_SEED_POOL) if n >= 2]
    if not top:
        top = [vid for vid, _n in counts.most_common(_SEED_COUNT)]
    if len(top) <= _SEED_COUNT:
        picks = top
    else:
        start = day % len(top)
        picks = [top[(start + i) % len(top)] for i in range(_SEED_COUNT)]
    return [(vid, titles.get(vid, "")) for vid in picks]


def _pack(track: Track) -> dict:
    return {"video_id": track.video_id, "title": track.title,
            "artists": track.artists, "album": track.album,
            "duration": track.duration,
            "duration_seconds": track.duration_seconds,
            "thumbnail": track.thumbnail, "source": track.source}


def _unpack(raw: dict):
    try:
        return Track(video_id=str(raw["video_id"]), title=str(raw["title"]),
                     artists=str(raw.get("artists") or ""),
                     album=str(raw.get("album") or ""),
                     duration=str(raw.get("duration") or ""),
                     duration_seconds=int(raw.get("duration_seconds") or 0),
                     thumbnail=str(raw.get("thumbnail") or ""),
                     source=str(raw.get("source") or "ytmusic"))
    except Exception:
        return None


def gather(api, shelves: list, entries, t: Taste, day: int) -> list:
    """Read the pool from the source: [{"label", "kind", "tracks"}], one
    entry per place the songs came from. Network, so call it off the UI
    thread. A place that fails is left out; an empty list means nothing
    answered."""
    jobs: list = []         # (kind, label, fetch)
    for playlist_id, title in mix_ids(shelves, t):
        jobs.append(("mix", title, lambda pid=playlist_id:
                     api.get_playlist(pid, limit=200).tracks))
    if api.supports("radio"):
        for video_id, title in radio_seeds(entries, day):
            jobs.append(("radio", title, lambda vid=video_id:
                         api.get_radio(vid, mix="discover")))
    if not jobs:
        return []

    def run(job):
        try:
            return job[2]()
        except Exception:
            return None         # that place is left out

    # side by side: four reads in a row took twelve seconds
    with ThreadPoolExecutor(max_workers=len(jobs),
                            thread_name_prefix="tide-home") as pool:
        results = list(pool.map(run, jobs))
    sources: list = []
    for (kind, label, _fetch), tracks in zip(jobs, results):
        fresh = [tr for tr in tracks or [] if tr is not None
                 and tr.video_id and t.plays(tr) == 0]
        if fresh:
            sources.append({"kind": kind, "label": label,
                            "tracks": fresh[:_POOL_PER_SOURCE]})
    return sources


def load_pool(slug: str, day: int):
    """Today's pool from the cache, or None."""
    raw = cache.get_json(_POOL_NS, f"{slug}:{day}")
    if not isinstance(raw, list):
        return None
    out = []
    for src in raw:
        tracks = [tr for tr in (_unpack(r) for r in src.get("tracks") or [])
                  if tr is not None]
        if tracks:
            out.append({"kind": src.get("kind", ""),
                        "label": src.get("label", ""), "tracks": tracks})
    return out or None


def save_pool(slug: str, day: int, sources: list) -> None:
    cache.put_json(_POOL_NS, f"{slug}:{day}",
                   [{"kind": s["kind"], "label": s["label"],
                     "tracks": [_pack(tr) for tr in s["tracks"]]}
                    for s in sources], _POOL_TTL)


def pick_fresh(sources: list, t: Taste, seen: dict, seed: int,
               exclude: set | None = None, count: int = FRESH_COUNT) -> list:
    """``count`` tracks for the shelf: round-robin over the pool's sources,
    never a song you've played or one already on the page (``exclude``,
    song keys), at most two per artist, and songs the shelf showed on
    earlier draws (``seen``: song key -> times shown) only once the
    unshown ones run out."""
    rng = random.Random(seed)
    taken = set(exclude or ())
    lanes: list = []
    for src in sources:
        lane = [tr for tr in src["tracks"] if t.plays(tr) == 0]
        rng.shuffle(lane)
        lane.sort(key=lambda tr: int(seen.get(song_key(tr), 0)))   # stable
        lanes.append(lane)

    def draw(per_artist: int | None, out: list, artists: Counter) -> None:
        cursors = [0] * len(lanes)
        while len(out) < count:
            moved = False
            for i, lane in enumerate(lanes):
                while cursors[i] < len(lane):
                    tr = lane[cursors[i]]
                    cursors[i] += 1
                    key = song_key(tr)
                    artist = key.split("|", 1)[0]
                    if key in taken:
                        continue
                    if per_artist is not None and artists[artist] >= per_artist:
                        continue
                    taken.add(key)
                    artists[artist] += 1
                    out.append(tr)
                    moved = True
                    break
                if len(out) >= count:
                    break
            if not moved:
                break

    out: list = []
    artists: Counter = Counter()
    draw(_PER_ARTIST, out, artists)
    if len(out) < count:
        draw(None, out, artists)      # a thin pool: let artists repeat
    return out


def reason_parts(sources: list) -> tuple:
    """One line on where the shelf's songs came from, as (tide's words,
    *names): the mixes' and songs' names go in as written."""
    mixes = [s["label"] for s in sources if s["kind"] == "mix" and s["label"]]
    radios = [s["label"] for s in sources if s["kind"] == "radio" and s["label"]]
    parts = ["your {}"] * len(mixes[:2])
    names = list(mixes[:2])
    if radios:
        word = "radios" if len(radios) > 1 else "radio"
        parts.append(f"the {word} of " + " and ".join("{}" for _ in radios[:2]))
        names += radios[:2]
    if not parts:
        return ("songs you haven't played yet",)
    joined = parts[0] if len(parts) == 1 else (
        ", ".join(parts[:-1]) + " and " + parts[-1])
    return ("songs you haven't played yet, from " + joined, *names)


def reason(sources: list) -> str:
    """reason_parts as one plain string."""
    words, *names = reason_parts(sources)
    return words.format(*names)


# ---------- what the shelf has shown ----------


def load_seen(slug: str) -> dict:
    """song key -> times the shelf has shown it, last three weeks."""
    raw = cache.get_json(_SEEN_NS, slug)
    if not isinstance(raw, dict):
        return {}
    return {k: int(v[0]) for k, v in raw.items()
            if isinstance(v, list) and len(v) == 2}


def note_seen(slug: str, tracks: list, day: int) -> None:
    """Count one more showing for each of ``tracks``."""
    raw = cache.get_json(_SEEN_NS, slug)
    log = raw if isinstance(raw, dict) else {}
    for tr in tracks:
        key = song_key(tr)
        hit = log.get(key)
        n = int(hit[0]) if isinstance(hit, list) and len(hit) == 2 else 0
        log[key] = [n + 1, day]
    floor = day - _SEEN_KEEP_DAYS
    log = {k: v for k, v in log.items()
           if isinstance(v, list) and len(v) == 2 and int(v[1]) >= floor}
    if len(log) > _SEEN_CAP:
        newest = sorted(log.items(), key=lambda kv: kv[1][1], reverse=True)
        log = dict(newest[:_SEEN_CAP])
    cache.put_json(_SEEN_NS, slug, log, _SEEN_TTL)


def day_number(now: float | None = None) -> int:
    """Days since the epoch in local time: the daily seed."""
    lt = time.localtime(now)
    return int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                            12, 0, 0, 0, 0, -1)) // 86400)
