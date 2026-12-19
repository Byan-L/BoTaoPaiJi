"""独立进程与应用服务共用的不可变消息。"""

from dataclasses import dataclass
from fractions import Fraction
from math import sqrt
from typing import Literal

from ..domain import Action, MatchSnapshot

type Variant = Literal["C0", "C1", "C2"]
DEFAULT_VARIANT: Variant = "C0"


@dataclass(frozen=True, slots=True)
class SearchOptions:
    budget_mode: Literal["timed", "fixed_work"] = "timed"
    time_budget_ms: int = 2000
    node_limit: int | None = None
    simulation_limit: int | None = None
    seed: int = 0
    variant: Variant = DEFAULT_VARIANT
    use_cache: bool = True
    # 离线对照可在得到第一份动作证明时停止。
    proof_only: bool = False

    def __post_init__(self) -> None:
        if self.budget_mode not in ("fixed_work", "timed") or self.variant not in (
            "C0",
            "C1",
            "C2",
        ):
            raise ValueError("未知预算或精确配置")
        if self.budget_mode == "timed" and (
            type(self.time_budget_ms) is not int or self.time_budget_ms <= 0
        ):
            raise ValueError("交互时限应为正整数毫秒")
        for limit in (self.node_limit, self.simulation_limit):
            if limit is not None and (type(limit) is not int or limit < 0):
                raise ValueError("工作量上限应为非负整数")


type Method = Literal["D", "E", "F1", "F2"]
DELIVERY: Method = "E"


@dataclass(frozen=True, slots=True)
class HybridOptions(SearchOptions):
    """I4 历史实验组。正式交互使用 DecisionOptions。"""

    method: Method = DELIVERY
    sampling_only: bool = False
    exploration: float = sqrt(2)
    root_width: int = 1500
    root_exact_share: float = 0.52
    leaf_width: int = 36
    leaf_nodes: int = 48
    action_k: float = 1.5
    action_alpha: float = 0.5
    chance_k: float = 2.0
    chance_alpha: float = 0.5

    def __post_init__(self) -> None:
        SearchOptions.__post_init__(self)
        if self.variant != "C0" or self.method not in ("D", "E", "F1", "F2"):
            raise ValueError("限时分析只使用已验收的 C0 子搜索")
        if self.budget_mode == "fixed_work" and self.simulation_limit is None:
            raise ValueError("固定工作量的抽样需要模拟上限")
        if (
            min(self.exploration, self.action_k, self.chance_k) <= 0
            or min(self.leaf_nodes, self.root_width, self.leaf_width) < 0
            or not 0 < self.root_exact_share < 1
            or not 0 < self.action_alpha < 1
            or not 0 < self.chance_alpha < 1
        ):
            raise ValueError("探索、扩展或调度参数越界")


def i4_options(deep: bool = False) -> HybridOptions:
    return HybridOptions(time_budget_ms=10000 if deep else 2000)


@dataclass(frozen=True, slots=True)
class DecisionOptions(SearchOptions):
    """I7 交互的唯一入口。抽样单测、消融开关只在离线构造。"""

    time_budget_ms: int = 10000
    method: Literal["I7"] = "I7"
    responses: bool = True
    merge_inert: bool = True
    closing: bool = True
    adaptive: bool = True
    sampling_only: bool = False
    endgame: bool = True
    exploration: float = 1.2
    explore_share: float = 0.24
    policy_shrink: int = 192
    root_exact_share: float = 0.25
    first_stage_ms: int = 1800
    leaf_nodes: int = 48
    root_width: int = 1500

    def __post_init__(self) -> None:
        SearchOptions.__post_init__(self)
        if self.variant != "C0" or self.method != "I7" or self.proof_only:
            raise ValueError("I7 只使用 C0 子搜索及严格胜负停算")
        if self.budget_mode == "fixed_work" and self.simulation_limit is None:
            raise ValueError("固定工作量需要模拟上限")
        if (
            self.exploration <= 0
            or self.policy_shrink < 0
            or not 0 < self.explore_share < 1
            or not 0 <= self.root_exact_share < 1
            or self.first_stage_ms <= 0
            or min(self.leaf_nodes, self.root_width) < 0
        ):
            raise ValueError("探索或调度参数越界")


