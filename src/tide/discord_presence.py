"""Discord rich presence, part of tide.

It was tide/discord_rpc.py until 3.0, then a store plugin that needed the
user's own Discord application id and a vendored pypresence. Since tide 4 it
is core again: tide talks to Discord's local IPC itself (tide.discord_ipc),
and one application id built into tide (TIDE_APP_ID) is what Discord shows
as "Listening to ...". A user who wants their own name and pictures types
their own id in settings and that one is used instead.

The class below is the plugin's, ported: the song, the cover, links, lyric
lines paced to Discord's rate limit, the switches. What changed is that it
reads tide's player and queue directly (CoreFeed) and sends through an
IpcClient, which does its blocking I/O on its own thread.

When the store plugin "discord" is also installed, this wins: the plugin
host refuses to start it (plugin_host.CORE_OWNED), so the two never both
publish. Removing it from the store is a release step.

Failures are never fatal and never loud. No Discord running means nothing
is sent and a connect is tried every few seconds.
"""
from __future__ import annotations

import logging
import os
import re
import time
from bisect import bisect_right
from collections import deque
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QObject, QTimer, Signal

from .discord_ipc import (ACTIVITY_LISTENING, ACTIVITY_PLAYING, ACTIVITY_WATCHING,
                          STATUS_DETAILS, IpcClient)

log = logging.getLogger("tide.discord")

# The application id tide ships with. Discord shows that application's name
# ("Listening to <name>") and its art, so it is tide's own application,
# made at discord.com/developers by the person who owns tide. While this is
# empty presence is off for everyone who hasn't typed an id of their own.
TIDE_APP_ID = "1516169163607904438"


def resolve_app_id(own: str = "") -> str:
    """the application id presence uses: the user's own if they typed a
    usable one (digits only, as Discord's are), else tide's. DISCORD_APP_ID
    in the environment beats both, for development."""
    env = os.environ.get("DISCORD_APP_ID", "").strip()
    if env:
        return env
    own = (own or "").strip()
    if own.isdigit() and 15 <= len(own) <= 24:
        return own
    return TIDE_APP_ID


# activity types, as discord_ipc numbers them
_TYPES = {"listening": ACTIVITY_LISTENING, "playing": ACTIVITY_PLAYING,
          "watching": ACTIVITY_WATCHING}

# tide's play states as ctx.playback says them
_PLAYING = "playing"
_PAUSED = "paused"


# Discord silently drops presence writes past 5 per 20 s. Every push goes
# through a trailing-edge timer that sends the *latest* desired state when
# the budget allows, so a burst of skips or play/pause collapses into one
# send of the final state and a pause/clear is never the write that drops.
PUSH_BUDGET = 5
PUSH_WINDOW_S = 20.0
# Track changes, pause and resume: at least this far apart, inside the budget.
MIN_PUSH_INTERVAL_S = 2.0

# Lyrics are sustained traffic (a line every few seconds for the whole
# song), so they may use at most this many writes of any 20 s window. The
# last one is held back for pause/skip.
LYRIC_BUDGET = 4
# Lyric writes never closer than this.
MIN_LYRIC_INTERVAL_S = 2.5
# ...and paced like a token bucket: one write's worth comes back every
# LYRIC_REFILL_S, at most LYRIC_BURST saved up. Spending the window's
# budget in a burst left the rest of it dark, so the lines in between all
# had to ride along on one write, ten seconds early. Only writes that put
# new lines up spend from it; every write counts against the hard window.
LYRIC_REFILL_S = 5.0
LYRIC_BURST = 1.0
# A line is pushed this far ahead of its timestamp (song time): Discord
# takes about a second to reach the people looking at the profile.
LYRIC_LEAD_S = 0.8
# A write never carries lines further ahead than this (song seconds). When
# the budget is tight, a line too far out waits for a later write instead
# of showing up absurdly early.
LYRIC_REACH_S = 12.0
# A break between lines (an instrumental, a long wait for the next line)
# shows the lyrics tab's three dots instead of the last line. Only when
# the next line is still this far off once the dots' write can go out:
# the dots cost a lyric write, and the next line needs one back by the
# time it's due. The intro keeps artist · album, the one moment the
# profile names the artist.
BREAK_MIN_LEFT_S = LYRIC_REFILL_S + 0.5
# The dots light up through the break like the lyrics tab's: one, two,
# then all three. A lyric write goes out every LYRIC_REFILL_S at best and
# the next line needs one on time, so a step only goes when it leaves
# that write free, and the last step a break can afford is always the
# full row: the dots are full when the line lands. A break with room for
# only the one write shows the full row from the start.
DOT_STAGES = ("● ○ ○", "● ● ○", "● ● ●")
# A new track's write waits this long so it usually goes out together with
# the "audio started" one (two writes per song start became one).
TRACK_SETTLE_S = 1.0
# Discord's state field limit.
STATE_MAX = 128
_LYRIC_JOIN = " / "

