"""对局入口。所有写入统一在当前修订上完成，预览和回看只读。"""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

from . import storage
from .domain import (
    RANKS,
    RULES,
    Action,
    GameState,
    InitialState,
    MatchSnapshot,
    RuleViolationError,
    TradeOptions,
    ValidationIssue,
    apply_action,
    build_state,
    get_trade_options,
    list_legal_actions,
    score_slot,
)
from .domain.model import clean_card
from .solver import AnalysisProgress, AnalysisRequest, AnalysisResult, SearchOptions
from .storage import MatchRecord, MoveEvent
from .worker import AnalysisWorker, Message


def create_match(initial_state: InitialState) -> MatchSnapshot:
    state = build_state(initial_state, RULES)
    return MatchSnapshot(str(uuid4()), 0, RULES.ruleset_id, state)


@dataclass(frozen=True, slots=True)
class PositionInfo:
    state: GameState
    actions: tuple[Action, ...]
    trades: TradeOptions
    slot_scores: tuple[int | None, ...]

    @property
    def terminal_utility(self) -> Fraction | None:
        """只对已结算的实录比分按我方视角计值。"""
        outcome = self.state.terminal_outcome
        if outcome is None:
            return None
        return {"win": Fraction(1), "draw": Fraction(1, 2), "loss": Fraction(0)}[outcome]


def inspect_position(state: GameState) -> PositionInfo:
    """当前和回看局面共用相同的规则展示。"""
    return PositionInfo(
        state,
        tuple(list_legal_actions(state, RULES)),
        get_trade_options(state, RULES),
        tuple(
            score_slot(state.board, rank).score if occupant is None else None
            for rank, occupant in zip(RANKS, state.board, strict=True)
        ),
    )


def _replay_tail(start: GameState, events: Sequence[MoveEvent]) -> tuple[GameState, ...]:
    """在内存副本中重放到末尾。任何冲突都保留原局和待重做的部分。"""
    states = [start]
    for event in events:
        try:
            states.append(apply_action(states[-1], RULES, event.action, event.drawn_cards))
        except RuleViolationError as error:
            raise RuleViolationError(
                *(
                    replace(i, code="REPLAY_CONFLICT", event_index=event.event_index)
                    for i in error.issues
                )
            ) from error
    return tuple(states)