def delivery_options(deep: bool = True) -> DecisionOptions:
    return DecisionOptions(time_budget_ms=10000 if deep else 2000)


@dataclass(frozen=True, slots=True)
class AnalysisRequest:
    request_id: str
    snapshot: MatchSnapshot
    options: SearchOptions


@dataclass(frozen=True, slots=True)
class Candidate:
    action: Action
    score_delta: int
    is_proven_best: bool
    reasons: tuple[str, ...]
    utility_lower: Fraction
    utility_upper: Fraction
    utility: Fraction | None
    value_source: str
    win_probability: Fraction | None
    draw_probability: Fraction | None
    loss_probability: Fraction | None
    distribution_source: str
    sample_count: int = 0
    unresolved_count: int = 0
    sample_lower: Fraction | None = None
    sample_upper: Fraction | None = None
    raw_distribution: tuple[Fraction, Fraction, Fraction] | None = None
    raw_utility: Fraction | None = None
    rejected: str = ""
    exploration_count: int = 0


@dataclass(frozen=True, slots=True)
class ReplyCheck:
    action: Action
    first: str
    copies: int
    actor: str | None
    reply: Action | None
    evidence: str
    completed: int = 0
    unknown: int = 0
    reward: float = 0
    bounds: tuple[str, str] = ("0", "1")


@dataclass(frozen=True, slots=True)
class Allocation:
    """一次冻结策略的完整批次，不含可能中断的最后半批。"""

    policy: str
    seed: int
    retry: bool
    gap: float | None
    # 动作、探索均值、跨批波动、追加每轮条数、最终保留条数
    actions: tuple[tuple[Action, float, float, int, int], ...]
    cycles: int
    discarded: int
    reason: str
    # 复查只占用原阶段预算。独立重评没有新增探索。
    review_start: int | None = None
    review_paths: int = 0
    review_kind: str = ""


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    match_id: str
    revision: int
    request_id: str
    decision_status: str
    stop_reason: str
    suggested_action: Action | None = None
    candidates: tuple[Candidate, ...] = ()
    best_set_complete: bool = False
    terminal_outcome: str | None = None
    warnings: tuple[str, ...] = ()
    elapsed_ms: int = 0
    node_count: int = 0
    cache_hit_count: int = 0
    cache_lookup_count: int = 0
    cut_count: int = 0
    probe_count: int = 0
    simulation_count: int = 0
    unresolved_count: int = 0
    retained_count: int = 0
    rollout_count: int = 0
    max_depth: int = 0
    first_advice_ms: int | None = None
    first_proof_ms: int | None = None
    strata: tuple[tuple[Action, str, int, int], ...] = ()
    proven_outcome: str | None = None
    outcome_nodes: int | None = None
    outcome_simulations: int | None = None
    outcome_ms: int | None = None
    exploration_count: int = 0
    evaluation_count: int = 0
    exploration_ms: int = 0
    evaluation_ms: int = 0
    policy_id: str = ""
    evaluation_seed: int | None = None
    # 策略变更或重评后仍保留已拒绝批次的原始证据。
    rejections: tuple[tuple[str, int, Candidate], ...] = ()
    responses: tuple[ReplyCheck, ...] = ()
    allocations: tuple[Allocation, ...] = ()
    # 各阶段均以请求起点为零，依次为预查后、探索分界、探索结束、评估结束、阶段上限。
    stage_times_ms: tuple[tuple[int, int, int, int, int], ...] = ()
    # 行动方可确保的正分差，或所有走法都无法追平时给出的负分差上界。
    score_margin: int | None = None


@dataclass(frozen=True, slots=True)
class AnalysisProgress:
    match_id: str
    revision: int
    request_id: str
    sequence: int
    elapsed_ms: int
    simulation_count: int = 0
    proof: AnalysisResult | None = None
    advice: AnalysisResult | None = None
