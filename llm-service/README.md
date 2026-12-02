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

## 部署

映像與容器的名字：

| 項目 | 名字 |
|---|---|
| 映像 | `ghcr.io/jacky917/fluencytides-llm-service` |
| 容器、compose 專案、Portainer stack | `fluencytides-llm-service` |
| Docker 網路內的位址 | `http://llm-service:8100`（`fluencytides_net` 上的別名） |
| 主機上的設定與資料 | `/DATA/AppData/LLMService/`（`.env`、`logs/`、`state/`） |

服務不開埠到主機，也不經外網對外。

用 repo 根目錄的腳本從開發機部署到正式機（在正式機上建映像，不經 CI）：

```bash
./deploy_remote.sh llm-service
```

退回上一版：

```bash
./deploy_remote.sh rollback llm-service
```

主機上第一次部署之前要先建好 `.env` 與兩個目錄，指令見 `docs/wip/llm_service_extraction_FEAT_2026-12-01.md` §6.1。
