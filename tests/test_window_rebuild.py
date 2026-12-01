"""A look switched live to one that needs a see-through window (halo,
rounded corners) has to get a new native window: the old surface has no
alpha channel, and Qt can't add one to it.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_window_rebuild.py
"""
import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from tide import theming  # noqa: E402
from tide.playback import MpvBackend, PlaybackRouter  # noqa: E402
from tide.settings import Settings  # noqa: E402
from tide.sources.base import NullSource  # noqa: E402


class RebuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.app = QApplication.instance() or QApplication(sys.argv[:1])
        p = mock.patch.object(self.app, "setStyleSheet")
        p.start()
        self.addCleanup(p.stop)
        theming.manager().refresh()
        theming.manager().apply("nord")
        from tide.ui.window import MainWindow
        router = PlaybackRouter()
        router.register(MpvBackend())
        self.w = MainWindow(NullSource(), router)
        self.addCleanup(self.w.close)
        s = Settings()
        s.corner_style = "sharp"            # nothing asks for alpha yet
        s.adaptive_background = True
        s.adaptive_background_style = "field"
        self.w._settings = s
        self.w.set_csd_titlebar(True)
        self.w._apply_window_translucency(theming.manager().current())
        self.w.show()
        QTest.qWait(30)

    def test_qt_ignores_a_reset_of_the_same_flags(self) -> None:
        # the reason _rebuild_native_window exists
        before = int(self.w.winId())
        self.w.setWindowFlags(self.w.windowFlags())
        self.assertTrue(self.w.isVisible())
        self.assertEqual(int(self.w.winId()), before)

    def test_switching_to_halo_live_makes_a_new_window_with_alpha(self) -> None:
        self.assertFalse(self.w.testAttribute(Qt.WA_TranslucentBackground))
        before = int(self.w.winId())
        self.w._settings.adaptive_background_style = "halo"
        self.w.apply_adaptive_setting()
        self.assertTrue(self.w.testAttribute(Qt.WA_TranslucentBackground))
        QTest.qWait(50)                     # the rebuild is deferred
        self.assertTrue(self.w.isVisible())
        self.assertNotEqual(int(self.w.winId()), before)
        self.assertEqual(self.w.windowHandle().format().alphaBufferSize(), 8)
        self.assertGreater(self.w._halo.margin(), 0)

    def test_the_size_survives_the_rebuild(self) -> None:
        self.w.resize(1400, 900)
        QTest.qWait(30)
        size = (self.w.width(), self.w.height())
        before = int(self.w.winId())
        self.w._settings.corner_style = "rounded"
        self.w.apply_csd_setting()
        QTest.qWait(50)
        self.assertNotEqual(int(self.w.winId()), before)
        self.assertEqual((self.w.width(), self.w.height()), size)


if __name__ == "__main__":
    unittest.main()
