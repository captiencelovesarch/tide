"""Windows media controls (tide.smtc), against a stand-in for WinRT.

The fakes below copy the names PyWinRT 4 gives the real classes (checked
against its type stubs on 2026-12-01), so what's tested is tide's side:
what it tells Windows, and what it does when Windows asks. The real SMTC
needs a Windows machine.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_smtc.py
"""
import enum
import os
import sys
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QAbstractListModel, QObject, Signal
from PySide6.QtWidgets import QApplication

from tide import smtc
from tide.player import PlayState
from tide.queue import RepeatMode


@pytest.fixture(autouse=True)
def _app():
    return QApplication.instance() or QApplication(sys.argv[:1])


# ---------- stand-ins for winrt ----------

class Status(enum.IntEnum):
    CLOSED = 0
    CHANGING = 1
    STOPPED = 2
    PLAYING = 3
    PAUSED = 4


class Type(enum.IntEnum):
    UNKNOWN = 0
    MUSIC = 1


class Repeat(enum.IntEnum):
    NONE = 0
    TRACK = 1
    LIST = 2


class Button(enum.IntEnum):
    PLAY = 0
    PAUSE = 1
    STOP = 2
    RECORD = 3
    FAST_FORWARD = 4
    REWIND = 5
    NEXT = 6
    PREVIOUS = 7


class Timeline:
    pass


class Updater:
    def __init__(self):
        self.type = Type.UNKNOWN
        self.music_properties = SimpleNamespace(title="", artist="", album_title="")
        self.thumbnail = None
        self.updates = 0
        self.cleared = 0

    def update(self):
        self.updates += 1

    def clear_all(self):
        self.cleared += 1
        self.music_properties = SimpleNamespace(title="", artist="", album_title="")
        self.thumbnail = None


class Controls:
    EVENTS = ("button_pressed", "playback_position_change_requested",
              "playback_rate_change_requested", "shuffle_enabled_change_requested",
              "auto_repeat_mode_change_requested")

    def __init__(self):
        self.display_updater = Updater()
        self.handlers = {}
        self.removed = []
        self.timelines = []
        for name in self.EVENTS:
            setattr(self, f"add_{name}", self._adder(name))
            setattr(self, f"remove_{name}", self._remover(name))

    def _adder(self, name):
        def add(handler):
            self.handlers[name] = handler
            return f"token-{name}"
        return add

    def _remover(self, name):
        return lambda token: self.removed.append((name, token))

    def update_timeline_properties(self, props):
        self.timelines.append(props)

    def fire(self, name, **args):
        self.handlers[name](self, SimpleNamespace(**args))


class MediaPlayer:
    def __init__(self):
        self.command_manager = SimpleNamespace(is_enabled=True)
        self.system_media_transport_controls = Controls()
        self.closed = False

    def close(self):
        self.closed = True


def _fake_rt():
    return SimpleNamespace(
        Uri=lambda text: ("uri", text),
        MediaPlayer=MediaPlayer,
        Status=Status, Type=Type, Repeat=Repeat, Button=Button, Timeline=Timeline,
        StreamReference=SimpleNamespace(create_from_uri=lambda uri: ("stream", uri)),
    )


# ---------- stand-ins for tide ----------

class Player(QObject):
    state_changed = Signal(object)
    position_changed = Signal(float)
    duration_changed = Signal(float)
    speed_changed = Signal(float)

    def __init__(self):
        super().__init__()
        self.state = PlayState.IDLE
        self.speed = 1.0
        self.calls = []

    def play(self):
        self.calls.append("play")

    def pause(self):
        self.calls.append("pause")

    def stop(self):
        self.calls.append("stop")

    def toggle(self):
        self.calls.append("toggle")

    def seek(self, seconds):
        self.calls.append(("seek", seconds))

    def set_speed(self, rate):
        self.speed = rate
        self.calls.append(("speed", rate))


class Queue(QAbstractListModel):
    current_changed = Signal(object)
    modes_changed = Signal()

    def __init__(self):
        super().__init__()
        self.current = None
        self.shuffle_enabled = False
        self.repeat_mode = RepeatMode.OFF
        self.radio_enabled = False
        self.forward = True
        self.back = False

    def rowCount(self, _parent=None):
        return 0

    def data(self, _index, _role=0):
        return None

    def can_advance(self):
        return self.forward

    def can_go_back(self):
        return self.back

    def set_shuffle(self, on):
        self.shuffle_enabled = on
        self.modes_changed.emit()

    def set_repeat(self, mode):
        self.repeat_mode = mode
        self.modes_changed.emit()


