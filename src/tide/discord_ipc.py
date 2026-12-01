"""Discord's local IPC, spoken directly (no pypresence).

A running Discord client listens on a local endpoint named
``discord-ipc-0`` to ``discord-ipc-9``: a unix socket in the runtime or temp
directory on Linux and macOS, a named pipe (``\\\\.\\pipe\\discord-ipc-N``) on
Windows. Everything on it is a frame: an 8 byte little-endian header
(opcode, payload length) and a JSON payload. The handshake is opcode 0 with
the application id, the answer is a READY dispatch; after that
``SET_ACTIVITY`` commands go out as opcode 1 frames and each gets a reply.

This module has no Qt. :class:`Connection` is the blocking protocol;
:class:`IpcClient` runs one on its own thread so the GUI never waits on
Discord. Nothing here ever touches the network, and with no Discord running
the only cost is a failed ``connect`` every ``RETRY_S`` seconds.

Reads and writes happen on one thread, one after the other, never at once:
a synchronous Windows handle serialises its I/O, so a read waiting on the
pipe would block the next write.
"""
from __future__ import annotations

import json
import os
import select
import socket
import struct
import sys
import threading
import time
import uuid
from typing import Callable

OP_HANDSHAKE, OP_FRAME, OP_CLOSE, OP_PING, OP_PONG = 0, 1, 2, 3, 4
ENDPOINTS = 10
HEADER = struct.Struct("<II")
MAX_PAYLOAD = 1 << 20

CONNECT_TIMEOUT_S = 2.0
REPLY_TIMEOUT_S = 5.0
# how often a connected client with nothing to send checks that Discord is
# still there, so a Discord that quit is noticed within this long
WATCH_S = 3.0
RETRY_S = 15.0

# activity ``type`` as Discord numbers it
ACTIVITY_PLAYING, ACTIVITY_LISTENING, ACTIVITY_WATCHING = 0, 2, 3
# ``status_display_type``: what the member list says after the verb
STATUS_NAME, STATUS_STATE, STATUS_DETAILS = 0, 1, 2

# Fields only newer Discord clients understand. A client that refuses a
# write because of them gets the plain activity, for the rest of the run.
NEWER_FIELDS = ("status_display_type", "details_url", "state_url", "large_url", "buttons")


class DiscordNotRunning(Exception):
    """no endpoint answered"""


class ConnectionLost(Exception):
    """the endpoint went away (Discord quit or restarted)"""


class Refused(Exception):
    """Discord answered with an error. ``code`` is its own."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code, self.message = code, message


class InvalidApplication(Refused):
    """the handshake was turned down: not an application Discord knows"""


# ---------------------------------------------------------------------------
# where the endpoints are
# ---------------------------------------------------------------------------

def endpoint_paths(platform: str | None = None, env: dict | None = None) -> list[str]:
    """every place a Discord client could be listening, in the order to
    try: endpoint 0 everywhere first, then 1 and so on. ``platform`` and
    ``env`` are for tests; they default to this machine's."""
    platform = platform or sys.platform
    env = os.environ if env is None else env
    if platform == "win32":
        return [rf"\\.\pipe\discord-ipc-{n}" for n in range(ENDPOINTS)]
    dirs: list[str] = []
    for key in ("XDG_RUNTIME_DIR", "TMPDIR", "TMP", "TEMP"):
        d = env.get(key, "")
        if d:
            dirs.append(d)
            if key == "XDG_RUNTIME_DIR" and platform.startswith("linux"):
                # the flatpak and snap builds keep theirs one level down
                dirs += [os.path.join(d, sub) for sub in (
                    "app/com.discordapp.Discord", "app/com.discordapp.DiscordCanary",
                    "snap.discord", "snap.discord-canary")]
    dirs.append("/tmp")
    seen: list[str] = []
    for d in dirs:
        d = d.rstrip("/") or "/"
        if d not in seen:
            seen.append(d)
    return [os.path.join(d, f"discord-ipc-{n}") for n in range(ENDPOINTS) for d in seen]


