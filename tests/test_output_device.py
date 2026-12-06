"""Output device: which audio device music plays on.

A fake mpv stands in for libmpv, so the tests never open a sound device.
Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_output_device.py
"""
import sys
import tomllib
import unittest
from types import SimpleNamespace
from unittest import mock

from PySide6.QtWidgets import QApplication

from tide import player as player_module
from tide import settings as settings_module
from tide.playback import PlaybackRouter
from tide.playback.base import PlaybackBackend
from tide.settings import Settings, _to_toml
from tide.ui import settings_schema as schema

AUTO = {"name": "auto", "description": "Autoselect device"}
SPEAKERS = {"name": "pipewire/speakers", "description": "Built-in Audio Analog Stereo"}
HEADSET = {"name": "pipewire/headset", "description": "EPOS B20 Digital Stereo"}


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


class FakeMPV:
    """Just enough of python-mpv for Player: properties, observers, a
    device list the test can change, and a count of loadfile calls."""

    def __init__(self, **_kw) -> None:
        self.devices = [AUTO, SPEAKERS, HEADSET]
        self.props = {"audio-device": "auto"}
        self.observers: dict[str, list] = {}
        self.sets: list[str] = []
        self.loads = 0

    @property
    def audio_device_list(self):
        return list(self.devices)

    def __getitem__(self, key):
        return self.props[key]

    def __setitem__(self, key, value):
        if key == "audio-device":
            self.sets.append(value)
        self.props[key] = value

    def property_observer(self, name):
        def deco(fn):
            self.observers.setdefault(name, []).append(fn)
            return fn
        return deco

    def event_callback(self, *_names):
        return lambda fn: fn

    def loadfile(self, *_a, **_kw):
        self.loads += 1

    def command(self, *_a):
        pass

    def terminate(self):
        pass

    def plug(self, *rows):
        self.devices = [AUTO, *rows]
        for fn in self.observers.get("audio-device-list", []):
            fn("audio-device-list", self.devices)


def _player():
    _app()
    with mock.patch.object(player_module.mpv, "MPV", FakeMPV):
        p = player_module.Player()
    heard: list[str] = []
    p.output_device_missing.connect(heard.append)
    return p, p._mpv, heard


class ListingTests(unittest.TestCase):
    def test_lists_names_and_descriptions_without_auto(self) -> None:
        p, _m, _h = _player()
        self.assertEqual(p.audio_devices(), [
            ("pipewire/speakers", "Built-in Audio Analog Stereo"),
            ("pipewire/headset", "EPOS B20 Digital Stereo"),
        ])

    def test_a_device_without_a_description_shows_its_name(self) -> None:
        p, m, _h = _player()
        m.devices = [AUTO, {"name": "wasapi/{abc}"}]
        self.assertEqual(p.audio_devices(), [("wasapi/{abc}", "wasapi/{abc}")])

    def test_enumeration_failure_is_an_empty_list(self) -> None:
        p, m, _h = _player()
        with mock.patch.object(
            FakeMPV, "audio_device_list",
            new_callable=mock.PropertyMock, side_effect=RuntimeError,
        ):
            self.assertEqual(p.audio_devices(), [])


class ApplyTests(unittest.TestCase):
    def test_default_is_mpvs_auto(self) -> None:
        p, m, heard = _player()
        self.assertTrue(p.set_output_device(""))
        self.assertEqual(m["audio-device"], "auto")
        self.assertEqual(heard, [])

    def test_startup_sets_the_saved_device(self) -> None:
        p, m, heard = _player()
        self.assertTrue(p.set_output_device("pipewire/headset"))
        self.assertEqual(m["audio-device"], "pipewire/headset")
        self.assertEqual(heard, [])

    def test_live_change_does_not_reload_the_song(self) -> None:
        p, m, _h = _player()
        p.load_url("https://example.com/a.mp3")
        loads = m.loads
        p.set_output_device("pipewire/headset")
        p.set_output_device("pipewire/speakers")
        p.set_output_device("")
        self.assertEqual(m.loads, loads)
        self.assertEqual(m.sets, ["pipewire/headset", "pipewire/speakers", "auto"])

    def test_same_device_twice_touches_mpv_once(self) -> None:
        p, m, _h = _player()
        p.set_output_device("pipewire/headset")
        p.set_output_device("pipewire/headset")
        self.assertEqual(m.sets, ["pipewire/headset"])


