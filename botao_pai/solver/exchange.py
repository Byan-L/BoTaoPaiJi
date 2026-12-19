"""两空位全换的局部枚举。所有后继仍由规则层落牌和补牌。"""

from collections.abc import Callable
from fractions import Fraction
from itertools import product
from math import comb

from ..domain import CARDS, RANKS, Action, GameState, MovePreview
from ..domain.rules import legal_actions, legal_preview, transition
from .bounds import Expectation, Value, decision_value
from .endgame import reply_after_play


def can_group(state: GameState) -> bool:
    """接手的一方无分可单换，只能落牌，才能按末格所需的信息归约。"""
    other = "opponent" if state.active_player == "me" else "me"
    return (
        state.history_mode == "full"
        and state.board.count(None) == 2
        and state.scores[other] == 0
        and state.remaining_count is not None
        and state.remaining_count >= 5
        and all(state.board[RANKS.index(c)] != "X" for c in state.hands[other] if c != "X")
        and any(c == "X" or state.board[RANKS.index(c)] is None for c in state.hands[other])
    )


def full_exchange(
    state: GameState, action: Action, move: MovePreview, expand: Callable[[], bool]
) -> Value | None:
    """四张中分别计两目标、X 和其它牌，最多有 C(7,3) 种计数。

    放下倒数第二张的一方手牌不变，合法动作及并列顺序不依赖实际全换。
    每个应对都必须由末格证明求全。该证明只读取末格的可用手牌张数、
    对手能否直接赢、余额和命中库存，这些量在每个计数组内不变。
    若需比较取回、再换或未知规则，放弃归约，由一般搜索保留原始分支。
    """
    if action.kind != "trade_all" or move.issues or not can_group(state):
        return None
    i, j = (k for k, c in enumerate(state.board) if c is None)
    stock = state.unseen_by_rank
    filler = tuple(rank for k, rank in enumerate(RANKS) if k not in (i, j) for _ in range(stock[k]))
    n = sum(stock)
    total = comb(n, 4)
    result = Expectation()
    for x, y, w in product(range(stock[i] + 1), range(stock[j] + 1), range(stock[-1] + 1)):
        rest = 4 - x - y - w
        if not 0 <= rest <= len(filler):
            continue
        if not expand():
            return None
        ways = comb(stock[i], x) * comb(stock[j], y) * comb(stock[-1], w) * comb(len(filler), rest)
        hand = (CARDS[i],) * x + (CARDS[j],) * y + ("X",) * w + filler[:rest]
        child = transition(state, action, move, hand)
        values = {}
        for reply in legal_actions(child):
            step = legal_preview(child, reply)
            if reply.kind not in ("play", "play_joker") or step.issues:
                return None
            value = reply_after_play(child, reply, step)
            if value.distribution is None:
                return None
            values[reply] = value
        result.update(Fraction(ways, total), decision_value(values, child.active_player == "me"))
    return result.result()