# ---------------------------------------------------------------------------
# frames
# ---------------------------------------------------------------------------

def encode(op: int, payload: dict) -> bytes:
    data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    return HEADER.pack(op, len(data)) + data


class _Socket:
    """a unix socket endpoint (Linux, macOS)"""

    def __init__(self, path: str, timeout: float) -> None:
        self._s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._s.settimeout(timeout)
        try:
            self._s.connect(path)
        except BaseException:
            self._s.close()
            raise

    def send(self, data: bytes) -> None:
        self._s.settimeout(CONNECT_TIMEOUT_S)
        self._s.sendall(data)

    def readable(self, timeout: float) -> bool:
        r, _w, _x = select.select([self._s], [], [], max(0.0, timeout))
        return bool(r)

    def recv(self, n: int, timeout: float) -> bytes:
        self._s.settimeout(timeout)
        out = b""
        while len(out) < n:
            chunk = self._s.recv(n - len(out))
            if not chunk:
                raise ConnectionLost("closed")
            out += chunk
        return out

    def close(self) -> None:
        try:
            self._s.close()
        except OSError:
            pass


class _Pipe:
    """a named pipe endpoint (Windows). Plain file I/O on the pipe; the
    wait for a reply polls ``PeekNamedPipe``, since a blocking read has no
    timeout."""

    def __init__(self, path: str, timeout: float) -> None:
        self._f = open(path, "r+b", buffering=0)

    def _available(self) -> int:
        import ctypes
        import msvcrt
        from ctypes import wintypes
        avail = wintypes.DWORD(0)
        handle = msvcrt.get_osfhandle(self._f.fileno())
        ok = ctypes.windll.kernel32.PeekNamedPipe(
            wintypes.HANDLE(handle), None, 0, None, ctypes.byref(avail), None)
        if not ok:
            raise ConnectionLost("pipe closed")
        return avail.value

    def send(self, data: bytes) -> None:
        try:
            self._f.write(data)
        except OSError as exc:
            raise ConnectionLost(str(exc)) from exc

    def readable(self, timeout: float) -> bool:
        end = time.monotonic() + max(0.0, timeout)
        while True:
            if self._available() > 0:
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.02)

    def recv(self, n: int, timeout: float) -> bytes:
        out = b""
        end = time.monotonic() + timeout
        while len(out) < n:
            if not self.readable(max(0.0, end - time.monotonic())):
                raise TimeoutError("no reply")
            chunk = self._f.read(n - len(out))
            if not chunk:
                raise ConnectionLost("closed")
            out += chunk
        return out

    def close(self) -> None:
        try:
            self._f.close()
        except OSError:
            pass


def _open_transport(path: str, timeout: float):
    if path.startswith("\\\\"):
        return _Pipe(path, timeout)
    return _Socket(path, timeout)


# ---------------------------------------------------------------------------
# one connection
# ---------------------------------------------------------------------------

