# FluencyTides

FluencyTides 是一套**個人語言學習自動化系統**，把「LLM 內容生成 → Anki 間隔重複記憶 → 語音影子跟讀評測」串成一個閉環。系統以 **FastAPI** 為中樞，單一進程同時服務三類客戶端：

- **React Web 前端**：卡片生成、知識圖譜視覺化與卡片管理。
- **Telegram Bot**：文字即刻生卡、Deep Link 跳轉、語音影子跟讀 AI 評分。
- **CLI 維運腳本**：JSON 批次匯入、LLM 批次生成、Deep Link 批次更新。

> 本 README 描述的是**當前實際代碼狀態**（FastAPI 專案）。若在舊版文檔或歷史記錄中看到 Flask / Redis / PostgreSQL 等描述，均為早期規劃殘留、從未實作，請以本文與 `docs/` 下的審查文檔為準。

---

## 核心功能

| 功能 | 說明 | 主要入口 |
|---|---|---|
| **建立 Anki 卡片** | 每種卡片的欄位與建法由後端的 creator 宣告：填表的卡片直接經 AnkiConnect 寫入本地 Anki；三語對話卡、外語糾錯走預覽流程，先由 LLM 在背景生成草稿，預覽、勾選後再建立。本機批次腳本 `import_cards_with_llm.py` 目前無法執行（`docs/wip/backlog.md` H1） | 網頁「Cards」頁的建卡畫面（`POST /api/v1/handlers/{handler_name}/notes`；預覽流程先 `POST /api/v1/handlers/{handler_name}/drafts` 生成草稿；網址裡的名稱是 creator 名，目前與 handler 同名）、Telegram `/newcard` |
| **知識圖譜** | LLM 生卡時同步輸出 `Graph_Relations` 關聯，寫入 MySQL 語料庫的 `rel_links`；前端以 react-force-graph-2d 力導向圖呈現，支援連線建立/刪除關聯與卡片詳情編輯 | `GET /api/v1/relations/graph`、前端 `KnowledgeGraph.tsx` |
| **Telegram 語音影子跟讀評測** | 卡片內嵌 Deep Link（`rec_` 前綴），使用者錄音後依能力路由建立的評分器評分（模型直接聽音檔、Whisper 轉文字後逐字比對、或 Whisper＋文字 LLM；三語卡與對話卡可設不同策略），結果寫回 Anki 卡片的 Recordings 欄位 | `bot/handlers/voice.py`（依筆記類型找 handler，讀它的 `RECORDING_EVAL`）→ `audio_evaluator/factory.py` |
| **依用途選工具（能力路由）** | 每個用途（自他動詞子卡、讀音判斷、錄音評分…）可各自指定文字 LLM（端點、模型、思考深度）、錄音評分策略、聽音檔的模型與語音轉文字，存在資料庫、重啟後仍在；文字 LLM 與聽音檔的模型，選項來自 LLM 服務（`llm-service/`）的白名單（多家中轉站、Google 原生、claude-code / antigravity CLI），語音轉文字的選項來自後端 `.env` 的 `STT_MODELS`，沒設定時依序看：用途自己的設定 → 它的全域（文字用途看 `*`、錄音評分看 `*voice`）→ `.env`；全域可打開「全局生效」，讓那一邊的用途都改用全域。設定方式見 `backend/.env.example` 第 1、10、12、13 區與 `llm-service/llm_service/.env.example` | Telegram `/setconfig`（管理員）、網頁「Tool Settings」、`/api/v1/capability-routes` |

輔助能力：MinIO 媒體存儲（`/api/v1/storage`，尚未接入生卡流程）、FFmpeg 音檔拼接（已實作但尚未接線）。卡面的「AI 語音」按鈕透過 VoicePeakService 合成日文語音。

---

## 技術棧

### 後端（Python 3.13，`backend/requirements.txt` 宣告直接依賴、`backend/requirements.lock` 鎖定精確版本）

| 類別 | 套件 | 用途 |
|---|---|---|
| Web 框架 | fastapi、uvicorn[standard]、python-multipart | API 中樞、ASGI 伺服器、檔案上傳 |
| 驗證/設定 | pydantic v2、pydantic-settings、python-dotenv | Pydantic v2 合約、`.env` 集中設定 |
| 資料庫 | sqlalchemy[asyncio]（含 greenlet）、sqlmodel、aiomysql、aiosqlite | SQLAlchemy 2.0 async ORM、MySQL 驅動（aiosqlite 只給測試模擬語料庫） |
| AI 整合 | httpx、openai、jinja2 | AnkiConnect 客戶端、呼叫 LLM 服務、自架 Whisper（OpenAI 相容 API）、Prompt 模板。模型商的 SDK（google-genai 等）在 `llm-service/` |
| 外部服務 | minio、aiogram（3.4+） | 媒體存儲、Telegram Bot（純 aiogram 3） |