# The "censor explicit words" option: the strong swears and slurs, small on
# purpose. Whole words only, with the usual endings (fucking, shitty,
# bitches); a hit keeps its first letter and the rest becomes asterisks.
CENSOR_WORDS = (
    "fuck", "motherfuck", "shit", "bullshit", "bitch", "cunt", "asshole",
    "bastard", "dick", "dickhead", "cock", "pussy", "whore", "slut",
    "nigger", "nigga", "faggot", "fag", "retard", "tranny",
)
_CENSOR_ENDINGS = ("s", "es", "ies", "ed", "er", "ers", "ing", "in['\u2019]?",
                   "y", "ty", "ted", "ter", "ters", "ting", "tin", "z")
_CENSOR_RE = re.compile(
    r"(?<!\w)(?:" + "|".join(sorted(CENSOR_WORDS, key=len, reverse=True)) + r")"
    r"(?:" + "|".join(_CENSOR_ENDINGS) + r")?(?!\w)",
    re.IGNORECASE,
)


def censor(text: str) -> str:
    """``text`` with the words in CENSOR_WORDS masked: first letter kept
    (in its own case), every other letter or digit an asterisk. Same length
    as the input, so the state field's budget is unaffected."""
    return _CENSOR_RE.sub(
        lambda m: m.group()[0] + re.sub(r"\w", "*", m.group()[1:]), text)


# A cover url goes to discord's servers and from there to anyone who opens
# the profile, so it has to be one a stranger may see. Sources whose covers
# come off the user's own server never qualify: the address alone says
# where that server is, and on an older tide a subsonic cover url also
# carried the account's token.
_PRIVATE_ART_SOURCES = frozenset({"subsonic"})
_SIGN_IN_PARAMS = frozenset({
    "token", "access_token", "api_key", "apikey", "auth", "password", "pass",
})


def public_art(url: str, source: str = "") -> str:
    """``url`` if it's fit to show on a discord profile, else "". That
    means a plain https address: not one of tide's own cover names
    (``tide-art:...``, which only tide can read), no user:password@ in
    it, nothing in the query that looks like a sign-in."""
    if not isinstance(url, str) or not url.lower().startswith("https://"):
        return ""
    if source in _PRIVATE_ART_SOURCES:
        return ""
    try:
        parts = urlsplit(url)
        names = {k.lower() for k in parse_qs(parts.query, keep_blank_values=True)}
    except ValueError:
        return ""
    if not parts.hostname or parts.username or parts.password:
        return ""
    if names & _SIGN_IN_PARAMS:
        return ""
    # the subsonic api's shape, whatever the source calls itself
    if "/rest/" in parts.path and ({"t", "s"} <= names or "p" in names):
        return ""
    return url


@dataclass
class _Activity:
    title: str
    artists: str
    album: str
    duration_seconds: int
    # None while the track is still resolving/loading. Set the moment the
    # player transitions to PLAYING (or resumes from pause) to ``time.time()
    # - current_position`` so Discord's elapsed clock matches actual audio.
    started_at: float | None
    paused: bool
    art_url: str = ""
    source: str = ""
    # Playback rate (1.0 = normal). Discord fills its progress bar in real
    # wall-clock time, so a slowed/sped track needs start/end scaled by this
    # or the bar drifts out of sync with the audio.
    speed: float = 1.0
    # The lyric text on the profile right now (one line, or the lines that
    # fall inside one push window joined with " / "). Empty = no line under
    # the playhead; the state field falls back to artist · album.
    lyric: str = ""
    # Links (https only; "" = none): the track, its first artist, its album.
    track_url: str = ""
    artist_url: str = ""
    album_url: str = ""


