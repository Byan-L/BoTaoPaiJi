"""只用 UCT 寻找继续走法。严格界按真实分支质量回传，与访问次数无关。"""

from fractions import Fraction
from math import log, sqrt
from random import Random

from ..domain import Action, GameState
from ..domain.rules import legal_actions, legal_preview, transition
from .bounds import OUTCOMES, UNKNOWN, ZERO, Distribution, Value, compare, decision_value
from .cache import local_key
from .endgame import LastSlot, reply_after_play
from .fallback import Style, preferred
from .mcts import Edge, Node, branch_count, draw_cards, probability, representatives
from .model import DecisionOptions
from .policy import Continuation, Policy, Residual, rollout
from .responses import ReplyQueue, Support, paired_support, reply_priors
from .result import competitive
from .search import _refine, _Search


def _values(node: Node) -> dict[Action, Value]:
    return {a: e.strict for a, e in node.edges.items()}


def _best(
    node: Node,
    shrink: int,
    balanced: bool = True,
    guard: bool = False,
    peers: dict[Action, float] | None = None,
    style: Style = "balanced",
    support: Support | None = None,
) -> Continuation | None:
    if node.strict.distribution:
        return node.strict.distribution
    if not node.edges:
        return None
    if node.policy:
        return node.policy[0]
    if len(node.edges) == 1:
        return next(iter(node.edges))
    if all(e.strict is UNKNOWN for e in node.edges.values()):
        # 所有动作严格界相同且尚未收紧。没有证明，没有候选需要排除。
        edges = list(node.edges.values())
        if not any(e.visits for e in edges):
            return None
        protects_draw = False
        baseline = preferred(node.state, list(node.edges), style)
    else:
        values = _values(node)
        if proven := compare(values, node.maximize).best:
            return proven[0]
        live = competitive(values, node.maximize)
        edges = [e for a, e in node.edges.items() if a in live]
        if not any(e.visits or e.strict.lower == e.strict.upper for e in edges):
            return None
        baseline = preferred(node.state, [e.action for e in edges], style)

        def guaranteed(edge: Edge) -> float:
            value = edge.strict.lower if node.maximize else 1 - edge.strict.upper
            return float(value)

        if guard and (secured := max(guaranteed(e) for e in edges)):
            # 越界后只用严格证据选择保底动作。重评不沿用冲突样本。
            edges = [e for e in edges if guaranteed(e) == secured]
        protects_draw = any(e.strict.distribution and guaranteed(e) > 0 for e in edges)
    pooled = (sum(e.reward for e in edges) + 1) / (sum(e.visits for e in edges) + 2)
    if not node.maximize:
        pooled = 1 - pooled
    # 线索很少时先验能抑制一两次幸运单换。任一应对累积足够证据后，
    # 包括从未试过的默认应对在内，所有走法的这项偏好都应一起衰减。
    visits = max(e.visits for e in edges)
    bias = 0.4 * shrink / (shrink + visits / 2) if shrink else 0.0

    def preference(edge: Edge) -> float:
        # 同一落牌之后的其它层只协助防守打法，且当前层也须有直接证据。
        # 只缩小该应对与默认走法间的先验差，不连带抬高第三种走法。
        if edge.action == baseline:
            return 1.0
        if (
            style == "defend"
            and peers
            and support
            and baseline in peers
            and peers.get(edge.action, 0.0) > peers[baseline]
            and support.confirmed(node.edges[baseline], edge, node.maximize)
        ):
            return 0.4
        return 0.2

    def score(edge: Edge) -> float:
        if edge.strict.lower == edge.strict.upper:
            value = float(edge.strict.lower)
            return value if node.maximize else 1 - value
        reward = edge.reward if node.maximize else edge.visits - edge.reward
        if balanced:
            prior = pooled
            if peers and edge.action in peers:
                prior = (pooled + 2 * peers[edge.action]) / 3
            prior = (1 - bias) * prior + bias * preference(edge)
        else:
            prior = 0.5 if edge.action == baseline else 0.0
        if not edge.visits:
            return 0.0 if protects_draw else prior
        estimate = (reward - edge.unknown * 0.5 + shrink * prior) / (edge.visits + shrink)
        # 已有严格保平时，少量幸运路径不足以支持放弃它。只影响继续策略，
        # 随访问量增加减弱，绝不改变严格界、独立评估或排除任何动作。
        return estimate - 0.7 / sqrt(edge.visits) if protects_draw else estimate

    chosen = max(edges, key=score)
    # 冻结的是继续策略。若所选动作已有严格子分布，可直接按该分布评估，
    # 不必再次随机抽牌。这并未证明该动作最优，根动作仍按估算处理。
    return chosen.strict.distribution or chosen.action


