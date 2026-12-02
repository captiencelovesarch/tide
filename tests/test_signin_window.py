"""The sign-in window (tide.signin_window): the parts that run without a
webview. The window itself is pywebview on WebView2 and only runs on
Windows; here the child process is a fake that writes the result file."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from http.cookies import SimpleCookie
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tide import signin_window as sw


def _cookie(name: str, value: str, domain: str, expires: str = "") -> SimpleCookie:
    c = SimpleCookie()
    c[name] = value
    c[name]["domain"] = domain
    c[name]["expires"] = expires
    return c


SIGNED_IN = [
    {"name": "__Secure-3PAPISID", "value": "papi", "domain": ".youtube.com", "expires": 2_000_000_000},
    {"name": "SAPISID", "value": "sapi", "domain": ".youtube.com", "expires": 2_000_000_100},
    {"name": "SID", "value": "sid", "domain": ".youtube.com", "expires": None},
    {"name": "NID", "value": "google-only", "domain": ".google.com", "expires": None},
]


class UnbindTest(unittest.TestCase):
    def test_features_join_the_existing_switch(self) -> None:
        got = sw.unbind_args("--disable-features=ElasticOverscroll --allow-file-access-from-files")
        self.assertEqual(got, "--disable-features=ElasticOverscroll,DeviceBoundSessions,"
                              "EnableBoundSessionCredentials --allow-file-access-from-files")
        self.assertEqual(got.count("--disable-features"), 1)

    def test_no_switch_yet_and_twice_is_once(self) -> None:
        once = sw.unbind_args("")
        self.assertEqual(once, "--disable-features=DeviceBoundSessions,EnableBoundSessionCredentials")
        self.assertEqual(sw.unbind_args(once), once)
        self.assertEqual(sw.unbind_args(None), once)

    def test_pywebviews_wrapper_gets_the_arguments_before_the_browser_starts(self) -> None:
        # the shape of pywebview 6.2.1's EdgeChrome.__init__: properties
        # built and assigned, handed to the control, more attributes set,
        # the browser started last
        seen = {}

        class Control:
            CreationProperties = None

            def EnsureCoreWebView2Async(self, _env) -> None:
                seen["args"] = self.CreationProperties.AdditionalBrowserArguments

        class EdgeChrome:
            def __init__(self, form) -> None:
                self.pywebview_window = object()
                self.webview = Control()
                props = SimpleNamespace(UserDataFolder="x", AdditionalBrowserArguments="")
                self.user_data_folder = props.UserDataFolder
                props.AdditionalBrowserArguments = "--disable-features=ElasticOverscroll"
                props.AdditionalBrowserArguments += " --allow-file-access-from-files"
                self.webview.CreationProperties = props
                self.form = form
                self.url = None
                self.webview.EnsureCoreWebView2Async(None)

        sw._unbind_webview2(SimpleNamespace(EdgeChrome=EdgeChrome))
        chrome = EdgeChrome(form=object())
        self.assertIn("ElasticOverscroll,DeviceBoundSessions,EnableBoundSessionCredentials",
                      seen["args"])
        self.assertIn("--allow-file-access-from-files", seen["args"])
        chrome.url = "https://music.youtube.com/"       # later attributes still work
        self.assertEqual(chrome.url, "https://music.youtube.com/")


class CookieRowsTest(unittest.TestCase):
    def test_webview2_and_session_expiries(self) -> None:
        rows = sw.plain_cookies([
            _cookie("SAPISID", "abc", ".youtube.com", "Tue, 01 Dec 2037 10:00:00 GMT"),
            _cookie("YSC", "s", ".youtube.com", "Mon, 01 Jan 0001 00:00:00 GMT"),
            _cookie("PREF", "p", "music.youtube.com"),
            "not a cookie",
        ])
        self.assertEqual([r["name"] for r in rows], ["SAPISID", "YSC", "PREF"])
        self.assertEqual(rows[0]["value"], "abc")
        self.assertEqual(rows[0]["domain"], ".youtube.com")
        self.assertAlmostEqual(rows[0]["expires"], 2143274400.0)
        self.assertIsNone(rows[1]["expires"])      # year 1 is WebView2's "session"
        self.assertIsNone(rows[2]["expires"])
        json.dumps(rows)                           # what the child writes

    def test_mac_dates(self) -> None:
        date = SimpleNamespace(timeIntervalSince1970=lambda: 1900000000.0)
        self.assertEqual(sw._expiry(date), 1900000000.0)
        self.assertIsNone(sw._expiry(None))
        self.assertIsNone(sw._expiry("whenever"))


class _FakeChild:
    """Stands in for the child process: writes a result (or not) and exits."""

    def __init__(self, payload, *, hang: bool = False) -> None:
        self.payload, self.hang = payload, hang
        self.commands: list[list[str]] = []
        self.terminated = False

    def __call__(self, cmd, **_kw):
        self.commands.append(cmd)
        directory = Path(cmd[-1])
        (directory / sw.PROFILE_NAME).mkdir(parents=True, exist_ok=True)
        (directory / sw.PROFILE_NAME / "Cookies").write_text("the webview's own copy")
        if self.payload is not None:
            (directory / sw.RESULT_NAME).write_text(json.dumps(self.payload))
        return self

    def poll(self):
        return None if self.hang and not self.terminated else 0

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout=None) -> int:
        return 0

    def kill(self) -> None:
        self.terminated = True


class ParentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from tide import config
        p = mock.patch.object(config, "DATA_DIR", Path(self.tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.dir = Path(self.tmp.name) / "signin-window"

    def test_signed_in_session_is_owned_and_nothing_is_left_behind(self) -> None:
        child = _FakeChild({"ok": True, "cookies": SIGNED_IN, "user_agent": "Edg/131", "bound": False})
        result = sw.sign_in(popen=child)
        self.assertTrue(result.looks_signed_in)
        self.assertTrue(result.owned)
        self.assertEqual(result.user_agent, "Edg/131")
        # only what a browser would send music.youtube.com
        self.assertEqual(result.cookies, {"__Secure-3PAPISID": "papi", "SAPISID": "sapi", "SID": "sid"})
        self.assertEqual(result.expires_at, 2_000_000_000)
        self.assertEqual(child.commands[0][-2:], [sw.FLAG, str(self.dir)])
        self.assertFalse(self.dir.exists())        # cookies file and profile both gone

    def test_closed_window(self) -> None:
        with self.assertRaisesRegex(sw.SignInError, "closed before you signed in"):
            sw.sign_in(popen=_FakeChild(None))
        self.assertFalse(self.dir.exists())

    def test_signed_out_cookies_are_not_a_session(self) -> None:
        payload = {"ok": True, "cookies": SIGNED_IN[:1], "user_agent": None}
        with self.assertRaises(sw.SignInError):
            sw.sign_in(popen=_FakeChild(payload))

    def test_missing_webview2_says_what_to_do(self) -> None:
        with self.assertRaisesRegex(sw.SignInError, "webview2"):
            sw.sign_in(popen=_FakeChild({"ok": False, "error": "webview2"}))
        with self.assertRaisesRegex(sw.SignInError, "couldn't open"):
            sw.sign_in(popen=_FakeChild({"ok": False, "error": "failed", "detail": "boom"}))

    def test_cancel_closes_the_window(self) -> None:
        child = _FakeChild(None, hang=True)
        with self.assertRaisesRegex(sw.SignInError, "stopped waiting"):
            sw.sign_in(should_stop=lambda: True, popen=child)
        self.assertTrue(child.terminated)
        self.assertFalse(self.dir.exists())

    def test_the_old_edge_profile_is_cleared(self) -> None:
        old = Path(self.tmp.name) / "signin-browser" / "Default"
        old.mkdir(parents=True)
        (old / "Cookies").write_text("a session nothing uses")
        sw.sign_in(popen=_FakeChild({"ok": True, "cookies": SIGNED_IN}))
        self.assertFalse(old.parent.exists())

    def test_command_and_availability(self) -> None:
        self.assertEqual(sw.command(Path("d")), [sys.executable, "-m", "tide", sw.FLAG, "d"])
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(sw.command(Path("d")), [sys.executable, sw.FLAG, "d"])
        # the linux bundles: the system's python runs the copy in signin/
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(sys, "_MEIPASS", "/opt/tide/_internal", create=True), \
                mock.patch.object(sw, "_system_python", return_value="/usr/bin/python3"):
            self.assertEqual(sw.command(Path("d")),
                             ["/usr/bin/python3", "/opt/tide/_internal/signin/signin_window.py", "d"])
            env = sw._system_env()
            self.assertEqual(env["PYTHONPATH"], "/opt/tide/_internal/signin")
            self.assertNotIn("/opt/tide/_internal", env.get("LD_LIBRARY_PATH", ""))
        # linux: pywebview alone isn't enough, WebKitGTK has to be there
        spec = mock.patch.object(sw.importlib.util, "find_spec", return_value=object())
        with mock.patch.object(sys, "platform", "linux"), spec:
            with mock.patch.object(sw, "_has_webkitgtk", return_value=False):
                self.assertFalse(sw.available())
            with mock.patch.object(sw, "_has_webkitgtk", return_value=True):
                self.assertTrue(sw.available())
        with mock.patch.object(sys, "platform", "win32"), spec:
            self.assertTrue(sw.available())
        with mock.patch.object(sw.importlib.util, "find_spec", return_value=None):
            self.assertFalse(sw.available())

    def test_linux_always_asks_for_webkitgtk(self) -> None:
        # on KDE pywebview picks QtWebEngine by itself, and Google refuses it
        started = {}
        window = mock.MagicMock()
        fake = SimpleNamespace(create_window=lambda *a, **k: window,
                               start=lambda **kw: started.update(kw))
        with mock.patch.dict(sys.modules, {"webview": fake}), \
                mock.patch.object(sys, "platform", "linux"), \
                tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(sw._run_window(Path(tmp)), sw.EXIT_CLOSED)
        self.assertEqual(started, {"gui": "gtk", "private_mode": True})


class ChildTest(unittest.TestCase):
    def test_a_crash_is_written_down_for_the_parent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(sw, "_run_window", side_effect=RuntimeError("no display")), \
                mock.patch("traceback.print_exc"):
            self.assertEqual(sw.child_main(tmp), sw.EXIT_FAILED)
            data = json.loads((Path(tmp) / sw.RESULT_NAME).read_text())
        self.assertEqual((data["ok"], data["error"]), (False, "failed"))

    def test_entry_point_hands_over_before_the_app_loads(self) -> None:
        import tide.__main__ as entry
        with mock.patch.object(sys, "argv", ["tide", "--signin", "some-dir"]), \
                mock.patch.object(sw, "child_main", return_value=7) as child:
            self.assertEqual(entry.main(), 7)
        child.assert_called_once_with("some-dir")


if __name__ == "__main__":
    unittest.main()
