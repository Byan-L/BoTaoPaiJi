"""用剩余落点证明胜负。补牌可为任意组合，不给未知牌序指定分布。"""

from functools import lru_cache

from ..domain import RANKS, Action, GameState
from ..domain.rules import _points, legal_preview
from .bounds import OUTCOMES, Value


def open_slots(mask: int) -> list[int]:
    return [i for i in range(len(RANKS)) if not mask & (1 << i)]


def outcome_value(state: GameState, margin: int) -> Value:
    """分差从当前行动方看，效用和胜平负统一从我方看。"""
    assert margin and state.active_player
    won = (margin > 0) == (state.active_player == "me")
    return OUTCOMES["win" if won else "loss"]


@lru_cache(maxsize=2048)
def remaining_points(mask: int) -> int:
    """只缓存 13 个落点的几何关系。取回 X 不重新开放落点。"""
    return max(
        (_points(mask, i).score + remaining_points(mask | (1 << i)) for i in open_slots(mask)),
        default=0,
    )


def _initial_guard(state: GameState, actions: list[Action]) -> tuple[int, Action | None] | None:
    """返回行动方的严格胜分下界和走法，或全部走法的严格负分上界。

    正常结算只在填满后进行。此后双方补到的牌任意，只需证明方有一个
    不必单换的选择。能出牌或能取 X 时直接做，否则全换。故可把以后
    所有得分都送给另一方。若还需依赖一手防守，只用对方此刻已持有的牌。
    """
    if state.history_mode != "full" or state.board.count(None) > 5 or not state.active_player:
        return None
    side = state.active_player
    other = "opponent" if side == "me" else "me"
    delta = state.scores[side] - state.scores[other]
    mask = sum(1 << i for i, card in enumerate(state.board) if card is not None)
    margin = 0
    winning = None
    for action in actions:
        move = legal_preview(state, action)
        # 实际这一步的补牌能否校验是独立要求，不能替用户重置牌堆。
        if move.issues:
            return None
        if move.score_delta < 0:
            continue
        after = mask
        if move.score_delta > 0:
            assert action.slot_rank
            after |= 1 << RANKS.index(action.slot_rank)
        floor = delta + move.score_delta - remaining_points(after)
        if floor > margin:
            margin, winning = floor, action
    if winning is not None:
        return margin, winning
    if delta >= 0:
        return None

    # 放宽行动方的整回合。当前未持有的落点至少要单换一次才能在本回合使用。
    # 对方的手牌在此之前不变。选一个实际可落的分数，再把所有余分让出去。
    hand = state.hands[other]

    def ceiling(board: int, lead: int) -> int:
        reply = min(
            (
                remaining_points(board | (1 << i)) - _points(board, i).score
                for i in open_slots(board)
                if RANKS[i] in hand or "X" in hand
            ),
            default=remaining_points(board),
        )
        return lead + reply

    held = state.hands[side]
    worst = ceiling(mask, delta)
    for i in open_slots(mask):
        if worst >= 0:
            return None
        cost = int(RANKS[i] not in held and "X" not in held)
        if cost and not state.trade_capacity:
            continue
        worst = max(worst, ceiling(mask | (1 << i), delta + _points(mask, i).score - cost))
    return (worst, None) if worst < 0 else None


class _Holding:
    """只让保分一方用已知手牌，对面可以免费任选落点或交棒。"""

    def __init__(self) -> None:
        self.cache: dict[tuple[int, int, int, bool], int] = {}

    def floor(self, mask: int, held: int, wild: int, active: bool) -> int:
        held &= ~mask
        if not held and not wild:
            return -remaining_points(mask)
        key = mask, held, wild, active
        if key in self.cache:
            return self.cache[key]
        if active:
            # 已有同点数普通牌就不消耗 X。同一空位只填一次，填完该点数的
            # 全部副本都不能再得分。对方即使可取回 X 也已允许其任意落牌。
            best = -remaining_points(mask)
            for i in open_slots(mask):
                bit = 1 << i
                spend = int(not (held & bit))
                if spend <= wild:
                    points = _points(mask, i).score
                    best = max(best, points + self.floor(mask | bit, held, wild - spend, False))
        else:
            best = self.floor(mask, held, wild, True)
            for i in open_slots(mask):
                after = self.floor(mask | (1 << i), held, wild, True)
                best = min(best, after - _points(mask, i).score)
        self.cache[key] = best
        return best


