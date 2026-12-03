"""In-memory state of the running service: concurrency limits and what happened last on each endpoint.

執行中的服務在記憶體裡的狀態：併發限制，以及每個端點最近發生了什麼。

Each endpoint lets a fixed number of generations run at once; the rest wait in line (they are not refused). The
state lives in this process only, which is one reason the service runs a single worker; it starts empty after a
restart.

每個端點同時只跑固定數量的生成，其餘的排隊等（不會被拒絕）。這份狀態只存在這個行程裡，這也是服務只跑一個 worker
的原因之一；重啟後從空的開始。
"""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from app.config import settings
from app.defaults import now_iso
from app.endpoints import Endpoint
from app.jobs import JobStore
from app.traits import traits_of

# 靜態檢查的結果保留多久（秒）：端點清單每次都要它，而建一次客戶端可能要一秒
# How long a readiness result is kept; listing endpoints needs it every time and building a client can take a second.
READINESS_TTL_SECONDS = 60.0


def concurrency_of(endpoint: Endpoint) -> int:
    """Return how many generations may run at once on an endpoint.

    回傳一個端點同時可以跑幾個生成。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        ``LLMSVC_CLI_CONCURRENCY`` or ``LLMSVC_HTTP_CONCURRENCY`` when set to a positive number, otherwise the
        default of the endpoint's type
        ``LLMSVC_CLI_CONCURRENCY`` 或 ``LLMSVC_HTTP_CONCURRENCY``（設成正數時）；否則是這個端點類型的預設值
    """
    traits = traits_of(endpoint)
    configured = settings.LLMSVC_CLI_CONCURRENCY if traits.is_cli else settings.LLMSVC_HTTP_CONCURRENCY
    return configured if configured and configured > 0 else traits.concurrency


@dataclass
class EndpointState:
    """The live state of one endpoint.

    一個端點目前的狀態。

    Attributes:
        concurrency: how many generations may run at once
            同時可以跑幾個生成
        semaphore: the limit itself
            限制本身
        in_flight: the generations running now
            正在執行的生成數
        queued: the generations waiting for a free slot
            等待空位的生成數
        last_success_at: when a generation last succeeded (ISO 8601), or ``None``
            最近一次生成成功的時間（ISO 8601），或 ``None``
        last_failure_at: when a generation last failed (ISO 8601), or ``None``
            最近一次生成失敗的時間（ISO 8601），或 ``None``
        last_failure_code: the error code of the last failure, or ``None``
            最近一次失敗的錯誤代碼，或 ``None``
    """

    concurrency: int
    semaphore: asyncio.Semaphore
    in_flight: int = 0
    queued: int = 0
    last_success_at: str | None = None
    last_failure_at: str | None = None
    last_failure_code: str | None = None


