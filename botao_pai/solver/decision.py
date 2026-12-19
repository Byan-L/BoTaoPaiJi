"""I7 统一调度。精确递归、找走法、独立评估和所有发布共用同一时钟。"""

from dataclasses import replace

from ..domain import Action
from ..domain.rules import legal_actions, legal_preview, transition
from .allocation import quotas, review_needed
from .bounds import OUTCOMES, UNKNOWN
from .cache import action_key, state_key
from .endgame import reply_after_play
from .exchange import can_group
from .explore import Explorer
from .fallback import _layout
from .mcts import Edge, branch_count, representatives
from .model import Allocation, AnalysisResult, Candidate, DecisionOptions
from .policy import Evaluation, evaluation_seed
from .result import check_estimate
from .samples import MIN_SAMPLES
from .score_guard import outcome_value, score_guard, turn_limits
from .search import Trace, _Search


def _prepare(s: _Search, o: DecisionOptions, actions: list[Action]) -> None:
    state = s.request.snapshot.state
    if o.sampling_only:
        return
    if o.use_cache and state_key(state) in s.cache:
        s.try_exact(state, 0, root=True)
        if s.stop() or all(v.distribution for v in s.root.values()):
            return
    if len(actions) == 1:
        s.check_root()
    # 已知的末格直接落点一次判完，保留普通牌、X 和重复来源。
    for a in s.root:
        move = legal_preview(state, a)
        if move.is_terminal:
            terminal = transition(state, a, move, ()).terminal_outcome
            assert terminal
            s.root[a] = OUTCOMES[terminal]
    s.check_root()
    if s.stop() or all(v.distribution for v in s.root.values()):
        return
    holes = state.board.count(None)
    if o.closing and (guard := score_guard(state, actions)):
        if s.stop():
            return
        s.score_margin, winning = guard
        value = outcome_value(state, s.score_margin)
        if winning is None:
            # 整个回合的上界对每一个具体来源成立。一次写齐，优先免扣分收尾。
            s.root.update(dict.fromkeys(s.root, value))
            s.check_root()
        else:
            s.update_root(winning, value)
        return
    if s.guarantee and holes <= 3:
        for a in actions:
            if s.stop():
                return
            if s.root[a].distribution:
                continue
            if exact := s.guarantee.after(state, a, legal_preview(state, a)):
                s.update_root(a, exact)
        if s.stop() or all(v.distribution for v in s.root.values()):
            return
    if o.endgame and holes == 2:
        for a in actions:
            if a.kind not in ("play", "play_joker") or s.root[a].distribution:
                continue
            move = legal_preview(state, a)
            if move.issues or not state.remaining_by_rank:
                continue
            if not s.expand():
                return
            s.update_root(a, reply_after_play(state, a, move))
            if s.stop():
                return
        if all(v.distribution for v in s.root.values()):
            return
    # 两空位全换在可证明归约时最多需要 35 个四张计数组。
    if o.endgame and any(a.kind == "trade_all" for a in actions) and can_group(state):
        branches = 35 + branch_count(state, [a for a in actions if a.kind != "trade_all"])
    else:
        branches = branch_count(state, actions)
    width = branches * (1 + state.trade_capacity)
    if holes > 3 or (holes > 1 and width > o.root_width) or not o.root_exact_share:
        return
    nodes = int(o.node_limit * o.root_exact_share) if o.node_limit is not None else None
    until = None
    if o.budget_mode == "timed":
        until = int(min(o.time_budget_ms, o.first_stage_ms) * o.root_exact_share)
    elif nodes is None:
        nodes = 6000
    s.try_exact(state, nodes, root=True, until_ms=until)


