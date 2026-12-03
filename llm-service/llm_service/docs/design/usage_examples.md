# LLM 服務調用範例

每個端點一個可以直接執行的例子。欄位的完整說明在 [`api_reference.md`](api_reference.md)；想要一個現成的 Python 客戶端，看 [`../../../llm_client_example/`](../../../llm_client_example/README.md)。

**會呼叫模型的例子都標了「會花額度」**，其他的可以放心執行。

## 0. 準備

下面的例子假設服務在本機的 8100 埠，並把位址與 key 放在環境變數裡。

設定位址（容器之間是 `http://llm-service:8100`）：

```bash
export LLM_SERVICE_URL=http://127.0.0.1:8100
```

設定你這個應用的 API key（服務 `.env` 的 `LLMSVC_API_KEYS__<應用>__KEY`）：

```bash
export LLM_SERVICE_API_KEY=你的key
```

## 1. 確認服務活著

不用 key：

```bash
curl -s "$LLM_SERVICE_URL/health"
```

回應：

```json
{ "status": "ok", "service": "llm-service", "version": "1.0.0", "contract_version": "1.0", "git_sha": "9363edf…" }
```

## 2. 看有哪些端點與模型可以用

```bash
curl -s "$LLM_SERVICE_URL/v1/endpoints" -H "Authorization: Bearer $LLM_SERVICE_API_KEY"
```

每個端點要看的欄位：

| 欄位 | 用途 |
|---|---|
| `id`、`models` | 請求裡的 `endpoint` 與 `model` 填這些值 |
| `supports_effort`、`models[].efforts` | 這個模型能不能帶 `effort`、可以帶哪幾個 |
| `supports_text` | 能不能用 `POST /v1/text` |
| `audio_models` | 能聽音檔的模型；空的表示這個端點不能聽音檔 |
| `max_duration_seconds` | 你的讀取逾時要設成它再加餘裕 |
| `ready`、`problem` | 這個端點現在能不能用，不能的話為什麼 |

## 3. 確認某個組合能不能用（不呼叫模型）

存設定之前先問一次：

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/check" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  -d '{"endpoint": "claude-code", "model": "opus", "effort": "high"}'
```

能用時回 200 與這個組合的標籤；不能用時回 502 `LLM_CONFIG`，`message` 說明原因。

## 4. 結構化 JSON 生成（會花額度）

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/structured" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  --max-time 1950 \
  -d '{
    "endpoint": "claude-code",
    "model": "opus",
    "effort": "high",
    "system_prompt": "你是一位日語教師。",
    "user_prompt": "給我一個表示「吃」的動詞。",
    "response_schema": {
      "type": "object",
      "properties": { "word": { "type": "string" }, "reading": { "type": "string" } },
      "required": ["word", "reading"]
    },
    "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
    "metadata": { "feature": "demo" }
  }'
```

`--max-time 1950` 是這個端點的 `max_duration_seconds`（1810）加上排隊的餘裕。

回應：

```json
{
  "request_id": "5b0c5a0e-0d1c-4f0a-9a43-1f0e8a6f0c11",
  "parsed_data": { "word": "食べる", "reading": "たべる" },
  "raw_content": "{\"word\": \"食べる\", \"reading\": \"たべる\"}",
  "model_label": "(claude-code)opus@high",
  "endpoint": "claude-code",
  "model": "opus",
  "effort": "high",
  "resolved_from": "request",
  "attempt_count": 1,
  "duration_ms": 35120
}
```

## 5. 純文字生成（會花額度）

只有 `supports_text` 為 `true` 的端點可以用：

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/text" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  --max-time 420 \
  -d '{
    "endpoint": "anthropic",
    "model": "claude-opus-5-5",
    "effort": "medium",
    "system_prompt": "你是一位日語教師。",
    "user_prompt": "用一句話解釋「は」和「が」的差別。"
  }'
```

回應的 `text` 就是模型的原文。

## 6. 帶音檔的生成（會花額度）

multipart 的兩個部分：`request` 是 JSON 字串，`audio` 是音檔（OGG、WAV 或 MP3）：

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/audio/structured" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" \
  --max-time 300 \
  --form-string 'request={"endpoint": "audio", "model": "gemini-3.5-flash", "system_prompt": "請評分這段日語發音。", "response_schema": {"type": "object", "properties": {"score": {"type": "integer"}, "feedback": {"type": "string"}}, "required": ["score", "feedback"]}}' \
  -F "audio=@recording.ogg;type=audio/ogg"
```

