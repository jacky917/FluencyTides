# LLM 服務

把「一個已經選好的端點＋模型＋effort，要它生成」這件事做成獨立的 HTTP 服務，讓 FluencyTides 後端與其他應用共用同一組模型商客戶端、金鑰與命令列工具。

設計與遷移的經過見 `docs/wip/llm_service_extraction_FEAT_2026-12-01.md`。

## 子專案

| 資料夾 | 內容 | 狀態 |
|---|---|---|
| `llm_service/` | 服務本體（FastAPI） | 開發中 |
| `llm_client_example/` | 呼叫端範例與照契約回應的假服務 | 還沒開始 |

兩個子專案互不 import，只經 HTTP 往來。這個資料夾也不 import `backend/` 的任何東西，之後可以整個搬到獨立的 repo。

## 契約

| 文件 | 內容 |
|---|---|
| `llm_service/docs/design/api_reference.md` | 給呼叫端看的契約說明 |
| `llm_service/docs/design/openapi.json` | 機器可讀的規格，由程式匯出 |

## 開發

在 `llm_service/` 底下操作。

安裝依賴：

```bash
pip install -r requirements.lock ruff==0.15.16
```

準備設定：

```bash
cp .env.example .env
```

啟動（只能用一個 worker）：

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8100
```

跑檢查與測試。測試不會呼叫任何模型商：

```bash
ruff check app scripts tests
```

```bash
python -m pytest tests -q
```

改了路由或 `app/schemas.py` 之後，重新匯出 `openapi.json`（沒有匯出的話測試會失敗）：

```bash
python scripts/export_openapi.py
```
