"""请求内的 UCT 树。访问统计和真实概率加权的严格界各自独立更新。"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from fractions import Fraction
from math import ceil, comb, log, pow, prod, sqrt
from random import Random

from ..domain import (
    CARDS,
    RANKS,
    RULES,
    Action,
    GameState,
    MatchSnapshot,
    MovePreview,
    apply_action,
    list_legal_actions,
    preview_action,
)
from ..domain.rules import slot_points
from .bounds import ONE, OUTCOMES, UNKNOWN, Distribution, Expectation, decision_value
from .cache import ActionKey, action_key, local_key, state_key
from .model import AnalysisResult, HybridOptions
from .result import competitive
from .samples import MIN_SAMPLES, Samples
from .search import _refine, _Search


def representatives(state: GameState, actions: list[Action], merge: bool = False) -> list[Action]:
    unique: dict[ActionKey, Action] = {}
    for action in actions:
        unique.setdefault(local_key(state, action, merge), action)
    return list(unique.values())


def deck(state: GameState) -> tuple[str, ...]:
    return tuple(c for c, n in zip(CARDS, state.unseen_by_rank, strict=True) for _ in range(n))


def draw_cards(rng: Random, cards: tuple[str, ...], n: int) -> tuple[str, ...]:
    if n == 0:
        return ()
    if n == 1:
        return (rng.choice(cards),)
    return tuple(sorted(rng.sample(cards, n), key=CARDS.index))


def probability(stock: tuple[int, ...], drawn: tuple[str, ...]) -> Fraction:
    if not drawn:
        return ONE
    ways = prod(comb(stock[CARDS.index(r)], k) for r, k in Counter(drawn).items())
    return Fraction(ways, comb(sum(stock), len(drawn)))


def branch_count(state: GameState, actions: list[Action]) -> int:
    """单抽按点数、全换按有界多重组合计数，无需建立全部后继。"""
    counts = state.unseen_by_rank
    single = sum(n > 0 for n in counts)
    total = 0
    for a in actions:
        if a.kind == "trade_all":
            ways = [1, 0, 0, 0, 0]
            for n in counts:
                ways = [sum(ways[max(0, k - n) : k + 1]) for k in range(5)]
            total += max(1, ways[4])
        elif a.kind == "take_joker" or (a.kind != "trade_one" and state.board.count(None) == 1):
            total += 1
        else:
            total += max(1, single)
    return total


def width_limit(visits: int, k: float, alpha: float) -> int:
    return max(1, ceil(k * pow(visits, alpha)))


class Edge:
    def __init__(self, action: Action) -> None:
        self.action = action
        self.visits = 0
        self.reward = 0.0
        self.unknown = 0
        self.children: dict[tuple[str, ...], Node] = {}
        self.move: MovePreview | None = None
        self.strict = UNKNOWN
        self.expectation = Expectation()
        self.samples: Samples | None = None

    def uct(self, maximize: bool, exploration: float) -> float:
        if not self.visits:
            return float("inf")
        mean = self.reward / self.visits
        if self.samples and len(self.samples.layers) > 1:
            estimate = self.samples.estimate()
            if estimate:
                mean = float((estimate.lower + estimate.upper) / 2)
        return (mean if maximize else 1 - mean) + exploration / sqrt(self.visits)

    def record(self, outcome: Distribution | None) -> None:
        self.visits += 1
        self.unknown += int(outcome is None)
        self.reward += float(outcome[0]) + float(outcome[1]) / 2 if outcome else 0.5


class Node:
    def __init__(self, state: GameState) -> None:
        self.state = state
        self.cards = deck(state)
        self.maximize = state.active_player == "me"
        self.edges: dict[Action, Edge] = {}
        self.order: list[Edge] = []
        self.visits = 0
        self.strict = OUTCOMES[state.terminal_outcome] if state.terminal_outcome else UNKNOWN
        self.policy: list[Action] = []

    def expand(self, actions: list[Action]) -> None:
        self.edges = {a: Edge(a) for a in actions}

        def priority(edge: Edge) -> int:
            a = edge.action
            if a.kind in ("play", "play_joker") and a.slot_rank:
                board = self.state.board
                points = slot_points(board, a.slot_rank).score
                other = "opponent" if self.maximize else "me"
                margin = self.state.scores[a.actor] + points - self.state.scores[other]
                if board.count(None) == 1:
                    return 10 if margin > 0 else 9 if margin == 0 else -2
                if board.count(None) == 2:
                    after = list(board)
                    after[RANKS.index(a.slot_rank)] = a.slot_rank
                    target = RANKS[after.index(None)]
                    if (target in self.state.hands[other] or "X" in self.state.hands[other]) and (
                        slot_points(after, target).score > margin
                    ):
                        return -2
                return points
            return 0 if a.kind == "take_joker" else -1

        self.order = sorted(self.edges.values(), key=priority, reverse=True)

    def choose(self, options: HybridOptions, live: list[Edge] | None = None) -> Edge:
        if live is not None:
            # 按访问次数轮转，遇到重洗的动作不会饿死其他候选。
            if any(e.samples and e.samples.valid < MIN_SAMPLES for e in live):
                return min(live, key=lambda e: e.visits)
            choices = live
        elif self.policy:
            return self.edges[self.policy[0]]
        elif options.method == "F2":
            choices = self.order[: width_limit(self.visits, options.action_k, options.action_alpha)]
        else:
            choices = self.order
        factor = options.exploration * sqrt(log(max(1, self.visits)))
        return max(choices, key=lambda e: e.uct(self.maximize, factor))


class Tree:
    def __init__(self, search: _Search, options: HybridOptions, root: Node) -> None:
        self.search = search
        self.options = options
        self.rng = Random(options.seed)
        self.root = root
        self.retained = self.off_tree = self.max_depth = 0
        self.live: list[Edge] = []
        self.stratified: list[tuple[Action, Samples]] = []
        search.samples = {}
        aliases = {action_key(root.state, a): e for a, e in root.edges.items()}
        for a, edge in root.edges.items():
            edge.strict = search.root[a]
            move = edge.move = preview_action(search.request.snapshot, a)
            weights = None
            if options.method == "F1" and move.draw_count == 1 and not move.issues:
                weights = {r: Fraction(n, len(root.cards)) for r, n in Counter(root.cards).items()}
            edge.samples = Samples(weights)
            if weights:
                self.stratified.append((a, edge.samples))
        for a in search.root:
            sample = aliases[action_key(root.state, a)].samples
            assert sample
            search.samples[a] = sample
        self.refresh()

    def refresh(self) -> None:
        eligible = competitive(self.search.root, self.root.maximize)
        self.live = [
            e
            for a, e in self.root.edges.items()
            if a in eligible and e.strict.lower != e.strict.upper
        ]

    def new_child(self, state: GameState) -> Node:
        child = Node(state)
        if state.is_terminal:
            return child
        actions = representatives(state, list_legal_actions(state, RULES))
        o = self.options
        if (
            o.method != "D"
            and state.history_mode == "full"
            and state.board.count(None) <= 2
            and o.leaf_nodes
            and branch_count(state, actions) * (1 + state.trade_capacity) <= o.leaf_width
        ):
            child.strict = self.search.try_exact(state, o.leaf_nodes, policy=child.policy)
            if child.strict.distribution or self.search.stop():
                return child
        if self.search.expand():
            child.expand(actions)
        return child

    def sample(self, node: Node, edge: Edge, depth: int, save: bool) -> Distribution | None:
        s, o = self.search, self.options
        if s.stop():
            return None
        self.max_depth = max(self.max_depth, depth)
        if not edge.move:
            edge.move = preview_action(
                MatchSnapshot("", 0, RULES.ruleset_id, node.state), edge.action
            )
        move = edge.move
        layer = ""
        outcome = None
        if move.issues:
            s.warnings["余牌不足，重洗规则未确认，未解决路径单列"] = None
        else:
            if not edge.visits and move.draw_count and not s.expand():
                return None
            drawn: tuple[str, ...]
            if edge.samples and "" not in edge.samples.layers:
                ranks = tuple(edge.samples.layers)
                layer = ranks[edge.visits % len(ranks)]
                drawn = (layer,)
            else:
                drawn = draw_cards(self.rng, node.cards, move.draw_count)
            child = edge.children.get(drawn)
            old = child.strict if child else UNKNOWN
            if child is None:
                # DPW 的名额限制只影响保留，不改变本次实抽结果或分布。
                if (
                    save
                    and o.method == "F2"
                    and len(edge.children) >= width_limit(edge.visits, o.chance_k, o.chance_alpha)
                ):
                    save = False
                    self.off_tree += 1
                child = self.new_child(apply_action(node.state, RULES, edge.action, drawn))
                if save:
                    edge.children[drawn] = child
                    self.retained += 1
            if s.stop():
                return None
            outcome = child.strict.distribution
            if outcome is None:
                outcome = self.sample(child, child.choose(o), depth + 1, save)
            if (
                save
                and not o.sampling_only
                and old != child.strict
                and (not drawn or node.state.history_mode == "full")
            ):
                # 未建树、未命中及分布未知的质量保留 [0, q]，与访问频率无关。
                edge.expectation.update(
                    probability(node.state.unseen_by_rank, drawn), child.strict, old
                )
                edge.strict = _refine(edge.strict, edge.expectation.result())
                if node is self.root:
                    s.update_root(edge.action, edge.strict)
                    self.refresh()
                else:
                    strict = decision_value(
                        {a: e.strict for a, e in node.edges.items()}, node.maximize
                    )
                    node.strict = _refine(node.strict, strict)
        if not s.stop():
            node.visits += 1
            edge.record(outcome)
            if edge.samples:
                edge.samples.add(layer, outcome)
                s.simulations += int(outcome is not None)
                s.unresolved += int(outcome is None)
        return outcome

    def run(self) -> AnalysisResult:
        s, o = self.search, self.options
        while self.live and not s.has_proof and not s.stop():
            if o.simulation_limit is not None and self.root.visits >= o.simulation_limit:
                s.stopped = "work_limit"
                break
            self.sample(self.root, self.root.choose(o, self.live), 1, True)
        if s.cancelled():
            s.stopped = "cancelled"
        result = s.result(s.stopped or "completed")
        return replace(
            result,
            retained_count=self.retained,
            rollout_count=self.off_tree,
            max_depth=self.max_depth,
            strata=tuple(
                (a, rank, layer.valid, layer.missing)
                for a, sample in self.stratified
                for rank, layer in sample.layers.items()
            ),
        )


def analyze(s: _Search, o: HybridOptions) -> AnalysisResult:
    snap = s.request.snapshot
    state = snap.state
    actions = list_legal_actions(state, RULES)
    s.root = dict.fromkeys(actions, UNKNOWN)
    representatives_ = representatives(state, actions)
    if s.stop():
        return s.result(s.stopped)
    if state.history_mode == "partial":
        s.warnings["假设漏记弃牌与未见牌随机混合，偏好弃牌可能使估算偏差"] = None
    if not o.sampling_only:
        previews = {a: preview_action(snap, a) for a in representatives_}
        if all(move.issues for move in previews.values()):
            return AnalysisResult(
                snap.match_id,
                snap.revision,
                s.request.request_id,
                "unavailable",
                "insufficient_data",
                warnings=tuple(
                    dict.fromkeys(i.message for p in previews.values() for i in p.issues)
                ),
                elapsed_ms=s.elapsed(),
            )
        if o.use_cache and o.method != "D" and state_key(state) in s.cache:
            s.try_exact(state, 0, root=True)
            return s.result(s.stopped or "completed")
        if len(actions) == 1:
            s.update_root(actions[0], UNKNOWN)
        for a, move in previews.items():
            if move.is_terminal:
                outcome = apply_action(state, RULES, a, ()).terminal_outcome
                assert outcome
                s.update_root(a, OUTCOMES[outcome])
        if s.stop() or all(v.distribution for v in s.root.values()):
            return s.result(s.stopped or "completed")
        holes = state.board.count(None)
        size = branch_count(state, representatives_)
        if (
            o.method != "D"
            and state.history_mode == "full"
            and holes <= 3
            and size * (1 + state.trade_capacity) <= o.root_width
        ):
            nodes = int(o.node_limit * o.root_exact_share) if o.node_limit is not None else None
            if nodes is None and o.budget_mode == "fixed_work":
                nodes = 7500
            until = int(o.time_budget_ms * o.root_exact_share) if o.budget_mode == "timed" else None
            s.try_exact(state, nodes, root=True, until_ms=until)
        if s.has_proof or s.stop():
            return s.result(s.stopped or "completed")
    if not s.expand():
        return s.result(s.stopped)
    root = Node(state)
    root.expand(representatives_)
    return Tree(s, o, root).run()
