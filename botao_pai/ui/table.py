"""上下手牌、居中的 13 牌槽和左右两侧的实录信息。"""

from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPaintEvent, QRadialGradient
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from ..application import PositionInfo
from ..domain import RANKS, Action
from ..domain.model import HAND_SLOTS, hand_index
from .card import CARD_STYLE, CardButton
from .notation import PLAYER, location
from .theme import DESK, RUBY
from .widgets import label, set_role

TABLE_STYLE = (
    CARD_STYLE
    + """
QLabel[role="name"] { color: #B1C2D4; font-size: 14px; }
QLabel[role="active"] { color: #7DE2EA; font-size: 14px; font-weight: 600; }
QLabel[role="number"], QLabel[role="activeScore"] { font: 700 27px "Segoe UI"; }
QLabel[role="activeScore"] { color: #7DE2EA; }
QLabel[role="longScore"] { font: 700 18px "Segoe UI"; }
QLabel[role="actor"] { color: #7DE2EA; font-size: 12px; }
QLabel[role="context"] { color: #D1DEEC; font-size: 12px; }
QPushButton[role="trade"] { font-size: 12px; padding: 0 3px; min-height: 18px; }
QPushButton[role="trade"]:enabled { color: #FFB6AA; }
"""
)


@dataclass(frozen=True, slots=True)
class Highlight:
    action: Action
    count: int
    delta: int
    corrected: bool = False


