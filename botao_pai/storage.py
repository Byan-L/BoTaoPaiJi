"""格式 1.1。只持久化接入状态和实录事件，包含游标后的重做分支。"""

import json
import os
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import NoReturn
from uuid import UUID

from .domain import (
    RULES,
    RULESET_ID,
    Action,
    GameState,
    InitialState,
    MatchSnapshot,
    RuleViolationError,
    ValidationIssue,
    apply_action,
    build_state,
    validate_state,
)
from .domain.model import clean_card

SCHEMA_VERSION = "1.1"


@dataclass(frozen=True, slots=True)
class MoveEvent:
    event_index: int
    action: Action
    drawn_cards: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class MatchRecord:
    """states[0] 为接入状态，之后与事件序号对齐。只在内存保留重放结果。"""

    match_id: str
    revision: int
    states: tuple[GameState, ...]
    events: tuple[MoveEvent, ...] = ()
    cursor: int = 0

    @property
    def snapshot(self) -> MatchSnapshot:
        return MatchSnapshot(self.match_id, self.revision, RULESET_ID, self.states[self.cursor])


def _conflict(path: str, detail: str) -> NoReturn:
    raise RuleViolationError(ValidationIssue("REPLAY_CONFLICT", path, f"存档 {path} · {detail}"))


def _object(value: object, path: str, keys: str) -> dict[str, object]:
    if not isinstance(value, dict):
        _conflict(path, "应为 JSON 对象")
    if diff := set(keys.split()).symmetric_difference(value):
        _conflict(path, "缺少或多出字段 " + "、".join(sorted(diff)))
    return value


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = dict(pairs)
    if len(data) != len(pairs):
        _conflict("JSON", "对象中存在重复字段")
    return data


def _count(value: object, path: str) -> int:
    if type(value) is not int or value < 0:
        _conflict(path, "应为非负整数")
    return value


def _initial(value: object) -> GameState:
    data = _object(
        value,
        "initial_state",
        "board hands scores active_player locked_hand_slots discarded_by_rank "
        "history_mode unknown_discard_count",
    )
    # 由领域层统一检查各字段类型、两方手牌和实体守恒。
    return build_state(InitialState(**data), RULES)  # type: ignore[arg-type]


def _event(value: object, index: int, before: GameState) -> tuple[MoveEvent, GameState]:
    data = _object(value, "events", "event_index action drawn_cards")
    if _count(data["event_index"], "event_index") != index:
        _conflict("event_index", f"事件序号应为 {index}")
    fields = _object(data["action"], "action", "actor kind hand_slot slot_rank")
    action = Action(**fields)  # type: ignore[arg-type]
    drawn = data["drawn_cards"]
    if not isinstance(drawn, list):
        _conflict("drawn_cards", "应为补牌数组")
    state = apply_action(before, RULES, action, drawn)
    if issues := validate_state(state, RULES):
        raise RuleViolationError(*issues)
    return MoveEvent(index, action, tuple(map(clean_card, drawn))), state


def _replay(raw: object) -> MatchRecord:
    if not isinstance(raw, dict):
        _conflict("JSON", "缺少对局对象")
    for key, version, code, title in (
        ("schema_version", SCHEMA_VERSION, "UNSUPPORTED_SCHEMA", "存档格式"),
        ("ruleset_id", RULESET_ID, "UNSUPPORTED_RULESET", "规则版本"),
    ):
        if raw.get(key) != version:
            detail = f"{title}不兼容，读到 {raw.get(key, '缺失')!r}，仅支持 {version}"
            raise RuleViolationError(ValidationIssue(code, key, detail))
    data = _object(
        raw, "对局", "schema_version match_id revision ruleset_id initial_state events cursor"
    )
    identity = data["match_id"]
    try:
        if not isinstance(identity, str) or str(UUID(identity)) != identity:
            _conflict("match_id", "需要标准 UUID")
    except ValueError:
        _conflict("match_id", "需要标准 UUID")
    revision = _count(data["revision"], "revision")
    cursor = _count(data["cursor"], "cursor")
    entries = data["events"]
    if not isinstance(entries, list):
        _conflict("events", "应为事件数组")
    if cursor > len(entries):
        _conflict("cursor", "超出事件范围")
    states = [_initial(data["initial_state"])]
    events = []
    for index, value in enumerate(entries, 1):
        try:
            event, state = _event(value, index, states[-1])
        except RuleViolationError as error:
            raise RuleViolationError(
                *(
                    replace(issue, code="REPLAY_CONFLICT", event_index=index)
                    for issue in error.issues
                )
            ) from error
        states.append(state)
        events.append(event)
    if revision < len(events) + (len(events) - cursor):
        _conflict("revision", "修订号不足以包含这些动作和撤销")
    return MatchRecord(identity, revision, tuple(states), tuple(events), cursor)


def load_match(path: Path) -> MatchRecord:
    """完整验证包含重做分支的文件，失败时不返回部分重放结果。"""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except RuleViolationError:
        raise
    except (ValueError, RecursionError) as error:
        _conflict("JSON", f"请核对 UTF-8 文件和 JSON 格式（{error}）")
    return _replay(raw)


def _encode(record: MatchRecord) -> str:
    initial = asdict(record.states[0])
    del initial["turn_no"]
    data = {
        "schema_version": SCHEMA_VERSION,
        "match_id": record.match_id,
        "revision": record.revision,
        "ruleset_id": RULESET_ID,
        "initial_state": initial,
        "events": [asdict(event) for event in record.events],
        "cursor": record.cursor,
    }
    return json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def save_match(record: MatchRecord, path: Path) -> Path:
    """同路径写入互斥。锁内比对修订、落盘并回读，最后原子替换。"""
    from PySide6.QtCore import QLockFile

    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + ".lock")
    if not lock.tryLock(0):
        raise OSError("存档正在写入或目录不可写，请稍后重试或另存到其他目录")
    temp: Path | None = None
    try:
        if path.exists():
            previous = load_match(path)
            if previous.match_id != record.match_id:
                _conflict("match_id", "该文件属于另一局，请另选文件名")
            if previous.revision > record.revision or (
                previous.revision == record.revision and previous != record
            ):
                raise RuleViolationError(
                    ValidationIssue(
                        "STALE_REVISION", "revision", "该文件已有更新或不同的记录，请另存"
                    )
                )
            if previous == record:
                return path
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as file:
            temp = Path(file.name)
            file.write(_encode(record))
            file.flush()
            os.fsync(file.fileno())
        if load_match(temp) != record:
            _conflict("events", "写入后的重放结果不一致")
        os.replace(temp, path)
        return path
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
        lock.unlock()
