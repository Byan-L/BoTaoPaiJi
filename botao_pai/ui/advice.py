"""面向玩家的只读显示。决策证明与每一项胜平负分布的来源分别处理。"""

from fractions import Fraction
from time import monotonic

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from ..domain import GameState
from ..domain.rules import legal_actions, legal_preview
from ..solver import AnalysisResult, Candidate
from ..solver.cache import local_key
from ..solver.samples import MIN_SAMPLES
from .moves import action_text, consequence, delta
from .theme import ICE, INK, PAPER, SUBTLE
from .widgets import ScoreLine, SidebarList, button, label, panel, set_role

STATUS = {
    "exact": "精确",
    "proven": "已证最优",
    "estimated": "预计",
    "tactical": "临时",
    "unavailable": "请核对",
    "terminal": "已结算",
}


def percent(value: Fraction) -> str:
    return f"{float(value) * 100:.1f}".removesuffix(".0") + "%"


def distribution(c: Candidate, status: str) -> tuple[str, str]:
    win, draw, loss = c.win_probability, c.draw_probability, c.loss_probability
    source = c.distribution_source
    if (
        status == "tactical"
        or source not in ("exact", "sampled")
        or win is None
        or draw is None
        or loss is None
        or min(win, draw, loss) < 0
        or win + draw + loss != 1
        or c.utility != win + draw / 2
        or not c.utility_lower <= c.utility <= c.utility_upper
        or source != c.value_source
        or (source == "sampled" and (c.sample_count < MIN_SAMPLES or c.unresolved_count))
    ):
        return "胜 —    平 —    负 —", ""
    return (
        f"胜 {percent(win)}    平 {percent(draw)}    负 {percent(loss)}",
        "精确" if source == "exact" else "预计",
    )


def qualified(c: Candidate, result: AnalysisResult) -> bool:
    """仅接受有动作证明或通过样本覆盖与区间校验的可用估计。"""
    if result.decision_status in ("proven", "exact"):
        return c.is_proven_best
    return bool(
        result.decision_status == "estimated"
        and not c.rejected
        and (
            distribution(c, "estimated")[1]
            or (
                c.sample_count >= MIN_SAMPLES
                and c.unresolved_count
                and c.sample_lower is not None
                and c.sample_upper is not None
                and 0 <= c.sample_lower < c.sample_upper <= 1
            )
        )
    )


def only_choice(state: GameState, result: AnalysisResult) -> bool:
    if result.decision_status not in ("proven", "exact") or not result.best_set_complete:
        return False
    actions = legal_actions(state)
    return {c.action for c in result.candidates if c.is_proven_best} == set(actions) and len(
        {local_key(state, a, True) for a in actions}
    ) == 1


class Odds(QLabel):
    """读屏使用完整的同一行文本，视觉上把来源和三项数值分层。"""

    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "odds")
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setMinimumSize(290, 44)
        self.setToolTip("我方整局胜、平、负概率")

    def paintEvent(self, event: QPaintEvent) -> None:
        tokens = self.text().split()
        if len(tokens) not in (6, 7):
            super().paintEvent(event)
            return
        source = tokens.pop(0) if len(tokens) == 7 else ""
        with QPainter(self) as p:
            small = QFont(self.font())
            small.setFamily("Microsoft YaHei UI")
            small.setPixelSize(12)
            small.setWeight(QFont.Weight.Normal)
            p.setFont(small)
            p.setPen(QColor(SUBTLE))
            p.drawText(0, 13, "我方胜平负" + (f" · {source}" if source else ""))
            number = QFont(self.font())
            number.setPixelSize(18)
            number.setWeight(QFont.Weight.Bold)
            y = self.height() - 6
            for index, (name, value) in enumerate(zip(tokens[::2], tokens[1::2], strict=True)):
                x = index * self.width() // 3
                p.setFont(small)
                p.setPen(QColor(SUBTLE))
                p.drawText(x, y - 1, name)
                p.setPen(QColor(PAPER))
                p.setFont(number)
                p.drawText(x + 20, y, value)


