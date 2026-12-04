# LLM 服務的映像。建置範圍是這個資料夾（llm-service/llm_service），不含 repo 的其他部分。
# 結構比照 backend/Dockerfile：依賴層 → 命令列工具層 → 原始碼層，讓「只改原始碼」的重建吃得到快取。

# 1. 與後端相同的 Python 版本
FROM python:3.13-slim

# 2. 不寫 .pyc、log 直接送到終端機
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# 3. 工作目錄
WORKDIR /app

# 4. 系統套件
#    curl：安裝 Claude Code CLI，以及容器內的健康檢查
#    ffmpeg：帶音檔的生成裡，偽裝成圖片的送法（audio_transport=image_url）要先把 OGG 轉成 MP3
RUN apt-get update && apt-get install -y \
    --no-install-recommends \
    curl \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# 5. 依賴：以 requirements.lock（含間接依賴的精確版本）安裝，重建時不會抓到上游剛發布的新版
COPY requirements.txt requirements.lock ./
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.lock

# 6. 非 root 使用者。uid 固定為 1000：掛進來的 log 與狀態目錄要讓這個 uid 可以寫
#    （主機上建目錄的指令見 docs/wip/llm_service_extraction_FEAT_2026-12-01.md §6.1）
RUN useradd -m -u 1000 apiuser
USER apiuser

# 6.5 Claude Code CLI（claude-code 端點的執行檔）
#   - 以 apiuser 安裝到 ~/.local/bin（native installer，免 Node）；服務的 CLI 路徑探測會經 PATH 命中
#   - 版本可用 build arg 釘住（例：--build-arg CLAUDE_CODE_VERSION=2.x.y），預設 latest
#   - 認證：容器內無法互動登入，要在服務的 .env 設 LLM_CLAUDE_CODE_OAUTH_TOKEN
#     （在已登入的機器上執行 `claude setup-token` 產生）
#   - 放在 COPY 原始碼之前：下載安裝是重量層，只改原始碼時不必重裝
ARG CLAUDE_CODE_VERSION=latest
RUN curl -fsSL https://claude.ai/install.sh | bash -s -- ${CLAUDE_CODE_VERSION}
ENV PATH="/home/apiuser/.local/bin:${PATH}"
# 停用 CLI 的背景自動更新：版本由映像重建統一管理
ENV DISABLE_AUTOUPDATER=1

# 6.6 Antigravity CLI（antigravity 端點的執行檔 agy）
#   - 官方安裝腳本，以 apiuser 裝到 ~/.local/bin/agy（約 290 MB）；官方沒有提供指定版本的方式，裝的是當下的最新版
#   - 認證：容器裡沒有 D-Bus，agy 會自動改用檔案存登入憑證（2026-12-04 實測 1.5.24）。
#     服務呼叫 agy 時把 HOME 換成 <LLM_ANTIGRAVITY_WORKDIR>_home，憑證檔也在那裡，
#     所以 compose 把工作目錄放在掛出去的 /app/state 下，登入一次、重建容器後還在。
#     登入步驟見 docs/wip/llm_service_extraction_FEAT_2026-12-01.md §14.6
#   - 停用自動更新：版本由映像重建統一管理（agy 自己升級過一次，旗標行為跟著變）
RUN curl -fsSL https://antigravity.google/cli/install.sh | bash
ENV AGY_CLI_DISABLE_AUTO_UPDATE=true

# 7. 原始碼，交給非 root 使用者；log 與狀態目錄先建好（沒有掛 volume 時也能寫）
USER root
COPY . .
RUN mkdir -p /app/logs /app/state && chown -R apiuser /app
USER apiuser

# 預設模型的狀態檔放在 /app/state（compose 把它掛到主機，重建容器後還在）
ENV LLMSVC_STATE_DIR=/app/state

# 7.5 映像對應的 git commit，由 GET /health 的 git_sha 回報；部署腳本與 CI 據此確認新版已上線。
#     放在最後：每次 commit 值都不同，放前面會讓之後的層全部失去快取。
ARG GIT_SHA=unknown
ENV APP_GIT_SHA=${GIT_SHA}

# 8. 服務的埠（只在 Docker 網路內使用，compose 不把它開到主機）
EXPOSE 8100

# 容器內的健康檢查：只確認行程活著，不打任何模型商
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8100/health || exit 1

# 9. 啟動。不能加 --workers：併發限制、端點的狀態與預設模型的儲存區都在這個行程的記憶體，
#    多個 worker 會各有一份
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8100"]
