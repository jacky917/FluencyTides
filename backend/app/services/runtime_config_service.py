"""Runtime configuration service (read-only): backend runtime reconciliation info.

執行期設定服務(唯讀):後端 runtime 對帳資訊。

Corresponds to plan docs/archive/runtime_config_service_FEAT_2026-08-29.md §3.5. The original whitelist settings
(``MODIFY_*`` and the temporary settings of ``/setconfig``) were replaced by capability routing (capability routing
plan capability_routing_FEAT_2026-10-19.md §7, §8.4); only the diagnostic runtime block remains in this file.

對應計畫 docs/archive/runtime_config_service_FEAT_2026-08-29.md §3.5。原本的白名單設定
(``MODIFY_*``、``/setconfig`` 的暫時設定)已由能力路由取代(能力路由計畫
capability_routing_FEAT_2026-10-19.md §7、§8.4),本檔只剩診斷用的 runtime 區塊。

The model providers' clients run in the LLM service, so what this backend can tell about them is what the
service answers: the endpoint list it keeps in memory, the service's own status (``GET /v1/status``), and, for a
command-line endpoint, the service's trial check (``POST /v1/check``), which runs the tool's version and account
probes inside the service's container.

模型商的客戶端在 LLM 服務裡執行，所以後端對它們的了解，就是服務的回答：後端放在記憶體的端點清單、服務自己的
狀態（``GET /v1/status``），以及命令列端點的試建檢查（``POST /v1/check``；工具的版本與帳號探測是在服務的容器裡
執行的）。

Framework-free: it does not import fastapi or aiogram; callers (the REST router) map results to HTTP semantics
themselves.

框架無關:不 import fastapi/aiogram,呼叫端(REST router)自行把結果轉成 HTTP 語意。
"""

from __future__ import annotations

import logging
from typing import Any

from app.core.config import settings
from app.core.exceptions import LLMServiceError
from app.infrastructure.llm import catalog, service_api
from app.infrastructure.llm.endpoints import catalog_available, get_endpoint, load_endpoints, skipped_endpoints
from app.infrastructure.llm.factory import is_cli_provider
from app.infrastructure.llm.labels import normalize_provider
from app.infrastructure.llm.routing import CAPABILITY_LLM, GLOBAL_ROUTE_KEY
from app.services import capability_route_service

logger = logging.getLogger(__name__)

# 服務的試建檢查回報的欄位裡，原樣放進 claude_code 區塊的那些
# The fields of the service's trial check that go into the claude_code block as they are.
_CLI_DETAIL_FIELDS: tuple[str, ...] = (
    "cli_path",
    "cli_version",
    "cli_version_error",
    "oauth_token_configured",
    "oauth_token_format_ok",
    "oauth_token_format_error",
    "account",
    "auth_check",
)


