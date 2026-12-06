"""Mac media controls (tide.mac_media), against a stand-in for pyobjc's
MediaPlayer framework. What's tested is tide's side: what it tells
Now Playing and what it does when a remote command arrives. The real
framework needs a Mac; the build's self test calls it once there.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_mac_media.py
"""
import os
import sys
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication

from tide import mac_media
from tide.player import PlayState
from tide.queue import RepeatMode

sys.path.insert(0, os.path.dirname(__file__))
from test_smtc import Player, Queue, Window, _track  # noqa: E402


@pytest.fixture(autouse=True)
def _app():
    return QApplication.instance() or QApplication(sys.argv[:1])


class Command:
    def __init__(self):
        self.enabled = False
        self.handlers = []
        self.removed = []
        self.shuffle = self.repeat = None

    def setEnabled_(self, on):
        self.enabled = on

    def addTargetWithHandler_(self, handler):
        self.handlers.append(handler)
        return f"target-{len(self.handlers)}"

    def removeTarget_(self, target):
        self.removed.append(target)

    def setCurrentShuffleType_(self, kind):
        self.shuffle = kind

    def setCurrentRepeatType_(self, kind):
        self.repeat = kind

    def fire(self, **event):
        return self.handlers[-1](SimpleNamespace(**{k: (lambda v=v: v) for k, v in event.items()}))


NAMES = ("togglePlayPauseCommand", "playCommand", "pauseCommand", "stopCommand",
         "nextTrackCommand", "previousTrackCommand", "changePlaybackPositionCommand",
         "changeShuffleModeCommand", "changeRepeatModeCommand")


class Remote:
    def __init__(self):
        self.commands = {name: Command() for name in NAMES}
        for name, command in self.commands.items():
            setattr(self, name, lambda c=command: c)


class Info:
    def __init__(self):
        self.info = "unset"
        self.state = None

    def setNowPlayingInfo_(self, info):
        self.info = info

    def setPlaybackState_(self, state):
        self.state = state


def _fake_framework():
    mp = SimpleNamespace(**{name: name for name in (
        "MPMediaItemPropertyTitle", "MPMediaItemPropertyArtist", "MPMediaItemPropertyAlbumTitle",
        "MPMediaItemPropertyPlaybackDuration", "MPMediaItemPropertyArtwork",
        "MPNowPlayingInfoPropertyMediaType", "MPNowPlayingInfoPropertyElapsedPlaybackTime",
        "MPNowPlayingInfoPropertyPlaybackRate", "MPNowPlayingInfoPropertyDefaultPlaybackRate")})
    return SimpleNamespace(mp=mp, info=Info(), remote=Remote())


@pytest.fixture
def started(monkeypatch):
    fw = _fake_framework()
    monkeypatch.setattr(mac_media, "_framework", lambda: fw)
    player, queue, window = Player(), Queue(), Window()
    service = mac_media.MacMediaService(player, queue, window)
    # covers would go to the art cache and the network
    monkeypatch.setattr(service, "_request_art", lambda: None)
    assert service.start()
    yield SimpleNamespace(service=service, fw=fw, player=player, queue=queue, window=window,
                          cmd=fw.remote.commands)
    service.stop()


def test_start_registers_every_command(started):
    for name in NAMES:
        assert started.cmd[name].handlers, name
        assert started.cmd[name].enabled or name in ("nextTrackCommand", "previousTrackCommand")


def test_no_framework_means_no_service(monkeypatch):
    def missing():
        raise ImportError("no MediaPlayer")
    monkeypatch.setattr(mac_media, "_framework", missing)
    assert mac_media.start_media_controls(Player(), Queue(), Window()) is None


def test_a_song_shows_in_now_playing(started):
    started.queue.current = _track()
    started.queue.current_changed.emit(started.queue.current)
    started.player.duration_changed.emit(200.0)
    started.player.state = PlayState.PLAYING
    started.player.state_changed.emit(PlayState.PLAYING)
    info = started.fw.info.info
    assert info["MPMediaItemPropertyTitle"] == "song"
    assert info["MPMediaItemPropertyArtist"] == "one, two"
    assert info["MPMediaItemPropertyAlbumTitle"] == "record"
    assert info["MPMediaItemPropertyPlaybackDuration"] == 200.0
    assert info["MPNowPlayingInfoPropertyPlaybackRate"] == 1.0
    assert started.fw.info.state == mac_media._PLAYING


def test_paused_stops_the_clock(started):
    started.queue.current_changed.emit(_track())
    started.player.state_changed.emit(PlayState.PAUSED)
    assert started.fw.info.state == mac_media._PAUSED
    assert started.fw.info.info["MPNowPlayingInfoPropertyPlaybackRate"] == 0.0


def test_keys_and_buttons_reach_the_player(started):
    started.cmd["togglePlayPauseCommand"].fire()
    started.cmd["playCommand"].fire()
    started.cmd["pauseCommand"].fire()
    started.cmd["stopCommand"].fire()
    assert started.player.calls == ["toggle", "play", "pause", "stop"]
    started.cmd["nextTrackCommand"].fire()
    started.cmd["previousTrackCommand"].fire()
    assert started.window.calls == ["next", "previous"]


def test_handlers_say_success(started):
    assert started.cmd["playCommand"].fire() == mac_media._SUCCESS


def test_seek_from_control_center(started):
    started.queue.current_changed.emit(_track())
    started.cmd["changePlaybackPositionCommand"].fire(positionTime=42.5)
    assert ("seek", 42.5) in started.player.calls
    assert started.fw.info.info["MPNowPlayingInfoPropertyElapsedPlaybackTime"] == 42.5


def test_shuffle_and_repeat_both_ways(started):
    started.cmd["changeShuffleModeCommand"].fire(shuffleType=1)
    assert started.queue.shuffle_enabled is True
    assert started.cmd["changeShuffleModeCommand"].shuffle == 1
    started.cmd["changeRepeatModeCommand"].fire(repeatType=mac_media._REPEAT_ONE)
    assert started.queue.repeat_mode == RepeatMode.ONE
    assert started.cmd["changeRepeatModeCommand"].repeat == mac_media._REPEAT_ONE


def test_previous_follows_the_queue(started):
    started.queue.back = False
    started.queue.current_changed.emit(_track())
    assert started.cmd["previousTrackCommand"].enabled is False
    started.queue.back = True
    started.queue.modelReset.emit()
    assert started.cmd["previousTrackCommand"].enabled is True


def test_stop_clears_now_playing(started):
    started.queue.current_changed.emit(_track())
    started.service.stop()
    assert started.fw.info.info is None
    assert started.fw.info.state == mac_media._STOPPED
    assert all(c.removed for c in started.cmd.values())
