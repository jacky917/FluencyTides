"""Dedicated handler and creator module for Japanese intransitive/transitive verb pair (JP_VerbPair) cards.

日文自動詞/他動詞對（JP_VerbPair）卡片專屬的 handler 與 creator 模組。

Holds the handler of the master and Cloze cards once they exist, and the creator that generates Context and
Cloze child cards from game or novel dialog, writes example items back into the master card's JSON, and creates
graph relations. The Context cards it writes belong to the shared ``jp_context`` handler (``context.py``).

放母卡與 Cloze 卡建好之後的 handler，以及建卡的 creator：由遊戲/小說台詞生成 Context 與 Cloze 子卡片、
回寫母卡片 JSON 範例，並建立圖譜關聯。它寫出的 Context 卡歸共用的 ``jp_context`` handler（``context.py``）。
"""

import json
import logging
import re
from typing import override, TYPE_CHECKING

from pydantic import ValidationError

from app.services.task_handlers.base import BaseHandler
from app.services.task_handlers.capabilities import (
    CreateCapability,
    CreatorCapabilities,
    GraphCapability,
    HandlerCapabilities,
    Operation,
)
from app.services.task_handlers.creator import BaseCreator
from app.services.task_handlers.registry import register_creator, register_handler
from app.services.task_handlers.shared.cloze_positioning import position_cloze
from app.services.task_handlers.shared.child_card_system import child_card_system_prompt
from app.infrastructure.utils.id_generator import generate_unique_card_id
from app.core.dependencies import get_template_engine
from app.infrastructure.llm.routing import route
from app.infrastructure.anki.json_modifier import AnkiJsonFieldManager
from app.services.task_handlers.shared.anki_transaction import AnkiNoteTransaction
from app.services.task_handlers.shared.official_translation import (
    assemble_child_translations,
    format_context_line,
    prompt_flags,
)
from app.infrastructure.utils.llm_logger import log_llm_failure
from app.schemas.relation import CardRelationCreate

if TYPE_CHECKING:
    from app.services.card_service import CardService
    from app.services.relation_service import RelationService

logger = logging.getLogger(__name__)

# 圖譜關聯寫進語料庫 rel_links 時的建立者與 attrs.card_type（與 card_gen_log.card_type 一致）。
# created_by / attrs.card_type of the relations this module's creator writes to rel_links.
CARD_TYPE = "jp_verb_pair"

# LLM 用途鍵（生效設定的解析見 app.infrastructure.llm.routing）
CHILD_CARD_LLM = route("jp_verb_pair", "自他動詞子卡生成", capabilities={"llm"})

@register_handler
class JPVerbPairHandler(BaseHandler):
    """Dedicated handler for Japanese intransitive/transitive verb pairs.

    日文自動詞他動詞對專屬處理器。
    """

    # 母卡 JSON 與查重紀錄互相參照，網頁只能檢視（handlers 計畫書 D4）；子卡的建立見 JPVerbPairCreator
    CAPABILITIES = HandlerCapabilities(
        update_fields=Operation(reason="由本機批次腳本管理，網頁只能檢視"),
        delete=Operation(
            reason="由本機批次腳本管理；刪除請用 scripts/local_anki/JP_VerbPair/delete_child_cards.py"
            "（會一併更新母卡 JSON 與查重紀錄）"
        ),
        graph=GraphCapability(reason="尚未實作"),
    )

    @property
    @override
    def handler_name(self) -> str:
        """The handler name used in URLs.

        處理器名稱，出現在網址裡。
        """
        return "jp_verb_pair"

    @property
    @override
    def title(self) -> str:
        """The Chinese display title.

        中文名稱。
        """
        return "自他動詞"

    @property
    @override
    def supported_models(self) -> list[str]:
        """The Anki note types this handler owns.

        這個處理器負責的 Anki 筆記類型。

        Context cards use the ``JP_Context_Dark`` model shared with JP_CoreVerb, so they belong to the shared
        ``jp_context`` handler (``context.py``), not here.

        Context 卡使用與 JP_CoreVerb 共用的 ``JP_Context_Dark`` 模型，所以歸共用的 ``jp_context`` handler
        （``context.py``），不在這裡。
        """
        return ["JP_VerbPair_Master_Dark", "JP_VerbPair_Cloze_Dark"]


