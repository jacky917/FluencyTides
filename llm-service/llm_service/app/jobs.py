"""Generations that run in the background, and their results, kept in memory for a while.

在背景執行的生成，以及保留在記憶體一段時間的結果。

A request sent with ``"mode": "async"`` is answered at once (202) and runs here; the caller then asks for the
outcome with ``GET /v1/requests/{request_id}``. This is for callers that cannot keep one connection open for
minutes (a browser, anything behind a proxy that cuts long requests).

帶 ``"mode": "async"`` 的請求會立刻得到回答（202），生成在這裡執行；呼叫端之後用
``GET /v1/requests/{request_id}`` 問結果。這是給沒辦法讓一條連線開著好幾分鐘的呼叫端用的（瀏覽器、中間有代理會
切斷長請求的情況）。

What a caller can rely on:

- a job belongs to the application (API key) that submitted it; another application cannot read it
- submitting the same ``request_id`` again does not start a second generation: the existing job is reported
- a finished job is kept for ``LLMSVC_ASYNC_RESULT_TTL_SECONDS`` and then forgotten
- everything is in memory: when the service restarts, running jobs are lost and finished results are gone. The
  caller sees "not found" and has to submit again (with a new ``request_id`` if it wants to be sure)

呼叫端可以依賴的事：

- 一個 job 屬於送出它的應用（API key）；別的應用讀不到
- 用同一個 ``request_id`` 再送一次不會開始第二次生成：回報的是已經存在的那一個 job
- 做完的 job 保留 ``LLMSVC_ASYNC_RESULT_TTL_SECONDS`` 秒，之後就忘掉
- 全部都在記憶體：服務重啟時，執行中的 job 會遺失、做完的結果也不在了。呼叫端會看到「找不到」，要重新送一次
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from app.defaults import now_iso
from app.errors import FailureKind, LLMServiceError, ServiceBaseError
from app.errors.api import ApiError

logger = logging.getLogger(__name__)

JobStatus = Literal["running", "done", "failed"]


@dataclass
class Job:
    """One background generation.

    一次在背景執行的生成。

    Attributes:
        request_id: the request ID the job is asked for by
            用來查這個 job 的請求 ID
        app: the application that submitted it
            送出它的應用
        kind: what was asked for (``structured`` or ``text``)
            要的是什麼（``structured`` 或 ``text``）
        status: ``running``, ``done`` or ``failed``
            ``running``、``done`` 或 ``failed``
        created_at: when it was submitted (ISO 8601)
            送出的時間（ISO 8601）
        finished_at: when it ended (ISO 8601); ``None`` while running
            結束的時間（ISO 8601）；執行中為 ``None``
        result: the body the synchronous request would have answered; ``None`` unless ``done``
            同步請求本來會回的 body；不是 ``done`` 時為 ``None``
        error: the error the synchronous request would have raised; ``None`` unless ``failed``
            同步請求本來會拋的錯誤；不是 ``failed`` 時為 ``None``
        http_status: the status code the synchronous request would have answered with; ``None`` while running
            同步請求本來會回的狀態碼；執行中為 ``None``
    """

    request_id: str
    app: str
    kind: str
    status: JobStatus = "running"
    created_at: str = field(default_factory=now_iso)
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: ServiceBaseError | None = None
    http_status: int | None = None
    _finished_monotonic: float | None = field(default=None, repr=False)
    _done: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    _task: asyncio.Task[None] | None = field(default=None, repr=False)


class JobStore:
    """The background generations of the whole service.

    整個服務在背景執行的生成。
    """

    def __init__(self, *, ttl_seconds: float, max_jobs: int) -> None:
        """Create an empty store.

        建立一個空的儲存區。

        Args:
            ttl_seconds: how long a finished job is kept, in seconds
                做完的 job 保留幾秒
            max_jobs: the most jobs kept at once, running and finished together
                最多同時保留幾個 job（執行中與做完的合計）
        """
        self._ttl = ttl_seconds
        self._max_jobs = max_jobs
        self._jobs: dict[tuple[str, str], Job] = {}

    def __len__(self) -> int:
        return len(self._jobs)

    def _purge(self) -> None:
        """Forget finished jobs older than the retention time.

        忘掉超過保留時間的已完成 job。
        """
        now = time.monotonic()
        expired = [
            key
            for key, job in self._jobs.items()
            if job._finished_monotonic is not None and now - job._finished_monotonic > self._ttl
        ]
        for key in expired:
            del self._jobs[key]

    def get(self, app: str, request_id: str) -> Job | None:
        """Return a job of an application.

        回傳某個應用的一個 job。

        Args:
            app: the application asking
                來問的應用
            request_id: the request ID
                請求 ID

        Returns:
            the job; ``None`` when this application has no such job (never submitted, expired, or lost in a
            restart)
            job；這個應用沒有這個 job 時為 ``None``（沒送過、過期了，或在重啟時遺失）
        """
        self._purge()
        return self._jobs.get((app, request_id))

    def submit(
        self,
        app: str,
        request_id: str,
        kind: str,
        run: Callable[[], Awaitable[dict[str, Any]]],
    ) -> tuple[Job, bool]:
        """Start a generation in the background, unless this request ID already has a job.

        在背景開始一次生成；這個請求 ID 已經有 job 時不重複開始。

        Must be called from the running event loop.

        要在執行中的事件迴圈裡呼叫。

        Args:
            app: the application submitting
                送出的應用
            request_id: the request ID
                請求 ID
            kind: what is asked for (``structured`` or ``text``)
                要的是什麼（``structured`` 或 ``text``）
            run: does the generation and returns the body of the answer
                執行生成，回傳回答的 body

        Returns:
            ``(job, created)``; ``created`` is ``False`` when the existing job is returned
            ``(job, 是否新建)``；回傳的是已經存在的 job 時為 ``False``

        Raises:
            ApiError: with status 503 if the store is full of jobs that have not expired
                若儲存區已經被還沒過期的 job 佔滿，狀態碼 503
        """
        self._purge()
        existing = self._jobs.get((app, request_id))
        if existing is not None:
            return existing, False
        if len(self._jobs) >= self._max_jobs:
            # 做完的結果過期之後就有空位：這是「等一下再試」的那一類
            # Room frees up as finished results expire, so this is a failure worth retrying later.
            raise ApiError(
                503,
                LLMServiceError.of(
                    FailureKind.UPSTREAM,
                    f"LLM 服務：背景執行的請求已經有 {len(self._jobs)} 個（上限 {self._max_jobs}），請稍後再送。",
                ),
            )
        job = Job(request_id=request_id, app=app, kind=kind)
        self._jobs[(app, request_id)] = job
        job._task = asyncio.create_task(self._execute(job, run), name=f"llm-job-{request_id}")
        return job, True

    async def _execute(self, job: Job, run: Callable[[], Awaitable[dict[str, Any]]]) -> None:
        """Run a job to its end and keep how it ended.

        把一個 job 執行到結束，並記下結果。
        """
        try:
            job.result = await run()
            job.status, job.http_status = "done", 200
        except ApiError as error:
            job.error, job.status, job.http_status = error.error, "failed", error.status_code
        except ServiceBaseError as error:
            job.error, job.status, job.http_status = error, "failed", error.status_code
        except asyncio.CancelledError:
            job.error = LLMServiceError.of(FailureKind.UPSTREAM, "LLM 服務：這個請求在服務關機時被取消。")
            job.status, job.http_status = "failed", 503
            raise
        except Exception as error:  # noqa: BLE001 - 背景工作的邊界：記下來，讓呼叫端查得到
            logger.exception("背景生成發生未預期的錯誤 request_id=%s", job.request_id)
            job.error = LLMServiceError(f"LLM 服務內部錯誤（{type(error).__name__}），詳見服務的 log。")
            job.status, job.http_status = "failed", 500
        finally:
            if job.status == "failed" and job.error is not None:
                # 結果只在記憶體留一段時間：失敗的原因也要進 log，過期之後才查得到
                # Results are kept only for a while, so the reason a job failed also goes to the log.
                logger.warning(
                    "非同步請求失敗 request_id=%s app=%s（%s %s）：%s",
                    job.request_id,
                    job.app,
                    job.http_status,
                    job.error.error_code,
                    job.error.message,
                )
            job.finished_at = now_iso()
            job._finished_monotonic = time.monotonic()
            job._done.set()

    @staticmethod
    async def wait(job: Job, seconds: float) -> None:
        """Wait until a job ends, at most ``seconds``.

        等一個 job 結束，最多等 ``seconds`` 秒。

        Args:
            job: the job
                job
            seconds: the longest wait; zero or less returns at once
                最久等幾秒；零或負數立刻回傳
        """
        if seconds <= 0 or job._done.is_set():
            return
        try:
            await asyncio.wait_for(job._done.wait(), timeout=seconds)
        except TimeoutError:
            return

    async def close(self) -> None:
        """Cancel the jobs still running (used when the service shuts down).

        取消還在執行的 job（服務關機時用）。

        A command-line call already started cannot be stopped: its process runs to the end, and only the result
        is dropped.

        已經開始的命令列呼叫停不下來：行程會跑完，只是結果被丟掉。
        """
        tasks = [job._task for job in self._jobs.values() if job._task is not None and not job._task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
