"""窗口协调牌桌、草稿、对局与异步请求。布局和偏好变化只影响显示。"""

from collections.abc import Callable
from functools import partial
from pathlib import Path
from time import monotonic

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSettings, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QResizeEvent,
    QShortcut,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .. import DISPLAY_NAME
from ..application import AnalysisService, MatchSession, inspect_position
from ..domain import RuleViolationError, preview_action
from ..solver import AnalysisProgress, AnalysisResult, delivery_options
from .advice import Advice
from .entry import EntryPage
from .journal import Journal
from .moves import MoveEditor, action_text, delta
from .notation import PLAYER, describe
from .picker import CardPicker
from .table import Highlight, Table
from .theme import STYLE, SUBTLE, emblem
from .widgets import Pages, ScoreLine, button, label, panel


def pin_icon() -> QIcon:
    pixmap = QPixmap(32, 32)
    pixmap.fill(Qt.GlobalColor.transparent)
    with QPainter(pixmap) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(SUBTLE), 3))
        painter.translate(16, 16)
        painter.rotate(32)
        for a, b, c, d in (
            (-8, -11, 8, -11),
            (-5, -11, -5, 1),
            (5, -11, 5, 1),
            (-10, 2, 10, 2),
            (0, 2, 0, 14),
        ):
            painter.drawLine(a, b, c, d)
    return QIcon(pixmap)


