"""The small Windows stand-ins for Linux-only pieces, run on Linux with the
platform flag patched and the Windows calls faked: UI sounds, keeping the
screen on in fullscreen, the store's "is it installed / running" checks,
the second launch raising the first, the halo's input mask.

design/windows-port.md has the full parity table these belong to.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_windows_parity.py
"""
import os
import sys
import types
import wave
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QWidget

from tide import config, instance, store, ui_sounds


@pytest.fixture(autouse=True)
def _app():
    return QApplication.instance() or QApplication(sys.argv[:1])


# ---------- ui sounds ----------

def _wav(path: Path, samples: np.ndarray, width: int = 2) -> None:
    with wave.open(str(path), "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(width)
        f.setframerate(44100)
        f.writeframes(samples.tobytes())


@pytest.fixture
def winsound(monkeypatch):
    fake = types.ModuleType("winsound")
    fake.SND_FILENAME, fake.SND_ASYNC, fake.SND_NODEFAULT = 0x20000, 0x1, 0x2
    fake.played = []
    fake.PlaySound = lambda path, flags: fake.played.append((path, flags))
    monkeypatch.setitem(sys.modules, "winsound", fake)
    monkeypatch.setattr(sys, "platform", "win32")
    return fake


def _player(tmp_path, winsound, loud=20000):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    _wav(sounds / "nav.wav", np.full(1000, loud, "<i2"))
    player = ui_sounds.UiSoundPlayer(sounds_dir=sounds)
    player.set_enabled(True)
    return player, sounds


def test_windows_plays_through_winsound_without_a_child_process(tmp_path, winsound):
    player, _sounds = _player(tmp_path, winsound)
    with mock.patch.object(ui_sounds.subprocess, "Popen") as popen:
        player.play("nav")
    popen.assert_not_called()
    (path, flags), = winsound.played
    assert flags == winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT
    assert Path(path).is_file()


def test_the_click_is_as_quiet_as_on_linux(tmp_path, winsound):
    player, sounds = _player(tmp_path, winsound, loud=20000)
    player.play("nav")
    played = Path(winsound.played[0][0])
    assert played != sounds / "nav.wav"
    assert str(played).startswith(str(config.CACHE_DIR))
    with wave.open(str(played), "rb") as f:
        data = np.frombuffer(f.readframes(f.getnframes()), "<i2")
    assert len(data) == 1000
    assert abs(int(data[0]) - round(20000 * ui_sounds.DEFAULT_VOLUME)) <= 1


def test_the_quiet_copy_is_made_once_and_follows_the_volume(tmp_path, winsound):
    player, _sounds = _player(tmp_path, winsound)
    player.play("nav")
    player.play("nav")
    assert winsound.played[0][0] == winsound.played[1][0]
    player.set_volume(0.5)
    player.play("nav")
    assert winsound.played[2][0] != winsound.played[0][0]
    with wave.open(winsound.played[2][0], "rb") as f:
        assert abs(int(np.frombuffer(f.readframes(1), "<i2")[0]) - 10000) <= 1


def test_a_wav_it_cannot_scale_still_plays(tmp_path, winsound):
    sounds = tmp_path / "s"
    sounds.mkdir()
    _wav(sounds / "nav.wav", np.full(100, 100, np.uint8), width=1)   # 8-bit
    player = ui_sounds.UiSoundPlayer(sounds_dir=sounds)
    player.set_enabled(True)
    player.play("nav")
    assert winsound.played[0][0] == str(sounds / "nav.wav")


def test_muted_and_switched_off_stay_silent_on_windows(tmp_path, winsound):
    player, _sounds = _player(tmp_path, winsound)
    player.set_muted(True)
    player.play("nav")
    player.set_muted(False)
    player.set_enabled(False)
    player.play("nav")
    player.set_enabled(True)
    player.play("no_such_key")
    assert winsound.played == []


def test_a_failing_playsound_is_swallowed(tmp_path, winsound):
    player, _sounds = _player(tmp_path, winsound)
    winsound.PlaySound = mock.Mock(side_effect=RuntimeError("no sound device"))
    player.play("nav")                              # must not raise


def test_linux_still_spawns_its_player(tmp_path):
    sounds = tmp_path / "sounds"
    sounds.mkdir()
    _wav(sounds / "nav.wav", np.zeros(10, "<i2"))
    with mock.patch.object(ui_sounds.shutil, "which",
                           lambda name: "/usr/bin/pw-play" if name == "pw-play" else None):
        player = ui_sounds.UiSoundPlayer(sounds_dir=sounds)
    player.set_enabled(True)
    with mock.patch.object(ui_sounds.subprocess, "Popen") as popen:
        player.play("nav")
    assert popen.call_args[0][0][0] == "/usr/bin/pw-play"


# ---------- keeping the screen on in fullscreen ----------

def test_fullscreen_holds_the_display_on_windows(monkeypatch):
    import ctypes

    from tide.ui.fullscreen import _IdleInhibitor
    calls = []
    kernel32 = mock.Mock()
    kernel32.SetThreadExecutionState = mock.Mock(side_effect=lambda flags: calls.append(flags) or 1)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False)
    hold = _IdleInhibitor()
    hold.set_active(True)
    assert hold.active and calls == [0x80000002]    # continuous + display required
    hold.set_active(True)                           # already held: no second call
    assert len(calls) == 1
    hold.set_active(False)
    assert not hold.active and calls[-1] == 0x80000000


