"""按公开首抽轮换求值。覆盖只认严格证据和已完成路径，不认生成或访问。"""

from collections import Counter, deque
from dataclasses import dataclass

from ..domain import RANKS, Action
from ..domain.rules import slot_points
from .mcts import Edge, Node
from .model import ReplyCheck


def critical(node: Node) -> tuple[Edge, ...]:
    """交棒、同方单换后都从实际行动者生成。末两空位检查全部应对。"""
    if not node.edges:
        return ()
    state = node.state
    if state.board.count(None) <= 2:
        return tuple(node.order)
    best = max(e.move.score_delta for e in node.order if e.move)
    other = state.hands.opponent if node.maximize else state.hands.me
    # 对方的最高落点也要抢查，即使它比当前手里的另一张得分低。
    enemy = {
        rank: slot_points(state.board, rank).score
        for rank, c in zip(RANKS, state.board, strict=True)
        if c is None and (rank in other or "X" in other)
    }
    threat = max(enemy.values(), default=0)
    return tuple(
        e
        for e in node.order
        if e.move
        and (
            e.action.kind == "take_joker"
            or e.move.score_delta == best
            or (e.action.slot_rank and enemy.get(e.action.slot_rank) == threat)
        )
    )


def checked(edge: Edge) -> bool:
    return edge.strict.lower == edge.strict.upper or edge.visits > edge.unknown


def reply_priors(roots: list[Edge]) -> dict[Node, dict[Action, float]]:
    """首抽后换人时，对手手牌相同。用其它层对同一应对的观察缓和小样本偏差。

    只给冻结时的动作比较提供先验，不补访问、不合并局面、不参与独立估值。
    按库存加权，排除本层和没有完成回报的层。单换会改变行动者手牌，
    即使动作名字相同也不能套用其它首抽后的先验。
    """
    result: dict[Node, dict[Action, float]] = {}
    for root in roots:
        if root.action.kind not in ("play", "play_joker") or len(root.children) < 2:
            continue
        weights: Counter[str] = Counter()
        # 每个子节点的库存都是原库存去掉已经抽到的一张。
        for (rank,), child in root.children.items():
            weights[rank] = child.cards.count(rank) + 1
        sums: dict[Action, tuple[float, int]] = {}
        evidence: dict[Node, dict[Action, tuple[float, int]]] = {}
        for (rank,), child in root.children.items():
            evidence[child] = {}
            for a, e in child.edges.items():
                valid = e.visits - e.unknown
                if not valid:
                    continue
                weight = weights[rank]
                value = (e.reward - 0.5 * e.unknown) / valid
                part = weight * (value if child.maximize else 1 - value)
                total, n = sums.get(a, (0.0, 0))
                sums[a] = total + part, n + weight
                evidence[child][a] = part, weight
        for child, own in evidence.items():
            prior = result[child] = {}
            for a, (total, n) in sums.items():
                part, weight = own.get(a, (0.0, 0))
                if n - weight >= 4:
                    prior[a] = (total - part) / (n - weight)
    return result


@dataclass(frozen=True, slots=True)
class Support:
    """同一落牌后的其它首抽层。每个动作只与同层有记录的默认走法比较。"""

    others: tuple[tuple[int, dict[Action, tuple[float, float, float]]], ...]
    inventory: int

    def confirmed(self, base: Edge, challenger: Edge, maximize: bool) -> bool:
        """本层两招都有实际回报、没有未知，且与独立于本层的对照方向一致。"""
        if min(base.visits, challenger.visits) < 4 or base.unknown or challenger.unknown:
            return False
        gap = challenger.reward / challenger.visits - base.reward / base.visits
        if (gap if maximize else -gap) < 0.125:
            return False
        return self.consistent(base.action, challenger.action)

    def consistent(self, baseline: Action, rival: Action) -> bool:
        # 只用于减弱先验。覆盖须按实体库存，而不能按 UCT 访问次数。
        n = weight = supported = 0
        gain = error = 0.0
        gaps = []
        for copies, actions in self.others:
            if baseline not in actions or rival not in actions:
                continue
            _, high, a = actions[baseline]
            low, _, b = actions[rival]
            gap = low - high
            n += 1
            weight += copies
            supported += copies if gap > 0 else 0
            gain += copies * gap
            error += copies * copies * (a + b)
            gaps.append((copies, gap))
        if n < 4 or 2 * weight < self.inventory or 3 * supported < 2 * weight:
            return False
        mean = gain / weight
        error += sum((copies * (gap - mean)) ** 2 for copies, gap in gaps)
        # 访问是自适应的，这只是抵抗噪声的阈值，不是置信度或最优证明。
        return mean >= 0.08 and gain * gain >= 4 * error


