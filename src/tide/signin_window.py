"""The sign-in window: Google's own sign-in page in the system's webview
(WebView2 on Windows, WKWebView on a Mac, WebKitGTK on Linux), opened by
tide. The same way in on every system.

Why a webview: on Windows the browsers' cookie files are locked and
encrypted so only the browser can read them, and Google refuses to sign
anyone in to an embedded Chromium (QtWebEngine). It does sign in to the
system webview. The session that comes out of it is one only tide holds
(the webview's profile is deleted afterwards, or never touches the disk),
so the session keeper may rotate it (``owned``), and it lasts.

Two halves, in two processes:

* the child, ``tide --signin <dir>`` (:func:`child_main`): pywebview and
  nothing of Qt, because two GUI toolkits can't share a process. It opens
  the window, waits for YouTube Music to load signed in, writes the
  cookies to ``<dir>/session.json`` and exits. A file, not stdout: the
  frozen Windows exe is windowed and has no stdout.
* the parent (:func:`sign_in`): starts the child, waits, reads the file,
  deletes the directory. Blocking; the wizard calls it off the GUI thread.

Device binding: a Chromium that offers device-bound sessions gets a
Google session tied to a key only that browser holds
(``__Secure-1PSIDRTS``, renewed every few minutes), and a copy of its
cookies stops working within hours. WebView2 is such a Chromium, so the
child switches the two features off before the browser starts
(:func:`unbind_args`). pywebview sets WebView2's browser arguments itself
and offers no setting for them, hence :func:`_unbind_webview2`.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

FLAG = "--signin"
START_URL = ("https://accounts.google.com/ServiceLogin?service=youtube"
             "&continue=https%3A%2F%2Fmusic.youtube.com%2F")
HOME_URL = "https://music.youtube.com/"
# landing on HOME_URL signed out loads the page too; only a signed-in
# session has this one
SESSION_COOKIE = "__Secure-3PAPISID"
BOUND_COOKIE = "__Secure-1PSIDRTS"
UNBOUND_FEATURES = ("DeviceBoundSessions", "EnableBoundSessionCredentials")
RESULT_NAME = "session.json"
PROFILE_NAME = "profile"
WINDOW_TITLE = "tide — sign in"
# What the window shows for a moment before Google's page. It is also
# where the user agent is read: Google's and YouTube's pages refuse
# scripts from outside (trusted types), so it can't be asked there.
FIRST_PAGE = ("<!doctype html><html><body style=\"margin:0;height:100vh;display:grid;"
              "place-items:center;font:15px system-ui,sans-serif;color:#555;background:#fff\">"
              "opening google's sign-in page…</body></html>")
WINDOW_SIZE = (480, 720)
# WKWebView's own user agent has no "Version/… Safari/…", and YouTube
# Music answers it with "your browser isn't supported".
SAFARI_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/26.0 Safari/605.1.15")
WAIT_S = 900.0
# Set in the child's environment by a build's self test: the window opens,
# its first page loads and runs a script, and the child writes what it saw
# and closes without going to Google.
PROBE_ENV = "TIDE_SIGNIN_PROBE"
EXIT_OK, EXIT_CLOSED, EXIT_FAILED = 0, 2, 3


class SignInError(RuntimeError):
    """The sign-in didn't happen; the message is fit to show the user."""


def available() -> bool:
    """Whether this install can open the sign-in window: pywebview, and
    on Linux WebKitGTK with its Python bindings too. Without them the
    wizard offers the browser import alone."""
    if _bundled_linux():
        # pywebview isn't in the app: it is in signin/, for the system's python
        return (_signin_dir() / "webview").is_dir() and _has_webkitgtk()
    try:
        if importlib.util.find_spec("webview") is None:
            return False
    except (ImportError, ValueError):
        return False
    if sys.platform in ("win32", "darwin"):
        return True
    return _has_webkitgtk()


def _has_webkitgtk() -> bool:
    """Whether GTK's WebKit is installed (asks the typelib registry; GTK
    itself isn't loaded, which matters inside the Qt app)."""
    if _bundled_linux():
        return _system_python() is not None
    try:
        import gi
        return bool(gi.Repository.get_default().enumerate_versions("WebKit2"))
    except Exception:
        return False


# ---------- the linux bundles ----------
#
# The AppImage, .deb, .rpm and tarball carry their own python, Qt and
# libmpv, but not WebKitGTK: it is too big and too tied to the system to
# carry along. So there the sign-in window runs on the system's own python
# with the system's GTK and WebKit, the way it does in the Arch package.
# The bundle brings pywebview (plain python) and this file in signin/.

_SYSTEM_PYTHON: list = []      # [path or None] once looked for
_SYSTEM_PROBE: list[str] = []  # why each system python couldn't, for the self test


