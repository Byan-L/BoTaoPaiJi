"""开局、接入、更正与同步只编辑草稿，确认时由会话验证后切换。"""

from dataclasses import replace
from functools import partial

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..domain import (
    CARDS,
    RANKS,
    RULES,
    GameState,
    InitialState,
    RuleViolationError,
    ValidationIssue,
    validate_state,
)
from ..domain.model import COPIES
from .notation import PLAYER, conflict, describe, location, parse_board, split_cards
from .picker import CardPicker, Sheet
from .widgets import CountBox, button, label, panel, set_role


class EntryPage(QWidget):
    submitted = Signal()
    cancelled = Signal()
    changed = Signal()
    resized = Signal()

    def __init__(self, *, midgame: bool) -> None:
        super().__init__()
        self.midgame = midgame
        self.offset = 0 if midgame else 1
        self.mode = "new"
        self.base: tuple[str, int] | None = None
        page = QVBoxLayout(self)
        page.setContentsMargins(10, 7, 10, 7)
        page.setSpacing(5)
        card = panel()
        page.addWidget(card)
        form = QVBoxLayout(card)
        form.setContentsMargins(12, 8, 12, 8)
        form.setSpacing(6)
        names = [f"{p}手牌" for p in PLAYER.values() for _ in range(4)]
        if not midgame:
            names.insert(0, "开场牌")
        self.picker = CardPicker(names, self._validate_edit, opening=not midgame, columns=7)
        self.picker.changed.connect(self._render)
        self.picker.invalid.connect(self.show_error)
        top = QHBoxLayout()
        form.addLayout(top)
        self.heading = label("中途接入" if midgame else "开场牌", "title")
        top.addWidget(self.heading)
        if not midgame:
            self.picker.slots[0].setFixedWidth(65)
            top.addWidget(self.picker.slots[0])
        top.addSpacing(12)
        self.turn = label("行动方" if midgame else "先手", "muted")
        top.addWidget(self.turn)
        self.players = QButtonGroup(self)
        for i, name in enumerate(PLAYER.values()):
            control = button(name)
            self.players.addButton(control, i)
            control.setCheckable(True)
            control.setChecked(i == 0)
            top.addWidget(control)
        self.players.idClicked.connect(self._actor_changed)
        top.addStretch()
        self.join = button("中途接入", "small")
        self.open_file = button("打开存档", "small")
        self.joker = button("放 X", "small")
        self.joker.setCheckable(True)
        self.picker.located.connect(self._leave_joker)
        self.extra = button("更多信息", "small")
        self.extra.setCheckable(True)
        self.extra.toggled.connect(self._toggle_extra)
        if midgame:
            top.addWidget(self.joker)
            top.addWidget(self.extra)
        else:
            top.addWidget(self.join)
            top.addWidget(self.open_file)
        self.board: dict[str, QPushButton] = {}
        if midgame:
            row = QHBoxLayout()
            row.setSpacing(4)
            form.addLayout(row)
            for j, rank in enumerate(RANKS):
                slot = self.board[rank] = button(rank, "cell")
                row.addWidget(slot, 1)
                slot.clicked.connect(partial(self._mark, j))
        self.scores: dict[str, QSpinBox] = {}
        self.hands: dict[str, list[QPushButton]] = {}
        self.locks: dict[str, list[QPushButton]] = {}
        for player in ("opponent", "me"):
            line = QHBoxLayout()
            line.setSpacing(5)
            form.addLayout(line)
            title = label(PLAYER[player], "title")
            title.setMinimumWidth(45 if midgame else 70)
            line.addWidget(title)
            if midgame:
                score = self.scores[player] = CountBox()
                score.setRange(0, 99999)
                score.setSuffix(" 分")
                score.setAccessibleName(PLAYER[player] + "分数")
                line.addWidget(score)
            start = self._first(player)
            self.hands[player] = list(self.picker.slots[start : start + 4])
            self.locks[player] = []
            for k, cell in enumerate(self.hands[player], 1):
                line.addWidget(cell, 1)
                if midgame:
                    lock = button("未换", "small")
                    lock.setCheckable(True)
                    lock.setAccessibleName(f"{PLAYER[player]}{location(k - 1)}本回合已换")
                    lock.toggled.connect(partial(self._lock_text, lock))
                    self.locks[player].append(lock)
                    line.addWidget(lock)
        self.info = QWidget()
        if midgame:
            form.addWidget(self.info)
            self._history()
        caption = QHBoxLayout()
        form.addLayout(caption)
        self.current = label("", "accent")
        caption.addWidget(self.current)
        caption.addStretch()
        self.clear = button("清空此格", "small")
        self.clear.clicked.connect(self.picker.clear_cell)
        caption.addWidget(self.clear)
        self.typing = button("整手输入", "small")
        self.typing.setCheckable(True)
        self.typing.toggled.connect(self._typing)
        caption.addWidget(self.typing)
        self.paste_bar = QWidget()
        paste = QHBoxLayout(self.paste_bar)
        paste.setContentsMargins(0, 0, 0, 0)
        self.destination = QComboBox()
        self.destination.addItems(["我方手牌", "对方手牌", "棋盘" if midgame else "开场牌"])
        paste.addWidget(self.destination)
        self.text = QLineEdit()
        self.text.setPlaceholderText("A 10 J X" + ("　或棋盘 A 5 X@8" if midgame else ""))
        self.text.returnPressed.connect(self._paste)
        paste.addWidget(self.text, 1)
        self.apply_text = button("填入", "small")
        self.apply_text.clicked.connect(self._paste)
        paste.addWidget(self.apply_text)
        form.addWidget(self.paste_bar)
        form.addWidget(self.picker)
        self.error = label("", "error")
        self.error.setWordWrap(True)
        self.error.setCursor(Qt.CursorShape.PointingHandCursor)
        self.error.installEventFilter(self)
        self.error_index: int | None = None
        page.addWidget(self.error)
        actions = QHBoxLayout()
        page.addLayout(actions)
        self.hint = label("", "muted")
        actions.addWidget(self.hint, 1)
        self.cancel = button("取消")
        self.cancel.clicked.connect(self.cancelled)
        actions.addWidget(self.cancel)
        self.start = button("开始", "primary")
        self.start.setMinimumWidth(90)
        self.start.clicked.connect(self._submit)
        actions.addWidget(self.start)
        self.picker.limits = self._limits
        if midgame:
            self.joker.toggled.connect(self._await_joker)
            for field in self.discards:
                field.valueChanged.connect(self._refresh_keys)
        self.paste_bar.hide()
        self.info.hide()
        self.error.hide()

    def _history(self) -> None:
        layout = QVBoxLayout(self.info)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        line = QHBoxLayout()
        layout.addLayout(line)
        line.addWidget(label("已知弃牌", "accent"))
        self.history = QComboBox()
        self.history.addItems(["有遗漏", "完整"])
        line.addWidget(self.history)
        line.addWidget(label("漏记数", "muted"))
        self.missing = CountBox()
        self.missing.setRange(-1, 56)
        self.missing.setSpecialValueText("未知")
        self.history.currentIndexChanged.connect(self._history_mode)
        line.addWidget(self.missing)
        line.addStretch()
        counts = QGridLayout()
        counts.setSpacing(3)
        layout.addLayout(counts)
        self.discards = []
        for col, rank in enumerate(CARDS):
            spin = CountBox()
            spin.setRange(0, 4)
            spin.setAccessibleName("弃牌 " + rank)
            counts.addWidget(label(rank, "muted"), 0, col, Qt.AlignmentFlag.AlignCenter)
            counts.addWidget(spin, 1, col)
            self.discards.append(spin)

    def _history_mode(self) -> None:
        self.missing.setEnabled(self.history.currentIndex() == 0 and self.mode != "sync")

    def _toggle_extra(self, on: bool) -> None:
        self.info.setVisible(on)
        self.resized.emit()

    def _typing(self, on: bool) -> None:
        self.paste_bar.setVisible(on)
        self.text.clear()
        if on:
            i = self.picker.sheet.current
            dest = 2 if i is None or i < self.offset else (i - self.offset) // 4
            self.destination.setCurrentIndex(dest)
            self.text.setFocus()
        self.resized.emit()

    def _paste(self) -> None:
        text = self.text.text()
        dest = self.destination.currentIndex()
        self.error.hide()
        self._leave_joker()
        if dest != 2:
            self.picker.paste_hand(self.offset + dest * 4, split_cards(text))
        elif self.midgame:
            try:
                self.picker.mark(parse_board(text))
            except RuleViolationError as error:
                self.show_error(error)
        else:
            rank = text.strip().upper()
            if rank not in RANKS:
                self.show_error(
                    RuleViolationError(
                        ValidationIssue("INVALID_CARD", "opening_card", "请选择普通牌 A～K")
                    )
                )
            else:
                if self.picker.sheet.current != 0:
                    self.picker.select(0)
                self.picker.paste_opening(rank)
        if self.error.isHidden():
            self.text.clear()
            self.destination.setCurrentIndex((dest + 1) % 3)
        self.text.setFocus()

    def _first(self, player: str) -> int:
        return self.offset + (4 if player == "opponent" else 0)

    def _actor_changed(self) -> None:
        for player, locks in self.locks.items():
            if player != self.actor:
                for lock in locks:
                    lock.setChecked(False)
        self._render()

    @property
    def actor(self) -> str:
        return tuple(PLAYER)[self.players.checkedId()]

    def _lock_text(self, control: QPushButton, checked: bool) -> None:
        control.setText("已换" if checked else "未换")

    def _await_joker(self, enabled: bool) -> None:
        self.joker.setText("取消放 X" if enabled else "放 X")
        self.joker.setAccessibleDescription("请选择一个棋盘落点" if enabled else "")
        self.start.setEnabled(not enabled)
        self.typing.setEnabled(not enabled)
        self.paste_bar.setEnabled(not enabled)
        self._render()

    def _leave_joker(self) -> None:
        self.joker.setChecked(False)

    def _mark(self, index: int) -> None:
        board = list(self.picker.sheet.board)
        board[index] = "X" if self.joker.isChecked() else None if board[index] else RANKS[index]
        self._leave_joker()
        self.picker.mark(tuple(board))

    def reset(
        self,
        can_cancel: bool,
        state: GameState | None = None,
        *,
        mode: str = "new",
        base: tuple[str, int] | None = None,
    ) -> None:
        self.mode, self.base = mode, base
        self.cancel.setVisible(can_cancel)
        self.typing.setChecked(False)
        self._leave_joker()
        cards: tuple[str, ...] = ()
        self.players.button(
            int(state is not None and state.active_player == "opponent")
        ).setChecked(True)
        self.hint.setText(
            "开场普通牌 → 我方 → 对方"
            if not self.midgame
            else "点牌槽标记或清除 · 选「放 X」后点槽"
        )
        if self.midgame:
            self.heading.setText(
                {"correct": "更正起始牌面", "sync": "重新同步"}.get(mode, "中途接入")
            )
            self.extra.setChecked(False)
            self.history.setCurrentIndex(
                int(bool(state and state.history_mode == "full" and mode != "sync"))
            )
            self.history.setEnabled(mode != "sync")
            self._history_mode()
            unknown = state.unknown_discard_count if state and mode != "sync" else None
            self.missing.setValue(unknown if unknown is not None else -1)
            if mode == "sync":
                self.hint.setText("保留已知弃牌，漏记数未知 · 从这里独立记局")
            elif mode == "correct":
                self.hint.setText("确认时将重放全部动作，包括待重做的记录")
            for i, spin in enumerate(self.discards):
                spin.setValue(state.discarded_by_rank[i] if state else 0)
            for p in PLAYER:
                self.scores[p].setValue(state.scores[p] if state else 0)
                hand = state.hands[p] if state else ()
                cards += (*hand, *(("",) * (4 - len(hand))))
                for j, lock in enumerate(self.locks[p], 1):
                    lock.setChecked(
                        bool(state and p == state.active_player and j in state.locked_hand_slots)
                    )
        self.start.setText({"sync": "确认同步", "correct": "确认更正"}.get(mode, "开始"))
        self.picker.reset(cards, state.board if state else (None,) * 13)
        self.picker.slots[self.picker.sheet.current or 0].setFocus()

    def _limits(self) -> tuple[int, ...]:
        if not self.midgame:
            return (COPIES,) * len(CARDS)
        return tuple(
            COPIES - self.picker.sheet.board.count(rank) - field.value()
            for rank, field in zip(CARDS, self.discards, strict=True)
        )

    def _refresh_keys(self) -> None:
        self.picker.refresh_limits()
        self.picker.setEnabled(not self.joker.isChecked())
        sheet = self.picker.sheet
        for i, (rank, control) in enumerate(self.board.items()):
            target = "X" if self.joker.isChecked() else rank
            clearing = not self.joker.isChecked() and sheet.board[i] is not None
            left = self._limits()[CARDS.index(target)] - sheet.cards.count(target)
            valid = clearing or left > 0 or sheet.board[i] == target
            control.setEnabled(valid)
            control.setToolTip("" if valid else f"{target} 已用尽，请核对牌面")

    def _render(self) -> None:
        self.error.hide()
        s = self.picker.sheet
        i = s.current
        caption = "请核对牌面"
        if i is not None:
            caption = self.picker.names[i]
            if i >= self.offset:
                start = self.offset + (i - self.offset) // 4 * 4
                remaining = s.cards[start : start + 4].count("")
                if s.cards[i]:
                    caption += f" · 修改 {s.cards[i]}"
                elif remaining:
                    caption += f" · 还需 {remaining} 张"
        if self.joker.isChecked():
            caption = "放 X · 请选择棋盘落点"
        self.current.setText(caption)
        # 待放 X 与手牌编辑共用一个输入位置，取消后回到原来的待填牌。
        if i is not None:
            cell = self.picker.slots[i]
            if self.joker.isChecked():
                set_role(cell, "filled" if s.cards[i] else "cell")
            else:
                set_role(cell, "cursor")
        self.clear.setEnabled(not self.joker.isChecked() and i is not None and bool(s.cards[i]))
        if self.midgame:
            terminal = None not in s.board
            self.turn.setText("已结算" if terminal else "行动方")
            for control in self.players.buttons():
                control.setVisible(not terminal)
            for player, locks in self.locks.items():
                for k, lock in enumerate(locks):
                    value = s.cards[self._first(player) + k]
                    lock.setAccessibleName(f"{PLAYER[player]}{location(k)} {value} 本回合已换")
                    lock.setVisible(not terminal and player == self.actor)
            for j, (rank, slot) in enumerate(self.board.items()):
                card = s.board[j]
                slot.setText(f"X·{rank}" if card == "X" else f"●{rank}" if card else rank)
                set_role(slot, "filled" if card else "cell")
            self._refresh_keys()
        self.changed.emit()

    def _initial(self, s: Sheet) -> InitialState:
        hands = {p: s.cards[self._first(p) : self._first(p) + 4] for p in PLAYER}
        if not self.midgame:
            return InitialState.opening(s.cards[0], hands, self.actor)
        terminal = None not in s.board
        if terminal:
            hands = {key: tuple(filter(None, hand)) for key, hand in hands.items()}
        full = self.history.currentIndex() == 1
        missing = self.missing.value()
        return InitialState(
            board=s.board,
            hands=hands,
            scores={p: self.scores[p].value() for p in PLAYER},
            active_player=None if terminal else self.actor,
            locked_hand_slots=()
            if terminal
            else tuple(i for i, lock in enumerate(self.locks[self.actor], 1) if lock.isChecked()),
            discarded_by_rank=tuple(spin.value() for spin in self.discards),
            history_mode="full" if full else "partial",
            unknown_discard_count=0 if full else None if missing < 0 else missing,
        )

    def _validate_edit(self, s: Sheet) -> None:
        if not self.midgame and not s.cards[0]:
            initial = InitialState(
                board=(None,) * 13,
                hands={"me": s.cards[1:5], "opponent": s.cards[5:]},
                scores={"me": 0, "opponent": 0},
                active_player=self.actor,
                locked_hand_slots=(),
                discarded_by_rank=(0,) * 14,
                history_mode="full",
                unknown_discard_count=0,
            )
        else:
            initial = self._initial(s)
        for issue in validate_state(initial, RULES):
            if issue.code == "CARD_COUNT_EXCEEDED":
                # 领域层列出所有冲突位置。这里定位刚改动的格，避免误指最后统计的那张。
                previous = self.picker.sheet
                i = previous.current
                if (
                    i is not None
                    and previous.cards[i] != s.cards[i]
                    and sum(a != b for a, b in zip(s.cards, previous.cards, strict=True)) == 1
                ):
                    if self.offset and i == 0:
                        path = "opening_card"
                    else:
                        side, slot = divmod(i - self.offset, 4)
                        path = f"hands.{tuple(PLAYER)[side]}[{slot + 1}]"
                    issue = replace(issue, field_path=path)
                elif self.midgame and s.board != previous.board:
                    for j, rank in enumerate(RANKS):
                        if previous.board[j] != s.board[j] and s.board[j]:
                            issue = replace(issue, field_path=f"board[{rank}]")
                            break
                raise RuleViolationError(issue)

    def initial_state(self) -> InitialState:
        return self._initial(self.picker.sheet)

    def _submit(self) -> None:
        if self.typing.isChecked() and self.text.text().strip():
            self._paste()
            if not self.error.isHidden():
                return
        self.submitted.emit()

    def show_error(
        self, error: RuleViolationError, *, move: str = "", rank: str | None = None
    ) -> None:
        issue = error.issues[0]
        path = issue.field_path
        self.error_slot: QWidget | None = self.board.get(rank or "")
        self.error_index = self.picker.sheet.current
        if path.startswith("board[") and issue.code == "CARD_COUNT_EXCEEDED":
            self.error_slot = self.board.get(path.partition("[")[2][:-1])
            self.error_index = None
        if issue.code == "MISSING_STATE":
            for p in PLAYER:
                if path.startswith("hands." + p) and "" in self.picker.sheet.cards:
                    self.error_index = self.picker.sheet.cards.index("")
        if self.midgame and path.startswith(("discarded_by_rank", "unknown_discard_count")):
            self.extra.setChecked(True)
            if path == "unknown_discard_count":
                self.error_slot = self.missing
            elif path.endswith("]"):
                self.error_slot = self.discards[CARDS.index(path.partition("[")[2][:-1])]
        if exhausted := conflict(issue):
            self.picker.highlight(exhausted)
            for value, cell in zip(self.picker.sheet.board, self.board.values(), strict=False):
                if value == exhausted:
                    set_role(cell, "conflict")
            if self.error_index is None and path.startswith(("hands.me[", "hands.opponent[")):
                first = self._first(path.split(".")[1].split("[")[0])
                self.error_index = first + max(
                    0, min(3, int(path.partition("[")[2].rstrip("]")) - 1)
                )
        text = describe(issue)
        if move:
            text = text.replace(" · ", f" · {move} · ", 1)
        self.error.setText(text)
        self.error.show()
        if self.error_index is not None:
            self.picker.slots[self.error_index].setFocus()
        self.resized.emit()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.error and event.type() == QEvent.Type.MouseButtonRelease:
            i = self.error_index
            if i is not None:
                if i != self.picker.sheet.current:
                    self.picker.select(i)
                self.picker.slots[i].setFocus()
            elif self.error_slot is not None:
                self.error_slot.setFocus()
            elif self.board:
                self.board["A"].setFocus()
            return True
        return super().eventFilter(watched, event)