def _collapse(
    node: Node,
    choice: Continuation,
    choices: dict[GameState, Continuation],
    parts: dict[GameState, Residual] | None = None,
) -> Continuation:
    """冻结时按实体牌权重合并已有完整分布的后继，末三空位可只抽未知部分。

    不使用探索回报。此结果只进入独立评估，不回写严格界或缓存。
    """
    if not isinstance(choice, Action) or node.state.history_mode != "full":
        return choice
    edge = node.edges.get(choice)
    if not edge or not edge.move or edge.move.issues:
        return choice
    # 已证首选可能由 _best 以动作返回，例如取回 X 不抽牌且无展开子节点。
    # 既然冻结的就是这个动作，使用它自己的严格分布，避免重新抽样引入误差。
    if edge.strict.distribution is not None:
        return edge.strict.distribution
    if edge.move.draw_count > 1:
        return choice
    if not edge.move.draw_count:
        direct = edge.children.get(())
        if direct and isinstance(dist := choices.get(direct.state), tuple):
            return dist
        return choice
    partial = parts is not None and node.state.board.count(None) <= 3
    if not edge.children or (not partial and len(edge.children) != len(set(node.cards))):
        return choice
    win = draw = loss = ZERO
    known: set[str] = set()
    for (rank,), child in edge.children.items():
        outcome = choices.get(child.state)
        if not isinstance(outcome, tuple):
            if not partial:
                return choice
            continue
        known.add(rank)
        p = Fraction(node.cards.count(rank), len(node.cards))
        win += p * outcome[0]
        draw += p * outcome[1]
        loss += p * outcome[2]
    if not known:
        return choice
    if partial and parts is not None:
        rest = tuple(rank for rank in node.cards if rank not in known)
        if rest:
            parts[node.state] = Residual(
                (win, draw, loss), rest, Fraction(len(rest), len(node.cards))
            )
            return choice
    return win, draw, loss


class _DrawCycle:
    """一项根动作一次洗完在库的所有实体牌，按张轮流探索首抽。"""

    def __init__(self, seed: int) -> None:
        self.rng = Random(seed)
        self.block: list[str] = []

    def draw(self, cards: tuple[str, ...]) -> tuple[str]:
        if not self.block:
            self.block = list(cards)
            self.rng.shuffle(self.block)
        return (self.block.pop(),)


