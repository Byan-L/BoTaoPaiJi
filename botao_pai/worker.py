"""单个常驻 spawn 子进程。主线程只轮询消息，至多保留一个尚未发出的请求。"""

from __future__ import annotations

from collections.abc import Iterator
from multiprocessing import get_context
from multiprocessing.queues import Queue
from multiprocessing.synchronize import Event
from queue import Empty

from .solver import AnalysisProgress, AnalysisRequest, AnalysisResult, DecisionOptions, solve
from .solver.cache import BoundedCache

type Message = AnalysisProgress | AnalysisResult


def _stopped(request: AnalysisRequest, reason: str) -> AnalysisResult:
    snap = request.snapshot
    warnings = ("WORKER_FAILED · 分析进程异常，请重试",) if reason == "failed" else ()
    return AnalysisResult(
        snap.match_id, snap.revision, request.request_id, "unavailable", reason, warnings=warnings
    )


def _serve(inbox: Queue[AnalysisRequest | None], outbox: Queue[Message], cancel: Event) -> None:
    cache = BoundedCache()
    current = ""
    while (request := inbox.get()) is not None:
        try:
            if request.snapshot.match_id != current:
                current = request.snapshot.match_id
                cache.clear()
            shared = isinstance(request.options, DecisionOptions) and request.options.use_cache
            result = solve(request, cancel.is_set, outbox.put, cache=cache if shared else None)
        except Exception:
            result = _stopped(request, "failed")
        outbox.put(result)


class _Process:
    def __init__(self) -> None:
        context = get_context("spawn")
        self.inbox: Queue[AnalysisRequest | None] = context.Queue()
        self.outbox: Queue[Message] = context.Queue()
        self.cancel = context.Event()
        self.process = context.Process(
            target=_serve, args=(self.inbox, self.outbox, self.cancel), daemon=True
        )
        self.process.start()

    def close(self) -> None:
        if self.process.is_alive():
            self.cancel.set()
            self.inbox.put(None)
            self.process.join(0.35)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join()
        for channel in (self.inbox, self.outbox):
            channel.cancel_join_thread()
            channel.close()
        self.process.close()


class AnalysisWorker:
    def __init__(self) -> None:
        self._child: _Process | None = None
        self._active: AnalysisRequest | None = None
        self._pending: AnalysisRequest | None = None
        self._skipped: list[AnalysisResult] = []

    def submit(self, request: AnalysisRequest) -> None:
        if self._active:
            self.cancel_analysis(self._active.request_id)
        if self._pending:
            self.cancel_analysis(self._pending.request_id)
        self._pending = request
        self._dispatch()

    def cancel_analysis(self, request_id: str) -> None:
        if self._active and self._active.request_id == request_id and self._child:
            self._child.cancel.set()
        if self._pending and self._pending.request_id == request_id:
            self._skipped.append(_stopped(self._pending, "cancelled"))
            self._pending = None

    def _dispatch(self) -> None:
        if self._active or not self._pending:
            return
        if self._child is None:
            try:
                self._child = _Process()
            except (OSError, RuntimeError):
                self._skipped.append(_stopped(self._pending, "failed"))
                self._pending = None
                return
        self._child.cancel.clear()
        self._active, self._pending = self._pending, None
        self._child.inbox.put(self._active)

    def poll(self) -> Iterator[Message]:
        skipped, self._skipped = self._skipped, []
        yield from skipped
        child = self._child
        if not child:
            return
        if not child.process.is_alive():
            child.close()
            self._child = None
            if self._active:
                request, self._active = self._active, None
                yield _stopped(request, "failed")
        else:
            while self._active:
                try:
                    message = child.outbox.get_nowait()
                except Empty:
                    break
                if isinstance(message, AnalysisResult):
                    if child.cancel.is_set():
                        message = _stopped(self._active, "cancelled")
                    self._active = None
                yield message
        self._dispatch()

    def close(self) -> None:
        if self._child:
            self._child.close()
        self._child = self._active = self._pending = None
        self._skipped.clear()
