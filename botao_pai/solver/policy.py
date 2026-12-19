"""冻结后的继续策略和独立评估。此模块不读取探索回报、访问次数或未公开牌序。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from hashlib import sha256
from random import Random
from types import MappingProxyType
from typing import TYPE_CHECKING

from ..domain import CARDS, Action, GameState, MovePreview
from ..domain.rules import legal_actions, legal_preview, transition
from .bounds import OUTCOMES, Distribution
from .endgame import LastSlot
from .fallback import Style, preferred
from .mcts import deck, draw_cards
from .samples import MIN_SAMPLES, Samples

if TYPE_CHECKING:
    from .search import _Search

type Continuation = Action | Distribution


def evaluation_seed(seed: int, batch: int) -> int:
    digest = sha256(f"i6/evaluation/{seed}/{batch}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


@dataclass(frozen=True, slots=True)
class Residual:
    """一次单抽中已知后继的完整加权贡献和还要抽样的实体牌。"""

    known: Distribution
    cards: tuple[str, ...]
    weight: Fraction

    def combine(self, outcome: Distribution) -> Distribution:
        return (
            self.known[0] + self.weight * outcome[0],
            self.known[1] + self.weight * outcome[1],
            self.known[2] + self.weight * outcome[2],
        )


@dataclass(frozen=True, slots=True)
class Policy:
    identity: str
    choices: Mapping[GameState, Continuation]
    endgame: bool
    style: Style
    alternate: Policy | None
    parts: Mapping[GameState, Residual]

    @classmethod
    def freeze(
        cls,
        choices: Mapping[GameState, Continuation],
        endgame: bool,
        style: Style = "balanced",
        alternate: Policy | None = None,
        parts: Mapping[GameState, Residual] | None = None,
    ) -> Policy:
        snapshot = dict(choices)
        residual = dict(parts or {})
        digest = sha256(f"i7/tactical-v10/{endgame}/{style}".encode())
        if alternate is not None:
            assert style == "defend" and alternate.style == "tempo"
            assert alternate.endgame == endgame and alternate.alternate is None
            digest.update(alternate.identity.encode())
        for state, choice in snapshot.items():
            digest.update(repr((state, choice)).encode())
        for state, piece in residual.items():
            assert isinstance(snapshot[state], Action)
            digest.update(repr((state, piece)).encode())
        return cls(
            digest.hexdigest(),
            MappingProxyType(snapshot),
            endgame,
            style,
            alternate,
            MappingProxyType(residual),
        )

    def continuation(self, state: GameState) -> Continuation:
        if terminal := state.terminal_outcome:
            dist = OUTCOMES[terminal].distribution
            assert dist is not None
            return dist
        if (known := self.choices.get(state)) is not None:
            return known
        if self.endgame and state.board.count(None) == 1:
            direct = LastSlot.inspect(state).value(state)
            if direct and direct.distribution:
                return direct.distribution
        return preferred(state, legal_actions(state), self.style)


@dataclass(slots=True)
class _Step:
    action: Action
    move: MovePreview
    cards: tuple[str, ...]
    after: dict[tuple[str, ...], GameState] = field(default_factory=dict)


def rollout(
    s: _Search,
    policy: Policy,
    state: GameState,
    rng: Random,
    plans: dict[GameState, _Step] | None = None,
) -> tuple[Distribution | None, int]:
    """只在决定当前动作后抽牌。取消或超限由调用方丢弃，规则缺口单独累计。"""
    steps = 0
    remaining: tuple[str, ...] | None = None
    parts: list[Residual] | None = None
    while not s.stop():
        # 相同批次的前两步经常回到同一局面。只记已冻结的动作和规则迁移，
        # 不存抽样回报。命中后仍逐次扣节点、独立抽牌并检查预算。
        plan = plans.get(state) if plans is not None and steps < 2 else None
        if plan is None:
            choice = policy.continuation(state)
            if not isinstance(choice, Action):
                if parts:
                    for piece in reversed(parts):
                        choice = piece.combine(choice)
                return choice, steps
            move = legal_preview(state, choice)
            cards: tuple[str, ...] = ()
            if move.draw_count and not move.issues:
                cards = deck(state) if remaining is None else remaining
            if plans is not None and steps < 2 and len(plans) < 2048:
                plan = plans[state] = _Step(choice, move, cards)
        else:
            choice, move, cards = plan.action, plan.move, plan.cards
        if move.issues:
            s.warnings["余牌不足，重洗规则未确认，相关分支保留范围"] = None
            break
        if not s.expand():
            break
        steps += 1
        if policy.parts and (part := policy.parts.get(state)):
            # 条件抽样只约束这一抽。其余牌仍在真实库存里，下一抽仍可能出现。
            if parts is None:
                parts = []
            parts.append(part)
            drawn = draw_cards(rng, part.cards, 1)
        else:
            drawn = draw_cards(rng, cards, move.draw_count) if move.draw_count else ()
        # 出牌、弃牌和取 X 只在已知区域转移。未见库存只减去本次实抽，
        # 按点数顺序保留每张实体牌，使同一随机流仍命中相同的下标。
        if len(drawn) == 1:
            i = cards.index(drawn[0])
            remaining = cards[:i] + cards[i + 1 :]
        elif drawn:
            rest = list(cards)
            for rank in drawn:
                rest.remove(rank)
            remaining = tuple(rest)
        if plan is not None and move.draw_count <= 1:
            if drawn not in plan.after:
                plan.after[drawn] = transition(state, choice, move, drawn)
            state = plan.after[drawn]
        else:
            state = transition(state, choice, move, drawn)
    # 余下部分若遇到规则缺口，保守地将整条路径计为未知。
    return None, steps


class Evaluation:
    """一个策略一套新计数。根部单抽按库存分层，整手按实体无放回重抽。"""

    def __init__(self, state: GameState, actions: list[Action], policy: Policy, seed: int) -> None:
        self.policy = policy
        self.seed = seed
        self.state = state
        self.cards = deck(state)
        self.moves: dict[Action, MovePreview] = {}
        self.samples: dict[Action, Samples] = {}
        self.count = 0
        self.depth = 0
        self.certain: set[tuple[Action, str]] = set()
        self.first: dict[tuple[Action, str], GameState] = {}
        self.plans: dict[GameState, _Step] = {}
        self.other_plans: dict[GameState, _Step] = {}
        # 与抽牌和探索随机流独立。每个动作都从同一策略序列的开头取样。
        # 同一次模拟的双方沿用同一组已冻结的选择，不能根据牌序和输赢改选。
        stream = Random(f"i7/style/{seed}")
        self.starts = {r: stream.random() < 0.5 for r in (*CARDS, "")}
        self.sequence: tuple[str, ...] = ()
        self.pending: list[tuple[Action, str, Distribution | None]] | None = None
        for a in actions:
            move = legal_preview(state, a)
            self.moves[a] = move
            weights = None
            if move.draw_count == 1 and not move.issues:
                weights = {r: Fraction(n, len(self.cards)) for r, n in Counter(self.cards).items()}
            self.samples[a] = Samples(weights)

    def plan(self, weighted: bool) -> None:
        """首轮先覆盖所有点数，之后按实体库存分配。次序在首个样本前确定。"""
        if weighted:
            counts = Counter(self.cards)
            self.sequence = tuple(
                rank
                for i in range(max(counts.values(), default=0))
                for rank, n in counts.items()
                if i < n
            )
        self.pending = []

    def commit(self) -> None:
        assert self.pending is not None
        self.pending.clear()

    def rollback(self) -> int:
        """一次可能跨多个动作的配额没有走完，整批撤销，同时保留实际耗时与工作量。"""
        assert self.pending is not None
        for a, rank, outcome in self.pending:
            sample = self.samples[a]
            layer = sample.layers[rank]
            if outcome is None:
                sample.missing -= 1
                layer.missing -= 1
            else:
                sample.valid -= 1
                layer.valid -= 1
                layer.win -= outcome[0]
                layer.draw -= outcome[1]
                layer.loss -= outcome[2]
        n = len(self.pending)
        self.commit()
        return n

    def step(self, search: _Search, action: Action) -> bool:
        move = self.moves[action]
        sample = self.samples[action]
        layers = (
            self.sequence
            if self.sequence and move.draw_count == 1 and not move.issues
            else tuple(sample.layers)
        )
        layer = layers[(sample.valid + sample.missing) % len(layers)]
        # 同轮不同候选共用一条评估随机流的起点。每个候选仍从自己的余牌
        # 无放回抽取，前一候选消耗的随机数不会改变下一候选的牌序。
        index = sample.valid + sample.missing
        rng = Random((self.seed << 64) | index)
        policy, plans = self.policy, self.plans
        if policy.alternate is not None:
            # 在每个首抽层内交替，让奇数余下的一次由预先独立的随机位决定。
            seen = sample.layers[layer]
            if self.starts[layer] == bool((seen.valid + seen.missing) % 2):
                policy, plans = policy.alternate, self.other_plans
        result = None
        if move.issues:
            search.warnings["余牌不足，重洗规则未确认，相关分支保留范围"] = None
        else:
            key = (action, layer)
            child = self.first.get(key)
            if child is None:
                drawn = (layer,) if layer else draw_cards(rng, self.cards, move.draw_count)
                child = transition(self.state, action, move, drawn)
                if move.draw_count <= 1:
                    self.first[key] = child
            result, depth = rollout(search, policy, child, rng, plans)
            self.depth = max(self.depth, depth + 1)
            if depth == 0 and result and move.draw_count <= 1 and key not in self.certain:
                # 某一路径恰好能直接回传子分布，不代表另一种应对也有相同分布。
                other = self.policy.alternate if policy is self.policy else self.policy
                if other is None or other.continuation(child) == result:
                    self.certain.add(key)
        if search.stop():
            return False
        sample.add(layer, result)
        if self.pending is not None:
            self.pending.append((action, layer, result))
        self.count += 1
        return True

    def covered(self, action: Action) -> bool:
        """所有正概率层均已回传固定完整子分布，再抽不会改变该估计。"""
        sample = self.samples[action]
        return sample.valid >= MIN_SAMPLES and all(
            (action, layer) in self.certain for layer in sample.layers
        )
