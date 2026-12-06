"""Picker rows with a name and a short description under it.

A choice label is written ``"vinyl\\na huge record, the cover as its
label"``: the first line names the choice, the second says what it does.
The closed combo shows only the name. Its open list shows both lines, the
second smaller and dimmer, so the description is there while you pick and
out of the way once you have.

``split`` reads a label apart, ``add`` puts one in a combo, and
``DescribedDelegate`` draws the two lines in the list.
"""
from __future__ import annotations

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPalette
from PySide6.QtWidgets import (QApplication, QComboBox, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem)

# the description of a row, next to its shown name
DESC_ROLE = Qt.UserRole + 8

# the description line's size against the name's
_SMALL = 0.86
# the description line's ink against the name's
_DIM_ALPHA = 150
# room between the two lines
_GAP = 1
# the widest a list grows to fit a description before eliding it
_MAX_LIST_WIDTH = 560


def split(label: str) -> tuple[str, str]:
    """``(name, description)``; the description is "" when there is none."""
    name, _sep, desc = str(label).partition("\n")
    return name, desc


def name_of(label: str) -> str:
    return split(label)[0]


def add(combo: QComboBox, shown: str, data=None) -> int:
    """Add a row shown as ``shown`` (already cased). Returns its index."""
    name, desc = split(shown)
    combo.addItem(name, data)
    i = combo.count() - 1
    if desc:
        describe(combo, i, desc)
    return i


def describe(combo: QComboBox, i: int, desc: str) -> None:
    """Give row ``i`` a description line, and the combo the delegate that
    draws it."""
    combo.setItemData(i, desc, DESC_ROLE)
    delegate = combo.itemDelegate()
    if not isinstance(delegate, DescribedDelegate):
        delegate = DescribedDelegate(combo)
        combo.setItemDelegate(delegate)
    view = combo.view()
    need = min(_MAX_LIST_WIDTH, delegate.desc_width(view.font(), desc))
    if need > view.minimumWidth():
        view.setMinimumWidth(need)


def set_shown(combo: QComboBox, i: int, shown: str) -> None:
    """Re-say row ``i`` (a text case change): name and description."""
    name, desc = split(shown)
    if combo.itemText(i) != name:
        combo.setItemText(i, name)
    if desc:
        describe(combo, i, desc)
    elif combo.itemData(i, DESC_ROLE):
        combo.setItemData(i, None, DESC_ROLE)


def _small_font(font: QFont) -> QFont:
    small = QFont(font)
    if font.pixelSize() > 0:
        small.setPixelSize(max(9, round(font.pixelSize() * _SMALL)))
    elif font.pointSizeF() > 0:
        small.setPointSizeF(max(7.0, font.pointSizeF() * _SMALL))
    return small


class DescribedDelegate(QStyledItemDelegate):
    """Rows with a description get two lines: the name as the style draws
    any row's text, the description under it, smaller and dimmer. Rows
    without one are drawn as usual."""

    # padding the style adds around a row's text, both sides together
    _PAD = 28

    def desc_width(self, font: QFont, desc: str) -> int:
        return QFontMetrics(_small_font(font)).horizontalAdvance(desc) + self._PAD

    def sizeHint(self, option: QStyleOptionViewItem,
                 index: QModelIndex) -> QSize:
        size = super().sizeHint(option, index)
        desc = index.data(DESC_ROLE)
        if not desc:
            return size
        small = QFontMetrics(_small_font(option.font))
        return QSize(max(size.width(), self.desc_width(option.font, desc)),
                     size.height() + small.height() + _GAP)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex) -> None:
        desc = index.data(DESC_ROLE)
        if not desc:
            super().paint(painter, option, index)
            return
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        name = opt.text
        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        text_rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemText, opt, widget)
        if text_rect.width() <= 0:
            text_rect = opt.rect.adjusted(self._PAD // 2, 0, -self._PAD // 2, 0)
        # the margin the style keeps inside that rect when it draws a
        # row's text itself, so plain rows and described rows line up
        margin = style.pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin,
                                   None, widget) + 1
        text_rect = text_rect.adjusted(margin, 0, -margin, 0)
        # the row's background and selection, without its text
        opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt,
                          painter, widget)

        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        group = (QPalette.ColorGroup.Normal
                 if opt.state & QStyle.StateFlag.State_Enabled
                 else QPalette.ColorGroup.Disabled)
        role = (QPalette.ColorRole.HighlightedText if selected
                else QPalette.ColorRole.Text)
        ink = QColor(opt.palette.color(group, role))
        dim = QColor(ink)
        dim.setAlpha(_DIM_ALPHA)

        big = QFontMetrics(opt.font)
        small_font = _small_font(opt.font)
        small = QFontMetrics(small_font)
        block = big.height() + _GAP + small.height()
        top = opt.rect.top() + max(0, (opt.rect.height() - block) // 2)
        left, width = text_rect.left(), text_rect.width()

        painter.save()
        painter.setFont(opt.font)
        painter.setPen(ink)
        painter.drawText(QRect(left, top, width, big.height()),
                         int(Qt.AlignLeft | Qt.AlignVCenter),
                         big.elidedText(name, Qt.ElideRight, width))
        painter.setFont(small_font)
        painter.setPen(dim)
        painter.drawText(QRect(left, top + big.height() + _GAP, width,
                               small.height()),
                         int(Qt.AlignLeft | Qt.AlignVCenter),
                         small.elidedText(str(desc), Qt.ElideRight, width))
        painter.restore()
