"""Themes in the store: the index entry, install / update / remove against
a fake signed store, every refusal a hostile zip can meet, the fallback
when the theme in use is removed, "use it" with a theme's look, and the
store page's themes chip.

A theme is someone else's file, so most of this is the safety checks: a
refused archive must leave nothing behind in the themes folder.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_store_themes.py
"""
import copy
import io
import stat
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import shiboken6
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest

from test_store import StoreBase, _png, _sha
from test_store_view import ViewBase, _wait
from test_theme_look import _modern_settings
from test_preset_flip import _FlipCase, _brutalist_settings
from tide import config, presets, store, theming
from tide import settings as settings_module
from tide.ui import settings_schema, store_view

PNG = _png()

TOML = """
[meta]
name = "{name}"
slug = "{slug}"
author = "someone"
aesthetic = "{aesthetic}"
dark = true

[tokens]
bg = "{bg}"
bg_alt = "#222244"
fg = "#eeeeff"
accent = "#ff8800"
sel_bg = "#ff8800"
sel_fg = "#111122"

[typography]
family = "monospace"
size_pt = 10

[layout]
radius_px = 4

[look]
corner_style = "rounded"
adaptive_background_style = "halo"
"""

QSS = """
QPushButton { background: @bg_alt; color: @fg; border: 1px solid @accent; }
"""


def make_zip(slug="midnight", *, folder=None, name=None, aesthetic="modern", bg="#111122",
             toml=None, qss=QSS, extra=None, only=None) -> bytes:
    """a theme zip. ``extra``: more members as {path: bytes | str | ZipInfo-ready}.
    ``only``: if given, exactly these members (a dict) and nothing else."""
    folder = folder or slug
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        if only is not None:
            for path, data in only.items():
                zf.writestr(path, data)
        else:
            zf.writestr(f"{folder}/theme.toml", toml if toml is not None else TOML.format(
                slug=slug, name=name or slug, aesthetic=aesthetic, bg=bg))
            if qss is not None:
                zf.writestr(f"{folder}/theme.qss", qss)
            for path, data in (extra or {}).items():
                zf.writestr(path, data)
    return buf.getvalue()


def symlink_zip(slug="midnight") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(f"{slug}/theme.toml", TOML.format(slug=slug, name=slug, aesthetic="modern",
                                                      bg="#111122"))
        link = zipfile.ZipInfo(f"{slug}/backdrop.png")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link, "/etc/passwd")
    return buf.getvalue()


class ThemeStoreBase(StoreBase):
    """StoreBase, with the fake index carrying a themes list too."""

    def setUp(self):
        super().setUp()
        # (cleanups run last-in first-out: this one runs after the patch is gone)
        self.addCleanup(theming.manager().refresh)
        self.themes = self.tmp / "themes"
        self.theme_entries = []
        patch = mock.patch.object(config, "USER_THEMES_DIR", self.themes)
        patch.start()
        self.addCleanup(patch.stop)

    def sign(self, extra=None, key=None):
        body = {"themes": self.theme_entries}
        body.update(extra or {})
        return super().sign(body, key)

    def publish_theme(self, data: bytes, slug="midnight", version="1.0", **fields) -> dict:
        path = self.web / f"theme-{slug}-{version}.zip"
        path.write_bytes(data)
        entry = {
            "slug": slug, "name": slug, "blurb": "a dark one.", "version": version,
            "size": len(data), "sha256": _sha(data), "url": path.as_uri(),
            "repo": f"https://example.org/{slug}", "author": "someone",
            "colors": ["#111122", "#222244", "#eeeeff", "#ff8800"], "aesthetic": "modern",
        }
        entry.update(fields)
        self.theme_entries = [e for e in self.theme_entries if e["slug"] != slug] + [entry]
        self.sign()
        return entry

    def install_theme(self, slug="midnight") -> Path:
        entry = self.index().theme(slug)
        return store.install_theme(entry, self.themes, downloads_dir=self.cache / "dl")

    def themes_left(self) -> list[str]:
        """everything in the themes folder, staging included."""
        if not self.themes.exists():
            return []
        return sorted(str(p.relative_to(self.themes)) for p in self.themes.rglob("*"))