def paired_support(roots: list[Edge]) -> dict[Node, Support]:
    result: dict[Node, Support] = {}
    for root in roots:
        if root.action.kind not in ("play", "play_joker") or len(root.children) < 5:
            continue
        layers: dict[Node, tuple[int, dict[Action, tuple[float, float, float]]]] = {}
        for (rank,), child in root.children.items():
            data: dict[Action, tuple[float, float, float]] = {}
            for action, e in child.edges.items():
                if e.strict.lower == e.strict.upper:
                    v = float(e.strict.lower if child.maximize else 1 - e.strict.lower)
                    data[action] = (v, v, 0.0)
                elif e.visits > e.unknown:
                    total = e.reward if child.maximize else e.visits - e.reward
                    valid = total - 0.5 * e.unknown
                    data[action] = (
                        valid / e.visits,
                        (valid + e.unknown) / e.visits,
                        0.25 / (e.visits - e.unknown),
                    )
            layers[child] = child.cards.count(rank) + 1, data
        for node, (own, _) in layers.items():
            # 真实库存也包括整个探索中未触达的层。不得用少量已见层推断普遍性。
            others = tuple(entry for child, entry in layers.items() if child is not node)
            result[node] = Support(others, len(node.cards) + 1 - own)
    return result


@dataclass(slots=True)
class Layer:
    root: Edge
    drawn: tuple[str, ...]
    copies: int
    targets: tuple[Edge, ...] | None = None

    def pending(self, child: Node | None) -> Edge | None:
        if child is None or child.strict.distribution or child.policy:
            return None
        if self.targets is None:
            self.targets = critical(child)
        # 试探遇到未知重洗仍保留该次缺口。先轮换到其它未试项，再补查两次，
        # 不让始终未定义的动作占满预算。
        return min(
            (e for e in self.targets if not checked(e) and e.visits < 3),
            key=lambda e: e.visits,
            default=None,
        )

    def describe(self) -> list[ReplyCheck]:
        child = self.root.children.get(self.drawn)
        action = self.root.action
        rank = self.drawn[0] if self.drawn else ""
        if child is None:
            return [ReplyCheck(action, rank, self.copies, None, None, "missing")]
        actor = child.state.active_player
        known = child.strict.lower == child.strict.upper or bool(child.policy)
        if self.targets is None:
            self.targets = critical(child)
        if not self.targets:
            return [
                ReplyCheck(
                    action,
                    rank,
                    self.copies,
                    actor,
                    None,
                    "strict" if known else "missing",
                    bounds=(str(child.strict.lower), str(child.strict.upper)),
                )
            ]
        rows = []
        for e in self.targets:
            evidence = (
                "strict"
                if e.strict.lower == e.strict.upper
                else "path"
                if checked(e)
                else "decided"
                if known
                else "missing"
            )
            rows.append(
                ReplyCheck(
                    action,
                    rank,
                    self.copies,
                    actor,
                    e.action,
                    evidence,
                    e.visits - e.unknown,
                    e.unknown,
                    e.reward - e.unknown * 0.5,
                    (str(e.strict.lower), str(e.strict.upper)),
                )
            )
        return rows


class ReplyQueue:
    def __init__(self, root: Node, live: list[Edge]) -> None:
        ranks = Counter(root.cards)
        self.layers: list[Layer] = []
        # 同一轮先给各个候选一次机会，轮换到下一点数。四张重抽由无放回采样处理。
        for i, (rank, n) in enumerate(ranks.items() or [("", 1)]):
            for edge in live:
                move = edge.move
                assert move
                if move.issues or move.draw_count > 1:
                    continue
                if move.draw_count:
                    self.layers.append(Layer(edge, (rank,), n))
                elif not i:
                    self.layers.append(Layer(edge, (), 1))
        self.todo = deque(self.layers)

    def peek(self, live: list[Edge]) -> Layer | None:
        """清走已解决或失去竞争力的项，不改变待查项的轮换顺序。"""
        while self.todo:
            layer = self.todo[0]
            if layer.root in live:
                child = layer.root.children.get(layer.drawn)
                if child is None or layer.pending(child):
                    return layer
            self.todo.popleft()
        return None

    def next(self, live: list[Edge]) -> Layer | None:
        layer = self.peek(live)
        if layer:
            self.todo.rotate(-1)
        return layer

    def describe(self, live: list[Edge]) -> tuple[ReplyCheck, ...]:
        return tuple(row for layer in self.layers if layer.root in live for row in layer.describe())
