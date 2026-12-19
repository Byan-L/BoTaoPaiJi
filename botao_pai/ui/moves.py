"""实录预览绑定当前修订。按所需补牌数分别确认，手牌和建议互不代选。"""

from dataclasses import dataclass, replace
from functools import partial

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from ..application import MatchSession, PositionInfo
from ..domain import (
    Action,
    GameState,
    MatchSnapshot,
    MovePreview,
    RuleViolationError,
    preview_action,
)
from ..domain.model import hand_index
from ..domain.validation import check_draws
from .notation import PLAYER, conflict, describe, split_cards
from .picker import CardPicker, Sheet
from .widgets import Pages, ScoreLine, button, label, panel

OUTCOME = {"win": "胜利", "draw": "平局", "loss": "失败"}


def action_text(before: GameState, action: Action, *, short: bool = False) -> str:
    if action.hand_slot is None:
        return "全换"
    hand = before.hands[action.actor]
    value = hand[hand_index(action.hand_slot)]
    return {
        "trade_one": f"换 {value}",
        "take_joker": f"用 {value} 取回 X",
        "play": f"出 {value}",
        "play_joker": f"放 X 到 {action.slot_rank}",
    }[action.kind]


def delta(value: int) -> str:
    return "0" if not value else f"{value:+d}".replace("-", "−")


def consequence(move: MovePreview, action: Action) -> str:
    """采用前用与实录一致的动作预览说明需要录入的牌与行动权。"""
    draw = f"补 {move.draw_count} 张" if move.draw_count else "不补牌"
    if move.is_terminal:
        return f"{draw} · 结算"
    turn = "继续行动" if move.next_player == action.actor else "换人"
    return f"{draw} · {turn}"


@dataclass(frozen=True, slots=True)
class Draft:
    snapshot: MatchSnapshot
    action: Action
    preview: MovePreview
    correction: int | None = None


