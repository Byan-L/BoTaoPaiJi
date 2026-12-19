"""每次冻结时一次性决定追加批次，不检查评估阶段的胜负或排名。"""

from dataclasses import dataclass

from .mcts import Edge


@dataclass(frozen=True, slots=True)
class Share:
    mean: float
    change: float
    extra: int


def review_needed(edges: list[Edge], maximize: bool) -> bool:
    """只看探索记录。在未找到有力走法时先复核应对，再冻结独立评估。"""
    if not edges:
        return False
    for e in edges:
        if not e.visits:
            continue
        reward = e.reward if maximize else e.visits - e.reward
        if reward - e.unknown * 0.5 >= e.visits / 4:
            return False
    return True


def quotas(
    edges: list[Edge], maximize: bool, previous: dict[Edge, float], adaptive: bool
) -> tuple[float | None, dict[Edge, Share]]:
    def score(e: Edge) -> float:
        value = e.reward / e.visits if e.visits else 0.5
        return value if maximize else 1 - value

    # 以已经完成的探索为准，未见候选仍有保底。统一按行动方效用排序。
    values = {e: score(e) for e in edges}
    ordered = sorted(values.values(), reverse=True)
    gap = ordered[0] - ordered[1] if len(edges) > 1 else None
    shares = {}
    for edge, u in values.items():
        fluctuation = abs(u - previous.get(edge, u))
        near = len(ordered) > 1 and u >= ordered[1]
        uncertain = not edge.visits or edge.unknown > 0 or fluctuation > 0.04
        extra = 4
        if adaptive:
            if near:
                extra += 8 if gap is not None and gap < 0.02 else 4
            if uncertain or ordered[0] - u < 0.05:
                extra += 4
        shares[edge] = Share(u, fluctuation, extra)
    return gap, shares
