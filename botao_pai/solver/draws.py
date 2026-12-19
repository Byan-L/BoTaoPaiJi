"""从动作前的实体库存产生无放回的带权分支。None 表示分布未定义。"""

from dataclasses import dataclass
from fractions import Fraction
from math import comb

from ..domain import CARDS, Action, GameState, MatchSnapshot, RuleSet, preview_action


@dataclass(frozen=True, slots=True)
class Draw:
    cards: tuple[str, ...]
    probability: Fraction


def _collect(
    available: list[tuple[str, int]],
    buckets: dict[int, list[tuple[str, ...]]],
    start: int,
    copies: int,
    left: int,
    ways: int,
    prefix: tuple[str, ...],
) -> None:
    for i in range(start, len(available)):
        rank, n = available[i]
        used = copies if i == start else 0
        if n <= used:
            continue
        # C(n,k+1) = C(n,k) * (n-k) / (k+1)，只枚举实际可取的多重集。
        weight = ways * (n - used) // (used + 1)
        cards = (*prefix, rank)
        if left == 1:
            buckets.setdefault(weight, []).append(cards)
        else:
            _collect(available, buckets, i, used + 1, left - 1, weight, cards)


def weighted_draws(counts: tuple[int, ...], size: int) -> tuple[Draw, ...]:
    """同一次补牌分母相同，先按整数方案数分组，各组只构造一次分数。"""
    total = comb(sum(counts), size)
    if not total:
        return ()
    if not size:
        return (Draw((), Fraction(1)),)
    available = [(CARDS[i], n) for i, n in enumerate(counts) if n]
    buckets: dict[int, list[tuple[str, ...]]] = {}
    _collect(available, buckets, 0, 0, size, 1, ())
    # 每组内部仍按原来的点数顺序，截断搜索时相同工作量也会访问相同分支。
    result: list[Draw] = []
    for weight in sorted(buckets, reverse=True):
        probability = Fraction(weight, total)
        result.extend(Draw(cards, probability) for cards in buckets[weight])
    return tuple(result)


def enumerate_draws(state: GameState, ruleset: RuleSet, action: Action) -> tuple[Draw, ...] | None:
    preview = preview_action(MatchSnapshot("", 0, ruleset.ruleset_id, state), action)
    if not preview.draw_count:
        return (Draw((), Fraction(1)),)
    counts = state.remaining_by_rank
    if preview.issues or counts is None:
        return None
    return weighted_draws(counts, preview.draw_count)
