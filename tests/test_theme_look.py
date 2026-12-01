"""A theme can bring a whole look: the [look] table (corners, backdrop,
motion, type roles, the bar), read with care and put on when the theme is
picked, never on a preview.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_theme_look.py
"""
import copy
import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtTest import QTest  # noqa: E402

from tide import presets, theming  # noqa: E402
from tide import settings as settings_module  # noqa: E402
from tide.settings import Settings  # noqa: E402

from test_preset_flip import _FlipCase, _brutalist_settings  # noqa: E402

BUNDLED = Path(theming.BUNDLED_THEMES_DIR) / "captience" / "theme.toml"


def _modern_settings() -> Settings:
    s = Settings()
    s.first_launch_complete = True
    s.preset = "modern"
    s.theme = "nord"
    s.layout = "classic"
    s.corner_style = "soft"
    s.motion = "lite"
    s.adaptive_background_style = "field"
    s.bar_layout = {"density": "compact"}
    s.volume = 40
    presets.stash(s)
    return s


class CleanLookTest(unittest.TestCase):
    def test_known_fields_of_the_right_type_stay(self) -> None:
        look = presets.clean_look({
            "corner_style": "rounded",
            "adaptive_pulse": False,
            "font_size_override_pt": 12,
            "bar_layout": {"order": ["play", "next"], "sizes": {"play": "l"}},
            "text_transition": "rise",
        })
        self.assertEqual(look, {
            "corner_style": "rounded",
            "adaptive_pulse": False,
            "font_size_override_pt": 12,
            "bar_layout": {"order": ["play", "next"], "sizes": {"play": "l"}},
            "text_transition": "rise",
        })

    def test_everything_else_is_dropped(self) -> None:
        deep = {"a": {"b": {"c": {"d": {"e": 1}}}}}
        look = presets.clean_look({
            "theme": "nord",                    # the theme is the theme
            "volume": 100,                      # not a look
            "subsonic_pass": "x",               # nor anything else in Settings
            "report_plays": True,
            "corner_style": 3,                  # wrong type
            "adaptive_pulse": "yes",
            "font_size_override_pt": True,      # a bool is not a size
            "motion": "x" * 5000,               # absurd
            "bar_layout": deep,                 # too deep
            "font_roles": {"ui": object()},     # not plain data
            "layout_overrides": {str(i): "v" for i in range(500)},
        })
        self.assertEqual(look, {})
        self.assertEqual(presets.clean_look(None), {})
        self.assertEqual(presets.clean_look("rounded"), {})

    def test_look_of_round_trips(self) -> None:
        s = _modern_settings()
        look = presets.look_of(s)
        self.assertEqual(set(look), set(presets.LOOK_FIELDS))
        self.assertNotIn("theme", look)
        self.assertEqual(presets.clean_look(look), look)


class ReadThemeTest(unittest.TestCase):
    def test_a_theme_file_s_look_is_read_and_cleaned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "mine"
            d.mkdir()
            (d / "theme.toml").write_text(
                '[meta]\nname = "mine"\nslug = "mine"\naesthetic = "modern"\n'
                '[tokens]\nbg = "#000000"\n'
                '[look]\ncorner_style = "rounded"\nvolume = 100\n'
                '[look.bar_layout]\ndensity = "roomy"\n', encoding="utf-8")
            theme = theming._read_theme(d)
        self.assertEqual(theme.look, {"corner_style": "rounded",
                                      "bar_layout": {"density": "roomy"}})

    def test_themes_without_one_have_none(self) -> None:
        nord = theming._read_theme(Path(theming.BUNDLED_THEMES_DIR) / "nord")
        self.assertEqual(nord.look, {})

    def test_the_bundled_captience_theme(self) -> None:
        theme = theming._read_theme(BUNDLED.parent)
        self.assertEqual((theme.slug, theme.aesthetic), ("captience", "modern"))
        raw = tomllib.loads(BUNDLED.read_text(encoding="utf-8"))["look"]
        self.assertEqual(set(theme.look), set(raw))      # nothing it says is dropped
        self.assertEqual(theme.look["adaptive_background_style"], "halo")
        self.assertEqual(theme.look["font_roles"]["title"]["family"], "PT Serif Caption")
        self.assertEqual(theme.look["bar_layout"]["hidden"], ["sleep", "fx"])
        # its own slots agree with the look, so a preview already reads right
        for slot, variant in theme.look["layout_overrides"].items():
            self.assertEqual(theme.slots.get(slot), variant, slot)