class DiscordPresence(QObject):
    """Presence: turns what tide is playing into activities, paces them to
    Discord's rate limit and hands them to an IpcClient (which owns the
    connection and reconnects by itself)."""

    connection_changed = Signal(bool)   # True when connected
    # crosses from the client's thread to this one
    _link = Signal(bool)
    _refused = Signal(str)

    def __init__(self, feed, case=None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._feed = feed
        # the theme's letter case (theming.styled_case)
        self._case = case or (lambda text: text)
        self._link.connect(self._on_link)
        self._refused.connect(self._on_refused)

        # anything with update(**fields) and clear(): an IpcClient, or a
        # stand-in in tests. Set while presence is on.
        self._client = None
        # builds the client; tests swap it for one that talks to a fake
        self._make_client = lambda app_id: IpcClient(
            app_id, on_state=self._link.emit, on_fatal=self._refused.emit)
        self._app_id: str = ""
        self._enabled: bool = False
        self._connected: bool = False
        self._last_activity: _Activity | None = None
        # Presence customization (see Settings.discord_* / set_options).
        self._details_template: str = ""
        self._state_template: str = ""
        self._show_paused: bool = False
        self._show_progress: bool = True
        self._activity_type: str = "listening"
        # What the member list says after the verb: "song" (line 1) or
        # "app" (the Discord application's name, the old behaviour).
        self._status_display: str = "song"
        # Title / artist / cover link out, plus a "listen on" button.
        self._links: bool = True
        # Privacy: hide the presence entirely, or just for local files.
        self._hidden: bool = False
        self._hide_local: bool = False
        # Mask swear words in the lyric line (see censor()).
        self._censor: bool = True
        # Whether Discord currently shows something of ours (so a hidden
        # presence clears once instead of on every event).
        self._showing: bool = False
        # The synced lyrics of the current track (LyricTracker), and which
        # of its lines are on the profile now as (first, last).
        self._lyric_times: list[float] = []
        self._lyric_lines: list[str] = []
        self._lyric_shown: tuple[int, int] | None = None
        # fn(song seconds) -> (begin, end) of the lyric break there, or
        # None: ctx.lyrics.break_at, on tide newer than 3.2.0.
        self._break_at = None
        # Last known playback position (seconds). Tracked from
        # ``position_changed`` so ``_on_state_changed(PLAYING)`` can anchor
        # ``started_at`` to actual audio progress on first-play or resume.
        self._last_position: float = 0.0

        # Outbound rate-limit guard. Every push/clear request updates
        # ``_last_activity`` then asks this trailing-edge timer to flush the
        # current desired state; the timer reads the latest activity at fire
        # time, so intermediate states collapse into the final one. The
        # deque holds when recent writes went out (monotonic), for the budget.
        self._push_times: deque[float] = deque()
        self._lyric_tokens: float = LYRIC_BURST
        self._lyric_tokens_at: float = 0.0
        self._flush_timer = QTimer(self)
        self._flush_timer.setSingleShot(True)
        self._flush_timer.timeout.connect(self._flush)

    # ---------- lifecycle ----------

    def configure(self, own_app_id: str | None, enabled: bool) -> None:
        """Switch presence on or off and pick the application id (the
        user's own, else tide's). Off, or no id to use: nothing runs and
        nothing is sent."""
        app_id = resolve_app_id(own_app_id or "")
        wants_on = bool(enabled) and bool(app_id)
        creds_changed = app_id != self._app_id
        was_enabled = self._enabled

        self._app_id = app_id
        self._enabled = wants_on

        if was_enabled and (not wants_on or creds_changed):
            self._disconnect()
        if wants_on and (self._client is None):
            self._try_connect()

    def set_options(
        self,
        *,
        details_template: str = "",
        state_template: str = "",
        show_paused: bool = False,
        show_progress: bool = True,
        activity_type: str = "listening",
        status_display: str = "song",
        links: bool = True,
        hidden: bool = False,
        hide_local: bool = False,
        censor: bool = True,
    ) -> None:
        """Presence customization knobs (Settings → discord). Applying them
        re-pushes the current activity so the profile updates without
        waiting for the next track/state event."""
        new = (
            (details_template or "").strip(),
            (state_template or "").strip(),
            bool(show_paused),
            bool(show_progress),
            activity_type if activity_type in ("listening", "playing", "watching")
            else "listening",
            status_display if status_display in ("song", "app") else "song",
            bool(links),
            bool(hidden),
            bool(hide_local),
            bool(censor),
        )
        old = (self._details_template, self._state_template, self._show_paused,
               self._show_progress, self._activity_type, self._status_display,
               self._links, self._hidden, self._hide_local, self._censor)
        if new == old:
            return
        (self._details_template, self._state_template, self._show_paused,
         self._show_progress, self._activity_type, self._status_display,
         self._links, self._hidden, self._hide_local, self._censor) = new
        if self._connected and (self._last_activity is not None or self._showing):
            self._push_current()

    def set_hidden(self, hidden: bool) -> None:
        """The quick privacy switch (tray). Same as set_options(hidden=)."""
        hidden = bool(hidden)
        if hidden == self._hidden:
            return
        self._hidden = hidden
        if self._connected:
            self._push_current()

    @property
    def hidden(self) -> bool:
        return self._hidden

    def start_wire(self) -> None:
        """Subscribe to track + state changes so presence stays current."""
        f = self._feed
        f.track_changed.connect(self._on_current_changed)
        f.state_changed.connect(self._on_state_changed)
        f.duration_changed.connect(self._on_duration_changed)
        f.position_changed.connect(self._on_position_changed)
        f.speed_changed.connect(self._on_speed_changed)

    def shutdown(self) -> None:
        self._flush_timer.stop()
        self._disconnect()

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---------- connection ----------

    def _try_connect(self) -> None:
        """start the client. It does its own connecting, retrying and
        reconnecting; ``connection_changed`` says when Discord is there."""
        if not self._enabled or self._client is not None or not self._app_id:
            return
        self._client = self._make_client(self._app_id)
        start = getattr(self._client, "start", None)
        if start is not None:
            start()

    def _on_link(self, up: bool) -> None:
        """Discord came or went (a queued signal from the client's thread)."""
        if up == self._connected:
            return
        self._connected = up
        if up:
            self.connection_changed.emit(True)
            if self._last_activity is not None:
                self._push_current()
        else:
            # whatever was on the profile went with the connection
            self._showing = False
            self.connection_changed.emit(False)

    def _on_refused(self, why: str) -> None:
        # Discord doesn't know the application id: no point trying again
        # until the id changes
        log.warning("discord refused the application id (%s); presence is off", why)
        self._client = None
        self._enabled = False
        if self._connected:
            self._connected = False
            self.connection_changed.emit(False)

    def _disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            stop = getattr(client, "stop", None)
            if stop is not None:
                stop()          # takes the profile line off, closes, joins
            else:
                try:
                    client.clear()
                except Exception:
                    pass
        self._showing = False
        self._flush_timer.stop()
        if self._connected:
            self._connected = False
            self.connection_changed.emit(False)

    # ---------- track signal handlers ----------

    def _on_current_changed(self, track) -> None:
        self._lyric_shown = None
        if track is None:
            self._last_activity = None
            self._last_position = 0.0
            # Route through the throttle so the clear can't be the write Discord
            # drops — _flush() clears when _last_activity is None.
            self._push_current()
            return
        # Reset cached position — the new track hasn't started, so position 0
        # is the correct anchor if the PLAYING signal beats the first
        # position_changed tick (which it usually does).
        self._last_position = 0.0
        self._last_activity = _Activity(
            title=track.title or "",
            artists=track.artists or "",
            album=track.album or "",
            duration_seconds=int(track.duration or 0),
            # No timestamps yet — the song is still resolving/buffering.
            # _on_state_changed(PLAYING) will set this when audio starts.
            started_at=None,
            paused=False,
            # only a cover a stranger may see; the rest fall back to the
            # source's own picture (see _flush)
            art_url=public_art(track.art_url or "", getattr(track, "source", "") or ""),
            source=getattr(track, "source", "") or "",
            # Carry the current playback rate onto the new track — speed is a
            # global player setting that persists across skips.
            speed=self._current_speed(),
            track_url=track.link, artist_url=track.artist_link, album_url=track.album_link,
        )
        # Push title/artist/album only so Discord shows what's coming up.
        # The progress bar appears once audio actually starts; a fast start
        # lands inside the settle and both go out as one write.
        self._push_current(settle=TRACK_SETTLE_S)

    def _on_state_changed(self, state) -> None:
        if self._last_activity is None:
            return
        if state == _PLAYING:
            # Anchor Discord's elapsed clock to actual playback position so
            # the resolve+buffer gap doesn't get counted as "elapsed". The
            # formula is self-correcting and works for first-play (position≈0),
            # resume-from-pause (position=where the user left off), and
            # reconnect-mid-song. Position is divided by speed because Discord
            # measures elapsed in wall-clock seconds, and it takes
            # ``position/speed`` real seconds to reach that audio position.
            self._last_activity.started_at = self._anchor(self._last_position, self._last_activity.speed)
            was_paused = self._last_activity.paused
            self._last_activity.paused = False
            # Always push on PLAYING — either we're setting the start time
            # for the first time, or we just unpaused. Either way the activity
            # shape changed.
            if was_paused or self._last_activity.started_at is not None:
                self._push_current()
        elif state == _PAUSED:
            if not self._last_activity.paused:
                self._last_activity.paused = True
                self._push_current()
        # IDLE / STOPPED / LOADING: don't push. Keep the prior activity up
        # until either a new track arrives or audio actually starts.

    def _on_duration_changed(self, secs: float) -> None:
        if self._last_activity is None:
            return
        new_dur = int(secs)
        if new_dur == self._last_activity.duration_seconds:
            return
        self._last_activity.duration_seconds = new_dur
        # Re-push when audio is already running so Discord picks up the
        # progress-bar end timestamp (mpv sometimes reports duration a frame
        # or two after PLAYING fires; without this, Discord shows just
        # elapsed-since-start without the "/ total" until the next event).
        if self._last_activity.started_at is not None and not self._last_activity.paused:
            self._push_current()

    def _on_position_changed(self, secs: float) -> None:
        # Discord renders the clock smoothly from the `start` field, so ticks
        # never push by themselves. The position anchors started_at on
        # resume / reconnect, and drives the lyric schedule.
        self._last_position = float(secs)
        self._lyric_tick()

    def _on_speed_changed(self, rate: float) -> None:
        # A speed change reshapes Discord's progress bar (its end timestamp is
        # derived from duration/speed), so re-anchor to the current position at
        # the new rate and re-push. Only meaningful once audio is actually
        # playing — otherwise started_at stays None and the next PLAYING event
        # will anchor with the right speed anyway.
        if self._last_activity is None:
            return
        self._last_activity.speed = max(0.01, float(rate))
        if self._last_activity.started_at is not None and not self._last_activity.paused:
            self._last_activity.started_at = self._anchor(self._last_position, self._last_activity.speed)
            self._push_current()

    def set_lyric_timeline(self, timeline: object) -> None:
        """The current track's synced lyrics as ``(times, lines)``, or None
        (no timed lyrics, the feature is off, or the track changed). Fed by
        LyricTracker, which is gated by the settings toggle upstream."""
        if isinstance(timeline, tuple) and len(timeline) == 2:
            times, lines = timeline
            self._lyric_times = [float(t) for t in times]
            self._lyric_lines = [str(line) for line in lines]
        else:
            self._lyric_times = []
            self._lyric_lines = []
        self._lyric_shown = None
        a = self._last_activity
        if a is not None and a.lyric and not self._lyric_times:
            self._push_current()          # take the old lyric off the profile
        else:
            self._lyric_tick()

    def set_break_source(self, fn) -> None:
        """``fn(seconds)`` gives the lyric break at that song time as
        ``(begin, end)``, or None. Without one there are no dots."""
        self._break_at = fn

    def _break_ahead(self, ahead: float, a: "_Activity") -> tuple | None:
        """The break to show dots for at song time ``ahead``, or None.
        Dots already up stay until the next line; new ones need
        BREAK_MIN_LEFT_S to go once their write can, and the intro never
        gets them."""
        fn = self._break_at
        if fn is None or not self._lyric_times or ahead < self._lyric_times[0]:
            return None
        try:
            span = fn(ahead)
        except Exception:
            return None
        if not span:
            return None
        if a.lyric in DOT_STAGES:
            return span
        goes = max(time.monotonic(), self._lyric_slot())
        if goes + BREAK_MIN_LEFT_S > self._line_due(span, ahead, a):
            return None
        return span

    def _line_due(self, span: tuple, ahead: float, a: "_Activity") -> float:
        """When (monotonic) the line after break ``span`` needs its write."""
        return time.monotonic() + max(0.0, float(span[1]) - ahead) / max(0.01, a.speed)

    def _dots_for(self, span: tuple, ahead: float, a: "_Activity") -> str:
        """The dots for a write going out now: the full row if no other
        step fits before the line, else one or two lit by how far into
        the break the song is."""
        if self._lyric_slot(after_write=True) + LYRIC_REFILL_S > self._line_due(span, ahead, a):
            return DOT_STAGES[-1]
        begin, end = float(span[0]), float(span[1])
        done = (ahead - begin) / max(0.01, end - begin)
        return DOT_STAGES[min(1, max(0, int(done * 3)))]

    def _dot_step(self, span: tuple, ahead: float, a: "_Activity") -> str | None:
        """The dots' next stage, if one is due, a write can go out now, and
        that write still leaves one for the next line in time."""
        now = time.monotonic()
        if self._lyric_slot() > now + 0.01:
            return None
        want = self._dots_for(span, ahead, a)
        if want == a.lyric or DOT_STAGES.index(want) < DOT_STAGES.index(a.lyric):
            return None
        if self._lyric_slot(after_write=True) > self._line_due(span, ahead, a):
            return None
        return want

    def _lyric_tick(self) -> None:
        """Ask for a lyric write when the line about to be sung isn't on the
        profile yet, or a gap starts while a lyric still is. "About to" is
        LYRIC_LEAD_S ahead of the playhead, to cover Discord's delay."""
        a = self._last_activity
        if (a is None or a.paused or a.started_at is None or not self._connected
                or not self._lyric_times or self._suppressed(a)):
            return
        ahead = self._last_position + LYRIC_LEAD_S * a.speed
        span = self._break_ahead(ahead, a)
        if span is not None:
            if a.lyric not in DOT_STAGES or self._dot_step(span, ahead, a):
                self._push_current(lyric=True)
            return
        i = self._lyric_index(ahead)
        if i is None:
            if a.lyric:
                self._push_current(lyric=True)
            return
        shown = self._lyric_shown
        if shown is not None and shown[0] <= i <= shown[1]:
            return
        self._push_current(lyric=True)

    def _break_before(self, start: float) -> bool:
        """Whether a break leads up to the line starting at ``start``: a
        line past an instrumental doesn't ride along early."""
        fn = self._break_at
        if fn is None:
            return False
        try:
            return bool(fn(start - 0.05))
        except Exception:
            return False

    def _lyric_index(self, position: float) -> int | None:
        """The line sung at ``position`` (song time), None in a gap."""
        i = bisect_right(self._lyric_times, position) - 1
        if i < 0 or not self._lyric_lines[i].strip():
            return None
        return i

    def _lyric_text(self, i: int) -> str:
        """Line ``i`` as it goes on the profile: trimmed, and masked when
        the censor option is on."""
        line = self._lyric_lines[i].strip()
        return censor(line) if self._censor else line

    def _compose_lyric(self, a: _Activity) -> tuple[str, tuple[int, int] | None]:
        """The lyric text for a write going out now: the line about to be
        sung, plus every following line that starts before the next lyric
        write could. Discord allows a write every few seconds at best, so a
        fast verse used to lose the lines that came and went in between;
        now they ride along ("line one / line two"), a little early rather
        than never. Stops at a gap and at the state field's length."""
        if not self._lyric_times or a.paused or a.started_at is None:
            return "", None
        ahead = self._last_position + LYRIC_LEAD_S * a.speed
        span = self._break_ahead(ahead, a)
        if span is not None:
            if a.lyric in DOT_STAGES:
                # a write that isn't this break's step (a pause, a skip)
                # keeps the dots where they are unless a step fits
                return self._dot_step(span, ahead, a) or a.lyric, None
            return self._dots_for(span, ahead, a), None
        i = self._lyric_index(ahead)
        if i is None:
            return "", None
        now = time.monotonic()
        nxt = self._lyric_slot(after_write=True)
        # A line rides along only if the next write would show it late:
        # starting before that write's own lead point, with half the lead
        # as slack (a line it would show 0.4 s ahead is fine to wait for).
        limit = (ahead + min(LYRIC_REACH_S, max(0.0, nxt - now) * a.speed)
                 - LYRIC_LEAD_S / 2)
        parts = [self._lyric_text(i)]
        j = i
        room = STATE_MAX - 2                       # "♪ "
        while j + 1 < len(self._lyric_times) and self._lyric_times[j + 1] < limit:
            line = self._lyric_text(j + 1)
            if not line or self._break_before(self._lyric_times[j + 1]):
                break
            if len(_LYRIC_JOIN.join(parts + [line])) > room:
                break
            parts.append(line)
            j += 1
        return _LYRIC_JOIN.join(parts), (i, j)

    def _current_speed(self) -> float:
        try:
            return max(0.01, float(self._feed.speed()))
        except Exception:
            return 1.0

    @staticmethod
    def _anchor(position: float, speed: float) -> float:
        """Virtual unix start time such that Discord's wall-clock elapsed
        (now - start) equals the real time taken to reach ``position`` at
        ``speed``. Pairs with ``end = start + duration/speed`` in the push."""
        speed = speed if speed > 0 else 1.0
        return time.time() - max(0.0, position) / speed

    # ---------- presence push ----------

    def _push_current(self, *, lyric: bool = False, settle: float = 0.0) -> None:
        """Request that Discord reflect the current ``_last_activity``.

        Coalesced through a trailing-edge timer: if the budget doesn't allow
        a write now, the timer fires when it does and sends the state as it
        is *then*, so a burst of state changes (skip, duration frame, quick
        play/pause) collapses into one send of the final state. That's what
        makes pause/skip reliably stop the presence: Discord drops writes
        past 5 per 20 s, so without the guard a rapid clear could be the one
        that gets swallowed, leaving a stale "playing" on the profile.

        ``lyric`` writes get a smaller share of the budget (LYRIC_BUDGET)
        and a longer spacing, so pause/skip always has a write in reserve.
        The pending timer keeps the *earliest* requested deadline: an urgent
        push shortens a pending lyric wait, never the reverse.
        """
        if not self._connected:
            return
        if lyric:
            target = self._lyric_slot()
        else:
            target = self._slot(PUSH_BUDGET, MIN_PUSH_INTERVAL_S)
        target = max(target, time.monotonic() + settle)
        delay_ms = int((target - time.monotonic()) * 1000)
        if delay_ms <= 0:
            self._flush()
            return
        if self._flush_timer.isActive() and self._flush_timer.remainingTime() <= delay_ms:
            return
        self._flush_timer.start(delay_ms)

    def _slot(self, limit: int, gap: float, also: float | None = None) -> float:
        """Earliest monotonic time a write may go out such that the last
        PUSH_WINDOW_S holds fewer than ``limit`` writes and the previous
        one is ``gap`` behind. ``also`` counts a hypothetical write at that
        time (the one being composed)."""
        now = time.monotonic()
        while self._push_times and self._push_times[0] <= now - PUSH_WINDOW_S:
            self._push_times.popleft()
        recent = list(self._push_times)
        if also is not None:
            recent.append(also)
        t = now
        if recent:
            t = max(t, recent[-1] + gap)
        if len(recent) >= limit:
            t = max(t, recent[-limit] + PUSH_WINDOW_S + 0.05)
        return t

    def _tokens(self, now: float) -> float:
        return min(LYRIC_BURST, self._lyric_tokens
                   + max(0.0, now - self._lyric_tokens_at) / LYRIC_REFILL_S)

    def _spend(self, now: float, *, lyric: bool = False) -> None:
        """Book a write that is going out now."""
        self._push_times.append(now)
        if lyric:
            self._lyric_tokens = max(-1.0, self._tokens(now) - 1.0)
            self._lyric_tokens_at = now

    def _lyric_slot(self, *, after_write: bool = False) -> float:
        """When the next lyric write may go out. ``after_write``: as if one
        were going out right now (to see how far ahead it should reach)."""
        now = time.monotonic()
        tokens = self._tokens(now) - (1.0 if after_write else 0.0)
        paced = now + max(0.0, 1.0 - tokens) * LYRIC_REFILL_S
        window = self._slot(LYRIC_BUDGET, MIN_LYRIC_INTERVAL_S,
                            also=now if after_write else None)
        return max(paced, window)

    def _suppressed(self, a: "_Activity | None") -> bool:
        """Whether nothing should be on the profile right now."""
        if a is None or self._hidden:
            return True
        if self._hide_local and a.source == "local":
            return True
        return a.paused and not self._show_paused

    def _flush(self) -> None:
        # Cancel any pending trailing fire — whether we were called by the
        # timer or directly, this send covers the latest state.
        self._flush_timer.stop()
        if not self._connected or self._client is None:
            return
        a = self._last_activity

        # No track: nothing to show. Paused: hide the presence entirely by
        # default — most users don't want "paused tide" sitting on their
        # profile while they walked away — unless they opted into the
        # "show paused" presence. Hidden (the privacy switch, or a local
        # file with local sharing off): nothing either.
        if self._suppressed(a):
            if a is not None:
                a.lyric = ""
            self._lyric_shown = None
            self._clear()
            return
        before = a.lyric
        a.lyric, self._lyric_shown = self._compose_lyric(a)
        self._spend(time.monotonic(), lyric=bool(a.lyric) and a.lyric != before)

        # Per-source label for large_text / small_text and the {source}
        # template placeholder. Some Discord apps have per-source asset keys
        # uploaded (ytmusic, soundcloud, etc.); if so we use them, otherwise
        # fall back to "tide". Bare slug as asset key — Discord ignores
        # unknown keys silently. Stored in canonical casing; styled_case
        # rewrites them to the active typography.case (so brutalist sees
        # "youtube music", upper-case "YOUTUBE MUSIC", synthwave the l33t
        # variant, etc.).
        source_label_raw = {
            "ytmusic": "YouTube Music",
            "soundcloud": "SoundCloud",
            "bandcamp": "Bandcamp",
            "mixcloud": "Mixcloud",
            "local": "Local Files",
            "spotify": "Spotify",
            "apple": "Apple Music",
        }.get(a.source, "tide")

        # Honor the active theme's typography.case so brutalist users get
        # lowercase presence, synthwave gets l33t, etc.
        styled_case = self._case
        source_label = styled_case(source_label_raw)

        def fill(template: str) -> str:
            """User template → text. A template that errors (unknown
            {placeholder}, stray brace) or collapses to nothing yields ""
            so the caller falls back to the default line."""
            try:
                return template.format(
                    title=a.title, artists=a.artists, album=a.album,
                    source=source_label_raw,
                ).strip()
            except Exception:
                return ""

        details = (
            fill(self._details_template) if self._details_template else ""
        ) or (a.title or "tide").strip()
        details = styled_case(details)

        artist_link = ""
        # State-line precedence: a live lyric takes over while one is under
        # the playhead (the ♪ prefix makes it read as a lyric rather than a
        # weird second title, and keeps one-word lines above Discord's 2-char
        # field minimum); then the user's template; then artist · album.
        if a.paused:
            state_text = styled_case("⏸ paused")
        elif a.lyric:
            state_text = styled_case(f"♪ {a.lyric}")
        elif self._state_template and fill(self._state_template):
            state_text = styled_case(fill(self._state_template))
        else:
            state_parts: list[str] = []
            if a.artists:
                state_parts.append(styled_case(a.artists))
            if a.album:
                state_parts.append(styled_case(a.album))
            state_text = " · ".join(state_parts) or "—"
            # Only this line is about the artist, so only it links there.
            artist_link = a.artist_url

        # When started_at is set (audio actually started), include the unix-
        # second start + end timestamps so Discord renders the "0:34 / 3:42"
        # progress bar. When it's None (track is still resolving/loading), we
        # show the title+artist+album without timestamps — Discord renders
        # just the song info, no clock — and the bar appears the instant
        # audio starts via _on_state_changed. The user can switch the bar
        # off wholesale; a paused presence never shows one (the timestamps
        # would keep counting wall-clock while the audio stands still).
        duration_secs = max(0, a.duration_seconds)
        if a.started_at is None or a.paused or not self._show_progress:
            start_s = 0
            end_s = 0
        else:
            start_s = int(a.started_at)
            if duration_secs > 0:
                # End is scaled by playback speed: at 0.5x the song really
                # ends 2x later in wall-clock time, and Discord's bar advances
                # in wall-clock, so the end timestamp must stretch to match or
                # the bar races ahead of the audio.
                speed = a.speed if a.speed > 0 else 1.0
                end_s = int(a.started_at + duration_secs / speed)
            else:
                end_s = 0

        activity_type = _TYPES.get(self._activity_type, ACTIVITY_LISTENING)

        kwargs: dict = {
            "activity_type": activity_type,
            "details": details[:128],
            "state": (state_text or "—")[:128],
            "large_text": source_label,
            "small_text": styled_case("tide"),
        }
        if start_s > 0:
            kwargs["start"] = start_s
            if end_s > 0:
                kwargs["end"] = end_s
        if a.art_url:
            kwargs["large_image"] = a.art_url
        else:
            # No cover discord may have (local files, a self-hosted
            # server). Try the source-named asset; Discord will silently
            # fall back if the user's app hasn't uploaded that key.
            kwargs["large_image"] = a.source or "tide"
        # Tag the small-image badge with the source slug so Discord apps
        # that have per-source icons uploaded get them; falls back silently
        # if absent.
        if a.source:
            kwargs["small_image"] = a.source

        # The member list reads "listening to <song>" instead of "listening
        # to <app name>". A Discord too old for the field ignores it, or
        # refuses and the client drops it for the run.
        if self._status_display == "song":
            kwargs["status_display_type"] = STATUS_DETAILS

        if self._links and a.track_url:
            kwargs["details_url"] = a.track_url
            kwargs["large_url"] = a.album_url or a.track_url
            if artist_link:
                kwargs["state_url"] = artist_link
            # Discord shows buttons to everyone but you, max 32 characters.
            label = styled_case(f"listen on {source_label_raw}")
            kwargs["buttons"] = [{"label": label[:32], "url": a.track_url}]

        self._send(kwargs)

    def _send(self, kwargs: dict) -> None:
        self._client.update(**kwargs)
        self._showing = True

    def _clear(self) -> None:
        if not self._connected or self._client is None or not self._showing:
            return
        self._spend(time.monotonic())
        self._client.clear()
        self._showing = False


# ---------------------------------------------------------------------------
# wiring into tide
# ---------------------------------------------------------------------------

class CoreFeed(QObject):
    """what DiscordPresence listens to, straight from tide's player and
    queue: the same five signals the plugin's feed gave it."""
    track_changed = Signal(object)       # plugin_api.TrackInfo | None
    state_changed = Signal(str)          # idle / loading / playing / paused
    duration_changed = Signal(float)
    position_changed = Signal(float)
    speed_changed = Signal(float)

    def __init__(self, window, player, queue) -> None:
        super().__init__()
        self._window = window
        self.position = 0.0
        player.state_changed.connect(lambda st: self.state_changed.emit(self._state(st)))
        player.position_changed.connect(self._on_position)
        player.duration_changed.connect(lambda s: self.duration_changed.emit(float(s)))
        if hasattr(player, "speed_changed"):
            player.speed_changed.connect(lambda r: self.speed_changed.emit(float(r)))
        queue.current_changed.connect(lambda tr: self.track_changed.emit(self._info(tr)))
        self._player, self._queue = player, queue

    @staticmethod
    def _state(st) -> str:
        return str(getattr(st, "value", st) or "idle")

    @staticmethod
    def _info(track):
        from .plugin_api import track_info
        return track_info(track)

    def _on_position(self, seconds: float) -> None:
        self.position = float(seconds)
        self.position_changed.emit(self.position)

    def speed(self) -> float:
        btn = getattr(self._window, "speed_btn", None)
        try:
            return float(btn.speed()) if btn is not None else 1.0
        except Exception:
            return 1.0

    def current(self):
        tr = getattr(self._window, "_current", None)
        if tr is None:
            tr = getattr(self._queue, "current", None)
        return self._info(tr)

    def state(self) -> str:
        return self._state(getattr(self._player, "state", None))


# settings field -> DiscordPresence.set_options keyword
_OPTION_FIELDS = {
    "discord_details_template": "details_template",
    "discord_state_template": "state_template",
    "discord_show_paused": "show_paused",
    "discord_show_progress": "show_progress",
    "discord_activity_type": "activity_type",
    "discord_status_display": "status_display",
    "discord_links": "links",
    "discord_hidden": "hidden",
    "discord_hide_local": "hide_local",
    "discord_censor": "censor",
}


class DiscordService(QObject):
    """Presence as tide runs it: owns the feed, the presence object, the
    lyric tracker (only while live lyrics are on) and the tray's "hide from
    discord" switch. ``apply(settings)`` is the one entry for settings."""

    def __init__(self, window, player, queue, parent: QObject | None = None) -> None:
        super().__init__(parent)
        from . import theming
        self._window, self._player, self._queue = window, player, queue
        self.feed = CoreFeed(window, player, queue)
        self.presence = DiscordPresence(self.feed, theming.styled_case, parent=self)
        self.presence.start_wire()
        self._tracker = None
        self._lyrics_on = False
        self._tray_action = None

    # ---- settings ----

    def apply(self, s) -> None:
        enabled = bool(s.discord_enabled)
        self.presence.set_options(**{kw: getattr(s, f) for f, kw in _OPTION_FIELDS.items()})
        was_on = self.presence.enabled
        self.presence.configure(s.discord_app_id, enabled)
        if self.presence.enabled and not was_on:
            # switched on mid-listen: show what is playing now, not the next song
            track = self.feed.current()
            if track is not None:
                self.presence._last_position = self.feed.position
                self.presence._on_current_changed(track)
                self.presence._on_state_changed(self.feed.state())
        self._lyrics(self.presence.enabled and bool(s.discord_lyrics_enabled))
        self._tray(enabled, bool(s.discord_hidden))

    def _lyrics(self, on: bool) -> None:
        self._lyrics_on = on
        if on and self._tracker is None:
            from .lyric_tracker import LyricTracker
            t = LyricTracker(getattr(self._window, "api", None), self._player, self._queue, self)
            t.start_wire()
            t.timeline_changed.connect(self._on_timeline)
            self.presence.set_break_source(t.break_at)
            self._tracker = t
        if self._tracker is not None:
            self._tracker.set_enabled(on)
        if not on:
            self.presence.set_lyric_timeline(None)

    def _on_timeline(self, sheet) -> None:
        if self._lyrics_on:
            self.presence.set_lyric_timeline(sheet)

    # ---- the tray's switch ----

    def _tray(self, enabled: bool, hidden: bool) -> None:
        if self._tray_action is None:
            tray = getattr(self._window, "_tray", None)
            if tray is None or not hasattr(tray, "add_plugin_action"):
                return
            from PySide6.QtGui import QAction
            action = QAction("hide from discord", self)
            action.setCheckable(True)
            action.toggled.connect(self._hide)
            tray.add_plugin_action(action)
            self._tray_action = action
            self._tray_host = tray
        a = self._tray_action
        a.blockSignals(True)
        a.setChecked(hidden)
        a.blockSignals(False)
        # the item is only worth a tray slot for people who use presence
        a.setVisible(enabled)

    def _hide(self, hidden: bool) -> None:
        # saved, so it holds across restarts
        from . import settings as settings_module
        s = getattr(self._window, "_settings", None)
        if s is None:
            return
        s.discord_hidden = bool(hidden)
        try:
            settings_module.save_fields(s, "discord_hidden")
        except Exception:       # noqa: BLE001 - the switch still works this run
            log.warning("couldn't save the discord hide switch", exc_info=True)
        self.apply(s)

    def shutdown(self) -> None:
        if self._tray_action is not None:
            try:
                self._tray_host.remove_plugin_action(self._tray_action)
            except Exception:
                pass
        self.presence.shutdown()


def attach(window, player, queue, settings) -> DiscordService:
    """build the service and apply ``settings``. Called once at launch,
    before plugins start."""
    svc = DiscordService(window, player, queue, parent=window)
    svc.apply(settings)
    return svc
