"""原生手牌和棋盘按钮。绘制提示，命中和读屏始终由整张牌负责。"""

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QResizeEvent
from PySide6.QtWidgets import QLabel, QSizePolicy

from .theme import DESK, ICE, PAPER, RUBY, SUBTLE
from .widgets import DragButton, label, set_role

CARD_STYLE = """
QPushButton[card="true"] { border: none; padding: 0; background: transparent; }
QLabel[role="face"] { color: #15263B; font: 700 26px "Segoe UI"; }
QLabel[role="narrow"] { color: #15263B; font: 700 23px "Segoe UI"; }
QLabel[role="lock"], QLabel[role="selected"] { color: #84394D; font-size: 11px; font-weight: 700; }
QLabel[role="flag"], QLabel[role="source"] {
    font-size: 11px; font-weight: 700; color: #15263B; background: #7DE2EA;
    border-bottom-right-radius: 5px; }
QLabel[role="source"] { background: #BED7E1; }
QLabel[role="pip"], QLabel[role="open"], QLabel[role="target"] {
    font: 700 18px "Segoe UI"; color: #B1C2D4; }
QLabel[role="open"] { color: #F3F0E8; }
QLabel[role="points"], QLabel[role="targetPoints"] { font: 600 14px "Segoe UI"; }
QLabel[role="dot"] { font-size: 11px; color: #B1C2D4; }
QLabel[role="wild"] { font: 700 15px "Segoe UI"; color: #FFB6AA; }
QLabel[role="take"] { color: #F3F0E8; font-size: 11px; font-weight: 600; }
QLabel[role="target"], QLabel[role="targetPoints"] { color: #7DE2EA; }
"""


class CardButton(DragButton):
    def __init__(self, *, board: bool) -> None:
        super().__init__()
        self.board = board
        self.recommended = self.playable = self.chosen = False
        self.setProperty("card", "true")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.setMinimumSize(36 if board else 76, 64 if board else 52)
        self.setMaximumHeight(88 if board else 66)
        self.parts = [self._caption() for _ in range(3)]
        self.selection = self._caption() if not board else None
        if self.selection:
            self.selection.setText("已选")
            set_role(self.selection, "selected")
            self.selection.hide()

    def _caption(self) -> QLabel:
        part = label()
        part.setParent(self)
        part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        part.setAlignment(Qt.AlignmentFlag.AlignCenter)
        return part

    def display(
        self,
        text: tuple[str, str, str],
        roles: tuple[str, str, str],
        role: str,
        *,
        recommended: bool,
        playable: bool = False,
        chosen: bool = False,
    ) -> None:
        self.recommended, self.playable, self.chosen = recommended, playable, chosen
        for part, value, style in zip(self.parts, text, roles, strict=True):
            if part.text() != value:
                part.setText(value)
            if style == "face" and value == "10" and (chosen or len(text[0]) > 1):
                style = "narrow"
            set_role(part, style)
        self.parts[0].setVisible(bool(text[0]))
        if self.selection:
            self.selection.setVisible(chosen)
        self.setProperty("role", role)
        self._arrange()
        self.update()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._arrange()

    def _arrange(self) -> None:
        width, height = self.width(), self.height()
        first, value, last = self.parts
        if self.board:
            # 三行各有独立的排版空间，取 X 不挤压点数或分值。
            y = (height - 63) // 2 if last.text() else (height - 52) // 2
            first.setGeometry(0, y, width, 25)
            value.setGeometry(0, y + 25, width, 21)
            last.setGeometry(0, height - 17, width, 17)
        else:
            first.setGeometry(2, 2, 17 if len(first.text()) <= 1 else 26, 17)
            # 带角标的两位数留出独立边距，避免压到“已选”或“可选”。
            shift = 0
            if value.text() == "10":
                shift = -6 if self.chosen else 6 if len(first.text()) > 1 else 0
            value.setGeometry(
                max(0, 2 * shift),
                (height - 36) // 2 - (5 if last.text() else 0),
                width - 2 * abs(shift),
                36,
            )
            last.setGeometry(0, height - 18, width, 17)
            if self.selection:
                self.selection.setGeometry(width - 29, 2, 27, 17)

    def hitButton(self, pos: QPoint) -> bool:
        return self.rect().contains(pos)

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(1, 1, -1, -1)
            if self.board:
                self._slot(p, rect)
            else:
                self._paper(p, rect)
            # 焦点移入不会替换原有的推荐角标或手选实框。
            if self.hasFocus():
                pen = QPen(QColor(PAPER if self.board else RUBY), 1, Qt.PenStyle.DashLine)
                p.setPen(pen)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(rect.adjusted(2, 2, -2, -2), 4, 4)

    def _slot(self, p: QPainter, rect: QRectF) -> None:
        role = self.property("role")
        bg, edge = DESK, "#71879F"
        if role in ("taken", "changed"):
            bg, edge = "#233247", "#36485E"
        elif role == "joker":
            bg, edge = "#392639", "#9E6776"
        if self.playable:
            edge = SUBTLE
        if self.recommended:
            bg, edge = "#14384A", ICE
        if self.underMouse() and self.isEnabled():
            bg = "#214459" if not self.isDown() else "#31556B"
        fresh = role in ("changed", "new")
        p.setPen(QPen(QColor("#FACB94" if fresh else edge), 2 if fresh else 1))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(rect, 5, 5)
        w, h = self.width(), self.height()
        if self.playable and not self.parts[2].text():
            p.setPen(QPen(QColor(ICE if self.recommended else PAPER), 2))
            p.drawLine(w // 2 - 7, h - 5, w // 2 + 7, h - 5)
        if self.recommended:
            p.setPen(QPen(QColor(ICE), 3))
            p.drawPolyline([QPoint(2, 13), QPoint(2, 2), QPoint(13, 2)])
            p.drawPolyline([QPoint(w - 13, h - 2), QPoint(w - 2, h - 2), QPoint(w - 2, h - 13)])

    def _paper(self, p: QPainter, rect: QRectF) -> None:
        role = self.property("role")
        border, width = "#D1D5D6", 1
        bg = PAPER
        if self.recommended or role == "source":
            border, width = ICE, 2
        if role == "new":
            border, width, bg = "#FACB94", 2, "#FFF3D8"
        if self.isEnabled() and self.underMouse():
            bg = "#E0F6F6"
        if self.chosen or self.isDown():
            border, width, bg = "#73D7E5", 2, "#D1F0F3"
        p.setPen(QPen(QColor(border), width))
        p.setBrush(QColor(bg))
        p.drawRoundedRect(rect, 5, 5)
        if self.recommended or self.chosen or role == "source":
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(RUBY if self.chosen else DESK), 1.5))
            p.drawRoundedRect(rect.adjusted(1.8, 1.8, -1.8, -1.8), 4, 4)
        elif not self.hasFocus():
            p.setPen(QPen(QColor("#ABB2B6"), 1))
            if not self.parts[0].text():
                p.drawPolyline([QPoint(6, 14), QPoint(6, 6), QPoint(14, 6)])
            p.translate(self.width(), self.height())
            p.drawPolyline([QPoint(-6, -14), QPoint(-6, -6), QPoint(-14, -6)])