def _check_turn(s: _Search, o: DecisionOptions, actions: list[Action]) -> None:
    """优先保留小残局逐张实抽的证明。再用整个回合的上界检查未决动作。"""
    state = s.request.snapshot.state
    if not o.closing or o.sampling_only or s.stop() or all(v.distribution for v in s.root.values()):
        return
    if not (limits := turn_limits(state, actions)):
        return
    s.margin_nodes += 1
    for a, upper in limits.items():
        if s.stop():
            return
        if upper >= 0:
            continue
        loss = outcome_value(state, upper)
        if s.root[a].distribution:
            assert s.root[a] == loss
            continue
        if s.trace:
            s.trace(Trace("turn_limit", state, loss, a, margin=upper))
        s.update_root(a, loss)


def _remember(s: _Search) -> None:
    # 跨请求的精确表只保存逐动作分布，不带分差证明。此类结论按当前手牌
    # 重新验证，避免关闭该推导时从分布缓存取回缺少证明依据的结果。
    if s.score_margin is not None or s.margin_nodes:
        return
    if s.options.use_cache and s.product and all(v.distribution for v in s.root.values()):
        state = s.request.snapshot.state
        s.cache[state_key(state)] = {action_key(state, a): v for a, v in s.root.items()}


class Schedule:
    def __init__(self, s: _Search, o: DecisionOptions, actions: list[Action]) -> None:
        self.s, self.o = s, o
        self.tree = Explorer(s, o, actions)
        self.explore_ms = self.eval_ms = self.evaluated = self.batches = 0
        self.batch: Evaluation | None = None
        self.rejected: list[tuple[str, int, Candidate]] = []
        self.max_depth = 0
        self.previous: dict[Edge, float] = {}
        self.allocations: list[Allocation] = []
        self.times: list[tuple[int, int, int, int, int]] = []
        self.began = self.boundary = self.divided = s.elapsed()
        self.review_start: int | None = None
        self.review_paths = 0
        self.review_kind = ""

    def limit(self) -> bool:
        s = self.s
        if s.stop():
            return True
        if self.o.simulation_limit is not None and s.simulations >= self.o.simulation_limit:
            s.stopped = "work_limit"
        if s.phase_nodes is not None and s.nodes >= s.phase_nodes:
            s.paused = True
        return bool(s.stopped) or s.paused

    def explore(self, end: int | None) -> None:
        s, o, tree = self.s, self.o, self.tree
        s.samples = None
        self.batch = None
        self.began = started = s.elapsed()
        self.review_start = None
        self.review_paths = 0
        self.review_kind = ""
        before = s.nodes
        reserve = len(tree.live) * MIN_SAMPLES

        def tranche(share: float) -> int | None:
            runs = o.simulation_limit
            if end is not None:
                s.phase_ms = started + int((end - started) * share)
            if o.node_limit is not None:
                s.phase_nodes = before + int((o.node_limit - before) * share)
            if runs is None:
                return None
            return min(int(runs * share), max(0, runs - reserve))

        cap = tranche(o.explore_share)
        self.boundary = s.phase_ms or 0
        self._explore_until(cap)
        # 补齐关键应对和困难残局复查共用一个上限。两者同时触发时先查应对，
        # 仅有应对缺查时，队列清空立即交回剩余预算。此时尚未观察评估样本。
        if o.adaptive and not s.stopped and not s.has_proof and tree.live and not tree.settled():
            difficult = tree.root.state.board.count(None) <= 5 and review_needed(
                tree.live, tree.root.maximize
            )
            if difficult or tree.replies.peek(tree.live):
                self.review_kind = "endgame" if difficult else "replies"
                self.review_start = s.elapsed()
                completed = tree.count
                s.paused = False
                self._explore_until(
                    tranche(o.explore_share + (1 - o.explore_share) / 4),
                    replies_only=not difficult,
                )
                self.review_paths = tree.count - completed
        s.phase_nodes = s.phase_ms = None
        s.paused = False
        self.explore_ms += s.elapsed() - started
        self.divided = s.elapsed()

    def _explore_until(self, cap: int | None, *, replies_only: bool = False) -> None:
        s, tree = self.s, self.tree
        while tree.live and not self.limit():
            if cap is not None and s.simulations >= cap:
                break
            if tree.settled():
                break
            if replies_only and (s.has_proof or not tree.replies.peek(tree.live)):
                break
            tree.visit(tree.root)
            if tree.count % 128 == 0:
                for e in tree.live:
                    if e.visits:
                        u = e.reward / e.visits
                        self.previous[e] = u if tree.root.maximize else 1 - u

    def evaluate(self, end: int | None, *, retry: bool = False) -> None:
        s, tree = self.s, self.tree
        started = s.elapsed()
        s.phase_ms = end
        seed = evaluation_seed(self.o.seed, self.batches)
        self.batches += 1
        active = [edge.action for edge in tree.live]
        batch = self.batch = Evaluation(tree.root.state, active, tree.freeze(guard=retry), seed)
        s.samples = {
            a: batch.samples[e.action] for a, e in tree.aliases.items() if e.action in batch.samples
        }
        gap, shares = quotas(tree.live, tree.root.maximize, self.previous, self.o.adaptive)
        batch.plan(self.o.adaptive)
        extra = {e.action: info.extra for e, info in shares.items()}
        check_at = started + (end - started) * 3 // 4 if end is not None else None
        limit = self.o.simulation_limit
        reserve = len(active) * MIN_SAMPLES
        check_work = (
            min(limit - reserve, s.simulations + (limit - s.simulations) * 3 // 4)
            if limit
            else None
        )
        checked = retry
        cycles = 0
        reason = "complete"
        while active and not self.limit():
            schedule = extra if cycles else dict.fromkeys(active, MIN_SAMPLES)
            if (
                not checked
                and limit
                and cycles
                and s.simulations + sum(schedule[a] for a in active) > limit - reserve
            ):
                checked = True
                if any(
                    (estimate := sample.estimate()) and check_estimate(sample, estimate, s.root[a])
                    for a, sample in batch.samples.items()
                ):
                    reason = "rejected"
                    break
            # 每批先轮流满足所有竞争者的保底份额，再兑现预先冻结的追加份额。
            full = True
            for i in range(max(schedule.values())):
                for action in active:
                    if i >= schedule[action]:
                        continue
                    if self.limit() or not batch.step(s, action):
                        full = False
                        break
                    s.simulations += 1
                    self.evaluated += 1
                if not full:
                    break
            if not full:
                break
            cycles += 1
            batch.commit()
            # 已取得完整子分布的层不依赖随机结果，覆盖后继续抽不会带来信息。
            active = [a for a in active if not batch.covered(a)]
            if not checked and (
                (check_at is not None and s.elapsed() >= check_at)
                or (check_work is not None and s.simulations >= check_work)
            ):
                checked = True
                if any(
                    (estimate := sample.estimate()) and check_estimate(sample, estimate, s.root[a])
                    for a, sample in batch.samples.items()
                ):
                    reason = "rejected"
                    break
        s.unresolved += sum(sample.missing for sample in batch.samples.values())
        discarded = batch.rollback()
        if active and reason == "complete":
            reason = s.stopped or "stage_limit"
        self.allocations.append(
            Allocation(
                batch.policy.identity,
                seed,
                retry,
                gap,
                tuple(
                    (
                        e.action,
                        share.mean,
                        share.change,
                        share.extra,
                        batch.samples[e.action].valid + batch.samples[e.action].missing,
                    )
                    for e, share in shares.items()
                ),
                cycles,
                discarded,
                reason,
                None if retry else self.review_start,
                0 if retry else self.review_paths,
                "" if retry else self.review_kind,
            )
        )
        self.times.append((self.began, self.boundary, self.divided, s.elapsed(), end or 0))
        self.began = self.boundary = self.divided = s.elapsed()
        self.max_depth = max(self.max_depth, batch.depth)
        s.phase_ms = None
        s.paused = False
        self.eval_ms += s.elapsed() - started

    def result(self, reason: str) -> AnalysisResult:
        s, tree, batch = self.s, self.tree, self.batch
        raw = s.result(reason)
        responses = tree.replies.describe(tree.live)
        if raw.decision_status == "estimated" and any(r.evidence == "missing" for r in responses):
            raw = replace(
                raw, decision_status="tactical", warnings=raw.warnings + ("关键应对尚未查完",)
            )
        candidates = tuple(
            replace(c, exploration_count=tree.aliases[c.action].visits) for c in raw.candidates
        )
        policy_id = batch.policy.identity if batch else ""
        if batch:
            for c in candidates:
                if c.rejected:
                    record = (policy_id, batch.seed, c)
                    if record not in self.rejected:
                        self.rejected.append(record)
        return replace(
            raw,
            candidates=candidates,
            responses=responses,
            allocations=tuple(self.allocations),
            stage_times_ms=tuple(self.times),
            elapsed_ms=s.elapsed(),
            retained_count=len(tree.seen),
            rollout_count=tree.off_tree,
            max_depth=max(tree.depth, self.max_depth),
            exploration_count=tree.count,
            exploration_ms=self.explore_ms,
            evaluation_count=self.evaluated,
            evaluation_ms=self.eval_ms,
            policy_id=policy_id,
            evaluation_seed=batch.seed if batch else None,
            rejections=tuple(self.rejected),
            strata=tuple(
                (a, rank, layer.valid, layer.missing)
                for a, sample in (s.samples or {}).items()
                for rank, layer in sample.layers.items()
            ),
        )

    def run(self) -> AnalysisResult:
        s, o = self.s, self.o
        stages: list[int | None] = [None]
        if o.budget_mode == "timed":
            # 最后一批结束后仍要校验所有来源、整理首抽证据和判定能否发布。
            # 这些工作也算在请求时钟内。短时测试按比例留出收尾时间。
            reserve = min(48, max(1, o.time_budget_ms // 40))
            stages = [max(1, o.time_budget_ms - reserve)]
            if o.time_budget_ms >= 2 * o.first_stage_ms:
                stages.insert(0, o.first_stage_ms)
        for i, end in enumerate(stages):
            if s.stop():
                break
            self.explore(end)
            if s.stop() or not self.tree.live:
                break
            self.evaluate(end)
            if s.stop():
                break
            result = self.result("completed")
            if any(c.rejected for c in result.candidates) and not self.limit():
                # 仍有预算时重开独立流，不复用冲突估值。
                if end is None or s.elapsed() + 5 < end:
                    self.evaluate(end, retry=True)
                    result = self.result(s.stopped or "completed")
            if self.tree.settled() or s.stop():
                break
            if i + 1 < len(stages):
                if result.decision_status in ("exact", "proven"):
                    s.report(result)
                else:
                    s.report(advice=result)
            elif end and s.elapsed() >= end:
                s.stopped = "time_limit"
        if s.cancelled():
            s.stopped = "cancelled"
        _remember(s)
        return self.result(s.stopped or "completed")


def analyze(s: _Search, o: DecisionOptions) -> AnalysisResult:
    _layout.cache_clear()
    snap = s.request.snapshot
    state = snap.state
    all_actions = legal_actions(state)
    s.root = dict.fromkeys(all_actions, UNKNOWN)
    actions = representatives(state, all_actions, o.merge_inert)
    if s.stop():
        return s.result(s.stopped)
    if state.history_mode == "partial":
        s.warnings["按未见牌近似估算，漏记弃牌可能使结果偏差"] = None
    moves = [legal_preview(state, a) for a in actions]
    if all(move.issues for move in moves):
        return AnalysisResult(
            snap.match_id,
            snap.revision,
            s.request.request_id,
            "unavailable",
            "insufficient_data",
            warnings=tuple(dict.fromkeys(i.message for p in moves for i in p.issues)),
            elapsed_ms=s.elapsed(),
        )
    _prepare(s, o, actions)
    _check_turn(s, o, actions)
    if s.stop() or all(v.distribution for v in s.root.values()) or not s.expand():
        _remember(s)
        return s.result(s.stopped or "completed")
    return Schedule(s, o, actions).run()
