"""Discord's IPC as tide speaks it (tide.discord_ipc), against a fake endpoint
(tests/discord_fake.py). Nothing here can reach a real Discord: the client is
always given the fake's path.

Run:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python3 -m pytest tests/test_discord_ipc.py -q
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))

from discord_fake import FakeDiscord  # noqa: E402

from tide import discord_ipc  # noqa: E402

APP = "1234567890123456789"


class Events:
    def __init__(self) -> None:
        self.states: list[bool] = []
        self.fatal: list[str] = []


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeDiscord()
        self.addCleanup(self.fake.close)
        self.ev = Events()
        self.clients: list[discord_ipc.IpcClient] = []
        self.addCleanup(self._stop_clients)

    def _stop_clients(self) -> None:
        for c in self.clients:
            c.stop(1.0)

    def client(self, app_id=APP, **kw) -> discord_ipc.IpcClient:
        kw.setdefault("retry_s", 0.05)
        kw.setdefault("watch_s", 0.05)
        c = discord_ipc.IpcClient(app_id, on_state=self.ev.states.append,
                                  on_fatal=self.ev.fatal.append,
                                  paths=self.fake.paths, **kw)
        self.clients.append(c)
        c.start()
        return c

    def until(self, pred, timeout=5.0) -> bool:
        return self.fake.wait(pred, timeout)


class HandshakeTests(_Case):
    def test_the_handshake_names_the_application(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        kind, body = self.fake.received[0]
        self.assertEqual(kind, "HANDSHAKE")
        self.assertEqual(body, {"v": 1, "client_id": APP})
        self.assertEqual(self.ev.states, [True])

    def test_a_refused_application_stops_for_good(self) -> None:
        self.fake.reject_ids.add(APP)
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: self.ev.fatal))
        self.assertIn("Invalid Client ID", self.ev.fatal[0])
        self.assertFalse(c.connected)
        c._thread.join(2.0)
        self.assertFalse(c._thread.is_alive())
        self.assertEqual(self.fake.kinds(), ["HANDSHAKE"], "no second try")

    def test_a_ping_is_answered(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        self.fake.ping()
        self.assertTrue(self.until(lambda: "PONG" in self.fake.kinds()))


class ActivityTests(_Case):
    def test_an_update_is_a_set_activity(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        c.update(activity_type=discord_ipc.ACTIVITY_LISTENING, details="Let Down",
                 state="Radiohead · OK Computer", start=1_700_000_000, end=1_700_000_300,
                 large_image="https://example.com/c.jpg", large_text="YouTube Music",
                 small_text="tide", status_display_type=discord_ipc.STATUS_DETAILS,
                 buttons=[{"label": "listen on YouTube Music", "url": "https://music.youtube.com/x"}])
        self.assertTrue(self.until(lambda: self.fake.activities()))
        act = self.fake.activities()[-1]
        self.assertEqual(act["type"], 2)
        self.assertEqual(act["details"], "Let Down")
        self.assertEqual(act["state"], "Radiohead · OK Computer")
        self.assertEqual(act["timestamps"], {"start": 1_700_000_000, "end": 1_700_000_300})
        self.assertEqual(act["assets"]["large_image"], "https://example.com/c.jpg")
        self.assertEqual(act["status_display_type"], 2)
        self.assertEqual(act["buttons"][0]["url"], "https://music.youtube.com/x")
        body = [p for k, p in self.fake.received if k == "SET_ACTIVITY"][-1]
        self.assertEqual(body["args"]["pid"], os.getpid())
        self.assertTrue(body["nonce"])

    def test_clear_sends_an_empty_activity(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        c.update(details="x", state="y")
        self.assertTrue(self.until(lambda: len(self.fake.activities()) == 1))
        c.clear()
        self.assertTrue(self.until(lambda: len(self.fake.activities()) == 2))
        self.assertIsNone(self.fake.activities()[-1])

    def test_quitting_takes_the_profile_line_off(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        c.update(details="x", state="y")
        self.assertTrue(self.until(lambda: len(self.fake.activities()) == 1))
        c.stop()
        self.assertIsNone(self.fake.activities()[-1])
        self.assertEqual(self.ev.states[-1], False)

    def test_quitting_with_nothing_shown_sends_nothing(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        c.stop()
        self.assertEqual(self.fake.activities(), [])

    def test_a_client_refusing_newer_fields_still_gets_presence(self) -> None:
        self.fake.refuse_newer = True
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        c.update(details="x", state="y", buttons=[{"label": "l", "url": "https://a.b/c"}],
                 details_url="https://a.b/c", status_display_type=2)
        self.assertTrue(self.until(lambda: len(self.fake.activities()) == 2))
        plain = self.fake.activities()[-1]
        for key in ("buttons", "details_url", "status_display_type"):
            self.assertNotIn(key, plain)
        self.assertEqual(plain["details"], "x")
        # and it stays plain for the run, without asking again
        c.update(details="z", state="y", buttons=[{"label": "l", "url": "https://a.b/c"}])
        self.assertTrue(self.until(lambda: len(self.fake.activities()) == 3))
        self.assertNotIn("buttons", self.fake.activities()[-1])


class ReconnectTests(_Case):
    def test_no_discord_means_no_noise(self) -> None:
        # nothing listening: no states, no errors, the thread just waits
        c = self.client()
        self.fake.wait(lambda: False, 0.4)
        self.assertEqual(self.ev.states, [])
        self.assertEqual(self.ev.fatal, [])
        self.assertFalse(c.connected)
        c.update(details="x")           # harmless
        c.clear()

    def test_discord_starting_later_is_found(self) -> None:
        c = self.client()
        self.fake.wait(lambda: False, 0.2)
        self.fake.start()
        self.assertTrue(self.until(lambda: c.connected))
        self.assertEqual(self.ev.states, [True])

    def test_discord_restarting_is_followed(self) -> None:
        self.fake.start()
        c = self.client()
        self.assertTrue(self.until(lambda: c.connected))
        self.fake.drop()
        self.assertTrue(self.until(lambda: self.ev.states == [True, False]))
        self.fake.start()
        self.assertTrue(self.until(lambda: self.ev.states == [True, False, True]))
        # and writes work on the new connection
        c.update(details="again", state="y")
        self.assertTrue(self.until(lambda: any(a and a["details"] == "again"
                                               for a in self.fake.activities())))
        self.assertEqual(self.fake.kinds().count("HANDSHAKE"), 2)


class PathTests(unittest.TestCase):
    def test_windows_uses_the_named_pipes(self) -> None:
        paths = discord_ipc.endpoint_paths("win32", {})
        self.assertEqual(len(paths), 10)
        self.assertEqual(paths[0], "\\\\.\\pipe\\discord-ipc-0")
        self.assertEqual(paths[9], "\\\\.\\pipe\\discord-ipc-9")

    def test_windows_ignores_the_unix_environment(self) -> None:
        paths = discord_ipc.endpoint_paths("win32", {"XDG_RUNTIME_DIR": "/run/user/1000"})
        self.assertTrue(all(p.startswith("\\\\.\\pipe\\") for p in paths))

    def test_a_pipe_path_gets_the_pipe_transport(self) -> None:
        made = []

        class P:
            def __init__(self, path, timeout): made.append(("pipe", path))

        class S:
            def __init__(self, path, timeout): made.append(("sock", path))

        real = discord_ipc._Pipe, discord_ipc._Socket
        discord_ipc._Pipe, discord_ipc._Socket = P, S
        try:
            discord_ipc._open_transport("\\\\.\\pipe\\discord-ipc-3", 1.0)
            discord_ipc._open_transport("/run/user/1000/discord-ipc-3", 1.0)
        finally:
            discord_ipc._Pipe, discord_ipc._Socket = real
        self.assertEqual(made, [("pipe", "\\\\.\\pipe\\discord-ipc-3"),
                                ("sock", "/run/user/1000/discord-ipc-3")])

    def test_linux_looks_in_the_runtime_dir_and_the_sandboxed_ones(self) -> None:
        paths = discord_ipc.endpoint_paths("linux", {"XDG_RUNTIME_DIR": "/run/user/1000"})
        self.assertEqual(paths[0], "/run/user/1000/discord-ipc-0")
        self.assertIn("/run/user/1000/app/com.discordapp.Discord/discord-ipc-0", paths)
        self.assertIn("/run/user/1000/snap.discord/discord-ipc-0", paths)
        self.assertIn("/tmp/discord-ipc-0", paths)
        # endpoint 0 everywhere before endpoint 1
        first_one = paths.index("/run/user/1000/discord-ipc-1")
        self.assertTrue(all(p.endswith("-0") for p in paths[:first_one]))

    def test_macos_uses_tmpdir_not_the_flatpak_dirs(self) -> None:
        paths = discord_ipc.endpoint_paths("darwin", {"TMPDIR": "/var/folders/ab/T/"})
        self.assertEqual(paths[0], "/var/folders/ab/T/discord-ipc-0")
        self.assertFalse(any("flatpak" in p or "com.discordapp" in p or "snap." in p for p in paths))

    def test_no_duplicates(self) -> None:
        paths = discord_ipc.endpoint_paths("linux", {"XDG_RUNTIME_DIR": "/tmp", "TMPDIR": "/tmp/"})
        self.assertEqual(len(paths), len(set(paths)))

    def test_frames_are_length_prefixed_little_endian(self) -> None:
        raw = discord_ipc.encode(1, {"a": 1})
        self.assertEqual(raw[:8], bytes([1, 0, 0, 0, 7, 0, 0, 0]))
        self.assertEqual(raw[8:], b'{"a":1}')


if __name__ == "__main__":
    unittest.main()
