"""smooth_scroll (offscreen): a wheel notch glides instead of jumping,
touchpads and the mechanical profile are left alone. Qt doesn't pass a
wheel event made in code up the parent chain, so these go to the viewport,
where a real one over the content ends up."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget)

from tide.ui import motion, smooth_scroll  # noqa: E402

_app = QApplication.instance() or QApplication([])


def wheel(target, dy: int = -120, *, pixel: int = 0, mods=Qt.NoModifier,
          phase=Qt.NoScrollPhase) -> bool:
    ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, pixel),
                     QPoint(0, dy), Qt.NoButton, mods, phase, False)
    QApplication.sendEvent(target, ev)
    return ev.isAccepted()


class SmoothScrollTest(unittest.TestCase):
    def setUp(self) -> None:
        self.addCleanup(motion.set_profile, None)
        motion.set_profile("springy")
        self.area = QScrollArea()
        self.inner = QLabel("x")
        self.inner.setFixedSize(200, 4000)
        self.area.setWidget(self.inner)
        self.area.resize(220, 300)
        self.area.show()
        _app.processEvents()
        self.addCleanup(self.area.deleteLater)
        self.smooth = smooth_scroll.install(self.area)
        self.addCleanup(self.smooth.stop)
        self.bar = self.area.verticalScrollBar()
        # what qt does on its own, and the longer notch the glide takes
        self.qt_step = QApplication.wheelScrollLines() * self.bar.singleStep()
        self.step = QApplication.wheelScrollLines() * max(
            self.bar.singleStep(), smooth_scroll._line_px())

    def glide(self, seconds: float = 0.6) -> None:
        # drive the frames by hand: the timer needs a running loop
        for _ in range(int(seconds / 0.01)):
            self.smooth._last -= 0.01
            self.smooth._tick()

    def test_a_notch_glides_to_where_qt_would_have_jumped(self) -> None:
        self.assertTrue(wheel(self.area.viewport()))
        self.assertEqual(self.bar.value(), 0)           # not there yet
        self.smooth._last -= 0.01
        self.smooth._tick()
        self.assertTrue(0 < self.bar.value() < self.step)
        self.glide()
        self.assertEqual(self.bar.value(), self.step)
        self.assertFalse(self.smooth._timer.isActive())

    def test_notches_add_up(self) -> None:
        for _ in range(3):
            wheel(self.area.viewport())
        self.glide(1.0)
        self.assertEqual(self.bar.value(), 3 * self.step)

    def test_touchpad_goes_straight_through(self) -> None:
        # fingers on a touchpad: a scroll phase, and steps far under a notch
        wheel(self.area.viewport(), dy=-120, phase=Qt.ScrollUpdate)
        self.assertGreater(self.bar.value(), 0)         # moved at once
        self.assertFalse(self.smooth._timer.isActive())
        self.bar.setValue(0)
        wheel(self.area.viewport(), dy=-30)
        self.assertGreater(self.bar.value(), 0)
        self.assertFalse(self.smooth._timer.isActive())

    def test_a_wheel_qt_calls_a_touchpad_glides(self) -> None:
        # KDE wayland: a mouse wheel, 120 a notch, no phase, reported as a
        # TouchPad device. The device check left every notch jumping.
        from PySide6.QtGui import QInputDevice, QPointingDevice
        pad = QPointingDevice("pad", 99, QInputDevice.DeviceType.TouchPad,
                              QPointingDevice.PointerType.Finger,
                              QInputDevice.Capability.Scroll, 1, 3)
        ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, -15),
                         QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                         Qt.NoScrollPhase, False, Qt.MouseEventNotSynthesized, pad)
        QApplication.sendEvent(self.area.viewport(), ev)
        self.assertEqual(self.bar.value(), 0)
        self.glide()
        self.assertEqual(self.bar.value(), self.step)

    def test_a_wayland_wheel_glides(self) -> None:
        # a mouse wheel on wayland carries pixel deltas too; taking those
        # for a touchpad left every wheel there stepping
        self.assertTrue(wheel(self.area.viewport(), pixel=-15))
        self.assertEqual(self.bar.value(), 0)
        self.glide()
        self.assertEqual(self.bar.value(), self.step)

    def test_scrolling_holds_the_text_ink_and_lets_go(self) -> None:
        from tide.ui import legibility
        self.assertFalse(legibility.coasting())
        wheel(self.area.viewport())
        self.smooth._last -= 0.01
        self.smooth._tick()
        self.assertTrue(legibility.coasting())
        self.assertTrue(smooth_scroll.gliding())
        self.glide(1.0)
        self.smooth._settle.timeout.emit()              # the bars went still
        self.assertFalse(legibility.coasting())
        self.assertFalse(smooth_scroll.gliding())

    def test_any_scrolling_holds_it_too(self) -> None:
        from tide.ui import legibility
        self.bar.setValue(200)                          # a drag, a touchpad, a key
        self.assertTrue(legibility.coasting())
        self.smooth._settle.timeout.emit()
        self.assertFalse(legibility.coasting())

    def test_mechanical_steps(self) -> None:
        motion.set_profile("mechanical")
        wheel(self.area.viewport())
        self.assertEqual(self.bar.value(), self.qt_step)
        self.assertFalse(self.smooth._timer.isActive())

    def test_someone_else_moving_the_bar_takes_over(self) -> None:
        wheel(self.area.viewport())
        self.smooth._last -= 0.01
        self.smooth._tick()
        self.bar.setValue(900)
        self.glide()
        self.assertEqual(self.bar.value(), 900)

    def test_the_wheel_still_works_after_someone_else_moved_the_bar(self) -> None:
        """it was dead on that page from then on (4.0.0)."""
        wheel(self.area.viewport())
        self.glide()
        self.bar.setValue(900)                  # a drag, a key, the page itself
        wheel(self.area.viewport())
        self.glide()
        self.assertEqual(self.bar.value(), 900 + self.step)
        wheel(self.area.viewport(), 120)
        self.glide()
        self.assertEqual(self.bar.value(), 900)

    def test_at_the_end_the_wheel_passes_on(self) -> None:
        self.assertFalse(wheel(self.area.viewport(), dy=120))     # already at the top
        self.assertEqual(self.bar.value(), 0)

    def test_install_twice_is_one_filter(self) -> None:
        self.assertIs(smooth_scroll.install(self.area), self.smooth)


class StayPutTest(unittest.TestCase):
    """press play on the home card or install in the store and the button
    is replaced. the page went to its bottom (4.0.0)."""

    def setUp(self) -> None:
        smooth_scroll.stay_put(_app)
        self.win = QWidget()
        outer = QVBoxLayout(self.win)
        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        outer.addWidget(self.area)
        inner = QWidget()
        col = QVBoxLayout(inner)
        self.card = QWidget()
        self.play = QPushButton("play", self.card)
        QVBoxLayout(self.card).addWidget(self.play)
        col.addWidget(self.card)
        for i in range(40):
            row = QLabel(f"row {i}")
            row.setMinimumHeight(60)
            col.addWidget(row)
        self.last = QPushButton("at the bottom")
        col.addWidget(self.last)
        self.area.setWidget(inner)
        self.win.resize(500, 400)
        self.win.show()
        QTest.qWaitForWindowExposed(self.win)
        self.win.activateWindow()
        self.addCleanup(self.win.deleteLater)
        self.bar = self.area.verticalScrollBar()

    def settle(self) -> None:
        for _ in range(5):
            _app.processEvents()

    def test_a_pressed_button_that_goes_away_leaves_the_page_alone(self) -> None:
        for how in ("hide", "replace"):
            with self.subTest(how):
                self.card.show()
                self.bar.setValue(0)
                QTest.mouseClick(self.play, Qt.LeftButton)
                self.settle()
                self.assertIs(_app.focusWidget(), self.play)
                if how == "hide":
                    self.card.hide()
                else:
                    self.card.setParent(None)
                self.settle()
                self.assertIs(_app.focusWidget(), self.last)    # the focus did move...
                self.assertEqual(self.bar.value(), 0)           # ...and the page didn't

    def test_tab_still_scrolls_to_where_it_lands(self) -> None:
        self.play.setFocus()
        QTest.keyClick(self.play, Qt.Key_Tab)
        self.settle()
        self.assertIs(_app.focusWidget(), self.last)
        self.assertGreater(self.bar.value(), 1000)

    def test_one_for_the_whole_app(self) -> None:
        smooth_scroll.stay_put(_app)
        self.assertEqual(len(_app.findChildren(smooth_scroll._StayPut)), 1)



if __name__ == "__main__":
    unittest.main()