資料庫只有 **MySQL 語料庫**（`mysql+aiomysql`）：卡片關聯、劇情流程圖、能力路由設定與建卡語料都在這裡。早期的 SQLite（`docs/adr/003-sqlmodel-orm-foundation.md`）已在 2026-11-22 停用。

### 前端（`frontend/package.json`）

| 類別 | 套件 | 用途 |
|---|---|---|
| 核心框架 | react / react-dom 18.3.1 | SPA（注意：實際為 React 18，非 19） |
| 建置 | vite 6、typescript 5.6（strict） | 開發伺服器 + 建置，`/api` 代理至 `127.0.0.1:8000` |
| 樣式 | tailwindcss v4 + @tailwindcss/vite | `index.css` 以 `@theme inline` 映射 shadcn 風格 HSL 變數 |
| 資料層 | @tanstack/react-query v5、axios | 伺服器狀態管理、單一 axios instance |
| 路由 | react-router-dom v6 | Dashboard / Cards / Knowledge Graph / Story Flowchart / Tool Settings / Preferences；不存在的網址回到首頁 |
| 視覺化 / UI | react-force-graph-2d、lucide-react、sonner、@radix-ui、cva、clsx、tailwind-merge | 知識圖譜力導向圖、手動拷貝的 shadcn/ui 元件體系 |

### 基礎設施

- **卡片後端**：AnkiConnect v6 JSON-RPC（httpx 連線池，支援 Cloudflare Access header）。
- **對象存儲**：MinIO。
- **CI/CD**：GitHub Actions（ruff + pytest + 前端建置）→ GHCR（amd64 + arm64 多架構）→ Cloudflare Access → Portainer Git stack webhook 自動重新部署；部署失敗會讓 CI 變紅。正式站的部署與日常操作（改 `.env`、手動重新部署、回滾、換網域）見 [`docs/wip/portainer_gitops_deploy_FEAT_2026-10-20.md`](docs/wip/portainer_gitops_deploy_FEAT_2026-10-20.md)。不經 CI、從開發機經 SSH 直接部署（可部署未合併的分支、有回滾點）見 [`docs/archive/ssh_manual_deploy_FEAT_2026-10-20.md`](docs/archive/ssh_manual_deploy_FEAT_2026-10-20.md)。
- **容器**：後端 `python:3.13-slim`（非 root apiuser）；LLM 服務 `python:3.13-slim` 加 Claude Code CLI（不對主機開埠，只在 Docker 網路內以 `http://llm-service:8100` 使用）；前端 `node:20-alpine` 建置 + `nginx:alpine`（SPA try_files + `/api/` 反代後端）。

---

## 系統架構

整體為 **Controller → Service → Infrastructure** 三層架構，Web API 與 Telegram Bot **共用同一層 Service**（依賴注入分兩套：Web 端 `core/dependencies.py` 的 `Depends()` 鏈，Bot 端 `bot/dependencies.py` 的 middleware）。

```
React SPA ─┐                      ┌─ AnkiConnect (本地 Anki)
           ├─ nginx ─┐            ├─ LLM 服務（llm-service/）─ Gemini / OpenAI 相容 LLM、Claude Code / Antigravity CLI
Telegram ──┤         ├─ FastAPI ──┤─ MinIO
CLI 腳本 ──┘  (寄生 Bot 於同進程)  ├─ MySQL 語料庫（rel_links、劇情、cfg_capability_routes）
                                  ├─ 自架 Whisper（語音轉文字）
                                  └─ Telegram Bot API
```

所有對模型的呼叫（文字生成、聽音檔評分）都經由 **LLM 服務**：它是 repo 裡另一個獨立的 FastAPI 服務（自己一個容器，不 import `backend/`），握有模型商的金鑰、SDK 與命令列工具，後端與其他應用只經 HTTP 呼叫它。契約見 [`llm-service/llm_service/docs/design/api_reference.md`](llm-service/llm_service/docs/design/api_reference.md)。

單一 FastAPI 進程承載 Web API 與 Telegram Bot（「寄生」架構）：`backend/app/main.py` 的 lifespan 依 `TG_WEBHOOK_DOMAIN` 是否設定，選擇 Webhook 模式或 Long Polling 模式。詳細分層、請求生命週期與外部整合見 [`docs/02_Backend_Architecture.md`](docs/02_Backend_Architecture.md)。

---

## 目錄結構

