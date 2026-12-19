"""仅使用可证明的末格归约。未知重洗、无法保证交棒后果时交回通用搜索。"""

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from ..domain import CARDS, RANKS, Action, GameState, MovePreview
from ..domain.model import COPIES
from ..domain.rules import legal_preview, slot_points, transition
from .bounds import ONE, OUTCOMES, UNKNOWN, ZERO, Expectation, Proof, Value, compare
from .cache import local_key


def root_proof(
    state: GameState, values: Mapping[Action, Value], closing: bool, merge: bool
) -> Proof:
    """根已列全。一个等价类证明的是走法，不是唯一来源或整局胜负。"""
    me = state.active_player == "me"
    result = compare(values, me)
    if not closing or not values:
        return result
    if not result.best and len({local_key(state, a, merge) for a in values}) == 1:
        return Proof(tuple(values), True)
    if result.best and all(v.upper == ZERO if me else v.lower == ONE for v in values.values()):
        # 全部已证败时先直接收尾，其次免扣分。只调整首选，保留其余来源。
        def priority(a: Action) -> tuple[bool, bool, bool]:
            move = legal_preview(state, a)
            return bool(move.issues), not move.is_terminal, move.score_delta < 0

        first = min(result.best, key=priority)
        return Proof((first, *(a for a in result.best if a != first)), True)
    return result


def outcome(state: GameState, bounds: Mapping[Action, Value], proof: Proof) -> str | None:
    """调用方已列全所有合法动作。只看证明和严格界，绝不接收估值。"""
    if not proof.best or legal_preview(state, proof.best[0]).issues:
        return None
    choose = max if state.active_player == "me" else min
    lo = choose(v.lower for v in bounds.values())
    hi = choose(v.upper for v in bounds.values())
    if lo == ONE:
        return "win"
    if hi == ZERO:
        return "loss"
    if lo == hi and bounds[proof.best[0]] == OUTCOMES["draw"]:
        return "draw"
    return None


@dataclass(frozen=True, slots=True)
class LastSlot:
    ours: bool
    rank: str
    margin: int  # 当前玩家若现在填末格，结算时领先多少分
    reply_wins: bool
    playable: int
    capacity: int
    stock: int
    hits: int

    @classmethod
    def inspect(cls, state: GameState) -> "LastSlot":
        actor = state.active_player
        assert actor is not None
        other = "opponent" if actor == "me" else "me"
        i = state.board.index(None)
        rank = RANKS[i]
        points = slot_points(state.board, rank).score
        lead = state.scores[actor] - state.scores[other]
        hand, reply = state.hands[actor], state.hands[other]
        stock = hits = 0
        if state.history_mode == "full":
            # 只需要末格普通牌和 X 的库存。末格本身尚空，不会有同点普通牌在棋盘上。
            stock = state.remaining_count or 0
            hits = (
                2 * COPIES
                - state.discarded_by_rank[i]
                - state.discarded_by_rank[-1]
                - state.board.count("X")
                - hand.count(rank)
                - hand.count("X")
                - reply.count(rank)
                - reply.count("X")
            )
        return cls(
            actor == "me",
            rank,
            lead + points,
            (rank in reply or "X" in reply) and points > lead,
            hand.count(rank) + hand.count("X"),
            state.trade_capacity,
            stock,
            hits,
        )

    def finish(self, margin: int) -> Value:
        if not margin:
            return OUTCOMES["draw"]
        return OUTCOMES["win" if (margin > 0) == self.ours else "loss"]

    def value(self, state: GameState, forced: Action | None = None) -> Value | None:
        """forced 为当前必须先走的动作。没有 forced 时求最优继续分布。"""
        spent, playable = 0, self.playable
        if forced:
            if forced.kind in ("play", "play_joker"):
                return self.finish(self.margin)
            if forced.kind == "trade_one":
                if not self.stock:
                    return None
                assert forced.hand_slot
                spent = 1
                card = state.hands[forced.actor][forced.hand_slot - 1]
                playable -= int(card in ("X", self.rank))
            else:
                # 取回 X 不开新空位，全换仍得实际补足四张，交棒后对手手牌不变。
                if forced.kind == "trade_all" and self.stock < 4:
                    return None
                return self.finish(-1) if self.reply_wins else None
        if playable and self.margin > spent:
            return self.finish(1)
        # 全换前必须把原有落点全部换掉，抽中的末格牌或 X 当回合锁定，
        # 因此最多连续换 min(额度, 未命中张数) 次再全换。即使已中牌，
        # 玩家仍可能继续单换，库存必须足以覆盖整份单换额度。
        if state.history_mode != "full" or self.stock < self.capacity:
            return None
        misses = min(self.capacity, self.stock - self.hits)
        actor = state.active_player
        assert actor
        must_play = self.playable > misses or any(
            state.hands[actor][slot - 1] in (self.rank, "X") for slot in state.locked_hand_slots
        )
        if must_play and "X" not in state.board:
            # 无法全换或取 X，最终必由当前方落牌。每多单换一次只会多扣一分。
            return self.finish(self.margin - spent)
        if not self.reply_wins or (not must_play and self.stock < misses + 4):
            return None
        if playable:
            return self.finish(self.margin - spent)

        # 每次单换仍由当前方行动。未命中时没有可填的牌，锁定张数增加一。
        # 第一次命中后继续换只会扣分。若先交棒，手中潜在的 X 也来不及用。
        win = draw = ZERO
        miss = ONE
        for k in range(1, min(self.margin, self.capacity) + 1):
            hit = miss * Fraction(self.hits, self.stock - k + 1)
            miss -= hit
            if k == self.margin:
                draw += hit
            else:
                win += hit
            if not miss:
                break
        return Value.exact(win, draw, miss) if self.ours else Value.exact(miss, draw, win)


def reply_after_play(state: GameState, action: Action, move: MovePreview) -> Value:
    """两空位落牌。只在末格推导已证明的分支按首抽真实质量收紧界。

    下一位的手牌和分数不受上家补牌影响。对末格首中推导而言，上家抽牌
    只改变两个量：是否有末格可用牌，以及牌堆少了几张可用牌。故按抽中
    目标牌或 X 与其它牌这两类计数即可。条件不满足的类别完整保留为未知。
    """
    assert state.board.count(None) == 2 and action.kind in ("play", "play_joker")
    assert move.draw_count == 1 and action.slot_rank
    counts = state.remaining_by_rank
    if move.issues or not counts:
        return UNKNOWN
    target = next(
        r for r, c in zip(RANKS, state.board, strict=True) if c is None and r != action.slot_rank
    )
    success = counts[RANKS.index(target)] + counts[-1]
    size = sum(counts)
    total = Expectation()
    for hit, number in ((True, success), (False, size - success)):
        if not number:
            continue
        card = next(
            r for r, n in zip(CARDS, counts, strict=True) if n and (r in (target, "X")) == hit
        )
        after = transition(state, action, move, (card,))
        value = LastSlot.inspect(after).value(after)
        if value is not None:
            total.update(Fraction(number, size), value)
    return total.result()