class IndexTests(ThemeStoreBase):
    def test_a_theme_entry_reads(self):
        self.publish_theme(make_zip(), official=True, about="more words", min_tide="3.0.0")
        idx = self.index()
        t = idx.theme("midnight")
        self.assertEqual((t.name, t.author, t.version, t.official), ("midnight", "someone", "1.0", True))
        self.assertEqual(t.colors, ("#111122", "#222244", "#eeeeff", "#ff8800"))
        self.assertEqual((t.aesthetic, t.min_tide, t.about), ("modern", "3.0.0", "more words"))
        self.assertEqual(idx.entries, {})

    def test_themes_and_plugins_share_an_index_and_a_slug(self):
        self.publish(self.plugin_zip("midnight"), slug="midnight")
        self.publish_theme(make_zip())
        idx = self.index()
        self.assertEqual((list(idx.entries), list(idx.themes)), (["midnight"], ["midnight"]))

    def test_a_bad_entry_is_skipped_and_the_rest_stay(self):
        good = self.publish_theme(make_zip(), slug="good")
        for bad in (
            {"colors": ["#111122", "#222244"]},                 # too few
            {"colors": ["red", "green", "blue"]},               # not #rrggbb
            {"version": "../../x"},                             # ends up in a file name
            {"sha256": "nope"},
            {"size": 0},
            {"size": store.THEME_ZIP_MAX_BYTES + 1},
            {"url": "ftp://example.org/x.zip"},
            {"repo": "http://example.org/x"},
            {"slug": "Bad Slug"},
        ):
            self.theme_entries = [good, {**good, "slug": "bad", **bad}]
            self.sign()
            idx = self.index()
            self.assertEqual(list(idx.themes), ["good"], bad)
            self.assertEqual(len(idx.skipped), 1, bad)

    def test_an_index_without_themes_reads_as_none(self):
        self.publish(self.plugin_zip())
        self.assertEqual(self.index().themes, {})