class VanishedDeviceTests(unittest.TestCase):
    def test_saved_device_missing_at_startup_plays_on_default_and_says_so(self) -> None:
        p, m, heard = _player()
        m.devices = [AUTO, SPEAKERS]
        self.assertFalse(p.set_output_device("pipewire/headset"))
        self.assertEqual(m["audio-device"], "auto")
        self.assertEqual(heard, ["pipewire/headset"])

    def test_unplug_falls_back_once_and_replug_returns(self) -> None:
        p, m, heard = _player()
        p.set_output_device("pipewire/headset")
        m.plug(SPEAKERS)                      # unplugged
        self.assertEqual(m["audio-device"], "auto")
        self.assertEqual(heard, ["pipewire/headset"])
        m.plug(SPEAKERS)                      # more hotplug noise
        p.load_url("https://example.com/a.mp3")
        p.load_url("https://example.com/b.mp3")
        self.assertEqual(heard, ["pipewire/headset"])      # told once, not per song
        m.plug(SPEAKERS, HEADSET)             # back
        self.assertEqual(m["audio-device"], "pipewire/headset")
        self.assertEqual(heard, ["pipewire/headset"])
        m.plug(SPEAKERS)                      # gone again: a new notice
        self.assertEqual(heard, ["pipewire/headset"] * 2)

    def test_next_song_checks_without_a_hotplug_event(self) -> None:
        p, m, heard = _player()
        p.set_output_device("pipewire/headset")
        m.devices = [AUTO, SPEAKERS]          # backend that never signals
        p.load_url("https://example.com/a.mp3")
        self.assertEqual(m["audio-device"], "auto")
        self.assertEqual(heard, ["pipewire/headset"])

    def test_choice_is_kept_while_it_is_gone(self) -> None:
        p, m, _h = _player()
        p.set_output_device("pipewire/headset")
        m.plug(SPEAKERS)
        self.assertEqual(p._output_device, "pipewire/headset")

    def test_default_users_never_get_hotplug_work(self) -> None:
        p, m, heard = _player()
        p.set_output_device("")
        m.sets.clear()
        m.plug(SPEAKERS)
        m.plug(SPEAKERS, HEADSET)
        self.assertEqual(m.sets, [])
        self.assertEqual(heard, [])

    def test_unreadable_list_is_not_a_vanished_device(self) -> None:
        p, m, heard = _player()
        m.devices = []
        self.assertTrue(p.set_output_device("pipewire/headset"))
        self.assertEqual(m["audio-device"], "pipewire/headset")
        self.assertEqual(heard, [])


class _FakeBackend(PlaybackBackend):
    slug = "fake"

    def __init__(self, devices=()) -> None:
        super().__init__()
        self.device = None
        self._devices = list(devices)

    def load(self, payload): pass
    def play(self): pass
    def pause(self): pass
    def stop(self): pass
    def seek(self, seconds): pass
    def set_volume(self, percent): pass
    @property
    def state(self): return None
    @property
    def duration(self): return 0.0

    def set_output_device(self, name):
        self.device = name
        return True

    def list_output_devices(self):
        return self._devices


class RouterTests(unittest.TestCase):
    def test_choice_reaches_backends_including_late_ones(self) -> None:
        _app()
        r = PlaybackRouter()
        early = _FakeBackend()
        r.register(early)
        r.set_output_device("pipewire/headset")
        self.assertEqual(early.device, "pipewire/headset")
        late = _FakeBackend()
        late.slug = "late"
        r.register(late)
        self.assertEqual(late.device, "pipewire/headset")

    def test_listing_comes_from_the_backend_that_has_devices(self) -> None:
        _app()
        r = PlaybackRouter()
        r.register(_FakeBackend())
        other = _FakeBackend([("a", "A")])
        other.slug = "other"
        r.register(other)
        self.assertEqual(r.list_output_devices(), [("a", "A")])

    def test_missing_notice_passes_through(self) -> None:
        _app()
        r = PlaybackRouter()
        b = _FakeBackend()
        r.register(b)
        heard: list[str] = []
        r.output_device_missing.connect(heard.append)
        b.output_device_missing.emit("pipewire/headset")
        self.assertEqual(heard, ["pipewire/headset"])


