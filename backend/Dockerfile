# 1. 使用官方 Python 瘦身版映像檔 (兼顧體積與完美的套件相容性)
FROM python:3.13-slim

# 2. 設定環境變數
# 避免 Python 寫入 .pyc 隱藏檔，減少容器體積
ENV PYTHONDONTWRITEBYTECODE=1
# 讓 print() 與日誌輸出直接送到終端機，這對於除錯 LLM API 的非同步回應非常重要
ENV PYTHONUNBUFFERED=1

# 3. 建立工作目錄
WORKDIR /app

# 4. 安裝系統級依賴 (若未來需要編譯某些套件可在此加入，目前保持最簡)
RUN apt-get update && apt-get install -y \
    --no-install-recommends \
    curl \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 5. 依賴安裝分離 (利用 Docker 快取機制加速部署)
# 先只複製依賴清單，這樣只要依賴沒變，就不會重新執行 pip install。
# 以 requirements.lock（所有套件含間接依賴的精確版本）安裝，而非 requirements.txt
# 的版本範圍：重建時才不會抓到上游剛發布的新版而突然改變行為
# （2026-10-14：SQLAlchemy 升到 2.1 不再附帶 greenlet，後端 import 即崩潰）。
# requirements.txt 一併複製，供容器內查閱直接依賴與重產鎖定檔。
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.lock

# 6. 建立非 root 使用者並安裝 Claude Code CLI
# 【層順序】刻意放在 COPY 原始碼之前：CLI 下載安裝是重量層（數十 MB），
# 提前可讓「只改原始碼」的重建完整吃到快取，不必每次重裝 CLI。
# 在處理包含 API Keys 或自動化生成內容的服務時，降權執行是防止容器逃逸的標準防護
RUN useradd -m apiuser
USER apiuser

# 6.5 安裝 Claude Code CLI（LLM_PROVIDER=claude-code 模式的執行檔）
# - 以 apiuser 身分安裝到 ~/.local/bin（native installer 免 Node，自帶依賴），
#   與非 root 設計相容；後端的 CLI 路徑探測會經 PATH 直接命中。
# - 版本可用 build arg 釘住（建議部署時明確指定，例：--build-arg CLAUDE_CODE_VERSION=2.x.y），
#   預設 latest。
# - 認證：容器內無法互動登入，需在 .env 設 LLM_CLAUDE_CODE_OAUTH_TOKEN
#   （由已登入機器執行 `claude setup-token` 產生），詳見
#   docs/archive/claude_cli_in_container_FEAT_2026-08-29.md §5。
# - 對非 claude-code 模式零影響：CLI 只是靜態檔案，google/openai 路徑不會載入它。
ARG CLAUDE_CODE_VERSION=latest
RUN curl -fsSL https://claude.ai/install.sh | bash -s -- ${CLAUDE_CODE_VERSION}
ENV PATH="/home/apiuser/.local/bin:${PATH}"
# 容器內停用 CLI 背景自動更新：版本由映像重建統一管理,
# 避免執行期版本漂移與無謂的背景下載(官方 native 安裝預設會自動更新)。
ENV DISABLE_AUTOUPDATER=1

# 7. 複製專案原始碼並交付所有權，再切回非 root 執行身分
USER root
COPY . .
RUN chown -R apiuser /app
USER apiuser

# 7.5 記錄映像對應的 git commit，由 /api/health 的 git_sha 回報。
# CI 以 build-args 傳入 github.sha，deploy job 輪詢到這個值才算新版已上線
# （Portainer webhook 是非同步的，回 204 不代表容器已重建）。
# 放在最後：每次 commit 值都不同，放前面會讓之後的層全部失去快取。
ARG GIT_SHA=unknown
ENV APP_GIT_SHA=${GIT_SHA}

# 8. 宣告對外 Port
EXPOSE 8000

# 9. 啟動指令 (FastAPI 實例位於 app/main.py)
#    不能加 --workers：網頁的建卡草稿與全站建卡鎖只存在這個 process 的記憶體
#    （app/services/create_session.py，docs/wip/server_drafts_FEAT_2026-11-04.md R4），多個 worker 會各有一份；
#    儀表板的最後一次同步與模型呼叫紀錄也是（app/infrastructure/call_record.py、AnkiClient.last_sync）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]