def _portable() -> bool:
    from . import updates
    return updates.portable()


def _bundled_linux() -> bool:
    return bool(getattr(sys, "frozen", False)) and sys.platform.startswith("linux")


def _signin_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "signin"


def _system_env() -> dict:
    """The environment for a system program: without what the bundle set
    up for its own libraries, which the system's python must not load."""
    env = dict(os.environ)
    for name in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
        orig = env.pop(name + "_ORIG", None)
        if orig:
            env[name] = orig
        else:
            env.pop(name, None)
    for name in ("PYTHONHOME", "PYTHONPATH", "PYTHONNOUSERSITE", "QT_PLUGIN_PATH",
                 "GIO_MODULE_DIR", "GI_TYPELIB_PATH", "GDK_PIXBUF_MODULE_FILE",
                 "GTK_PATH", "SSL_CERT_FILE"):
        env.pop(name, None)
    bundle = str(Path(getattr(sys, "_MEIPASS", "/nonexistent")))
    env["PATH"] = os.pathsep.join(
        d for d in env.get("PATH", "").split(os.pathsep) if d and not d.startswith(bundle))
    env["PYTHONPATH"] = str(_signin_dir())
    return env


def _system_python() -> str | None:
    """The system's python, when it can run the sign-in window (GTK and
    WebKitGTK with their python bindings). Looked for once."""
    if _SYSTEM_PYTHON:
        return _SYSTEM_PYTHON[0]
    found = None
    env = _system_env()
    probe = ("import gi\n"
             "gi.require_version('Gtk', '3.0')\n"
             "try:\n gi.require_version('WebKit2', '4.1')\n"
             "except ValueError:\n gi.require_version('WebKit2', '4.0')\n")
    for name in ("/usr/bin/python3", "/usr/local/bin/python3", "python3"):
        path = shutil.which(name, path=env.get("PATH")) if not os.path.isabs(name) else name
        if not path or not os.path.exists(path):
            continue
        try:
            done = subprocess.run([path, "-c", probe], env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode == 0:
            found = path
            break
        _SYSTEM_PROBE.append(f"{path}: {done.stderr.decode('utf-8', 'replace').strip()[-300:]}")
    _SYSTEM_PYTHON.append(found)
    return found


# ---------- device binding ----------

def unbind_args(args: str) -> str:
    """``args`` (a browser command line) with the device-bound session
    features added to its ``--disable-features`` list. One switch, not a
    second one: Chromium only reads the last ``--disable-features``."""
    parts = (args or "").split()
    for i, part in enumerate(parts):
        if part.startswith("--disable-features="):
            have = [f for f in part.split("=", 1)[1].split(",") if f]
            have += [f for f in UNBOUND_FEATURES if f not in have]
            parts[i] = "--disable-features=" + ",".join(have)
            break
    else:
        parts.append("--disable-features=" + ",".join(UNBOUND_FEATURES))
    return " ".join(parts)


def _unbind_webview2(module) -> None:
    """Make pywebview's WebView2 wrapper (``module`` is
    webview.platforms.edgechromium) start the browser with device-bound
    sessions off.

    Its ``EdgeChrome.__init__`` builds the creation properties, assigns
    ``AdditionalBrowserArguments`` a fixed string, hands them to the
    control, sets a few more attributes on itself and only then starts
    the browser. So: after any attribute it sets on itself, look at the
    control's creation properties and fix the arguments if they're there.
    The first chance comes right after the properties are handed over,
    well before the browser starts."""
    cls = module.EdgeChrome

    def set_attribute(self, name, value) -> None:
        object.__setattr__(self, name, value)
        if name == "webview" or self.__dict__.get("_tide_unbound"):
            return
        try:
            props = self.__dict__["webview"].CreationProperties
            if props is None:
                return
            props.AdditionalBrowserArguments = unbind_args(props.AdditionalBrowserArguments)
            object.__setattr__(self, "_tide_unbound", True)
        except Exception:
            pass

    cls.__setattr__ = set_attribute


# ---------- the child ----------

def _log(msg: str) -> None:
    print(f"[signin] {msg}", file=sys.stderr, flush=True)


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun",
           "jul", "aug", "sep", "oct", "nov", "dec")
_HTTP_DATE = re.compile(r"(\d{1,2})[ -]([A-Za-z]{3})[ -](\d{4}) (\d{2}):(\d{2}):(\d{2})")


