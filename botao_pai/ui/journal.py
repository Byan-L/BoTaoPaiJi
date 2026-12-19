"""只读回看与牌数核对。选择历史行不会移动存档游标。"""

from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QListWidgetItem,
    QVBoxLayout,
)

from ..application import MatchSession
from ..domain import CARDS, GameState, preview_action
from .moves import action_text
from .notation import PLAYER
from .widgets import SidebarList, button, label, set_role


def inventory_text(state: GameState) -> str:
    discards = sum(state.discarded_by_rank)
    if state.history_mode == "full":
        return f"余牌 {state.remaining_count} 张　·　弃牌 {discards} 张"
    unseen = sum(state.unseen_by_rank)
    result = f"未见 {unseen} 张　·　已知弃牌 {discards} 张"
    if state.remaining_count is not None:
        result += f"\n漏记 {state.unknown_discard_count} 张　·　余牌 {state.remaining_count} 张"
    return result


class Journal(QFrame):
    selected = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "panel")
        self.setMinimumWidth(256)
        self.setMaximumWidth(320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        top = QHBoxLayout()
        top.addWidget(label("对局记录", "title"))
        top.addStretch()
        self.count = label("", "muted")
        top.addWidget(self.count)
        layout.addLayout(top)
        self.rows = SidebarList()
        self.rows.setAccessibleName("选择动作查看该步完成后的局面")
        self.rows.setMinimumHeight(70)
        self.rows.currentRowChanged.connect(self.selected)
        layout.addWidget(self.rows, 1)
        line = QHBoxLayout()
        self.history = label()
        line.addWidget(self.history)
        line.addStretch()
        self.check = button("牌数核对")
        self.check.clicked.connect(self._details)
        line.addWidget(self.check)
        layout.addLayout(line)
        self.inventory = label("", "muted")
        layout.addWidget(self.inventory)
        self.state: GameState

    def refresh(self, session: MatchSession) -> None:
        record = session.record
        self.count.setText(f"当前 {record.cursor} / {len(record.events)} 步")
        with QSignalBlocker(self.rows):
            self.rows.clear()
            start = record.states[0]
            self.rows.addItem(f"起始牌面　{start.scores.me} 比 {start.scores.opponent}")
            for event in record.events:
                index = event.event_index
                action = event.action
                before = record.states[index - 1]
                after = record.states[index]
                preview = preview_action(replace(session.snapshot, state=before), action)
                change = f"{preview.score_delta:+d} 分"
                draws = "补 " + " ".join(event.drawn_cards) if event.drawn_cards else "无补牌"
                prefix = f"{index:02d}  {PLAYER[action.actor]}{action_text(before, action)}"
                scores = f"{after.scores.me} 比 {after.scores.opponent}"
                if index > record.cursor:
                    prefix += " · 待重做"
                row = QListWidgetItem(f"{prefix}\n{change}　{draws}　{scores}")
                row.setToolTip(row.text())
                self.rows.addItem(row)
            self.highlight(record.cursor)

    def highlight(self, index: int) -> None:
        with QSignalBlocker(self.rows):
            self.rows.setCurrentRow(index)
            self.rows.scrollToItem(self.rows.item(index))

    def show_inventory(self, state: GameState) -> None:
        self.state = state
        full = state.history_mode == "full"
        self.history.setText("记录完整" if full else "记录有遗漏")
        set_role(self.history, "accent" if full else "warning")
        self.inventory.setText(inventory_text(state))

    def _details(self) -> None:
        dialog = QDialog(self)
        dialog.setWindowTitle("牌数核对")
        layout = QVBoxLayout(dialog)
        state = self.state
        full = state.history_mode == "full"
        layout.addWidget(label(inventory_text(state), "title"))
        grid = QGridLayout()
        layout.addLayout(grid)
        for row, heading in enumerate(("牌面", "已知弃牌", "余牌" if full else "未见牌")):
            grid.addWidget(label(heading, "muted"), row, 0)
        for col, items in enumerate(
            zip(CARDS, state.discarded_by_rank, state.unseen_by_rank, strict=True), 1
        ):
            for row, item in enumerate(items):
                cell = label(str(item), "title" if row == 0 else "")
                cell.setMinimumWidth(32)
                cell.setAlignment(Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(cell, row, col)
        if not full:
            layout.addWidget(label("牌堆组成未知，未见牌可能包含漏记的弃牌。", "warning"))
        layout.addWidget(
            label("按 56 张共享牌、无放回、弃牌不回收核对。重洗规则尚未确认。", "muted")
        )
        close = button("关闭")
        close.clicked.connect(dialog.accept)
        layout.addWidget(close, 0, Qt.AlignmentFlag.AlignRight)
        dialog.exec()