class Window(QObject):
    def __init__(self):
        super().__init__()
        self.calls = []

    def _on_next_clicked(self):
        self.calls.append("next")

    def _on_prev_clicked(self):
        self.calls.append("previous")


def _track(**over):
    base = dict(title="song", artists="one, two", album="record", video_id="abc",
                thumbnail="https://example.com/cover.jpg", source="ytmusic")
    base.update(over)
    return SimpleNamespace(**base)


@pytest.fixture
def started(monkeypatch):
    monkeypatch.setattr(smtc, "_winrt", _fake_rt)
    player, queue, window = Player(), Queue(), Window()
    service = smtc.SmtcService(player, queue, window)
    assert service.start()
    controls = service._controls
    yield SimpleNamespace(service=service, controls=controls, player=player,
                          queue=queue, window=window,
                          media_player=service._media_player)
    service.stop()


# ---------- starting ----------

def test_start_takes_the_controls_over_from_windows(started):
    assert started.media_player.command_manager.is_enabled is False
    assert started.controls.is_enabled is True
    assert set(started.controls.handlers) == set(Controls.EVENTS)


def test_no_winrt_means_no_service(monkeypatch):
    def missing():
        raise ImportError("no winrt")
    monkeypatch.setattr(smtc, "_winrt", missing)
    service = smtc.SmtcService(Player(), Queue(), Window())
    assert service.start() is False
    service.stop()                                  # nothing to undo, no error


def test_a_windows_without_the_media_player_class(monkeypatch):
    rt = _fake_rt()
    rt.MediaPlayer = mock.Mock(side_effect=OSError("class not registered"))
    monkeypatch.setattr(smtc, "_winrt", lambda: rt)
    assert smtc.SmtcService(Player(), Queue(), Window()).start() is False


def test_nothing_playing_shows_nothing(started):
    c = started.controls
    assert c.playback_status == Status.CLOSED
    assert c.is_play_enabled is False and c.is_pause_enabled is False
    assert c.display_updater.cleared >= 1


# ---------- what tide tells windows ----------

def test_a_new_song_is_shown(started):
    started.queue.current = _track()
    started.queue.current_changed.emit(started.queue.current)
    u = started.controls.display_updater
    assert u.type == Type.MUSIC
    assert (u.music_properties.title, u.music_properties.artist,
            u.music_properties.album_title) == ("song", "one, two", "record")
    assert u.thumbnail == ("stream", ("uri", "https://example.com/cover.jpg"))
    assert u.updates >= 1
    assert started.controls.is_play_enabled is True


def test_a_song_with_no_cover_or_album(started):
    started.queue.current_changed.emit(_track(thumbnail="", album=None, artists=None))
    u = started.controls.display_updater
    assert u.thumbnail is None
    assert u.music_properties.album_title == "" and u.music_properties.artist == ""


def test_tides_own_cover_names_go_as_the_cached_file(started, tmp_path, monkeypatch):
    from tide.ui import art_cache
    ref = "tide-art:local-1"
    track = _track(thumbnail=ref)
    monkeypatch.setattr(art_cache, "disk_file", lambda _url: None)
    started.queue.current_changed.emit(track)
    assert started.controls.display_updater.thumbnail is None
    # the cover lands on disk a moment later
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"x")
    monkeypatch.setattr(art_cache, "disk_file", lambda _url: cover)
    started.service._on_art_loaded(ref, None)
    kind, (_, address) = started.controls.display_updater.thumbnail
    assert kind == "stream" and address.startswith("file:") and address.endswith("cover.jpg")


def test_play_state_follows_the_player(started):
    started.queue.current_changed.emit(_track())
    for state, want in ((PlayState.PLAYING, Status.PLAYING), (PlayState.PAUSED, Status.PAUSED),
                        (PlayState.LOADING, Status.PLAYING), (PlayState.IDLE, Status.STOPPED)):
        started.player.state_changed.emit(state)
        assert started.controls.playback_status == want


def test_the_timeline_carries_length_and_position(started):
    started.queue.current_changed.emit(_track())
    started.player.duration_changed.emit(200.0)
    last = started.controls.timelines[-1]
    assert last.end_time == timedelta(seconds=200) == last.max_seek_time
    assert last.start_time == timedelta(0) == last.min_seek_time
    assert last.position == timedelta(0)