```
FluencyTides/
├── README.md                       # 本檔
├── .github/workflows/main.yml      # CI/CD：paths-filter → lint/test/build → GHCR → Portainer stack webhook
├── docs/                           # 專案設計文檔與 ADR（見下方文檔索引）
│   ├── 01_Architecture_and_Structure.md
│   ├── 02_Project_Roadmap_and_Progress.md
│   ├── 03_Acceptance_Criteria.md
│   ├── 04_Telegram_Integration_Guide.md
│   ├── adr/                        # ADR 001-004
│   └── new/                        # 全項目審查產出（權威現狀參考）
├── llm-service/                    # LLM 服務：模型商的客戶端、金鑰與命令列工具（獨立的 FastAPI 服務）
│   └── llm_service/                # 服務本體：app/、tests/、docs/design/（契約）、Dockerfile、.env.example
├── backend/                        # Python FastAPI 後端
│   ├── Dockerfile / docker-compose.yml / requirements.txt
│   ├── .env.example                # 環境變數範例
│   ├── scripts/                    # 三支 CLI 維運腳本 + _bootstrap.py + samples/
│   └── app/
│       ├── main.py                 # 進入點：lifespan 管理全部 Singleton 與 Bot 啟停
│       ├── core/                   # config / auth / dependencies / exceptions
│       ├── api/                    # cards / relations / storage / health / webhook 五個 Router
│       ├── schemas/                # Pydantic v2 DTO（card/anki/relation/storage/speaking/voice/llm/deep_link/common）
│       ├── services/               # CardService / SpeakingService / RelationService / StorageService /
│       │   │                       #   PromptManager / schema_composer；anki_model/ 子套件；prompts/ Jinja2 模板
│       │   ├── anki_model/          # repository / manager / note_builder
│       │   └── prompts/             # 5 個 Jinja2 System Prompt 模板（.j2）
│       ├── anki_models/            # 9 種 Anki 模型定義（.json + front/back HTML + CSS）
│       ├── bot/                    # dispatcher / dependencies（雙 middleware）/ state / handlers / utils
│       └── infrastructure/         # anki / database / llm / audio_evaluator / storage / voice / ffmpeg
└── frontend/                       # React + Vite 前端
    ├── Dockerfile / docker-compose.yml / nginx.conf / vite.config.ts
    └── src/
        ├── main.tsx / App.tsx / index.css
        ├── api/client.ts           # 單一 axios instance，集中所有後端呼叫
        ├── types/api.ts            # 手寫對齊後端 Pydantic 的介面
        ├── pages/                  # Dashboard / Cards / KnowledgeGraph / StoryGraph / ToolSettings / Preferences
        ├── components/             # cards/（卡片頁）、create/（建卡表單）、person/、story/、settings/、shared/、ui/（shadcn 手動拷貝）
        ├── features/graph-views/   # 知識圖譜的各種畫法
        ├── hooks/                  # 網址導覽、瀏覽器儲存、伺服器草稿等
        └── lib/                    # 與 React 無關的純函式（多數有 vitest 測試）
```

> 註：`backend/` 根目錄下另有 `api/ core/ models/ services/ utils/ scripts/` 等頂層目錄與 `app/domain/`，其中 `api/ core/ models/ services/ utils/` 與 `app/domain/` 為早期 scaffold 殘留（僅含空 `__init__.py`，無任何引用），實際代碼一律位於 `backend/app/` 下。

---

## 本地啟動

前置需求：Python 3.13（容器版本；本機 3.14 亦可）、Node.js 20、可存取的 AnkiConnect（本地 Anki + AnkiConnect 外掛）、以及 LLM API 金鑰（填在 LLM 服務的 `.env`）。MinIO 為選用。

### LLM 服務

要用到模型的功能（建卡、錄音評分）都需要它；先啟動它，再啟動後端。

```bash
cd llm-service/llm_service
pip install -r requirements.lock
cp .env.example .env      # 填入模型商的金鑰、白名單，以及給後端用的 LLMSVC_API_KEYS__FLUENCYTIDES__KEY
uvicorn app.main:app --port 8100
```

細節見 [`llm-service/README.md`](llm-service/README.md)。

### 後端

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.lock   # 精確版本，與容器相同；requirements.txt 只宣告範圍

cp .env.example .env      # 依實際環境填入 LLM_SERVICE_URL、LLM_SERVICE_API_KEY、ANKI_CONNECT_URL、TG_BOT_TOKEN 等
# 資料庫只有 MySQL 語料庫：填 MYSQL_HOST、MYSQL_USER、MYSQL_PASSWORD、MYSQL_DATABASE