class InstallTests(ThemeStoreBase):
    def test_install_puts_the_theme_in_the_themes_dir_and_finds_it(self):
        self.publish_theme(make_zip(extra={"midnight/backdrop.png": PNG}))
        folder = self.install_theme()
        self.assertEqual(folder, self.themes / "midnight")
        self.assertTrue((folder / "theme.toml").is_file())
        self.assertTrue((folder / "theme.qss").is_file())
        self.assertEqual((folder / "backdrop.png").read_bytes(), PNG)
        self.assertEqual(store.installed_theme_version("midnight", self.themes), "1.0")
        # nothing left over: no staging folder, no download
        self.assertEqual(sorted(p.name for p in self.themes.iterdir()), ["midnight"])
        self.assertEqual(list((self.cache / "dl").glob("*")), [])
        # tide's own theme list, and the settings picker, now know it
        found = theming.discover_themes()["midnight"]
        self.assertEqual(found.tokens["accent"], "#ff8800")
        self.assertEqual(found.look["corner_style"], "rounded")
        self.assertIn(("midnight", "midnight"), settings_schema.theme_choices())

    def test_update_replaces_the_folder_whole(self):
        self.publish_theme(make_zip(extra={"midnight/old.png": PNG}), version="1.0")
        self.install_theme()
        self.publish_theme(make_zip(bg="#000011"), version="1.1")
        self.install_theme()
        folder = self.themes / "midnight"
        self.assertEqual(store.installed_theme_version("midnight", self.themes), "1.1")
        self.assertIn("#000011", (folder / "theme.toml").read_text())
        self.assertFalse((folder / "old.png").exists())          # not merged with the old one
        self.assertEqual(sorted(p.name for p in self.themes.iterdir()), ["midnight"])

    def test_a_failed_update_leaves_the_old_theme_alone(self):
        self.publish_theme(make_zip(), version="1.0")
        self.install_theme()
        self.publish_theme(make_zip(extra={"midnight/run.py": "print(1)"}), version="1.1")
        with self.assertRaises(store.StoreError):
            self.install_theme()
        self.assertEqual(store.installed_theme_version("midnight", self.themes), "1.0")
        self.assertIn("#111122", (self.themes / "midnight" / "theme.toml").read_text())
        self.assertEqual(sorted(p.name for p in self.themes.iterdir()), ["midnight"])

    def test_remove_takes_it_out(self):
        self.publish_theme(make_zip())
        self.install_theme()
        store.uninstall_theme("midnight", self.themes)
        self.assertEqual(self.themes_left(), [])
        self.assertNotIn("midnight", theming.discover_themes())

    def test_remove_only_touches_themes_tide_installed(self):
        mine = self.themes / "mine"
        mine.mkdir(parents=True)
        (mine / "theme.toml").write_text("[meta]\nname = 'mine'\n")
        for slug in ("mine", "nope", "../mine"):
            with self.assertRaises(store.StoreError, msg=slug):
                store.uninstall_theme(slug, self.themes)
        self.assertTrue((mine / "theme.toml").is_file())

    def test_the_download_is_checked_like_a_plugins(self):
        self.publish_theme(make_zip())
        idx = self.index()
        (self.web / "theme-midnight-1.0.zip").write_bytes(make_zip(bg="#ffffff"))
        with self.assertRaises(store.StoreError) as cm:
            store.install_theme(idx.theme("midnight"), self.themes, downloads_dir=self.cache / "dl")
        self.assertEqual(str(cm.exception), store.DAMAGED)
        self.assertEqual(self.themes_left(), [])

    def test_a_theme_for_a_newer_tide_waits(self):
        self.publish_theme(make_zip(), min_tide="99.0.0")
        with self.assertRaises(store.StoreError) as cm:
            self.install_theme()
        self.assertEqual(str(cm.exception), "needs tide 99.0.0")

    def test_cant_shadow_a_theme_tide_ships(self):
        self.publish_theme(make_zip(slug="nord"), slug="nord")
        with self.assertRaises(store.StoreError) as cm:
            self.install_theme("nord")
        self.assertEqual(str(cm.exception), "tide has a theme with that name already")
        self.assertEqual(self.themes_left(), [])

    def test_cant_overwrite_a_theme_of_yours(self):
        mine = self.themes / "midnight"
        mine.mkdir(parents=True)
        (mine / "theme.toml").write_text("[meta]\nname = 'mine'\n")
        self.publish_theme(make_zip())
        with self.assertRaises(store.StoreError) as cm:
            self.install_theme()
        self.assertEqual(str(cm.exception), "you have your own theme with that name")
        self.assertEqual((mine / "theme.toml").read_text(), "[meta]\nname = 'mine'\n")

    def test_cant_shadow_one_of_yours_in_another_folder(self):
        other = self.themes / "my-copy"
        other.mkdir(parents=True)
        (other / "theme.toml").write_text("[meta]\nname = 'x'\nslug = 'midnight'\n")
        self.publish_theme(make_zip())
        with self.assertRaises(store.StoreError):
            self.install_theme()

    def test_a_picture_the_stylesheet_names_is_allowed_and_found(self):
        qss = 'QFrame#now_playing { border-image: url("backdrop.png"); }\n' \
              "QLabel { background: url(./dot.png); }\n"
        self.publish_theme(make_zip(qss=qss, extra={"midnight/backdrop.png": PNG,
                                                    "midnight/dot.png": PNG}))
        folder = self.install_theme()
        found = theming.discover_themes()["midnight"]
        # relative names became full paths into the theme's own folder
        self.assertIn(f'url("{(folder / "backdrop.png").resolve().as_posix()}")', found.qss)
        self.assertIn(f'url("{(folder / "dot.png").resolve().as_posix()}")', found.qss)