class MatchSession:
    """窗口线程独占。指定目录只决定自动存档位置，须另行开启保存。"""

    def __init__(self, autosave_dir: Path | None = None, *, autosave: bool = False) -> None:
        self.autosave_dir = autosave_dir
        self.autosave = autosave
        self.autosave_path: Path | None = None
        self.saved_path: Path | None = None
        self.save_error: str | None = None
        self._record: MatchRecord | None = None
        self._revisions: dict[str, int] = {}
        self._originals: list[MatchRecord] = []

    @property
    def has_match(self) -> bool:
        return self._record is not None

    @property
    def record(self) -> MatchRecord:
        if self._record is None:
            raise RuleViolationError(ValidationIssue("MISSING_STATE", "match_id", "请先建局"))
        return self._record

    @property
    def snapshot(self) -> MatchSnapshot:
        return self.record.snapshot

    def _publish(self, record: MatchRecord) -> MatchSnapshot:
        # 落盘失败不回滚确认，临时对局继续操作也不能抹掉未解决的另存失败。
        self._record = record
        self._revisions[record.match_id] = record.revision
        self.saved_path = None
        if self.autosave and self.autosave_path is not None:
            try:
                self.save_match(self.autosave_path)
            except (RuleViolationError, OSError):
                pass  # save_match 已保存错误，窗口提示另存
        return record.snapshot

    def _new_path(self) -> Path | None:
        if not self.autosave or self.autosave_dir is None:
            return None
        return self.autosave_dir / f"auto-{uuid4()}.json"

    def set_autosave(self, enabled: bool) -> None:
        if self.autosave == enabled:
            return
        self.autosave = enabled
        if enabled and self.has_match:
            self.autosave_path = self.autosave_path or self._new_path()
            self._publish(self.record)

    def _switch(self, record: MatchRecord, path: Path | None = None) -> MatchSnapshot:
        self.save_error = None
        self.autosave_path = path or self._new_path()
        return self._publish(record)

    def create_match(self, initial_state: InitialState) -> MatchSnapshot:
        first = create_match(initial_state)
        return self._switch(MatchRecord(first.match_id, 0, (first.state,)))

    @property
    def can_return(self) -> bool:
        return bool(self._originals)

    def correct_initial_state(
        self, match_id: str, expected_revision: int, initial_state: InitialState
    ) -> MatchSnapshot:
        original = self._current(match_id, expected_revision)
        first = create_match(initial_state)
        states = _replay_tail(first.state, original.events)
        self._originals.append(self._current(match_id, expected_revision))
        return self._switch(replace(original, match_id=first.match_id, states=states))

    def correct_last_draw(
        self,
        match_id: str,
        expected_revision: int,
        event_index: int,
        drawn_cards: Sequence[str],
    ) -> MatchSnapshot:
        record = self._current(match_id, expected_revision)
        if type(event_index) is not int or event_index != record.cursor or event_index <= 0:
            raise RuleViolationError(ValidationIssue("STALE_REVISION", "cursor", "请核对上一步"))
        pos = event_index - 1
        event = record.events[pos]
        if not event.drawn_cards:
            raise RuleViolationError(
                ValidationIssue("ILLEGAL_ACTION", "drawn_cards", "上一步没有补牌")
            )
        updated = apply_action(record.states[pos], RULES, event.action, drawn_cards)
        corrected = replace(event, drawn_cards=tuple(map(clean_card, drawn_cards)))
        tail = record.events[event_index:]
        states = record.states[:event_index] + _replay_tail(updated, tail)
        self._current(match_id, expected_revision)
        return self._publish(
            replace(
                record,
                revision=expected_revision + 1,
                states=states,
                events=(*record.events[:pos], corrected, *tail),
            )
        )

    def resync(
        self, match_id: str, expected_revision: int, initial_state: InitialState
    ) -> MatchSnapshot:
        original = self._current(match_id, expected_revision)
        updated = replace(initial_state, history_mode="partial", unknown_discard_count=None)
        first = self.create_match(updated)
        self._originals.append(original)
        return first

    def return_original(self) -> MatchSnapshot:
        if not self._originals:
            raise RuleViolationError(ValidationIssue("MISSING_STATE", "match_id", "没有原局"))
        record = self._originals.pop()
        # 重新接入时为返回的对局分配新修订和独立自动副本，保留原文件。
        return self._reload(record)

    def _reload(self, record: MatchRecord, path: Path | None = None) -> MatchSnapshot:
        revision = max(self._revisions.get(record.match_id, 0), record.revision) + 1
        return self._switch(replace(record, revision=revision), path)

    def load_match(self, path: Path) -> MatchSnapshot:
        # 主动打开一律视为外部样例，即使与自动文件同目录也不覆盖。
        return self._reload(storage.load_match(path))

    def resume_latest(self) -> MatchSnapshot | None:
        if not self.autosave or self.autosave_dir is None:
            return None
        latest = max(
            self.autosave_dir.glob("auto-*.json"), key=lambda p: p.stat().st_mtime_ns, default=None
        )
        return self._reload(storage.load_match(latest), latest) if latest else None

    def save_match(self, path: Path) -> Path:
        try:
            self.saved_path = storage.save_match(self.record, path)
        except (RuleViolationError, OSError) as error:
            self.save_error = str(error)
            raise
        self.save_error = None
        return self.saved_path

    def _current(self, match_id: str, expected_revision: int) -> MatchRecord:
        record = self.record
        if (
            match_id != record.match_id
            or type(expected_revision) is not int
            or expected_revision != record.revision
        ):
            raise RuleViolationError(
                ValidationIssue("STALE_REVISION", "revision", "对局已更新，请核对当前牌面")
            )
        return record

    def commit_action(
        self, match_id: str, expected_revision: int, action: Action, drawn_cards: Sequence[str]
    ) -> MatchSnapshot:
        record = self._current(match_id, expected_revision)
        state = apply_action(record.snapshot.state, RULES, action, drawn_cards)
        cursor = record.cursor
        event = MoveEvent(cursor + 1, action, tuple(map(clean_card, drawn_cards)))
        return self._publish(
            MatchRecord(
                match_id,
                record.revision + 1,
                (*record.states[: cursor + 1], state),
                (*record.events[:cursor], event),
                cursor + 1,
            )
        )

    def _move_cursor(self, match_id: str, expected_revision: int, step: int) -> MatchSnapshot:
        record = self._current(match_id, expected_revision)
        cursor = record.cursor + step
        if not 0 <= cursor <= len(record.events):
            raise RuleViolationError(
                ValidationIssue("ILLEGAL_ACTION", "cursor", "没有可撤销或重做的动作")
            )
        return self._publish(replace(record, revision=record.revision + 1, cursor=cursor))

    def undo(self, match_id: str, expected_revision: int) -> MatchSnapshot:
        return self._move_cursor(match_id, expected_revision, -1)

    def redo(self, match_id: str, expected_revision: int) -> MatchSnapshot:
        return self._move_cursor(match_id, expected_revision, 1)


