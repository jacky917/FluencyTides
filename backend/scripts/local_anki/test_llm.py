"""LLM 連線診斷腳本：經由 LLM 服務，驗證本機 .env 那一層的端點與模型身分。

LLM connectivity diagnostic script: through the LLM service, verify the endpoint and model identity of this
machine's ``.env`` layer by sending one probe request.

這支腳本會真的呼叫一次模型（會花額度）。金鑰與網址都在 LLM 服務那邊；本機 ``.env`` 只需要
``LLM_SERVICE_URL``、``LLM_SERVICE_API_KEY``、``LLM_PROVIDER``（端點 ID）與 ``LLM_MODEL_NAME``。
This script really calls the model once (it uses quota). The keys and URLs live in the LLM service.
"""

import asyncio
import sys
from pathlib import Path

# 強制指向 backend 資料夾以正確解析模組
_backend_dir = Path(__file__).resolve().parents[2]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))
import scripts.common.env  # noqa

from app.core.config import settings
from app.core.exceptions import LLMServiceError
from scripts.common.llm_client import create_script_llm_client

# 模型自述身分的格式 / The shape of the model's self-reported identity
_IDENTITY_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "company": {"type": "string", "description": "開發這個模型的公司"},
        "model_family": {"type": "string", "description": "具體的模型家族與版本"},
        "matches_request": {"type": "boolean", "description": "請求的模型名與真實身分是否相符"},
        "note": {"type": "string", "description": "不相符時的說明；相符時為空字串"},
    },
    "required": ["company", "model_family", "matches_request", "note"],
}


async def main() -> None:
    """腳本進入點：發送診斷提示詞並印出 LLM 的自我身分回覆。

    Script entry point: send a diagnostic prompt and print the LLM's self-reported identity to detect
    proxy/model mismatches.
    """
    print(f"LLM_SERVICE_URL: {settings.LLM_SERVICE_URL or '(未設定)'}")
    print(f"LLM_PROVIDER   : {settings.LLM_PROVIDER}")
    print(f"LLM_MODEL_NAME : {settings.LLM_MODEL_NAME}")

    try:
        client = await create_script_llm_client()
    except LLMServiceError as error:
        print(f"\n[FAILED]: {error.message}")
        return
    print(f"模型標籤       : {client.model_label}")
    print("Sending test request to LLM...")

    system_prompt = "請以系統診斷工具的身分回答，只根據你的內部知識說明你真正的身分。"
    user_prompt = (
        f"我經由端點「{settings.LLM_PROVIDER}」請求的模型名稱 (Model Name) 是：{settings.LLM_MODEL_NAME}\n\n"
        "請告訴我你「真正」的身分：\n"
        "1. 你是由哪家公司開發的？\n"
        "2. 你的具體模型家族與版本是什麼？(例如 GPT-4o, Claude 3.5 Sonnet, Gemini 1.5 Pro 等)\n"
        "3. 如果我請求的模型與你的真實身分不符，請說明你可能被 API 代理 (Proxy) 替換了。"
    )
    try:
        result = await client.generate_structured_data(system_prompt, user_prompt, _IDENTITY_SCHEMA)
    except LLMServiceError as error:
        print(f"\n[FAILED]: {error.error_code}: {error.message}")
        return

    print("\n[SUCCESS]")
    print("-" * 30)
    print(f"服務實際用的模型: {result.model_name}")
    for key, value in result.parsed_data.items():
        print(f"{key}: {value}")
    print("-" * 30)


if __name__ == "__main__":
    asyncio.run(main())
