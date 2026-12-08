"""Entry point for the Windows build (PyInstaller freezes this file).

Does the few things a frozen, windowed tide.exe needs before tide itself
loads, then hands over to tide.app.run.

``tide.exe --selftest`` imports everything, checks the bundled tools and
exits 0 or 1 without opening a window. CI runs it on every build.

``tide.exe --signin <dir>`` is the sign-in window's own process (see
tide.signin_window). It loads pywebview and none of the app.

``tide.exe --capture ...`` is the audio capture child (see
tide.wasapi_capture). Its stdout is a pipe of raw audio back to tide, so
nothing here may print to it or point it at a log.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def _base() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _log_path(name: str = "tide.log") -> Path:
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData/Local")
    return root / "tide" / "cache" / name


def _redirect_output(name: str = "tide.log") -> None:
    """A windowed exe has no stdout/stderr (both are None), so anything that
    writes to them directly would crash. Send both to a log file instead,
    which is also what we ask for when something goes wrong."""
    try:
        path = _log_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        log = open(path, "w", encoding="utf-8", buffering=1, errors="replace")
    except OSError:
        log = open(os.devnull, "w")
    sys.stdout = sys.stderr = log


def _bundled_tools() -> None:
    """ffmpeg, deno (yt-dlp's JS runtime) and libmpv-2.dll live in bin/."""
    bin_dir = _base() / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
        if hasattr(os, "add_dll_directory"):  # Windows only
            os.add_dll_directory(str(bin_dir))


def _certificates() -> None:
    """Python checks a server's certificate against the roots Windows has
    on disk, and a Windows only fetches a root the first time one of its own
    programs needs it. A fresh one has about thirty, and github's aren't
    among them: the store and tide's own update failed without a word, while
    the lyrics (other roots) worked (4.0.0, found in a clean vm). Point it
    at certifi's list as well, the one requests and yt-dlp use anyway."""
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except Exception:
        pass


def _no_console_windows() -> None:
    """Every child process (ffmpeg, deno, librespot) would otherwise flash
    a black console window. One patch here covers all of them."""
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not flag:
        return
    original = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | flag
        original(self, *args, **kwargs)

    subprocess.Popen.__init__ = init


def _fine_clock() -> None:
    """Before Python 3.13, time.monotonic() on Windows is GetTickCount64:
    it moves in 15.6 ms steps. tide times the bass pulse and lyric lines
    with it, and a 15 ms stagger is visible there. perf_counter is the
    same kind of clock (monotonic, seconds) at sub-microsecond steps, and
    it is what 3.13 made monotonic() itself."""
    import time
    if sys.version_info < (3, 13):
        time.monotonic = time.perf_counter
        time.monotonic_ns = time.perf_counter_ns


def _taskbar_identity() -> None:
    """Group tide's windows under its own taskbar button and icon."""
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("tide.player")
    except Exception:
        pass


def _selftest() -> int:
    problems = []
    for tool in ("ffmpeg", "deno"):
        if shutil.which(tool) is None:
            problems.append(f"{tool} missing from bin/")
    try:
        import mpv  # noqa: F401  (loads libmpv-2.dll)
        import tide.app  # noqa: F401
        import importlib.util
        # the sign-in window: pywebview, pythonnet and the WebView2 glue
        # all have to be in the bundle (nothing of them loads until then)
        import clr  # noqa: F401
        import webview  # noqa: F401
        from webview.platforms import winforms
        from tide import signin_window
        print("sign-in window:", "webview2" if winforms.is_chromium else "no webview2 runtime")
        if winforms.is_chromium:
            from webview.platforms import edgechromium
            if not callable(getattr(edgechromium, "EdgeChrome", None)):
                problems.append("pywebview's EdgeChrome moved (signin_window patches it)")
        if not signin_window.available():
            problems.append("the sign-in window isn't available")
        problems.extend(_selftest_phase2())
        from tide import config, theming, layout
        dirs = [theming.BUNDLED_THEMES_DIR, layout.BUNDLED_LAYOUTS_DIR]
        if importlib.util.find_spec("tide.store"):  # 3.0+: plugins from the store
            import tide.plugin_host  # noqa: F401
            import tide.store  # noqa: F401
            # store plugins load at runtime, so what they import has to be
            # in the bundle already (see tide.spec)
            for mod in ("asyncio", "sqlite3", "http.server", "mutagen"):
                if importlib.util.find_spec(mod) is None:
                    problems.append(f"{mod} missing (store plugins need it)")
        for d in dirs:
            if not Path(d).is_dir():
                problems.append(f"bundled dir missing: {d}")
        # certificates: ours have to be there, whatever this windows has
        import ssl
        roots = ssl.create_default_context().cert_store_stats().get("x509_ca", 0)
        ours = os.environ.get("SSL_CERT_FILE", "")
        print("certificates:", roots, "roots, ours at", ours or "(not set)")
        if not ours or not Path(ours).is_file() or roots < 100:
            problems.append("certifi's certificates aren't in use (https would fail on a fresh windows)")
        from tide import updates
        print("updates:", "portable copy, a toast links the new version" if updates.portable()
              else "installed, updates itself" if updates.windows_updates() else "none")
        print("config dir:", config.CONFIG_DIR)
        import tide
        print("version:", tide.__version__)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        problems.append(f"import failed: {exc!r}")
    for p in problems:
        print("selftest:", p)
    print("selftest:", "FAILED" if problems else "ok")
    return 1 if problems else 0


def _selftest_phase2() -> list[str]:
    """The Windows stand-ins for Linux-only parts: media controls, audio
    capture, ui sounds, the modules store plugins lean on. A missing
    module or a child that can't run is a problem. Whether this machine
    has the hardware or the Windows edition for a feature is only noted:
    CI runners have no sound card."""
    import json
    import time
    problems: list[str] = []

    # ui sounds: winsound, and the quiet copy it plays
    try:
        import winsound  # noqa: F401
        from tide import ui_sounds
        player = ui_sounds.UiSoundPlayer()
        keys = player.available_keys()
        if not keys:
            problems.append("no ui sounds in the bundle")
        else:
            quiet = player._quiet_copy(player._sounds[keys[0]])
            print("ui sounds:", len(keys), "sounds, quiet copy at", quiet)
    except Exception as exc:
        problems.append(f"ui sounds: {exc!r}")

    # media controls: the winrt bindings have to import. A Windows without
    # the media player class (N editions, servers) falls back to hotkeys.
    try:
        from tide import smtc
        rt = smtc._winrt()
        try:
            rt.MediaPlayer().close()
            print("media controls: smtc")
        except Exception as exc:
            print("media controls: no smtc on this windows, hotkeys instead:", repr(exc))
    except Exception as exc:
        problems.append(f"media controls (winrt) missing: {exc!r}")

    # audio capture: the child is this exe again, talking over a pipe
    try:
        from tide import wasapi_capture
        out = subprocess.run(wasapi_capture.command("list"), capture_output=True,
                             stdin=subprocess.DEVNULL, timeout=60)
        devices = json.loads(out.stdout.decode("utf-8", "replace"))
        if out.returncode != 0 or not isinstance(devices, list):
            problems.append(f"capture child: exit {out.returncode}")
        else:
            print("capture child: ok,", len(devices), "output devices")
        # tide-only capture: note whether this windows can open it
        probe = subprocess.Popen(
            wasapi_capture.loopback_command(44100, "f32", pid=os.getpid()),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        time.sleep(3.0)
        code = probe.poll()
        probe.kill()
        print("tide-only capture:", "opens" if code is None else f"not here (exit {code})",
              "| windows build", wasapi_capture.windows_build())
    except Exception as exc:
        problems.append(f"capture child: {exc!r}")

    # what store plugins need from the bundle: lyric timing and voice run
    # on onnxruntime, steamvr on openvr
    import importlib.util
    for mod in ("onnxruntime", "openvr"):
        try:
            if importlib.util.find_spec(mod) is None:
                problems.append(f"{mod} missing (store plugins need it)")
        except Exception as exc:
            problems.append(f"{mod}: {exc!r}")
    try:
        import onnxruntime
        print("onnxruntime:", onnxruntime.__version__)
    except Exception as exc:
        problems.append(f"onnxruntime doesn't load: {exc!r}")
    try:
        import openvr  # loads its dll; needs no steamvr to import
        print("openvr:", getattr(openvr, "__version__", "loaded"))
    except Exception as exc:
        problems.append(f"openvr doesn't load: {exc!r}")

    clock = time.get_clock_info("monotonic")
    print("clock: python", sys.version.split()[0], "| monotonic step", clock.resolution,
          "| tide uses", time.monotonic.__name__)
    print("utf-8 mode:", bool(sys.flags.utf8_mode))
    if not sys.flags.utf8_mode:
        problems.append("not in utf-8 mode (text files would be read in the system code page)")
    return problems


def main() -> int:
    if len(sys.argv) >= 3 and sys.argv[1] == "--signin":
        # its own log: opening tide.log here would empty the running app's
        _redirect_output("signin.log")
        _taskbar_identity()
        from tide.signin_window import child_main
        return child_main(sys.argv[2])
    if len(sys.argv) >= 3 and sys.argv[1] == "--capture":
        # stdout stays the parent's pipe. stderr gets a log of its own,
        # appended to: a child starts for every capture session.
        try:
            path = _log_path("capture.log")
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > 256 * 1024:
                path.unlink()
            sys.stderr = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
        except OSError:
            sys.stderr = None
        from tide.wasapi_capture import child_main as capture_main
        return capture_main(sys.argv[2:])
    _redirect_output()
    _bundled_tools()
    _certificates()
    _no_console_windows()
    _fine_clock()
    _taskbar_identity()
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    from tide.app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
