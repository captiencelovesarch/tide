"""Entry point of the Linux bundles (PyInstaller freezes this file): the
AppImage, the .deb, the .rpm and the tarball all run the same build.

Does the few things a frozen tide needs before tide itself loads, then
hands over to tide.app.run.

``tide --selftest`` imports everything, checks the bundled tools and
exits 0 or 1 without opening a window. CI runs it on every distro it
tests. With TIDE_SELFTEST_SIGNIN=1 a missing sign-in window fails it.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def _base() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _bundled_tools() -> None:
    """ffmpeg and deno (yt-dlp's JS runtime) live in bin/, libmpv next to
    the other libraries. python-mpv looks for libmpv with
    ctypes.util.find_library, which only knows the system's places."""
    bin_dir = _base() / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    libs = sorted(_base().glob("libmpv.so*")) + sorted((_base() / "bin").glob("libmpv.so*"))
    if libs:
        import ctypes.util
        found = str(libs[0])
        original = ctypes.util.find_library

        def find_library(name):
            return found if name == "mpv" else original(name)

        ctypes.util.find_library = find_library


def _quiet_system_paths() -> None:
    """Qt's own platform theme plugins from the system would be built
    against another Qt. Keep to the ones in the bundle."""
    os.environ.pop("QT_PLUGIN_PATH", None)


def _selftest() -> int:
    problems = []
    for tool in ("ffmpeg", "deno"):
        if shutil.which(tool) is None or not shutil.which(tool).startswith(str(_base())):
            problems.append(f"{tool} missing from bin/")
    try:
        import mpv
        print("libmpv:", mpv.MPV_VERSION)
        import tide.app  # noqa: F401
        import tide.mpris  # noqa: F401
        from PySide6 import QtDBus  # noqa: F401
    except Exception as exc:
        import traceback
        traceback.print_exc()
        problems.append(f"import failed: {exc!r}")
    try:
        import importlib.util
        import tide
        from tide import config, layout, signin_window, theming
        import tide.plugin_host  # noqa: F401
        import tide.store  # noqa: F401
        signin = _base() / "signin"
        for need in ("signin_window.py", "webview", "proxy_tools", "bottle.py"):
            if not (signin / need).exists():
                problems.append(f"signin/{need} missing")
        has = signin_window.available()
        print("sign-in window:", "system webkitgtk via " + str(signin_window._system_python())
              if has else "no webkitgtk on this system (browser import only)")
        for why in signin_window._SYSTEM_PROBE:
            print("  ", why)
        if not has and os.environ.get("TIDE_SELFTEST_SIGNIN") == "1":
            problems.append("the sign-in window isn't available")
        for mod in ("asyncio", "sqlite3", "http.server", "mutagen", "onnxruntime", "yaml",
                    "watchdog.observers"):
            if importlib.util.find_spec(mod) is None:
                problems.append(f"{mod} missing (store plugins need it)")
        import onnxruntime
        print("onnxruntime:", onnxruntime.__version__)
        for d in (theming.BUNDLED_THEMES_DIR, layout.BUNDLED_LAYOUTS_DIR):
            if not Path(d).is_dir():
                problems.append(f"bundled dir missing: {d}")
        from tide import ui_sounds
        if not ui_sounds.UiSoundPlayer().available_keys():
            problems.append("no ui sounds in the bundle")
        # a window, off screen: Qt's platform plugin and the fonts load
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication, QLabel
        app = QApplication.instance() or QApplication([])
        label = QLabel("tide")
        label.show()
        app.processEvents()
        print("qt:", app.platformName(), "| fonts ok" if label.fontMetrics().height() > 0
              else "| no fonts")
        problems.extend(_play_check())
        print("config dir:", config.CONFIG_DIR)
        print("version:", tide.__version__)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        problems.append(f"failed: {exc!r}")
    if problems:
        _missing_libraries()
    for p in problems:
        print("selftest:", p)
    print("selftest:", "FAILED" if problems else "ok")
    return 1 if problems else 0


def _play_check() -> list[str]:
    """libmpv plays a second of tone that the bundled ffmpeg made, to no
    sound card: every library playback needs is there and loads."""
    import subprocess
    import tempfile
    import threading
    try:
        import mpv
        with tempfile.TemporaryDirectory() as tmp:
            tone = Path(tmp) / "tone.ogg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                            "-i", "sine=frequency=440:duration=1", "-c:a", "libopus", str(tone)],
                           check=True, timeout=60)
            done = threading.Event()
            import locale
            locale.setlocale(locale.LC_NUMERIC, "C")    # libmpv refuses any other
            player = mpv.MPV(ao="null", video=False, vid="no")
            ended = []

            @player.event_callback("end-file")
            def _ended(event):
                ended.append(getattr(event.data, "reason", None))
                done.set()

            player.play(str(tone))
            ok = done.wait(20) and str(ended[0]).lower().endswith(("eof", "0"))
            if not ok:
                print("playback ended:", ended)
            player.terminate()
            print("playback:", "a tone played through libmpv" if ok else "didn't finish")
            return [] if ok else ["libmpv didn't play the test tone"]
    except Exception as exc:
        return [f"playback: {exc!r}"]


def _missing_libraries() -> None:
    """What the bundle's libraries can't find on this system, so a failed
    self test says which package is missing."""
    import subprocess
    missing = set()
    for lib in _base().glob("*.so*"):
        try:
            out = subprocess.run(["ldd", str(lib)], capture_output=True, text=True,
                                 timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return
        missing.update(line.split()[0] + f"  (wanted by {lib.name})"
                       for line in out.splitlines() if "not found" in line)
    for line in sorted(missing):
        print("missing:", line)


def main() -> int:
    _bundled_tools()
    _quiet_system_paths()
    if "--selftest" in sys.argv[1:]:
        return _selftest()
    from tide.app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