def test_steady_playback_sends_the_position_now_and_then(started):
    started.queue.current_changed.emit(_track())
    started.player.duration_changed.emit(200.0)
    started.player.state_changed.emit(PlayState.PLAYING)
    clock = [1000.0]
    with mock.patch.object(smtc.time, "monotonic", lambda: clock[0]):
        started.service._send_timeline()
        before = len(started.controls.timelines)
        for tick in range(1, 20):                   # 4 s of quarter-second ticks
            clock[0] = 1000.0 + tick * 0.25
            started.player.position_changed.emit(tick * 0.25)
        assert len(started.controls.timelines) == before
        clock[0] = 1005.5
        started.player.position_changed.emit(5.5)
        assert len(started.controls.timelines) == before + 1
        assert started.controls.timelines[-1].position == timedelta(seconds=5.5)


def test_a_seek_inside_tide_is_sent_at_once(started):
    started.queue.current_changed.emit(_track())
    started.player.duration_changed.emit(200.0)
    started.player.state_changed.emit(PlayState.PLAYING)
    clock = [50.0]
    with mock.patch.object(smtc.time, "monotonic", lambda: clock[0]):
        started.service._send_timeline()
        before = len(started.controls.timelines)
        clock[0] = 50.2
        started.player.position_changed.emit(90.0)  # dragged the seek bar
    assert len(started.controls.timelines) == before + 1
    assert started.controls.timelines[-1].position == timedelta(seconds=90)


def test_speed_shuffle_and_repeat_are_mirrored(started):
    started.player.speed_changed.emit(1.25)
    assert started.controls.playback_rate == 1.25
    started.queue.set_shuffle(True)
    assert started.controls.shuffle_enabled is True
    for mode, want in ((RepeatMode.ALL, Repeat.LIST), (RepeatMode.ONE, Repeat.TRACK),
                       (RepeatMode.OFF, Repeat.NONE)):
        started.queue.set_repeat(mode)
        assert started.controls.auto_repeat_mode == want


def test_next_and_previous_follow_the_queue(started):
    started.queue.current_changed.emit(_track())
    assert started.controls.is_next_enabled is True
    assert started.controls.is_previous_enabled is False
    started.queue.forward, started.queue.back = False, True
    started.queue.modelReset.emit()
    assert started.controls.is_next_enabled is False
    assert started.controls.is_previous_enabled is True
    started.queue.radio_enabled = True              # radio always has a next
    started.queue.modelReset.emit()
    assert started.controls.is_next_enabled is True


# ---------- what windows asks of tide ----------

def test_the_buttons(started):
    for button in (Button.PLAY, Button.PAUSE, Button.STOP, Button.NEXT, Button.PREVIOUS,
                   Button.RECORD):
        started.controls.fire("button_pressed", button=button)
    assert started.player.calls == ["play", "pause", "stop"]
    assert started.window.calls == ["next", "previous"]


def test_dragging_the_overlays_progress_bar_seeks(started):
    started.queue.current_changed.emit(_track())
    started.player.duration_changed.emit(200.0)
    started.controls.fire("playback_position_change_requested",
                          requested_playback_position=timedelta(seconds=42.5))
    assert ("seek", 42.5) in started.player.calls
    assert started.controls.timelines[-1].position == timedelta(seconds=42.5)


def test_a_seek_with_nothing_loaded_is_ignored(started):
    started.controls.fire("playback_position_change_requested",
                          requested_playback_position=timedelta(seconds=10))
    assert started.player.calls == []


def test_a_speed_request_is_clamped_and_zero_pauses(started):
    started.controls.fire("playback_rate_change_requested", requested_playback_rate=99.0)
    assert started.player.calls[-1] == ("speed", smtc.SPEED_MAX)
    assert started.controls.playback_rate == smtc.SPEED_MAX
    started.controls.fire("playback_rate_change_requested", requested_playback_rate=0.0)
    assert started.player.calls[-1] == "pause"


def test_a_speed_request_goes_through_the_speed_button(started):
    button = mock.Mock()
    started.window.speed_btn = button
    started.controls.fire("playback_rate_change_requested", requested_playback_rate=1.5)
    button.set_speed.assert_called_once_with(1.5)
    assert ("speed", 1.5) not in started.player.calls


