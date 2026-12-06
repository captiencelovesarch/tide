"""Entry point of the Mac build, tide.app (PyInstaller freezes this file).

Does the few things a frozen tide needs before tide itself loads, then
hands over to tide.app.run.

``tide --selftest`` imports everything, plays a tone through libmpv to no
sound card, opens a window, opens the sign-in window and checks it ran a
page, then exits 0 or 1. CI runs it on the copy it took out of the .dmg.

``tide --signin <dir>`` is the sign-in window's own process (see
tide.signin_window): pywebview on WKWebView, and none of the app.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def _base() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def _log_dir() -> Path:
    return Path.home() / "Library" / "Logs" / "tide"


def _redirect_output(name: str = "tide.log") -> None:
    """Opened from Finder or the Dock, an app's output goes nowhere. Keep
    it in ~/Library/Logs/tide, where Console.app shows it and where a bug
    report can find it. Run from a terminal, it stays there."""
    try:
        if sys.stderr is not None and sys.stderr.isatty():
            return
    except (AttributeError, ValueError):
        pass
    try:
        path = _log_dir() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        log = open(path, "w", encoding="utf-8", buffering=1, errors="replace")
    except OSError:
        return
    sys.stdout = sys.stderr = log


def _bundled_tools() -> None:
    """ffmpeg and deno (yt-dlp's JS runtime) live in bin/, libmpv next to
    the other libraries. python-mpv looks for libmpv with
    ctypes.util.find_library, which only knows the system's places."""
    bin_dir = _base() / "bin"
    if bin_dir.is_dir():
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    libs = sorted(_base().glob("libmpv*.dylib"))
    if libs:
        import ctypes.util
        found = str(libs[0])
        original = ctypes.util.find_library

        def find_library(name):
            return found if name == "mpv" else original(name)

        ctypes.util.find_library = find_library


def _certificates() -> None:
    """The bundled python's ssl looks for certificates where python.org's
    installer puts them on the build machine, which nobody else has. Point
    it at certifi's, the same list requests and yt-dlp use."""
    if os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi
        os.environ["SSL_CERT_FILE"] = certifi.where()
    except Exception:
        pass


def _drop_finder_args() -> None:
    """Older macOS hands an app opened from Finder a -psn_ argument."""
    sys.argv[1:] = [a for a in sys.argv[1:] if not a.startswith("-psn_")]


def _selftest() -> int:
    problems: list[str] = []
    for tool in ("ffmpeg", "deno"):
        found = shutil.which(tool)
        if found is None or not found.startswith(str(_base())):
            problems.append(f"{tool} missing from bin/")
    try:
        import mpv
        print("libmpv:", mpv.MPV_VERSION)
        import tide.app  # noqa: F401
    except Exception as exc:
        import traceback
        traceback.print_exc()
        problems.append(f"import failed: {exc!r}")
    try:
        import importlib.util
        import ssl
        import tide
        from tide import config, layout, theming
        import tide.plugin_host  # noqa: F401
        import tide.store  # noqa: F401
        cas = ssl.create_default_context().cert_store_stats().get("x509_ca", 0)
        print("certificates:", cas, "from", os.environ.get("SSL_CERT_FILE"))
        if not cas:
            problems.append("no certificates: https from tide's own code would fail")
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
        player = ui_sounds.UiSoundPlayer()
        if not player.available_keys():
            problems.append("no ui sounds in the bundle")
        print("ui sounds:", player._player or "no player")
        if not player._player:
            problems.append("no ui sound player (afplay)")
        problems.extend(_window_check())
        problems.extend(_visualizer_check())
        problems.extend(_play_check())
        _clock_check()
        problems.extend(_signin_check())
        from tide import updates
        print("updates:", "updates itself" if updates.windows_updates()
              else "a toast links the new version")
        print("config dir:", config.CONFIG_DIR)
        print("cache dir:", config.CACHE_DIR)
        print("version:", tide.__version__)
    except Exception as exc:
        import traceback
        traceback.print_exc()
        problems.append(f"failed: {exc!r}")
    for p in problems:
        print("selftest:", p)
    print("selftest:", "FAILED" if problems else "ok")
    return 1 if problems else 0


def _window_check() -> list[str]:
    """A real window through Qt's cocoa plugin (or offscreen, when CI asks
    for it), the fonts, the media controls and the tray."""
    problems: list[str] = []
    from PySide6.QtWidgets import QApplication, QLabel, QSystemTrayIcon
    app = QApplication.instance() or QApplication([])
    label = QLabel("tide")
    label.show()
    app.processEvents()
    print("qt:", app.platformName(), "| fonts ok" if label.fontMetrics().height() > 0
          else "| no fonts")
    if app.platformName() not in ("cocoa", "offscreen"):
        problems.append(f"unexpected qt platform {app.platformName()}")
    print("tray (menu bar):", QSystemTrayIcon.isSystemTrayAvailable())
    try:
        from tide import mac_media
        print("media controls:", mac_media.probe())
    except Exception as exc:
        import platform
        if platform.machine() == "arm64":
            problems.append(f"media controls (MediaPlayer) missing: {exc!r}")
        else:
            # known gap on Intel: pyobjc's CoreMedia module doesn't load
            # from the bundle (design/macos-port.md). tide runs without
            # media keys there, which mac_media handles
            print("media controls: off on this intel build:", repr(exc)[:300])
    label.close()
    return problems


def _visualizer_check() -> list[str]:
    """Every fullscreen visualizer scene drawn a few frames through Metal,
    the way the fullscreen window puts one up. A scene whose shader Metal
    won't build fails here, by name, with Metal's reason."""
    import time
    from PySide6.QtWidgets import QApplication, QWidget
    from tide.ui import fs_vis
    if not fs_vis.available():
        return ["fullscreen visualizers: this qt has no QRhiWidget"]
    app = QApplication.instance() or QApplication([])
    host = QWidget()
    host.resize(480, 300)
    host.show()
    app.processEvents()
    why: list[str] = []
    vis = fs_vis.FsVisualizer()
    vis.failed.connect(why.append)
    vis.hide()
    vis.setParent(host)
    vis.setGeometry(host.rect())
    vis.show()
    vis.set_running(True)
    problems: list[str] = []
    drawn = []
    for slug in fs_vis.slugs():
        if slug == fs_vis.OFF:
            continue
        vis.set_scene(slug, fade=False)
        before = vis.frames
        end = time.monotonic() + 1.5
        while time.monotonic() < end and not why:
            app.processEvents()
            time.sleep(0.01)
        if why:
            problems.append(f"fullscreen visualizer {slug}: {why[0]}")
            break
        shots = os.environ.get("TIDE_SELFTEST_SHOTS")
        if shots:
            # what the scene put on screen, for a person to look at
            image = vis.grabFramebuffer()
            Path(shots).mkdir(parents=True, exist_ok=True)
            image.save(str(Path(shots) / f"{slug}.png"))
            print(f"  {slug}: {image.width()}x{image.height()}, "
                  f"top-left {image.pixelColor(0, 0).name()}, "
                  f"middle {image.pixelColor(image.width() // 2, image.height() // 2).name()}")
        if vis.scene() != slug or not any(k[0] == slug for k in vis._pipes):
            problems.append(f"fullscreen visualizer {slug}: never drew "
                            f"(scene {vis.scene()}, {vis.frames - before} frames)")
        else:
            drawn.append(f"{slug} {vis.frames - before}")
    print("fullscreen visualizers:", ", ".join(drawn) or "none drew")
    # then the way the fullscreen player switches: its window in its own
    # Space, the scene fading out and swapping at the dark point
    if not problems:
        host.showFullScreen()
        end = time.monotonic() + 3.0
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        handle = host.windowHandle()
        print("fullscreen window:", bool(host.isFullScreen()), "exposed",
              bool(handle is not None and handle.isExposed()))
        for slug in reversed([s for s in fs_vis.slugs() if s != fs_vis.OFF]):
            before = vis.frames
            vis.set_scene(slug)
            end = time.monotonic() + 2.0
            while time.monotonic() < end and vis._scene != slug and not why:
                app.processEvents()
                time.sleep(0.01)
            if vis._scene != slug:
                problems.append(
                    f"fullscreen visualizer stuck on {vis._scene} asked for {slug}: "
                    f"pending {vis._pending}, fade {vis._fade:.2f}, "
                    f"{vis.frames - before} frames, timer {vis.is_animating()}")
                break
        host.showNormal()
        end = time.monotonic() + 2.0
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        print("fullscreen visualizers, switched in fullscreen:",
              "ok" if not problems else "stuck")
    vis.stop()
    host.close()
    return problems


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


def _clock_check() -> None:
    """How often libmpv reports the play position through macOS's own
    audio output, which is what the beat-map pulse is timed by. Printed
    only: a runner may have no sound device at all."""
    import statistics
    import subprocess
    import tempfile
    import threading
    import time
    try:
        import mpv
        with tempfile.TemporaryDirectory() as tmp:
            tone = Path(tmp) / "tone.ogg"
            subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi",
                            "-i", "sine=frequency=220:duration=5", "-c:a", "libopus", str(tone)],
                           check=True, timeout=60)
            for ao in ("coreaudio", "null"):
                player = mpv.MPV(ao=ao, video=False, vid="no", audio_buffer="0.1")
                stamps: list[tuple[float, float]] = []
                done = threading.Event()

                @player.property_observer("time-pos")
                def _pos(_name, value, stamps=stamps):
                    if value is not None:
                        stamps.append((time.monotonic(), float(value)))

                @player.event_callback("end-file")
                def _end(_event, done=done):
                    done.set()

                player.play(str(tone))
                done.wait(15)
                player.terminate()
                late = [b for b in stamps if b[1] > 0.5]
                gaps = [b[0] - a[0] for a, b in zip(late, late[1:])]
                if len(gaps) < 3:
                    print(f"clock {ao}: {len(stamps)} reports (no device?)")
                    continue
                print(f"clock {ao}: {len(gaps)} reports, gap median "
                      f"{statistics.median(gaps) * 1000:.0f} ms, longest {max(gaps) * 1000:.0f} ms")
    except Exception as exc:
        print("clock: couldn't measure:", repr(exc)[:200])


