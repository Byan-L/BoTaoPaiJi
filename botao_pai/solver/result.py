"""将严格证据转换为面向应用的候选，不根据显示精度判断胜负。"""

from collections.abc import Mapping
from fractions import Fraction

from ..domain import (
    RANKS,
    RULES,
    Action,
    GameState,
    MovePreview,
    list_legal_actions,
    preview_action,
)
from ..domain.rules import slot_points
from .bounds import ONE, UNKNOWN, ZERO, Proof, Value, verify_recommendation
from .cache import local_key
from .endgame import outcome, root_proof
from .model import AnalysisRequest, AnalysisResult, Candidate, DecisionOptions, HybridOptions
from .samples import MIN_SAMPLES, Estimate, Samples


def check_estimate(sample: Samples, estimate: Estimate, strict: Value) -> str:
    """校验原始估值。缺层或规则缺口不能用互补、舍入或边界代替。"""
    if sample.valid < MIN_SAMPLES or not all(c.valid + c.missing for c in sample.layers.values()):
        return "coverage"
    lo, hi = estimate.lower, estimate.upper
    if not ZERO <= lo <= hi <= ONE:
        return "range"
    dist = estimate.distribution
    if sample.missing:
        if dist is not None or lo == hi:
            return "unknown_mass"
        return "bounds" if hi < strict.lower or lo > strict.upper else ""
    if (
        dist is None
        or len(dist) != 3
        or any(not isinstance(p, Fraction) or p < 0 for p in dist)
        or sum(dist) != ONE
    ):
        return "distribution"
    if lo != hi or lo != dist[0] + dist[1] / 2:
        return "utility"
    return "" if strict.lower <= lo <= strict.upper else "bounds"


def competitive(bounds: Mapping[Action, Value], maximize: bool) -> set[Action]:
    if maximize:
        floor = max(v.lower for v in bounds.values())
        return {a for a, v in bounds.items() if v.upper >= floor}
    ceiling = min(v.upper for v in bounds.values())
    return {a for a, v in bounds.items() if v.lower <= ceiling}


def tactical_score(state: GameState, action: Action, move: MovePreview) -> tuple[bool, int, int]:
    """对方下一步能直接取得的分数只依赖棋盘和对方当前手牌。"""
    other = "opponent" if action.actor == "me" else "me"
    margin = state.scores[action.actor] + move.score_delta - state.scores[other]
    if move.is_terminal:
        return True, 3 if margin > 0 else 2 if margin == 0 else 0, move.score_delta
    board = list(state.board)
    if action.kind in ("play", "play_joker") and action.slot_rank:
        board[RANKS.index(action.slot_rank)] = action.slot_rank
    reply = 0
    if move.next_player == other:
        hand = state.hands[other]
        reply = max(
            (
                slot_points(board, r).score
                for i, r in enumerate(RANKS)
                if board[i] is None and (r in hand or "X" in hand)
            ),
            default=0,
        )
    danger = board.count(None) == 1 and reply > 0 and reply > margin
    return not move.issues, int(not danger), move.score_delta - reply


def _reason(state: GameState, action: Action, move: MovePreview) -> str:
    if move.issues:
        return move.issues[0].message
    if move.is_terminal:
        return "填满末格，立即结算"
    if state.board.count(None) == 1:
        index = state.board.index(None)
        rank = RANKS[index]
        points = slot_points(state.board, rank).score
        other = "opponent" if action.actor == "me" else "me"
        margin = state.scores[action.actor] - state.scores[other]
        counts = state.remaining_by_rank
        if action.kind == "trade_one" and counts and margin + move.score_delta + points > 0:
            hits = counts[index] + counts[-1]
            if hits:
                return f"单换后仍可出牌，余牌中有 {hits} 张能填 {rank} 槽获胜"
        if action.kind == "trade_all" and margin < points:
            for card in (rank, "X"):
                if card in state.hands[other]:
                    player = "对手" if other == "opponent" else "我方"
                    return f"全换后交出回合，{player}可用 {card} 立即获胜"
    if action.kind == "trade_one":
        return "补 1 张到最右并锁定，仍由本方行动"
    if action.kind == "trade_all":
        return "免费补 4 张，随后换人"
    if action.kind == "take_joker":
        return "取回 X 放到最右，不补牌并换人"
    return "补 1 张后换人"