def _retained(state: GameState, actions: list[Action]) -> tuple[int, Action | None] | None:
    actor = state.active_player
    assert actor
    other = "opponent" if actor == "me" else "me"
    delta = state.scores[actor] - state.scores[other]
    mask = sum(1 << i for i, card in enumerate(state.board) if card is not None)
    ours = state.hands[actor]
    theirs = state.hands[other]
    memo = _Holding()

    def mask_of(hand: tuple[str, ...]) -> int:
        return sum(1 << i for i in open_slots(mask) if RANKS[i] in hand)

    held = mask_of(ours)
    wild = ours.count("X")
    margin = 0
    best = None
    for a in actions:
        move = legal_preview(state, a)
        if move.issues:
            return None
        if a.kind == "trade_one":
            continue
        if a.kind == "trade_all":
            # 原手牌全部离开，不能依赖补牌。
            gain = -remaining_points(mask)
        elif a.kind == "take_joker":
            gain = memo.floor(mask, held, wild + 1, False)
        else:
            assert a.slot_rank
            target = mask | (1 << RANKS.index(a.slot_rank))
            gain = move.score_delta + memo.floor(
                target, held, wild - int(a.kind == "play_joker"), False
            )
        if delta + gain > margin:
            margin, best = delta + gain, a
    if best is not None:
        return margin, best

    locked, copies = mask_of(theirs), theirs.count("X")
    ceiling = delta - memo.floor(mask, locked, copies, True)
    for i in open_slots(mask):
        if ceiling >= 0:
            return None
        cost = int(not wild and not (held & (1 << i)))
        if cost and not state.trade_capacity:
            continue
        future = memo.floor(mask | (1 << i), locked, copies, True)
        ceiling = max(ceiling, delta - cost + _points(mask, i).score - future)
    return (ceiling, None) if ceiling < 0 else None


class TurnDefense:
    """本回合交棒后的分差上界，只用另一方此刻持有的牌做防守。"""

    def __init__(self, state: GameState) -> None:
        actor = state.active_player
        assert actor
        other = "opponent" if actor == "me" else "me"
        hand = state.hands[other]
        self.lead = state.scores[actor] - state.scores[other]
        self.mask = sum(1 << i for i, c in enumerate(state.board) if c is not None)
        self.holes = open_slots(self.mask)
        self.held = sum(1 << i for i in self.holes if RANKS[i] in hand)
        self.wild = hand.count("X")
        self.can_take = any(c == "X" and RANKS[i] in hand for i, c in enumerate(state.board))
        self.memo = _Holding()

    def passed(self) -> int:
        # 交棒可能先取走了 X。不能再指望对方用同一张 X 防守。
        return self.lead - self.memo.floor(self.mask, self.held, self.wild, True)

    def placed(self, index: int, *, joker: bool = False) -> int:
        # 只有这一步确定打出 X 才允许对方取回新放上的 X。
        # 对所有抽牌求上界时允许用普通牌，占位后不留下这个机会。
        after = self.mask | (1 << index)
        gain = self.memo.floor(after, self.held, self.wild, True)
        if self.can_take or (joker and self.held & (1 << index)):
            # 换回 X 的普通牌所在位置已填。保护方取回后先交棒，
            # 再依靠 X 和其余手牌，当前牌的分数不会重复计算。
            gain = max(gain, self.memo.floor(after, self.held, self.wild + 1, False))
        return self.lead + _points(self.mask, index).score - gain


def turn_limits(state: GameState, actions: list[Action]) -> dict[Action, int]:
    """已落后时先查单换能否追平。免扣分的动作另按各自的落点或交棒计算。"""
    actor = state.active_player
    if (
        not actor
        or state.history_mode != "full"
        or not 3 <= state.board.count(None) <= 5
        or not state.trade_capacity
        or (state.remaining_count or 0) < 4
    ):
        return {}
    other = "opponent" if actor == "me" else "me"
    if state.scores[actor] >= state.scores[other]:
        return {}
    defense = TurnDefense(state)
    passed = defense.passed()
    # 若第一分扣完后还可能追平，不用这一步证明排除任何动作。
    if passed > 0:
        return {}
    placed: dict[str, int] = {}
    for i in defense.holes:
        limit = defense.placed(i)
        if limit > 0:
            return {}
        placed[RANKS[i]] = limit

    # 单换必扣 1 分，之后保守地允许本回合免费任选落点或交棒。
    paid = max(passed, *placed.values()) - 1
    bounds = {}
    for action in actions:
        if action.kind == "trade_one":
            bounds[action] = paid
        elif action.kind in ("play", "play_joker"):
            assert action.slot_rank
            bounds[action] = placed[action.slot_rank]
        else:
            bounds[action] = passed
    return bounds


def score_guard(state: GameState, actions: list[Action]) -> tuple[int, Action | None] | None:
    """先做低成本检查，无法判定才逐张消耗手牌核对多回合防守。"""
    initial = _initial_guard(state, actions)
    if (
        initial is not None
        or state.history_mode != "full"
        or not state.active_player
        or not 3 <= state.board.count(None) <= 5
    ):
        return initial
    return _retained(state, actions)