class DepthSwitch(QPushButton):
    """常驻双色开关，保留按钮的键盘、焦点与读屏操作。"""

    def __init__(self) -> None:
        super().__init__("深度")
        self.setCheckable(True)
        self.setFixedSize(90, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName("深度计算")
        self.setToolTip("开启深度计算，最多 10 秒。关闭后快速计算，最多 2 秒")
        self.setChecked(True)

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        p.setPen(QColor(PAPER if on else SUBTLE))
        p.drawText(QRect(2, 0, 45, 26), Qt.AlignmentFlag.AlignCenter, "深度" if on else "快速")
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(ICE if on else "#526B82"))
        p.drawRoundedRect(49, 3, 37, 20, 10, 10)
        p.setBrush(QColor(INK if on else PAPER))
        p.drawEllipse(69 if on else 51, 5, 16, 16)
        if self.hasFocus():
            p.setPen(QColor(SUBTLE))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(0, 0, 89, 25, 6, 6)
        p.end()


class Advice(QFrame):
    def __init__(self) -> None:
        super().__init__()
        self.setProperty("role", "footer")
        self.setFixedHeight(86)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 4, 13, 7)
        layout.setSpacing(1)
        line = QHBoxLayout()
        line.setSpacing(9)
        line.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addLayout(line)
        self.title = label("", "muted")
        self.stale = label("建议已更新，请重选", "warning")
        self.stale.hide()
        self.status = label("", "accent")
        self.note = label("", "muted")
        line.addWidget(self.title)
        line.addWidget(self.stale)
        line.addWidget(self.status)
        line.addWidget(self.note)
        line.addStretch()
        self.retry = button("重算", "flat")
        self.deep = DepthSwitch()
        self.stop = button("停止", "flat")
        size_policy = self.stop.sizePolicy()
        size_policy.setRetainSizeWhenHidden(True)
        self.stop.setSizePolicy(size_policy)
        # 计时、初步和最终结果共用下排，上排操作区的高度不跟随文字变化。
        for item in (
            self.title,
            self.stale,
            self.status,
            self.note,
            self.stop,
            self.retry,
            self.deep,
        ):
            item.setFixedHeight(27)
        for item in (self.stop, self.retry, self.deep):
            line.addWidget(item)
        self.body = QGridLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setHorizontalSpacing(12)
        self.body.setRowMinimumHeight(0, 46)
        self.body.setColumnStretch(0, 9)
        self.body.setColumnStretch(1, 11)
        layout.addLayout(self.body, 1)
        self.best = ScoreLine("headline")
        self.effect = label("", "muted")
        self.clock = label("", "time")
        self.clock.setTextFormat(Qt.TextFormat.PlainText)
        self.clock.setAccessibleName("本次计算的剩余时间")
        # 计时独立于求解进度。按单调时钟取值，初步和已证结果都不重置起点。
        self.clock_timer = QTimer(self)
        self.clock_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.clock_timer.setInterval(20)
        self.clock_timer.timeout.connect(self.tick)
        self.preview_text = ScoreLine("title")
        self.preview_effect = label("", "muted")
        self.preview_adopt = button("采用初步", "secondary")
        self.preview_adopt.setToolTip("采用当前初步动作，取消本次后续计算。补牌请按实抽录入")
        self.odds = Odds()
        self.adopt = button("自动最优", "primary")
        self.adopt.setToolTip("只在助手中记录当前这一步，补牌请按实抽录入")
        self.adopt.setFixedSize(98, 36)
        self.preview_adopt.setFixedSize(90, 32)
        for index, (action, effect, adopt) in enumerate(
            (
                (self.best, self.effect, self.adopt),
                (self.preview_text, self.preview_effect, self.preview_adopt),
            )
        ):
            lane = QHBoxLayout()
            lane.setSpacing(12)
            text = QVBoxLayout()
            text.setSpacing(0)
            text.addWidget(action)
            text.addWidget(effect)
            lane.addLayout(text)
            lane.addWidget(adopt)
            lane.addStretch()
            self.body.addLayout(lane, 0, index)
        self.body.addWidget(self.clock, 0, 0)
        self.body.addWidget(self.odds, 0, 1)
        self.prompt = label("点手牌或落点，按实际出牌录入", "title")
        self.body.addWidget(self.prompt, 0, 0, 1, 2)
        self.side = panel()
        side = QVBoxLayout(self.side)
        side.setContentsMargins(9, 6, 9, 5)
        row = QHBoxLayout()
        row.addWidget(label("候选走法", "title"))
        row.addWidget(label("我方胜平负", "muted"))
        row.addStretch()
        self.more = button("全部", "small")
        self.more.clicked.connect(self._toggle)
        row.addWidget(self.more)
        side.addLayout(row)
        self.rows = SidebarList()
        self.rows.setAccessibleName("候选动作、即时分与我方胜平负")
        self.rows.setStyleSheet("QListWidget::item {padding: 4px 3px;}")
        self.rows.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        side.addWidget(self.rows, 1)
        self.result: AnalysisResult | None = None
        self.preview: AnalysisResult | None = None
        self.started_at: float | None = None
        self.state: GameState
        self.expanded = False
        self.budget_ms = 10000
        self.version = 0
        self.phase = ""

    @property
    def current(self) -> AnalysisResult | None:
        return self.preview or self.result

    def reject_changed(self) -> None:
        """在标题原位提醒，换招时不挤动牌桌与仍能点击的按钮。"""
        self.title.hide()
        self.stale.show()

    def _reset_output(self) -> None:
        self.stale.hide()
        self.title.show()
        self.result = self.preview = None
        self.more.hide()
        self.rows.clear()
        self.status.clear()
        self.prompt.hide()
        self.odds.setAccessibleName("")
        for item in (
            self.best,
            self.effect,
            self.preview_text,
            self.preview_effect,
            self.odds,
            self.note,
        ):
            item.clear()
            item.hide()
        for control in (self.adopt, self.preview_adopt):
            control.hide()
            control.setEnabled(False)
        self.side.hide()
        self.version += 1

    def _end_clock(self) -> None:
        self.clock_timer.stop()
        self.started_at = None
        self.clock.clear()
        self.clock.hide()
        self.stop.hide()
        self.phase = ""

    def clear(self) -> None:
        self._reset_output()
        self._end_clock()
        self.expanded = False
        self.hide()

    def start(self, state: GameState, budget_ms: int = 10000, *, manual: bool = False) -> None:
        self.clear()
        self.state = state
        set_role(self.note, "muted")
        set_role(self.status, "accent")
        self.budget_ms = budget_ms
        self.title.setText("我方建议" if state.active_player == "me" else "对手参考")
        self.retry.setText("查看参考" if manual else "重算")
        if manual:
            self.prompt.setText("点手牌或落点，按实际出牌录入")
            self.prompt.show()
            self.title.setText("手动实录")
        else:
            self._clock_side(False)
            self.phase = "正在分析"
            # 预留收尾文案需要的空间，避免每个十分位的变化使整棵窗口布局失效。
            self.clock.ensurePolished()
            metrics = self.clock.fontMetrics()
            width = max(
                metrics.horizontalAdvance(self._clock_text(s)) for s in (budget_ms / 1000, 0.0)
            )
            self.clock.setFixedSize(width + 4, self.body.rowMinimumHeight(0))
            self.started_at = monotonic()
            self.tick()
            self.clock.show()
            self.clock_timer.start()
            self.stop.show()
        self.show()

    def _clock_side(self, right: bool) -> None:
        self.body.removeWidget(self.clock)
        self.body.addWidget(self.clock, 0, int(right))

    def _clock_text(self, remaining: float) -> str:
        mode = "深度" if self.budget_ms > 2000 else "快速"
        value = f"{remaining:.1f}"
        suffix = " · 收尾中" if value == "0.0" else ""
        return f"{mode}计算中 · 剩余 {value} 秒{suffix}"

    def tick(self) -> None:
        if self.started_at is None:
            return
        remaining = max(0.0, self.budget_ms / 1000 - (monotonic() - self.started_at))
        text = self._clock_text(remaining)
        if self.clock.text() != text:
            self.clock.setText(text)
        if not remaining:
            self.clock_timer.stop()

    def stopped(self) -> None:
        retained = self.current
        if retained and retained.decision_status in ("proven", "exact"):
            self.display(retained)
            self._note("已停止补算，保留已证走法")
        else:
            self._reset_output()
            self._end_clock()
            self.status.setText("已停止分析")
            self.prompt.setText("可以继续录入或重算")
            self.prompt.show()

    def _note(self, text: str, style: str = "muted") -> None:
        self.note.setText(text)
        set_role(self.note, style)
        self.note.show()

    def display(self, result: AnalysisResult, finished: bool = True) -> None:
        self._reset_output()
        if self.state.active_player == "opponent":
            self.title.setText("对手参考")
        finished = (
            finished or bool(result.proven_outcome) or result.stop_reason in ("failed", "cancelled")
        )
        if finished:
            self._end_clock()
        else:
            self.phase = "正在补算"
            self.tick()
        single = only_choice(self.state, result)
        if not finished:
            self._clock_side(single)
        c = next(
            (item for item in result.candidates if item.action == result.suggested_action), None
        )
        if not finished and not single:
            # 初步结果留在同一请求的独立区域。不能触发牌桌高亮或展开候选。
            if self.budget_ms <= 2000 or not c or not qualified(c, result):
                return
            move = legal_preview(self.state, c.action)
            if move.issues:
                return
            self.preview = result
            proven = c.is_proven_best
            name = action_text(self.state, c.action, short=True)
            self.preview_text.setText(
                f"{'已证' if proven else '初步'}  {name}  {delta(move.score_delta)}"
            )
            self.preview_text.show()
            self.preview_effect.setText(consequence(move, c.action))
            self.preview_effect.show()
            self.preview_adopt.setText("采用已证" if proven else "采用初步")
            if self.state.active_player == "me":
                self.preview_adopt.setEnabled(True)
                self.preview_adopt.show()
            return
        self.result = result
        if result.stop_reason == "failed":
            self.status.setText("分析进程异常")
            self._note("记录已保留，点击重算可重试")
            return
        if not c:
            self.status.setText(STATUS[result.decision_status])
            if result.warnings:
                text = "，".join(
                    t.partition(" · ")[2] if "." in t.partition(" · ")[0] else t
                    for t in result.warnings
                )
                self._note("余牌不足，请核对记录" if "重洗" in text or "最多剩" in text else text)
            return
        me = self.state.active_player == "me"
        if me and finished:
            self.title.setText("深度建议" if self.budget_ms > 2000 else "快速建议")
        name = action_text(self.state, c.action, short=True)
        move = legal_preview(self.state, c.action)
        proven = result.decision_status in ("proven", "exact") and c.is_proven_best
        temporary = result.decision_status == "tactical"
        if single:
            self.status.setText("唯一合法动作" if len(result.candidates) == 1 else "仅此走法")
        elif proven:
            self.status.setText("已证最优")
        elif temporary:
            self.status.setText("临时")
        elif not me:
            self.status.setText("参考走法")
        set_role(self.status, "muted" if temporary else "accent")
        if me and qualified(c, result) and not move.issues:
            self.adopt.setText("自动最优" if proven else "采用建议")
            self.adopt.setEnabled(True)
            self.adopt.show()
        self.best.setText(f"{name}   {delta(move.score_delta)}")
        if not temporary and not move.issues:
            self.effect.setText(consequence(move, c.action))
            self.effect.show()
        odds, source = distribution(c, result.decision_status)
        if result.proven_outcome:
            message = {
                "win": "胜局已定，按推荐走就好" if me else "我方可确保取胜",
                "loss": "已无胜平机会。牌运差了点，下局再来！",
                "draw": "可以保平",
            }[result.proven_outcome]
            self._note(message, "muted" if result.proven_outcome == "loss" else "accent")
        elif "暂未找到胜平走法" in result.warnings:
            self.best.setText("暂未找到胜平走法")
        elif temporary:
            self._note("暂时无法比较")
        elif not source and finished:
            self._note("概率暂不可用")
        self.odds.setText(f"{source}  {odds}" if source else odds if finished else "—")
        self.best.show()
        self.odds.setVisible(finished)
        self.odds.setAccessibleName("我方胜平负 " + self.odds.text())
        if finished:
            self._populate()

    def _toggle(self) -> None:
        self.expanded = not self.expanded
        self._populate()

    def _populate(self) -> None:
        result = self.result
        if not result:
            return
        self.rows.clear()
        shown = [
            c for i, c in enumerate(result.candidates) if self.expanded or i < 3 or c.is_proven_best
        ]
        self.more.setText("收起" if self.expanded else f"全部 {len(result.candidates)}")
        self.more.setVisible(self.expanded or len(shown) < len(result.candidates))
        for c in shown:
            name = action_text(self.state, c.action, short=True)
            odds, source = distribution(c, result.decision_status)
            mark = source or ("临时" if result.decision_status == "tactical" else "概率未知")
            if c.is_proven_best:
                if not result.best_set_complete:
                    mark += " · 可能并列"
                else:
                    mark += " · 并列" if sum(x.is_proven_best for x in shown) > 1 else " · 唯一最优"
            elif c.action == result.suggested_action:
                mark += " · 接近" if any("接近" in w for w in result.warnings) else " · 首选"
            row = QListWidgetItem(f"{name}  {delta(c.score_delta)}    {mark}\n{odds}")
            row.setToolTip(f"{name}　{mark}\n{odds}")
            self.rows.addItem(row)
        self.rows.setCurrentRow(0)
        self.side.show()
