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

# 6. 建立非 root 使用者
# 在處理自動化生成內容的服務時，降權執行是防止容器逃逸的標準防護。
# Claude Code CLI 不裝在這個映像：模型的命令列工具與模型商的金鑰都在 LLM 服務
# （llm-service/llm_service/Dockerfile），後端只經 HTTP 呼叫它。
RUN useradd -m apiuser

# 7. 複製專案原始碼並交付所有權，再切到非 root 執行身分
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