class MoveEditor(Pages):
    changed = Signal()
    selection_changed = Signal()
    return_live = Signal()
    resumed = Signal()
    editing = Signal()

    def __init__(self, session: MatchSession) -> None:
        super().__init__()
        self.session = session
        self.draft: Draft | None = None
        self.selected: int | None = None
        self.sources: tuple[int, ...] = ()
        self.target: str | None = None
        self.info: PositionInfo
        self.reviewing = False
        self.last_pick = "A"
        self.was_correction = False
        self.choices = panel("strip")
        self.addWidget(self.choices)
        choose = QHBoxLayout(self.choices)
        choose.setContentsMargins(8, 3, 8, 3)
        self.hint = label("", "accent")
        choose.addWidget(self.hint, 1)
        self.reason = label("", "context")
        self.trades = QWidget()
        buttons = QHBoxLayout(self.trades)
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(4)
        self.single = button("单换 −1", "trade")
        self.all_cards = button("全换 · 换人", "trade")
        self.single.clicked.connect(partial(self._choose, "trade_one"))
        self.all_cards.clicked.connect(partial(self._choose, "trade_all"))
        buttons.addWidget(self.single)
        buttons.addWidget(self.all_cards)
        self.pending = panel("preview")
        self.pending.setMinimumHeight(86)
        self.addWidget(self.pending)
        draft = QVBoxLayout(self.pending)
        draft.setSpacing(4)
        draft.setContentsMargins(9, 5, 9, 5)
        head = QHBoxLayout()
        self.summary = ScoreLine("accent")
        head.addWidget(self.summary)
        self.draw_label = label()
        head.addSpacing(9)
        head.addWidget(self.draw_label)
        head.addStretch()
        self.cancel_button = button("取消", "small")
        self.cancel_button.clicked.connect(self.cancel)
        self.confirm_button = button("确认", "primary")
        self.confirm_button.clicked.connect(self.confirm)
        head.addWidget(self.cancel_button)
        head.addWidget(self.confirm_button)
        draft.addLayout(head)
        self.picker = CardPicker(["新手牌"] * 4, self._validate)
        self.picker.limits = self._limits
        self.picker.chosen.connect(self._commit_one)
        self.picker.changed.connect(self._edited)
        self.picker.invalid.connect(self._show_error)
        row = QHBoxLayout()
        self.current = label("", "muted")
        row.addWidget(self.current)
        for cell in self.picker.slots:
            row.addWidget(cell, 1)
        self.clear = button("清空此格", "small")
        self.clear.clicked.connect(self.picker.clear_cell)
        row.addWidget(self.clear)
        self.typing = button("整手输入", "small")
        self.typing.setCheckable(True)
        self.typing.toggled.connect(self._typing)
        row.addWidget(self.typing)
        draft.addLayout(row)
        self.text = QLineEdit()
        self.text.setPlaceholderText("按实抽顺序输入 4 张，Enter 填入，再核对确认")
        self.text.returnPressed.connect(self._paste)
        self.text.textChanged.connect(self._confirm_state)
        draft.addWidget(self.text)
        self.text.hide()
        draft.addWidget(self.picker)
        self.error = label("", "error")
        self.error.setWordWrap(True)
        self.error.setCursor(Qt.CursorShape.PointingHandCursor)
        self.error.installEventFilter(self)
        draft.addWidget(self.error)
        self.readonly = panel("footer")
        self.readonly.setMinimumHeight(86)
        self.addWidget(self.readonly)
        review = QHBoxLayout(self.readonly)
        self.result = label("", "headline")
        review.addWidget(self.result, 1)
        self.back = button("返回当前进度", "primary")
        self.back.clicked.connect(self.return_live)
        self.again = button("再来一局", "primary")
        self.review = button("复盘")
        self.save = button("保存")
        for item in (self.back, self.again, self.review, self.save):
            review.addWidget(item)

    def reset(self, info: PositionInfo, *, reviewing: bool) -> None:
        self.picker.clear_history()
        self.typing.setChecked(False)
        self.info = info
        self.reviewing = reviewing
        self.draft = None
        self.selected = None
        self.sources = ()
        self.target = None
        state = info.state
        if reviewing or state.is_terminal:
            self.setCurrentWidget(self.readonly)
            result = OUTCOME[state.terminal_outcome] if state.terminal_outcome else "回看"
            if reviewing:
                self.result.setText("回看 · 只读")
            else:
                self.result.setText(f"{result}    {state.scores.me} 比 {state.scores.opponent}")
            self.back.setVisible(reviewing)
            for item in (self.again, self.review, self.save):
                item.setVisible(not reviewing)
        else:
            self.setCurrentWidget(self.choices)
            self._options()

    def select(self, slot: int | None) -> None:
        if self.currentWidget() != self.choices:
            return
        if slot in self.sources and self.target is not None:
            self.selected = slot
            self.select_target(self.target)
            return
        self.target = None
        self.sources = ()
        self.selected = None if self.selected == slot else slot
        self._options()
        self.selection_changed.emit()

    def _options(self) -> None:
        slot, info = self.selected, self.info
        self.single.setVisible(slot is not None)
        self.single.setEnabled(slot in info.trades.eligible_slots)
        self.all_cards.setVisible(info.trades.can_trade_all)
        self.all_cards.setEnabled(info.trades.can_trade_all)
        self.trades.setVisible(slot is not None or info.trades.can_trade_all)
        conflict = any("核实" in i.message for i in info.trades.issues)
        self.reason.setText("" if conflict else self._restriction())
        self.hint.setText("仅可取回 X 时暂禁全换，请核实规则" if conflict else "")
        self.choices.setVisible(conflict)

    def _restriction(self) -> str:
        """展示当前可做的事，保留领域层完整的校验结果。"""
        info = self.info
        state = info.state
        if info.trades.can_trade_all and len(info.actions) == 1:
            other = "对方" if state.active_player == "me" else "我方"
            return f"只能全换，换后{other}行动"
        if self.selected in state.locked_hand_slots:
            can_play = any(a.slot_rank and a.hand_slot == self.selected for a in info.actions)
            return "这张已换，仍可出牌" if can_play else "这张已换，请选其他牌"
        if state.trades_used_turn == 4:
            return "单换已用完"
        if state.trade_capacity == 0:
            return "0 分，不能单换"
        return f"可再换 {state.trade_capacity} 张"

    def select_target(self, rank: str) -> None:
        if self.currentWidget() != self.choices:
            return
        choices = [
            a
            for a in self.info.actions
            if a.slot_rank == rank and (self.selected is None or a.hand_slot == self.selected)
        ]
        if len(choices) == 1:
            self._preview(choices[0])
        elif choices:
            self.sources = tuple(a.hand_slot for a in choices if a.hand_slot is not None)
            self.target = rank
            verb = "取回 X" if choices[0].kind == "take_joker" else f"放到 {rank}"
            warning = (
                " · 暂禁全换，请核实规则"
                if any("核实" in i.message for i in self.info.trades.issues)
                else ""
            )
            self.hint.setText(f"选一张高亮的牌{verb}{warning}")
            self.choices.show()
            self.selection_changed.emit()

    def drop(self, slot: int, rank: str) -> None:
        if self.currentWidget() == self.choices:
            for action in self.info.actions:
                if action.hand_slot == slot and action.slot_rank == rank:
                    self._preview(action)
                    return

    def _choose(self, kind: str) -> None:
        slot = None if kind == "trade_all" else self.selected
        for action in self.info.actions:
            if action.kind == kind and action.hand_slot == slot:
                self._preview(action)
                return

    def adopt(self, action: Action) -> None:
        if self.currentWidget() != self.choices or self.draft or action not in self.info.actions:
            return
        snap = self.session.snapshot
        if action.actor != "me" or snap.state != self.info.state:
            return
        preview = preview_action(snap, action)
        if not preview.issues:
            self._preview(action, adopted=True)

    def correct_draw(self) -> None:
        record = self.session.record
        if self.draft or self.reviewing or not record.cursor:
            return
        event = record.events[record.cursor - 1]
        if event.drawn_cards and self.info.state == record.snapshot.state:
            self._preview(event.action, correction=record.cursor)

    def _limits(self) -> tuple[int, ...]:
        return self.draft.snapshot.state.unseen_by_rank if self.draft else (0,) * 14

    def _preview(
        self, action: Action, *, adopted: bool = False, correction: int | None = None
    ) -> None:
        if self.currentWidget() != self.choices or self.draft:
            return
        snapshot = self.session.snapshot
        old: tuple[str, ...] = ()
        if correction:
            record = self.session.record
            snapshot = replace(snapshot, state=record.states[correction - 1])
            old = record.events[correction - 1].drawn_cards
        preview = preview_action(snapshot, action)
        self.draft = Draft(snapshot, action, preview, correction)
        self.sources = ()
        self.target = None
        self.selected = None if correction else action.hand_slot
        self.editing.emit()
        if adopted and not preview.draw_count:
            self._commit(())
            return
        actor = PLAYER[action.actor]
        turn = f"{PLAYER[preview.next_player]}行动" if preview.next_player else "结算"
        if action.actor == preview.next_player:
            turn = f"{actor}继续行动"
        self.summary.setText(
            f"{actor}{action_text(snapshot.state, action)}  {delta(preview.score_delta)}  → {turn}"
        )
        if correction:
            self.summary.setText(f"更正{actor}补牌 · 原为 {' '.join(old)}")
        n = preview.draw_count
        text = f"{actor}补 {n} 张" if n else "无需补牌"
        self.draw_label.setText(text + (" · 点新牌即确认" if n == 1 else ""))
        self.confirm_button.setText("确认更正" if correction else "确认")
        self.confirm_button.setVisible(n != 1)
        self.confirm_button.setEnabled(not preview.issues)
        self.picker.setVisible(n > 0)
        self.picker.setEnabled(not preview.issues)
        for item in (self.clear, self.current, self.typing, *self.picker.slots):
            item.setVisible(n == 4)
            item.setEnabled(not preview.issues)
        self.error.hide()
        self.setCurrentWidget(self.pending)
        self.pending.setMinimumHeight({0: 86, 1: 98, 4: 139}[n])
        self.picker.reset(old if n == 4 else (), single=n == 1)
        if preview.issues:
            self._show_error(RuleViolationError(*preview.issues))
            self.cancel_button.setFocus()
        elif n:
            if old and n == 4:
                self.picker.slots[0].setFocus()
            else:
                for key in self.picker.keys.values():
                    if key.isEnabled():
                        key.setFocus()
                        break
        else:
            self.confirm_button.setFocus()

    def _confirm_state(self) -> None:
        if self.draft and self.draft.preview.draw_count == 4:
            ready = (
                all(self.picker.sheet.cards)
                or self.typing.isChecked()
                and bool(self.text.text().strip())
            )
            self.confirm_button.setEnabled(ready and not self.draft.preview.issues)

    def _typing(self, enabled: bool) -> None:
        self.text.clear()
        self.text.setVisible(enabled)
        if enabled:
            self.text.setFocus()

    def _paste(self) -> None:
        cards = split_cards(self.text.text())
        try:
            if not self.draft:
                return
            check_draws(self.draft.snapshot.state, cards, 4)
        except RuleViolationError as error:
            self._show_error(error)
            self.text.setFocus()
            self.text.selectAll()
            return
        self.picker.paste_hand(0, cards)
        self.typing.setChecked(False)

    def _edited(self) -> None:
        self.error.hide()
        sheet = self.picker.sheet
        i = sheet.current
        self.current.setText(
            f"还需 {sheet.cards.count('')} 张" if not all(sheet.cards) else "核对新手牌"
        )
        self._confirm_state()
        self.clear.setEnabled(i is not None and bool(sheet.cards[i]))
        self.selection_changed.emit()

    def _validate(self, sheet: Sheet) -> None:
        if self.draft:
            cards = tuple(filter(None, sheet.cards))
            check_draws(self.draft.snapshot.state, cards, len(cards))

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.error and event.type() == QEvent.Type.MouseButtonRelease:
            self._locate()
            return True
        return super().eventFilter(watched, event)

    def _locate(self) -> None:
        i = self.picker.sheet.current
        if i is not None:
            if self.draft and self.draft.preview.draw_count == 1:
                self.picker.keys[self.last_pick].setFocus()
            else:
                self.picker.slots[i].setFocus()

    def _show_error(self, error: RuleViolationError) -> None:
        self.picker.highlight(conflict(error.issues[0]))
        self.error.setText(describe(error.issues[0]))
        self.error.show()
        if self.draft and self.draft.preview.draw_count:
            self._locate()
        self.selection_changed.emit()

    def cancel(self) -> None:
        if self.draft:
            self.reset(self.info, reviewing=False)
            self.resumed.emit()
        elif self.selected or self.hint.text():
            self.select(None)

    def confirm(self) -> None:
        if self.typing.isChecked() and self.text.text().strip():
            self._paste()
            if self.typing.isChecked():
                return
        if self.draft and self.draft.preview.draw_count != 1:
            cards = self.picker.sheet.cards if self.draft.preview.draw_count else ()
            self._commit(tuple(filter(None, cards)))

    def _commit_one(self, rank: str) -> None:
        if self.draft and self.draft.preview.draw_count == 1:
            self.last_pick = rank
            self._commit((rank,))

    def _commit(self, cards: tuple[str, ...]) -> None:
        draft = self.draft
        if not draft or draft.preview.issues:
            return
        before = draft.snapshot
        try:
            if draft.correction is not None:
                self.session.correct_last_draw(
                    before.match_id, before.revision, draft.correction, cards
                )
            else:
                self.session.commit_action(before.match_id, before.revision, draft.action, cards)
        except RuleViolationError as error:
            if error.issues[0].code == "STALE_REVISION":
                self.draft = None
                self.changed.emit()
                self.hint.setText(describe(error.issues[0]))
                self.choices.show()
                self.selection_changed.emit()
                return
            self._show_error(error)
            return
        self.was_correction = draft.correction is not None
        self.draft = None
        self.changed.emit()