def _expiry(value) -> float | None:
    """A cookie's expiry as unix time. WebView2 gives an RFC 1123 string
    (year 1 for a session cookie), WKWebView an NSDate or None."""
    if value is None or value == "":
        return None
    since = getattr(value, "timeIntervalSince1970", None)
    try:
        if callable(since):
            stamp = float(since())
        elif isinstance(value, (int, float)):
            stamp = float(value)
        else:
            # by hand: email.utils reads the year "0001" as 2001, and
            # strptime's month names follow the system's language
            m = _HTTP_DATE.search(str(value))
            if not m or m.group(2).lower() not in _MONTHS:
                return None
            from calendar import timegm
            stamp = float(timegm((int(m.group(3)), _MONTHS.index(m.group(2).lower()) + 1,
                                  int(m.group(1)), int(m.group(4)), int(m.group(5)),
                                  int(m.group(6)), 0, 0, 0)))
    except (TypeError, ValueError, OverflowError, OSError):
        return None
    # anything before 2001 is a session cookie's placeholder, not a date
    return stamp if stamp > 1e9 else None


def plain_cookies(jar) -> list[dict]:
    """pywebview's cookies (a list of http.cookies.SimpleCookie, one name
    each) as plain rows: name, value, domain, expires."""
    rows: list[dict] = []
    for cookie in jar or []:
        try:
            items = list(cookie.items())
        except AttributeError:
            continue
        for name, morsel in items:
            rows.append({
                "name": str(name),
                "value": str(morsel.value),
                "domain": str(morsel["domain"] or ""),
                "expires": _expiry(morsel["expires"]),
            })
    return rows