class Connection:
    """a handshaken connection, blocking. Not thread safe: one thread."""

    def __init__(self, transport) -> None:
        self._t = transport

    @classmethod
    def open(cls, app_id: str, paths: list[str] | None = None,
             opener: Callable = _open_transport) -> "Connection":
        """try each endpoint until one takes the handshake.
        DiscordNotRunning if none is there, InvalidApplication if Discord
        turns the id down."""
        last: Exception | None = None
        for path in (paths if paths is not None else endpoint_paths()):
            try:
                t = opener(path, CONNECT_TIMEOUT_S)
            except OSError as exc:
                last = exc
                continue
            conn = cls(t)
            try:
                conn._handshake(app_id)
            except InvalidApplication:
                conn.close()
                raise
            except (ConnectionLost, TimeoutError, OSError, ValueError) as exc:
                # an endpoint that is there but won't talk: try the next
                conn.close()
                last = exc
                continue
            return conn
        raise DiscordNotRunning(str(last or "no endpoint"))

    def _handshake(self, app_id: str) -> None:
        self._t.send(encode(OP_HANDSHAKE, {"v": 1, "client_id": str(app_id)}))
        while True:
            op, body = self._read(REPLY_TIMEOUT_S)
            if op == OP_PING:
                self._t.send(encode(OP_PONG, body))
            elif op == OP_CLOSE:
                raise InvalidApplication(int(body.get("code", 4000) or 4000),
                                         str(body.get("message", "refused")))
            elif body.get("evt") == "READY":
                return
            elif body.get("evt") == "ERROR":
                data = body.get("data") or {}
                raise InvalidApplication(int(data.get("code", 4000) or 4000),
                                         str(data.get("message", "refused")))

    def _read(self, timeout: float) -> tuple[int, dict]:
        op, length = HEADER.unpack(self._t.recv(HEADER.size, timeout))
        if length > MAX_PAYLOAD:
            raise ConnectionLost("frame too big")
        raw = self._t.recv(length, timeout) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            body = {}
        return op, body if isinstance(body, dict) else {}

    def request(self, cmd: str, args: dict) -> dict:
        """send a command and wait for its reply. Refused if Discord
        answers with an error, ConnectionLost if it closes."""
        nonce = str(uuid.uuid4())
        try:
            self._t.send(encode(OP_FRAME, {"cmd": cmd, "args": args, "nonce": nonce}))
        except OSError as exc:
            raise ConnectionLost(str(exc)) from exc
        while True:
            try:
                op, body = self._read(REPLY_TIMEOUT_S)
            except TimeoutError as exc:
                raise ConnectionLost("no reply") from exc
            except OSError as exc:
                raise ConnectionLost(str(exc)) from exc
            if op == OP_PING:
                self._t.send(encode(OP_PONG, body))
            elif op == OP_CLOSE:
                raise ConnectionLost(f"closed by discord ({body.get('code')})")
            elif body.get("nonce") == nonce:
                if body.get("evt") == "ERROR":
                    data = body.get("data") or {}
                    raise Refused(int(data.get("code", 0) or 0), str(data.get("message", "")))
                return body

    def watch(self) -> None:
        """take in whatever Discord sent unasked (pings, a close); raises
        ConnectionLost when it's gone. Never waits."""
        try:
            while self._t.readable(0.0):
                op, body = self._read(REPLY_TIMEOUT_S)
                if op == OP_PING:
                    self._t.send(encode(OP_PONG, body))
                elif op == OP_CLOSE:
                    raise ConnectionLost("closed by discord")
        except (OSError, TimeoutError) as exc:
            raise ConnectionLost(str(exc)) from exc

    def close(self) -> None:
        self._t.close()


def activity_payload(**kw) -> dict:
    """the flat keywords the presence class works in as the nested
    ``activity`` object Discord takes. Unset keys are left out."""
    a: dict = {}
    for key in ("details", "state", "details_url", "state_url", "buttons",
                "status_display_type"):
        if kw.get(key) not in (None, "", []):
            a[key] = kw[key]
    a["type"] = kw.get("activity_type", ACTIVITY_LISTENING)
    stamps = {k: int(kw[k]) for k in ("start", "end") if kw.get(k)}
    if stamps:
        a["timestamps"] = stamps
    assets = {k: kw[k] for k in ("large_image", "large_text", "large_url",
                                 "small_image", "small_text") if kw.get(k)}
    if assets:
        a["assets"] = assets
    return a


# ---------------------------------------------------------------------------
# the client: a thread that keeps one connection up
# ---------------------------------------------------------------------------

