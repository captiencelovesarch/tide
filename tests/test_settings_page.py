"""Settings as a page in the main window (tide 4): reached from the
rail like the plugin store, no second window, a save / revert bar, and
leaving the page saves what's pending.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_settings_page.py
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from tide import presets, theming  # noqa: E402
from tide import settings as settings_module  # noqa: E402

from test_preset_flip import _FlipCase, _brutalist_settings  # noqa: E402
from test_theme_look import _modern_settings  # noqa: E402


class _PageCase(_FlipCase):
    def setUp(self) -> None:
        super().setUp()
        self.saved: list[tuple[str, ...]] = []
        real = settings_module.save_fields

        def _spy(s, *names):
            self.saved.append(tuple(names))
            return real(s, *names)
        mock.patch.object(settings_module, "save_fields", _spy).start()

    def _open(self, settings=None):
        from tide.ui.settings import SettingsPage
        s = settings or _brutalist_settings()
        w = self._make_window(s)
        QTest.qWait(20)
        w._do_open_settings()
        QTest.qWait(20)
        page = w.settings_page
        self.assertIsInstance(page, SettingsPage)
        return s, w, page

    def _leave(self, w) -> None:
        w._switch_view("home")
        QTest.qWait(40)

    def _saved_keys(self) -> set[str]:
        return {name for call in self.saved for name in call}


class OpeningTests(_PageCase):
    def test_the_rail_button_shows_the_page_in_place(self) -> None:
        s = _brutalist_settings()
        w = self._make_window(s)
        QTest.qWait(20)
        before = set(QApplication.topLevelWidgets())
        w.nav_settings_btn.click()
        QTest.qWait(30)
        from tide.ui.settings import SettingsPage
        self.assertIsInstance(w.stack.currentWidget(), SettingsPage)
        self.assertIs(w.stack.currentWidget(), w.settings_page)
        self.assertTrue(w.nav_settings_btn.isCurrent())
        self.assertFalse(w.nav_home_btn.isCurrent())
        new = [x for x in QApplication.topLevelWidgets()
               if x not in before and x.isWindow() and not x.isHidden()]
        self.assertEqual(new, [], "settings opened a window of its own")
        self.assertFalse(any(isinstance(x, QDialog) and x.isVisible()
                             for x in QApplication.topLevelWidgets()))

    def test_the_shortcut_route_lands_on_the_same_page(self) -> None:
        s = _brutalist_settings()
        w = self._make_window(s)
        QTest.qWait(20)
        w.open_settings()
        QTest.qWait(30)
        self.assertIs(w.stack.currentWidget(), w.settings_page)
        self.assertTrue(w._settings_dialog_open)

    def test_it_opens_clean_with_the_bar_down(self) -> None:
        s, w, page = self._open()
        self.assertFalse(page.is_dirty())
        self.assertTrue(page.pending_bar.isHidden())
        self.assertEqual(page.theme_picker.currentData(), "gruvbox")

    def test_reopening_builds_one_fresh_page(self) -> None:
        s, w, page = self._open()
        count = w.stack.count()
        self._leave(w)
        w._do_open_settings()
        QTest.qWait(20)
        self.assertIsNot(w.settings_page, page)
        self.assertEqual(w.stack.count(), count)
        self.assertIs(w.stack.currentWidget(), w.settings_page)

    def test_opening_while_up_keeps_the_page_and_its_edits(self) -> None:
        s, w, page = self._open()
        page.check_updates_toggle.toggle()
        w._do_open_settings()
        QTest.qWait(20)
        self.assertIs(w.settings_page, page)
        self.assertTrue(page.is_dirty())


class CommitTests(_PageCase):
    def test_a_change_raises_the_bar_and_save_commits_it(self) -> None:
        s, w, page = self._open()
        want = not s.check_updates
        page.check_updates_toggle.setChecked(want)
        self.assertTrue(page.is_dirty())
        self.assertFalse(page.pending_bar.isHidden())
        self.assertEqual(s.check_updates, not want, "a pending edit leaked")
        with mock.patch.object(w, "run_live_appliers") as appliers:
            page.save_btn.click()
            self.assertEqual(appliers.call_count, 0,
                             "save ran inside the click emission")
            QTest.qWait(30)
            appliers.assert_called_once_with(("check_updates",))
        self.assertEqual(s.check_updates, want)
        self.assertIn(("check_updates",), self.saved)
        self.assertEqual(settings_module.load().check_updates, want)
        self.assertFalse(page.is_dirty())
        self.assertTrue(page.pending_bar.isHidden())
        self.assertIs(w.stack.currentWidget(), page, "save left the page")

    def test_leaving_with_unsaved_changes_saves_them(self) -> None:
        s, w, page = self._open()
        want = not s.mini_ticker
        page.mini_ticker_toggle.setChecked(want)
        with mock.patch.object(w, "run_live_appliers") as appliers:
            self._leave(w)
            appliers.assert_called_once_with(("mini_ticker",))
        self.assertEqual(s.mini_ticker, want)
        self.assertEqual(settings_module.load().mini_ticker, want)
        self.assertFalse(w._settings_dialog_open)
        self.assertIsNone(w._settings_before_dialog)

    def test_leaving_clean_saves_nothing(self) -> None:
        s, w, page = self._open()
        with mock.patch.object(w, "run_live_appliers") as appliers:
            self._leave(w)
            appliers.assert_not_called()
        self.assertEqual(self.saved, [])

    def test_a_kept_theme_preview_commits_on_leave(self) -> None:
        s, w, page = self._open()
        page.theme_picker.setCurrentIndex(page.theme_picker.findData("storm"))
        self.assertEqual(theming.manager().current().slug, "storm")
        self.assertEqual(s.theme, "gruvbox")
        self._leave(w)
        self.assertEqual(s.theme, "storm")
        self.assertEqual(theming.manager().current().slug, "storm")
        self.assertEqual(s.preset_state["brutalist"]["theme"], "storm")


class RevertTests(_PageCase):
    def test_revert_puts_a_theme_preview_back(self) -> None:
        s, w, page = self._open()
        page.theme_picker.setCurrentIndex(page.theme_picker.findData("storm"))
        self.assertEqual(theming.manager().current().slug, "storm")
        page.revert_btn.click()
        QTest.qWait(20)
        self.assertEqual(theming.manager().current().slug, "gruvbox")
        self.assertEqual(page.theme_picker.currentData(), "gruvbox")
        self.assertFalse(page.is_dirty())
        self.assertTrue(page.pending_bar.isHidden())
        self._leave(w)
        self.assertEqual(s.theme, "gruvbox")
        self.assertEqual(self.saved, [], "a reverted preview got saved")

    def test_esc_is_revert(self) -> None:
        s, w, page = self._open()
        page.check_updates_toggle.toggle()
        page.theme_picker.setCurrentIndex(page.theme_picker.findData("storm"))
        QTest.keyClick(page, Qt.Key_Escape)
        self.assertFalse(page.is_dirty())
        self.assertEqual(theming.manager().current().slug, "gruvbox")
        self._leave(w)
        self.assertEqual(self.saved, [])

    def test_revert_goes_back_to_the_last_save_not_the_open(self) -> None:
        s, w, page = self._open()
        page.theme_picker.setCurrentIndex(page.theme_picker.findData("storm"))
        page._on_save()
        page.theme_picker.setCurrentIndex(
            page.theme_picker.findData("brutalist-mono"))
        page.revert()
        self.assertEqual(theming.manager().current().slug, "storm")
        self.assertEqual(s.theme, "storm")


class ThemePreviewTests(_PageCase):
    def test_cross_personality_browsing_flips_once_on_commit(self) -> None:
        s, w, page = self._open()
        page.theme_show_all_toggle.setChecked(True)
        with mock.patch.object(w, "switch_preset",
                               wraps=w.switch_preset) as spy:
            # arrowing through the other side's themes previews each one
            for slug in ("nord", "undertow", "nord"):
                page.theme_picker.setCurrentIndex(
                    page.theme_picker.findData(slug))
                QTest.qWait(20)
                self.assertEqual(theming.manager().current().slug, slug)
            self.assertEqual(spy.call_count, 0, "a preview flipped")
            self.assertEqual(s.preset, "brutalist")
            self._leave(w)
            self.assertEqual(spy.call_count, 1)
            self.assertEqual(spy.call_args.args, ("modern",))
        self.assertEqual(s.preset, "modern")
        self.assertEqual(s.theme, "nord")
        self.assertEqual(s.preset_state["brutalist"]["theme"], "gruvbox")

    def test_saving_a_cross_pick_rebases_the_page_on_the_new_side(self) -> None:
        s, w, page = self._open()
        page.theme_show_all_toggle.setChecked(True)
        page.theme_picker.setCurrentIndex(page.theme_picker.findData("nord"))
        page._on_save()
        QTest.qWait(30)
        self.assertEqual(s.preset, "modern")
        self.assertEqual(page.personality_picker.currentData(), "modern")
        self.assertEqual(page.theme_picker.currentData(), "nord")
        self.assertFalse(page.is_dirty(), "the flip left phantom edits")

    def test_a_previewed_look_theme_lands_its_look_only_on_commit(self) -> None:
        s = _modern_settings()
        theme = next((t for t in theming.manager().list_themes()
                      if t.slug == "captience"), None)
        if theme is None or not theme.look:
            self.skipTest("the bundled captience theme isn't installed")
        with mock.patch.object(presets, "apply_look",
                               wraps=presets.apply_look) as spy:
            s, w, page = self._open(s)
            page.theme_picker.setCurrentIndex(
                page.theme_picker.findData("captience"))
            QTest.qWait(20)
            self.assertEqual(theming.manager().current().slug, "captience")
            spy.assert_not_called()
            page.revert()
            QTest.qWait(20)
            spy.assert_not_called()
            self.assertEqual(theming.manager().current().slug, "nord")
            page.theme_picker.setCurrentIndex(
                page.theme_picker.findData("captience"))
            self._leave(w)
            spy.assert_called_once()
        self.assertEqual(s.theme, "captience")
        self.assertEqual(s.adaptive_background_style,
                         theme.look["adaptive_background_style"])


class NarrowTests(_PageCase):
    def test_the_page_never_widens_the_stack(self) -> None:
        s, w, page = self._open()
        others = max(w.stack.widget(i).minimumSizeHint().width()
                     for i in range(w.stack.count())
                     if w.stack.widget(i) is not page)
        self.assertLessEqual(page.minimumSizeHint().width(), max(others, 420))


if __name__ == "__main__":
    unittest.main()
