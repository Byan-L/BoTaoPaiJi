"""独立评估的公开局面后备策略。只选合法动作，不产出概率、严格界或证明。"""

from collections.abc import Sequence
from functools import lru_cache
from math import comb
from typing import Literal

from ..domain import RANKS, Action, GameState
from ..domain.rules import _points
from .score_guard import TurnDefense, remaining_points

type Style = Literal["balanced", "defend", "tempo"]


@lru_cache(maxsize=2048)
def _layout(board: tuple[str | None, ...]) -> tuple[tuple[int, ...], int]:
    holes = tuple(i for i, card in enumerate(board) if card is None)
    return holes, (1 << len(board)) - 1 - sum(1 << i for i in holes)


def _risk_draw(size: int, hits: int, capacity: int, points: int) -> bool:
    """末格交棒能保平时，单换找到收尾牌的效用是否严格高于一半。"""
    # 领先分数恰等于末格分数。单换后再交棒，对方会直接获胜。
    # 前 2p-1 抽首中胜，第 2p 抽首中平，没中或更晚才中负。
    k = min(capacity, 2 * points)
    total = comb(size, k)
    losses = comb(size - hits, k)
    # 前 k 张只有一张可落，且恰好最后才中。乘 k 直接比较整数。
    ties_times_k = hits * comb(size - hits, k - 1) if k == 2 * points else 0
    return 2 * k * losses + ties_times_k < k * total


def _avoid_capture(
    state: GameState,
    actions: Sequence[Action],
    play: Action,
    single: Action | None,
) -> Action:
    """预判对方取回刚打出的 X。仅影响后备打法，不改写搜索的严格界。"""
    if state.history_mode != "full" or (state.remaining_count or 0) < 5:
        return play
    defense = TurnDefense(state)
    if not defense.held or defense.lead + remaining_points(defense.mask) < 0:
        return play

    def ceiling(a: Action) -> int:
        if a.kind in ("take_joker", "trade_all"):
            return defense.passed()
        assert a.slot_rank
        return defense.placed(RANKS.index(a.slot_rank), joker=a.kind == "play_joker")

    if ceiling(play) >= 0:
        return play
    # 免费动作仍有机会时不主动加码，只看实际可选的动作。
    for a in actions:
        if a != play and a.kind != "trade_one" and ceiling(a) >= 0:
            return a

    # 交出 X 会输时，保留 X 并尝试寻找同点普通牌。库存中须仍有此牌，
    # 且扣掉第一分后仍可能追平。不把分差上界非负当成必能追平。
    hand = state.hands[play.actor]
    if single and single.hand_slot and hand[single.hand_slot - 1] != "X":
        stock = state.unseen_by_rank
        for i in defense.holes:
            if (
                defense.held & (1 << i)
                and RANKS[i] not in hand
                and stock[i]
                and defense.placed(i) >= 1
            ):
                return single
    return play


def preferred(state: GameState, actions: Sequence[Action], style: Style = "balanced") -> Action:
    """先争取当场胜平。中盘分别考虑兑现分数和压制对手回分的价值。"""
    if len(actions) == 1:
        return actions[0]
    side = actions[0].actor
    other = "opponent" if side == "me" else "me"
    ours, theirs = state.hands[side], state.hands[other]
    lead = state.scores[side] - state.scores[other]
    remaining = state.remaining_count
    if remaining is None:
        remaining = sum(state.unseen_by_rank)
    board = state.board
    holes, mask = _layout(board)

    last = len(holes) == 1
    threat = [i for i in holes if RANKS[i] in theirs or "X" in theirs]
    restock = single = take = play = None
    quality = (False, -100.0, -100)
    spare = -1

    for action in actions:
        kind = action.kind
        if kind == "trade_all":
            if remaining >= 4:
                restock = action
        elif kind == "trade_one":
            if remaining != 0:
                assert action.hand_slot
                card = ours[action.hand_slot - 1]
                # 优先换掉已经无法放下的牌。已锁定的牌依然可以用，但不进入换牌集合。
                if card == "X":
                    priority = 0
                elif board[RANKS.index(card)] == card:
                    priority = 3
                else:
                    priority = 2 if ours.count(card) > 1 else 1
                if priority > spare:
                    spare = priority
                    single = action
        elif kind == "take_joker":
            take = take or action
        elif last or remaining != 0:
            rank = action.slot_rank
            assert rank
            index = RANKS.index(rank)
            points = _points(mask, index).score
            if last:
                if lead + points >= 0:
                    return action
                play = play or action
                continue
            after = mask | (1 << index)
            reply = max((_points(after, r).score for r in threat if r != index), default=0)
            safe = len(holes) > 2 or not reply or lead + points >= reply
            # 探索的中性先验保留对手即时回分的折扣，避免低分送给对方 7 分，
            # 但不因一条尚未走过的应对就放弃自己眼下确定的 7 分。
            if style == "balanced":
                weight = 1.0 if len(holes) == 2 else 0.4 if points == 7 else 0.75
            else:
                weight = 1.0 if style == "defend" else 0.0
            key = (safe, points - weight * reply, points)
            if key > quality:
                quality = key
                play = action

    reply_now = max((_points(mask, r).score for r in threat), default=0)
    if last:
        if play:
            return play
        # 对方已握有收尾牌。免费交棒保胜时不再扣分，能保平时另算
        # 连续换到首中的代价。这里只选后续打法，不产生严格界或概率。
        free = take or restock
        if free and reply_now and lead >= reply_now and state.history_mode == "full":
            if lead == reply_now and single and remaining >= 4 + state.trade_capacity:
                counts = state.unseen_by_rank
                hits = counts[holes[0]] + counts[-1]
                if _risk_draw(remaining, hits, state.trade_capacity, reply_now):
                    return single
            return free
        if take and (not reply_now or lead >= reply_now):
            return take
        if single and (not restock or reply_now):
            return single
        return restock or take or actions[0]

    if play:
        safe, value, _ = quality
        # 两空位若落牌会让对方直接取胜，先保留继续找牌的机会。
        if not safe:
            if take and not reply_now:
                return take
            return single or take or play
        if style == "defend" and take and value < -reply_now:
            return take
        if lead < 0 and len(holes) in (3, 4) and "X" in ours:
            return _avoid_capture(state, actions, play, single)
        return play
    if take:
        return take
    if not single or not restock:
        return single or restock or actions[0]

    # 无落点也不能取 X。全换会交棒，单换保留行动权但必扣一分。
    if style == "defend" and reply_now and len(holes) <= 3:
        # 无牌可打时，全换会交棒。领先不足以覆盖余下总分，先尝试保留行动权。
        return single if lead < remaining_points(mask) else restock
    if not reply_now or style == "tempo" or (lead >= reply_now and len(holes) <= 3):
        return restock
    if style == "defend" or len(holes) <= 2:
        return single
    stock = state.unseen_by_rank
    scores = [_points(mask, i).score for i in holes]
    gain = sum(stock[i] * (p + reply_now) for i, p in zip(holes, scores, strict=True))
    gain += stock[-1] * (max(scores) + reply_now)
    # 中性先验只在有库存余量且争夺落点的期望净收益足够高时才花分。
    return single if remaining > 4 and 5 * gain >= 11 * sum(stock) else restock
