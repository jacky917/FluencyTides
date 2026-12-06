"""批量生成自動詞與他動詞的子卡片腳本 (Batch Child Cards Generator - ES Edition)

Batch child-card generator for intransitive/transitive verb pairs: scans
master cards in Anki, searches Elasticsearch for game dialogue lines, and
calls the FastAPI backend to create Context and Cloze child cards.

此腳本負責從 Anki 中掃描 `<JP_VERB_PAIR_ROOT_DECK>::<遊戲日文名稱>::Master`（預設 `日本語::自他動詞::サノバウィッチ::Master`）牌組，針對每張母卡片中的動詞欄位，
向 Elasticsearch 檢索遊戲台詞，並呼叫 FastAPI 後端自動產生對應的 Context 與 Cloze 兩種類型的子卡片。

主要特色：
1. **ES 游標分頁檢索**：使用 Elasticsearch 的 `script_id > {last_script_id}` 進行極速的 O(1) 翻頁，徹底避免深層分頁的效能消耗。
2. **嚴格有序**：生成的例句會根據台詞在遊戲中的發生順序 (`script_id` 遞增) 嚴格排列。
3. **全域與區域上限**：
   - 區域上限：由 `.env` 的 `JP_VERB_PAIR_MAX_CARDS_PER_VERB` 控制，單一動詞在 Anki 中最高保留的卡片數。
   - 全域上限：由 CLI 參數 `--limit` 控制，避免單次執行耗費過多 LLM 資源。
4. **動態補給 (Top-up) 與防重複**：利用本地端資料庫紀錄與 Anki 的 JSON，跳過已經生成的舊台詞。

Example:
    無限制生成所有可生成的子卡片 (直到受限於 `.env` 中的 `JP_VERB_PAIR_MAX_CARDS_PER_VERB`)：
        $ python backend/scripts/fastapi_client/JP_VerbPair/generate_child_cards.py --limit 0

    限制本次執行最多只向 Anki 新增 50 張子卡片：
        $ python backend/scripts/fastapi_client/JP_VerbPair/generate_child_cards.py --limit 50

    測試模式 (Dry-Run)：模擬執行並計算預計生成的卡片數，但不實際調用 LLM 或寫入資料：
        $ python backend/scripts/fastapi_client/JP_VerbPair/generate_child_cards.py --limit 0 --dry-run

    指定遊戲（預設 SabbatOfTheWitch；名稱、語音與頭像資料夾從 `game_profiles` 讀，
    資料夾相對於遊戲素材根目錄，也就是 `.env` 的 `STORY_ASSETS_DIR` 接上 `story/<廠商>/<遊戲代號>`）：
        $ python backend/scripts/fastapi_client/JP_VerbPair/generate_child_cards.py --limit 0 --game SabbatOfTheWitch
"""

import asyncio
import json
import os
import logging
import re
import sys
from pathlib import Path
import argparse
import httpx
from typing import Set

# 確保 sys.path 包含 backend 根目錄並載入 .env
_backend_dir = Path(__file__).resolve().parents[3]
if str(_backend_dir) not in sys.path:
    sys.path.insert(0, str(_backend_dir))
import scripts.common.env  # noqa

from app.infrastructure.anki.client import AnkiClient
from app.infrastructure.database.corpus_database import corpus_async_session_factory, dispose_corpus_engine
from app.infrastructure.database.elasticsearch_client import search_dialogue_by_verb, dispose_elasticsearch_client
from app.infrastructure.utils.jp_tokenizer import create_tagger
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.core.config import settings
from scripts.common.database.corpus_repository import (
    DEFAULT_GAME_ID,
    get_game_profile,
    get_lines,
    require_media_dirs,
)
from scripts.common.database.log_repository import PROJECT_JP_VERB_PAIR
from scripts.common.game_decks import game_root_deck, master_deck
from scripts.fastapi_client.JP_VerbPair.pipeline_components.official_zh import official_zh_enabled
from scripts.common.llm_label import build_llm_model_label
from scripts.common.database.canonicalize_verb_lemma import load_keyword_map
from scripts.common.jp_moan_filter import REJECTION_MOAN, is_moan_sentence
from scripts.common.jp_reading_filter import ReadingFilter
from scripts.common.verb_lemma import canonical_verb_lemma
from scripts.common.backend_errors import grade, read_failure, stop_reason
from scripts.local_anki.common.deletion.profiles import get_profile
from scripts.fastapi_client.JP_VerbPair.pipeline_components.dedup_manager import DedupManager
from scripts.fastapi_client.JP_VerbPair.pipeline_components.backend_api_client import BackendAPIClient
from scripts.fastapi_client.JP_VerbPair.pipeline_components.anki_media_uploader import AnkiMediaUploader
# token 級驗證器與 CoreVerb 共用（跨包引用已有先例：CoreVerb 引用本包的
# DedupManager/uploader），詳見 docs/archive/verbpair_fugashi_validation_FEAT_2026-08-27.md §D1
from scripts.fastapi_client.JP_CoreVerb.pipeline_components.candidate_validator import (
    validate_candidate,
)

logging.basicConfig(level=logging.INFO, format='%(message)s')
logger = logging.getLogger(__name__)

# 純假名判定（讀音導出用）。Kana-only pattern for reading derivation.
_KANA_ONLY = re.compile(r'^[ぁ-ゖー]+$')

