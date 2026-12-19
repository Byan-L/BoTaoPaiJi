"""精确期望极大极小。根部求逐项值，内部只需固定并列策略的继续分布。"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from time import perf_counter

from ..domain import (
    Action,
    GameState,
    RuleSet,
    validate_state,
)
from ..domain.rules import clear_move_templates, legal_actions, legal_preview, transition
from .bounds import (
    ONE,
    OUTCOMES,
    UNKNOWN,
    ZERO,
    Expectation,
    Value,
    compare,
    decision_value,
)
from .cache import ActionKey, BoundedCache, ExactCache, action_key, local_key, state_key
from .closing import Closing
from .draws import Draw, weighted_draws
from .endgame import LastSlot, outcome, reply_after_play, root_proof
from .exchange import full_exchange
from .model import AnalysisProgress, AnalysisRequest, AnalysisResult, DecisionOptions, HybridOptions
from .result import make_result
from .samples import Samples
from .score_guard import outcome_value, score_guard


@dataclass(frozen=True, slots=True)
class Window:
    # 界外哨兵禁用对应方向的截断。
    alpha: Fraction = Fraction(-1)
    beta: Fraction = Fraction(2)

    def narrow(self, maximize: bool, value: Value) -> "Window":
        if maximize:
            return Window(max(self.alpha, value.lower), self.beta)
        return Window(self.alpha, min(self.beta, value.upper))

    def child(self, total: Expectation, p: Fraction, old: Value) -> "Window":
        # 余项也包括未展开的概率质量和其他试搜分支的严格贡献。
        return Window(
            max(-ONE, (self.alpha - (total.upper - p * old.upper)) / p),
            min(ONE + ONE, (self.beta - (total.lower - p * old.lower)) / p),
        )

    def cut(self, v: Value) -> str:
        if v.upper <= self.alpha:
            return "upper<=alpha"
        if v.lower >= self.beta:
            return "lower>=beta"
        return ""


OPEN = Window()


@dataclass(frozen=True, slots=True)
class Trace:
    event: str
    state: GameState
    value: Value
    action: Action | None = None
    processed: Fraction = ZERO
    window: Window = OPEN
    direction: str = ""
    cards: tuple[str, ...] = ()
    margin: int | None = None


def _refine(old: Value, new: Value) -> Value:
    if old.distribution is not None or new is UNKNOWN:
        return old
    if new.distribution is not None or old is UNKNOWN:
        return new
    return Value(max(old.lower, new.lower), min(old.upper, new.upper))


class _Search:
    def __init__(
        self,
        request: AnalysisRequest,
        cancelled: Callable[[], bool],
        progress: Callable[[AnalysisProgress], None] | None,
        cache: ExactCache,
        trace: Callable[[Trace], None] | None,
    ) -> None:
        self.request = request
        self.options = request.options
        self.cancelled = cancelled
        self.progress = progress
        self.trace = trace
        self.cache = cache
        self.start = perf_counter()
        self.last_progress = self.start
        self.sequence = self.nodes = self.hits = self.lookups = self.cuts = self.probes = 0
        self.root: dict[Action, Value] = {}
        self.warnings: dict[str, None] = {}
        self.stopped = ""
        self.has_proof = False
        self.phase_nodes: int | None = None
        self.phase_ms: int | None = None
        self.paused = False
        self.samples: dict[Action, Samples] | None = None
        self.simulations = self.unresolved = 0
        self.first_proof: int | None = None
        self.first_advice: int | None = None
        self.outcome_ms: int | None = None
        self.outcome_nodes: int | None = None
        self.outcome_simulations: int | None = None
        self.product = isinstance(self.options, DecisionOptions) and not self.options.sampling_only
        self.endgame = isinstance(self.options, DecisionOptions) and self.options.endgame
        self.merge = isinstance(self.options, DecisionOptions) and self.options.merge_inert
        self.closing = isinstance(self.options, DecisionOptions) and self.options.closing
        self.guarantee = Closing() if self.closing else None
        self.score_margin: int | None = None
        self.margin_nodes = 0

    def child_margin(self, state: GameState, actions: list[Action]) -> Value | None:
        """内层只需本局面的最优分布。分差不能直接写成父动作的分差。"""
        if not (self.product and self.closing and state.board.count(None) <= 3):
            return None
        proof = score_guard(state, actions)
        if proof is None:
            return None
        margin, winning = proof
        value = outcome_value(state, margin)
        self.margin_nodes += 1
        if self.trace:
            self.trace(Trace("score_margin", state, value, winning, margin=margin))
        return value

    def elapsed(self) -> int:
        return int((perf_counter() - self.start) * 1000)

    def report(
        self, proof: AnalysisResult | None = None, *, advice: AnalysisResult | None = None
    ) -> None:
        if self.progress:
            snap = self.request.snapshot
            self.sequence += 1
            self.last_progress = perf_counter()
            self.progress(
                AnalysisProgress(
                    snap.match_id,
                    snap.revision,
                    self.request.request_id,
                    self.sequence,
                    self.elapsed(),
                    self.simulations,
                    proof=proof,
                    advice=advice,
                )
            )

    def stop(self) -> bool:
        if not self.stopped:
            if self.cancelled():
                self.stopped = "cancelled"
            elif (
                self.options.budget_mode == "timed"
                and self.elapsed() >= self.options.time_budget_ms
            ):
                self.stopped = "time_limit"
            elif self.progress and perf_counter() - self.last_progress >= 0.1:
                self.report()
            if self.phase_ms is not None and self.elapsed() >= self.phase_ms:
                self.paused = True
        return bool(self.stopped) or self.paused

    def expand(self) -> bool:
        if self.stop():
            return False
        limit = self.options.node_limit
        if limit is not None and self.nodes >= limit:
            self.stopped = "work_limit"
            return False
        if self.phase_nodes is not None and self.nodes >= self.phase_nodes:
            self.paused = True
            return False
        self.nodes += 1
        return True

    def try_exact(
        self,
        state: GameState,
        nodes: int | None,
        *,
        root: bool = False,
        until_ms: int | None = None,
        policy: list[Action] | None = None,
    ) -> Value:
        """局部限额只暂停 C0，取消信号、总时钟、展开数与缓存始终属于原请求。"""
        previous = self.phase_nodes, self.phase_ms
        if nodes is not None:
            limit = self.nodes + nodes
            self.phase_nodes = (
                min(self.phase_nodes, limit) if self.phase_nodes is not None else limit
            )
        if until_ms is not None:
            self.phase_ms = min(self.phase_ms, until_ms) if self.phase_ms is not None else until_ms
        try:
            return self.decision(state, OPEN, root=root, policy=policy)
        finally:
            self.phase_nodes, self.phase_ms = previous
            self.paused = False

    def update_root(self, action: Action, value: Value) -> None:
        state = self.request.snapshot.state
        key = local_key(state, action, self.merge)
        for a in self.root:
            if local_key(state, a, self.merge) == key:
                self.root[a] = _refine(self.root[a], value)
        self.check_root()

    def check_root(self) -> None:
        """每次严格界收紧即检查整局，已有动作证明也要检查新的胜负证据。"""
        if self.outcome_ms is not None or not self.root:
            return
        state = self.request.snapshot.state
        proof = root_proof(state, self.root, self.closing, self.merge)
        if not proof.best:
            return
        first = not self.has_proof
        if first:
            self.has_proof = True
            self.first_proof = self.elapsed()
            if self.first_advice is None:
                self.first_advice = self.first_proof
        decided = self.product and outcome(state, self.root, proof) is not None
        if decided:
            self.outcome_ms = self.elapsed()
            self.outcome_nodes = self.nodes
            self.outcome_simulations = self.simulations
        if first and self.progress and not self.stopped and not decided:
            self.report(self.result("completed"))
        if (decided or self.options.proof_only) and not self.stopped:
            self.stopped = "completed"

    def result(self, reason: str) -> AnalysisResult:
        result = make_result(self.request, self.root, reason, tuple(self.warnings), self.samples)
        if result.decision_status in ("exact", "proven") and self.first_proof is None:
            self.first_proof = self.elapsed()
        if result.suggested_action and self.first_advice is None:
            self.first_advice = self.first_proof if self.first_proof is not None else self.elapsed()
        return replace(
            result,
            elapsed_ms=self.elapsed(),
            node_count=self.nodes,
            cache_hit_count=self.hits,
            cache_lookup_count=self.lookups,
            cut_count=self.cuts,
            probe_count=self.probes,
            simulation_count=self.simulations,
            unresolved_count=self.unresolved,
            first_proof_ms=self.first_proof,
            first_advice_ms=self.first_advice,
            outcome_ms=self.outcome_ms,
            outcome_nodes=self.outcome_nodes,
            outcome_simulations=self.outcome_simulations,
            score_margin=self.score_margin,
        )

    def run(self) -> AnalysisResult:
        clear_move_templates()
        snap = self.request.snapshot
        issues = validate_state(snap.state, RuleSet(snap.ruleset_id))
        if issues:
            return AnalysisResult(
                snap.match_id,
                snap.revision,
                self.request.request_id,
                "unavailable",
                "insufficient_data",
                warnings=tuple(f"{i.field_path} · {i.message}" for i in issues),
            )
        if snap.state.history_mode == "partial":
            self.warnings["牌堆组成未知，依赖抽牌的分支保留范围"] = None
        self.report()
        if not snap.state.is_terminal:
            if isinstance(self.options, DecisionOptions):
                from .decision import analyze as decide

                return decide(self, self.options)
            if isinstance(self.options, HybridOptions):
                from .mcts import analyze

                return analyze(self, self.options)
            self.decision(snap.state, OPEN, root=True)
        if self.cancelled():
            self.stopped = "cancelled"
        if not self.stopped and any(v.distribution is None for v in self.root.values()):
            self.stopped = "insufficient_data"
        return self.result(self.stopped or "completed")

    def decision(
        self,
        state: GameState,
        window: Window,
        *,
        root: bool = False,
        probe: bool = False,
        pruning: bool = True,
        policy: list[Action] | None = None,
    ) -> Value:
        if state.terminal_outcome:
            return OUTCOMES[state.terminal_outcome]
        if self.endgame and not root and state.board.count(None) == 1:
            direct = LastSlot.inspect(state).value(state)
            if direct is not None:
                return direct
        actions = legal_actions(state)
        values = {a: UNKNOWN for a in actions}
        if root:
            values.update(self.root)
            self.root = values
        maximize = state.active_player == "me"
        groups: dict[ActionKey, list[Action]] = {}
        for a in actions:
            groups.setdefault(local_key(state, a, self.merge), []).append(a)
        key = state_key(state) if self.options.use_cache else None
        if key is not None:
            self.lookups += 1
            record = self.cache.get(key)
            if (
                record
                and record.keys() == {action_key(state, a) for a in actions}
                and all(v.distribution is not None for v in record.values())
            ):
                self.hits += 1
                for a in actions:
                    values[a] = record[action_key(state, a)]
                if root:
                    self.check_root()
                return decision_value(values, maximize)
        if root and len(actions) == 1:
            self.update_root(actions[0], UNKNOWN)
        if not self.expand():
            return UNKNOWN
        if not root and (by_score := self.child_margin(state, actions)):
            return by_score
        before = self.margin_nodes
        # 先检查落牌和免费全换的后果，再花分。并列仍按规则层的原顺序。
        order = sorted(groups.values(), key=lambda group: group[0].kind == "trade_one")
        can_cut = pruning and not probe and self.options.variant != "C0"
        for group in order:
            if self.stop():
                break
            a = group[0]
            if values[a].distribution is not None:
                continue
            v = self.action(state, a, window if can_cut else OPEN, root, pruning and not probe)
            for alias in group:
                values[alias] = _refine(values[alias], v)
            if self.trace:
                self.trace(Trace("action", state, values[a], a))
            if root:
                self.update_root(a, values[a])
            else:
                current = decision_value(values, maximize)
                if probe or current.distribution or (can_cut and window.cut(current)):
                    break
            if can_cut:
                window = window.narrow(maximize, values[a])

        # 窗口只为证明首选。根部还需逐动作真值，包括因等界而截断的动作。
        if root and can_cut and not self.stop():
            for group in order:
                if self.stop():
                    break
                a = group[0]
                if values[a].distribution is None:
                    v = self.action(state, a, OPEN, root, False)
                    self.update_root(a, v)
                    if self.trace:
                        self.trace(Trace("refill", state, values[a], a))
        # 此分支依赖正常填满后的分差时，跨请求重算证据，不混入普通决策缓存。
        if (
            key is not None
            and before == self.margin_nodes
            and all(v.distribution for v in values.values())
        ):
            self.cache[key] = {action_key(state, a): values[a] for a in actions}
        result = decision_value(values, maximize)
        if policy is not None and not result.distribution:
            policy.extend(compare(values, maximize).best)
        if self.trace:
            self.trace(
                Trace(
                    "probe" if probe else "decision",
                    state,
                    result,
                    order[0][0] if probe else None,
                    direction="max" if maximize else "min",
                )
            )
        return result

    def action(
        self, state: GameState, action: Action, window: Window, root: bool, pruning: bool
    ) -> Value:
        move = legal_preview(state, action)
        if self.endgame and not move.issues and state.board.count(None) == 1:
            direct = LastSlot.inspect(state).value(state, action)
            if direct is not None:
                return direct
        if not move.draw_count:
            return self.decision(transition(state, action, move, ()), window, pruning=pruning)
        counts = state.remaining_by_rank
        if move.issues or counts is None:
            if state.history_mode == "full":
                self.warnings["余牌不足，重洗规则未确认，相关分支保留范围"] = None
            return UNKNOWN
        if not self.expand():
            return UNKNOWN
        if self.endgame and state.board.count(None) == 2:
            if action.kind == "trade_all":
                grouped = full_exchange(state, action, move, self.expand)
                if grouped is not None:
                    return grouped
                if self.stop():
                    return UNKNOWN
            elif action.kind in ("play", "play_joker"):
                direct = reply_after_play(state, action, move)
                if direct.distribution:
                    return direct
        draws = weighted_draws(counts, move.draw_count)
        total = Expectation()
        processed = ZERO
        probed: dict[Draw, Value] = {}
        star = pruning and window != OPEN and self.options.variant != "C0"
        probe_first = star and self.options.variant == "C2"
        for trial in (True, False) if probe_first else (False,):
            if self.stop():
                break
            if not trial and probed:
                # 首轮已经收紧的分支按概率 × 剩余宽度重新排列。
                draws = tuple(
                    sorted(
                        draws,
                        key=lambda d: d.probability * (probed[d].upper - probed[d].lower),
                        reverse=True,
                    )
                )
            for draw in draws:
                if self.stop():
                    break
                old = probed.get(draw, UNKNOWN)
                if old.distribution:
                    continue
                p = draw.probability
                child = transition(state, action, move, draw.cards)
                if trial:
                    self.probes += 1
                    value = self.decision(child, OPEN, probe=True, pruning=False)
                    probed[draw] = value
                else:
                    next_window = window.child(total, p, old) if star else OPEN
                    value = _refine(old, self.decision(child, next_window, pruning=pruning))
                if trial or not probed:
                    processed += p
                total.update(p, value, old)
                current = total.result()
                if root:
                    self.update_root(action, current)
                if self.trace:
                    self.trace(
                        Trace(
                            "trial" if trial else "draw",
                            state,
                            current,
                            action,
                            processed,
                            window,
                            cards=draw.cards,
                        )
                    )
                direction = window.cut(current) if star else ""
                if direction and not current.distribution and not self.stopped:
                    self.cuts += 1
                    if self.trace:
                        self.trace(
                            Trace(
                                "cut",
                                state,
                                current,
                                action,
                                processed,
                                window,
                                direction,
                                draw.cards,
                            )
                        )
                    return current
        return total.result()


def solve(
    request: AnalysisRequest,
    cancelled: Callable[[], bool] = lambda: False,
    progress: Callable[[AnalysisProgress], None] | None = None,
    *,
    cache: ExactCache | None = None,
    trace: Callable[[Trace], None] | None = None,
) -> AnalysisResult:
    """默认空缓存。显式传入缓存可复用求全节点，审计回调只向外输出严格证据。"""
    if cache is None:
        cache = BoundedCache() if isinstance(request.options, DecisionOptions) else {}
    return _Search(request, cancelled, progress, cache, trace).run()
