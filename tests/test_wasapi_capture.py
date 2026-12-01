"""The Windows capture child (tide.wasapi_capture) and how the feed uses it.

What runs here is the portable half: format parsing, the converter, the
argument handling, and audio_capture's Windows branches with the platform
flag patched on. The WASAPI calls themselves need Windows (or wine, where
the device list, device loopback, the microphone and the async activation
path were run by hand on 2026-12-01).
"""
import json
import struct
import sys
from unittest import mock

import numpy as np
import pytest

from tide import audio_capture, wasapi_capture as wc


# ---------- wave formats ----------

def test_plain_formats_round_trip():
    assert wc.parse_wave_format(wc.wave_format(44100, 2, "f32")) == (44100, 2, "f32")
    assert wc.parse_wave_format(wc.wave_format(48000, 1, "s16")) == (48000, 1, "s16")


def test_extensible_format_reads_its_subformat():
    raw = wc.wave_format(48000, 2, "f32", extensible=True)
    assert len(raw) == 40
    assert struct.unpack_from("<H", raw, 0)[0] == 0xFFFE
    assert struct.unpack_from("<H", raw, 16)[0] == 22       # cbSize
    assert wc.parse_wave_format(raw) == (48000, 2, "f32")
    assert wc.parse_wave_format(wc.wave_format(44100, 2, "s16", True)) == (44100, 2, "s16")


def test_a_shared_mode_mix_format_with_six_channels():
    # what a 5.1 device reports: extensible, float, six channels
    sub = wc.uuid.UUID("00000003-0000-0010-8000-00aa00389b71").bytes_le
    raw = struct.pack("<HHIIHHHHI", 0xFFFE, 6, 48000, 48000 * 24, 24, 32, 22, 32, 0x3F) + sub
    assert wc.parse_wave_format(raw) == (48000, 6, "f32")


@pytest.mark.parametrize("raw", [
    b"",
    b"\x00" * 10,
    struct.pack("<HHIIHHH", 1, 2, 44100, 0, 2, 8, 0),          # 8-bit pcm
    struct.pack("<HHIIHHH", 1, 0, 44100, 0, 4, 16, 0),         # no channels
    struct.pack("<HHIIHHH", 0xFFFE, 2, 44100, 0, 8, 32, 22),   # extensible, cut short
    struct.pack("<HHIIHHH", 85, 2, 44100, 0, 4, 16, 0),        # mp3
])
def test_formats_it_cannot_read_are_refused(raw):
    with pytest.raises(ValueError):
        wc.parse_wave_format(raw)


# ---------- converter ----------

def _tone(rate, seconds=1.0, hz=440.0):
    t = np.arange(int(rate * seconds)) / rate
    return np.sin(2 * np.pi * hz * t).astype(np.float32)


def test_same_rate_stereo_is_averaged_to_mono():
    left = np.full(100, 0.5, np.float32)
    right = np.full(100, -0.1, np.float32)
    raw = np.column_stack((left, right)).astype("<f4").tobytes()
    out = np.frombuffer(wc.Converter(44100, 2, "f32", 44100).feed(raw), "<f4")
    assert len(out) == 100
    assert np.allclose(out, 0.2)


def test_resampling_is_seamless_across_odd_block_sizes():
    x = _tone(48000)
    raw = np.repeat(x, 2).astype("<f4").tobytes()       # stereo, both the same
    conv = wc.Converter(48000, 2, "f32", 44100)
    # 3841 bytes: blocks end mid-frame, the converter has to carry the rest
    out = b"".join(conv.feed(raw[i:i + 3841]) for i in range(0, len(raw), 3841))
    y = np.frombuffer(out, "<f4")
    assert abs(len(y) - 44100) <= 1
    want = np.sin(2 * np.pi * 440.0 * np.arange(len(y)) / 44100)
    assert float(np.abs(y - want).max()) < 0.01


