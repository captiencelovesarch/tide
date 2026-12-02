"""The halo's glow tile (ui/halo.py): drawn at the screen's own density,
and running on a little under the app's edge so the edge's smoothed
pixels show glow, not the desktop.

Run offscreen:  QT_QPA_PLATFORM=offscreen PYTHONPATH=src python -m pytest tests/test_halo_tile.py
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication

from tide.ui import halo

_app = QApplication.instance() or QApplication(sys.argv[:1])


def test_a_retina_tile_says_so():
    tile = halo._tile(QColor("#d4b95e"), 40, 28, 2.0)
    assert tile.devicePixelRatio() == 2.0
    assert tile.width() == 2 * (40 + 28) + 1


def test_the_glow_runs_under_the_edge():
    margin, radius = 20, 12
    tile = halo._tile(QColor("#d4b95e"), margin, radius)
    mid = margin + radius
    # up the middle column the card's edge falls between rows mid - 13
    # and mid - 12: the first row inside the card is still lit
    inside = mid - radius
    assert tile.pixelColor(mid, inside).alpha() > 200
    # well inside the card, nothing
    assert tile.pixelColor(mid, mid).alpha() == 0