class AnalysisService:
    """只向窗口交付当前请求的有序进度和一次完成事件。"""

    def __init__(self) -> None:
        self.worker = AnalysisWorker()
        self.request_id: str | None = None
        self.sequence = 0
        self.finished = False
        self.result: AnalysisResult | None = None
        self._snapshot: MatchSnapshot | None = None

    def request_analysis(self, snapshot: MatchSnapshot, options: SearchOptions) -> str:
        request_id = str(uuid4())
        # 同一不可变快照切档或重算可复用已交付的证明。旧消息仍按旧请求号拒收。
        retained = (
            self.result
            if (
                snapshot == self._snapshot
                and self.result is not None
                and self.result.request_id == self.request_id
                and self.result.decision_status in ("exact", "proven")
            )
            else None
        )
        self._snapshot = snapshot
        self.request_id = request_id
        self.finished = False
        self.result = replace(retained, request_id=request_id) if retained else None
        self.sequence = 0
        self.worker.submit(AnalysisRequest(request_id, snapshot, options))
        return request_id

    def cancel_analysis(self, request_id: str) -> None:
        if self.request_id == request_id:
            self.request_id = None
            self.result = None
            self.worker.cancel_analysis(request_id)

    def stop_current(self) -> None:
        if self.request_id:
            if self.result is None or self.result.decision_status not in ("proven", "exact"):
                self.cancel_analysis(self.request_id)
            else:
                self.finished = True
                self.worker.cancel_analysis(self.request_id)

    def accept(self, snapshot: MatchSnapshot, message: Message) -> bool:
        def matches(item: Message) -> bool:
            return (item.match_id, item.revision, item.request_id) == (
                snapshot.match_id,
                snapshot.revision,
                self.request_id,
            )

        if self.finished or not matches(message):
            return False

        def keep_strongest(item: AnalysisResult) -> None:
            current = self.result
            if current:
                if current.decision_status == "exact" and item.decision_status != "exact":
                    return
                if current.decision_status == "proven" and item.decision_status not in (
                    "proven",
                    "exact",
                ):
                    return
                if current.proven_outcome and not item.proven_outcome:
                    return
                if current.best_set_complete and not item.best_set_complete:
                    return
            self.result = item

        if isinstance(message, AnalysisProgress):
            if message.sequence <= self.sequence:
                return False
            if message.proof and (
                not matches(message.proof)
                or message.proof.decision_status not in ("exact", "proven")
            ):
                return False
            if message.advice and (
                message.proof is not None
                or not matches(message.advice)
                or message.advice.decision_status not in ("estimated", "tactical")
            ):
                return False
            self.sequence = message.sequence
            if update := message.proof or message.advice:
                keep_strongest(update)
        else:
            self.finished = True
            keep_strongest(message)
        return True

    def poll(self, snapshot: MatchSnapshot | None) -> list[Message]:
        return [
            message
            for message in self.worker.poll()
            if snapshot is not None and self.accept(snapshot, message)
        ]

    def close(self) -> None:
        self.request_id = None
        self.worker.close()