def test_shuffle_and_repeat_requests(started):
    started.controls.fire("shuffle_enabled_change_requested", requested_shuffle_enabled=True)
    assert started.queue.shuffle_enabled is True
    started.controls.fire("auto_repeat_mode_change_requested",
                          requested_auto_repeat_mode=Repeat.TRACK)
    assert started.queue.repeat_mode == RepeatMode.ONE
    started.controls.fire("auto_repeat_mode_change_requested",
                          requested_auto_repeat_mode=Repeat.LIST)
    assert started.queue.repeat_mode == RepeatMode.ALL


# ---------- stopping, and a broken smtc ----------

def test_stop_lets_go_of_everything(monkeypatch):
    monkeypatch.setattr(smtc, "_winrt", _fake_rt)
    service = smtc.SmtcService(Player(), Queue(), Window())
    service.start()
    controls, media_player = service._controls, service._media_player
    service.stop()
    assert {name for name, _token in controls.removed} == set(Controls.EVENTS)
    assert controls.is_enabled is False and media_player.closed
    service.stop()                                  # twice is fine


def test_a_dead_smtc_never_reaches_playback(started):
    class Broken:
        def __getattr__(self, name):
            raise OSError("the object has been closed")

        def __setattr__(self, name, value):
            raise OSError("the object has been closed")

    started.service._controls = Broken()
    started.queue.current_changed.emit(_track())
    started.player.state_changed.emit(PlayState.PLAYING)
    started.player.duration_changed.emit(100.0)
    started.player.position_changed.emit(50.0)
    started.queue.set_shuffle(True)
    started.service._controls = started.controls    # so the fixture can stop it


# ---------- the hotkey fallback ----------

def test_media_keys_register_as_hotkeys():
    user32 = mock.Mock()
    user32.RegisterHotKey.return_value = 1
    player, window = Player(), Window()
    keys = smtc.MediaKeyHotkeys(player, window, user32=user32)
    assert keys.start()
    registered = {call.args[3]: call.args[1] for call in user32.RegisterHotKey.call_args_list}
    assert set(registered) == {0xB3, 0xB0, 0xB1, 0xB2}
    assert keys.handle(registered[0xB3]) and player.calls == ["toggle"]
    assert keys.handle(registered[0xB0]) and keys.handle(registered[0xB1])
    assert window.calls == ["next", "previous"]
    assert keys.handle(registered[0xB2]) and player.calls[-1] == "stop"
    assert keys.handle(12345) is False
    keys.stop()
    assert user32.UnregisterHotKey.call_count == 4


def test_a_key_someone_else_holds_is_skipped():
    user32 = mock.Mock()
    user32.RegisterHotKey.side_effect = lambda _hwnd, _id, _mods, vk: 0 if vk == 0xB3 else 1
    keys = smtc.MediaKeyHotkeys(Player(), Window(), user32=user32)
    assert keys.start()
    assert "play_pause" not in keys._ids.values() and len(keys._ids) == 3
    keys.stop()


def test_no_keys_at_all_is_a_failed_start():
    user32 = mock.Mock()
    user32.RegisterHotKey.return_value = 0
    assert smtc.MediaKeyHotkeys(Player(), Window(), user32=user32).start() is False


def test_other_messages_pass_through_the_filter():
    user32 = mock.Mock()
    user32.RegisterHotKey.return_value = 1
    keys = smtc.MediaKeyHotkeys(Player(), Window(), user32=user32)
    keys.start()
    handled, _result = keys.nativeEventFilter(b"xcb_generic_event_t", 0)
    assert handled is False
    keys.stop()


def test_smtc_first_then_hotkeys_then_nothing(monkeypatch):
    monkeypatch.setattr(smtc, "_winrt", _fake_rt)
    window = Window()
    got = smtc.start_media_controls(Player(), Queue(), window)
    assert isinstance(got, smtc.SmtcService)
    got.stop()

    def missing():
        raise ImportError
    monkeypatch.setattr(smtc, "_winrt", missing)
    monkeypatch.setattr(smtc.MediaKeyHotkeys, "start", lambda self: True)
    assert isinstance(smtc.start_media_controls(Player(), Queue(), window), smtc.MediaKeyHotkeys)
    monkeypatch.setattr(smtc.MediaKeyHotkeys, "start", lambda self: False)
    assert smtc.start_media_controls(Player(), Queue(), window) is None
