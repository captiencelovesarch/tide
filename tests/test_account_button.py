"""The rail's account button: sign in when signed out, the account's
picture and a sign-out menu when signed in.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_account_button.py
"""
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tide import theming  # noqa: E402
from tide.playback import MpvBackend, PlaybackRouter  # noqa: E402
from tide.sources.base import NullSource  # noqa: E402
from tide.ui.account_button import AccountButton, short_name  # noqa: E402


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv[:1])


def _picture() -> QImage:
    image = QImage(96, 64, QImage.Format_ARGB32)
    image.fill(QColor("#c0392b"))
    return image


class _Case(unittest.TestCase):
    THEME = "nord"

    def setUp(self) -> None:
        self.app = _app()
        self._sheet = mock.patch.object(self.app, "setStyleSheet")
        self._sheet.start()
        self.addCleanup(self._sheet.stop)
        theming.manager().refresh()
        theming.manager().apply(self.THEME)


class ButtonTest(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.btn = AccountButton()
        self.ins, self.outs = [], []
        self.btn.sign_in_requested.connect(lambda: self.ins.append(1))
        self.btn.sign_out_requested.connect(lambda: self.outs.append(1))

    def test_signed_out_it_says_sign_in_and_asks_for_one(self) -> None:
        self.assertEqual(self.btn.text(), "sign in")
        self.assertIn("sign in", self.btn.toolTip())
        self.btn.click()
        self.assertEqual((len(self.ins), len(self.outs)), (1, 0))

    def test_signed_in_it_shows_the_first_name_and_the_picture(self) -> None:
        self.btn.set_account(True, "Sam Example")
        self.assertEqual(self.btn.text(), "sam")
        self.assertIn("Sam Example", self.btn.toolTip())
        self.assertFalse(self.btn.has_picture())
        self.btn.set_picture(_picture())
        self.assertTrue(self.btn.has_picture())
        icon = self.btn.icon()
        self.assertFalse(icon.isNull())
        size = self.btn.iconSize()
        self.assertEqual(size.width(), size.height())
        # round in modern: a corner pixel is clear, the middle is the picture
        shown = icon.pixmap(size).toImage()
        self.assertEqual(shown.pixelColor(0, 0).alpha(), 0)
        middle = shown.pixelColor(shown.width() // 2, shown.height() // 2)
        self.assertGreater(middle.red(), 150)

    def test_the_menu_names_the_account_and_signs_out(self) -> None:
        self.btn.set_account(True, "Sam Example")
        menu = self.btn.build_menu()
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertEqual([l.lower() for l in labels], ["sam example", "sign out"])
        self.assertFalse(menu.actions()[0].isEnabled())
        menu.actions()[-1].trigger()
        self.assertEqual((len(self.ins), len(self.outs)), (0, 1))
        menu.deleteLater()

    def test_signing_out_drops_the_name_and_the_picture(self) -> None:
        self.btn.set_account(True, "Sam Example")
        self.btn.set_picture(_picture())
        self.btn.set_account(False)
        self.assertEqual(self.btn.text(), "sign in")
        self.assertFalse(self.btn.has_picture())
        self.assertTrue(self.btn.icon().isNull())
        self.btn.set_picture(_picture())        # a late download: ignored
        self.assertFalse(self.btn.has_picture())

    def test_a_name_that_never_came_and_a_very_long_one(self) -> None:
        self.assertEqual(short_name(""), "account")
        self.assertEqual(short_name("  "), "account")
        self.assertEqual(short_name("Bartholomew-Maximilian Smith"), "bartholomew-m…")
        self.btn.set_account(True, "")
        self.assertEqual(self.btn.text(), "account")

    def test_folded_rail_shows_the_picture_alone(self) -> None:
        from tide.ui import nav_icons
        self.btn.setRole("row")
        self.btn.setSvgIcon(nav_icons.svg_text_for("account"))
        self.btn.setLabelHidden(True)
        self.assertEqual(self.btn.text(), "")            # signed out: the icon
        self.assertFalse(self.btn.icon().isNull())
        self.btn.set_account(True, "Sam Example")
        self.btn.set_picture(_picture())
        self.assertEqual(self.btn.text(), "")
        self.assertTrue(self.btn.has_picture())
        self.btn.set_account(False)                       # back to the icon
        self.assertFalse(self.btn.icon().isNull())
        self.assertFalse(self.btn.has_picture())


class BrutalistButtonTest(_Case):
    THEME = "brutalist-mono"

    def test_brackets_and_a_square_picture(self) -> None:
        btn = AccountButton()
        self.assertEqual(btn.text(), "[sign in]")
        btn.setIconGlyph("@")
        self.assertEqual(btn.text(), "@ [sign in]")
        btn.set_account(True, "Sam Example")
        btn.set_picture(_picture())
        self.assertEqual(btn.text(), "[sam]")             # the picture replaces the glyph
        shown = btn.icon().pixmap(btn.iconSize()).toImage()
        self.assertGreater(shown.pixelColor(0, 0).alpha(), 200)


class _FakeYt:
    slug = "ytmusic"

    def __init__(self) -> None:
        self.signed_in = True
        self.account_name = "Sam Example"
        self.account_photo = ""
        self.signed_out = 0

    def is_authenticated(self) -> bool:
        return self.signed_in

    def sign_out(self) -> None:
        self.signed_in = False
        self.signed_out += 1


class WindowTest(_Case):
    def setUp(self) -> None:
        super().setUp()
        from tide.ui.window import MainWindow
        router = PlaybackRouter()
        router.register(MpvBackend())
        self.w = MainWindow(NullSource(), router)
        self.addCleanup(self.w.close)
        self.yt = _FakeYt()
        self.reg = SimpleNamespace(get=lambda slug: self.yt if slug == "ytmusic" else None,
                                   is_enabled=lambda slug: True)
        p = mock.patch("tide.ui.window.source_registry", return_value=self.reg)
        p.start()
        self.addCleanup(p.stop)

    def test_the_button_sits_under_settings_and_is_not_a_view(self) -> None:
        col = self.w._nav_col
        order = [col.itemAt(i).widget() for i in range(col.count())]
        self.assertEqual(order.index(self.w.nav_account_btn),
                         order.index(self.w.nav_settings_btn) + 1)
        self.assertNotIn(self.w.nav_account_btn, self.w._nav_buttons.values())
        self.assertEqual(self.w.nav_account_btn.property("role"), "row")

    def test_it_follows_the_youtube_account(self) -> None:
        self.w._refresh_account()
        self.assertTrue(self.w.nav_account_btn.signed_in())
        self.assertEqual(self.w.nav_account_btn.text(), "sam")
        self.yt.signed_in = False
        self.w._refresh_account("ytmusic")
        self.assertEqual(self.w.nav_account_btn.text(), "sign in")

    def test_the_picture_comes_through_the_art_cache(self) -> None:
        self.yt.account_photo = "https://example.invalid/sam=s88"
        asked = {}

        def request(url, callback=None):
            asked["url"], asked["callback"] = url, callback
            return None
        with mock.patch("tide.ui.art_cache.cache", return_value=SimpleNamespace(request=request)):
            self.w._refresh_account()
            self.assertEqual(asked["url"], self.yt.account_photo)
            self.assertFalse(self.w.nav_account_btn.has_picture())
            asked["callback"](_picture())
            self.assertTrue(self.w.nav_account_btn.has_picture())
            # a picture that lands after a sign-out is not shown
            self.yt.signed_in = False
            self.w._refresh_account()
            asked["callback"](_picture())
            self.assertFalse(self.w.nav_account_btn.has_picture())

    def test_sign_out_from_the_menu(self) -> None:
        self.w._refresh_account()
        with mock.patch.object(self.w.source_view, "_sign_out_source",
                               side_effect=lambda slug: self.yt.sign_out()) as out, \
                mock.patch("tide.ui.toast.show_toast") as toast:
            self.w.nav_account_btn.build_menu().actions()[-1].trigger()
        out.assert_called_once_with("ytmusic")
        self.assertEqual(self.w.nav_account_btn.text(), "sign in")
        self.assertIn("signed out", toast.call_args[0][1])

    def test_sign_in_opens_the_dialog_and_then_asks_who_it_is(self) -> None:
        self.yt.signed_in = False
        self.w._refresh_account()

        def reauth(slug):
            self.yt.signed_in = True
            return True
        with mock.patch.object(self.w.source_view, "reauth_source", side_effect=reauth) as re, \
                mock.patch.object(self.w, "_run_auth_heartbeat") as beat:
            self.w.nav_account_btn.click()
            QTest.qWait(30)
        re.assert_called_once_with("ytmusic")
        beat.assert_called_once()
        self.assertTrue(self.w.nav_account_btn.signed_in())

    def test_the_folded_rail_hides_its_label_too(self) -> None:
        from tide.settings import Settings
        s = Settings()
        s.nav_icon_set = "svg"
        self.w._settings = s
        self.w.apply_nav_icons("svg")
        with mock.patch("tide.settings.save_fields"):
            self.w.toggle_nav_rail()
        self.assertEqual(self.w.nav_account_btn.text(), "")
        self.assertFalse(self.w.nav_account_btn.icon().isNull())


class SourceTest(unittest.TestCase):
    def test_the_probe_banks_the_picture_and_says_so_once(self) -> None:
        from tide.sources import ytmusic
        info = {"accountName": "Sam Example", "accountPhotoUrl": "https://example.invalid/p"}
        src = ytmusic.YTMusicSource(SimpleNamespace(get_account_info=lambda: info))
        with mock.patch.object(src, "_account_changed") as changed:
            src.probe_auth()
            src.probe_auth()
        self.assertEqual((src.account_name, src.account_photo),
                         ("Sam Example", "https://example.invalid/p"))
        changed.assert_called_once()
        with mock.patch("tide.auth.clear_saved_auth"), \
                mock.patch.object(src, "_account_changed") as changed:
            src.sign_out()
        self.assertEqual((src.account_name, src.account_photo), ("", ""))
        changed.assert_called_once()


if __name__ == "__main__":
    unittest.main()