class SettingRowTests(unittest.TestCase):
    def test_default_is_the_system_default_and_survives_a_restart(self) -> None:
        self.assertEqual(Settings().output_device, "")
        s = Settings()
        s.output_device = "pipewire/headset"
        s.output_device_label = "EPOS B20 Digital Stereo"
        raw = tomllib.loads(_to_toml(s))
        self.assertEqual(raw["output_device"], "pipewire/headset")
        self.assertEqual(raw["output_device_label"], "EPOS B20 Digital Stereo")

    def test_descriptor(self) -> None:
        desc = schema.by_key()["output_device"]
        self.assertEqual((desc.tab, desc.kind), ("playback", "choice"))
        self.assertEqual(desc.live, "apply_output_device_setting")
        self.assertNotEqual(desc.key, schema.by_key()["audio_device"].key)

    def test_rows_lead_with_the_system_default(self) -> None:
        rows = schema.output_device_rows([
            ("pipewire/speakers", "Built-in Audio Analog Stereo"),
            ("pipewire/headset", "EPOS B20 Digital Stereo"),
        ])
        self.assertEqual(rows[0], ("", "system default"))
        self.assertEqual(rows[2], ("pipewire/headset", "EPOS B20 Digital Stereo"))

    def test_identical_descriptions_are_told_apart(self) -> None:
        rows = dict(schema.output_device_rows([
            ("pipewire/x", "Built-in Audio"),
            ("pulse/x", "Built-in Audio"),
            ("pipewire/dac1", "USB DAC"),
            ("pipewire/dac2", "USB DAC"),
        ]))
        self.assertEqual(rows["pipewire/x"], "Built-in Audio (pipewire)")
        self.assertEqual(rows["pulse/x"], "Built-in Audio (pulse)")
        self.assertEqual(len(set(rows.values())), len(rows))

    def test_a_saved_device_that_is_gone_stays_pickable(self) -> None:
        rows = dict(schema.output_device_rows(
            [("pipewire/speakers", "Speakers")],
            saved="pipewire/headset", saved_label="EPOS B20"))
        self.assertEqual(rows["pipewire/headset"], "EPOS B20 (not connected)")

    def test_provider_without_a_running_app_is_just_the_default(self) -> None:
        self.assertEqual(schema.output_device_choices(), (("", "system default"),))

    def test_provider_reads_the_live_player(self) -> None:
        window = SimpleNamespace(
            player=SimpleNamespace(
                list_output_devices=lambda: [("pipewire/speakers", "Speakers")]),
            _settings=Settings(output_device="pipewire/headset",
                               output_device_label="EPOS B20"),
        )
        with mock.patch("tide.plugin_host.host",
                        return_value=SimpleNamespace(window=window)):
            rows = schema.output_device_choices()
        self.assertEqual([v for v, _l in rows],
                         ["", "pipewire/speakers", "pipewire/headset"])