class RefusalTests(ThemeStoreBase):
    """each way a zip can be wrong, refused with a plain line and no trace."""

    def refused(self, data: bytes, message: str, label: str = "") -> None:
        self.publish_theme(data)
        with self.assertRaises(store.StoreError, msg=label) as cm:
            self.install_theme()
        self.assertEqual(str(cm.exception), message, label)
        self.assertEqual(self.themes_left(), [], label)
        self.assertEqual(list((self.cache / "dl").glob("*")), [], label)

    def test_paths_that_climb_out_or_start_elsewhere(self):
        good = TOML.format(slug="midnight", name="m", aesthetic="modern", bg="#111122")
        for label, member in (
            ("dotdot", "midnight/../evil.png"),
            ("dotdot first", "../midnight/evil.png"),
            ("absolute", "/etc/evil.png"),
            ("backslash", "midnight\\..\\evil.png"),
            ("drive", "C:/evil.png"),
        ):
            self.refused(make_zip(only={"midnight/theme.toml": good, member: PNG}),
                         store.THEME_ESCAPES, label)

    def test_symlinks(self):
        self.refused(symlink_zip(), store.THEME_ESCAPES)

    def test_anything_but_a_toml_a_qss_and_pictures(self):
        for label, member in (
            ("script", "midnight/run.py"),
            ("shell", "midnight/install.sh"),
            ("binary", "midnight/helper.so"),
            ("font", "midnight/fonts/a.ttf"),
            ("svg", "midnight/art.svg"),
            ("nested archive", "midnight/more.zip"),
            ("no extension", "midnight/Makefile"),
            ("a second toml", "midnight/other.toml"),
            ("qss somewhere else", "midnight/extra/theme.qss"),
            ("a hidden file", "midnight/.hidden.png"),
            ("a name windows can't have", "midnight/nul.png"),
            ("a name with a colon", "midnight/a:b.png"),
            ("a name with a space", "midnight/a b.png"),
            ("too deep", "midnight/a/b/c/d.png"),
        ):
            self.refused(make_zip(extra={member: PNG}), store.THEME_FILES, label)

    def test_a_picture_has_to_be_one(self):
        self.refused(make_zip(extra={"midnight/bg.png": b"#!/bin/sh\necho hi\n"}),
                     store.THEME_FILES)
        self.refused(make_zip(extra={"midnight/bg.jpg": PNG}), store.THEME_FILES)
        self.refused(make_zip(extra={"midnight/bg.webp": b"RIFF\0\0\0\0WAVE"}), store.THEME_FILES)

    def test_the_folder_layout(self):
        good = TOML.format(slug="midnight", name="m", aesthetic="modern", bg="#111122")
        self.refused(make_zip(only={"theme.toml": good}), store.THEME_FILES, "loose at the top")
        self.refused(make_zip(only={"a/theme.toml": good, "b/other.png": PNG}),
                     store.THEME_FILES, "two folders")
        self.refused(make_zip(only={"midnight/theme.qss": QSS}), store.THEME_FILES, "no theme.toml")
        self.refused(make_zip(only={}), store.THEME_FILES, "empty")
        self.refused(make_zip(extra={"midnight/Theme.TOML": good}), store.THEME_FILES, "case twin")

    def test_sizes(self):
        with mock.patch.object(store, "THEME_IMAGE_MAX_BYTES", 100):
            self.refused(make_zip(extra={"midnight/bg.png": PNG + b"x" * 200}),
                         store.THEME_TOO_BIG, "picture")
        with mock.patch.object(store, "THEME_QSS_MAX_BYTES", 100):
            self.refused(make_zip(qss="/* " + "x" * 200 + " */"), store.THEME_TOO_BIG, "qss")
        with mock.patch.object(store, "THEME_TOML_MAX_BYTES", 100):
            self.refused(make_zip(), store.THEME_TOO_BIG, "toml")
        with mock.patch.object(store, "THEME_MAX_FILES", 2):
            self.refused(make_zip(extra={"midnight/a.png": PNG}), store.THEME_TOO_BIG, "count")
        with mock.patch.object(store, "THEME_UNPACKED_MAX_BYTES", 400):
            self.refused(make_zip(extra={"midnight/a.png": PNG + b"x" * 400}),
                         store.THEME_TOO_BIG, "total")

    def test_a_header_that_lies_about_its_size_is_damaged_not_unpacked(self):
        # a zip's declared size is a claim: the reader stops at it and the
        # checksum then fails, so the lie is a damaged download
        data = bytearray(make_zip(qss="/* " + "x" * 5000 + " */"))
        with mock.patch.object(store, "THEME_QSS_MAX_BYTES", 1000):
            # patch the declared sizes down to 10 in the local header and the directory
            for needle in (b"PK\x03\x04", b"PK\x01\x02"):
                at = 0
                while (at := data.find(needle, at)) >= 0:
                    off = at + (22 if needle == b"PK\x03\x04" else 24)
                    if int.from_bytes(data[off:off + 4], "little") > 1000:
                        data[off:off + 4] = (10).to_bytes(4, "little")
                    at += 4
            self.refused(bytes(data), store.DAMAGED)

    def test_a_toml_that_isnt_one_or_isnt_this_theme(self):
        self.refused(make_zip(toml="[meta\nname = "), store.THEME_UNREADABLE, "broken")
        self.refused(make_zip(toml='meta = "x"'), store.THEME_UNREADABLE, "meta isn't a table")
        self.refused(make_zip(slug="midnight", toml=TOML.format(
            slug="other", name="o", aesthetic="modern", bg="#111122")),
            store.THEME_MISMATCH, "another slug")

    def test_strings_that_would_break_out_of_the_stylesheet(self):
        # tokens are pasted into the qss, so one can't carry qss of its own
        for label, value in (
            ("closes the rule", "red; } QWidget { background: red"),
            ("a url", "url(/etc/passwd)"),
            ("a network url", "https://example.org/x"),
            ("an import", "@import 'x'"),
            ("a path step", "../../x"),
            ("a property setter", "qproperty-url"),
            ("an escape", "\\\\75rl(x)"),
        ):
            toml = TOML.format(slug="midnight", name="m", aesthetic="modern", bg=value)
            self.refused(make_zip(toml=toml), store.THEME_STYLE, label)
        # and the look's strings, and a table of its own
        good = TOML.format(slug="midnight", name="m", aesthetic="modern", bg="#111122")
        self.refused(make_zip(toml=good + '\n[extra]\nnote = "x } y"\n'),
                     store.THEME_STYLE, "another table")
        self.refused(make_zip(toml=good.replace('"halo"', '"url(/x)"')),
                     store.THEME_STYLE, "in the look")

    def test_the_stylesheet_stays_inside_the_theme(self):
        for label, qss in (
            ("absolute", "QWidget { background: url(/etc/passwd); }"),
            ("absolute, quoted", 'QWidget { background: url("/home/me/.ssh/id_rsa"); }'),
            ("dotdot", "QWidget { background: url(../other/bg.png); }"),
            ("dotdot, quoted", "QWidget { background: url('../bg.png'); }"),
            ("http", "QWidget { background: url(http://example.org/a.png); }"),
            ("https", 'QWidget { border-image: url("https://example.org/a.png"); }'),
            ("file", "QWidget { background: url(file:///etc/passwd); }"),
            ("drive letter", "QWidget { background: url(C:/Windows/a.png); }"),
            ("a resource of tide's", "QWidget { background: url(:/icons/a.png); }"),
            ("home", "QWidget { background: url(~/a.png); }"),
            ("a picture that isn't in the zip", "QWidget { background: url(missing.png); }"),
            ("a file that isn't a picture", "QWidget { background: url(theme.toml); }"),
            ("a token", "QWidget { background: url(@bg); }"),
            ("not plainly a url", "QWidget { background: url( a.png b ); }"),
            ("in a comment", "/* url(http://example.org/a.png) */ QWidget {}"),
            ("a different case", "QWidget { background: URL(/etc/passwd); }"),
            ("a space before the paren", "QWidget { background: url (/etc/passwd); }"),
            ("an escape", "QWidget { background: \\75rl(/etc/passwd); }"),
            ("an import", '@import "other.qss";'),
            ("a property setter", "QLabel { qproperty-text: hi; }"),
            ("a network address anywhere", "QLabel { image: x://y; }"),
        ):
            self.refused(make_zip(qss=qss, extra={"midnight/a.png": PNG}), store.THEME_STYLE, label)

    def test_the_same_checks_work_straight_on_the_qss(self):
        ok = {"a.png", "images/b.png"}
        self.assertTrue(store.qss_stays_inside("QFrame { color: red; }", ok))
        self.assertTrue(store.qss_stays_inside("QFrame { background: url(a.png); }", ok))
        self.assertTrue(store.qss_stays_inside('QFrame { background: url("images/b.png"); }', ok))
        self.assertFalse(store.qss_stays_inside("QFrame { background: url(images/../a.png); }", ok))
        self.assertFalse(store.qss_stays_inside("QFrame { background: url(//host/a.png); }", ok))