class Table(QFrame):
    hand_selected = Signal(int)
    target_selected = Signal(str)
    dropped = Signal(int, str)

    def __init__(self) -> None:
        super().__init__()
        self.setStyleSheet(TABLE_STYLE)
        self.setMinimumSize(634, 208)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 10, 18, 10)
        layout.setSpacing(8)
        self.names: dict[str, QLabel] = {}
        self.scores: dict[str, QLabel] = {}
        self.deltas: dict[str, QLabel] = {}
        self.actors: dict[str, QLabel] = {}
        self.details: dict[str, QVBoxLayout] = {}
        self.hands: dict[str, list[CardButton]] = {}
        self.board: dict[str, CardButton] = {}
        layout.addLayout(self._hand("opponent"), 2)
        board = QHBoxLayout()
        board.setSpacing(5)
        for rank in RANKS:
            slot = CardButton(board=True)
            slot.setObjectName(f"board_{rank}")
            slot.clicked.connect(partial(self.target_selected.emit, rank))
            self.board[rank] = slot
            board.addWidget(slot, 1)
        layout.addLayout(board, 3)
        layout.addLayout(self._hand("me"), 2)

    def paintEvent(self, event: QPaintEvent) -> None:
        with QPainter(self) as p:
            light = QRadialGradient(self.rect().center(), self.width() * 0.6)
            light.setColorAt(0, QColor("#172D42"))
            light.setColorAt(1, QColor(DESK))
            p.fillRect(self.rect(), light)
            edge = QLinearGradient(0, 0, self.width(), 0)
            edge.setColorAt(0, QColor("#462738"))
            edge.setColorAt(0.5, QColor(RUBY))
            edge.setColorAt(1, QColor("#462738"))
            for y in (0, self.height() - 2):
                p.fillRect(0, y, self.width(), 2, edge)

    def _hand(self, player: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(0)
        left = QVBoxLayout()
        left.setSpacing(0)
        left.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        score_line = QHBoxLayout()
        score_line.setSpacing(5)
        name = self.names[player] = label(PLAYER[player], "name")
        name.setFixedWidth(45)
        score = self.scores[player] = label("", "number")
        change = self.deltas[player] = label("", "accent")
        change.hide()
        for view in (name, score, change):
            score_line.addWidget(view)
        score_line.addStretch()
        left.addLayout(score_line)
        actor = self.actors[player] = label("", "actor")
        left.addWidget(actor)
        row.addLayout(left, 1)
        hand = self.hands[player] = []
        deck = QWidget()
        deck.setFixedWidth(328)
        cards = QHBoxLayout(deck)
        cards.setContentsMargins(0, 0, 0, 0)
        cards.setSpacing(8)
        for index in HAND_SLOTS:
            card = CardButton(board=False)
            card.setObjectName(f"{player}_{index}")
            card.clicked.connect(partial(self.hand_selected.emit, index))
            card.dropped.connect(partial(self._drop, index))
            hand.append(card)
            cards.addWidget(card, 1)
        row.addWidget(deck)
        meta = self.details[player] = QVBoxLayout()
        meta.setAlignment(Qt.AlignmentFlag.AlignCenter)
        meta.setSpacing(1)
        row.addLayout(meta, 1)
        return row

    def _drop(self, index: int, end: QPoint) -> None:
        for rank, cell in self.board.items():
            if cell.rect().contains(cell.mapFromGlobal(end)):
                self.dropped.emit(index, rank)
                return

    def show_position(
        self,
        info: PositionInfo,
        selected: int | None,
        editable: bool,
        suggestion: Action | None = None,
        sources: tuple[int, ...] = (),
        recent: Highlight | None = None,
        *,
        reviewing: bool = False,
    ) -> None:
        state = info.state
        if (
            not editable
            or selected is not None
            or (sources and suggestion and suggestion.hand_slot not in sources)
        ):
            suggestion = None
        for player, hand in self.hands.items():
            active = player == state.active_player
            live = active and not reviewing
            set_role(self.names[player], "active" if live else "name")
            self.names[player].setText(("◆ " if live else "   ") + PLAYER[player])
            score = str(state.scores[player])
            self.scores[player].setText(score)
            set_role(
                self.scores[player],
                "longScore" if len(score) > 3 else "activeScore" if live else "number",
            )
            actor = recent is not None and recent.action.actor == player
            points = recent.delta if recent and actor and not recent.corrected else 0
            change = self.deltas[player]
            change.setText(f"{points:+d}".replace("-", "−"))
            set_role(change, "accent" if points > 0 else "danger")
            change.setVisible(bool(points))
            for index, card in enumerate(hand, 1):
                slot = hand_index(index)
                value = state.hands[player][slot] if slot < len(state.hands[player]) else "—"
                locked = active and index in state.locked_hand_slots
                recommended = bool(active and suggestion and index == suggestion.hand_slot)
                chosen = active and index == selected
                fresh = recent and actor and index > len(hand) - recent.count
                source = active and index in sources
                role = "selected" if chosen else "source" if source else "new" if fresh else ""
                mark = (
                    "荐"
                    if recommended
                    else "可选"
                    if source
                    else "新"
                    if fresh and not chosen
                    else ""
                )
                card.display(
                    (mark, value, "已换" if locked else ""),
                    ("flag" if recommended else "source", "face", "lock"),
                    role,
                    recommended=recommended,
                    chosen=chosen,
                )
                card.setEnabled(active and editable)
                card.setAccessibleName(
                    f"{PLAYER[player]}{location(slot)} {value} {mark}"
                    + (" 已换" if locked else "")
                    + (" 已选" if chosen else "")
                    + (" 新牌" if fresh else "")
                )
                card.setToolTip(
                    f"{PLAYER[player]} {value}" + (" · 本回合不能再次单换" if locked else "")
                )
        for rank, occupant, points_at_slot in zip(
            RANKS, state.board, info.slot_scores, strict=True
        ):
            cell = self.board[rank]
            actions = [
                a
                for a in info.actions
                if a.slot_rank == rank and (selected is None or a.hand_slot == selected)
            ]
            playable = editable and bool(actions)
            target = bool(suggestion and suggestion.slot_rank == rank)
            role = (
                "joker"
                if occupant == "X"
                else "taken"
                if occupant
                else "playable"
                if playable
                else ""
            )
            mark = "可取" if occupant == "X" and playable else ""
            value = "X" if occupant == "X" else "●" if occupant else f"+{points_at_slot}"
            if recent and not recent.corrected and recent.action.slot_rank == rank:
                role = "changed" if occupant != "X" else "new"
            cell.display(
                (rank, value, mark),
                (
                    "target" if target else "pip" if occupant else "open",
                    "wild"
                    if occupant == "X"
                    else "dot"
                    if occupant
                    else "targetPoints"
                    if target
                    else "points",
                    "take",
                ),
                role,
                recommended=target,
                playable=playable,
            )
            choices = "、".join(
                dict.fromkeys(state.hands[a.actor][a.hand_slot - 1] for a in actions if a.hand_slot)
            )
            tip = f"可用{choices}" if choices else "此槽已占用" if occupant else "当前无匹配手牌"
            cell.setToolTip(f"{rank} 号槽 · {tip}" if editable else rank)
            description = "普通牌占用" if value == "●" else value
            cell.setAccessibleName(
                f"{rank} 号槽 {description}"
                + (" 推荐" if target else "")
                + (f" {mark} 可用{choices}" if playable else "")
            )
            cell.setEnabled(playable)