# base[ruby] → ruby 的替換（埋[う]まる → うまる），同 jp_verbs/core_verb.py 的 to_pure_kana
_FURIGANA_TO_KANA = re.compile(r'[^\s\[\]]+\[([^\]]+)\]')
_BRACKET = re.compile(r'\[.*?\]')


def _parse_verb_field(raw: str) -> list[tuple[str, str]]:
    """從 Anki 欄位原始字串解析出 (表層, 期待讀音) 配對列表。

    Parse the raw Anki verb field into (surface, expected reading) pairs.

    表層 = 去除 furigana 標記；讀音 = base[ruby] 全部替換為 ruby 後的純假名
    （``埋[う]まる`` → ``うまる``）。無標音且表層非純假名時讀音為空字串
    （呼叫端對空讀音跳過讀音驗證）。
    Surface strips furigana; the reading replaces every base[ruby] with
    ruby. Entries without furigana whose surface is not pure kana get an
    empty reading (the caller skips reading validation for those).

    Args:
        raw: Anki 欄位原始字串（可含逗號等分隔的多動詞）。Raw field string,
            possibly holding multiple separator-delimited verbs.

    Returns:
        list[tuple[str, str]]: ``(表層, 讀音)`` 列表。(surface, reading) pairs.
    """
    parts = [v.strip() for v in re.split(r'[,、/・]', raw) if v.strip()]
    results: list[tuple[str, str]] = []
    for part in parts:
        surface = _BRACKET.sub('', part).strip()
        if not surface:
            continue
        if '[' in part:
            reading = _FURIGANA_TO_KANA.sub(r'\1', part).strip()
            reading = reading if _KANA_ONLY.match(reading) else ""
        elif _KANA_ONLY.match(surface):
            reading = surface
        else:
            reading = ""
        results.append((surface, reading))
    return results