def test_upsampling_keeps_the_length_right():
    out = wc.Converter(32000, 1, "f32", 44100).feed(_tone(32000).astype("<f4").tobytes())
    assert abs(len(out) // 4 - 44100) <= 2


def test_sixteen_bit_in_and_out_for_voice():
    x = (_tone(48000, hz=300.0) * 0.5 * 32767).astype("<i2")
    conv = wc.Converter(48000, 1, "s16", 16000, "s16")
    out = np.frombuffer(conv.feed(x.tobytes()), "<i2")
    assert abs(len(out) - 16000) <= 1
    # still a 300 Hz tone at about half scale, after the smoothing
    spectrum = np.abs(np.fft.rfft(out.astype(np.float64)))
    assert abs(int(np.argmax(spectrum)) - 300) <= 1
    assert 0.4 < np.abs(out).max() / 32767 < 0.55


def test_twenty_four_bit_samples_decode_with_their_sign():
    values = np.array([0, 1, -1, 8388607, -8388608], dtype=np.int32)
    raw = b"".join(int(v & 0xFFFFFF).to_bytes(3, "little") for v in values)
    out = np.frombuffer(wc.Converter(44100, 1, "s24", 44100).feed(raw), "<f4")
    assert np.allclose(out, values / 8388608.0, atol=1e-7)


def test_a_silent_packet_is_time_not_data():
    conv = wc.Converter(44100, 2, "f32", 44100)
    garbage = np.full(200, 7.0, "<f4").tobytes()
    out = np.frombuffer(conv.feed(garbage, silent=True), "<f4")
    assert len(out) == 100 and not out.any()


def test_empty_and_partial_input():
    conv = wc.Converter(44100, 2, "s16", 44100)
    assert conv.feed(b"") == b""
    assert conv.feed(b"\x01") == b""                    # a quarter of a frame
    assert len(conv.feed(b"\x00\x02\x00")) == 4         # now one whole frame


# ---------- arguments and commands ----------

def test_arguments_parse():
    assert wc.parse_args(["loopback", "--pid", "42", "--rate", "44100", "--format", "f32",
                          "--parent", "7"]) == {
        "mode": "loopback", "rate": 44100, "format": "f32",
        "pid": 42, "device": None, "parent": 7}
    assert wc.parse_args(["mic", "--rate", "16000", "--format", "s16"])["format"] == "s16"
    assert wc.parse_args(["list"])["mode"] == "list"
    assert wc.parse_args(["loopback", "--device", "{0.0.0}.{abc}"])["device"] == "{0.0.0}.{abc}"


@pytest.mark.parametrize("argv", [
    [], ["record"], ["loopback", "--pid"], ["loopback", "--pid", "x"],
    ["mic", "--format", "mp3"], ["mic", "--rate", "5"], ["list", "--what", "ever"],
])
def test_bad_arguments_are_refused(argv):
    assert wc.parse_args(argv) is None
    assert wc.child_main(argv) == wc.EXIT_USAGE


def test_the_child_command_is_this_exe_when_frozen():
    with mock.patch.object(sys, "frozen", True, create=True), \
            mock.patch.object(sys, "executable", r"C:\tide\tide.exe"):
        assert wc.command("list") == [r"C:\tide\tide.exe", "--capture", "list"]
    assert wc.command("list")[1:] == ["-m", "tide", "--capture", "list"]


def test_loopback_and_mic_commands():
    with mock.patch.object(wc.os, "getpid", return_value=900):
        scoped = wc.loopback_command(44100, "f32", pid=900)
        device = wc.loopback_command(44100, "f32", device=None)
        picked = wc.loopback_command(44100, "f32", device="{id}")
        mic = wc.mic_command(16000, "s16")
    assert wc.parse_args(scoped[scoped.index("--capture") + 1:]) == {
        "mode": "loopback", "rate": 44100, "format": "f32",
        "pid": 900, "device": None, "parent": 900}
    assert wc.parse_args(device[device.index("--capture") + 1:])["device"] == "default"
    assert wc.parse_args(picked[picked.index("--capture") + 1:])["device"] == "{id}"
    assert wc.parse_args(mic[mic.index("--capture") + 1:])["mode"] == "mic"


def test_off_windows_the_child_says_so_and_leaves():
    if sys.platform == "win32":
        pytest.skip("this is the real thing on windows")
    assert wc.child_main(["loopback", "--device", "default"]) == wc.EXIT_OPEN_FAILED


def test_notes_never_land_on_stdout(capsys):
    # with no stderr (a windowed exe), print() would fall back to stdout,
    # and stdout is the audio pipe
    with mock.patch.object(sys, "stderr", None):
        wc._note("anything")
    assert capsys.readouterr().out == ""


def test_device_list_comes_from_a_child():
    rows = [["{a}", "Speakers"], ["{b}", "Headphones"], ["bad"], ["", "x"], 5]
    seen = {}

    def run(argv, **kwargs):
        seen["argv"] = argv
        return mock.Mock(stdout=json.dumps(rows).encode())

    assert wc.list_outputs(run=run) == [("{a}", "Speakers"), ("{b}", "Headphones")]
    assert seen["argv"][-2:] == ["--capture", "list"]
    assert wc.list_outputs(run=mock.Mock(side_effect=OSError)) == []
    assert wc.list_outputs(run=lambda *a, **k: mock.Mock(stdout=b"not json")) == []


def test_process_loopback_needs_windows_10_2004():
    with mock.patch.object(wc, "windows_build", return_value=19045):
        assert wc.process_loopback_supported()
    with mock.patch.object(wc, "windows_build", return_value=18363):
        assert not wc.process_loopback_supported()
    if sys.platform != "win32":
        assert wc.windows_build() == 0


def test_main_hands_capture_to_the_child():
    from tide import __main__ as entry
    with mock.patch.object(sys, "argv", ["tide", "--capture", "list"]), \
            mock.patch.object(wc, "child_main", return_value=5) as child:
        assert entry.main() == 5
    child.assert_called_once_with(["list"])


# ---------- the feed on windows ----------

@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(audio_capture, "_WINDOWS", True)
    monkeypatch.setattr(audio_capture, "_scope_failed", False)
    monkeypatch.setattr(wc, "windows_build", lambda: 22631)
    monkeypatch.setattr(audio_capture.os, "getpid", lambda: 4242)
    monkeypatch.setattr(wc.os, "getpid", lambda: 4242)


def test_auto_mode_captures_tides_own_process(windows):
    feed = audio_capture.AudioVisualizerFeed()
    assert feed._resolve_target() == (None, 4242)
    with mock.patch("tide.audio_capture.subprocess.Popen") as popen:
        feed._spawn_parec(None, 4242)
    argv = popen.call_args[0][0]
    opts = wc.parse_args(argv[argv.index("--capture") + 1:])
    assert opts["mode"] == "loopback" and opts["pid"] == 4242 and opts["device"] is None
    assert opts["rate"] == audio_capture.SAMPLE_RATE and opts["format"] == "f32"
    assert opts["parent"] == 4242
    # a windowed exe has no stdin to inherit
    assert popen.call_args[1]["stdin"] == audio_capture.subprocess.DEVNULL


def test_old_windows_falls_back_to_the_whole_device(windows, monkeypatch):
    monkeypatch.setattr(wc, "windows_build", lambda: 17763)
    feed = audio_capture.AudioVisualizerFeed()
    assert feed._resolve_target() == ("default", None)
    with mock.patch("tide.audio_capture.subprocess.Popen") as popen:
        feed._spawn_parec("default", None)
    argv = popen.call_args[0][0]
    opts = wc.parse_args(argv[argv.index("--capture") + 1:])
    assert opts["pid"] is None and opts["device"] == "default"


def test_a_picked_device_wins(windows):
    feed = audio_capture.AudioVisualizerFeed()
    feed._explicit_source = "{0.0.0}.{abc}"
    assert feed._resolve_target() == ("{0.0.0}.{abc}", None)


def test_windows_needs_no_parec(windows, monkeypatch):
    monkeypatch.setattr(audio_capture.shutil, "which", lambda _name: None)
    assert not audio_capture._capture_tool_missing()
    monkeypatch.setattr(audio_capture, "_WINDOWS", False)
    assert audio_capture._capture_tool_missing()


def test_labels_are_plain_on_windows(windows, monkeypatch):
    monkeypatch.setattr(audio_capture, "_win_device_names", {"{a}": "Speakers"})
    assert audio_capture._target_label(None, 4242) == "tide"
    assert audio_capture._target_label("default", None) == "this pc's sound"
    assert audio_capture._target_label("{a}", None) == "Speakers"
    assert "{" not in audio_capture._target_label("{unknown}", None)
    monkeypatch.setattr(audio_capture, "_WINDOWS", False)
    assert audio_capture._target_label(None, 7) == "tide (stream #7)"
    assert audio_capture._target_label("sink.monitor", None) == "sink.monitor"


def test_the_device_list_is_kept_for_a_while(windows, monkeypatch):
    calls = []
    monkeypatch.setattr(audio_capture, "_win_devices", [])
    monkeypatch.setattr(audio_capture, "_win_devices_at", 0.0)
    monkeypatch.setattr(wc, "list_outputs",
                        lambda: calls.append(1) or [("{a}", "Speakers")])
    assert audio_capture.list_monitor_sources() == [("{a}", "Speakers")]
    assert audio_capture.list_monitor_sources() == [("{a}", "Speakers")]
    assert len(calls) == 1
    assert audio_capture._win_device_names["{a}"] == "Speakers"


class _Stop:
    def __init__(self):
        self._set = False

    def is_set(self):
        return self._set

    def set(self):
        self._set = True

    def wait(self, _timeout=None):
        return self._set


class _Child:
    """a capture child that sends ``chunks`` of audio, then is gone."""

    def __init__(self, feed, chunks, code, last=False):
        self._feed = feed
        self._reads = [np.zeros(1024, dtype=np.float32).tobytes()] * chunks
        self._code = code
        self._last = last
        self.pid = 1
        self.stdout = self

    def read(self, _size):
        if self._reads:
            return self._reads.pop()
        if self._last:
            self._feed._stop.set()
        return b""

    def poll(self):
        return self._code

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return self._code


def test_a_tide_only_capture_that_never_opens_gives_way_to_the_device(windows, monkeypatch):
    feed = audio_capture.AudioVisualizerFeed()
    feed._stop = _Stop()
    feed._stream_idx = 4242
    feed._running = True
    feed._proc = _Child(feed, 0, wc.EXIT_OPEN_FAILED)       # never a sample
    spawned = []

    def spawn(monitor, stream_idx=None):
        spawned.append((monitor, stream_idx))
        return _Child(feed, 3, 0, last=True)

    monkeypatch.setattr(feed, "_spawn_parec", spawn)
    errors = []
    feed.error.connect(errors.append)
    feed._process_loop()
    assert audio_capture._scope_failed
    assert spawned == [("default", None)]                    # the whole output device
    assert feed._stream_idx is None and feed.device == "this pc's sound"
    assert not errors
    # and auto mode stays there for the session
    assert feed._resolve_target() == ("default", None)


def test_a_tide_only_capture_that_worked_is_not_written_off(windows, monkeypatch):
    feed = audio_capture.AudioVisualizerFeed()
    feed._stop = _Stop()
    feed._stream_idx = 4242
    feed._running = True
    feed._proc = _Child(feed, 2, wc.EXIT_STREAM_DIED)       # audio, then the stream died
    spawned = []

    def spawn(monitor, stream_idx=None):
        spawned.append((monitor, stream_idx))
        return _Child(feed, 1, 0, last=True)

    monkeypatch.setattr(feed, "_spawn_parec", spawn)
    feed._process_loop()
    assert not audio_capture._scope_failed
    assert spawned == [(None, 4242)]


def test_windows_errors_read_plainly(windows, monkeypatch):
    feed = audio_capture.AudioVisualizerFeed()
    feed._stop = _Stop()
    feed._stream_idx = None
    feed._explicit_source = "{gone}"
    feed._running = True
    feed._proc = _Child(feed, 0, wc.EXIT_OPEN_FAILED)
    monkeypatch.setattr(feed, "_spawn_parec",
                        lambda _m, _i=None: _Child(feed, 0, wc.EXIT_OPEN_FAILED))
    errors = []
    feed.error.connect(errors.append)
    feed._process_loop()
    assert not feed._running
    assert errors and all("parec" not in e and "pactl" not in e for e in errors)


def test_no_pulseaudio_latency_probe_on_windows(windows):
    feed = audio_capture.AudioVisualizerFeed()
    feed._stream_idx = 4242
    proc = mock.Mock(pid=5)
    with mock.patch.object(audio_capture.threading, "Thread") as thread:
        feed._start_pulse_latency_probe(proc)
    thread.assert_not_called()


def test_voice_records_the_microphone_through_the_child(monkeypatch):
    from tide import plugin_host
    speech = plugin_host._Speech(mock.Mock())
    monkeypatch.setattr(sys, "platform", "win32")
    proc = mock.Mock()
    proc.stdout.read.return_value = b""
    with mock.patch("subprocess.Popen", return_value=proc) as popen:
        speech.listen()
        speech._thread.join(2)
    argv = popen.call_args[0][0]
    opts = wc.parse_args(argv[argv.index("--capture") + 1:])
    assert opts["mode"] == "mic" and opts["rate"] == 16000 and opts["format"] == "s16"
    assert "parec" not in argv
    speech.cancel()
