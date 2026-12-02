"""Names for cover art that isn't a plain public url.

A thumbnail string travels: into the art cache as its key, out over MPRIS,
to plugins as ``art_url``, into the session and history files. So it must
never carry a sign-in. A source whose covers sit behind one hands out a
name instead, ``tide-art:<source>/<rest>``, and registers a resolver that
turns the name into the real url. Only the art cache calls it, at the
moment it downloads, and it keeps the image under the name.

No Qt in here, so sources can import it.
"""
from __future__ import annotations

import hashlib
import urllib.parse
from typing import Callable

SCHEME = "tide-art:"

_resolvers: dict[str, Callable[[str], str]] = {}


def is_ref(url: str) -> bool:
    return isinstance(url, str) and url.startswith(SCHEME)


def make(source: str, rest: str) -> str:
    return f"{SCHEME}{source}/{rest}"


def register(source: str, resolve: Callable[[str], str]) -> None:
    """``resolve(rest)`` returns the url to download ``tide-art:<source>/<rest>``
    from, or "" when it can't (signed out, another server's cover). It runs
    on the GUI thread, so it must not touch the network."""
    _resolvers[source] = resolve


def resolve(ref: str) -> str:
    """the real url behind a name, or "". names nobody resolves (covers
    stored from local files) are only ever read off disk."""
    if not is_ref(ref):
        return ""
    source, sep, rest = ref[len(SCHEME):].partition("/")
    fn = _resolvers.get(source) if sep else None
    if fn is None:
        return ""
    try:
        return fn(rest) or ""
    except Exception:
        return ""


def scrub_art_url(url: str) -> str:
    """Older tide versions kept a subsonic cover as its getCoverArt url,
    sign-in and all, and wrote that to the session and history files. Turn
    one of those into the name the extra sources plugin gives a cover now;
    anything else comes back as is. (subsonic itself left core in tide 4;
    this stays so an old file never carries a password around.)"""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        return url
    try:
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
    except ValueError:
        return ""
    for tail in ("/rest/getCoverArt.view", "/rest/getCoverArt"):
        if parts.path.endswith(tail):
            break
    else:
        return url
    art_id = (query.get("id") or [""])[0]
    if not art_id:
        return ""
    base = f"{parts.scheme}://{parts.netloc}{parts.path[:-len(tail)]}"
    user = (query.get("u") or [""])[0]
    try:
        size = int((query.get("size") or ["320"])[0]) or 320
    except ValueError:
        size = 320
    # the same name subsonic.py's _art_ref makes (server tag / size / id)
    tag = hashlib.sha1(f"{base}\n{user}".encode("utf-8")).hexdigest()[:12]
    return make("subsonic", f"{tag}/{size}/{urllib.parse.quote(str(art_id), safe='')}")
