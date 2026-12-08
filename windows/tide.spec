# PyInstaller spec for the Windows build. From the repo root:
#   pyinstaller --noconfirm --distpath build/windows/dist --workpath build/windows/work windows/tide.spec
# Expects build/windows/bin (fetch-bin.ps1) and windows/tide.ico (make_ico.py).
import os
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).parent
BIN = ROOT / "build" / "windows" / "bin"

# tide.playback imports mpv, which loads libmpv-2.dll from PATH; without
# it on PATH here, collect_submodules can't import (and so skips) it.
os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")

# themes/layouts/fonts are read next to the modules, so the whole package
# ships as files on disk instead of inside the archive: compiled .pyc
# ("pyc" mode), so the first launch doesn't compile all of tide first. mpris
# needs QtDBus, which Windows PySide6 doesn't have.
hidden = [m for m in collect_submodules("tide") if m != "tide.mpris"]
hidden += collect_submodules("yt_dlp")  # extractors load lazily
hidden += ["watchdog.observers", "yaml", "certifi"]
# Since 3.0 plugins come from the store at runtime, so PyInstaller never
# sees what they import, and a module tide itself doesn't use isn't in the
# bundle. A store plugin can vendor pure-python packages (discord ships
# pypresence), but not the standard library or Qt. This list is what the
# store's plugins import (tide-plugins, scanned 2026-10-27); add to it when
# a plugin needs more. mutagen is a tide dependency only local files uses.
hidden += [
    "asyncio", "atexit", "base64", "bisect", "colorsys", "ctypes", "hashlib",
    "http.server", "importlib.resources", "inspect", "logging", "platform",
    "queue", "select", "socket", "sqlite3", "struct", "textwrap",
    "unicodedata", "urllib.parse", "urllib.request", "uuid", "weakref",
    "PySide6.QtOpenGL",
]
hidden += collect_submodules("mutagen")
# The sign-in window (tide.signin_window) is pywebview on WebView2, run as
# `tide.exe --signin`. pywebview's own PyInstaller hook brings its interop
# dlls and pythonnet's runtime; these make sure the modules it picks at
# run time are in too.
hidden += ["webview", "webview.platforms.winforms", "webview.platforms.edgechromium", "clr"]
# Media keys and the system media overlay (tide.smtc) go through PyWinRT.
# Its own PyInstaller hook collects every installed winrt-* package with
# its data table; these names make sure the hook runs at all.
hidden += ["winrt.windows.media", "winrt.windows.media.playback",
           "winrt.windows.storage.streams", "winrt.windows.foundation"]
# ui sounds on Windows (tide.ui_sounds), imported inside a function
hidden += ["winsound", "wave"]
# Store plugins can't bring compiled modules of their own. Precise lyric
# timing and voice search run on onnxruntime; steamvr talks through openvr,
# whose dll sits next to its python files.
hidden += ["onnxruntime", "openvr"]

datas = collect_data_files("tide")
datas += collect_data_files("ytmusicapi")
datas += collect_data_files("yt_dlp_ejs")
datas += collect_data_files("certifi")  # windows/launch.py points ssl at it
datas += copy_metadata("tide") + copy_metadata("yt-dlp") + copy_metadata("ytmusicapi")
datas += [(str(ROOT / "assets" / "icon-256.png"), "tide/assets")]

binaries = [(str(p), "bin") for p in BIN.iterdir() if p.is_file()]
binaries += collect_dynamic_libs("openvr")

a = Analysis(
    [str(ROOT / "windows" / "launch.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tide.mpris", "secretstorage", "tkinter"],
    module_collection_mode={"tide": "pyc"},
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    # utf-8 mode: without it open() reads and writes text in the system
    # code page, and a song title with an accent in a settings or cache
    # file breaks on a western pc and differently on a japanese one
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="tide",
    icon=str(ROOT / "windows" / "tide.ico"),
    console=False,
    upx=False,
)

coll = COLLECT(exe, a.binaries, a.datas, name="tide", upx=False)