uvicorn app.main:app --reload --port 8000
```

- API 位於 `http://127.0.0.1:8000`，Swagger UI 在 `/docs`，健康檢查在 `/api/health`。
- **API 認證**：`API_SECRET_KEY` 留空時後端**不驗證**任何請求（每次請求記一條警告）。線上目前即採此設定，存取控制交給外層：對外經 Cloudflare Tunnel（webhook 只放行 `/api/webhook`，網頁與後端的 hostname 以 Cloudflare Access 登入保護），家用區網內則視為可信。填上金鑰即啟用驗證，此時前端（nginx 代為注入 `X-API-Key`，值來自前端容器的 `API_SECRET_KEY`）與生成腳本都必須帶同一把金鑰。（舊版文件所述「`ENVIRONMENT=production` 時空金鑰拒絕啟動」並未實作，程式碼不讀取 `ENVIRONMENT`。）
- 資料庫：網站只用 MySQL 語料庫（`.env` 的 `MYSQL_*`），本機與正式機共用同一個。建表 SQL 的唯一來源是 `backend/scripts/database/corpus_rebuild/schema.sql`；網站自己的設定表 `cfg_capability_routes`（各用途的 LLM 路由）每次啟動以 `CREATE TABLE IF NOT EXISTS` 建立，所以本機與正式機讀到同一份路由設定。2026-11-22 起不再使用 SQLite 與 Alembic；舊的 `fluencytides.db`（本機 `backend/`、正式機主機 `/DATA/AppData/FluencyTides/backend/data/`）原樣保留當備份（`docs/wip/capability_routes_mysql_FEAT_2026-11-22.md`）。

### 前端

```bash
cd frontend
npm install
npm run dev               # http://127.0.0.1:5173，/api 自動代理至 127.0.0.1:8000
```

### Telegram Bot（選用）

在 `.env` 設定 `TG_BOT_TOKEN` 與 `TG_ALLOWED_USER_IDS` 後隨後端一併啟動：未設 `TG_WEBHOOK_DOMAIN` 走 Long Polling（適合本地），設定則走 Webhook。整合細節見 [`docs/04_Telegram_Integration_Guide.md`](docs/04_Telegram_Integration_Guide.md)。

---

## 文檔索引

### 專案設計文檔（`docs/`）

| 文檔 | 內容 |
|---|---|
| [`01_Architecture_and_Structure.md`](docs/01_Architecture_and_Structure.md) | 系統上下文/容器圖、時序圖、目錄結構與解耦設計 |
| [`02_Project_Roadmap_and_Progress.md`](docs/02_Project_Roadmap_and_Progress.md) | Phase 1-8 開發進度追蹤 |
| [`03_Acceptance_Criteria.md`](docs/03_Acceptance_Criteria.md) | 驗收標準與錯誤處理規範 |
| [`04_Telegram_Integration_Guide.md`](docs/04_Telegram_Integration_Guide.md) | Telegram Bot 整合指南 |
| [`adr/`](docs/adr/) | 架構決策記錄（ADR 001-004） |

### 全項目審查文檔（`docs/`，權威現狀參考）

由 Claude Code 全項目代碼審查產出，所有論斷以實際代碼為準。若設計文檔與審查文檔衝突，以審查文檔為準：

> **修復進度（三輪累計）**：141 條發現中已修復 **132 條**（第一輪 31 + 第二輪 41 + 第三輪 60），另 1 條改判為活代碼、2 條部分修復、5 條暫緩、1 條未處理。其中最關鍵的放大器 **F063（後端零測試）已於第三輪修復**——測試基線已建立（後端 48 + 前端 11 個自動化測試），CI job 接入為最後待辦。完整狀態見 [`06_Issues_and_Risks.md`](docs/06_Issues_and_Risks.md) 第 2 節。

| 文檔 | 內容 |
|---|---|
| [`01_Project_Overview.md`](docs/01_Project_Overview.md) | 項目定位、實際技術棧、系統架構圖、健康度總評 |
| [`02_Backend_Architecture.md`](docs/02_Backend_Architecture.md) | 後端分層、請求生命週期、資料模型與遷移、外部整合 |
| [`06_Issues_and_Risks.md`](docs/06_Issues_and_Risks.md) | 141 條問題完整清單 |
| [`09_Action_Plan.md`](docs/09_Action_Plan.md) | 分階段修復計畫 |
| [`10_Implementation_Log.md`](docs/10_Implementation_Log.md)、[`11_Implementation_Log.md`](docs/11_Implementation_Log.md) | 第一／二輪重構與修復實作紀錄 |
| [`12_Implementation_Log.md`](docs/12_Implementation_Log.md) | 第三輪：測試基線 + CI/CD + 死代碼清理 + 文檔對齊 |
