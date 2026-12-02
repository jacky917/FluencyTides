"""
通用 LLM 卡片生成與匯入工具 (CLI)。

Generic LLM card generation and import CLI: reads batched user
prompts from a standardized JSON file, calls the LLM through
CardService.generate_card, and imports the results into Anki.

此腳本允許使用者透過標準化的 JSON 檔案，批次提供提示詞 (User Prompt) 與額外欄位，
自動呼叫 LLM 進行深度分析與卡片生成，並將最終結果匯入 Anki。

設計決策：
- 不重新造輪子，直接使用核心業務邏輯 `CardService.generate_card`。
- 完全相容 `CardGenerateRequest` 的 Pydantic Schema 進行資料驗證。
- 自動初始化資料庫與所有基礎設施依賴。

用法：
    cd backend
    python -m scripts.import_cards_with_llm --file scripts/samples/llm_import_sample.json

模型：經由 LLM 服務生成（本機 ``.env`` 的 ``LLM_SERVICE_URL`` / ``LLM_SERVICE_API_KEY``），用的是本機 ``.env`` 的
``LLM_PROVIDER``（端點 ID）與 ``LLM_MODEL_NAME``；後端 TG ``/setconfig``（DB）的用途設定對這支腳本無效
（模型路由計畫 llm_model_routing_FEAT_2026-10-15.md D9）。
Model: generated through the LLM service, with the endpoint and model of this machine's ``.env``; the backend's
``/setconfig`` route settings do not apply to this script.
"""

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.config import settings
from app.core.exceptions import FluencyTidesError, LLMServiceError
from app.infrastructure.anki.client import AnkiClient
from scripts.common.llm_client import create_script_llm_client
from app.schemas.card import CardGenerateRequest
from app.services.anki_model_manager import AnkiModelManager
from app.services.card_service import CardService
from app.services.relation_service import RelationService

# 設定日誌格式
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("LLMImporter")


async def main() -> None:
    """腳本進入點：讀取請求 JSON、逐筆呼叫 LLM 生成並匯入卡片。

    Script entry point: read the request JSON, call the LLM for each
    entry via CardService, and import the generated cards into Anki.
    """
    parser = argparse.ArgumentParser(description="通用的 LLM 卡片生成與匯入工具")
    parser.add_argument(
        "--file",
        type=str,
        required=True,
        help="包含 CardGenerateRequest 資料的 JSON 檔案路徑",
    )
    parser.add_argument(
        "--db-url",
        type=str,
        default=None,
        help="自訂的語料庫連線字串（寫入卡片關聯 rel_links，如 sqlite+aiosqlite:///./my_db.db）。若未提供，使用 .env 的 MYSQL_* 語料庫。",
    )
    args = parser.parse_args()

    file_path = Path(args.file)
    if not file_path.is_file():
        logger.error(f"找不到檔案: {file_path}")
        return

    # 讀取 JSON 檔案
    try:
        with open(file_path, "r", encoding="utf-8") as f:
            requests_data: list[dict[str, Any]] = json.load(f)
    except json.JSONDecodeError as e:
        logger.error(f"JSON 格式無效: {e}")
        return

    if not isinstance(requests_data, list):
        logger.error("JSON 檔案的最外層必須是一個陣列 (List)。")
        return

    # 初始化所有基礎設施
    logger.info("正在初始化基礎設施與資料庫連線...")
    
    # 卡片關聯存在語料庫（MySQL）的 rel_links（corpus_db_rebuild D9 的 C）；--db-url 改成指定這個語料庫
    if args.db_url:
        logger.info(f"使用自訂的語料庫連線: {args.db_url}")
        from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
        from app.infrastructure.database.corpus_tables import corpus_metadata

        custom_engine = create_async_engine(args.db_url)
        async with custom_engine.begin() as conn:
            # 只有測試用的空資料庫才需要；正式的語料庫由 schema.sql 建表
            await conn.run_sync(corpus_metadata.create_all)
        session_factory = async_sessionmaker(custom_engine, class_=AsyncSession, expire_on_commit=False)
    else:
        logger.info(f"使用語料庫連線 (MYSQL_*): {settings.MYSQL_HOST}:{settings.MYSQL_PORT}/{settings.MYSQL_DATABASE}")
        from app.infrastructure.database.corpus_database import corpus_async_session_factory as session_factory
        if session_factory is None:
            logger.error("語料庫 (MySQL) 連線尚未設定，請檢查 .env 的 MYSQL_* 設定。")
            sys.exit(1)

    anki_client = AnkiClient()
    
    try:
        llm_client = await create_script_llm_client()
    except LLMServiceError as e:
        logger.error(f"LLM 客戶端初始化失敗，請檢查 .env 的 LLM_PROVIDER / LLM_MODEL_NAME: {e}")
        await anki_client.close()
        return

    model_manager = AnkiModelManager(
        anki_client=anki_client,
        # 本檔位於 backend/scripts/local_anki/，parents[2] = backend/
        # （原 parent.parent 是搬入 local_anki/ 前的層數，會錯指到
        #  backend/scripts/app/anki_models 並自動建立空資料夾）
        model_dir=Path(__file__).resolve().parents[2] / "app" / "anki_models",
    )

    try:
        async with session_factory() as session:
            relation_service = RelationService(session)
            card_service = CardService(
                anki_client=anki_client,
                model_manager=model_manager,
            )

            success_count = 0
            fail_count = 0

            for index, req_dict in enumerate(requests_data):
                logger.info("-" * 40)
                logger.info(f"👉 正在處理第 {index + 1}/{len(requests_data)} 筆請求...")

                # 使用 Pydantic 進行嚴格驗證
                try:
                    request = CardGenerateRequest.model_validate(req_dict)
                except ValidationError as e:
                    logger.error(f"❌ 請求 {index + 1} 的 JSON 格式不符合 Schema 規範:\n{e}")
                    fail_count += 1
                    continue

                try:
                    # 呼叫核心 Service
                    response = await card_service.generate_card(request)
                    logger.info(f"✅ {response.message} (Note ID: {response.note_id})")
                    success_count += 1
                except FluencyTidesError as e:
                    logger.error(f"❌ 發生業務邏輯錯誤: [{e.error_code}] {e.message}")
                    fail_count += 1
                except Exception as e:
                    logger.error(f"❌ 發生未預期錯誤: {e}", exc_info=True)
                    fail_count += 1
                    
                # 每次呼叫後暫停，避免觸發 API 頻率限制 (特別是 Gemini Free Tier)
                if index < len(requests_data) - 1:
                    logger.info("⏳ 等待 3 秒以防觸發 LLM API 頻率限制...")
                    await asyncio.sleep(3)

            logger.info("=" * 40)
            logger.info(
                f"🎉 LLM 匯入作業結束！共處理 {len(requests_data)} 筆請求。"
                f"成功: {success_count}, 失敗: {fail_count}"
            )

    finally:
        await anki_client.close()


if __name__ == "__main__":
    settings.setup_logging()
    asyncio.run(main())
