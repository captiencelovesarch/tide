"""Features that left core for the store: someone who had one set up gets
their settings carried into the plugin's file and an install queued, once;
a fresh config queues nothing; and uninstalling later sticks. listenbrainz
was dropped, not moved: its token queues nothing. Discord presence is core
again (tide 4), so its old keys queue nothing either. spotify and a
subsonic server moved into the extra sources plugin in tide 4: those get
asked about once (the offer list), with the setup waiting for the plugin.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_plugin_migrate.py
"""
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from tide import plugin_migrate

OLD = """
theme = "nord"
discord_enabled = true
discord_app_id = "123456"
discord_lyrics_enabled = true
discord_hidden = true
discord_activity_type = "playing"
listenbrainz_enabled = true
listenbrainz_token = "tok"
local_music_dir = "/home/me/Music"
local_auto_index = false

[sources_enabled]
local = true
"""


class MigrateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="tide-migrate-"))
        self.settings = self.tmp / "settings.toml"
        self.sdir = self.tmp / "plugin-settings"
        self.pending = self.tmp / "plugins-pending.toml"

    def collect(self):
        return plugin_migrate.collect(self.settings, self.sdir, self.pending,
                                      self.tmp / "data", self.tmp / "cache")

    def plugin_settings(self, slug):
        with open(self.sdir / f"{slug}.toml", "rb") as f:
            return tomllib.load(f)

    def test_a_user_keeps_their_setup(self):
        self.settings.write_text(OLD)
        self.assertEqual(self.collect(), ["local-files"])
        self.assertEqual(self.plugin_settings("local-files"),
                         {"folder": "/home/me/Music", "watch": False})
        p = plugin_migrate.pending(self.pending)
        self.assertEqual((p.install, p.moved), (["local-files"], ["local-files"]))
        # listenbrainz is gone for good, not a plugin: nothing to install
        self.assertFalse((self.sdir / "listenbrainz.toml").exists())

    def test_discord_stays_in_core(self):
        self.settings.write_text('discord_enabled = true\ndiscord_app_id = "123456"\n')
        self.assertEqual(self.collect(), [])
        self.assertEqual(plugin_migrate.pending(self.pending).install, [])
        self.assertFalse((self.sdir / "discord.toml").exists())

    def test_only_once(self):
        self.settings.write_text(OLD)
        self.collect()
        plugin_migrate.finished("local-files", self.pending)
        # still in settings.toml (nothing saved it yet), but it's done
        self.assertEqual(self.collect(), [])
        self.assertEqual(plugin_migrate.pending(self.pending).install, [])

    def test_a_fresh_config_queues_nothing(self):
        self.settings.write_text('theme = "nord"\n')
        self.assertEqual(self.collect(), [])
        self.assertEqual(plugin_migrate.pending(self.pending).install, [])

    def test_existing_plugin_settings_win(self):
        # what the plugin's file has stays; what it lacks comes over
        self.settings.write_text(OLD)
        self.sdir.mkdir()
        (self.sdir / "local-files.toml").write_text('folder = "newer"\n')
        self.collect()
        self.assertEqual(self.plugin_settings("local-files"), {"folder": "newer", "watch": False})

    def test_onboarding_queues_an_install(self):
        plugin_migrate.queue_install("local-files", {"folder": "/x"},
                                     settings_dir=self.sdir, pending_file=self.pending)
        p = plugin_migrate.pending(self.pending)
        self.assertEqual((p.install, p.moved), (["local-files"], []))
        self.assertEqual(self.plugin_settings("local-files"), {"folder": "/x"})

    def test_sources_that_moved(self):
        self.settings.write_text('''
local_music_dir = "/home/me/Music"
local_auto_index = false

[sources_enabled]
ytmusic = true
soundcloud = true
local = true
''')
        self.assertEqual(self.collect(), ["extra-sources", "local-files"])
        self.assertEqual(self.plugin_settings("local-files"),
                         {"folder": "/home/me/Music", "watch": False})

    def test_sources_left_off_queue_nothing(self):
        self.settings.write_text('''
[sources_enabled]
ytmusic = true
soundcloud = false
local = true
''')
        # local was on but had no folder and wasn't the one you used
        self.assertEqual(self.collect(), [])

    def test_local_on_the_default_folder_counts_when_active(self):
        self.settings.write_text('''
active_source = "local"

[sources_enabled]
local = true
''')
        self.assertEqual(self.collect(), ["local-files"])

    def test_a_tile_you_could_see(self):
        self.settings.write_text('''
visualizer_layout = "split"
visualizer_tile_1 = "spectrum"
visualizer_tile_2 = "tapper"
visualizer_tapper_offset = 30
''')
        self.assertEqual(self.collect(), ["vis-tiles"])
        self.assertEqual(self.plugin_settings("vis-tiles"), {"tapper_offset": 30})

    def test_a_tile_off_screen_isnt_a_pick(self):
        # tide 2.3's default fourth slot was the halo; a stack never shows it
        self.settings.write_text('''
visualizer_layout = "stack"
visualizer_tile_4 = "halo"
''')
        self.assertEqual(self.collect(), [])

    def test_precise_timing_isnt_offered(self):
        # the plugin left the store with tide 4
        self.settings.write_text("lyrics_precise = true\n")
        self.assertEqual(self.collect(), [])

    def test_powertools_when_you_made_something(self):
        self.settings.write_text("[keymap]\nplay_pause = \"Ctrl+P\"\n")
        self.assertEqual(self.collect(), ["powertools"])

    def legacy(self):
        """tide 3's spotify sign-in and librespot pairing, in the sandbox."""
        signin = self.tmp / "signin" / "spotify.json"
        librespot = self.tmp / "old-cache" / "librespot"
        patch = mock.patch.object(plugin_migrate, "_legacy_spotify",
                                  return_value=(signin, librespot))
        patch.start()
        self.addCleanup(patch.stop)
        return signin, librespot

    def test_a_server_is_offered_not_installed(self):
        self.legacy()
        self.settings.write_text(
            'subsonic_url = "https://music.example.org"\nsubsonic_user = "me"\n'
            'subsonic_pass = "pw"\nsubsonic_auth_style = "plain"\n'
            'spotify_bitrate = 160\nspotify_connect_enabled = false\n'
            '[sources_enabled]\nsubsonic = true\n')
        self.assertEqual(self.collect(), ["extra-sources"])
        p = plugin_migrate.pending(self.pending)
        self.assertEqual((p.offer, p.install), (["extra-sources"], []))
        self.assertEqual(self.plugin_settings("extra-sources"), {
            "subsonic_url": "https://music.example.org", "subsonic_user": "me",
            "subsonic_pass": "pw", "subsonic_auth_style": "plain",
            "spotify_bitrate": 160, "spotify_connect": False})
        # asked once
        plugin_migrate.offered("extra-sources", self.pending)
        self.assertEqual(self.collect(), [])
        self.assertEqual(plugin_migrate.pending(self.pending).offer, [])

    def test_a_spotify_sign_in_is_carried(self):
        signin, librespot = self.legacy()
        signin.parent.mkdir(parents=True)
        signin.write_bytes(b"sealed")
        librespot.mkdir(parents=True)
        (librespot / "credentials.json").write_text("{}")
        self.settings.write_text('theme = "nord"\n')
        self.assertEqual(self.collect(), ["extra-sources"])
        copied = self.tmp / "data" / "extra-sources" / "spotify.json"
        self.assertEqual(copied.read_bytes(), b"sealed")
        self.assertEqual(copied.stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.tmp / "cache" / "extra-sources" / "librespot"
                         / "credentials.json").is_file())
        self.assertTrue(signin.is_file(), "tide 3's copy stays for a downgrade")

    def test_soundcloud_users_are_still_asked(self):
        # extra sources was looked at once in 3.0 for soundcloud & co; the
        # tide 4 move is a look of its own
        self.legacy()
        plugin_migrate._write_pending(self.pending, plugin_migrate.Pending(
            [], [], [m.slug for m in plugin_migrate.MOVED]))
        self.settings.write_text('subsonic_url = "h"\nsubsonic_user = "u"\nsubsonic_pass = "p"\n')
        self.assertEqual(self.collect(), ["extra-sources"])

    def test_a_half_filled_server_and_no_sign_in_ask_nothing(self):
        self.legacy()
        self.settings.write_text('subsonic_url = "https://music.example.org"\n')
        self.assertEqual(self.collect(), [])
        self.assertEqual(plugin_migrate.pending(self.pending).offer, [])

    def test_what_a_song_from_a_moved_source_needs(self):
        self.assertEqual(plugin_migrate.missing_source_line("local"),
                         "that song needs the local files plugin. it's in the store")
        for source in ("spotify", "subsonic", "soundcloud"):
            self.assertEqual(plugin_migrate.missing_source_line(source),
                             "that song needs the extra sources plugin. it's in the store")
        self.assertEqual(plugin_migrate.missing_source_line("napster"),
                         "nothing here plays napster songs")

    def test_toasts(self):
        self.assertEqual(plugin_migrate.toast_for("local-files", True, "local files"),
                         "local files is a plugin now. we installed it for you.")
        self.assertEqual(plugin_migrate.toast_for("local-files", False, "local files"),
                         "installed local files")


if __name__ == "__main__":
    unittest.main()
