"""Anki model management service module.

Anki 模型管理服務模組。

This module merges responsibilities from the legacy anki_model_manager.py and import_model.py:
1. Read the LLM schema and field configuration from local model definition files (.json).
2. Assemble LLM structured output into AnkiConnect addNote payloads.
3. Provide pre-write guards such as deck existence checks and duplicate checks.

本模組整合了舊版 anki_model_manager.py 與 import_model.py 的職責：
1. 讀取本地模型定義檔 (.json) 中的 LLM Schema 與欄位配置。
2. 將 LLM 結構化輸出組裝為 AnkiConnect addNote 的 Payload。
3. 提供牌組存在性檢查與防重複驗證等前置防護功能。

Refactored from:
- old/Anki/utils/anki_model_manager.py
- old/Anki/utils/import_model.py

重構自：
- old/Anki/utils/anki_model_manager.py
- old/Anki/utils/import_model.py

Design principles:
- This module belongs to the Service layer; all communication with AnkiConnect goes through the injected
  AnkiClient (Infrastructure), strictly following Clean Architecture decoupling.
- It never creates its own httpx connections; all HTTP I/O is delegated to AnkiClient.

設計原則：
- 此模組屬於 Service 層，透過注入 AnkiClient (Infrastructure) 完成
  所有與 AnkiConnect 的通訊，嚴格遵守 Clean Architecture 解耦原則。
- 不自行建立 httpx 連線，所有 HTTP I/O 委託給 AnkiClient。
"""

import json
import logging
from pathlib import Path

from app.infrastructure.anki.search import field_term, note_type_term
from app.infrastructure.anki.client import AnkiActionError, AnkiClient, AnkiConnectError
from app.schemas.anki import (
    AnkiModelInfo,
    AnkiNote,
    AnkiNoteOptions,
)

logger = logging.getLogger(__name__)