@register_creator
class JPVerbPairCreator(BaseCreator):
    """Creates intransitive/transitive verb pair child cards (Context and Cloze) from local batch scripts.

    由本機批次腳本建立自他動詞的子卡（Context 與 Cloze）。

    The Context cards it writes belong to the shared ``jp_context`` handler; the Cloze cards belong to
    ``jp_verb_pair``. The service layer (web and TG) cannot create these cards.

    它寫出的 Context 卡歸共用的 ``jp_context`` handler，Cloze 卡歸 ``jp_verb_pair``。服務層（網頁與 TG）不能建這些卡。
    """

    HANDLER = "jp_verb_pair"
    # 子卡由本機批次腳本產生（handlers 計畫書 D7）
    CAPABILITIES = CreatorCapabilities(
        create=CreateCapability(channels=("script",), reason="子卡由本機批次腳本 generate_child_cards.py 產生"),
    )
    PRODUCES = ("JP_Context_Dark", "JP_VerbPair_Cloze_Dark")

    @property
    @override
    def creator_name(self) -> str:
        """The creator name, also the handler it is listed under in ``GET /handlers``.

        creator 名稱，也是它在 ``GET /handlers`` 裡列在底下的 handler。
        """
        return "jp_verb_pair"

    @override
    async def execute_generate(self, card_service: "CardService", relation_service: "RelationService", parameters: dict) -> dict:
        """Generate Context and Cloze child cards from text and append the result to the master card's JSON.

        根據文本生成 Context 和 Cloze 子卡片，並將結果追加至母卡片 JSON 中。

        The two child cards and the master JSON write-back are rolled back together if any of them fails. A
        failure to create the graph relations afterwards does not raise; it is reported as
        ``relation_failed``.

        兩張子卡與母卡 JSON 回寫任一步失敗時一起回滾。之後建立圖譜關聯失敗不會拋錯，改以
        ``relation_failed`` 回報。

        Args:
            card_service: the card service
                卡片服務
            relation_service: the relation service
                關聯服務
            parameters: the generation parameters; master_note_id, deck_name, target_verb, and
                context_dialogue are required, source_game is optional (added as a ``Game::`` tag when given)
                生成參數，需包含 master_note_id / deck_name / target_verb / context_dialogue；source_game 選填
                （有值時加上 ``Game::`` 標籤）

        Returns:
            a dict with context_note_id, cloze_note_id, kept_dialog, llm_model, and relation_failed
            包含 context_note_id、cloze_note_id、kept_dialog、llm_model、relation_failed 的字典

        Raises:
            ClozePositioningError: if cloze positioning fails
                若挖空定位失敗
            ValueError: if a required parameter is missing, no sentence is marked as the target, the deck or
                the master card does not exist, or the LLM output fails
                若參數缺漏、沒有標記目標句、牌組不存在、母卡不存在或 LLM 產出失敗
        """
        master_note_id = parameters.get("master_note_id")
        deck_name = parameters.get("deck_name")
        target_verb = parameters.get("target_verb")
        source_game = parameters.get("source_game")
        context_dialogue = parameters.get("context_dialogue", [])

        if not all([master_note_id, deck_name, target_verb, context_dialogue]):
            raise ValueError("缺少必要的參數：master_note_id, deck_name, target_verb, context_dialogue")

        # 1. 解析 context_dialogue 陣列
        # 從中找出被標記為 target 的句子，並建立提供給 LLM 的乾淨文本
        target_sentence = ""
        # 從上下文尋找目標句的對應資料 (對齊人名、音檔)
        target_speaker = "-"
        target_avatar = "none"
        target_audio = ""
        target_audio_filename = ""
        for block in context_dialogue:
            if block.get("is_target"):
                target_speaker = block.get("speaker", "-")
                target_avatar = block.get("avatar", "none")
                target_audio = block.get("audio", "")
                break
        
        if target_audio:
            sm = re.search(r'\[sound:(.+?)\]', target_audio)
            if sm:
                target_audio_filename = sm.group(1)
        
        clean_lines = []
        for i, block in enumerate(context_dialogue):
            text = block.get("text", "")
            is_target = block.get("is_target", False)

            clean_lines.append(format_context_line(i, block))
            
            if is_target:
                target_sentence = text

        if not target_sentence:
            raise ValueError("context_dialogue 陣列中沒有任何被標記為 is_target 的對話。")

        clean_context_text = "\n".join(clean_lines)

        logger.info("成功解析目標句標記，目標句: %s", target_sentence)

        # 2. 預檢邏輯
        decks = await card_service.anki_client.get_deck_names()
        if deck_name not in decks:
            raise ValueError(f"目標牌組 '{deck_name}' 不存在，請確認後再試")
            
        try:
            master_note = await card_service.get_note(master_note_id)
        except Exception as e:
            raise ValueError(f"找不到指定的母卡片 ID: {master_note_id}") from e

        # 3. Jinja2 渲染與 LLM 呼叫
        # Blocks without an official Chinese translation are the only ones the LLM translates.
        # 只有沒有官方中文的塊才請 LLM 翻譯。
        flags = prompt_flags(context_dialogue)
        template_engine = get_template_engine()
        prompt_text = template_engine.render(
            "prompts/anki/JP_VerbPair_Child.j2",
            **flags,
            target_verb=target_verb,
            source_game=source_game,
            context_text=clean_context_text,
            target_sentence=target_sentence
        )

        from app.schemas.llm.jp_verb_pair import ChildCardGenerationResult
        llm_client = await CHILD_CARD_LLM.client()
        try:
            schema = ChildCardGenerationResult.model_json_schema()
            raw_result = await llm_client.generate_structured_data(
                system_prompt=child_card_system_prompt(source_game),
                user_prompt=prompt_text,
                response_schema=schema,
                # 世界觀在系統提示裡，同一款遊戲的每張卡都一樣，請模型商快取
                # The worldview sits in the system prompt, identical for every card of one game: let the provider cache it.
                cache_system_prompt=bool(source_game),
            )
        except Exception as e:
            raise ValueError(f"LLM 產出失敗: {e}") from e
        try:
            llm_result = ChildCardGenerationResult.model_validate(raw_result.parsed_data)
        except ValidationError as e:
            # Keep the raw response, otherwise a missing or malformed field is hard to trace.
            # 留下原始回應，否則很難追查是哪個欄位漏掉或格式不符。
            log_llm_failure(
                task_name="JP_VerbPair_Child",
                model_name=raw_result.model_name,
                prompt=prompt_text,
                raw_response=raw_result.raw_content,
                error_detail=f"回應不符合 schema: {e}",
            )
            raise ValueError(f"LLM 產出失敗: {e}") from e

        # 4. 在 Python 中組裝確定性的對話結構 (Deterministic Dialog)
        # Official translations always win; the LLM only fills the blocks that have none, and
        # kept_range decides which lines stay on the card.
        # 官方中文一律優先，LLM 只補沒有官方中文的塊；卡片保留哪幾句由 kept_range 決定。
        kept = llm_result.context.kept_range
        translations = assemble_child_translations(
            context_dialogue,
            [(item.id, item.translation) for item in llm_result.context.dialog_translations],
            (kept.start_id, kept.end_id),
            llm_result.cloze.translation,
        )
        dialog_turns = translations.dialog_turns

        # 4. 處理 Cloze 挖空定位（在建立任何卡片之前先驗證）
        # 採用 fail-fast 策略：先確認挖空定位成功，再建立 Context 與 Cloze 卡片。
        # 這樣可以避免當 LLM 產出的 cloze_blanks 無法匹配原文時，
        # 產生孤兒 Context 卡片或內容損壞的 Cloze 卡片。
        #
        # LLM 負責「決定挖空哪裡」(提供要挖空的子字串清單)，
        # Python 負責「精準執行挖空」(在原文中定位並替換)，
        # 徹底消除 LLM 自行改寫原文的風險。
        # 定位策略（右往左定位、助詞剝除 Fallback、整體匹配 Fallback、
        # 全數失敗拋 ClozePositioningError）皆封裝於共用模組
        # shared/cloze_positioning.py，與 JP_CoreVerb 的 creator 共用。
        cloze_sentence, full_sentence_html = position_cloze(
            target_sentence,
            llm_result.cloze.cloze_blanks,
            llm_result.cloze.target_particle_verb,
            task_name="JP_VerbPair_Cloze",
            model_name=raw_result.model_name,
            prompt_text=prompt_text,
            raw_response=raw_result.raw_content,
        )

        # 5. 建立 Context 子卡片（只有在 Cloze 挖空驗證通過後才會執行到這裡）
        context_deck_name = f"{deck_name}::Context"
        context_card_uuid = generate_unique_card_id()
        context_fields = {
            "Card_ID": context_card_uuid,
            "Master_Note_ID": str(master_note_id),
            "Summary": llm_result.context.summary,
            "Dialog_JSON": json.dumps(dialog_turns, ensure_ascii=False)
        }
        llm_tag = f"LLM::{raw_result.model_name}"
        tags = ["FluencyTides::Generated", f"Game::{source_game}", llm_tag] if source_game else ["FluencyTides::Generated", llm_tag]
        
        # S003 修復：Context 卡、Cloze 卡與母卡 JSON 回寫屬同一組不可分割的
        # 產出。任一步失敗（含 S001 修復後 append_to_list 會對損毀欄位主動
        # 拋錯）時，補償式交易會反序刪除已建立的子卡，避免母卡無引用的孤兒卡。
        # S003 fix: the Context note, the Cloze note and the master JSON
        # write-back form one indivisible unit. If any step fails (including
        # append_to_list now raising on corrupted fields after the S001 fix),
        # the compensating transaction deletes the created child notes in
        # reverse, preventing orphans the master never references.
        async with AnkiNoteTransaction(card_service) as tx:
            new_context_id = await tx.create_note(
                deck_name=context_deck_name,
                model_name="JP_Context_Dark",
                fields=context_fields,
                tags=tags,
                allow_duplicate=True
            )

            # 6. 建立 Cloze 子卡片
            cloze_deck_name = f"{deck_name}::Cloze"
            cloze_card_uuid = generate_unique_card_id()
        
            intransitive_word = str(master_note.get("fields", {}).get("Intransitive_Word", {}).get("value", ""))
            transitive_word = str(master_note.get("fields", {}).get("Transitive_Word", {}).get("value", ""))
            used_type = llm_result.cloze.verb_type_used
            target_particle_verb = llm_result.cloze.target_particle_verb
        
            # 檢查句子實際使用的漢字是否與本次生成的目標動詞 (target_verb) 漢字一致
            # 因為母卡片可能包含多個同義詞 "澄[す]む, 清[す]む"，直接檢查母卡片欄位會導致誤判
            kanji_in_word = set(re.findall(r'[一-龥々]', target_verb))
        
            mismatch = False
            if kanji_in_word:
                for k in kanji_in_word:
                    if k not in target_particle_verb:
                        mismatch = True
                        break
                    
            # 若漢字不一致 (例如目標動詞是 澄む，但句子用平假名 すんだ)
            # 則將面板文字退化為純平假名，避免造成學習者尋找漢字的困惑
            if mismatch:
                def to_pure_kana(text: str) -> str:
                    """Degrade furigana ``Base[Ruby]`` notation into the pure kana ``Ruby``.

                    把 furigana 標音格式的 Base[Ruby] 退化為純假名 Ruby。

                    Args:
                        text: the furigana string, for example ``"澄[す]む, 清[す]む"``
                            furigana 標音字串，例如 ``"澄[す]む, 清[す]む"``

                    Returns:
                        the pure kana string, for example ``"すむ, すむ"``
                        純假名字串，例如 ``"すむ, すむ"``
                    """
                    # 把 Base[Ruby] 替換為 Ruby
                    # 例如 "澄[す]む, 清[す]む" -> "すむ, すむ"
                    return re.sub(r'[^\s\[\]]+\[([^\]]+)\]', r'\1', text)
                
                intransitive_word = to_pure_kana(intransitive_word)
                transitive_word = to_pure_kana(transitive_word)
        
            verb_pair_data = {
                "intransitive": intransitive_word,
                "transitive": transitive_word,
                "used": used_type
            }
        
            cloze_fields = {
                "Cloze_Sentence": cloze_sentence,
                "Full_Sentence_HTML": full_sentence_html,
                "Translation": translations.cloze_translation,
                "Conjugation_Explanation": llm_result.cloze.conjugation_explanation,
                "Verb_Pair_JSON": json.dumps(verb_pair_data, ensure_ascii=False),
                "Audio": target_audio_filename,
                "Speaker": target_speaker,
                "Avatar": target_avatar,
                "Master_Note_ID": str(master_note_id),
                "Context_Note_ID": str(new_context_id),
                "Card_ID": cloze_card_uuid
            }
        
            cloze_tags = list(tags)
            if target_speaker in ("-", "", "none") and target_avatar == "none":
                cloze_tags.append("Narrator")

            new_cloze_id = await tx.create_note(
                deck_name=cloze_deck_name,
                model_name="JP_VerbPair_Cloze_Dark",
                fields=cloze_fields,
                tags=cloze_tags,
                allow_duplicate=True
            )

            # 7. 反向更新母卡片 JSON
            target_field = "Intransitive_Data_JSON" if llm_result.cloze.verb_type_used == "intransitive" else "Transitive_Data_JSON"
            new_example_item = {
                "audio": target_audio_filename,
                "avatar": target_avatar,
                "speaker": target_speaker,
                "text": full_sentence_html,
                "context_note_id": new_context_id,
                "cloze_note_id": new_cloze_id
            }
            await AnkiJsonFieldManager.append_to_list(
                card_service, master_note_id, target_field, new_example_item
            )

        # 8. 圖譜關聯
        # S003：卡片與母卡 JSON 此時已提交，圖譜關聯失敗不應為了圖譜一致性回頭刪除使用者
        # 已看得到的卡片，所以只記錄並以旗標回報，不讓例外中斷整個生成流程。兩條關聯在同一個
        # transaction 寫入（batch_create_relations），不會只留下一半。
        # 注意 /relations/sync 只會撤銷孤兒關聯、不會補上缺的；缺的關聯由建卡管線寫
        # card_gen_log 時補上（create_or_restore_record 的 _ensure_link）。
        # S003: the notes and the master JSON are already committed, so a
        # failed graph link is logged and flagged instead of deleting cards
        # the user can see. Both links go in one transaction. /relations/sync
        # only retires orphans; missing links are restored when the pipeline
        # records the card (create_or_restore_record -> _ensure_link).
        relation_failed = False
        try:
            await relation_service.batch_create_relations(
                [
                    CardRelationCreate(
                        source_note_id=master_note_id,
                        target_note_id=new_context_id,
                        relation_type="has_context",
                        source_label=target_verb,
                        target_label=f"{target_verb}_context"
                    ),
                    CardRelationCreate(
                        source_note_id=master_note_id,
                        target_note_id=new_cloze_id,
                        relation_type="has_cloze",
                        source_label=target_verb,
                        target_label=f"{target_verb}_cloze"
                    ),
                ],
                created_by=CARD_TYPE,
                attrs={"card_type": CARD_TYPE},
            )
        except Exception:  # noqa: BLE001 - 圖譜失敗不得中斷已成功的建卡
            relation_failed = True
            logger.warning(
                "圖譜關聯建立失敗（卡片已建立；建卡管線寫入 card_gen_log 時會補上）"
                "：master=%s, context=%s, cloze=%s",
                master_note_id, new_context_id, new_cloze_id,
                exc_info=True,
            )

        return {
            "context_note_id": new_context_id,
            "cloze_note_id": new_cloze_id,
            "kept_dialog": dialog_turns,
            "llm_model": raw_result.model_name,
            "relation_failed": relation_failed
        }
