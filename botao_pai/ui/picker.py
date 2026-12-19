"""固定格草稿。待填空格与临时选中的替换目标分离，记录整次编辑前后的快照。"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import QPoint, Signal
from PySide6.QtWidgets import QGridLayout, QWidget

from ..domain import CARDS, RANKS, RuleViolationError, ValidationIssue
from .notation import location
from .widgets import DragButton, button, set_role


@dataclass(frozen=True)
class Sheet:
    cards: tuple[str, ...]
    cursor: int | None
    target: int | None = None
    board: tuple[str | None, ...] = (None,) * len(RANKS)

    @property
    def current(self) -> int | None:
        return self.cursor if self.target is None else self.target


def next_empty(cards: tuple[str, ...], start: int = 0) -> int | None:
    for i in range(start, start + len(cards)):
        if not cards[i % len(cards)]:
            return i % len(cards)
    return None


class CardPicker(QWidget):
    changed = Signal()
    invalid = Signal(object)
    chosen = Signal(str)
    located = Signal()

    def __init__(
        self,
        names: list[str],
        validate: Callable[[Sheet], None],
        *,
        opening: bool = False,
        columns: int = 14,
    ) -> None:
        super().__init__()
        self.validate = validate
        self.names = names
        self.opening = opening
        self.limits: Callable[[], tuple[int, ...]] | None = None
        self.before: list[Sheet] = []
        self.after: list[Sheet] = []
        self.slots = [DragButton() for _ in names]
        for i, cell in enumerate(self.slots):
            cell.setAccessibleName(names[i])
            cell.setToolTip(names[i])
            cell.clicked.connect(partial(self.select, i))
            cell.dropped.connect(partial(self._drop, i))
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(5)
        self.keys = {r: button(r, "key") for r in CARDS}
        self.keys["X"].setToolTip("小丑")
        for j, control in enumerate(self.keys.values()):
            grid.addWidget(control, *divmod(j, columns))
            control.clicked.connect(partial(self._pick, control.text()))
        self.single = False
        self.sheet = Sheet(("",) * len(names), 0)

    def reset(
        self,
        cards: tuple[str, ...] = (),
        board: tuple[str | None, ...] = (None,) * 13,
        *,
        single: bool = False,
    ) -> None:
        self.single = single
        cards = cards or ("",) * len(self.slots)
        self.sheet = Sheet(cards, next_empty(cards), board=board)
        self.clear_history()
        self._render()

    def clear_history(self) -> None:
        self.before.clear()
        self.after.clear()

    def _render(self) -> None:
        at = self.sheet.current
        for i, (cell, value) in enumerate(zip(self.slots, self.sheet.cards, strict=True)):
            cell.setText(value or "·")
            position = "" if self.opening and i == 0 else location((i - int(self.opening)) % 4)
            name = f"{self.names[i]} {position} {value or '待填'}"
            cell.setAccessibleName(name)
            cell.setToolTip(f"{self.names[i]} · {value or '待填'}")
            set_role(cell, "cursor" if i == at else "filled" if value else "cell")
        self.refresh_limits()
        self.changed.emit()

    def refresh_limits(self) -> None:
        at = self.sheet.current
        cards = self.sheet.cards
        limits = self.limits() if self.limits else (4,) * len(CARDS)
        for i, (rank, key) in enumerate(self.keys.items()):
            left = limits[i] - cards.count(rank) + int(at is not None and cards[at] == rank)
            invalid = self.opening and at == 0 and rank == "X"
            key.setEnabled(at is not None and not invalid and left > 0)
            explanation = (
                "开场只能选普通牌"
                if invalid
                else f"{rank} 已用尽，请核对牌面"
                if left <= 0
                else "小丑"
                if rank == "X"
                else ""
            )
            key.setToolTip(explanation)
            key.setAccessibleDescription(explanation)

    def highlight(self, rank: str) -> None:
        if rank:
            for cell, value in zip(self.slots, self.sheet.cards, strict=True):
                if rank == value:
                    set_role(cell, "conflict")

    def select(self, index: int) -> None:
        self.located.emit()
        s = self.sheet
        self.sheet = replace(s, target=None if index in (s.target, s.cursor) else index)
        self._render()

    def escape(self) -> bool:
        if self.sheet.target is None:
            return False
        self.sheet = replace(self.sheet, target=None)
        self._render()
        return True

    def _edit(self, updated: Sheet) -> None:
        try:
            self.validate(updated)
        except RuleViolationError as error:
            self.invalid.emit(error)
            return
        old = self.sheet
        if old.cards != updated.cards or old.board != updated.board:
            self.before.append(old)
            self.after.clear()
        self.sheet = updated
        self._render()

    def step(self, redo: bool) -> None:
        source, dest = (self.after, self.before) if redo else (self.before, self.after)
        if source:
            dest.append(self.sheet)
            self.sheet = source.pop()
            self._render()

    def _pick(self, rank: str) -> None:
        self.located.emit()
        if not self.keys[rank].isEnabled():
            return
        if self.single:
            self.chosen.emit(rank)
            return
        s = self.sheet
        i = s.current
        if i is None:
            return
        cards = (*s.cards[:i], rank, *s.cards[i + 1 :])
        cursor = s.cursor if s.cards[i] else next_empty(cards, i + 1)
        self._edit(replace(s, cards=cards, cursor=cursor, target=None))

    def clear_cell(self) -> None:
        s = self.sheet
        i = s.current
        if i is not None:
            self._edit(
                replace(s, cards=(*s.cards[:i], "", *s.cards[i + 1 :]), cursor=i, target=None)
            )

    def paste_opening(self, rank: str) -> None:
        s = self.sheet
        cards = (rank, *s.cards[1:])
        self._edit(replace(s, cards=cards, cursor=next_empty(cards, s.cursor or 0), target=None))

    def paste_hand(self, start: int, values: tuple[str, ...]) -> None:
        if len(values) not in (3, 4) or (len(values) == 3 and None in self.sheet.board):
            self.invalid.emit(
                RuleViolationError(
                    ValidationIssue(
                        "MISSING_STATE", "hands", "请按顺序填满 4 张，终局最后出牌方填 3 张"
                    )
                )
            )
            return
        for i, rank in enumerate(values):
            if rank not in CARDS:
                self.invalid.emit(
                    RuleViolationError(
                        ValidationIssue(
                            "INVALID_CARD", "", f"{self.names[start + i]} · 请填入 A～K 或 X"
                        )
                    )
                )
                return
        s = self.sheet
        cards = (*s.cards[:start], *values, *(("",) * (4 - len(values))), *s.cards[start + 4 :])
        self._edit(replace(s, cards=cards, cursor=next_empty(cards, s.cursor or 0), target=None))

    def mark(self, board: tuple[str | None, ...]) -> None:
        self._edit(replace(self.sheet, board=board))

    def _drop(self, source: int, end: QPoint) -> None:
        offset = int(self.opening)
        if source < offset:
            return
        for i, cell in enumerate(self.slots):
            if (i - offset) // 4 == (source - offset) // 4 and cell.rect().contains(
                cell.mapFromGlobal(end)
            ):
                self.located.emit()
                s = self.sheet
                values = list(s.cards)
                values[i], values[source] = values[source], values[i]
                cards = tuple(values)
                self._edit(
                    replace(s, cards=cards, cursor=next_empty(cards, s.cursor or 0), target=None)
                )
                return