class AnkiModelManager:
    """A manager for reading Anki model definition files, assembling LLM output, and submitting via AnkiConnect.

    管理 Anki 模型定義檔的讀取、LLM 輸出組裝與 AnkiConnect 提交。

    This class wraps the following core capabilities:
    - Read JSON schemas from the anki_models/ directory (for LLM structured output).
    - Convert the JSON data returned by the LLM into AnkiNote Pydantic models.
    - Submit new cards to Anki through AnkiClient, with full duplicate detection and error tracing.

    此類別封裝了以下核心能力：
    - 從 anki_models/ 目錄讀取 JSON Schema（供 LLM 結構化輸出使用）。
    - 將 LLM 回傳的 JSON 資料轉換為 AnkiNote Pydantic 模型。
    - 透過 AnkiClient 提交新卡片到 Anki，包含完整的重複檢測與錯誤追蹤。

    Attributes:
        _model_dir: the directory containing the JSON model definition files
            存放 JSON 模型定義檔的資料夾路徑
        _anki_client: the injected async AnkiConnect client
            注入的非同步 AnkiConnect 客戶端
    """

    #: The default model directory: an absolute path anchored at the package location (backend/app/anki_models).
    #: The legacy default was "./anki_models" relative to the CWD, which, when started from another directory,
    #: read from (and auto-created) an empty anki_models folder in the wrong place.
    #: 預設模型目錄：錨定於套件位置（backend/app/anki_models）的絕對路徑。
    #: 舊版預設為相對 CWD 的 "./anki_models"，從其他目錄啟動時會在
    #: 錯誤位置讀取（並自動建立）空的 anki_models 資料夾。
    DEFAULT_MODEL_DIR: Path = Path(__file__).resolve().parents[1] / "anki_models"

    def __init__(
        self,
        anki_client: AnkiClient,
        model_dir: str | Path | None = None,
    ) -> None:
        """Initialize the manager.

        初始化管理器。

        Note:
            When the directory does not exist, only a warning is logged; it is no longer created automatically,
            because this class only reads model assets and the legacy automatic mkdir once created empty folders
            under the wrong CWD.

            目錄不存在時只記 warning、不再自動建立——本類別是模型資產的
            讀取者，舊版的自動 mkdir 曾在錯誤的 CWD 下生出空資料夾。

        Args:
            anki_client: the injected AnkiClient instance, used for all AnkiConnect communication
                注入的 AnkiClient 實例，用於所有 AnkiConnect 通訊
            model_dir: the directory of model definition files; when omitted, ``DEFAULT_MODEL_DIR`` is used (an
                absolute path unaffected by the startup CWD)
                存放模型定義檔的資料夾路徑；未提供時使用
                ``DEFAULT_MODEL_DIR``（絕對路徑，不受啟動 CWD 影響）
        """
        self._model_dir = (
            Path(model_dir) if model_dir is not None else self.DEFAULT_MODEL_DIR
        )
        self._anki_client = anki_client

        if not self._model_dir.exists():
            logger.warning(
                "模型資料夾不存在: %s（將視為無可用模型；"
                "請確認部署資產或 model_dir 參數是否正確）",
                self._model_dir,
            )

    # ========================================================================
    # Schema 讀取
    # ========================================================================

    def get_model_schema(self, model_file_name: str) -> dict[str, object]:
        """Read an Anki model definition JSON Schema from local disk.

        從本地讀取 Anki 模型定義 JSON Schema。

        Two formats are supported:
        1. The file root is the JSON Schema itself (simple models, such as AI_QA_Dark.json).
        2. A composite definition containing an 'llm_schema' key (such as TOEIC_Coach_Dark.json); the llm_schema
           sub-object is then extracted as the LLM's response_format.

        支援兩種格式：
        1. 根目錄即為 JSON Schema（簡易模型，如 AI_QA_Dark.json）。
        2. 包含 'llm_schema' 鍵值的複合定義檔（如 TOEIC_Coach_Dark.json），
           此時會提取 llm_schema 子物件作為 LLM 的 response_format。

        Args:
            model_file_name: the JSON file name, for example 'TOEIC_Coach_Dark.json'
                JSON 檔案名稱，例如 'TOEIC_Coach_Dark.json'

        Returns:
            a dict holding the JSON Schema definition, usable directly as the LLM's response_format parameter
            包含 JSON Schema 定義的字典，可直接用於 LLM 的 response_format 參數

        Raises:
            FileNotFoundError: if the file cannot be found
                若找不到對應檔案
            ValueError: if the JSON is invalid
                若 JSON 格式無效
        """
        file_path = self._model_dir / model_file_name
        if not file_path.is_file():
            logger.error("找不到名為 %s 的模型定義檔。", file_path)
            raise FileNotFoundError(f"找不到檔案: {file_path}")

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data: dict[str, object] = json.load(f)

                # 判斷是否為複合定義檔（含有 llm_schema 巢狀結構）
                if "llm_schema" in data and isinstance(
                    data["llm_schema"], dict
                ):
                    logger.info(
                        "檢測到複合模型定義檔，提取 llm_schema: %s",
                        model_file_name,
                    )
                    return dict(data["llm_schema"])

                logger.info(
                    "讀取標準模型 Schema: %s", model_file_name
                )
                return data

        except json.JSONDecodeError as decode_error:
            logger.error(
                "模型定義檔 %s 無效，請檢查 JSON 格式。", file_path
            )
            raise ValueError(f"無效的 JSON 檔案: {decode_error}")

    def get_model_fields(self, model_file_name: str) -> list[str]:
        """Read the inOrderFields field list from a model definition file.

        從模型定義檔中讀取 inOrderFields 欄位清單。

        Args:
            model_file_name: the JSON file name
                JSON 檔案名稱

        Returns:
            the field names, in order
            欄位名稱字串列表，按順序排列

        Raises:
            FileNotFoundError: if the file cannot be found
                若找不到對應檔案
            ValueError: if the JSON is invalid or inOrderFields is missing or not a list
                若 JSON 格式無效，或缺少 inOrderFields 陣列
        """
        file_path = self._model_dir / model_file_name
        if not file_path.is_file():
            raise FileNotFoundError(f"找不到檔案: {file_path}")

        with open(file_path, "r", encoding="utf-8") as f:
            data: dict[str, object] = json.load(f)

        if "inOrderFields" not in data or not isinstance(
            data["inOrderFields"], list
        ):
            raise ValueError(
                f"模型定義檔 {model_file_name} 缺少 'inOrderFields' 陣列"
            )

        return [str(item) for item in data["inOrderFields"]]

    # ========================================================================
    # LLM 輸出 -> AnkiNote 組裝
    # ========================================================================

    def create_note_from_llm_response(
        self,
        deck_name: str,
        model_name: str,
        llm_response: dict[str, object],
        tags: list[str] | None = None,
    ) -> AnkiNote:
        """Convert LLM structured output into an AnkiNote Pydantic model.

        將 LLM 結構化輸出轉換為 AnkiNote Pydantic 模型。

        Array and object fields returned by the LLM are serialized with json.dumps into valid JSON strings, so the
        JavaScript in the Anki card can parse and render them correctly. Other non-string values are converted with
        ``str()``. The note disallows duplicates within this deck.

        對於 LLM 回傳的陣列、物件欄位，會透過
        json.dumps 序列化為合法 JSON 字串，讓 Anki 卡片內的
        JavaScript 能夠正確解析與渲染。其他非字串值以 ``str()`` 轉換。筆記不允許在此牌組內重複。

        Args:
            deck_name: the target deck name
                目標牌組名稱
            model_name: the target model (note type) name
                目標模型（筆記類型）名稱
            llm_response: the structured JSON dict returned by the LLM
                LLM 回傳的結構化 JSON 字典
            tags: the tags attached to the card; ``None`` means no tags
                附加至卡片的標籤列表；``None`` 表示不加標籤

        Returns:
            the validated AnkiNote Pydantic model instance
            驗證後的 AnkiNote Pydantic 模型實例
        """
        # 利用 json.dumps 確保非字串欄位被轉為合法 JSON 字串，
        # 這是因為 Anki 的欄位只接受純字串，而卡片模板中的 JS
        # 會透過 JSON.parse() 解析這些序列化後的結構化資料。
        fields_data: dict[str, str] = {}
        for key, value in llm_response.items():
            if isinstance(value, (dict, list)):
                fields_data[str(key)] = json.dumps(
                    value, ensure_ascii=False
                )
            else:
                fields_data[str(key)] = str(value)

        options = AnkiNoteOptions(
            allowDuplicate=False,
            duplicateScope="deck",
            duplicateScopeOptions={
                "deckName": deck_name,
                "checkChildren": False,
                "checkAllModels": False,
            },
        )

        note = AnkiNote(
            deckName=deck_name,
            modelName=model_name,
            fields=fields_data,
            tags=tags or [],
            options=options,
        )

        logger.debug("成功建立 AnkiNote 模型: %s", model_name)
        return note

    # ========================================================================
    # AnkiConnect 提交操作
    # ========================================================================

    async def submit_note(self, note: AnkiNote) -> int:
        """Submit an AnkiNote to AnkiConnect, with smart detection of duplicate cards.

        提交 AnkiNote 到 AnkiConnect，並包含重複卡片的智能偵測。

        When AnkiConnect reports a duplicate error, the deck holding the duplicate card is looked up automatically,
        giving a detailed error message that helps the user locate the problem.

        當 AnkiConnect 回報 duplicate 錯誤時，會自動反查重複卡片
        所在的牌組，提供詳細的錯誤訊息幫助使用者定位問題。

        Args:
            note: the validated AnkiNote model instance
                已驗證的 AnkiNote 模型實例

        Returns:
            the note ID Anki returns after creating it
            成功建立後 Anki 回傳的筆記 ID

        Raises:
            AnkiConnectError: if AnkiConnect returns an error (with the enriched duplicate information when
                available)
                若 AnkiConnect 回傳錯誤（包含增強的重複偵測資訊）
            RuntimeError: if AnkiConnect returns a null result
                若 AnkiConnect 回傳 null result
        """
        logger.info(
            "準備提交筆記至 [%s] 牌組，模型: [%s]",
            note.deckName,
            note.modelName,
        )

        try:
            result = await self._anki_client.add_note(note)
        except AnkiConnectError as e:
            # 若為 duplicate 錯誤，嘗試反查重複卡片所在牌組
            if "duplicate" in e.message.lower():
                detailed = await self._lookup_duplicate_location(note)
                if detailed:
                    logger.error(detailed)
                    # Anki 有回應、拒絕了這張卡：維持「動作被拒」的類型
                    # Anki answered and refused this note: keep the "rejected" kind.
                    raise AnkiActionError(detailed) from e
            raise

        if result is None:
            raise RuntimeError(
                "AnkiConnect returned null result without error message."
            )

        logger.info("提交成功，獲取筆記 ID: %d", result)
        return result

    async def _lookup_duplicate_location(
        self, note: AnkiNote
    ) -> str | None:
        """Look up the deck holding the duplicate card after adding a note hits a duplicate error.

        當新增筆記遭遇重複錯誤時，反查重複卡片的所在牌組。

        Search with the same condition Anki uses to detect duplicates: the same note type and an identical first
        field as defined by the model (the value escaped literally), then trace the names of the decks it belongs
        to, helping the user find the source of the conflict quickly. Best effort: any failure returns ``None`` and
        the caller keeps the original duplicate error. Note that Anki strips HTML when comparing duplicates, while
        a field search compares the raw content, so a field containing HTML may not be found (logged at INFO).

        以 Anki 判定重複的條件反查：同筆記類型、且模型定義的第一個欄位完全相同（值照字面跳脫），
        再追溯其所屬的牌組名稱，幫助使用者快速找到衝突來源。盡力而為：任何失敗都回傳 None，
        呼叫端保留原本的重複錯誤。注意 Anki 比對重複時會去掉 HTML，欄位搜尋則比對原始內容，
        所以欄位帶 HTML 時可能查不到（記 INFO）。

        Args:
            note: the note that triggered the duplicate error
                觸發重複錯誤的筆記

        Returns:
            an error message with the duplicate card's detailed location, or ``None`` if the lookup fails or finds
            nothing
            包含重複卡片詳細位置的錯誤訊息字串，若查找失敗或查無結果則回傳 ``None``
        """
        if not note.fields:
            return None
        query = ""
        # 盡力而為：反查只是讓錯誤訊息更詳細，任何失敗都退回原本的重複錯誤，不能蓋掉它
        try:
            # Anki 的重複判定是「同筆記類型、第一個欄位相同」：照同樣條件完全比對（值照字面跳脫）。
            # 第一個欄位以模型定義為準——note.fields 的順序可能跟著 LLM 回應走
            field_names = await self._anki_client.get_model_field_names(note.modelName)
            first_field_name = field_names[0] if field_names else next(iter(note.fields))
            first_field_val = note.fields.get(first_field_name, "")
            if not first_field_val:
                logger.info("反查重複卡片：第一個欄位 %s 是空的，不反查", first_field_name)
                return None
            query = f"{note_type_term(note.modelName)} {field_term(first_field_name, first_field_val)}"
            note_ids = await self._anki_client.find_notes(query)

            if not note_ids:
                logger.info("反查重複卡片查無結果（query=%s）", query)
                return None

            notes_info = await self._anki_client.get_notes_info(
                notes=note_ids
            )
            decks: set[str] = set()

            for n_info in notes_info:
                if n_info.cards:
                    cards_info = await self._anki_client.get_cards_info(
                        [n_info.cards[0]]
                    )
                    if cards_info and isinstance(cards_info[0], dict):
                        deck_name = cards_info[0].get("deckName")
                        if deck_name:
                            decks.add(str(deck_name))

            if decks:
                deck_list_str = ", ".join(decks)
                return (
                    f"單字/內容 '{first_field_val}' 已經存在！\n"
                    f"👉 本地 Anki 搜尋: nid:{note_ids[0]}\n"
                    f"👉 所屬牌組: [{deck_list_str}]"
                )
            logger.info("反查重複卡片：找到筆記 %s 但取不到牌組（query=%s）", note_ids, query)

        except Exception:  # noqa: BLE001 - 見上方說明，失敗時回傳 None 保留原錯誤
            logger.warning("反查重複卡片所在牌組失敗（query=%s）", query, exc_info=True)

        return None

    # ========================================================================
    # 牌組存在性檢查
    # ========================================================================

    async def ensure_deck_exists(self, deck_name: str) -> None:
        """Check whether the target deck exists, and create it automatically if not.

        檢查目標牌組是否存在，若否則自動建立。

        Designed to be called before sending an expensive LLM request, to avoid discovering only after generating
        the card content that the target deck does not exist.

        設計為在發送昂貴的 LLM 請求之前呼叫，避免生成完卡片內容
        後才發現目標牌組不存在的窘境。

        Args:
            deck_name: the name of the deck the card is expected to go into
                預期所在的目標牌組名稱

        Raises:
            AnkiConnectError: if the deck list cannot be fetched
                若無法取得牌組清單
            RuntimeError: if the target deck cannot be created automatically
                若無法自動建立目標牌組
        """
        logger.info("檢查目標牌組是否存在: %s", deck_name)

        decks = await self._anki_client.get_deck_names()
        if deck_name in decks:
            return

        logger.warning(
            "牌組 '%s' 不存在，即將自動建立...", deck_name
        )

        try:
            await self._anki_client.create_deck(deck=deck_name)
            logger.info("✅ 成功建立牌組 '%s'", deck_name)
        except Exception as e:
            err_msg = (
                f"無法自動建立目標牌組 '{deck_name}'！錯誤: {e}"
            )
            logger.error(err_msg)
            raise RuntimeError(err_msg)

    # ========================================================================
    # 防重複前置檢查
    # ========================================================================

    async def can_add_note(
        self,
        deck_name: str,
        model_name: str,
        fields: dict[str, str],
    ) -> bool:
        """Check whether the given note can be added safely (no duplicate, and both the deck and model exist).

        檢查給定筆記是否可以安全新增（不重複且牌組/模型皆存在）。

        Designed to be called before sending an expensive LLM request, first confirming that Anki is reachable and
        avoiding generating duplicate cards, to save API cost. Fields the local model definition declares but
        ``fields`` omits are filled with empty strings before the check.

        設計為在發送昂貴的 LLM 請求之前呼叫，先確認 Anki 的存取性
        以及避免重複生卡，節省 API 成本。檢查前會把本地模型定義有、``fields`` 沒給的欄位補上空字串。

        Args:
            deck_name: the target deck name
                目標牌組名稱
            model_name: the target model name
                目標模型名稱
            fields: the fields used for the check; should contain at least the primary field
                用來檢測的欄位字典，建議至少包含 Primary Field

        Returns:
            ``True`` if the note can be added; ``False`` if Anki rejects it (likely a duplicate or a model mismatch)
            or returns no result
            ``True`` 若可以新增；``False`` 若 Anki 拒絕（可能為重複或模型設定不符）或沒有回傳結果

        Raises:
            AnkiConnectError: if the AnkiConnect request fails
                若 AnkiConnect 請求失敗
        """
        logger.info(
            "先期檢查是否可以新增筆記: [%s] at [%s]",
            model_name,
            deck_name,
        )
        
        # 取得模型所有定義的欄位，並補齊空字串
        # AnkiConnect 的 canAddNotes 若發現欄位缺失，會直接回傳 False (被誤認為重複)
        full_fields = {}
        all_models = self.list_available_models()
        target_model = next((m for m in all_models if m.model_name == model_name), None)
        if target_model and target_model.fields:
            for f in target_model.fields:
                full_fields[f] = ""
        
        # 覆蓋傳入的測試欄位 (通常是 Primary Field)
        full_fields.update(fields)

        notes_to_check: list[dict[str, object]] = [
            {
                "deckName": deck_name,
                "modelName": model_name,
                "fields": full_fields,
                "options": {
                    "allowDuplicate": False,
                    "duplicateScope": "deck",
                    "duplicateScopeOptions": {
                        "deckName": deck_name,
                        "checkChildren": False,
                        "checkAllModels": False,
                    },
                },
            }
        ]

        results = await self._anki_client.can_add_notes(notes_to_check)
        if results and len(results) > 0:
            can_add = bool(results[0])
            if not can_add:
                logger.warning(
                    "Anki 拒絕新增此卡片 (可能為重複或模型設定不符)。"
                )
            return can_add
        return False



    # ========================================================================
    # 模型查詢（Model Discovery）
    # ========================================================================

    def list_available_models(self) -> list[AnkiModelInfo]:
        """Scan the model definition directory and return summary information for every available model.

        掃描模型定義目錄，回傳所有可用模型的摘要資訊。

        Read each .json file in the anki_models/ directory, parse its modelName, inOrderFields and llm_schema
        fields, and assemble a list of AnkiModelInfo Pydantic models. A file that cannot be read or parsed is
        logged as a warning and skipped.

        逐一讀取 anki_models/ 目錄下的 .json 檔案，
        解析其 modelName、inOrderFields 與 llm_schema 欄位，
        組裝為 AnkiModelInfo Pydantic 模型列表。無法讀取或解析的檔案記 warning 後跳過。

        Returns:
            the AnkiModelInfo instances, sorted by file name; an empty list if the directory does not exist
            AnkiModelInfo 模型實例列表，按檔名排序；目錄不存在時為空串列
        """
        models: list[AnkiModelInfo] = []

        if not self._model_dir.exists():
            logger.warning("模型目錄不存在: %s", self._model_dir)
            return models

        for json_path in sorted(self._model_dir.glob("*.json")):
            try:
                with open(json_path, "r", encoding="utf-8") as f:
                    data: dict[str, object] = json.load(f)

                model_name = str(data.get("modelName", json_path.stem))
                fields_raw = data.get("inOrderFields", [])
                fields = (
                    [str(item) for item in fields_raw]
                    if isinstance(fields_raw, list)
                    else []
                )
                has_llm_schema = (
                    "llm_schema" in data
                    and isinstance(data["llm_schema"], dict)
                )

                models.append(
                    AnkiModelInfo(
                        model_name=model_name,
                        model_file_name=json_path.name,
                        fields=fields,
                        has_llm_schema=has_llm_schema,
                    )
                )
            except (json.JSONDecodeError, OSError) as err:
                logger.warning(
                    "解析模型定義檔 %s 時發生錯誤，跳過: %s",
                    json_path.name,
                    err,
                )

        logger.info("掃描完成，共發現 %d 個可用模型定義。", len(models))
        return models

    def get_model_detail(
        self, model_file_name: str
    ) -> dict[str, object]:
        """Get the full definition of a single model.

        取得單一模型的完整定義資訊。

        Return the complete content of the JSON definition file, including every field such as modelName,
        inOrderFields and llm_schema.

        回傳 JSON 定義檔的完整內容，包含 modelName、inOrderFields、
        llm_schema 等所有欄位。

        Args:
            model_file_name: the JSON file name, for example 'TOEIC_Coach_Dark.json'
                JSON 檔案名稱，例如 'TOEIC_Coach_Dark.json'

        Returns:
            the full JSON dict of the model definition file
            模型定義檔的完整 JSON 字典

        Raises:
            FileNotFoundError: if the file cannot be found
                若找不到對應檔案
            ValueError: if the JSON is invalid
                若 JSON 格式無效
        """
        file_path = self._model_dir / model_file_name
        if not file_path.is_file():
            logger.error("找不到名為 %s 的模型定義檔。", file_path)
            raise FileNotFoundError(f"找不到檔案: {file_path}")

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data: dict[str, object] = json.load(f)
            logger.info("讀取模型詳情: %s", model_file_name)
            return data
        except json.JSONDecodeError as decode_error:
            logger.error(
                "模型定義檔 %s 無效，請檢查 JSON 格式。", file_path
            )
            raise ValueError(f"無效的 JSON 檔案: {decode_error}")

    # ========================================================================
    # AnkiWeb 同步
    # ========================================================================

    async def sync_to_ankiweb(self) -> None:
        """Ask the Anki desktop client to sync with AnkiWeb.

        請求 Anki 桌面端執行同步至 AnkiWeb 動作。

        Uses the ``AnkiClient.sync()`` defaults: skipped if synced within the last 10 seconds (debounce), and a
        failure is only logged as a warning and **never raised**, so the caller cannot tell whether the sync
        succeeded. When the result matters (for example a manual sync by the user), call
        ``AnkiClient.sync(raise_errors=True, force=True)`` instead, as ``POST /anki/sync`` does.

        沿用 ``AnkiClient.sync()`` 的預設：10 秒內同步過就跳過（防抖），失敗只記 warning、
        **不會拋錯**，所以呼叫端無法得知同步是否成功。需要知道結果時（例如使用者手動同步）
        改呼叫 ``AnkiClient.sync(raise_errors=True, force=True)``，如 ``POST /anki/sync``。
        """
        logger.info("正在請求 Anki 執行同步作業 (Sync)...")
        await self._anki_client.sync()
        logger.info("AnkiWeb 同步指令已成功發送並完成。")