## 7. 預設模型：設一次，之後的請求不用再帶模型

看目前的預設：

```bash
curl -s "$LLM_SERVICE_URL/v1/defaults" -H "Authorization: Bearer $LLM_SERVICE_API_KEY"
```

設定這把 key 自己的文字生成預設：

```bash
curl -s -X PUT "$LLM_SERVICE_URL/v1/defaults/text" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  -d '{"endpoint": "claude-code", "model": "opus", "effort": "high"}'
```

之後的生成請求可以只帶提示詞（會花額度）：

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/text" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  --max-time 1950 \
  -d '{"user_prompt": "說一句早安。"}'
```

回應的 `resolved_from` 會是 `app_default`，`endpoint`、`model`、`effort`、`model_label` 是實際用的值。

拿掉這把 key 自己的預設（回到整個服務共用的預設）：

```bash
curl -s -X DELETE "$LLM_SERVICE_URL/v1/defaults/text" -H "Authorization: Bearer $LLM_SERVICE_API_KEY"
```

設定整個服務共用的預設（這把 key 要有管理權限）：

```bash
curl -s -X PUT "$LLM_SERVICE_URL/v1/defaults/text?scope=service" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  -d '{"endpoint": "claude-code", "model": "opus", "effort": "high"}'
```

## 8. 非同步模式：不用讓連線開著等

送出（會花額度）。帶 `"mode": "async"`，`request_id` 自己產生：

```bash
curl -s -X POST "$LLM_SERVICE_URL/v1/structured" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY" -H "Content-Type: application/json" \
  -d '{
    "mode": "async",
    "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10",
    "endpoint": "claude-code", "model": "opus", "effort": "high",
    "system_prompt": "你是一位日語教師。",
    "user_prompt": "給我一個表示「吃」的動詞。",
    "response_schema": { "type": "object", "properties": { "word": { "type": "string" } }, "required": ["word"] }
  }'
```

立刻得到 202：

```json
{ "request_id": "0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10", "status": "running", "status_url": "/v1/requests/0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10" }
```

查結果。`wait=30` 讓服務最多等 30 秒，請求一結束就回答：

```bash
curl -s "$LLM_SERVICE_URL/v1/requests/0a6d1f3e-7c2b-4e55-9d0a-3f1b7a2c9e10?wait=30" \
  -H "Authorization: Bearer $LLM_SERVICE_API_KEY"
```

`status` 還是 `running` 就再查一次；`done` 時 `result` 是同步模式會回的 body；`failed` 時 `error` 是同步模式會回的錯誤 body。

送出之後沒有收到 202（連線斷了）時，用**同一個** `request_id` 再送一次：服務不會跑第二次，只會回那一次目前的狀態。

## 9. 看服務與各端點的狀態

```bash
curl -s "$LLM_SERVICE_URL/v1/status" -H "Authorization: Bearer $LLM_SERVICE_API_KEY"
```

每個端點有正在執行與排隊中的請求數、最近一次成功與失敗的時間。

## 10. 錯誤長什麼樣

每一種錯誤的 body 都是同一個形狀，狀態碼只是輔助：

```json
{
  "error_code": "LLM_QUOTA",
  "message": "LLM API 額度或速率限制（Quota）: HTTP 429: …",
  "kind": "quota",
  "retryable": false,
  "details": null
}
```

請求 ID 在回應的 `X-Request-ID` 標頭。怎麼依 `kind` 與 `error_code` 決定下一步，見 [`../../../llm_client_example/README.md`](../../../llm_client_example/README.md) 的第 3 點與 `api_reference.md` §5。

## 11. 用 Python

`llm_client_example/example_app/llm.py` 是一個只依賴 `httpx` 的客戶端，把上面這些都包好了（讀取逾時、只重送沒送到的請求、把錯誤還原成例外）。複製到你的專案裡：

```python
from example_app.llm import LLMService, LLMServiceRequestError

llm = LLMService("http://llm-service:8100", "你的 API key")

await llm.endpoints()
result = await llm.structured("你是日語教師。", "給我一個動詞。", schema, endpoint="claude-code", model="opus")
print(result.parsed_data, result.model_label)
```