def _load_validation_config() -> dict:
    """讀取 extra_search_keywords.json 並正規化為 per-verb 驗證設定。

    Load extra_search_keywords.json normalized into per-verb validation
    settings.

    支援兩種格式（向下相容，計劃 §D4）：
        舊：``{nid: {表層: [擴展關鍵字]}}``
        新：``{nid: {表層: {"extra_keywords": [...], "allow_auxiliary": bool,
             "allow_compound_suffix": bool}}}``

    Returns:
        dict: ``{nid_str: {表層: {"extra_keywords": list, "allow_auxiliary":
        bool, "allow_compound_suffix": bool}}}``；檔案不存在或損毀時回傳
        空 dict。Normalized config, or an empty dict when the file is
        missing or malformed.
    """
    config_path = os.path.join(os.path.dirname(__file__), "extra_search_keywords.json")
    if not os.path.exists(config_path):
        return {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            raw_config = json.load(f)
    except Exception as e:
        logger.warning(f"⚠️ 無法讀取 extra_search_keywords.json: {e}")
        return {}

    normalized: dict = {}
    for nid, verbs in raw_config.items():
        if not isinstance(verbs, dict):
            continue
        normalized[nid] = {}
        for surface, value in verbs.items():
            if isinstance(value, list):
                entry = {"extra_keywords": value}
            elif isinstance(value, dict):
                entry = dict(value)
            else:
                continue
            entry.setdefault("extra_keywords", [])
            entry.setdefault("allow_auxiliary", False)
            entry.setdefault("allow_compound_suffix", False)
            entry.setdefault("ignore_reading", False)
            normalized[nid][surface] = entry
    return normalized

async def process_verb_group(
    anki_client: AnkiClient,
    session,
    dedup_manager: DedupManager,
    api_client: BackendAPIClient,
    uploader: AnkiMediaUploader,
    master_note_id: int,
    raw_verb_str: str,
    max_cards: int,
    game_name_jp: str,
    current_count: int,
    global_limit: int,
    global_total: int,
    dry_run: bool = False,
    skip_narrator: bool = False,
    verb_category: str = "",
    verb_stats: dict[str, int] = None,
    dry_run_generated: Set[tuple[str, int]] = None,
    tagger=None,
    validation_config: dict = None,
    reading_filter: ReadingFilter | None = None,
    rejection_stats: dict[str, int] = None,
    filter_moan: bool = True,
    sibling_surfaces: frozenset[str] = frozenset(),
    es_source: str | None = None,
) -> int:
    """處理自動詞或他動詞欄位中的所有同義動詞。回傳本次新增的卡片數量。

    Process every synonym verb in an intransitive/transitive field and
    return the number of newly added cards.

    Args:
        anki_client: Anki 連線客戶端。Anki client.
        session: 語料庫 async session。Corpus async session.
        dedup_manager: 去重與上下文準備控制器。Dedup/context-prep controller.
        api_client: 後端 API 呼叫器。Backend API client.
        uploader: Anki 媒體延遲上傳器。Deferred Anki media uploader.
        master_note_id: 母卡 note id。Master note id.
        raw_verb_str: 動詞欄位原始字串。Raw verb field string.
        max_cards: 單一動詞欄位生成上限。Per-field generation cap.
        game_name_jp: 遊戲日文標題（送給後端的 ``source_game``）。Japanese game title
            sent to the backend.
        current_count: 既有紀錄數（起算值）。Existing record count.
        global_limit: 本次執行全域上限（0 為不限）。Global cap (0 = none).
        global_total: 進入本函數前的全域生成數。Global count so far.
        dry_run: 測試模式，不實際寫入。Dry-run mode, no writes.
        skip_narrator: 跳過旁白/無角色台詞。Skip narrator/no-role lines.
        verb_category: 統計用類別標籤（自/他動詞）。Category label for stats.
        verb_stats: 各動詞生成統計 dict。Per-verb stats accumulator.
        dry_run_generated: dry-run 模擬去重集合。Dry-run dedup set.
        tagger: fugashi 分詞器（token 級驗證用）；None 時跳過驗證（僅供
            單元測試，正式執行必傳）。Fugashi tagger for token validation;
            validation is skipped when None (tests only).
        validation_config: `_load_validation_config()` 的正規化設定。
            Normalized per-verb validation config.
        rejection_stats: 拒絕原因統計 accumulator（鍵為「動詞|原因」）。
            Rejection-reason accumulator keyed by "verb|reason".
        sibling_surfaces: 同專案全部母卡表層（表記兄弟防護用，見
            ``candidate_validator.orth_sibling_conflict``）。All master
            surfaces of the project.
        filter_moan: 是否過濾純呻吟句（.env
            JP_VERB_PAIR_FILTER_MOAN_SENTENCES，預設 True）。Whether to
            filter pure-moan sentences.

    Returns:
        int: 本次新增的卡片數。Number of cards added this call.
    """
    if verb_stats is None:
        verb_stats = {}
    if dry_run_generated is None:
        dry_run_generated = set()
    if validation_config is None:
        validation_config = {}
    if rejection_stats is None:
        rejection_stats = {}
    if not raw_verb_str.strip():
        return 0

    clean_verbs = _parse_verb_field(raw_verb_str)
    processed_lemmas: Set[str] = set()
    success_count = current_count
    new_generated = 0

    for raw_verb, verb_reading in clean_verbs:
        if success_count >= max_cards:
            logger.info(f"✅ 動詞欄位 [{raw_verb_str}] 已達到生成上限 ({max_cards})，跳過後續同義詞。")
            break
            
        if global_limit > 0 and global_total + new_generated >= global_limit:
            logger.info(f"🛑 已達到本次執行的全局生成上限 ({global_limit})，停止處理該動詞。")
            break
            
        normalized_verb = raw_verb
        
        # 利用正規化後的 lemma 去重，避免同欄位內同義詞（如 替わる, 代わる）重複生成
        if normalized_verb in processed_lemmas:
            logger.info(f"⏭️ 單字 '{raw_verb}' (正規化: '{normalized_verb}') 已處理過，跳過。")
            continue
            
        processed_lemmas.add(normalized_verb)
        
        logger.info(f"🎯 開始處理單字: '{raw_verb}' (正規化為 '{normalized_verb}', 讀音 '{verb_reading or '未標註'}')...")

        target_keywords = [normalized_verb]
        str_nid = str(master_note_id)

        verb_cfg = validation_config.get(str_nid, {}).get(normalized_verb, {})
        allow_auxiliary = bool(verb_cfg.get("allow_auxiliary", False))
        allow_compound_suffix = bool(verb_cfg.get("allow_compound_suffix", False))
        # 同漢字表層多讀（開く=あく/ひらく）時 unidic-lite 是上下文盲的
        # 固定選讀，讀音關會變成贏者全拿；per-verb 設 ignore_reading 可
        # 關閉讀音關（其餘三關照常），取捨詳見計畫書 §6.5。
        if verb_cfg.get("ignore_reading"):
            verb_reading = ""
            logger.info("   ⚙️ 此動詞設定 ignore_reading=true，跳過讀音驗證關。")
        extra_kw = verb_cfg.get("extra_keywords", [])
        if extra_kw:
            target_keywords.extend(extra_kw)
            logger.info(f"   ➕ 偵測到額外搜尋關鍵字，擴展為: {target_keywords}")

        total_needed = max_cards - success_count
        if total_needed <= 0:
            break

        keyword_data = []
        num_kw = len(target_keywords)
        # 計算基本目標配額：將總配額平均分給所有關鍵字，多的分給前面的
        base_quota = total_needed // num_kw
        remainder = total_needed % num_kw

        # 開局只查兩次 ES (Fetch All Upfront)，抓取所有備用候選名單
        for idx, kw in enumerate(target_keywords):
            logger.info(f"   🔍 正在預先獲取 '{kw}' 的 ES 候選對話...")
            # 取出 100 筆備用彈藥，確保足夠應對後端生成失敗
            es_results = await search_dialogue_by_verb(
                target_verb=kw,
                game_name_jp=es_source or game_name_jp,
                limit=100,
                last_script_id=0
            )
            # 同表層多讀（汚す＝けがす/よごす）：只在關鍵字是漢字表層時查
            # nlp_line_readings 過濾——假名寫法的句子讀音本身就是明的。
            # 有判斷且不符 → 丟棄且不留紀錄；無判斷 → 放行（表空時行為與現況相同）。
            # 詳見 docs/wip/verb_reading_judgments_FEAT_2026-09-02.md §3.3。
            if reading_filter is not None and kw == normalized_verb and reading_filter.is_homograph(normalized_verb):
                master_reading = reading_filter.reading_for_master(normalized_verb, master_note_id)
                before = len(es_results)
                es_results = await reading_filter.apply(session, normalized_verb, master_reading, es_results)
                logger.info(f"   🔤 讀音查表：'{kw}'（本母卡 {master_reading}）候選 {before} → {len(es_results)}")
            target = base_quota + (1 if idx < remainder else 0)
            # 驗證參數：target_lemma 固定用母卡的標準表層——句中假名寫法
            # （ほぐす）的 UniDic lemma 即為標準形（解す），假名擴展關鍵字
            # 因此天然收斂；期待讀音一律繼承母卡欄位的 furigana 導出值。
            keyword_data.append({
                "keyword": kw,
                "target_lemma": normalized_verb,
                "expected_reading": verb_reading,
                "allow_auxiliary": allow_auxiliary,
                "allow_compound_suffix": allow_compound_suffix,
                "es_results": es_results,
                "cursor": 0,
                "target": target,
                "successes": 0
            })
            
        # 輔助函式：處理單一關鍵字的生成，直到達成目標數量或名單耗盡
        async def process_keyword_up_to_target(kd: dict) -> bool:
            """對單一關鍵字生成直到達標或候選名單耗盡。

            Generate for one keyword until its target is met or its
            candidate list is exhausted.

            Args:
                kd: 關鍵字狀態 dict（keyword/es_results/cursor/target/
                    successes）。Keyword state dict.

            Returns:
                bool: ``False`` 表示觸及全域上限須停止；否則 ``True``。
                ``False`` when the global limit is hit; otherwise ``True``.
            """
            nonlocal success_count, new_generated
            while kd["successes"] < kd["target"] and kd["cursor"] < len(kd["es_results"]):
                row = kd["es_results"][kd["cursor"]]
                kd["cursor"] += 1
                script_id = row["script_id"]
                
                if global_limit > 0 and global_total + new_generated >= global_limit:
                    return False

                # ── token 級驗證（計劃 §D5）：ES 命中 ≠ 真命中 ──
                # 四關：lemma（擋 による≠撚る）、讀音（擋同表層異讀
                # めくる/まくる）、複合動詞前後項（擋 見送る、使い切れない）、
                # 補助動詞（擋 食べてみる）。失敗即換下一句，游標邏輯不變。
                if tagger is not None:
                    dialogue = row.get("dialogue", "") or ""
                    clean_sentence = _BRACKET.sub("", dialogue)

                    # ── 第零關：純呻吟句過濾（.env 可關） ──
                    if filter_moan and is_moan_sentence(clean_sentence):
                        stat_key = f"{kd['target_lemma']}|{REJECTION_MOAN}"
                        rejection_stats[stat_key] = rejection_stats.get(stat_key, 0) + 1
                        logger.info(
                            f"   🚫 驗證拒絕 (script_id={script_id}, {REJECTION_MOAN}): "
                            f"{clean_sentence[:40]}"
                        )
                        continue

                    v_result = validate_candidate(
                        clean_sentence,
                        kd["target_lemma"],
                        allow_auxiliary=kd["allow_auxiliary"],
                        tagger=tagger,
                        expected_reading=kd["expected_reading"],
                        allow_compound_suffix=kd["allow_compound_suffix"],
                        sibling_surfaces=sibling_surfaces,
                    )
                    if not v_result.accepted:
                        stat_key = f"{kd['target_lemma']}|{v_result.reason}"
                        rejection_stats[stat_key] = rejection_stats.get(stat_key, 0) + 1
                        logger.info(
                            f"   🚫 驗證拒絕 (script_id={script_id}, {v_result.reason}): "
                            f"{clean_sentence[:40]}"
                        )
                        continue

                target_line = (await get_lines(session, [script_id])).get(int(script_id))
                chapter = (target_line.chapter or "") if target_line else ""
                
                # 去重鍵一律用母卡標準表層（target_lemma），不用命中的關鍵字
                # （假名擴展 まとめる 等）——否則同句會因拼寫不同重複生成
                # （docs/archive/dedup_canonical_lemma_FIX_2026-09-02.md §2 R1）。
                # 關鍵字只用於 ES 檢索與送給 LLM 的 target_verb，不落 DB。
                if dry_run and (kd["target_lemma"], script_id) in dry_run_generated:
                    continue

                context_dialogue = await dedup_manager.prepare_generation(
                    script_id=script_id,
                    verb_lemma=kd["target_lemma"],
                    dialogue=row.get("dialogue") or "",
                )
                
                if not context_dialogue:
                    continue
                    
                if skip_narrator:
                    target_line = next((line for line in context_dialogue if line.get("is_target")), None)
                    if target_line:
                        t_speaker = target_line.get("speaker", "-")
                        t_avatar = target_line.get("avatar", "none")
                        if t_speaker in ("-", "", "none") and t_avatar == "none":
                            logger.info(f"⏭️ 由於啟用了 --skip-narrator，跳過此旁白/無角色台詞: script_id={script_id}")
                            continue
                            
                payload = {
                    "master_note_id": master_note_id,
                    "deck_name": game_root_deck(settings.JP_VERB_PAIR_ROOT_DECK, game_name_jp),
                    "target_verb": kd["keyword"],  # 使用當下的關鍵字
                    "source_game": game_name_jp,
                    "context_dialogue": context_dialogue
                }
                
                if dry_run:
                    logger.info(f"🧪 [DRY-RUN] 預計生成卡片: script_id={script_id}, 單字='{kd['keyword']}', 章節={chapter}")
                    success_count += 1
                    new_generated += 1
                    kd["successes"] += 1
                    stat_key = f"{kd['keyword']}（{verb_category}）"
                    verb_stats[stat_key] = verb_stats.get(stat_key, 0) + 1
                    dry_run_generated.add((kd["target_lemma"], script_id))
                    continue
                    
                logger.info(f"🚀 發送生成請求 (script_id: {script_id})...")

                # 失敗紀錄(無回應可取)與回應缺 llm_model 欄時用的標籤:向後端查詢此
                # 用途生效的標籤(/setconfig 改過也正確),查不到才退回本機推算並警告
                # (見 scripts/common/llm_label.py)。成功紀錄一律取後端回應的 llm_model——
                # 後端與腳本 .env 是兩份檔案,本機推導曾造成 190 筆錯標(2026-08-28),
                # 詳見 docs/archive/runtime_config_service_FEAT_2026-08-29.md §3.5。
                llm_model_name = build_llm_model_label("jp_verb_pair")

                try:
                    response_json = await api_client.invoke_generation_pipeline(payload)
                    data = response_json.get("data")
                    if not data:
                        logger.warning("⚠️ API 回應中沒有 'data' 欄位，無法進行後續處理。")
                        continue

                    if "kept_dialog" in data:
                        await uploader.upload_media(data["kept_dialog"])

                    # 單一事實來源:後端實際使用的模型標籤
                    actual_llm_model = data.get("llm_model") or llm_model_name

                    await dedup_manager.record_success(
                        script_id=script_id,
                        verb_lemma=kd["target_lemma"],
                        master_note_id=master_note_id,
                        context_note_id=data.get("context_note_id"),
                        cloze_note_id=data.get("cloze_note_id"),
                        llm_model=actual_llm_model,
                    )
                    success_count += 1
                    new_generated += 1
                    kd["successes"] += 1
                    stat_key = f"{kd['keyword']}（{verb_category}）"
                    verb_stats[stat_key] = verb_stats.get(stat_key, 0) + 1
                    logger.info(f"✅ 生成成功！({kd['keyword']})，總進度: {success_count}/{max_cards} (本字進度: {kd['successes']}/{kd['target']})")
                    
                except httpx.HTTPStatusError as e:
                    if e.response.status_code == 422:
                        try:
                            error_data = e.response.json()
                            error_code = error_data.get("error_code")
                        except Exception:
                            error_code = None

                        if error_code == "CLOZE_POSITIONING_FAILED":
                            logger.warning(f"⚠️ 該句子挖空定位失敗被後端拒絕，自動跳過並嘗試下一句: {e.response.text}")
                            await dedup_manager.record_failure(script_id, kd["target_lemma"], master_note_id, llm_model_name)
                            continue
                        
                        logger.error(f"❌ 發生預期外的業務邏輯錯誤 (HTTP 422): {e.response.text}")
                        logger.error("🛑 將中止腳本，觸發安全退出。")
                        raise
                    else:
                        # 依後端的錯誤代碼與失敗類型決定下一步（規則在 scripts/common/backend_errors.py）
                        failure = read_failure(e.response)
                        verdict = grade(failure)
                        if verdict == "pause":
                            logger.warning(f"⏳ 遇到 LLM 額度或速率限制，自動暫停 60 秒後跳過此句並繼續: {e.response.text[:200]}...")
                            await asyncio.sleep(60)
                            continue

                        if verdict == "skip":
                            logger.warning("⚠️ 這一句生成不了（安全審查攔截或輸出不能用），自動跳過此句並繼續...")
                            await dedup_manager.record_failure(script_id, kd["target_lemma"], master_note_id, llm_model_name)
                            continue

                        if verdict == "stop":
                            # 設定有誤、連不上 Anki、寫入結果不確定：不是這一句的問題，不能記成這一句的失敗
                            logger.error(f"❌ {stop_reason(failure)}（{failure.error_code}）: {e.response.text[:300]}")
                            logger.error("🛑 將中止腳本，觸發安全退出。")
                            raise

                        if verdict == "server_error":
                            logger.warning(f"⚠️ 遭遇伺服器錯誤 ({e.response.status_code})，文字內容: '{e.response.text[:100]}'。將紀錄失敗並跳過...")
                            await dedup_manager.record_failure(script_id, kd["target_lemma"], master_note_id, llm_model_name)
                            await asyncio.sleep(3)
                            continue
                            
                        logger.error(f"❌ 生成過程中發生伺服器錯誤: {e.response.status_code} - {e.response.text}")
                        logger.error("🛑 將中止腳本，觸發安全退出。")
                        raise
                except Exception as e:
                    logger.error(f"❌ 生成過程中發生非預期錯誤: {type(e).__name__} - {str(e)}")
                    logger.error("🛑 將中止腳本，觸發安全退出。")
                    raise
            return True

        # =====================================================================
        # 第一階段 (Pass 1)：各自達標
        # 系統會將剩餘配額平均分配（例如 17 張配額 -> 捲くる 目標 9 張，まくる 目標 8 張）。
        # 接著針對兩份獨立的 List 進行 API 請求，只有生成成功才會消耗配額。
        # =====================================================================
        logger.info("   🔄 開始第一階段分配 (Pass 1)...")
        stop_all = False
        for kd in keyword_data:
            if not await process_keyword_up_to_target(kd):
                stop_all = True
                break
                
        if not stop_all:
            # =====================================================================
            # 第二階段 (Pass 2)：互相補足
            # 如果第一階段執行完，因為語料不足或 API 失敗，導致還有剩餘配額沒有用完，
            # 系統會自動啟動 Pass 2。程式會把剩下的配額轉交給「備用清單還沒用完」的關鍵字，
            # 直到補滿所需卡片數量為止！
            # =====================================================================
            current_total_success = sum(kd["successes"] for kd in keyword_data)
            if current_total_success < total_needed:
                logger.info("   🔄 開始第二階段互補 (Pass 2)...")
                for kd in keyword_data:
                    # 如果該關鍵字的備用名單還沒用完，代表它可以幫忙消化別人沒用完的配額
                    if kd["cursor"] < len(kd["es_results"]):
                        shortfall = total_needed - sum(k["successes"] for k in keyword_data)
                        if shortfall <= 0:
                            break
                        kd["target"] += shortfall
                        logger.info(f"      將 {shortfall} 個剩餘額度轉移給 '{kd['keyword']}'...")
                        if not await process_keyword_up_to_target(kd):
                            stop_all = True
                            break
                    if stop_all:
                        break

    return new_generated


async def main() -> None:
    """腳本進入點：掃描母卡並逐一處理自/他動詞欄位。

    Script entry point: scan master cards and process each
    intransitive/transitive verb field in turn.
    """
    parser = argparse.ArgumentParser(description="批量生成子卡片腳本")
    parser.add_argument("--limit", type=int, required=True, help="本次執行一共添加幾張卡片 (0 代表無限制全部添加)")
    parser.add_argument("--dry-run", action="store_true", help="測試執行，僅計算預計生成的卡片數量，不調用後端 API 且不寫入資料庫")
    parser.add_argument("--skip-narrator", action="store_true", help="跳過所有旁白/無角色台詞的生成")
    parser.add_argument("--game", default=DEFAULT_GAME_ID, help=f"從哪款遊戲選句（game_profiles.game_id，預設 {DEFAULT_GAME_ID}）")
    args = parser.parse_args()
    
    global_limit = args.limit
    dry_run = args.dry_run
    skip_narrator = args.skip_narrator
    global_total = 0
    verb_stats: dict[str, int] = {}
    rejection_stats: dict[str, int] = {}
    dry_run_generated: Set[tuple[str, int]] = set()

    logger.info("=== 批量生成子卡片腳本 (ES 版) ===")

    # token 級驗證器的分詞器：整個執行期共用一顆（初始化約 1 秒）
    logger.info("🧠 初始化 Fugashi NLP Tagger (UniDic)...")
    tagger = create_tagger()
    validation_config = _load_validation_config()
    filter_moan = bool(getattr(settings, "JP_VERB_PAIR_FILTER_MOAN_SENTENCES", True))
    logger.info(f"🧹 純呻吟句過濾: {'開啟' if filter_moan else '關閉'} (JP_VERB_PAIR_FILTER_MOAN_SENTENCES)")
    if dry_run:
        logger.info("🧪 測試模式 (DRY-RUN) 已開啟：不會有任何實際寫入，僅作計數")
    if global_limit > 0:
        logger.info(f"⚙️ 本次執行將限制最多生成 {global_limit} 張卡片。")
    else:
        logger.info("⚙️ 本次執行不限制總生成卡片數 (生成全部)。")
    
    # 載入 API 與網路設定
    base_url = getattr(settings, "SCRIPTS_API_BASE_URL", "http://127.0.0.1:8000")
    api_url = f"{base_url.rstrip('/')}/api/v1/verb-pair/generate-child-cards"
    
    headers: dict[str, str] = {}
    cf_id = settings.CF_ACCESS_CLIENT_ID
    cf_secret = settings.CF_ACCESS_CLIENT_SECRET
    if cf_id and cf_secret:
        headers["CF-Access-Client-Id"] = cf_id
        headers["CF-Access-Client-Secret"] = cf_secret
        
    anki_client = AnkiClient()
    
    try:
        # 先讀遊戲設定：母卡依遊戲分開放（<根牌組>::<遊戲日文名稱>::Master），要先知道日文名稱才找得到。
        # Read the game first: masters are kept per game, so the Japanese title is needed to find them.
        async with corpus_async_session_factory() as game_session:
            game = await get_game_profile(game_session, args.game)
        master_deck_name = master_deck(settings.JP_VERB_PAIR_ROOT_DECK, game.title_ja_jp)

        logger.info(f"🔍 正在從 {master_deck_name} 抓取所有母卡片...")
        note_ids = await anki_client.find_notes(f'"deck:{master_deck_name}"')
        
        if not note_ids:
            logger.error(f"❌ 找不到任何母卡片！請確認 {master_deck_name} 中至少有一張卡片。")
            return
            
        logger.info(f"📦 總共找到 {len(note_ids)} 張母卡片。")
        
        # 為了保證每次執行結果的一致性，強制對 ID 進行排序
        note_ids.sort()

        # 同表層多讀表：掃母卡建構（不落設定檔），供 ES 候選的讀音查表過濾。
        # 判斷表由 JP_Common/judge_verb_readings.py 離線產生；表空時過濾為
        # no-op，生卡行為與現況相同（計畫 §3.3）。
        reading_filter = await ReadingFilter.create(anki_client, get_profile(PROJECT_JP_VERB_PAIR))

        # 表記兄弟：UniDic 把異體字統一到同一語彙素（揚げる/挙げる → lemma
        # 上げる、降りる → 下りる、点ける → 付ける、貯める → 溜める、
        # 穢す → 汚す），而驗證器「lemma 或 orthBase 任一相符」會讓規範表記
        # 的母卡吃掉變體表記的句子。以全部母卡表層為集合交驗證器擋下；集合
        # 為空時驗證器不做此檢查，行為與現況相同。
        _vp_profile = get_profile(PROJECT_JP_VERB_PAIR)
        _all_master_notes = await anki_client.get_notes_info(note_ids)
        _surfaces: set[str] = set()
        for _note in _all_master_notes:
            for _key in _vp_profile.master_verb_fields:
                _f = _note.fields.get(_key, {})
                _raw = _f.get("value", "") if isinstance(_f, dict) else (getattr(_f, "value", "") or "")
                for _surface, _ in _parse_verb_field(_raw):
                    _lemma = canonical_verb_lemma(_surface)
                    if _lemma:
                        _surfaces.add(_lemma)
        sibling_surfaces = frozenset(_surfaces)
        logger.info(f"🔤 表記兄弟集合: {len(sibling_surfaces)} 個母卡表層")
        
        # 從 .env 讀取每個動詞最大生成張數
        max_cards_per_verb = settings.JP_VERB_PAIR_MAX_CARDS_PER_VERB
        logger.info(f"⚙️ 每個動詞（自/他獨立計算）最大生成上限：{max_cards_per_verb} 張")
        
        async with corpus_async_session_factory() as session:
            # 遊戲設定從 game_profiles 讀（D9 的 H）：source_game 是 game_id（媒體前綴），
            # game_name_jp 是卡片與提示詞上的日文標題，es_source 是 ES 文件的 source 欄。
            # 資料夾不存在時直接中止（FileNotFoundError 由外層記錄後以結束碼 1 離開），
            # 不讓整批卡片都沒有音檔與頭像
            voice_dir, avatar_dir = require_media_dirs(game)
            source_game = game.game_id
            game_name_jp = game.title_ja_jp
            logger.info(f"🎮 遊戲: {game.game_id}（{game_name_jp}），語音 {voice_dir}，頭像 {avatar_dir}")
            # Lines of games in JP_OFFICIAL_ZH_GAMES use the official Chinese text; the LLM only fills gaps.
            # 台詞翻譯：列在 JP_OFFICIAL_ZH_GAMES 的遊戲改用官方繁體中文，缺的才讓 LLM 翻。
            official_zh = await official_zh_enabled(session, game.game_id, settings.official_zh_games)
            logger.info(f"🈶 台詞翻譯: {'官方繁體中文（缺的才由 LLM 翻）' if official_zh else '全部由 LLM 翻'} (JP_OFFICIAL_ZH_GAMES)")

            # 初始化生成管線模組
            dedup_manager = DedupManager(
                session=session,
                voice_dir=voice_dir,
                avatar_dir=avatar_dir,
                source_game=source_game,
                context_prev=settings.JP_VERB_PAIR_CONTEXT_PREV,
                context_next=settings.JP_VERB_PAIR_CONTEXT_NEXT,
                project=PROJECT_JP_VERB_PAIR,
                official_zh=official_zh,
            )

            # 啟動防線：DB 若仍有以假名擴展關鍵字或帶標音拼寫存放的 verb_lemma，
            # 正規拼寫查不到那些紀錄，會把已生成的句子當新句再做一張（2026-09-02
            # dry-run 實測 37 張）。必須先跑 canonicalize_verb_lemma.py 才能生成。
            # 判斷按母卡進行——同一字串可同時是 A 母卡的表層與 B 母卡的關鍵字。
            # Startup guard (per master): rows stored under keyword/furigana
            # spellings are invisible to canonical lookups and would be
            # regenerated.
            stale = await dedup_manager.repo.find_non_canonical_lemmas(
                session, load_keyword_map(), project=PROJECT_JP_VERB_PAIR,
            )
            if stale:
                logger.error("🛑 card_gen_log 仍有非正規拼寫的詞（term_key），繼續生成會產生重複卡：")
                for lemma, master_nid, count in stale:
                    logger.error(f"   '{lemma}'（母卡 {master_nid}）: {count} 筆")
                logger.error("   請先執行 python scripts/common/database/canonicalize_verb_lemma.py --execute，再重跑本腳本。")
                return

            api_client = BackendAPIClient(api_url, headers)
            uploader = AnkiMediaUploader(anki_client, voice_dir, avatar_dir, source_game)
            
            for idx, master_note_id in enumerate(note_ids, 1):
                logger.info("\n==================================================")
                logger.info(f"📝 處理母卡片 [{idx}/{len(note_ids)}] (ID: {master_note_id})")
                
                notes_info = await anki_client.get_notes_info([master_note_id])
                if not notes_info:
                    logger.warning(f"⚠️ 無法讀取母卡片 {master_note_id} 的資訊，跳過。")
                    continue
                    
                fields = notes_info[0].fields
                
                # 兼容不同格式的欄位值
                intransitive_field = fields.get("Intransitive_Word", fields.get("Intransitive", {}))
                intransitive = (
                    intransitive_field.get("value", "")
                    if isinstance(intransitive_field, dict)
                    else getattr(intransitive_field, 'value', '')
                )
                
                transitive_field = fields.get("Transitive_Word", fields.get("Transitive", {}))
                transitive = (
                    transitive_field.get("value", "")
                    if isinstance(transitive_field, dict)
                    else getattr(transitive_field, 'value', '')
                )
                
                if not intransitive and not transitive:
                    logger.warning("⚠️ 此母卡片沒有自動詞與他動詞，跳過。")
                    continue
                    
                # 分別處理自動詞與他動詞，獨立計算上限
                if intransitive:
                    # 取得目前 JSON 中已有的紀錄數量
                    intransitive_json_field = fields.get("Intransitive_Data_JSON", {})
                    intransitive_json_str = (
                        intransitive_json_field.get("value", "[]")
                        if isinstance(intransitive_json_field, dict)
                        else getattr(intransitive_json_field, 'value', '[]')
                    )
                    intransitive_list = AnkiJsonFieldManager.parse_field_string(intransitive_json_str)
                    intransitive_current_count = len(intransitive_list)
                    
                    logger.info(f"▶️ 開始處理 [自動詞] 欄位: {intransitive} (目前 JSON 中已有 {intransitive_current_count} 筆紀錄)")
                    new_cards = await process_verb_group(
                        anki_client=anki_client,
                        session=session,
                        dedup_manager=dedup_manager,
                        api_client=api_client,
                        uploader=uploader,
                        master_note_id=master_note_id,
                        raw_verb_str=intransitive,
                        max_cards=max_cards_per_verb,
                        game_name_jp=game_name_jp,
                        es_source=game.es_source,
                        current_count=intransitive_current_count,
                        global_limit=global_limit,
                        global_total=global_total,
                        dry_run=dry_run,
                        skip_narrator=skip_narrator,
                        verb_category="自動詞",
                        verb_stats=verb_stats,
                        dry_run_generated=dry_run_generated,
                        tagger=tagger,
                        validation_config=validation_config,
                        rejection_stats=rejection_stats,
                        filter_moan=filter_moan,
                        reading_filter=reading_filter,
                        sibling_surfaces=sibling_surfaces,
                    )
                    global_total += new_cards
                    if global_limit > 0 and global_total >= global_limit:
                        logger.info(f"🛑 已達到本次執行的全局生成上限 ({global_limit})，結束腳本。")
                        break
                    
                if transitive:
                    # 取得目前 JSON 中已有的紀錄數量
                    transitive_json_field = fields.get("Transitive_Data_JSON", {})
                    transitive_json_str = (
                        transitive_json_field.get("value", "[]")
                        if isinstance(transitive_json_field, dict)
                        else getattr(transitive_json_field, 'value', '[]')
                    )
                    transitive_list = AnkiJsonFieldManager.parse_field_string(transitive_json_str)
                    transitive_current_count = len(transitive_list)
                    
                    logger.info(f"▶️ 開始處理 [他動詞] 欄位: {transitive} (目前 JSON 中已有 {transitive_current_count} 筆紀錄)")
                    new_cards = await process_verb_group(
                        anki_client=anki_client,
                        session=session,
                        dedup_manager=dedup_manager,
                        api_client=api_client,
                        uploader=uploader,
                        master_note_id=master_note_id,
                        raw_verb_str=transitive,
                        max_cards=max_cards_per_verb,
                        game_name_jp=game_name_jp,
                        es_source=game.es_source,
                        current_count=transitive_current_count,
                        global_limit=global_limit,
                        global_total=global_total,
                        dry_run=dry_run,
                        skip_narrator=skip_narrator,
                        verb_category="他動詞",
                        verb_stats=verb_stats,
                        dry_run_generated=dry_run_generated,
                        tagger=tagger,
                        validation_config=validation_config,
                        rejection_stats=rejection_stats,
                        filter_moan=filter_moan,
                        reading_filter=reading_filter,
                        sibling_surfaces=sibling_surfaces,
                    )
                    global_total += new_cards
                    if global_limit > 0 and global_total >= global_limit:
                        logger.info(f"🛑 已達到本次執行的全局生成上限 ({global_limit})，結束腳本。")
                        break
                        
            logger.info("\n==================================================")
            mode_str = "DRY-RUN 預計" if dry_run else "實際"
            logger.info(f"📊 [{mode_str}統計] 本次執行新增的子卡片總數為: {global_total} 張")
            if verb_stats:
                logger.info("   [各動詞生成明細]")
                sorted_stats = sorted(verb_stats.items(), key=lambda item: item[1], reverse=True)
                max_key_len = max(len(k) for k in verb_stats.keys())
                for verb_key, count in sorted_stats:
                    padding = '　' * (max_key_len - len(verb_key))
                    logger.info(f"   - {verb_key}{padding} : {count:>3} 張")
            if rejection_stats:
                total_rejected = sum(rejection_stats.values())
                logger.info(f"\n   [token 級驗證拒絕明細] 共擋下 {total_rejected} 句")
                for stat_key, count in sorted(rejection_stats.items(), key=lambda x: x[1], reverse=True):
                    verb_part, reason = stat_key.split("|", 1)
                    logger.info(f"   - {verb_part}（{reason}） : {count:>3} 句")
            reading_filter.log_summary()

    except Exception as e:
        logger.error(f"💥 發生非預期嚴重錯誤，腳本提前終止: {e}")
        # sys.exit() 會自動觸發 finally 區塊
        sys.exit(1)
    finally:
        await anki_client.close()
        await dispose_corpus_engine()
        await dispose_elasticsearch_client()
        logger.info("🏁 資源已清理，腳本結束。")

if __name__ == "__main__":
    if sys.platform == 'win32':
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