class Explorer:
    def __init__(self, search: _Search, options: DecisionOptions, actions: list[Action]) -> None:
        self.search = search
        self.options = options
        self.rng = Random(options.seed)
        self.deal_seed = Random(f"i7/pair/{options.seed}")
        self.cycles: dict[Edge, _DrawCycle] = {}
        self.fallback = Policy.freeze({}, options.endgame)
        state = search.request.snapshot.state
        self.root = Node(state)
        self.root.expand(representatives(state, actions, options.merge_inert))
        self.seen: dict[GameState, Node] = {}
        self.depth = self.off_tree = self.count = 0
        lookup = {local_key(state, a, options.merge_inert): e for a, e in self.root.edges.items()}
        self.aliases = {a: lookup[local_key(state, a, options.merge_inert)] for a in search.root}
        for a, edge in self.root.edges.items():
            edge.strict = search.root[a]
            edge.move = legal_preview(state, a)
        self.refresh()
        self.replies = ReplyQueue(self.root, self.live if options.responses else [])

    def refresh(self) -> None:
        eligible = competitive(self.search.root, self.root.maximize)
        self.live = [
            edge
            for a, edge in self.root.edges.items()
            if a in eligible and not edge.strict.distribution
        ]

    def freeze(self, *, guard: bool = False) -> Policy:
        # 同一棵探索树、不加 UCT 探索奖励。两种中盘先验都逐节点尊重严格证据，
        # 先分别合并可完整回传的条件分布，再冻结为一份等权策略。
        defense: dict[GameState, Continuation] = {}
        tempo: dict[GameState, Continuation] = {}
        first: dict[GameState, Residual] = {}
        second: dict[GameState, Residual] = {}
        profiles: tuple[
            tuple[Style, dict[GameState, Continuation], dict[GameState, Residual]], ...
        ] = (
            ("defend", defense, first),
            ("tempo", tempo, second),
        )
        priors = reply_priors(self.live) if self.options.responses else {}
        support = paired_support(self.live) if self.options.responses else {}
        for i, (state, node) in enumerate(reversed(self.seen.items())):
            if i % 64 == 0 and self.search.stop():
                # 未冻结完整时调度器也会看到相同的停止条件，不启动新路径。
                return self.fallback
            for style, choices, parts in profiles:
                choice = _best(
                    node,
                    self.options.policy_shrink,
                    self.options.responses,
                    guard,
                    priors.get(node),
                    style,
                    support.get(node),
                )
                if choice is not None:
                    choices[state] = (
                        _collapse(node, choice, choices, parts) if self.options.adaptive else choice
                    )
        alternate = Policy.freeze(tempo, self.options.endgame, "tempo", parts=second)
        return Policy.freeze(defense, self.options.endgame, "defend", alternate, first)

    def child(self, state: GameState) -> Node:
        node = Node(state)
        s, o = self.search, self.options
        if state.is_terminal or s.stop():
            return node
        holes = state.board.count(None)
        if o.endgame and holes == 1:
            shortcut = LastSlot.inspect(state).value(state)
            if shortcut:
                node.strict = shortcut
                return node
        actions = representatives(state, legal_actions(state), o.merge_inert)
        if holes <= 2 and state.history_mode == "full" and o.leaf_nodes:
            # 若首层就远超整次子搜索的额度，逐次重启截断 C0 很少能完成一层。
            # 保留末格推导、两空位应对检查和按真实抽牌继续展开的机会。
            width = branch_count(state, actions) * (1 + state.trade_capacity)
            if width <= o.leaf_nodes:
                node.strict = s.try_exact(state, o.leaf_nodes, policy=node.policy)
                if node.strict.distribution or s.stop():
                    return node
        if s.expand():
            if by_score := s.child_margin(state, actions):
                node.strict = by_score
                return node
            node.expand(actions)
            for a, edge in node.edges.items():
                edge.move = legal_preview(state, a)
                if edge.move.is_terminal:
                    terminal = transition(state, a, edge.move, ()).terminal_outcome
                    assert terminal
                    edge.strict = OUTCOMES[terminal]
                elif (
                    holes <= 3 and s.guarantee and (exact := s.guarantee.after(state, a, edge.move))
                ):
                    edge.strict = exact
                elif (
                    o.endgame
                    and holes == 2
                    and a.kind in ("play", "play_joker")
                    and not edge.move.issues
                    and state.history_mode == "full"
                ):
                    if not s.expand():
                        return node
                    edge.strict = reply_after_play(state, a, edge.move)
            node.strict = _refine(node.strict, decision_value(_values(node), node.maximize))
        return node

    def select(self, node: Node) -> Edge:
        if node is self.root:
            live = self.live
        elif node.policy:
            return node.edges[node.policy[0]]
        elif all(e.strict is UNKNOWN for e in node.order):
            live = node.order
        else:
            values = _values(node)
            if winning := compare(values, node.maximize).best:
                return node.edges[winning[0]]
            eligible = competitive(values, node.maximize)
            live = [e for e in node.order if e.action in eligible]
            # 已证败招无需反复试走。先把探索用于仍有保平或获胜可能的动作。
            # 所有等值来源均保留在严格界、覆盖记录和最终比较中。
            if self.options.adaptive:
                live = [
                    e
                    for e in live
                    if (e.strict.upper > ZERO if node.maximize else e.strict.lower < 1)
                ] or live
        bonus = self.options.exploration * sqrt(log(max(1, node.visits)))
        return max(live, key=lambda e: e.uct(node.maximize, bonus))

    def backup(
        self, node: Node, edge: Edge, drawn: tuple[str, ...], child: Node, old: Value
    ) -> None:
        if child.strict == old or (drawn and node.state.history_mode != "full"):
            return
        if node is self.root and self.options.sampling_only:
            return
        edge.expectation.update(probability(node.state.unseen_by_rank, drawn), child.strict, old)
        edge.strict = _refine(edge.strict, edge.expectation.result())
        if node is self.root:
            self.search.update_root(edge.action, edge.strict)
            self.refresh()
        else:
            node.strict = _refine(node.strict, decision_value(_values(node), node.maximize))

    def visit(
        self, node: Node, depth: int = 1, force: Edge | None = None, *, stream: Random | None = None
    ) -> Distribution | None:
        rng = stream or self.rng
        s = self.search
        self.depth = max(self.depth, depth)
        layer = self.replies.next(self.live) if node is self.root else None
        edge = layer.root if layer else force or self.select(node)
        move = edge.move
        assert move
        result = edge.strict.distribution
        child = None
        drawn: tuple[str, ...] = ()
        old = UNKNOWN
        if move.issues:
            s.warnings["余牌不足，重洗规则未确认，相关分支保留范围"] = None
        elif result is None:
            if not edge.visits and move.draw_count and not s.expand():
                return None
            if layer:
                drawn = layer.drawn
            elif node is self.root and move.draw_count == 1 and self.options.adaptive:
                # 先查完关键应对才开始轮换。各招独立保留未走过的首抽，
                # 后续路径使用本招的随机流，并从子局面的实际剩余牌中取牌。
                if edge not in self.cycles:
                    self.cycles[edge] = _DrawCycle(self.deal_seed.getrandbits(64))
                cycle = self.cycles[edge]
                drawn = cycle.draw(node.cards)
                rng = cycle.rng
            else:
                drawn = draw_cards(rng, node.cards, move.draw_count)
            child = edge.children.get(drawn)
            if child is None:
                after = transition(node.state, edge.action, move, drawn)
                child = self.child(after)
                if s.stop():
                    return None
                edge.children[drawn] = child
                previous = self.seen.get(after)
                if previous is None or (
                    not previous.strict.distribution and child.strict.distribution
                ):
                    self.seen[after] = child
                result = child.strict.distribution
                if result is None and layer and (reply := layer.pending(child)):
                    result = self.visit(child, depth + 1, reply, stream=rng)
                elif result is None:
                    # 首次到达只保留一层，后续用固定临时策略走完。
                    self.off_tree += 1
                    if child.policy:
                        policy = Policy.freeze({after: child.policy[0]}, self.options.endgame)
                    else:
                        policy = self.fallback
                    result, extra = rollout(s, policy, after, rng)
                    self.depth = max(self.depth, depth + extra)
            else:
                old = child.strict
                result = old.distribution
                if result is None:
                    result = self.visit(
                        child, depth + 1, layer.pending(child) if layer else None, stream=rng
                    )
        if not s.stop():
            node.visits += 1
            edge.record(result)
            if node is self.root:
                self.count += 1
                s.simulations += 1
                s.unresolved += int(result is None)
            if child is not None:
                self.backup(node, edge, drawn, child, old)
        return result

    def settled(self) -> bool:
        """所有竞争动作不抽或只抽一张，且每个实抽后的最优分布都已知。"""
        for edge in self.live:
            assert edge.move
            if edge.move.issues or edge.move.draw_count > 1:
                return False
            count = len(set(self.root.cards)) if edge.move.draw_count else 1
            if len(edge.children) != count or any(
                not node.strict.distribution for node in edge.children.values()
            ):
                return False
        return True