class UseTests(_FlipCase):
    """"use it": the pick the settings dialog's accept makes, look and all."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="tide-use-themes-"))
        self.themes = self.tmp / "themes"
        patch = mock.patch.object(config, "USER_THEMES_DIR", self.themes)
        patch.start()
        self.addCleanup(patch.stop)

    def put(self, slug: str, aesthetic: str, look: str = "") -> None:
        folder = self.themes / slug
        folder.mkdir(parents=True)
        (folder / "theme.toml").write_text(TOML.format(
            slug=slug, name=slug, aesthetic=aesthetic, bg="#111122").replace(
            '[look]\ncorner_style = "rounded"\nadaptive_background_style = "halo"\n',
            look), encoding="utf-8")
        (folder / store.THEME_MARKER).write_text(
            f'{{"slug": "{slug}", "version": "1.0", "sha256": ""}}')
        theming.manager().refresh()

    def test_it_lands_wearing_its_look(self):
        self.put("midnight", "modern",
                 '[look]\ncorner_style = "rounded"\nadaptive_background_style = "halo"\n'
                 'text_transition = "rise"\n')
        s = _modern_settings()
        w = self._make_window(s)
        self.assertTrue(presets.use_theme(s, "midnight", w))
        QTest.qWait(30)
        self.assertEqual((s.preset, s.theme), ("modern", "midnight"))
        self.assertEqual((s.corner_style, s.adaptive_background_style), ("rounded", "halo"))
        self.assertEqual(s.text_transition, "rise")
        self.assertEqual(s.volume, 40)                           # not a look
        self.assertEqual(s.preset_state["modern"]["theme"], "midnight")
        self.assertEqual(theming.manager().current().slug, "midnight")
        self.assertEqual(settings_module.load().theme, "midnight")

    def test_without_a_look_only_the_theme_changes(self):
        self.put("plain", "modern")
        s = _modern_settings()
        w = self._make_window(s)
        self.assertTrue(presets.use_theme(s, "plain", w))
        self.assertEqual((s.theme, s.corner_style, s.motion), ("plain", "soft", "lite"))
        self.assertEqual(s.preset_state["modern"]["theme"], "plain")

    def test_a_theme_of_the_other_personality_flips_to_it(self):
        self.put("steel", "modern", '[look]\ncorner_style = "rounded"\ntext_transition = "rise"\n')
        s = _brutalist_settings()
        w = self._make_window(s)
        self.assertTrue(presets.use_theme(s, "steel", w))
        QTest.qWait(30)
        self.assertEqual((s.preset, s.theme, s.corner_style), ("modern", "steel", "rounded"))
        self.assertEqual(s.text_transition, "rise")
        self.assertEqual(s.preset_state["brutalist"]["theme"], "gruvbox")

    def test_a_theme_that_isnt_there_is_false(self):
        s = _modern_settings()
        self.assertFalse(presets.use_theme(s, "ghost"))
        self.assertEqual(s.theme, "nord")

    def test_dropping_the_theme_in_use_falls_back_to_the_bundled_one(self):
        self.put("midnight", "modern")
        s = _modern_settings()
        s.theme = "midnight"
        presets.stash(s)
        s.preset_state["brutalist"] = {"theme": "midnight", "layout": "classic"}   # remembered too
        w = self._make_window(s)
        self.assertEqual(presets.drop_theme(s, "midnight"), "adaptive")
        self.assertEqual(s.theme, "adaptive")
        self.assertEqual(s.preset_state["modern"]["theme"], "adaptive")
        self.assertEqual(s.preset_state["brutalist"]["theme"], "brutalist-mono")
        self.assertEqual(s.preset_state["brutalist"]["layout"], "classic")
        self.assertEqual(theming.manager().current().slug, "adaptive")
        self.assertEqual(settings_module.load().theme, "adaptive")

    def test_dropping_a_theme_not_in_use_changes_nothing_live(self):
        s = _modern_settings()
        w = self._make_window(s)
        self.assertEqual(presets.drop_theme(s, "midnight"), "")
        self.assertEqual(s.theme, "nord")


class StorePageTests(ThemeStoreBase, ViewBase):
    """the controller's theme side and the store page, offscreen, one
    widget at a time."""

    def setUp(self):
        super().setUp()
        self.used = []

    def ctl(self, host=None):
        c = super().ctl(host)
        c.themes_dir = self.themes
        c._use_theme_hook = lambda slug: self.used.append(slug) or True
        return c

    def installed_theme(self, c, slug="midnight"):
        c.install_theme(slug)
        self.assertEqual(c.theme_state(slug)[0], "busy")
        self.assertTrue(_wait(lambda: c.theme_state(slug)[0] != "busy"))

    def test_states_through_install_and_remove(self):
        self.publish_theme(make_zip())
        c = self.ctl()
        self.fetched(c)
        self.assertEqual(c.theme_state("midnight"), ("install", "install"))
        self.installed_theme(c)
        self.assertEqual(c.theme_state("midnight"), ("installed", "remove"))
        self.assertIn("midnight", theming.discover_themes())
        self.assertTrue(c.remove_theme("midnight"))
        self.assertEqual(c.theme_state("midnight"), ("install", "install"))
        self.assertEqual(self.themes_left(), [])
        self.assertEqual(self.toasts[-1][0], "removed midnight")

    def test_update_shows_when_the_store_has_a_newer_one(self):
        self.publish_theme(make_zip(), version="1.0")
        c = self.ctl()
        self.fetched(c)
        self.installed_theme(c)
        self.assertEqual(c.update_count(), 0)
        self.publish_theme(make_zip(bg="#000011"), version="1.1")
        self.fetched(c)
        self.assertEqual(c.theme_state("midnight"), ("update", "update"))
        self.assertEqual(c.update_count(), 1)
        self.installed_theme(c)
        self.assertEqual(c.theme_state("midnight")[0], "installed")
        self.assertEqual(c.update_count(), 0)
        self.assertIn("#000011", (self.themes / "midnight" / "theme.toml").read_text())

    def test_a_refused_archive_says_why_and_can_be_tried_again(self):
        self.publish_theme(make_zip(extra={"midnight/run.py": "x"}))
        c = self.ctl()
        self.fetched(c)
        self.installed_theme(c)
        self.assertEqual(c.theme_state("midnight")[0], "install")
        self.assertEqual(c.theme_error("midnight"), store.THEME_FILES)
        self.assertEqual(self.themes_left(), [])

    def test_cant_says_why(self):
        self.publish_theme(make_zip(slug="nord"), slug="nord")
        c = self.ctl()
        self.fetched(c)
        self.assertEqual(c.theme_state("nord"),
                         ("cant", "tide has a theme with that name already"))

    def test_removing_the_theme_in_use_moves_to_the_bundled_one(self):
        self.publish_theme(make_zip())
        c = self.ctl()
        self.fetched(c)
        self.installed_theme(c)
        s = _modern_settings()
        s.theme = "midnight"
        presets.stash(s)
        c.host.window = mock.Mock(_settings=s)
        self.assertTrue(c.theme_in_use("midnight"))
        with mock.patch.object(settings_module, "save_fields"):
            self.assertTrue(c.remove_theme("midnight"))
        self.assertEqual(s.theme, "adaptive")
        self.assertEqual(s.preset_state["modern"]["theme"], "adaptive")
        self.assertFalse((self.themes / "midnight").exists())
        self.assertEqual(self.toasts[-1][0], "removed midnight. using adaptive again")

    def test_the_themes_chip_lists_themes_with_a_swatch_and_buttons(self):
        self.publish(self.plugin_zip())
        self.publish_theme(make_zip(), blurb="a dark one.")
        c = self.ctl()
        self.fetched(c)
        view = self.widget(store_view.StoreView(c))
        grid = view.grid
        self.assertIn("themes", grid.chips)
        grid.set_filter("themes")
        self.assertEqual(grid.cards(), [])                        # no plugin cards here
        cards = grid.theme_cards()
        self.assertEqual([k.slug for k in cards], ["midnight"])
        card = cards[0]
        self.assertEqual(card.name.text(), "midnight")
        self.assertEqual(card.swatch.colors(), ("#111122", "#222244", "#eeeeff", "#ff8800"))
        self.assertIn("someone", card.author.text.text())
        b = card.button
        self.assertEqual((b.main.isHidden(), b.use.isHidden(), b.remove.isHidden()),
                         (False, True, True))
        # install from the card
        b.main.click()
        self.assertTrue(_wait(lambda: c.theme_state("midnight")[0] == "installed"))
        self.assertEqual((b.main.isHidden(), b.use.isHidden(), b.remove.isHidden()),
                         (True, False, False))
        # "use it"
        b.use.click()
        self.assertEqual(self.used, ["midnight"])
        # remove from the card
        b.remove.click()
        self.assertEqual(c.theme_state("midnight")[0], "install")
        self.assertEqual((b.main.isHidden(), b.use.isHidden(), b.remove.isHidden()),
                         (False, True, True))
        # and the plugin chips still show plugins, not themes
        grid.set_filter("all")
        self.assertEqual(grid.theme_cards(), [])
        self.assertEqual([k.slug for k in grid.cards()], ["demo"])

    def test_installed_and_updates_chips_include_themes(self):
        self.publish_theme(make_zip(), version="1.0")
        c = self.ctl()
        self.fetched(c)
        view = self.widget(store_view.StoreView(c))
        grid = view.grid
        grid.set_filter("installed")
        self.assertEqual(grid.theme_cards(), [])
        self.installed_theme(c)
        self.assertEqual([k.slug for k in grid.theme_cards()], ["midnight"])
        self.publish_theme(make_zip(), version="1.1")
        self.fetched(c)
        grid.set_filter("updates")
        self.assertEqual([k.slug for k in grid.theme_cards()], ["midnight"])

    def test_search_and_the_empty_line(self):
        self.publish_theme(make_zip(), blurb="a dark one.")
        c = self.ctl()
        self.fetched(c)
        grid = self.widget(store_view.StoreView(c)).grid
        grid.set_filter("themes")
        grid.search.setText("dark")
        self.assertEqual(len(grid.theme_cards()), 1)
        grid.search.setText("zzz")
        self.assertEqual(grid.theme_cards(), [])
        self.assertEqual(grid.empty.text(), theming.phrase("nothing matches that."))
        self.assertEqual(grid.search.placeholderText(), theming.phrase("search themes"))
        self.assertIn("can't run code", grid.trust.text())

    def test_in_use_shows_instead_of_use_it(self):
        self.publish_theme(make_zip())
        c = self.ctl()
        self.fetched(c)
        self.installed_theme(c)
        s = _modern_settings()
        s.theme = "midnight"
        c.host.window = mock.Mock(_settings=s)
        b = store_view.ThemeButton(c, "midnight")
        self.widget(b)
        self.assertTrue(b.use.isHidden())
        self.assertEqual(b.note.text(), theming.phrase("in use"))
        self.assertFalse(b.remove.isHidden())

    def test_the_swatch_is_drawn_from_its_colours(self):
        sw = self.widget(store_view.Swatch())
        sw.set_colors(("#101820", "#203040", "#f0f0f0", "#ff8800"))
        sw.set_width(320)
        img = QImage(sw.size(), QImage.Format_ARGB32)
        sw.render(img)
        w, h = sw.width(), sw.height()
        self.assertEqual(QColor(img.pixel(int(w * 0.03), int(h * 0.5))).name(), "#101820")   # bg
        self.assertEqual(QColor(img.pixel(int(w * 0.50), int(h * 0.80))).name(), "#203040")   # panel
        self.assertEqual(QColor(img.pixel(int(w * 0.80), int(h * 0.25))).name(), "#ff8800")   # accent

    def test_a_theme_that_is_installed_is_drawn_from_its_own_tokens(self):
        self.publish_theme(make_zip(bg="#123456"), colors=["#000000", "#000000", "#ffffff", "#ffffff"])
        c = self.ctl()
        self.fetched(c)
        self.assertEqual(c.swatch("midnight"), ("#000000", "#000000", "#ffffff", "#ffffff"))
        self.installed_theme(c)
        self.assertEqual(c.swatch("midnight"), ("#123456", "#222244", "#eeeeff", "#ff8800"))

    def test_use_it_end_to_end_through_the_controller_and_a_window(self):
        # the real pick: no hook, the window's settings, the look put on
        self.publish_theme(make_zip())
        c = self.ctl()
        c._use_theme_hook = None
        self.fetched(c)
        self.installed_theme(c)
        s = _modern_settings()
        c.host.window = mock.Mock(_settings=s)
        with mock.patch.object(presets, "_push_live"), \
                mock.patch.object(settings_module, "save_fields"), \
                mock.patch.object(theming.ThemeManager, "apply"):
            self.assertTrue(c.use_theme("midnight"))
        self.assertEqual((s.theme, s.corner_style, s.adaptive_background_style),
                         ("midnight", "rounded", "halo"))


if __name__ == "__main__":
    unittest.main()
