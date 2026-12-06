# LLM 服務

把「一個已經選好的端點＋模型＋effort，要它生成」這件事做成獨立的 HTTP 服務，讓 FluencyTides 後端與其他應用共用同一組模型商客戶端、金鑰與命令列工具。

設計與遷移的經過見 `docs/wip/llm_service_extraction_FEAT_2026-12-01.md`。

## 子專案

| 資料夾 | 內容 | 狀態 |
|---|---|---|
| `llm_service/` | 服務本體（FastAPI） | FluencyTides 後端已經改成全部經由它呼叫模型 |
| `llm_client_example/` | 呼叫端範例與照契約回應的假服務 | 可以直接複製去用 |

兩個子專案互不 import，只經 HTTP 往來。這個資料夾也不 import `backend/` 的任何東西，之後可以整個搬到獨立的 repo。

## 契約

| 文件 | 內容 |
|---|---|
| `llm_service/docs/design/api_reference.md` | 給呼叫端看的契約說明 |
| `llm_service/docs/design/openapi.json` | 機器可讀的規格，由程式匯出 |
| `llm_service/docs/design/usage_examples.md` | 每個端點一個可以直接執行的例子 |
| `llm_client_example/README.md` | 接這個服務要注意的事，以及範例客戶端與假服務怎麼用 |

## 支援的端點類型

| 類型 | 是什麼 | 結構化 JSON | 純文字 | 聽音檔 | effort |
|---|---|---|---|---|---|
| `openai` | OpenAI 相容的 API（中轉站、Google 的相容端點） | 有 | 有 | 有 | 沒有 |
| `openai-native` | OpenAI 官方 API | 有 | 有 | 有 | 有 |
| `gemini-native` | Google 的 Gemini 原生 API | 有 | 有 | 有 | 沒有 |
| `anthropic` | Anthropic API | 有 | 有 | 沒有 | 有 |
| `claude-code` | Claude Code 命令列（訂閱帳號） | 有 | 還沒有 | 沒有 | 有 |
| `antigravity` | Antigravity 命令列（訂閱帳號） | 有 | 還沒有 | 沒有 | 有 |

`openai-native` 是新寫的，還沒有對真的 API 呼叫過（`anthropic` 在 2026-12-03 實測過）；命令列類的純文字輸出還沒有驗證過，所以不開放。

兩個命令列都裝在服務的映像裡。`claude-code` 用 `.env` 裡的 token 認證；`antigravity` 要在每台主機的容器裡用 Google 帳號登入一次，憑證存在掛出去的 `state/` 目錄。步驟見 `docs/wip/llm_service_extraction_FEAT_2026-12-01.md` §14.6。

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

呼叫端範例在 `llm_client_example/` 底下，有自己的測試（`pip install -r requirements.txt` 之後執行 `python -m pytest -q`）。

服務本體的檢查與測試。測試不會呼叫任何模型商：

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
| 區網位址 | `http://192.168.50.172:8100`（只綁 .172 的區網位址，給 192.168.50.* 的其他應用；每個應用用自己的 API key，以 `Authorization: Bearer` 帶） |
| 主機上的設定與資料 | `/DATA/AppData/FluencyTides/llm-service/`（`.env`、`logs/`、`state/`；放在 Portainer 有掛的 `/DATA/AppData/FluencyTides` 底下） |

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