class DialogTests(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._real_save = settings_module.save
        settings_module.save = lambda s: None

    def tearDown(self) -> None:
        settings_module.save = self._real_save

    def _dialog(self, s: Settings):
        from tide.ui.settings import SettingsDialog
        return SettingsDialog(s)

    def test_row_shows_the_saved_choice(self) -> None:
        devices = [(("", "system default")), ("pipewire/headset", "EPOS B20")]
        with mock.patch.object(schema, "output_device_choices",
                               lambda: tuple(devices)):
            dlg = self._dialog(Settings(output_device="pipewire/headset"))
            w = dlg.widget_for("output_device")
            self.assertEqual(w.currentData(), "pipewire/headset")
            self.assertEqual(w.currentText(), "EPOS B20")

    def test_opening_the_list_rereads_the_devices(self) -> None:
        rows = [("", "system default"), ("pipewire/speakers", "Speakers")]
        with mock.patch.object(schema, "output_device_choices",
                               lambda: tuple(rows)):
            dlg = self._dialog(Settings())
            w = dlg.widget_for("output_device")
            self.assertEqual(w.count(), 2)
            rows.append(("pipewire/headset", "EPOS B20"))     # plugged in
            w.showPopup()
            w.hidePopup()
            self.assertEqual(w.count(), 3)
            self.assertEqual(w.currentData(), "")

    def test_a_pick_survives_the_device_leaving_the_list(self) -> None:
        rows = [("", "system default"), ("pipewire/headset", "EPOS B20")]
        with mock.patch.object(schema, "output_device_choices",
                               lambda: tuple(rows)):
            dlg = self._dialog(Settings())
            w = dlg.widget_for("output_device")
            w.setCurrentIndex(w.findData("pipewire/headset"))
            del rows[1]                                       # unplugged
            w.showPopup()
            w.hidePopup()
            self.assertEqual(w.currentData(), "pipewire/headset")


class WindowApplyTests(unittest.TestCase):
    """MainWindow's applier and notice, on a stand-in window."""

    def _window(self, name: str, present: bool = True, label: str = ""):
        calls: list[str] = []
        win = SimpleNamespace(
            _settings=Settings(output_device=name, output_device_label=label),
            player=SimpleNamespace(
                set_output_device=lambda n: calls.append(n) or present,
                list_output_devices=lambda: [("pipewire/headset", "EPOS B20")],
            ),
            toast_host=lambda: "host",
        )
        return win, calls

    def test_applier_pushes_the_choice_and_remembers_its_name(self) -> None:
        from tide.ui.window import MainWindow
        win, calls = self._window("pipewire/headset")
        with mock.patch.object(settings_module, "save_fields") as save:
            MainWindow.apply_output_device_setting(win)
        self.assertEqual(calls, ["pipewire/headset"])
        self.assertEqual(win._settings.output_device_label, "EPOS B20")
        save.assert_called_once_with(win._settings, "output_device_label")

    def test_default_pushes_empty_and_saves_nothing(self) -> None:
        from tide.ui.window import MainWindow
        win, calls = self._window("")
        with mock.patch.object(settings_module, "save_fields") as save:
            MainWindow.apply_output_device_setting(win)
        self.assertEqual(calls, [""])
        save.assert_not_called()

    def test_notice_names_the_device_in_plain_words(self) -> None:
        from tide.ui.window import MainWindow
        win, _c = self._window("pipewire/headset", label="EPOS B20")
        with mock.patch("tide.ui.toast.show_toast") as toast:
            MainWindow._on_output_device_missing(win, "pipewire/headset")
        host, text = toast.call_args.args
        # the words arrive in the case in force (a lowercase theme lowers
        # the device's name with them), so the letters are what's checked
        self.assertEqual(text.lower(),
                         "epos b20 is not connected, playing on the system default")

    def test_notice_falls_back_to_the_name_when_no_label_is_known(self) -> None:
        from tide.ui.window import MainWindow
        win, _c = self._window("pipewire/headset")
        with mock.patch("tide.ui.toast.show_toast") as toast:
            MainWindow._on_output_device_missing(win, "pipewire/headset")
        self.assertIn("pipewire/headset is not connected",
                      toast.call_args.args[1].lower())


class EverydayDevicesTests(unittest.TestCase):
    """The speaker's menu offers the sound server's own devices; the other
    routes to the same hardware go under "more devices"."""

    DESKTOP = [
        ("auto", "Autoselect device"),
        ("pipewire", "Default (pipewire)"),
        ("pipewire/alsa_output.hdmi", "Monitor"),
        ("pipewire/alsa_output.usb", "Headset"),
        ("pulse/alsa_output.hdmi", "Monitor"),
        ("pulse/alsa_output.usb", "Headset"),
        ("alsa", "Default (alsa)"),
        ("alsa/lavrate", "Rate Converter Plugin"),
        ("alsa/sysdefault:CARD=PCH", "HDA Intel PCH/Default Audio Device"),
        ("alsa/surround51:CARD=PCH,DEV=0", "HDA Intel PCH/5.1 Surround"),
        ("alsa/hdmi:CARD=HDMI,DEV=0", "HDA ATI HDMI/HDMI Audio Output"),
        ("jack", "Default (jack)"),
    ]

    def test_a_sound_server_wins_and_each_device_shows_once(self) -> None:
        from tide.ui.settings_schema import everyday_output_devices
        main, rest = everyday_output_devices(self.DESKTOP)
        self.assertEqual([n for n, _d in main],
                         ["pipewire/alsa_output.hdmi", "pipewire/alsa_output.usb"])
        names = [n for n, _d in rest]
        self.assertIn("pulse/alsa_output.usb", names)
        self.assertIn("alsa/surround51:CARD=PCH,DEV=0", names)
        self.assertNotIn("auto", names)

    def test_pulse_when_there_is_no_pipewire(self) -> None:
        from tide.ui.settings_schema import everyday_output_devices
        devices = [d for d in self.DESKTOP if not d[0].startswith("pipewire")]
        main, _rest = everyday_output_devices(devices)
        self.assertEqual([n for n, _d in main],
                         ["pulse/alsa_output.hdmi", "pulse/alsa_output.usb"])

    def test_plain_alsa_keeps_card_defaults_and_digital_outs(self) -> None:
        from tide.ui.settings_schema import everyday_output_devices
        devices = [d for d in self.DESKTOP
                   if not d[0].startswith(("pipewire", "pulse"))]
        main, rest = everyday_output_devices(devices)
        self.assertEqual([n for n, _d in main],
                         ["alsa/sysdefault:CARD=PCH", "alsa/hdmi:CARD=HDMI,DEV=0"])
        self.assertIn("alsa/surround51:CARD=PCH,DEV=0", [n for n, _d in rest])

    def test_windows_and_an_unknown_setup(self) -> None:
        from tide.ui.settings_schema import everyday_output_devices
        win = [("auto", "Autoselect device"), ("wasapi/{a}", "Speakers"),
               ("wasapi/{b}", "Headphones"), ("openal", "Default (openal)")]
        self.assertEqual([n for n, _d in everyday_output_devices(win)[0]],
                         ["wasapi/{a}", "wasapi/{b}"])
        odd = [("auto", "Autoselect device"), ("sndio", "Default (sndio)")]
        self.assertEqual(everyday_output_devices(odd), ([("sndio", "Default (sndio)")], []))


if __name__ == "__main__":
    unittest.main()
