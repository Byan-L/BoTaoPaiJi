"""抽样证据只用于估算。从我方视角累计，每条已结算路径权重为一。"""

from dataclasses import dataclass
from fractions import Fraction

from .bounds import ZERO, Distribution

MIN_SAMPLES = 16


@dataclass(slots=True)
class Counts:
    valid: int = 0
    missing: int = 0
    win: Fraction = ZERO
    draw: Fraction = ZERO
    loss: Fraction = ZERO

    def add(self, outcome: Distribution | None) -> None:
        if outcome is None:
            self.missing += 1
            return
        self.valid += 1
        self.win += outcome[0]
        self.draw += outcome[1]
        self.loss += outcome[2]


@dataclass(frozen=True, slots=True)
class Estimate:
    lower: Fraction
    upper: Fraction
    distribution: Distribution | None


class Samples:
    """空字符串代表未分层。未抽到的正概率层不得隐式归零。"""

    def __init__(self, weights: dict[str, Fraction] | None = None) -> None:
        self.weights = weights or {"": Fraction(1)}
        self.layers = {rank: Counts() for rank in self.weights}
        self.valid = self.missing = 0

    def add(self, rank: str, outcome: Distribution | None) -> None:
        self.layers[rank].add(outcome)
        self.valid += int(outcome is not None)
        self.missing += int(outcome is None)

    def estimate(self) -> Estimate | None:
        if self.valid < MIN_SAMPLES:
            return None
        win = draw = loss = unknown = ZERO
        for rank, c in self.layers.items():
            n = c.valid + c.missing
            if not n:
                return None
            weight = self.weights[rank] / n
            win += weight * c.win
            draw += weight * c.draw
            loss += weight * c.loss
            unknown += weight * c.missing
        low = win + draw / 2
        dist = None if unknown else (win, draw, loss)
        return Estimate(low, low + unknown, dist)
