"""桌面窗口共用控件和配色。"""

import re

from PySide6.QtCore import QPoint, QPointF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QTextCharFormat,
    QTextLayout,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QListWidget,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QStyle,
    QStyleOptionSpinBox,
    QWidget,
)

from .theme import ALERT, BAR, ICE, SUBTLE


class ScoreLine(QLabel):
    """用原生纯文本参与排版、键盘和读屏，只在绘制时单独着色分数。"""

    def __init__(self, role: str) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", role)

    def paintEvent(self, event: QPaintEvent) -> None:
        change = re.search(r"(?<!\S)[+−]\d+(?!\S)", self.text())
        if not change:
            super().paintEvent(event)
            return
        text = QTextLayout(self.text(), self.font(), self)
        color = QTextCharFormat()
        color.setForeground(QColor(ALERT if change[0][0] == "−" else ICE))
        part = QTextLayout.FormatRange()
        part.start, part.length, part.format = change.start(), len(change[0]), color
        text.setFormats([part])
        text.beginLayout()
        line = text.createLine()
        line.setNumColumns(len(self.text()))
        text.endLayout()
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            text.draw(painter, QPointF(0, (self.height() - line.height()) / 2))


class CountBox(QSpinBox):
    """沿用原生步进区域、按键和范围，用浅色箭头匹配深色输入框。"""

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        option = QStyleOptionSpinBox()
        self.initStyleOption(option)
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            for direction, part, valid in (
                (-1, QStyle.SubControl.SC_SpinBoxUp, self.value() < self.maximum()),
                (1, QStyle.SubControl.SC_SpinBoxDown, self.value() > self.minimum()),
            ):
                rect = self.style().subControlRect(
                    QStyle.ComplexControl.CC_SpinBox, option, part, self
                )
                p.fillRect(rect, QColor(BAR))
                on = valid and self.isEnabled()
                color = (ICE if self.underMouse() else SUBTLE) if on else "#53677D"
                p.setPen(QPen(QColor(color), 1.5))
                mid = rect.center()
                p.drawPolyline(
                    [mid + QPoint(x, y * direction) for x, y in ((-3, -1), (0, 2), (3, -1))]
                )


class SidebarList(QListWidget):
    def sizeHint(self) -> QSize:
        # 紧凑布局下两个列表各自滚动，避免把实录按钮挤出窗口。
        return QSize(230, self.minimumHeight())


def label(text: str = "", role: str = "") -> QLabel:
    widget = QLabel()
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)
    widget.setProperty("role", role)
    return widget


def panel(role: str = "panel") -> QFrame:
    frame = QFrame()
    frame.setProperty("role", role)
    return frame


def button(text: str, role: str = "") -> QPushButton:
    widget = QPushButton(text)
    widget.setProperty("role", role)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setAutoRepeat(False)
    return widget


def set_role(widget: QWidget, role: str) -> None:
    if widget.property("role") != role:
        widget.setProperty("role", role)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.updateGeometry()
        widget.update()


class Pages(QStackedWidget):
    """隐藏页不参与当前窗口的最小尺寸计算。"""

    def hasHeightForWidth(self) -> bool:
        return False

    def heightForWidth(self, width: int) -> int:
        return -1

    def minimumSizeHint(self) -> QSize:
        page = self.currentWidget()
        if not page:
            return QSize(0, 0)
        minimum = page.minimumSizeHint().expandedTo(page.minimumSize())
        # 提示换行时 Qt 的默认最小高度会小于牌桌各行实际需要的总和。
        # 只按照当前页的可用宽度计算，避免新提示覆盖手牌或把隐藏页算进来。
        if page.hasHeightForWidth():
            height = page.heightForWidth(max(self.width(), minimum.width()))
            minimum.setHeight(max(minimum.height(), height))
        return minimum

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        return page.sizeHint().expandedTo(page.minimumSize()) if page else QSize(0, 0)


class DragButton(QPushButton):
    """在同一窗口内从按下格定位到松开格，拖出目标区不会触发 click。"""

    dropped = Signal(QPoint)

    def __init__(self) -> None:
        super().__init__()
        self.origin: QPoint | None = None
        self.dragging = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.origin = event.globalPosition().toPoint()
            self.dragging = False

    def _moved(self, end: QPoint) -> bool:
        return self.origin is not None and (
            self.dragging
            or (end - self.origin).manhattanLength() >= QApplication.startDragDistance()
        )

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._moved(event.globalPosition().toPoint()):
            self.dragging = True
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        end = event.globalPosition().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._moved(end):
            self.setDown(False)
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.origin = None
            self.dropped.emit(end)
            event.accept()
            return
        self.origin = None
        super().mouseReleaseEvent(event)