def test_a_refused_hold_is_not_counted_as_held(monkeypatch):
    import ctypes

    from tide.ui.fullscreen import _IdleInhibitor
    kernel32 = mock.Mock()
    kernel32.SetThreadExecutionState = mock.Mock(return_value=0)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(kernel32=kernel32), raising=False)
    hold = _IdleInhibitor()
    hold.set_active(True)
    assert not hold.active


def test_no_windll_is_not_an_error(monkeypatch):
    import ctypes

    from tide.ui.fullscreen import _IdleInhibitor
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delattr(ctypes, "windll", raising=False)
    hold = _IdleInhibitor()
    hold.set_active(True)
    assert not hold.active


# ---------- the store's checks ----------

def test_a_process_check_reads_the_windows_process_list(monkeypatch):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setattr(store, "_windows_process_names", lambda: {"openrgb", "explorer"})
    assert store._process_running("OpenRGB")
    assert not store._process_running("discord")
    assert store.check_need(store.Need(what="x", check="process:openrgb")) is True


def test_a_broken_process_list_reads_as_not_running(monkeypatch):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setattr(store, "_windows_process_names", mock.Mock(side_effect=OSError))
    assert store._process_running("anything") is False


def test_steamvr_is_found_by_the_file_it_leaves(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("ProgramFiles", raising=False)
    assert not store._steamvr_installed()
    (tmp_path / "openvr").mkdir()
    (tmp_path / "openvr" / "openvrpaths.vrpath").write_text("{}")
    assert store._steamvr_installed()


def test_steamvr_in_the_default_steam_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86"))
    (tmp_path / "pf86" / "Steam" / "steamapps" / "common" / "SteamVR").mkdir(parents=True)
    assert store._steamvr_installed()


def test_openrgb_installed_off_path(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setattr(store.shutil, "which", lambda _name: None)
    monkeypatch.setattr(store, "_windows_process_names", lambda: set())
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert not store._openrgb_installed()
    (tmp_path / "OpenRGB").mkdir()
    (tmp_path / "OpenRGB" / "OpenRGB.exe").write_bytes(b"")
    assert store._openrgb_installed()


def test_a_running_openrgb_counts_wherever_it_lives(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setattr(store.shutil, "which", lambda _name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setattr(store, "_windows_process_names", lambda: {"openrgb"})
    assert store._openrgb_installed()


def test_linux_checks_are_unchanged(monkeypatch):
    monkeypatch.setattr(store, "_WINDOWS", False)
    monkeypatch.setattr(store.shutil, "which", lambda name: "/usr/bin/openrgb")
    assert store._openrgb_installed()
    monkeypatch.setattr(store.shutil, "which", lambda name: None)
    assert not store._openrgb_installed()


# ---------- the second launch raising the first ----------

def test_a_second_launch_lets_the_first_take_the_foreground(monkeypatch):
    import ctypes
    user32 = mock.Mock()
    monkeypatch.setattr(instance.os, "name", "nt")
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=user32), raising=False)
    instance._allow_raise()
    user32.AllowSetForegroundWindow.assert_called_once_with(-1)


def test_allow_raise_is_nothing_on_linux():
    import ctypes
    with mock.patch.object(ctypes, "windll", create=True) as windll:
        instance._allow_raise()
    windll.user32.AllowSetForegroundWindow.assert_not_called()


# ---------- the halo's input mask ----------

class _Bg:
    on_frame = None


def _halo(monkeypatch, platform):
    from tide.ui import halo
    monkeypatch.setattr(halo.sys, "platform", platform)
    host = QWidget()
    host.resize(400, 300)
    handle = mock.Mock()
    monkeypatch.setattr(host, "windowHandle", lambda: handle)
    glow = halo.HaloGlow(host, _Bg(), lambda: QRect(50, 50, 300, 200), lambda _px: None)
    return glow, handle


def test_windows_gets_no_mask_so_the_glow_is_not_cut_off(monkeypatch):
    glow, handle = _halo(monkeypatch, "win32")
    glow._set_input(QRect(50, 50, 300, 200))
    glow._set_input(None)
    handle.setMask.assert_not_called()


def test_linux_keeps_its_input_mask(monkeypatch):
    glow, handle = _halo(monkeypatch, "linux")
    glow._set_input(QRect(50, 50, 300, 200))
    assert handle.setMask.call_count == 1


# ---------- the halo's heat ----------

def _painted(glow, pulse, heat):
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QColor, QImage, QRegion
    glow._margin, glow._pulse, glow._heat = 50, pulse, heat
    glow._color = glow._from = QColor("#3060c0")
    glow._blend = 1.0
    glow.setGeometry(glow._host.rect())
    img = QImage(400, 300, QImage.Format_ARGB32_Premultiplied)
    img.fill(QColor("#000000"))
    glow.render(img, QPoint(), QRegion(), QWidget.RenderFlag(0))
    return img


def test_a_hot_halo_has_a_white_core_and_the_same_fringe(monkeypatch):
    glow, _handle = _halo(monkeypatch, "linux")
    cold, hot = _painted(glow, 0.6, 0.0), _painted(glow, 0.6, 1.0)
    edge = (200, 48)                  # just above the card: the core
    assert hot.pixelColor(*edge).red() > cold.pixelColor(*edge).red() + 60
    assert hot.pixelColor(*edge).blue() >= cold.pixelColor(*edge).blue()
    fringe = (200, 12)                # far out: still the glow's own colour
    assert abs(hot.pixelColor(*fringe).red() - cold.pixelColor(*fringe).red()) <= 6


def test_the_halo_repaints_when_the_heat_moves(monkeypatch):
    glow, _handle = _halo(monkeypatch, "linux")
    glow._margin = 50
    level = [0.0]
    glow._bg.heat = lambda: level[0]
    seen = []
    monkeypatch.setattr(glow, "update", lambda *a: seen.append(a))
    glow._on_bg_frame(0.0)
    assert seen == []
    level[0] = 0.4
    glow._on_bg_frame(0.0)
    assert len(seen) == 1 and glow._heat == 0.4
    level[0] = 0.0
    glow._on_bg_frame(0.0)
    assert len(seen) == 2 and glow._heat == 0.0


# ---------- the windows launcher (windows/launch.py) ----------

def _launcher():
    import importlib.util
    path = Path(__file__).resolve().parent.parent / "windows" / "launch.py"
    spec = importlib.util.spec_from_file_location("tide_windows_launch", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_old_pythons_get_the_fine_clock(monkeypatch):
    import time
    launch = _launcher()
    monkeypatch.setattr(time, "monotonic", time.monotonic)        # restored after
    monkeypatch.setattr(time, "monotonic_ns", time.monotonic_ns)
    monkeypatch.setattr(sys, "version_info", (3, 12, 7, "final", 0))
    launch._fine_clock()
    assert time.monotonic is time.perf_counter
    assert time.monotonic_ns is time.perf_counter_ns


def test_python_3_13_keeps_its_own_clock(monkeypatch):
    import time
    launch = _launcher()
    before = time.monotonic
    monkeypatch.setattr(sys, "version_info", (3, 13, 0, "final", 0))
    launch._fine_clock()
    assert time.monotonic is before


def test_the_capture_child_keeps_stdout_for_audio(monkeypatch, tmp_path):
    from tide import wasapi_capture
    launch = _launcher()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["tide.exe", "--capture", "list"])
    stdout = sys.stdout
    monkeypatch.setattr(sys, "stderr", sys.stderr)                # restored after
    seen = {}

    def child(argv):
        seen["argv"] = argv
        seen["stdout"] = sys.stdout
        seen["stderr"] = sys.stderr
        return 7

    monkeypatch.setattr(wasapi_capture, "child_main", child)
    redirect = mock.Mock()
    monkeypatch.setattr(launch, "_redirect_output", redirect)
    assert launch.main() == 7
    assert seen["argv"] == ["list"]
    assert seen["stdout"] is stdout                 # not pointed at a log
    redirect.assert_not_called()
    assert (tmp_path / "tide" / "cache" / "capture.log").is_file()
    seen["stderr"].close()
