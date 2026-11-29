"""網頁送出的具名動作參數與後端模型的契約（card_face_deep_links 計畫書 D7 的做法）。

The web's named-action requests against the backend's parameter models: the frontend checks that its
parameter builders produce exactly ``shared/web_action_requests.json``, and this test checks that every
request there fits the handler's ``ACTION_PARAMS`` (``extra="forbid"``, so an extra key fails), sends the
``WEB_REQUIRED_PARAMS`` and uses an action offered to the web.

前端的 ``src/lib/actionContract.test.ts`` 讀同一份檔案。
"""

import json
from pathlib import Path

import pytest

from app.services.note_service import web_action_schemas
from app.services.task_handlers.registry import handler_registry

CONTRACT = json.loads(
    (Path(__file__).resolve().parents[2] / "shared" / "web_action_requests.json").read_text("utf-8")
)["requests"]


@pytest.mark.parametrize("name", sorted(CONTRACT))
def test_web_request_fits_the_action_model(name):
    request = CONTRACT[name]
    handler = handler_registry.get_handler(request["handler"])
    action, params = request["action"], request["params"]
    assert action in web_action_schemas(handler), f"{action} 沒有開放給網頁"
    handler.parse_action({**params, "action": action})
    missing = [param for param in handler.WEB_REQUIRED_PARAMS.get(action, ()) if params.get(param) is None]
    assert not missing, f"網頁一定要帶 {missing}"