@dataclass
class RuntimeState:
    """The live state of the whole service, kept on the application object.

    整個服務目前的狀態，掛在應用物件上。

    Attributes:
        started_at: when the service started (ISO 8601)
            服務啟動的時間（ISO 8601）
        closing: whether the service is shutting down and refuses new generations
            服務是否正在關機、不再接受新的生成
        jobs: the generations running in the background (``"mode": "async"``) and their results
            在背景執行的生成（``"mode": "async"``）與它們的結果
    """

    started_at: str = field(default_factory=now_iso)
    closing: bool = False
    jobs: JobStore = field(
        default_factory=lambda: JobStore(
            ttl_seconds=settings.LLMSVC_ASYNC_RESULT_TTL_SECONDS, max_jobs=settings.LLMSVC_ASYNC_MAX_JOBS
        )
    )
    _endpoints: dict[str, EndpointState] = field(default_factory=dict)
    _readiness: dict[object, tuple[float, str | None]] = field(default_factory=dict)
    _cli_versions: dict[str, dict[str, str]] = field(default_factory=dict)

    def state_of(self, endpoint: Endpoint) -> EndpointState:
        """Return the live state of an endpoint, creating it on first use.

        回傳一個端點目前的狀態；第一次用到時建立。

        A change of the concurrency setting takes effect once nothing is running or waiting on the endpoint.

        併發上限的設定變了，要等這個端點沒有東西在跑、也沒有東西在排隊時才生效。

        Args:
            endpoint: the endpoint
                端點

        Returns:
            the endpoint's state
            這個端點的狀態
        """
        limit = concurrency_of(endpoint)
        state = self._endpoints.get(endpoint.id)
        if state is None or (state.concurrency != limit and not state.in_flight and not state.queued):
            previous = state
            state = EndpointState(concurrency=limit, semaphore=asyncio.Semaphore(limit))
            if previous is not None:
                state.last_success_at = previous.last_success_at
                state.last_failure_at = previous.last_failure_at
                state.last_failure_code = previous.last_failure_code
            self._endpoints[endpoint.id] = state
        return state

    @asynccontextmanager
    async def slot(self, endpoint: Endpoint) -> AsyncIterator[EndpointState]:
        """Wait for a free slot on an endpoint and hold it for the duration of the block.

        等一個端點的空位，並在區塊執行期間佔著它。

        Args:
            endpoint: the endpoint
                端點

        Yields:
            the endpoint's state
            這個端點的狀態
        """
        state = self.state_of(endpoint)
        state.queued += 1
        try:
            await state.semaphore.acquire()
        finally:
            state.queued -= 1
        state.in_flight += 1
        try:
            yield state
        finally:
            state.in_flight -= 1
            state.semaphore.release()

    def record_success(self, endpoint: Endpoint) -> None:
        """Note that a generation on an endpoint just succeeded.

        記下某個端點剛剛有一次生成成功。

        Args:
            endpoint: the endpoint
                端點
        """
        self.state_of(endpoint).last_success_at = now_iso()

    def record_failure(self, endpoint: Endpoint, error_code: str) -> None:
        """Note that a generation on an endpoint just failed.

        記下某個端點剛剛有一次生成失敗。

        Args:
            endpoint: the endpoint
                端點
            error_code: the error code of the failure
                這次失敗的錯誤代碼
        """
        state = self.state_of(endpoint)
        state.last_failure_at = now_iso()
        state.last_failure_code = error_code

    def cached_readiness(self, key: object) -> tuple[bool, str | None]:
        """Look up a recent readiness result.

        查最近的靜態檢查結果。

        Args:
            key: what the result depends on (the endpoint and the settings it reads)
                這個結果取決於什麼（端點，以及它讀的設定）

        Returns:
            ``(found, problem)``; ``found`` is ``False`` when there is no result or it is too old
            ``(有沒有, 問題)``；沒有結果或結果太舊時 ``有沒有`` 為 ``False``
        """
        entry = self._readiness.get(key)
        if entry is None or time.monotonic() - entry[0] > READINESS_TTL_SECONDS:
            return False, None
        return True, entry[1]

    def store_readiness(self, key: object, problem: str | None) -> None:
        """Keep a readiness result for a while.

        把一個靜態檢查的結果保留一段時間。

        Args:
            key: what the result depends on
                這個結果取決於什麼
            problem: why the endpoint cannot work, or ``None`` when no problem was found
                端點為什麼不能用；沒有發現問題時為 ``None``
        """
        if len(self._readiness) > 256:
            self._readiness.clear()
        self._readiness[key] = (time.monotonic(), problem)

    def cli_version(self, cli_path: str) -> dict[str, str] | None:
        """Return the remembered version probe of a CLI executable.

        回傳記住的某個 CLI 執行檔的版本探測結果。

        Args:
            cli_path: the path of the executable
                執行檔的路徑

        Returns:
            the probe result (``cli_version`` or ``cli_version_error``); ``None`` when it was not probed yet
            探測結果（``cli_version`` 或 ``cli_version_error``）；還沒探測過時為 ``None``
        """
        return self._cli_versions.get(cli_path)

    def remember_cli_version(self, cli_path: str, result: dict[str, str]) -> None:
        """Remember the version probe of a CLI executable until the service restarts.

        記住某個 CLI 執行檔的版本探測結果，直到服務重啟。

        Args:
            cli_path: the path of the executable
                執行檔的路徑
            result: the probe result
                探測結果
        """
        self._cli_versions[cli_path] = result
