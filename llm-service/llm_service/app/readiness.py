"""Static checks of an endpoint: can a request to it work at all, without calling any provider.

端點的靜態檢查：不呼叫任何模型商，先確認對它的請求有沒有可能成功。
"""

from app.endpoints import EFFORT_VALUES, Endpoint
from app.traits import default_effort, default_effort_setting, traits_of


def endpoint_problem(endpoint: Endpoint) -> str | None:
    """Return why requests to this endpoint cannot work as configured.

    回傳照目前的設定，對這個端點的請求為什麼不會成功。

    Nothing is sent to a provider and no quota is used.

    不會送任何東西給模型商，也不花額度。

    Args:
        endpoint: the endpoint
            端點

    Returns:
        the reason; ``None`` when no problem was found
        原因；沒有發現問題時為 ``None``
    """
    setting = default_effort_setting(endpoint)
    if traits_of(endpoint).supports_effort and setting is not None and default_effort(endpoint) is None:
        allowed = ", ".join(sorted(EFFORT_VALUES.get(endpoint.type, frozenset())))
        return f"{setting} 的值不是這個端點接受的 effort（可用：{allowed}）。"
    return None