class RuntimeConfigService:
    """The read service for backend runtime reconciliation info.

    後端 runtime 對帳資訊的讀取服務。
    """

    async def get_runtime_info(
        self, app_state: Any, check_auth: bool = False
    ) -> dict[str, Any]:
        """Get the backend runtime reconciliation info (the ``runtime`` block of plan §3.5).

        取得後端 runtime 對帳資訊(計畫 §3.5 的 ``runtime`` 區塊)。

        Args:
            app_state: the FastAPI ``app.state`` (used to get the live llm_client)
                FastAPI 的 ``app.state``(取活的 llm_client 用)
            check_auth: if ``True`` and the global endpoint is a command-line type, the LLM service also sends
                one minimal real request to verify authentication; it costs one tiny subscription request, so it
                is done only when the caller explicitly asks
                ``True`` 而且全域端點是命令列類時，LLM 服務另外送一個最小的真實請求驗證認證——會消耗一次極小的
                訂閱請求,故由呼叫端明確要求才做

        Returns:
            a dict with ``llm_label`` (the display label computed by the global client; ``None`` when the client is
            ``None``), ``llm_client_matches_global`` (whether that client matches the current global ``*``
            setting; ``None`` when they cannot be compared), ``llm_provider`` (the endpoint ID the global setting
            resolves to; falls back to ``LLM_PROVIDER`` in .env when the list cannot be built),
            ``anki_connect_url`` (the Anki endpoint the backend actually connects to, for script start-up
            reconciliation), the ``claude_code`` diagnostic block when the global endpoint is a command-line type
            (``None`` otherwise), the capability routing ``capability_routes`` (the effective setting and source
            of each capability of each route), ``llm_endpoints`` (the endpoints and whitelists the LLM service
            lists, without keys) and ``llm_service`` (whether the service answers, its version, and the state of
            each endpoint)
            dict:``llm_label``(全域 client 算好的顯示標籤,client 為 ``None``
            時為 ``None``)、``llm_client_matches_global``(該 client 是否與全域 * 目前的設定
            一致;無法比對時為 ``None``)、``llm_provider``(全域設定生效的端點 ID;組不出
            清單時退回 .env 的 ``LLM_PROVIDER``)、
            ``anki_connect_url``(後端實際連線的 Anki 端點,供腳本啟動對帳)、
            全域端點為命令列類時的 ``claude_code`` 診斷區塊(其他為 ``None``)、
            能力路由的 ``capability_routes``(每個用途各能力生效的設定與來源)、
            ``llm_endpoints``(LLM 服務列出的端點與白名單,不含金鑰),
            以及 ``llm_service``(服務有沒有回應、它的版本、各端點的狀態)
        """
        llm_client = getattr(app_state, "llm_client", None)
        # model_label 是 BaseLLMClient 的公開標籤屬性。取不到則退回 None(不自行推導,見計畫警告)
        llm_label = getattr(llm_client, "model_label", None)
        capability_routes, global_route = await self._capability_routes()
        global_endpoint_id = global_route["effective"]["provider"] if global_route is not None else None
        # 全域客戶端是啟動時或最後一次改 * 時建立的；之後全域設定的解析結果可能變了（例如啟動時
        # 讀不到 DB 而用了 .env、之後 DB 恢復）。比對兩者的標籤，不一致就明說，不讓標籤與端點互相矛盾
        matches_global = llm_label == global_route["label"] if global_route is not None else None
        if matches_global is False:
            logger.warning(
                "診斷：全域 LLM 客戶端（%s）與全域 * 目前的設定（%s）不一致；寫入一次 * 或重啟後端即可重建",
                llm_label, global_route["label"] if global_route is not None else None,
            )
        # 組不出清單時退回 .env 的 LLM_PROVIDER（llm_client_matches_global 為 None 表示無法比對）
        provider = global_endpoint_id or normalize_provider(settings.LLM_PROVIDER) or None

        # 命令列類的端點才有環境診斷區塊；類型來自 LLM 服務的端點清單（清單不可用時以端點 ID 判斷）
        # Only command-line endpoints have this block; the type comes from the service's endpoint list.
        claude_code: dict[str, Any] | None = None
        if provider and is_cli_provider(provider):
            claude_code = await self._probe_cli(provider, global_route, check_auth)

        return {
            "llm_label": llm_label,
            "llm_client_matches_global": matches_global,
            "llm_provider": provider,
            "anki_connect_url": settings.ANKI_CONNECT_URL,
            "claude_code": claude_code,
            "capability_routes": capability_routes,
            "llm_endpoints": self._llm_endpoints(),
            "llm_service": await self._llm_service(),
        }

    @staticmethod
    async def _capability_routes() -> tuple[dict[str, Any], dict[str, Any] | None]:
        """Return every route's effective setting (same format as ``routes`` of ``GET /api/v1/capability-routes``).

        回傳各用途生效的設定(與 ``GET /api/v1/capability-routes`` 的 ``routes`` 同格式)。

        Returns:
            ``({"routes": [...], "db_unavailable": bool}, llm state of the global *)``. When the list cannot be
            built (an unexpected error, including the global * missing from the list), returns
            ``({"error": "<type>: <message>"}, None)`` and logs the traceback, because the diagnostic endpoint
            must still report while degraded instead of failing entirely because of this block.
            ``({"routes": [...], "db_unavailable": bool}, 全域 * 的 llm 狀態)``。組不出清單時
            (非預期錯誤,含清單裡找不到全域 *)回 ``({"error": "<型別>: <訊息>"}, None)`` 並記下
            traceback——診斷端點要能帶病回報,不因這一塊整個失敗。
        """
        try:
            views, read_ok = await capability_route_service.list_routes()
            routes = [capability_route_service.to_read(view).model_dump() for view in views]
            # 依鍵找全域那一列，不依賴清單順序
            global_route = next(route for route in routes if route["route_key"] == GLOBAL_ROUTE_KEY)
            global_llm = global_route["capabilities"][CAPABILITY_LLM]
        except Exception as error:  # noqa: BLE001 - 診斷端點：其餘區塊照常回報，錯誤寫進回應並記錄
            logger.exception("診斷端點組 capability_routes 失敗")
            return {"error": f"{type(error).__name__}: {error}"}, None
        return {"routes": routes, "db_unavailable": not read_ok}, global_llm

    @staticmethod
    def _llm_endpoints() -> dict[str, Any]:
        """Return the endpoints and whitelists the LLM service lists (without keys), plus the endpoints it skipped.

        回傳 LLM 服務列出的端點與白名單(不含金鑰),以及它因為設定有誤而跳過的端點與原因。

        Returns:
            ``{"available": bool, "error": ..., "endpoints": [...], "skipped": ...}``; endpoints are sorted by
            ID. ``available`` is ``False`` when the list could never be fetched (``endpoints`` is then empty, which
            does not mean there are none), and ``error`` is why the last fetch failed, or ``None``.
            ``{"available": bool, "error": ..., "endpoints": [...], "skipped": ...}``;端點依 ID 排序。清單
            從來沒有抓到過時 ``available`` 為 ``False``(這時 ``endpoints`` 是空的,但不代表沒有端點);
            ``error`` 是最近一次抓取失敗的原因,沒有失敗時為 ``None``。
        """
        return {
            "available": catalog_available(),
            "error": catalog.last_error(),
            "endpoints": [
                {
                    "id": endpoint.id,
                    "type": endpoint.type,
                    "listed": endpoint.listed,
                    "ready": endpoint.ready,
                    "problem": endpoint.problem,
                    "models": [{"name": o.name, "efforts": list(o.efforts)} for o in endpoint.models],
                    "audio_models": [o.name for o in endpoint.audio_models],
                    "audio_transport": endpoint.audio_transport,
                }
                for endpoint in sorted(load_endpoints().values(), key=lambda endpoint: endpoint.id)
            ],
            "skipped": skipped_endpoints(),
        }

    @staticmethod
    async def _llm_service() -> dict[str, Any]:
        """Ask the LLM service for its own status (``GET /v1/status``).

        向 LLM 服務要它自己的狀態(``GET /v1/status``)。

        Returns:
            ``{"url", "reachable": True, "version", "contract_version", "git_sha", "started_at", "app",
            "endpoints"}`` as the service answers; when it does not answer, ``{"url", "reachable": False,
            "error"}``. The key itself is never included.
            服務有回答時是 ``{"url", "reachable": True, "version", "contract_version", "git_sha",
            "started_at", "app", "endpoints"}``;沒有回答時是 ``{"url", "reachable": False, "error"}``。
            不含 key 本身。
        """
        info: dict[str, Any] = {"url": service_api.service_url() or None}
        try:
            body = await service_api.fetch_status()
        except LLMServiceError as error:
            # 診斷端點必須帶病回報：服務停擺正是最需要看這一塊的時候
            # The diagnostic endpoint must still report: a stopped service is when this block matters most.
            info.update(reachable=False, error=f"{error.error_code}: {error.message}"[:500])
            return info
        info["reachable"] = True
        for key in ("version", "contract_version", "git_sha", "started_at", "app", "endpoints"):
            info[key] = body.get(key)
        return info

    @staticmethod
    async def _probe_cli(
        provider: str, global_route: dict[str, Any] | None, check_auth: bool = False
    ) -> dict[str, Any]:
        """Ask the LLM service to check the command-line endpoint of the global setting.

        請 LLM 服務檢查全域設定用的命令列端點(CLI 路徑/版本/認證模式)。

        The tool runs in the service's container, so the probes run there too: the service's trial check
        (``POST /v1/check``) resolves the executable, runs its version command, and for claude-code reads the
        signed-in account's plan. A check that does not pass is reported in ``cli_version_error`` instead of
        raised, because the diagnostic endpoint must still report "what is broken".

        工具在服務的容器裡執行，所以探測也在那邊：服務的試建檢查(``POST /v1/check``)會找出執行檔、執行它的版本
        指令，claude-code 另外讀登入帳號的方案。檢查沒通過時寫進 ``cli_version_error`` 而不拋例外——診斷端點
        必須在環境壞掉時仍能回報「壞在哪」。

        Args:
            provider: the endpoint ID of the global setting
                全域設定的端點 ID
            global_route: the ``llm`` state of the global ``*`` (its ``effective`` model and effort are checked);
                ``None`` when the list could not be built, in which case the ``.env`` model is checked
                全域 ``*`` 的 ``llm`` 狀態(檢查的是它 ``effective`` 的模型與 effort);組不出清單時為
                ``None``,這時檢查 ``.env`` 的模型
            check_auth: if ``True``, the service also sends one minimal real request (uses quota)
                ``True`` 時服務另外送一個最小的真實請求(會花額度)

        Returns:
            a dict with ``client_initialized`` (whether the service's check passed) / ``cli_path`` /
            ``cli_version`` (or ``cli_version_error``) / ``effort`` / ``oauth_token_configured`` (bool, never
            the token value) / ``oauth_token_format_ok`` and ``oauth_token_format_error`` / ``auth_check`` /
            ``account``; the fields the service does not report for an endpoint type stay ``None``
            dict:``client_initialized``(服務的檢查有沒有通過)/ ``cli_path`` / ``cli_version``
            (或 ``cli_version_error``)/ ``effort`` / ``oauth_token_configured``(bool,不含 token 值)/
            ``oauth_token_format_ok`` 與 ``oauth_token_format_error`` / ``auth_check`` / ``account``;
            服務對某種端點類型沒有回報的欄位維持 ``None``
        """
        effective = (global_route or {}).get("effective") or {}
        model = effective.get("model") or (settings.LLM_MODEL_NAME or "").strip()
        effort = effective.get("effort")
        # effective 的 effort 是實際會生效的值(.env 那一層已經換成服務公布的預設)。是 None 時:DB 層表示
        # 「不帶 effort」,要明說;.env 那一層(或組不出清單)表示查不到預設,交給服務決定
        # The effort here is the one in effect. When it is None: a DB layer means "no effort" and says so;
        # on the .env layer the default is unknown and the service decides.
        from_db = global_route is not None and global_route.get("source") != "env"
        info: dict[str, Any] = {
            "client_initialized": False,
            "cli_path": None,
            "cli_version": None,
            "effort": effort,
            "oauth_token_configured": None,
            "oauth_token_format_ok": None,
            "oauth_token_format_error": None,
            "auth_check": {"status": "skipped", "detail": "未要求(check_auth=false)"},
            "account": {"status": "unknown", "detail": "LLM 服務沒有回報"},
        }
        try:
            body = await service_api.check(
                endpoint=provider,
                model=model,
                effort=effort,
                omit_effort=from_db and effort is None,
                probe="auth" if check_auth else "config",
            )
        except LLMServiceError as error:
            reason = f"LLM 服務的試建檢查沒有通過：{error.message}"[:300]
            info["cli_version_error"] = reason
            if check_auth:
                info["auth_check"] = {"status": "failed", "detail": reason}
            return info

        info["client_initialized"] = True
        info["effort"] = body.get("effort")
        detail = body.get("detail")
        for key in _CLI_DETAIL_FIELDS:
            if isinstance(detail, dict) and detail.get(key) is not None:
                info[key] = detail[key]
        if not info["cli_version"] and "cli_version_error" not in info:
            endpoint = get_endpoint(provider)
            info["cli_version_error"] = (
                f"LLM 服務沒有回報 CLI 版本（端點 '{provider}' 的類型是 "
                f"{endpoint.type if endpoint is not None else '未知'}）"
            )
        return info
