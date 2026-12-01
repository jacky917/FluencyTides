"""Which AnkiConnect actions are safe to send a second time.

哪些 AnkiConnect 動作可以安全地再送一次。

When a request breaks after it was sent, Anki may already have carried it out. Sending it again is harmless for
some actions and not for others, and only this table knows which. An action that is not listed is treated as not
safe. See ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.6.

請求送出之後才中斷時，Anki 可能已經執行了。有些動作再送一次無害，有些不行，只有這張表知道。沒列在表裡的動作
一律當成不安全。見 ``docs/wip/outbound_requests_unify_FEAT_2026-12-01.md`` §4.6。
"""

from __future__ import annotations

from collections.abc import Mapping

#: Actions that only read. ``guiBrowse`` opens the browser window, which is harmless to do twice.
#: 只讀取的動作。``guiBrowse`` 會打開瀏覽視窗，開兩次無害。
READ_ACTIONS: frozenset[str] = frozenset({
    "version",
    "requestPermission",
    "getProfiles",
    "deckNames",
    "deckNamesAndIds",
    "getDecks",
    "getDeckConfig",
    "modelNames",
    "modelNamesAndIds",
    "modelFieldNames",
    "modelTemplates",
    "findNotes",
    "findCards",
    "notesInfo",
    "cardsInfo",
    "canAddNotes",
    "getTags",
    "getEaseFactors",
    "areSuspended",
    "getMediaFilesNames",
    "getMediaDirPath",
    "retrieveMediaFile",
    "guiBrowse",
    # 儀表板用 multi 送的統計（app/services/dashboard_service.py）
    # Statistics the dashboard sends inside multi.
    "getDeckStats",
    "getNumCardsReviewedToday",
    "getNumCardsReviewedByDay",
})

#: Actions that change something but leave the same result when done twice: they set a value, add or remove a
#: member of a set, or delete by id. ``createDeck`` returns the existing deck when the name is taken; ``sync``
#: just syncs again. ``storeMediaFile`` is repeatable only while it replaces an existing file of the same name
#: (``deleteExisting``, the default); see :func:`safe_to_resend`.
#: 會改東西、但做兩次結果一樣的動作：設定一個值、在集合裡加減一個成員、依 ID 刪除。``createDeck`` 遇到同名牌組
#: 會回傳既有的；``sync`` 只是再同步一次。``storeMediaFile`` 只有在會蓋掉同名檔案時（``deleteExisting``，預設值）
#: 才可重複，見 :func:`safe_to_resend`。
REPEATABLE_ACTIONS: frozenset[str] = frozenset({
    "updateNoteFields",
    "updateNote",
    "changeDeck",
    "addTags",
    "removeTags",
    "replaceTags",
    "replaceTagsInAllNotes",
    "clearUnusedTags",
    "suspend",
    "unsuspend",
    "setEaseFactors",
    "deleteNotes",
    "deleteDecks",
    "deleteMediaFile",
    "storeMediaFile",
    "createDeck",
    "updateModelTemplates",
    "updateModelStyling",
    "modelFieldReposition",
    "sync",
})

#: Actions that must not be sent twice: the second one creates a duplicate or fails because the first already
#: took effect (a note is added again, a model or field of that name already exists, the old name is gone).
#: 不能送兩次的動作：第二次會多建一份，或因為第一次已經生效而失敗（筆記又加一次、同名的筆記類型或欄位已經存在、
#: 舊名稱已經不在）。
ONCE_ONLY_ACTIONS: frozenset[str] = frozenset({
    "addNote",
    "addNotes",
    "createModel",
    "modelFieldAdd",
    "modelFieldRename",
    "modelFieldRemove",
    "modelTemplateRename",
    "modelTemplateRemove",
})

#: Every action the client sends, ``multi`` included; a test checks the client against this set.
#: 客戶端送出的所有動作（含 ``multi``）；有測試拿客戶端和這個集合對照。
KNOWN_ACTIONS: frozenset[str] = READ_ACTIONS | REPEATABLE_ACTIONS | ONCE_ONLY_ACTIONS | {"multi"}

_SAFE_ACTIONS = READ_ACTIONS | REPEATABLE_ACTIONS


def unknown_actions(action: str, params: Mapping[str, object]) -> list[str]:
    """Return the actions in a request that are not in the table (they are treated as not safe to send again).

    回傳一個請求裡沒列在表上的動作（它們會被當成不能重送）。

    Args:
        action: the AnkiConnect action name
            AnkiConnect 動作名稱
        params: the action's parameters; for ``multi``, ``actions`` holds the sub-actions
            動作的參數；``multi`` 的 ``actions`` 是它包的子動作

    Returns:
        the unlisted action names, the sub-actions of a ``multi`` included; empty when all are listed
        沒列在表上的動作名稱（含 ``multi`` 的子動作）；都有列時為空
    """
    names = [action]
    actions = params.get("actions") if action == "multi" else None
    if isinstance(actions, list):
        names += [item["action"] for item in actions if isinstance(item, Mapping) and isinstance(item.get("action"), str)]
    return [name for name in names if name not in KNOWN_ACTIONS]


def safe_to_resend(action: str, params: Mapping[str, object]) -> bool:
    """Return whether an action may be sent again when the first try may already have been carried out.

    回傳一個動作在第一次可能已經被執行時，能不能再送一次。

    Args:
        action: the AnkiConnect action name
            AnkiConnect 動作名稱
        params: the action's parameters; for ``multi``, ``actions`` holds the sub-actions
            動作的參數；``multi`` 的 ``actions`` 是它包的子動作

    Returns:
        ``True`` for a read or a repeatable action, and for a ``multi`` whose sub-actions are all safe; ``False``
        for a once-only action, an unknown action, a ``storeMediaFile`` that keeps the existing file, or a
        ``multi`` that is empty, malformed or holds an unsafe sub-action
        讀取或可重複的動作為 ``True``，子動作全都安全的 ``multi`` 也是；只能做一次的動作、不認得的動作、不蓋掉同名
        檔案的 ``storeMediaFile``，或是空的、格式不對的、含不安全子動作的 ``multi`` 為 ``False``
    """
    if action == "storeMediaFile":
        # 不蓋掉同名檔案時，Anki 會替第二次寫入另取檔名：多出一個檔案。AnkiConnect 看的是真假值，這裡照它的看法
        # Without replacing, Anki gives the second write another name: one file too many. AnkiConnect tests the
        # value's truthiness, and so does this.
        return bool(params.get("deleteExisting", True))
    if action != "multi":
        return action in _SAFE_ACTIONS
    actions = params.get("actions")
    if not isinstance(actions, list) or not actions:
        return False
    return all(
        isinstance(item, Mapping)
        and isinstance(item.get("action"), str)
        and item["action"] != "multi"
        and safe_to_resend(item["action"], item.get("params") or {})  # type: ignore[arg-type]
        for item in actions
    )