def make_result(
    request: AnalysisRequest,
    bounds: Mapping[Action, Value],
    stop_reason: str,
    warnings: tuple[str, ...] = (),
    samples: Mapping[Action, Samples] | None = None,
) -> AnalysisResult:
    snap = request.snapshot
    state = snap.state
    identity = (snap.match_id, snap.revision, request.request_id)
    if stop_reason in ("cancelled", "failed"):
        return AnalysisResult(*identity, "unavailable", stop_reason, warnings=warnings)
    if state.is_terminal:
        return AnalysisResult(
            *identity, "terminal", stop_reason, terminal_outcome=state.terminal_outcome
        )

    sampling_only = (
        isinstance(request.options, (HybridOptions, DecisionOptions))
        and request.options.sampling_only
    )
    options = request.options
    merge = isinstance(options, DecisionOptions) and options.merge_inert
    closing = isinstance(options, DecisionOptions) and options.closing
    proof = Proof() if sampling_only else verify_recommendation(state, bounds)
    actions = list_legal_actions(state, RULES)
    bounds = {a: bounds.get(a, UNKNOWN) for a in actions}
    if closing and not sampling_only:
        proof = root_proof(state, bounds, closing, merge)
    previews = {a: preview_action(snap, a) for a in actions}
    maximize = state.active_player == "me"
    eligible = competitive(bounds, maximize)
    ranges: dict[Action, tuple[Fraction, Fraction]] = {}
    candidates = []
    for action, move in previews.items():
        v = bounds[action]
        reasons = [_reason(state, action, move)]
        if action in proof.best:
            if len(actions) == 1:
                reasons.append("唯一合法动作")
            elif proof.unique:
                reasons.append("下界高于其余上界" if action.actor == "me" else "上界低于其余下界")
            elif not proof.complete:
                reasons.append("已证明不劣，可能还有等值走法")
            else:
                reasons.append("并列最优")
        elif action not in eligible:
            reasons.append("严格界已排除该动作")
        if action.kind in ("trade_one", "trade_all"):
            cost = int(action.kind == "trade_one")
            reasons.append(
                f"本次扣 {cost} 分，本回合共扣 {state.trades_used_turn + cost} 分，"
                f"待录入 {move.draw_count} 张"
            )
        utility = v.lower if v.lower == v.upper else None
        win, draw, loss = v.distribution or (None, None, None)
        source = "exact" if utility is not None else "bounds_only"
        distribution = "exact" if v.distribution else "unknown"
        sample = samples.get(action) if samples else None
        estimate = sample.estimate() if sample else None
        low = high = None
        rejected = check_estimate(sample, estimate, v) if sample and estimate else ""
        if utility is not None:
            ranges[action] = (utility, utility)
        elif estimate is not None and not rejected and action in eligible:
            ranges[action] = (estimate.lower, estimate.upper)
            if estimate.distribution:
                win, draw, loss = estimate.distribution
                utility = estimate.lower
                source = distribution = "sampled"
            else:
                low, high = estimate.lower, estimate.upper
                reasons.append("样本范围仅反映重洗缺口，不能作为严格界或置信区间")
        candidates.append(
            Candidate(
                action,
                move.score_delta,
                action in proof.best,
                tuple(reasons),
                v.lower,
                v.upper,
                utility,
                source,
                win,
                draw,
                loss,
                distribution,
                sample.valid if sample else 0,
                sample.missing if sample else 0,
                low,
                high,
                raw_distribution=estimate.distribution if estimate else None,
                raw_utility=estimate.lower if estimate and sample and not sample.missing else None,
                rejected=rejected,
            )
        )
    if any(c.rejected for c in candidates):
        warnings += ("部分概率未通过校验，暂不显示",)
    if proof.best:
        suggested = proof.best[0]
        status = "exact" if all(v.distribution for v in bounds.values()) else "proven"
    else:
        status = "tactical"
        live = [a for a in actions if a in eligible]
        suggested = max(live, key=lambda a: tactical_score(state, a, previews[a]))
        if eligible <= ranges.keys():
            # 即使首选取最不利值、其他动作取最有利值也不能逆转。
            def gap(a: Action, b: Action) -> Fraction:
                if maximize:
                    return ranges[a][0] - ranges[b][1]
                return ranges[b][0] - ranges[a][1]

            # 同牌同锁同落点共用一份评估。把含未知量的同一区间与自己比较
            # 会凭空制造排名冲突。仍逐张检查覆盖率，保留所有可实录的来源。
            groups = {
                a: (local_key(state, a, merge), bounds[a], samples.get(a) if samples else None)
                for a in live
            }
            for a in live:
                gaps = [gap(a, b) for b in live if groups[b] != groups[a]]
                if all(g >= 0 for g in gaps):
                    status, suggested = "estimated", a
                    warnings += ("抽样反映本次模拟策略，不能保证实战胜率",)
                    if gaps and min(gaps) < Fraction(1, 50):
                        warnings += ("接近，排名可能变化",)
                    break
            if status == "tactical":
                warnings += ("未解决的重洗分支可能改变排名",)
        elif samples is not None:
            warnings += ("候选有效路径不足 16 条或单抽分层尚未覆盖",)
        if (
            closing
            and not sampling_only
            and maximize
            and samples is not None
            and any(bounds[a].upper > 0 for a in live)
            # 只剩重洗缺口提供非零上端时，也没有观察到一条胜平路径。
            # 不能凭未知量给扣分换牌开放采用入口。
            and all(a in ranges and ranges[a][0] == 0 for a in live)
        ):
            status = "tactical"
            suggested = max(
                live, key=lambda a: (previews[a].is_terminal, tactical_score(state, a, previews[a]))
            )
            warnings = tuple(w for w in warnings if not w.startswith(("接近", "抽样反映"))) + (
                "暂未找到胜平走法",
            )
        if status == "tactical":
            warnings += ("临时优先保胜保平、避免对方直接获胜，再比较即时分与对方可得分",)

    def order(c: Candidate) -> tuple[bool, bool, bool, Fraction]:
        lo, hi = ranges.get(c.action, (c.utility_lower, c.utility_upper))
        return (
            c.action != suggested,
            not c.is_proven_best,
            c.action not in eligible,
            -lo if maximize else hi,
        )

    return AnalysisResult(
        *identity,
        status,
        stop_reason,
        suggested,
        tuple(sorted(candidates, key=order)),
        proof.complete,
        warnings=warnings,
        proven_outcome=outcome(state, bounds, proof),
    )
