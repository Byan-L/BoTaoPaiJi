"""规则值对象。手牌格号从 1 开始，棋盘和库存均按点数顺序排列。"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar

RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
CARDS = (*RANKS, "X")
PLAYERS = ("me", "opponent")
HAND_SLOTS = (1, 2, 3, 4)
COPIES = 4
RULESET_ID = "tau_45_turn_v1"


@dataclass(frozen=True, slots=True)
class RuleSet:
    ruleset_id: str = RULESET_ID


RULES = RuleSet()


@dataclass(frozen=True, slots=True)
class ValidationIssue:
    code: str
    field_path: str
    message: str
    severity: str = "error"
    event_index: int | None = None


class RuleViolationError(ValueError):
    def __init__(self, *issues: ValidationIssue) -> None:
        self.issues = issues
        super().__init__("\n".join(f"{i.field_path} {i.message}" for i in issues))


def hand_index(slot: int) -> int:
    if type(slot) is not int or slot not in HAND_SLOTS:
        raise RuleViolationError(
            ValidationIssue("ILLEGAL_ACTION", "action.hand_slot", "请在手牌中选择要用的牌")
        )
    return slot - 1


def clean_card(card: str) -> str:
    # 保留非法类型交给校验器，避免把整数或空值转换成合法牌面。
    return card.strip().upper() if isinstance(card, str) else card


@dataclass(frozen=True, slots=True, eq=False)
class PlayerMap[T](Mapping[str, T]):
    """不可变的双人映射，快照可直接跨进程传递。"""

    me: T
    opponent: T

    def __getitem__(self, key: str) -> T:
        if key == "me":
            return self.me
        if key == "opponent":
            return self.opponent
        raise KeyError(key)

    def __iter__(self) -> Iterator[str]:
        return iter(PLAYERS)

    def __len__(self) -> int:
        return len(PLAYERS)

    def __hash__(self) -> int:
        return hash((self.me, self.opponent))

    def updated(self, player: str, value: T) -> "PlayerMap[T]":
        if player == "me":
            return PlayerMap(value, self.opponent)
        if player == "opponent":
            return PlayerMap(self.me, value)
        raise KeyError(player)


@dataclass(frozen=True, slots=True, kw_only=True)
class InitialState:
    """一次接入的输入。中途接入需明确提供锁定格和历史完整性。"""

    board: Sequence[str | None]
    hands: Mapping[str, Sequence[str]]
    scores: Mapping[str, int]
    active_player: str | None
    locked_hand_slots: Sequence[int]
    discarded_by_rank: Sequence[int]
    history_mode: str
    unknown_discard_count: int | None
    turn_no: ClassVar[int] = 1

    def __post_init__(self) -> None:
        if isinstance(self.board, (list, tuple)):
            board = tuple(clean_card(c) if c is not None else None for c in self.board)
            object.__setattr__(self, "board", board)
        if isinstance(self.hands, Mapping):
            hands = {
                player: tuple(clean_card(c) for c in hand)
                if isinstance(hand, (list, tuple))
                else hand
                for player, hand in self.hands.items()
            }
            object.__setattr__(self, "hands", hands)

    @classmethod
    def opening(
        cls, opening_card: str, hands: Mapping[str, Sequence[str]], active_player: str
    ) -> "InitialState":
        rank = clean_card(opening_card)
        if rank not in RANKS:
            raise RuleViolationError(
                ValidationIssue("INVALID_CARD", "opening_card", "请填入开场普通牌 A～K")
            )
        return cls(
            board=tuple(r if r == rank else None for r in RANKS),
            hands=hands,
            scores={"me": 0, "opponent": 0},
            active_player=active_player,
            locked_hand_slots=(),
            discarded_by_rank=(0,) * len(CARDS),
            history_mode="full",
            unknown_discard_count=0,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class GameState:
    """已确认的牌局。只存事实，所有库存与换牌额度均从牌面推导。"""

    board: tuple[str | None, ...]
    hands: PlayerMap[tuple[str, ...]]
    scores: PlayerMap[int]
    active_player: str | None
    locked_hand_slots: tuple[int, ...]
    discarded_by_rank: tuple[int, ...]
    history_mode: str
    unknown_discard_count: int | None
    turn_no: int = 1

    @property
    def is_terminal(self) -> bool:
        return None not in self.board

    @property
    def terminal_outcome(self) -> str | None:
        if not self.is_terminal:
            return None
        if self.scores.me == self.scores.opponent:
            return "draw"
        return "win" if self.scores.me > self.scores.opponent else "loss"

    @property
    def trades_used_turn(self) -> int:
        return len(self.locked_hand_slots)

    @property
    def trade_capacity(self) -> int:
        if self.active_player is None:
            return 0
        return min(self.scores[self.active_player], len(HAND_SLOTS) - self.trades_used_turn)

    @property
    def unseen_by_rank(self) -> tuple[int, ...]:
        counts = [COPIES - count for count in self.discarded_by_rank]
        for card in (*self.board, *self.hands.me, *self.hands.opponent):
            if card is not None:
                counts[CARDS.index(card)] -= 1
        return tuple(counts)

    @property
    def remaining_by_rank(self) -> tuple[int, ...] | None:
        return self.unseen_by_rank if self.history_mode == "full" else None

    @property
    def remaining_count(self) -> int | None:
        if self.unknown_discard_count is None:
            return None
        # 预览只需要总量。与逐牌库存同一守恒式，避免每个动作重算所有点数。
        return (
            len(CARDS) * COPIES
            - sum(self.discarded_by_rank)
            - self.unknown_discard_count
            - len(self.hands.me)
            - len(self.hands.opponent)
            - (len(self.board) - self.board.count(None))
        )


@dataclass(frozen=True, slots=True)
class MatchSnapshot:
    match_id: str
    revision: int
    ruleset_id: str
    state: GameState


@dataclass(frozen=True, slots=True)
class Action:
    actor: str
    kind: str
    hand_slot: int | None = None
    slot_rank: str | None = None

    def __post_init__(self) -> None:
        if self.slot_rank is not None:
            object.__setattr__(self, "slot_rank", clean_card(self.slot_rank))


@dataclass(frozen=True, slots=True)
class SlotScore:
    score: int
    left_rank: str | None
    right_rank: str | None


@dataclass(frozen=True, slots=True)
class MovePreview:
    score_delta: int
    draw_count: int
    next_player: str | None
    is_terminal: bool
    issues: tuple[ValidationIssue, ...] = ()


@dataclass(frozen=True, slots=True)
class TradeOptions:
    eligible_slots: tuple[int, ...]
    trade_capacity: int
    can_trade_all: bool
    issues: tuple[ValidationIssue, ...]