def _signin_check() -> list[str]:
    """The sign-in window's process, as tide starts it: WKWebView opens,
    loads tide's first page and runs a script there, with the Safari user
    agent YouTube Music wants. It doesn't go on to Google."""
    import json
    import subprocess
    import tempfile
    from tide import signin_window
    if not signin_window.available():
        return ["the sign-in window isn't available (no pywebview)"]
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, **{signin_window.PROBE_ENV: "1"})
        try:
            done = subprocess.run(signin_window.command(Path(tmp)), env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=120)
        except subprocess.TimeoutExpired:
            return ["the sign-in window didn't load its first page in 2 minutes"]
        try:
            result = json.loads((Path(tmp) / signin_window.RESULT_NAME).read_text())
        except (OSError, ValueError):
            print(done.stdout.decode("utf-8", "replace")[-2000:])
            print(done.stderr.decode("utf-8", "replace")[-2000:])
            return [f"the sign-in window wrote nothing (exit {done.returncode})"]
    agent = result.get("user_agent") or ""
    print("sign-in window: wkwebview ran a page, user agent:", agent)
    if result.get("error") != "probe":
        return [f"the sign-in window said {result!r}"]
    if "Version/" not in agent or "Safari/" not in agent:
        return ["the sign-in window doesn't send the safari user agent"]
    return []


def main() -> int:
    _drop_finder_args()
    if len(sys.argv) >= 3 and sys.argv[1] == "--signin":
        _redirect_output("signin.log")
        _certificates()
        from tide.signin_window import child_main
        return child_main(sys.argv[2])
    selftest = "--selftest" in sys.argv[1:]
    if not selftest:
        _redirect_output()
    _bundled_tools()
    _certificates()
    if selftest:
        return _selftest()
    from tide.app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())
