"""A stand-in for a Discord client's IPC endpoint, for tests.

Listens on a unix socket named ``discord-ipc-0`` inside a temp directory and
speaks enough of the protocol for tide: the handshake (READY, or a CLOSE for
ids in ``reject_ids``), SET_ACTIVITY with a reply, PING. Everything it
receives is kept in ``received`` as (kind, payload). Tests point tide at it
with ``paths()``, so nothing here (or in the tests that use it) can reach a
real Discord.
"""
import json
import os
import shutil
import socket
import struct
import tempfile
import threading
import time

HEADER = struct.Struct("<II")
NEWER = ("status_display_type", "details_url", "state_url", "large_url", "buttons")


def _newer_in(activity: dict) -> bool:
    if any(k in activity for k in ("status_display_type", "details_url", "state_url", "buttons")):
        return True
    return "large_url" in (activity.get("assets") or {})


class FakeDiscord:
    def __init__(self, reject_ids=(), refuse_newer=False) -> None:
        self.dir = tempfile.mkdtemp(prefix="fake-discord-")
        self.path = os.path.join(self.dir, "discord-ipc-0")
        self.reject_ids = set(reject_ids)
        self.refuse_newer = refuse_newer
        self.received: list[tuple[str, dict]] = []
        self._lock = threading.Lock()
        self._clients: list[socket.socket] = []
        self._server: socket.socket | None = None
        self._running = False

    # ---- lifecycle ----

    def start(self) -> "FakeDiscord":
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(self.path)
        s.listen(4)
        s.settimeout(0.1)
        self._server = s
        self._running = True
        threading.Thread(target=self._accept, daemon=True).start()
        return self

    def drop(self) -> None:
        """Discord quits: the socket file goes and every client is cut."""
        self._running = False
        if self._server is not None:
            self._server.close()
            self._server = None
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        with self._lock:
            clients, self._clients = self._clients, []
        for c in clients:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            c.close()

    def close(self) -> None:
        self.drop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def paths(self) -> list[str]:
        return [self.path]

    # ---- what it saw ----

    def kinds(self) -> list[str]:
        with self._lock:
            return [k for k, _p in self.received]

    def activities(self) -> list:
        """each SET_ACTIVITY's activity (None for a clear), in order"""
        with self._lock:
            return [p["args"]["activity"] for k, p in self.received if k == "SET_ACTIVITY"]

    def wait(self, pred, timeout: float = 5.0, pump=None) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pump is not None:
                pump()
            if pred():
                return True
            time.sleep(0.01)
        return bool(pred())

    def ping(self) -> None:
        with self._lock:
            clients = list(self._clients)
        for c in clients:
            data = json.dumps({"hello": 1}).encode()
            c.sendall(HEADER.pack(3, len(data)) + data)

    # ---- the server ----

    def _accept(self) -> None:
        while self._running and self._server is not None:
            try:
                c, _ = self._server.accept()
            except (socket.timeout, OSError):
                continue
            with self._lock:
                self._clients.append(c)
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _send(self, c: socket.socket, op: int, body: dict) -> None:
        data = json.dumps(body).encode()
        c.sendall(HEADER.pack(op, len(data)) + data)

    def _read(self, c: socket.socket):
        head = b""
        while len(head) < 8:
            chunk = c.recv(8 - len(head))
            if not chunk:
                return None
            head += chunk
        op, n = HEADER.unpack(head)
        raw = b""
        while len(raw) < n:
            chunk = c.recv(n - len(raw))
            if not chunk:
                return None
            raw += chunk
        return op, json.loads(raw.decode())

    def _serve(self, c: socket.socket) -> None:
        try:
            while True:
                got = self._read(c)
                if got is None:
                    return
                op, body = got
                if op == 0:
                    with self._lock:
                        self.received.append(("HANDSHAKE", body))
                    if body.get("client_id") in self.reject_ids:
                        self._send(c, 2, {"code": 4000, "message": "Invalid Client ID"})
                        c.close()
                        return
                    self._send(c, 1, {"cmd": "DISPATCH", "evt": "READY",
                                      "data": {"v": 1}})
                elif op == 1:
                    cmd = body.get("cmd", "")
                    with self._lock:
                        self.received.append((cmd, body))
                    act = (body.get("args") or {}).get("activity")
                    if self.refuse_newer and isinstance(act, dict) and _newer_in(act):
                        self._send(c, 1, {"cmd": cmd, "evt": "ERROR", "nonce": body["nonce"],
                                          "data": {"code": 4000, "message": "invalid payload"}})
                    else:
                        self._send(c, 1, {"cmd": cmd, "evt": None, "nonce": body["nonce"],
                                          "data": act})
                elif op == 4:
                    with self._lock:
                        self.received.append(("PONG", body))
        except OSError:
            return