class IpcClient:
    """Holds a connection to Discord on its own thread and sends the latest
    activity handed to :meth:`update` or :meth:`clear` (a newer one replaces
    one still waiting). Pacing is the caller's business.

    ``on_state(bool)`` runs on the worker thread when the connection comes
    up or goes away; ``on_fatal(text)`` once, when Discord refuses the
    application id (the client then stops trying). Neither may block.
    """

    def __init__(self, app_id: str, *, on_state: Callable[[bool], None] | None = None,
                 on_fatal: Callable[[str], None] | None = None,
                 paths: Callable[[], list[str]] | None = None,
                 retry_s: float = RETRY_S, watch_s: float = WATCH_S) -> None:
        self.app_id = app_id
        self._on_state = on_state or (lambda _on: None)
        self._on_fatal = on_fatal or (lambda _t: None)
        self._paths = paths or endpoint_paths
        self._retry_s, self._watch_s = retry_s, watch_s
        self._cv = threading.Condition()
        self._pending: tuple | None = None       # ("set", kwargs) | ("clear",)
        self._stop = False
        self._connected = False
        self._plain = False
        self._shown = False
        self._thread = threading.Thread(target=self._run, name="discord-ipc", daemon=True)

    # ---- the caller's side (any thread) ----

    def start(self) -> None:
        self._thread.start()

    @property
    def connected(self) -> bool:
        return self._connected

    def update(self, **kw) -> None:
        with self._cv:
            self._pending = ("set", kw)
            self._cv.notify()

    def clear(self) -> None:
        with self._cv:
            self._pending = ("clear",)
            self._cv.notify()

    def stop(self, wait: float = 1.5) -> None:
        """take what's on the profile off, close, and end the thread."""
        with self._cv:
            self._stop = True
            self._cv.notify()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(wait)

    # ---- the worker ----

    def _set_connected(self, on: bool) -> None:
        if on != self._connected:
            self._connected = on
            self._on_state(on)

    def _run(self) -> None:
        conn: Connection | None = None
        next_try = 0.0
        while True:
            with self._cv:
                if self._stop:
                    break
            if conn is None:
                now = time.monotonic()
                if now < next_try:
                    with self._cv:
                        if not self._stop:
                            self._cv.wait(min(next_try - now, 1.0))
                    continue
                try:
                    conn = Connection.open(self.app_id, self._paths())
                except DiscordNotRunning:
                    next_try = time.monotonic() + self._retry_s
                    continue
                except InvalidApplication as exc:
                    self._on_fatal(str(exc))
                    return
                except Exception:       # noqa: BLE001 - never take tide down
                    next_try = time.monotonic() + self._retry_s
                    continue
                self._shown = False
                with self._cv:
                    self._pending = None     # the caller re-sends once told we're up
                self._set_connected(True)
                continue
            with self._cv:
                if self._pending is None and not self._stop:
                    self._cv.wait(self._watch_s)
                job, self._pending = self._pending, None
                stopping = self._stop
            if stopping:
                break
            try:
                if job is None:
                    conn.watch()
                else:
                    self._send(conn, job)
            except ConnectionLost:
                conn.close()
                conn = None
                self._set_connected(False)
                next_try = time.monotonic() + 1.0   # Discord restarting: look soon
            except Refused:
                pass                    # a write Discord didn't like; the next one may do
            except Exception:           # noqa: BLE001
                conn.close()
                conn = None
                self._set_connected(False)
                next_try = time.monotonic() + self._retry_s
        if conn is not None:
            if self._shown:
                try:
                    conn.request("SET_ACTIVITY", {"pid": os.getpid(), "activity": None})
                except Exception:       # noqa: BLE001
                    pass
            conn.close()
        self._set_connected(False)

    def _send(self, conn: Connection, job: tuple) -> None:
        if job[0] == "clear":
            conn.request("SET_ACTIVITY", {"pid": os.getpid(), "activity": None})
            self._shown = False
            return
        kw = dict(job[1])
        if self._plain:
            for key in NEWER_FIELDS:
                kw.pop(key, None)
        try:
            conn.request("SET_ACTIVITY", {"pid": os.getpid(), "activity": activity_payload(**kw)})
        except Refused:
            if self._plain or not any(k in kw for k in NEWER_FIELDS):
                raise
            # an older Discord (or arRPC) refusing the newer fields mustn't
            # take the presence down: drop them for the rest of the run
            self._plain = True
            for key in NEWER_FIELDS:
                kw.pop(key, None)
            conn.request("SET_ACTIVITY", {"pid": os.getpid(), "activity": activity_payload(**kw)})
        self._shown = True
