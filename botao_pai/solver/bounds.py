"""全程从我方计值。区间、分布和最优集合是三项独立的事实。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction

from ..domain import RULES, Action, GameState, list_legal_actions

ZERO = Fraction(0)
ONE = Fraction(1)
type Distribution = tuple[Fraction, Fraction, Fraction]


@dataclass(frozen=True, slots=True)
class Value:
    lower: Fraction = ZERO
    upper: Fraction = ONE
    distribution: Distribution | None = None

    def __post_init__(self) -> None:
        if not all(isinstance(v, Fraction) for v in (self.lower, self.upper)):
            raise TypeError("严格界须为有理数")
        if not ZERO <= self.lower <= self.upper <= ONE:
            raise ValueError("效用区间越界")
        if self.distribution is not None:
            win, draw, loss = self.distribution
            if (
                not all(isinstance(p, Fraction) and p >= 0 for p in self.distribution)
                or win + draw + loss != ONE
                or not self.lower == self.upper == win + draw / 2
            ):
                raise ValueError("胜平负与效用不符")

    @classmethod
    def exact(cls, win: Fraction, draw: Fraction, loss: Fraction) -> "Value":
        u = win + draw / 2
        return cls(u, u, (win, draw, loss))


UNKNOWN = Value()
OUTCOMES = {
    "win": Value.exact(ONE, ZERO, ZERO),
    "draw": Value.exact(ZERO, ONE, ZERO),
    "loss": Value.exact(ZERO, ZERO, ONE),
}


@dataclass(frozen=True, slots=True)
class Proof:
    best: tuple[Action, ...] = ()
    complete: bool = False

    @property
    def unique(self) -> bool:
        return self.complete and len(self.best) == 1


def compare(values: Mapping[Action, Value], maximize: bool) -> Proof:
    """输入顺序为规则层的并列顺序。严格落后才可排除，边界相等须保留。"""

    def beats(a: Value, b: Value, strict: bool = False) -> bool:
        left, right = (a.lower, b.upper) if maximize else (b.lower, a.upper)
        return left > right if strict else left >= right

    if len(values) > 1 and all(v is UNKNOWN for v in values.values()):
        return Proof()

    best = tuple(
        a for a, v in values.items() if all(a == b or beats(v, u) for b, u in values.items())
    )
    complete = bool(best) and all(
        a in best or beats(values[best[0]], v, strict=True) for a, v in values.items()
    )
    return Proof(best, complete)


def verify_recommendation(state: GameState, bounds: Mapping[Action, Value]) -> Proof:
    legal = list_legal_actions(state, RULES)
    if set(bounds).difference(legal):
        raise ValueError("出现非法候选")
    return compare({a: bounds.get(a, UNKNOWN) for a in legal}, state.active_player == "me")


def decision_value(values: Mapping[Action, Value], maximize: bool) -> Value:
    """早于已证动作的未决等值分支可能改变继续策略，不能借用后者分布。"""
    if values and all(v is UNKNOWN for v in values.values()):
        return UNKNOWN
    choose = max if maximize else min
    lower = choose(v.lower for v in values.values())
    upper = choose(v.upper for v in values.values())
    if lower == upper:
        for v in values.values():
            if v.lower <= lower <= v.upper:
                if v.distribution is not None:
                    return v
                break
    return Value(lower, upper)


class Expectation:
    """未处理部分初值 [0,q]，逐项用严格贡献替换。也支持将试搜界替换为完整值。"""

    def __init__(self) -> None:
        self.lower, self.upper = ZERO, ONE
        self.win = self.draw = self.loss = self.known = ZERO

    def update(self, weight: Fraction, value: Value, old: Value = UNKNOWN) -> None:
        self.lower += weight * (value.lower - old.lower)
        self.upper += weight * (value.upper - old.upper)
        if value.distribution is not None:
            assert old.distribution is None
            win, draw, loss = value.distribution
            self.win += weight * win
            self.draw += weight * draw
            self.loss += weight * loss
            self.known += weight

    def result(self) -> Value:
        if self.known == ONE:
            return Value.exact(self.win, self.draw, self.loss)
        return Value(self.lower, self.upper)


def expectation(branches: Sequence[tuple[Fraction, Value]]) -> Value:
    result = Expectation()
    mass = ZERO
    for weight, value in branches:
        if not isinstance(weight, Fraction) or weight <= 0 or mass + weight > ONE:
            raise ValueError("抽牌权重越界")
        mass += weight
        result.update(weight, value)
    return result.result()
