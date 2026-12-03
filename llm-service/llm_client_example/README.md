# LLM 服務的呼叫端範例

給要接 LLM 服務的應用參考。這個資料夾不 import 服務的任何程式，只經 HTTP 呼叫它；契約的說明在 `../llm_service/docs/design/api_reference.md`。

| 檔案 | 內容 |
|---|---|
| `example_app/llm.py` | 一個只依賴 `httpx` 的非同步客戶端，涵蓋契約的每個端點。**直接複製到你的專案裡用**，不是套件 |
| `tests/fake_llm_service.py` | 照契約回應的假服務（`httpx.MockTransport`）。複製到你的測試旁邊，你的單元測試就不需要一個真的服務 |
| `tests/test_llm.py` | 範例客戶端對著假服務的測試；也示範呼叫端的測試可以怎麼寫 |

## 跑測試

安裝依賴：

```bash
pip install -r requirements.txt
```

執行：

```bash
python -m pytest -q
```

測試不會連到任何服務，也不會呼叫任何模型。

## 最短的用法

```python
import asyncio

from example_app.llm import LLMService, LLMServiceRequestError

llm = LLMService("http://llm-service:8100", "你的 API key")

SCHEMA = {"type": "object", "properties": {"word": {"type": "string"}}, "required": ["word"]}


async def main() -> None:
    await llm.endpoints()  # 抓一次端點清單：之後的讀取逾時就會照各端點的上限設定
    try:
        result = await llm.structured("你是日語教師。", "給我一個動詞。", SCHEMA, endpoint="claude-code", model="opus")
    except LLMServiceRequestError as error:
        print(error.error_code, error.message)
        return
    print(result.parsed_data, result.model_label)


asyncio.run(main())
```

## 接這個服務要注意的事

**1. 讀取逾時要夠長。** 生成是同步的：連線開著等到結果回來。HTTP 類的端點最久約 300 秒，命令列類的可以到 1810 秒以上，端點忙的時候還要排隊。讀取逾時請設成 `GET /v1/endpoints` 的 `max_duration_seconds` 再加餘裕（範例加 120 秒）。用 HTTP 客戶端預設的 5 秒或 30 秒，大部分的生成都會被你自己切斷。連線逾時則可以很短。

**2. 只有「沒送到」才重送。** 連線被拒、連線階段逾時：請求一定沒到服務，可以重送。送出之後才逾時、或連線中途斷掉：服務可能還在生成，重送會讓同一個請求跑兩次、多花一次額度。服務回了錯誤也不要在 HTTP 這一層立刻重送，照錯誤的 `retryable` 由上層決定。

**3. 錯誤看 `error_code`、`kind` 與 `retryable`，訊息原樣顯示。** 每一種錯誤的 body 都是同一個形狀。常用的判斷：

| 情況 | 怎麼認 | 建議的處理 |
|---|---|---|
| 額度用完或被限速 | `kind` 是 `quota` 或 `rate_limited` | 暫停一段時間再繼續 |
| 模型拒答、輸出不能用 | `error_code` 是 `LLM_REFUSAL` 或 `LLM_RETRY_EXHAUSTED`（`kind` 為 `null`） | 這一筆記成跳過，繼續下一筆；同樣的輸入再送多半還是失敗 |
| 設定有誤 | `kind` 是 `config` | 停下來讓人處理：金鑰、白名單、模型名 |
| 其他暫時性的失敗 | `retryable` 是 `true` | 之後再試 |

**4. 記錄模型時用回應裡的 `model_label`。** 不要用你送出去的端點與模型自己拼：預設模型可能被別人改過，effort 也可能是服務補上的預設值。回應裡的 `endpoint`、`model`、`effort`、`model_label` 一定是實際用的值。

**5. `parsed_data` 要自己再驗證一次。** 服務確認的是「回來的是合法的 JSON 物件」，命令列類的端點另外會對照 schema 複核；其他類型不會。用 Pydantic 之類的工具驗證，不要直接信任欄位都在。

**6. 不是每個端點都能做每件事。** `supports_effort` 是 `false` 的端點不要帶 `effort`；`supports_text` 是 `false` 的端點不能用 `POST /v1/text`；`audio_models` 是空的端點不能聽音檔。這些都在 `GET /v1/endpoints` 的回答裡，選單請照它產生。

**7. 沒辦法讓連線開幾分鐘時用非同步模式。** 瀏覽器、或中間有會切斷長請求的代理：請求帶 `"mode": "async"`，立刻拿到 202，再用 `GET /v1/requests/{request_id}?wait=30` 查結果。`request_id` 請自己產生（UUID）：同一個 ID 不會被跑兩次，所以送出之後連線斷了可以放心用同一個 ID 再送。結果只在記憶體保留一段時間，服務重啟會遺失，查到 404 時重新送出即可。

**8. `request_id` 讓兩邊的 log 對得起來。** 每個生成請求都帶一個，出問題時用它在服務的 log 找同一個請求。錯誤回應的請求 ID 在 `X-Request-ID` 標頭裡。

**9. API key 不要寫進程式或版控。** 每個應用一把 key，由服務的管理者設定它可以用哪些端點。這把 key 能花訂閱額度，請和其他機密一樣保管。

## 假服務怎麼用

```python
import httpx

from example_app.llm import LLMService
from tests.fake_llm_service import FakeLLMService

service = FakeLLMService()
llm = LLMService("http://llm-service.test", "any-key", transport=httpx.MockTransport(service))

service.parsed_data = {"word": "食べる"}                      # 結構化生成要回什麼
service.fail_next("/v1/structured", 502, "LLM_QUOTA",        # 下一個請求回錯誤
                  "額度用完", kind="quota", retryable=False)
service.queue("/v1/structured", httpx.ConnectError("refused"))  # 或拋傳輸層的例外
```

`service.requests` 是收到的每個請求，`service.bodies(path)` 是打到某個路徑的 JSON body，可以用來確認你的程式送出了什麼。
