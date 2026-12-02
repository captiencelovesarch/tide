# PyInstaller spec for the Mac build: tide.app, which CI puts in a .dmg.
# From the repo root:
#   pyinstaller --noconfirm --distpath build/mac/dist --workpath build/mac/work mac/tide.spec
# Expects build/mac/bin and build/mac/libmpv.path (fetch-bin.sh) and
# mac/tide.icns (make_icns.py).
#
# libmpv and ffmpeg are Homebrew's. PyInstaller copies every library they
# link to (ffmpeg's, libass, luajit and the rest) into the app and rewrites
# their paths to point at those copies, so the app needs no Homebrew.
import os
import re
import tomllib
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).parent
BIN = ROOT / "build" / "mac" / "bin"
LIBMPV = Path((ROOT / "build" / "mac" / "libmpv.path").read_text().strip())
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
BUNDLE_ID = "io.github.captiencelovesarch.tide"

# python-mpv finds libmpv with ctypes.util.find_library while PyInstaller
# looks through the modules; point it at Homebrew's
os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = (
    str(LIBMPV.parent) + os.pathsep + os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", ""))

# themes/layouts/fonts are read next to the modules, so the whole package
# ships as files on disk instead of inside the archive (see windows/tide.spec).
# mpris needs QtDBus, which a Mac has no use for.
hidden = [m for m in collect_submodules("tide") if m != "tide.mpris"]
hidden += collect_submodules("yt_dlp")  # extractors load lazily
hidden += ["watchdog.observers", "yaml", "certifi"]
# store plugins load at runtime and can only use what is in the bundle
# (the same list as windows/tide.spec)
hidden += [
    "asyncio", "atexit", "base64", "bisect", "colorsys", "ctypes", "hashlib",
    "http.server", "importlib.resources", "inspect", "logging", "platform",
    "queue", "select", "socket", "sqlite3", "struct", "textwrap",
    "unicodedata", "urllib.parse", "urllib.request", "uuid", "weakref",
    "PySide6.QtOpenGL", "PySide6.QtSvg", "PySide6.QtNetwork",
]
hidden += collect_submodules("mutagen")
hidden += ["onnxruntime"]
# the sign-in window: pywebview on WKWebView, run as `tide --signin`
hidden += ["webview", "webview.platforms.cocoa", "objc", "Foundation", "AppKit",
           "WebKit", "Quartz", "Security", "UniformTypeIdentifiers"]
# media keys and the now playing menu (tide.mac_media)
hidden += ["MediaPlayer"]

datas = collect_data_files("tide")
datas += collect_data_files("ytmusicapi")
datas += collect_data_files("yt_dlp_ejs")
datas += collect_data_files("certifi")
datas += copy_metadata("tide") + copy_metadata("yt-dlp") + copy_metadata("ytmusicapi")
datas += [(str(ROOT / "assets" / "icon-256.png"), "tide/assets")]

binaries = [(str(p), "bin") for p in BIN.iterdir() if p.is_file()]
binaries += [(str(LIBMPV), ".")]

a = Analysis(
    [str(ROOT / "mac" / "launch.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tide.mpris", "secretstorage", "jeepney", "tkinter", "PySide6.QtDBus",
              # pywebview's other platforms
              "webview.platforms.gtk", "webview.platforms.qt", "webview.platforms.winforms",
              "webview.platforms.edgechromium", "webview.platforms.mshtml", "clr",
              # the Qt parts tide doesn't use: the browser alone is 200 MB
              "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets",
              "PySide6.QtWebEngineQuick", "PySide6.QtWebView", "PySide6.Qt3DCore",
              "PySide6.QtQuick3D", "PySide6.QtPdf", "PySide6.QtCharts",
              "PySide6.QtDataVisualization", "PySide6.QtGraphs", "PySide6.QtMultimedia",
              "PySide6.QtBluetooth", "PySide6.QtLocation", "PySide6.QtPositioning",
              "PySide6.QtSensors", "PySide6.QtSerialPort", "PySide6.QtDesigner",
              "PySide6.QtHelp", "PySide6.QtSql", "PySide6.QtTest", "PySide6.QtQml",
              "PySide6.QtQuick", "PySide6.QtQuickWidgets", "PySide6.QtSpatialAudio",
              "PySide6.QtRemoteObjects", "PySide6.QtScxml", "PySide6.QtTextToSpeech",
              "PySide6.QtHttpServer", "PySide6.QtWebSockets", "PySide6.QtNfc"],
    module_collection_mode={"tide": "pyc"},
    noarchive=False,
)

# Qt plugins and frameworks nobody needs here
a.binaries = [e for e in a.binaries if not re.search(
    r"PySide6/Qt/(plugins/(sqldrivers|designer|multimedia|webview|qmltooling|"
    r"sensors|position|geoservices|canbus|texttospeech|scenegraph)|"
    r"lib/Qt(WebEngine|Pdf|Quick3D|3D|Designer|Charts|DataVisualization|Graphs|"
    r"Multimedia|Location|Qml|Quick))",
    e[0])]
a.datas = [e for e in a.datas if not re.search(
    r"PySide6/Qt/(lib/QtWebEngine|translations/qtwebengine|qml/)", e[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="tide",
    console=False,
    argv_emulation=False,
    strip=False,
    upx=False,
)

coll = COLLECT(exe, a.binaries, a.datas, name="tide", upx=False, strip=False)

app = BUNDLE(
    coll,
    name="tide.app",
    icon=str(ROOT / "mac" / "tide.icns"),
    bundle_identifier=BUNDLE_ID,
    version=VERSION,
    info_plist={
        "CFBundleName": "tide",
        "CFBundleDisplayName": "tide",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": VERSION,
        "LSApplicationCategoryType": "public.app-category.music",
        "NSHighResolutionCapable": True,
        # follow the system's light and dark
        "NSRequiresAquaSystemAppearance": False,
        "NSHumanReadableCopyright": "GPL-3.0-or-later",
        # Homebrew's libraries are built for the macOS of the machine that
        # built them, so the app asks for at least that one
        "LSMinimumSystemVersion": os.environ.get("TIDE_MAC_MIN", "15.0"),
        # voice search (a store plugin) records through ffmpeg
        "NSMicrophoneUsageDescription": "tide listens only while you hold the voice search key.",
    },
)