class MainWindow(QMainWindow):
    def __init__(self, autosave_dir: Path) -> None:
        super().__init__()
        self.setWindowTitle(DISPLAY_NAME)
        self.setWindowIcon(emblem())
        self.setStyleSheet(STYLE)
        self.settings = QSettings(str(autosave_dir.with_suffix(".ini")), QSettings.Format.IniFormat)
        self.session = MatchSession(autosave_dir, autosave=self._flag("autosave"))
        self.analysis = AnalysisService()
        self.poll_timer = QTimer(self)
        self.poll_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.poll_timer.timeout.connect(self._poll)
        self._committed = 0.0
        self._pressed: tuple[AnalysisResult | None, int, bool] | None = None
        self._last_press: QPoint | None = None
        self._guard: tuple[float, QPoint] | None = None
        self._recent: Highlight | None = None
        self._flash = QTimer(self)
        self._flash.setSingleShot(True)
        self._flash.timeout.connect(self._fade)
        self._watch_screen = False
        self._preferred = QSize()
        self._fitting = False
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        bar = panel("bar")
        bar.setFixedHeight(42)
        top = QHBoxLayout(bar)
        top.setContentsMargins(15, 5, 9, 5)
        top.setSpacing(4)
        logo = label()
        logo.setPixmap(self.windowIcon().pixmap(QSize(24, 24), self.devicePixelRatioF()))
        top.addWidget(logo)
        top.addSpacing(3)
        top.addWidget(label(DISPLAY_NAME, "brand"))
        top.addSpacing(8)

        def divider() -> None:
            rail = panel("rail")
            rail.setFixedSize(1, 18)
            top.addWidget(rail)
            top.addSpacing(3)

        divider()

        def nav(title: str, key: str, callback: Callable[[], None]) -> QPushButton:
            control = button(title, "nav")
            if key:
                control.setToolTip(f"{title}　{key}")
                shortcut = QShortcut(QKeySequence(key), self)
                shortcut.setAutoRepeat(False)
                shortcut.activated.connect(control.click)
            control.clicked.connect(callback)
            top.addWidget(control)
            return control

        self.new = nav("新局", "Ctrl+N", partial(self.show_entry, False))
        self.undo = nav("撤销", "Ctrl+Z", partial(self._step, False))
        self.redo = nav("重做", "Ctrl+Y", partial(self._step, True))
        top.addStretch()
        self.saved = button("临时对局", "save")
        top.addWidget(self.saved)
        top.addSpacing(5)
        divider()
        self.pin = nav("置顶", "", self._pin)
        self.pin.setCheckable(True)
        self.pin.setIcon(pin_icon())
        self.pin.setChecked(self._flag("pinned"))
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.pin.isChecked())
        self.expand = nav("展开", "", self._toggle_mode)
        self.expand.setCheckable(True)
        self.expand.setChecked(self._flag("expanded"))
        self.more = button("更多", "nav")
        top.addWidget(self.more)
        self._menu()
        self.saved.clicked.connect(self.save_as.trigger)
        layout.addWidget(bar)
        self.save_notice = label("", "error")
        self.message = label("", "error")
        for warning in (self.save_notice, self.message):
            warning.setMargin(4)
            warning.setWordWrap(True)
            warning.hide()
            layout.addWidget(warning)
        self.pages = Pages()
        layout.addWidget(self.pages, 1)
        self.opening = EntryPage(midgame=False)
        self.midgame = EntryPage(midgame=True)
        self.opening.join.clicked.connect(self.join.trigger)
        self.opening.open_file.clicked.connect(self.open_file.trigger)
        for form in (self.opening, self.midgame):
            form.submitted.connect(partial(self._start, form))
            form.cancelled.connect(self._cancel_entry)
            form.changed.connect(self._navigation)
            form.resized.connect(self._fit)
            self.pages.addWidget(form)

        self.game = QWidget()
        self.pages.addWidget(self.game)
        game_layout = QHBoxLayout(self.game)
        game_layout.setContentsMargins(0, 0, 0, 0)
        game_layout.setSpacing(0)
        main = QVBoxLayout()
        main.setSpacing(0)
        game_layout.addLayout(main, 1)
        self.table = Table()
        main.addWidget(self.table, 1)
        self.actor = self.table.actors["me"]
        self.turn = label("", "context")
        self.last = ScoreLine("muted")
        self.redraw = button("", "marker")
        self.redraw.setToolTip("更正上一步实际补到的牌")
        self.trade_status = label("", "context")
        for control in (self.turn, self.last, self.redraw):
            self.table.details["opponent"].addWidget(control, 0, Qt.AlignmentFlag.AlignHCenter)
        self.note = label("", "warning")
        self.note.setWordWrap(True)
        main.addWidget(self.note)
        self.moves = MoveEditor(self.session)
        for detail in (self.trade_status, self.moves.reason, self.moves.trades):
            self.table.details["me"].addWidget(detail, 0, Qt.AlignmentFlag.AlignHCenter)
        self.redraw.clicked.connect(self.moves.correct_draw)
        main.addWidget(self.moves)
        self.moves.again.clicked.connect(self.new.click)
        self.moves.review.clicked.connect(self._review)
        self.moves.save.clicked.connect(self.save_as.trigger)
        self.advice = Advice()
        self.advice.retry.clicked.connect(self._analyze)
        self.advice.deep.setChecked(self._flag("deep", True))
        self.advice.deep.clicked.connect(self._depth_changed)
        self.advice.adopt.pressed.connect(self._capture)
        self.advice.adopt.clicked.connect(lambda: self._adopt())
        self.advice.preview_adopt.pressed.connect(lambda: self._capture(True))
        self.advice.preview_adopt.clicked.connect(lambda: self._adopt(True))
        self.advice.stop.clicked.connect(self._stop_analysis)
        main.addWidget(self.advice)
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(300)
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(7, 7, 7, 7)
        side.setSpacing(6)
        side.addWidget(self.advice.side, 1)
        self.journal = Journal()
        side.addWidget(self.journal, 1)
        game_layout.addWidget(self.sidebar)
        self.table.hand_selected.connect(self.moves.select)
        self.table.target_selected.connect(self.moves.select_target)
        self.table.dropped.connect(self.moves.drop)
        self.moves.selection_changed.connect(self._selection_changed)
        self.moves.changed.connect(self._committed_action)
        self.moves.resumed.connect(self.refresh)
        self.moves.editing.connect(self._pause)
        self.moves.return_live.connect(self.refresh)
        self.journal.selected.connect(self._view)
        QShortcut(QKeySequence("Esc"), self).activated.connect(self._escape)
        app = QApplication.instance()
        assert app
        app.installEventFilter(self)
        self._apply_mode()
        self.show_entry(False)
        try:
            if self.session.resume_latest():
                self.refresh()
        except (OSError, RuleViolationError) as error:
            self._report("未能恢复上次对局", error)
        pos = self.settings.value("position")
        if isinstance(pos, QPoint):
            self.move(pos)
        self._fit()

    def _flag(self, key: str, default: bool = False) -> bool:
        return bool(self.settings.value(key, default, type=bool))

    def _menu(self) -> None:
        menu = QMenu(self)
        self.more.setMenu(menu)

        def item(text: str, callback: Callable[[], None], key: str = "") -> QAction:
            action = menu.addAction(text)
            action.triggered.connect(callback)
            if key:
                action.setShortcut(QKeySequence(key))
                self.addAction(action)
                action.setAutoRepeat(False)
            return action

        self.join = item("中途接入", partial(self.show_entry, True), "Ctrl+M")
        self.open_file = item("打开存档", self._open, "Ctrl+O")
        self.save_as = item("另存当前进度", self._save, "Ctrl+S")
        menu.addSeparator()
        self.correct = item("更正起始牌面", partial(self.show_entry, True, "correct"))
        self.sync = item("重新同步牌面", partial(self.show_entry, True, "sync"))
        self.original = item("返回原局", self._original)
        menu.addSeparator()
        self.auto_opponent = item("自动分析对手", self._opponent_setting)
        self.auto_opponent.setCheckable(True)
        self.auto_opponent.setChecked(self._flag("opponent"))
        self.autosave = item("自动保存", self._autosave)
        self.autosave.setCheckable(True)
        self.autosave.setChecked(self.session.autosave)

    def _pin(self) -> None:
        pos = self.pos()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, self.pin.isChecked())
        self.move(pos)
        self.show()
        self._fit()

    def _remember_size(self, expanded: bool) -> None:
        self.settings.setValue("full" if expanded else "compact", self._preferred)

    def _toggle_mode(self) -> None:
        self._remember_size(not self.expand.isChecked())
        self._apply_mode()

    def _apply_mode(self) -> None:
        full = self.expand.isChecked()
        self.expand.setText("精简" if full else "展开")
        self.sidebar.setVisible(full)
        target = self.settings.value("full" if full else "compact")
        if not isinstance(target, QSize):
            target = QSize(980, 485) if full else QSize(650, 336)
        self._preferred = target
        self._fit()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        # 补牌、提示和表单可以临时撑高窗口，不能覆盖玩家调整过的两套尺寸。
        if self.isVisible() and not self._fitting and self._preferred.isValid():
            size = event.size()
            if event.spontaneous() or size != self._preferred.expandedTo(self.minimumSizeHint()):
                self._preferred = size

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._watch_screen and self.windowHandle():
            self.windowHandle().screenChanged.connect(self._fit)
            for screen in QApplication.screens():
                screen.availableGeometryChanged.connect(self._fit)
            self._watch_screen = True
        self._fit()

    def _fit(self) -> None:
        # 两层换页时按从内到外的顺序更新最小尺寸，避免首帧仍用上一页的高度。
        root = self.centralWidget()
        assert root
        for item in (self.moves, self.game, self.pages, root, self):
            if layout := item.layout():
                layout.invalidate()
                layout.activate()
            item.updateGeometry()
        area = self.screen().availableGeometry()
        self._fit_area(area)

    def _fit_area(self, area: QRect) -> None:
        # 包含标题栏与边框，防止拔掉显示器或改变缩放后按钮留在工作区外。
        frame = self.frameGeometry()
        extra = frame.size() - self.size()
        target = self._preferred.expandedTo(self.minimumSizeHint()).boundedTo(area.size() - extra)
        if target != self.size():
            self._fitting = True
            try:
                self.resize(target)
            finally:
                self._fitting = False
        frame = self.frameGeometry()
        x = max(area.left(), min(frame.x(), area.right() + 1 - frame.width()))
        y = max(area.top(), min(frame.y(), area.bottom() + 1 - frame.height()))
        if QPoint(x, y) != frame.topLeft():
            self.move(x, y)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        if kind not in (
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
            QEvent.Type.ShortcutOverride,
        ):
            return False
        if not isinstance(watched, QWidget) or watched.window() != self:
            return False
        if isinstance(event, QMouseEvent) and self.pages.currentWidget() == self.game:
            pos = event.globalPosition().toPoint()
            if self._guard:
                until, origin = self._guard
                if (
                    monotonic() < until
                    and (pos - origin).manhattanLength() <= QApplication.startDragDistance()
                ):
                    return True
                self._guard = None
            self._last_press = pos
        if kind == QEvent.Type.MouseButtonDblClick and self.pages.currentWidget() == self.game:
            if (
                not self.moves.draft
                and monotonic() - self._committed < QApplication.doubleClickInterval() / 1000
            ):
                return True
        if kind == QEvent.Type.MouseButtonPress and watched in (self.game, self.table):
            self.moves.select(None)
        if isinstance(event, QKeyEvent):
            key = event.key()
            if event.modifiers() == Qt.KeyboardModifier.ControlModifier and key in (
                Qt.Key.Key_Z,
                Qt.Key.Key_Y,
            ):
                event.accept()
                if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                    (self.undo if key == Qt.Key.Key_Z else self.redo).click()
                return True
            if kind == QEvent.Type.KeyPress and isinstance(watched, QAbstractButton):
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    if not event.isAutoRepeat():
                        watched.click()
                    return True
                if key in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Right, Qt.Key.Key_Down):
                    return self.focusNextPrevChild(key in (Qt.Key.Key_Right, Qt.Key.Key_Down))
        return False

    def _escape(self) -> None:
        page = self.pages.currentWidget()
        if isinstance(page, EntryPage):
            if page.joker.isChecked():
                page.joker.setChecked(False)
            elif page.typing.isChecked():
                page.typing.setChecked(False)
            elif not page.picker.escape():
                self._cancel_entry()
        elif self.moves.reviewing:
            self.refresh()
        elif self.moves.draft and self.moves.typing.isChecked():
            self.moves.typing.setChecked(False)
        elif not (self.moves.draft and self.moves.picker.escape()):
            self.moves.cancel()

    def _can_leave(self) -> bool:
        if self.session.save_error is None:
            return True
        dialog = QMessageBox(self)
        dialog.setWindowTitle("仍有未保存的进度")
        dialog.setText("保存失败，离开可能丢失进度。可以返回后点“另存”。")
        leave = dialog.addButton("仍然离开", QMessageBox.ButtonRole.DestructiveRole)
        stay = dialog.addButton("返回", QMessageBox.ButtonRole.RejectRole)
        assert leave and stay
        dialog.setDefaultButton(stay)
        dialog.setEscapeButton(stay)
        dialog.exec()
        confirmed = dialog.clickedButton() == leave
        dialog.deleteLater()
        return confirmed

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._can_leave():
            event.ignore()
            return
        self._remember_size(self.expand.isChecked())
        self.settings.setValue("position", self.pos())
        self.settings.setValue("expanded", self.expand.isChecked())
        self.settings.setValue("pinned", self.pin.isChecked())
        self.settings.sync()
        self.poll_timer.stop()
        self.advice.clear()
        self.analysis.close()
        event.accept()

    def _report(self, text: str, error: OSError | RuleViolationError) -> None:
        reason = "无法读取文件，请检查权限或选择其他存档"
        if isinstance(error, RuleViolationError):
            issue = error.issues[0]
            if issue.code in ("UNSUPPORTED_SCHEMA", "UNSUPPORTED_RULESET"):
                reason = describe(issue)
            elif issue.event_index is not None:
                reason = f"第 {issue.event_index} 步无法重放，请检查存档或选择其他记录"
            else:
                reason = "存档内容有误，请检查文件是否完整或选择其他记录"
        self.message.setText(f"{text}　{reason}")
        self.message.show()
        self._fit()

    def _draft_picker(self) -> CardPicker | None:
        page = self.pages.currentWidget()
        if isinstance(page, EntryPage):
            return page.picker
        return self.moves.picker if self.moves.draft else None

    def _navigation(self) -> None:
        drafting = self.moves.draft is not None
        for control in (self.new, self.join, self.open_file):
            control.setEnabled(not drafting)
        self.save_as.setEnabled(self.session.has_match and not drafting)
        self.saved.setEnabled(self.save_as.isEnabled())
        self.journal.rows.setEnabled(not drafting)
        self.autosave.setEnabled(not drafting)
        self.original.setEnabled(
            self.session.can_return and not drafting and not self.moves.reviewing
        )
        for option in (self.correct, self.sync):
            option.setEnabled(self.session.has_match and not drafting and not self.moves.reviewing)
        if picker := self._draft_picker():
            self.undo.setEnabled(bool(picker.before))
            self.redo.setEnabled(bool(picker.after))
        else:
            record = self.session.record
            self.undo.setEnabled(not self.moves.reviewing and record.cursor > 0)
            self.redo.setEnabled(not self.moves.reviewing and record.cursor < len(record.events))
        self._save_status()

    def show_entry(self, midgame: bool, mode: str = "new") -> None:
        self._pause()
        entry = self.midgame if midgame else self.opening
        state = None
        base = None
        if mode in ("correct", "sync"):
            record = self.session.record
            state = record.states[0] if mode == "correct" else record.snapshot.state
            base = record.match_id, record.revision
        self.message.hide()
        self._forget_draft()
        self.pages.setCurrentWidget(entry)
        entry.reset(self.session.has_match or midgame, state, mode=mode, base=base)
        self._fit()

    def _forget_draft(self) -> None:
        page = self.pages.currentWidget()
        if isinstance(page, EntryPage):
            page.picker.clear_history()

    def _cancel_entry(self) -> None:
        if self.session.has_match:
            self.refresh()
        else:
            self.show_entry(False)

    def _start(self, entry: EntryPage) -> None:
        if not self._can_leave():
            return
        try:
            initial = entry.initial_state()
            if entry.base:
                apply = (
                    self.session.resync
                    if entry.mode == "sync"
                    else self.session.correct_initial_state
                )
                apply(*entry.base, initial)
            else:
                self.session.create_match(initial)
        except RuleViolationError as error:
            index = error.issues[0].event_index
            if index is not None:
                record = self.session.record
                event = record.events[index - 1]
                action = event.action
                name = PLAYER[action.actor] + action_text(record.states[index - 1], action)
                entry.show_error(error, move=name, rank=action.slot_rank)
            else:
                entry.show_error(error)
            return
        self.refresh()

    def _original(self) -> None:
        if self._can_leave():
            self.session.return_original()
            self.refresh()

    def _open(self) -> None:
        if not self._can_leave():
            return
        name, _ = QFileDialog.getOpenFileName(
            self, "打开存档", str(self.session.autosave_dir), "对局存档 (*.json)"
        )
        if name:
            try:
                self.session.load_match(Path(name))
            except (RuleViolationError, OSError) as error:
                self._report("载入失败，原局未变", error)
                return
            self.refresh()

    def _save(self) -> None:
        name, _ = QFileDialog.getSaveFileName(
            self, "另存当前进度", f"{DISPLAY_NAME}.json", "对局存档 (*.json)"
        )
        if not name:
            return
        path = Path(name)
        try:
            self.session.save_match(path if path.suffix else path.with_suffix(".json"))
        except (RuleViolationError, OSError):
            pass  # 与自动写入共用同一失败提示
        self.message.hide()
        self._save_status()
        self._fit()

    def _autosave(self) -> None:
        enabled = self.autosave.isChecked()
        self.settings.setValue("autosave", enabled)
        self.settings.sync()
        self.session.set_autosave(enabled)
        self.message.hide()
        self._save_status()
        self._fit()

    def _save_status(self) -> None:
        session = self.session
        self.saved.setToolTip("另存当前进度　Ctrl+S" if session.has_match else "开始对局后可另存")
        status = "自动保存" if session.autosave else "临时对局"
        self.save_notice.setVisible(session.save_error is not None)
        if session.save_error is not None:
            status = "另存"
            self.save_notice.setText("未保存，已确认的操作仍在。请另存到可写位置。")
        elif session.saved_path:
            status = (
                "已自动保存"
                if session.autosave and session.saved_path == session.autosave_path
                else "已另存"
            )
        self.saved.setText(status)
        self.saved.setAccessibleName(f"{status}，另存当前进度" if session.has_match else status)
        failed = session.save_error is not None
        if self.saved.property("failure") != failed:
            self.saved.setProperty("failure", failed)
            self.saved.style().unpolish(self.saved)
            self.saved.style().polish(self.saved)

    def _step(self, redo: bool) -> None:
        if picker := self._draft_picker():
            picker.step(redo)
            return
        current = self.session.snapshot
        step = self.session.redo if redo else self.session.undo
        step(current.match_id, current.revision)
        self.refresh()

    def _protect_click(self) -> None:
        if self._last_press:
            self._guard = (
                monotonic() + QApplication.doubleClickInterval() / 1000,
                self._last_press,
            )
            self._last_press = None

    def _committed_action(self) -> None:
        self._committed = monotonic()
        self._protect_click()
        self.refresh(confirming=True)
        record = self.session.record
        if record.cursor:
            event = record.events[record.cursor - 1]
            actor = event.action.actor
            delta_score = (
                record.snapshot.state.scores[actor] - record.states[record.cursor - 1].scores[actor]
            )
            incoming = 1 if event.action.kind == "take_joker" else len(event.drawn_cards)
            self._recent = Highlight(event.action, incoming, delta_score, self.moves.was_correction)
            self._paint_table()
            self._flash.start(1250)

    def _fade(self) -> None:
        self._recent = None
        if self.pages.currentWidget() == self.game:
            self._paint_table()

    def refresh(self, *, confirming: bool = False) -> None:
        if not confirming:
            self._guard = None
            self._last_press = None
            self._committed = 0
        self.message.hide()
        self._forget_draft()
        self.pages.setCurrentWidget(self.game)
        self.journal.refresh(self.session)
        self._view(self.session.record.cursor)

    def _review(self) -> None:
        if not self.expand.isChecked():
            self.expand.click()
        self._view(0)

    def _view(self, index: int) -> None:
        record = self.session.record
        if index < 0 or self.moves.draft:
            return
        self._pause()
        self._flash.stop()
        self._recent = None
        state = record.states[index]
        reviewing = index != record.cursor
        self.journal.highlight(index)
        self.journal.show_inventory(state)
        actor = state.active_player
        for tag in self.table.actors.values():
            tag.clear()
            tag.hide()
        self.actor = self.table.actors[actor or "me"]
        if reviewing:
            self.actor.setText("当时" + PLAYER[actor] + "行动" if actor else "当时已结算")
        else:
            self.actor.setText({"me": "轮到你", "opponent": "记录对手动作", None: "已结算"}[actor])
        self.actor.show()
        self.turn.setText(f"第 {state.turn_no} 回合")
        self.trade_status.setText(f"已换 {state.trades_used_turn}/4" if actor else "")
        self.last.setText("起始牌面")
        self.last.setAccessibleName("起始牌面")
        self.redraw.hide()
        if index:
            action = record.events[index - 1].action
            before = record.states[index - 1]
            change = state.scores[action.actor] - before.scores[action.actor]
            name = action_text(before, action, short=True)
            self.last.setText(f"{PLAYER[action.actor]}{name}  {delta(change)}")
            self.last.setAccessibleName(f"上一步 {self.last.text()}")
            if cards := record.events[index - 1].drawn_cards:
                self.redraw.setText(f"补 {' '.join(cards)}  · 改")
                self.redraw.setAccessibleName("更正上一步补牌 " + " ".join(cards))
                self.redraw.setVisible(not reviewing)
        self.note.setVisible(state.history_mode == "partial" and not state.is_terminal)
        self.note.setText("牌堆组成未知 · 假设漏记弃牌与未见牌随机混合，估算可能有偏差")
        self.moves.reset(inspect_position(state), reviewing=reviewing)
        if reviewing:
            self.moves.result.setText(
                "回看 · 起始牌面" if index == 0 else f"回看第 {index} 步 · 只读"
            )
        self._selection_changed()
        if self._live():
            self._schedule()
        self._fit()

    def _paint_table(self) -> None:
        editable = self.moves.draft is None and not self.moves.reviewing
        primary = self.advice.result
        suggestion = (
            primary.suggested_action
            if primary and "暂未找到胜平走法" not in primary.warnings
            else None
        )
        if self.moves.sources and suggestion and suggestion.slot_rank != self.moves.target:
            suggestion = None
        self.table.show_position(
            self.moves.info,
            self.moves.selected,
            editable,
            suggestion,
            self.moves.sources,
            self._recent,
            reviewing=self.moves.reviewing,
        )
        self.redraw.setEnabled(editable)
        for control in (self.advice.adopt, self.advice.preview_adopt):
            if not control.isHidden():
                control.setEnabled(
                    editable and self.moves.selected is None and not self.moves.sources
                )

    def _selection_changed(self) -> None:
        if self.moves.draft:
            self._pause()
            self._recent = None
        selecting = self.moves.currentWidget() == self.moves.choices
        self.moves.reason.setVisible(selecting)
        self.moves.trades.setVisible(
            selecting and (self.moves.selected is not None or self.moves.info.trades.can_trade_all)
        )
        self.moves.setVisible(
            self.moves.currentWidget() != self.moves.choices or not self.moves.choices.isHidden()
        )
        self._paint_table()
        self._navigation()
        self._fit()

    def _live(self) -> bool:
        return (
            self.pages.currentWidget() == self.game
            and self.session.has_match
            and not self.moves.reviewing
            and self.moves.draft is None
            and not self.session.snapshot.state.is_terminal
        )

    def _pause(self) -> None:
        self._pressed = None
        if self.analysis.request_id:
            self.analysis.cancel_analysis(self.analysis.request_id)
        self.poll_timer.stop()
        self.advice.clear()

    def _opponent_setting(self) -> None:
        self.settings.setValue("opponent", self.auto_opponent.isChecked())
        if self._live() and self.session.snapshot.state.active_player == "opponent":
            self._pause()
            self._schedule()

    def _schedule(self) -> None:
        state = self.session.snapshot.state
        if state.active_player == "opponent" and not self.auto_opponent.isChecked():
            self.advice.start(state, manual=True)
            self._paint_table()
        else:
            self._analyze()

    def _stop_analysis(self) -> None:
        if self.analysis.request_id and not self.analysis.finished:
            self.analysis.stop_current()
            self.advice.stopped()
            self.poll_timer.stop()
            self._paint_table()

    def _capture(self, preview: bool = False) -> None:
        result = self.advice.preview if preview else self.advice.result
        self._pressed = (result, self.advice.version, preview)

    def _adopt(self, preview: bool = False) -> None:
        held, self._pressed = self._pressed, None
        if not held or not self._live() or self.moves.selected is not None or self.moves.sources:
            return
        result, version, side = held
        control = self.advice.preview_adopt if preview else self.advice.adopt
        snap = self.session.snapshot
        if (
            result is None
            or side != preview
            or result is not (self.advice.preview if preview else self.advice.result)
            or version != self.advice.version
            or result is not self.analysis.result
            or not control.isVisible()
            or not control.isEnabled()
            or (preview and self.analysis.finished)
            or (result.match_id, result.revision, result.request_id)
            != (snap.match_id, snap.revision, self.analysis.request_id)
            or not result.suggested_action
            or result.suggested_action not in self.moves.info.actions
            or preview_action(snap, result.suggested_action).issues
            or self.advice.state != snap.state
            or snap.state.active_player != "me"
        ):
            self.advice.reject_changed()
            return
        self.message.hide()
        self._protect_click()
        action = result.suggested_action
        self._pause()
        self.moves.adopt(action)

    def _depth_changed(self) -> None:
        self.settings.setValue("deep", self.advice.deep.isChecked())
        if self._live():
            if (
                self.session.snapshot.state.active_player == "opponent"
                and not self.auto_opponent.isChecked()
            ):
                self._pause()
                self._schedule()
            else:
                self._analyze()

    def _analyze(self) -> None:
        if self._live():
            snapshot = self.session.snapshot
            options = delivery_options(self.advice.deep.isChecked())
            self.advice.start(snapshot.state, options.time_budget_ms)
            self.analysis.request_analysis(snapshot, options)
            if self.analysis.result:
                self.advice.display(self.analysis.result, False)
            self._paint_table()
            self.poll_timer.start(35)

    def _poll(self) -> None:
        snapshot = self.session.snapshot if self._live() else None
        messages = self.analysis.poll(snapshot)
        result = self.analysis.result
        # 同一轮可能同时到达多个进度和完成消息，只渲染最后通过身份和强度检查的一份。
        if (
            messages
            and result
            and (
                self.analysis.finished
                or (
                    result is not self.advice.current
                    and any(
                        isinstance(x, AnalysisProgress) and (x.proof or x.advice) for x in messages
                    )
                )
            )
        ):
            held = self._pressed is not None and (
                self.advice.adopt.isDown() or self.advice.preview_adopt.isDown()
            )
            self.advice.display(result, self.analysis.finished)
            if held:
                self._pressed = None
                self.advice.reject_changed()
            self._paint_table()
            if (
                isinstance(messages[-1], AnalysisResult)
                and messages[-1].stop_reason == "failed"
                and result.stop_reason != "failed"
            ):
                self.advice.note.setText("进程异常，记录已保留，点击重算可重试")
                self.advice.note.show()
        if self.analysis.finished or self.analysis.request_id is None:
            self.poll_timer.stop()
