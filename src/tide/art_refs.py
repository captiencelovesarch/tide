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
