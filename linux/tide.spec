# PyInstaller spec for the Linux bundles (AppImage, .deb, .rpm, tarball).
# From the repo root:
#   pyinstaller --noconfirm --distpath build/linux/dist --workpath build/linux/work linux/tide.spec
# Expects build/linux/bin (fetch-bin.sh) and build/linux/signin (stage-signin.sh).
# libmpv comes from the build machine: TIDE_LIBMPV, or the first libmpv.so*
# the system's linker knows.
import ctypes.util
import os
import re
from pathlib import Path

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_dynamic_libs,
    collect_submodules,
    copy_metadata,
)

ROOT = Path(SPECPATH).parent
BIN = ROOT / "build" / "linux" / "bin"
SIGNIN = ROOT / "build" / "linux" / "signin"


def _libmpv() -> str:
    path = os.environ.get("TIDE_LIBMPV")
    if path:
        return path
    name = ctypes.util.find_library("mpv")
    for d in ("/usr/lib/x86_64-linux-gnu", "/usr/lib64", "/usr/lib", "/usr/lib/aarch64-linux-gnu"):
        if name and Path(d, name).exists():
            return str(Path(d, name))
    raise SystemExit("no libmpv on this machine: install libmpv-dev or set TIDE_LIBMPV")


# themes/layouts/fonts are read next to the modules, so the whole package
# ships as files on disk instead of inside the archive (see windows/tide.spec)
hidden = collect_submodules("tide")
hidden += collect_submodules("yt_dlp")  # extractors load lazily
hidden += ["watchdog.observers", "yaml", "secretstorage", "jeepney"]
# store plugins load at runtime and can only use what is in the bundle
# (the same list as windows/tide.spec)
hidden += [
    "asyncio", "atexit", "base64", "bisect", "colorsys", "ctypes", "hashlib",
    "http.server", "importlib.resources", "inspect", "logging", "platform",
    "queue", "select", "socket", "sqlite3", "struct", "textwrap",
    "unicodedata", "urllib.parse", "urllib.request", "uuid", "weakref",
    "PySide6.QtOpenGL", "PySide6.QtDBus", "PySide6.QtSvg", "PySide6.QtNetwork",
]
hidden += collect_submodules("mutagen")
hidden += ["onnxruntime", "openvr"]

datas = collect_data_files("tide")
datas += collect_data_files("ytmusicapi")
datas += collect_data_files("yt_dlp_ejs")
datas += copy_metadata("tide") + copy_metadata("yt-dlp") + copy_metadata("ytmusicapi")
datas += [(str(ROOT / "assets" / "icon-256.png"), "tide/assets")]
# the sign-in window: this file and pywebview, run on the system's python
# (tide.signin_window explains why)
datas += [(str(p), "signin/" + str(p.parent.relative_to(SIGNIN)))
          for p in SIGNIN.rglob("*") if p.is_file() and "__pycache__" not in p.parts]

binaries = [(str(p), "bin") for p in BIN.iterdir() if p.is_file()]
binaries += [(_libmpv(), ".")]
binaries += collect_dynamic_libs("openvr")

a = Analysis(
    [str(ROOT / "linux" / "launch.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "webview",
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

# Libraries every desktop has and that have to match the system they run
# on: the graphics driver's, the display server's, fonts, sound servers'
# clients, glib. Bundled from the build machine they break on newer
# systems (the AppImage project's excludelist is the reference).
SYSTEM = re.compile(
    r"^(libGL|libEGL|libGLX|libGLdispatch|libOpenGL|libGLES|libgbm|libdrm|libvulkan|"
    r"libwayland-|libX11\.|libX11-xcb|libxcb\.so|libXau|libXdmcp|libxkbcommon|libxshmfence|"
    r"libfontconfig|libfreetype|libharfbuzz|libexpat|libz\.so|libasound|"
    r"libglib-2|libgobject-2|libgio-2|libgmodule-2|libdbus-1|libsystemd|"
    r"libgcc_s|libstdc\+\+|libnvidia|libcuda|libgtk-3|libgdk-3|libatk|libatspi|"
    # and what those system libraries themselves link: a bundled copy from
    # ubuntu 22.04 would be found first and be too old for a newer system's
    # glib, freetype or systemd (fedora 43: libmount `MOUNT_2_40' not found)
    # (libbz2, liblz4 and libbsd stay in: fedora names bz2 differently, and
    # a minimal arch or opensuse has no lz4 or libbsd at all)
    r"libmount|libblkid|libuuid|libselinux|libsepol|libpcre|libffi|libbrotli|libpng16|"
    r"libgraphite2|liblzma|libzstd|libcap\.|libgcrypt|libgpg-error)")
# Everything else libmpv pulls in (cairo, pango, jack, the X11 extensions...)
# rides along: a first try left those to the system too, and libmpv
# wouldn't load on debian, ubuntu, arch or opensuse.


def _drop_system(toc):
    kept = []
    for entry in toc:
        name = Path(entry[0]).name
        # Qt's own libraries are named libQt6* and stay; so do PySide's
        if SYSTEM.match(name) and "PySide6" not in entry[1]:
            continue
        kept.append(entry)
    return kept


a.binaries = _drop_system(a.binaries)
# Qt plugins nobody needs here (and whose system libraries we don't carry)
a.binaries = [e for e in a.binaries if not re.search(
    r"PySide6/Qt/(plugins/(sqldrivers|designer|multimedia|webview|qmltooling|"
    r"sensors|position|geoservices|canbus|texttospeech|scenegraph|platformthemes/libqgtk3|platforminputcontexts/libqtvirtualkeyboard)|"
    r"lib/libQt6(VirtualKeyboard|WebEngine|Pdf|"
    r"Quick3D|3D|Designer|Charts|DataVisualization|Graphs|Multimedia|Location|Qml|Quick))",
    e[0])]
a.datas = [e for e in a.datas if not re.search(
    r"PySide6/Qt/(resources/qtwebengine|translations/qtwebengine|libexec/QtWebEngine|qml/)",
    e[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [("X utf8", None, "OPTION")],
    exclude_binaries=True,
    name="tide",
    console=True,
    strip=False,
    upx=False,
)

coll = COLLECT(exe, a.binaries, a.datas, name="tide", upx=False, strip=False)