def _write_result(directory: Path, payload: dict) -> None:
    """Write the result where the parent looks, whole or not at all."""
    target = directory / RESULT_NAME
    fd, tmp = tempfile.mkstemp(dir=str(directory), prefix=".session-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def child_main(directory: str) -> int:
    """Entry point of ``tide --signin <dir>``."""
    work = Path(directory)
    try:
        work.mkdir(parents=True, exist_ok=True)
        return _run_window(work)
    except Exception as exc:  # noqa: BLE001 - the parent shows what went wrong
        import traceback
        traceback.print_exc()
        try:
            _write_result(work, {"ok": False, "error": "failed", "detail": repr(exc)})
        except OSError:
            pass
        return EXIT_FAILED


def _run_window(work: Path) -> int:
    import webview

    windows = sys.platform == "win32"
    if windows:
        # belt and braces: WebView2 also reads this, next to what
        # _unbind_webview2 puts in the creation properties
        os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = unbind_args(
            os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", ""))
        from webview.platforms import winforms
        if not winforms.is_chromium:
            # no WebView2 runtime: pywebview would fall back to Internet
            # Explorer's engine, which Google won't sign in to
            _write_result(work, {"ok": False, "error": "webview2"})
            return EXIT_FAILED
        from webview.platforms import edgechromium
        _unbind_webview2(edgechromium)

    state = {"done": False, "started": False, "agent": None}
    lock = threading.Lock()
    window = webview.create_window(WINDOW_TITLE, html=FIRST_PAGE,
                                   width=WINDOW_SIZE[0], height=WINDOW_SIZE[1])

    def on_loaded() -> None:
        # runs on pywebview's own thread, once per finished page load
        with lock:
            if state["done"]:
                return
            if not state["started"]:
                # the first page is ours: ask the user agent, then go
                state["started"] = True
                try:
                    agent = window.evaluate_js("navigator.userAgent")
                    state["agent"] = agent if isinstance(agent, str) and agent else None
                except Exception:
                    pass
                if os.environ.get(PROBE_ENV) != "1":
                    window.load_url(START_URL)
                    return
                # a build's self test: the window opened and ran a script
                _write_result(work, {"ok": False, "error": "probe",
                                     "user_agent": state["agent"]})
            else:
                url = window.get_current_url() or ""
                if not url.startswith(HOME_URL):
                    return
                cookies = plain_cookies(window.get_cookies())
                names = {c["name"] for c in cookies}
                if SESSION_COOKIE not in names:
                    return
                bound = BOUND_COOKIE in names
                _log(f"signed in: {len(cookies)} cookies, device-bound: {bound}")
                _write_result(work, {
                    "ok": True,
                    "cookies": cookies,
                    "user_agent": state["agent"],
                    "bound": bound,
                })
            state["done"] = True
        window.destroy()

    window.events.loaded += on_loaded
    if windows:
        # a profile of its own, in the directory the parent deletes
        webview.start(private_mode=False, storage_path=str(work / PROFILE_NAME))
    elif sys.platform == "darwin":
        # WKWebView: a data store in memory only, gone when this exits
        webview.start(private_mode=True, user_agent=SAFARI_UA)
    else:
        # WebKitGTK, in memory only. Said out loud: on KDE pywebview
        # would pick QtWebEngine, which Google won't sign anyone in to.
        _webkitgtk_env()
        webview.start(gui="gtk", private_mode=True)
    return EXIT_OK if state["done"] else EXIT_CLOSED


def _webkitgtk_env() -> None:
    """WebKitGTK's dmabuf renderer draws a blank window on NVIDIA's
    driver. Switch it off there unless the user has set it themselves."""
    name = "WEBKIT_DISABLE_DMABUF_RENDERER"
    if name not in os.environ and os.path.exists("/proc/driver/nvidia/version"):
        os.environ[name] = "1"


# ---------- the parent ----------

def command(directory: Path) -> list[str]:
    """The command that runs the child: this exe when frozen, else this
    python on the tide package."""
    if _bundled_linux():
        return [_system_python() or "python3", str(_signin_dir() / "signin_window.py"),
                str(directory)]
    if getattr(sys, "frozen", False):
        return [sys.executable, FLAG, str(directory)]
    return [sys.executable, "-m", "tide", FLAG, str(directory)]


def _remove(path: Path, patience_s: float = 10.0) -> bool:
    """Delete the child's directory. The webview's processes can hold
    their files for a moment after the window is gone, so keep trying."""
    deadline = time.monotonic() + patience_s
    while True:
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.5)


def clear_leftovers() -> None:
    """Delete what earlier sign-ins left in tide's data dir: a webview
    profile that couldn't be removed in time, and the browser profile of
    the old flow that opened Edge. Both hold a signed-in session that
    nothing uses any more."""
    from . import config
    for name in ("signin-window", "signin-browser"):
        path = config.DATA_DIR / name
        if path.exists():
            _remove(path, patience_s=0.0)


def _read_result(directory: Path) -> dict | None:
    path = directory / RESULT_NAME
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    finally:
        try:
            path.unlink()       # the session in plain text: gone first
        except OSError:
            pass
    return data if isinstance(data, dict) else None


def sign_in(should_stop=lambda: False, timeout_s: float = WAIT_S, *, popen=subprocess.Popen):
    """Open the sign-in window and wait for the user to sign in to
    YouTube Music there. Returns a browser_import.ImportResult with
    ``owned`` set. Raises SignInError when the window closes without a
    sign-in, the wait is stopped or runs out, or the window can't open.
    Blocking: call it off the GUI thread."""
    from . import browser_import as bi, config

    clear_leftovers()
    directory = config.DATA_DIR / "signin-window"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        extra = {"env": _system_env()} if _bundled_linux() else {}
        proc = popen(command(directory), stdin=subprocess.DEVNULL, **extra)
    except OSError as exc:
        _remove(directory)
        raise SignInError(f"couldn't open the sign-in window: {exc}") from exc
    deadline = time.monotonic() + timeout_s
    gave_up = False
    try:
        while proc.poll() is None:
            if should_stop() or time.monotonic() >= deadline:
                gave_up = True
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                break
            time.sleep(0.25)
        data = _read_result(directory)
    finally:
        if not _remove(directory):
            print("[signin] the sign-in window's profile is still in use; "
                  "it's deleted at the next sign-in", file=sys.stderr)
    if gave_up and not (data and data.get("ok")):
        raise SignInError("stopped waiting for the sign-in.")
    if not data:
        raise SignInError("the sign-in window closed before you signed in.")
    if not data.get("ok"):
        if data.get("error") == "webview2" and _portable():
            raise SignInError(
                "this pc is missing microsoft edge webview2, which the sign-in "
                "window runs on. get it from microsoft (search \"webview2 runtime\"), "
                "or sign in with firefox and import from there.")
        if data.get("error") == "webview2":
            raise SignInError(
                "this pc is missing microsoft edge webview2, which the sign-in "
                "window runs on. run tide's installer again and it adds it, or "
                "sign in with firefox and import from there.")
        raise SignInError("the sign-in window couldn't open. sign in with "
                          "firefox and import from there, or paste headers.")
    rows = [bi.JarCookie(c) for c in data.get("cookies") or [] if isinstance(c, dict)]
    profile = bi.BrowserProfile(slug="window", label="the sign-in window",
                                cookies_path=directory, family="window")
    result = bi.result_from_jar(profile, rows)
    agent = data.get("user_agent")
    result.user_agent = agent if isinstance(agent, str) and agent else None
    result.owned = True
    if data.get("bound"):
        # the unbind didn't take: this session will stop working within
        # hours. Still better than none; say so where a bug report finds it.
        print("[signin] the session is device-bound (__Secure-1PSIDRTS present)",
              file=sys.stderr)
    if not result.looks_signed_in:
        raise SignInError("the sign-in window closed before you signed in.")
    return result


if __name__ == "__main__":
    # the linux bundles run this file on the system's python (see above)
    sys.exit(child_main(sys.argv[1]))