class ApplyLookTest(unittest.TestCase):
    def test_it_sets_only_what_it_names_then_pushes_stashes_and_saves(self) -> None:
        s = _modern_settings()
        window = mock.Mock()
        with mock.patch.object(presets, "_push_live") as push, \
                mock.patch.object(settings_module, "save_fields") as save:
            presets.apply_look(s, {"corner_style": "rounded",
                                   "adaptive_background_style": "halo",
                                   "bar_layout": {"density": "roomy"},
                                   "volume": 1}, window=window)
        self.assertEqual((s.corner_style, s.adaptive_background_style), ("rounded", "halo"))
        self.assertEqual(s.bar_layout, {"density": "roomy"})
        self.assertEqual((s.motion, s.volume, s.theme), ("lite", 40, "nord"))   # untouched
        push.assert_called_once_with(s, "modern", window)
        self.assertEqual(s.preset_state["modern"]["corner_style"], "rounded")
        self.assertIn("preset_state", save.call_args[0])

    def test_an_empty_look_does_nothing(self) -> None:
        s = _modern_settings()
        with mock.patch.object(presets, "_push_live") as push:
            presets.apply_look(s, {"volume": 1})
        push.assert_not_called()


class PickTest(_FlipCase):
    """The settings dialog's accept, and the flip from the other
    personality, on a theme that brings a look."""

    def test_saving_on_the_theme_puts_the_look_on(self) -> None:
        s = _modern_settings()
        w = self._make_window(s)
        new = copy.deepcopy(s)
        new.theme = "captience"
        w._settings = new
        w._reconcile_preset_after_dialog(s, new)
        QTest.qWait(30)
        self.assertEqual(new.preset, "modern")
        self.assertEqual(new.corner_style, "rounded")
        self.assertEqual(new.adaptive_background_style, "halo")
        self.assertEqual(new.icon_set, "duotone")
        self.assertEqual(new.font_family_override, "Ubuntu")
        self.assertEqual(new.bar_layout["density"], "roomy")
        self.assertEqual(new.text_transition, "rise")
        self.assertEqual(new.volume, 40)                 # not a look
        self.assertEqual(new.preset_state["modern"]["theme"], "captience")
        self.assertEqual(new.preset_state["modern"]["corner_style"], "rounded")
        back = settings_module.load()
        self.assertEqual(back.corner_style, "rounded")
        self.assertEqual(back.bar_layout["density"], "roomy")

    def test_saving_again_on_the_same_theme_keeps_later_tweaks(self) -> None:
        s = _modern_settings()
        s.theme = "captience"
        presets.stash(s)
        w = self._make_window(s)
        new = copy.deepcopy(s)
        new.corner_style = "sharp"                        # a tweak made after picking it
        w._settings = new
        w._reconcile_preset_after_dialog(s, new)
        self.assertEqual(new.corner_style, "sharp")

    def test_a_theme_without_a_look_changes_nothing_else(self) -> None:
        s = _modern_settings()
        w = self._make_window(s)
        new = copy.deepcopy(s)
        new.theme = "blackwater"
        w._settings = new
        w._reconcile_preset_after_dialog(s, new)
        self.assertEqual((new.corner_style, new.motion), ("soft", "lite"))
        self.assertEqual(new.bar_layout, {"density": "compact"})

    def test_picked_from_the_other_personality_it_lands_wearing_the_look(self) -> None:
        s = _brutalist_settings()
        w = self._make_window(s)
        new = copy.deepcopy(s)
        new.theme = "captience"
        w._settings = new
        w._reconcile_preset_after_dialog(s, new)
        QTest.qWait(30)
        self.assertEqual((new.preset, new.theme), ("modern", "captience"))
        self.assertEqual(new.corner_style, "rounded")
        self.assertEqual(new.adaptive_background_style, "halo")
        self.assertEqual(new.art_transition, "pop")       # not a stash field: set directly
        self.assertEqual(new.preset_state["brutalist"]["theme"], "gruvbox")


if __name__ == "__main__":
    unittest.main()
