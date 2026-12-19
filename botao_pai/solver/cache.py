"""只存完整的决策节点。规范化手牌与动作须同时保留牌面、锁定及目标。"""

from ..domain import RANKS, RULESET_ID, Action, GameState
from ..domain.model import hand_index
from .bounds import Value

type ActionKey = tuple[str, str | None, bool, str | None]
type StateKey = tuple[object, ...]
type ExactCache = dict[StateKey, dict[ActionKey, Value]]


class BoundedCache(dict[StateKey, dict[ActionKey, Value]]):
    """按插入顺序淘汰。只能接收整组精确分布，读取时按当前合法动作重映射。"""

    def __init__(self, capacity: int = 4096) -> None:
        if capacity < 1:
            raise ValueError("缓存容量应为正整数")
        super().__init__()
        self.capacity = capacity

    def __setitem__(self, key: StateKey, values: dict[ActionKey, Value]) -> None:
        if not values or any(v.distribution is None for v in values.values()):
            raise ValueError("精确缓存只接受完整决策")
        if len(self) >= self.capacity and key not in self:
            del self[next(iter(self))]
        super().__setitem__(key, values)


def action_key(state: GameState, action: Action) -> ActionKey:
    slot = action.hand_slot
    card = state.hands[action.actor][hand_index(slot)] if slot else None
    return action.kind, card, slot in state.locked_hand_slots, action.slot_rank


def local_key(state: GameState, action: Action, merge: bool) -> ActionKey:
    """只在一个决策内使用。跨节点缓存和存档始终保留逐张牌面。

    单换一张永久占位的废牌，手中的另一张废牌和弃堆中这张可以互换身份。
    二者都不能落牌或取 X，未见库存不变，后续逐动作对应直到未知重洗为止。
    """
    key = action_key(state, action)
    kind, card, locked, target = key
    if (
        merge
        and kind == "trade_one"
        and not locked
        and card
        and card != "X"
        and state.history_mode == "full"
        and state.board[RANKS.index(card)] == card
        and state.remaining_count
    ):
        return kind, None, False, target
    return key


def state_key(state: GameState) -> StateKey:
    def hand(player: str) -> tuple[tuple[str, bool], ...]:
        locks = state.locked_hand_slots if player == state.active_player else ()
        return tuple(sorted((c, i in locks) for i, c in enumerate(state.hands[player], 1)))

    return (
        RULESET_ID,
        "win+draw/2",
        "minimax",
        "append-v1.1/terminal-free-normal-keep-wild-cost-kind-target-card-lock-slot-v3",
        state.active_player,
        sum(1 << i for i, c in enumerate(state.board) if c is not None),
        sum(1 << i for i, c in enumerate(state.board) if c == "X"),
        state.scores.me,
        state.scores.opponent,
        hand("me"),
        hand("opponent"),
        state.trade_capacity,
        state.unseen_by_rank,
        state.unknown_discard_count,
        state.history_mode,
    )
