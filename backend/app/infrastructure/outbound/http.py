"""The one httpx setup shared by clients written directly on httpx.

直接用 httpx 寫的客戶端共用的那一份 httpx 設定。
"""

from __future__ import annotations

from collections.abc import Mapping

import httpx

#: How long to wait for a connection to open. Short on purpose: a host that is down should be known in seconds,
#: not after the whole response timeout.
#: 等連線建立的秒數。刻意設短：主機不通應該幾秒內就知道，不是等滿整個回應逾時。
CONNECT_TIMEOUT = 5.0


def new_async_client(
    *,
    timeout: float,
    connect_timeout: float = CONNECT_TIMEOUT,
    headers: Mapping[str, str] | None = None,
    reuse_connections: bool = True,
) -> httpx.AsyncClient:
    """Create an httpx client for use under :func:`app.infrastructure.outbound.calls.call`.

    建立給 :func:`app.infrastructure.outbound.calls.call` 用的 httpx 客戶端。

    The transport does not retry: retries happen only in ``call``, so a request is never retried in two layers.

    傳輸層不重試：重試只在 ``call`` 做，一個請求不會在兩層各重試一遍。

    Args:
        timeout: the read, write and pool timeout in seconds
            讀取、寫入、等連線池的秒數上限
        connect_timeout: the timeout for opening a connection, in seconds
            建立連線的秒數上限
        headers: headers sent with every request
            每個請求都帶的標頭
        reuse_connections: whether idle connections are kept and reused. ``False`` gives every request a new
            connection, for requests that must not be sent twice: a failure then cannot be a stale idle
            connection, so it means the request was interrupted after it was sent.
            要不要保留並重用閒置的連線。``False`` 讓每個請求都用新連線，給不能送兩次的請求用：這樣失敗就不可能
            是閒置連線過期，一定是送出之後才中斷。

    Returns:
        the client; the caller closes it
        客戶端；由呼叫端關閉
    """
    # httpx.Limits() 沒有上限；這裡用 httpx 客戶端自己的預設值（100 條連線、保留 20 條閒置的）
    # A bare httpx.Limits() is unlimited; these are the defaults of httpx's own client.
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20 if reuse_connections else 0)
    return httpx.AsyncClient(
        transport=httpx.AsyncHTTPTransport(retries=0, limits=limits),
        headers=dict(headers) if headers else None,
        timeout=httpx.Timeout(timeout, connect=connect_timeout),
    )
