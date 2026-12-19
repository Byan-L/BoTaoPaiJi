"""牌桌与表单共享的颜色、图标和 Qt 控件样式。"""

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF

DESK = "#0E1929"
BAR = "#16263A"
PAPER = "#F3F0E8"
INK = "#15263B"
RUBY = "#84394D"
ICE = "#7DE2EA"
SUBTLE = "#B1C2D4"
ALERT = "#FFB6AA"


def emblem() -> QIcon:
    """同一组折线适配任务栏与顶栏，边缘按图标分辨率绘制。"""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128):
        surface = QPixmap(size, size)
        surface.fill(Qt.GlobalColor.transparent)
        with QPainter(surface) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.scale(size / 24, size / 24)
            p.setPen(QPen(QColor(ICE), 1.5))
            p.setBrush(QColor(BAR))
            p.drawPolygon(
                QPolygonF([QPointF(x, y) for x, y in ((12, 1), (23, 12), (12, 23), (1, 12))])
            )
            p.setBrush(Qt.BrushStyle.NoBrush)
            for path in (((4, 9), (9, 14), (16, 7), (20, 11)), ((8, 14), (12, 18), (17, 13))):
                p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in path]))
        icon.addPixmap(surface)
    return icon


STYLE = """
* { font-family: "Microsoft YaHei UI", "Microsoft YaHei", sans-serif;
    font-size: 13px; color: #F3F0E8; }
#root, QScrollArea, QScrollArea > QWidget > QWidget { background: #0E1929; border: none; }
QFrame[role="bar"], QFrame[role="footer"] { background: #16263A; border: none; }
QFrame[role="panel"] { background: #16263A; border-radius: 7px; border: 1px solid #30465F; }
QFrame[role="preview"] { background: #16263A; border: none; }
QFrame[role="strip"] { background: #20394D; border: none; }
QFrame[role="rail"] { background: #3A4F67; border: none; }
QDialog, QMenu, QComboBox QAbstractItemView { background: #16263A; color: #F3F0E8; }
QMenu { padding: 5px; border: 1px solid #48637C; }
QMenu::item { padding: 7px 25px; }
QMenu::separator { background: #38516A; height: 1px; margin: 4px; }
QMenu::item:selected, QComboBox QAbstractItemView::item:selected {
    background: #284A5B; color: #9BEFF5; }
QMenu::item:disabled { color: #8394AA; }
QLabel { background: transparent; border: none; }
QLabel[role="brand"] { font-size: 17px; font-weight: 700; }
QLabel[role="headline"] { font-size: 21px; font-weight: 700; }
QLabel[role="title"] { font-size: 15px; font-weight: 600; }
QLabel[role="muted"], QLabel[role="inverse"] { color: #B1C2D4; font-size: 12px; }
QLabel[role="error"] { color: #FFB6AA; font-weight: 600; background: #352637; }
QLabel[role="accent"] { color: #7DE2EA; font-weight: 600; }
QLabel[role="warning"] { color: #FFB6AA; font-size: 12px; padding: 2px 6px; }
QLabel[role="danger"] { color: #FFB6AA; font-size: 16px; font-weight: 700; }
QLabel[role="time"] { color: #E7F7F9; font-family: "Consolas", "Microsoft YaHei UI";
    font-size: 16px; font-weight: 600; }
QLabel[role="odds"] { font-family: "Segoe UI", "Microsoft YaHei UI"; font-size: 16px;
    font-weight: 600; }
QPushButton, QLineEdit, QComboBox, QSpinBox { background: #1D3048; border: 1px solid #445E79;
    padding: 3px 9px; min-height: 19px; border-radius: 5px; }
QPushButton { font-weight: 600; }
QPushButton[role="small"] { font-size: 12px; padding: 2px 7px; min-height: 17px; }
QLineEdit, QComboBox { padding: 5px 9px; selection-background-color: #286172; }
QSpinBox { padding: 2px 4px; min-height: 23px; }
QPushButton:enabled:hover, QPushButton:checked { color: #B3F7FD; background: #23495B;
    border-color: #70BFCB; }
QPushButton:enabled:pressed { background: #305F6F; }
QPushButton[role="primary"]:enabled { background: #7DE2EA; color: #15263B;
    border-color: #7DE2EA; }
QPushButton[role="primary"]:enabled:hover { background: #9AF1F4; }
QPushButton[role="primary"]:enabled:pressed { background: #5EC6D1; }
QPushButton:disabled { background: #192B3F; color: #8599B0; border-color: #2E425A; }
QPushButton[role="nav"], QPushButton[role="save"], QPushButton[role="flat"] {
    background: transparent; color: #E7EFF6; border: 1px solid transparent;
    padding: 3px 6px; font-weight: 400; }
QPushButton[role="save"], QPushButton[role="flat"] { color: #B1C2D4; font-size: 12px; }
QPushButton[role="nav"]:enabled:hover, QPushButton[role="save"]:enabled:hover,
QPushButton[role="flat"]:enabled:hover { background: #283F58; color: #B0F3F7; }
QPushButton[role="nav"]:disabled { color: #7E92AA; }
QPushButton[role="nav"]:checked { background: #214758; color: #8BEFF7; }
QPushButton[role="save"][failure="true"] { color: #FFB6AA; border-color: #99596B; }
QPushButton[role="marker"] { background: #193749; color: #8FE7EF; padding: 0 5px;
    font-size: 12px; min-height: 17px; border-color: #396175; }
QPushButton[role="marker"]:hover { background: #29516A; border-color: #74CFD8; }
QPushButton[role="secondary"] { color: #9DECF4; background: #16263A; border-color: #649FAE; }
QPushButton[role="secondary"]:hover { background: #224453; }
QPushButton[role="small"]:checked { color: #15263B; background: #7DE2EA; }
QLineEdit[role="error"] { border: 1px solid #FFB6AA; background: #3A2234; }
QListWidget { background: transparent; border: none; outline: none; font-size: 13px; }
QListWidget::item { padding: 7px 5px; border-bottom: 1px solid #2D4159; }
QListWidget::item:selected { background: #234656; color: #B9FAFF; }
QListWidget::item:hover:!selected { background: #23364E; }
QListWidget QScrollBar:vertical { background: #16263A; width: 9px; }
QListWidget QScrollBar::handle:vertical { background: #58738E; min-height: 24px;
    border-radius: 4px; }
QListWidget QScrollBar::add-line:vertical, QListWidget QScrollBar::sub-line:vertical { height: 0; }
QPushButton[role="key"], QPushButton[role="cell"], QPushButton[role="cursor"],
QPushButton[role="filled"], QPushButton[role="conflict"] {
    padding: 3px 0; font-size: 16px; font-weight: 700; border-radius: 5px; }
QPushButton[role="key"]:enabled { color: #F3F0E8; background: #20364F; border-color: #45617A; }
QPushButton[role="cell"] { color: #ACC1D5; background: #101E30; border: 1px dashed #50677F; }
QPushButton[role="cursor"] { color: #B6F5F7; background: #153F51; border: 2px solid #7DE2EA; }
QPushButton[role="filled"] { color: #15263B; background: #F3F0E8; border-color: #CCCED0; }
QPushButton[role="conflict"] { background: #432535; color: #FFB6AA; border: 2px solid #FFB6AA; }
QPushButton[role="key"]:enabled:hover, QPushButton[role="filled"]:enabled:hover,
QPushButton[role="cell"]:enabled:hover { color: #C7FBFF; background: #23495B;
    border-color: #7DE2EA; }
QPushButton[role="key"]:enabled:pressed { background: #7DE2EA; color: #15263B; }
QPushButton:focus, QLineEdit:focus, QComboBox:focus, QListWidget:focus, QSpinBox:focus {
    border: 1px dashed #B1C2D4; }
QPushButton[role="filled"]:focus, QPushButton[role="primary"]:focus {
    border: 1px dashed #84394D; }
QPushButton[role="cursor"]:focus { border: 2px solid #7DE2EA; }
QToolTip { color: #F3F0E8; background: #1A3146; padding: 5px; border: 1px solid #49647E; }
"""
