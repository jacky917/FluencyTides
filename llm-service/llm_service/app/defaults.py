"""The default model: what a request uses when it names no endpoint and model.

預設模型：請求沒有指定端點與模型時用的那一組。

There are two slots, ``text`` and ``audio``. Each is looked up in three layers:

1. the calling application's own default (set with ``PUT /v1/defaults/{slot}``)
2. the default shared by the whole service (set with ``?scope=service`` by a key that has ``ADMIN``)
3. the initial value in ``.env`` (``LLMSVC_DEFAULT__TEXT__*`` / ``LLMSVC_DEFAULT__AUDIO__*``)

Layers 1 and 2 are kept in one small JSON file under ``LLMSVC_STATE_DIR``, so they survive a restart. It is the
only state this service writes to disk. The file is replaced atomically (write a temporary file, then rename),
and the service runs a single worker, so two processes never write it at once.

A stored default is not checked when it is read: an endpoint or model may leave the allowlist later. Callers
check it with :func:`app.selection.check_selection` when they use it, and a default that no longer passes is
reported, never silently replaced by another model.

共有兩格：``text`` 與 ``audio``。每一格依三層查找：

1. 呼叫的應用自己設的預設（``PUT /v1/defaults/{slot}``）
2. 整個服務共用的預設（有 ``ADMIN`` 的 key 帶 ``?scope=service`` 設定）
3. ``.env`` 的初始值（``LLMSVC_DEFAULT__TEXT__*``／``LLMSVC_DEFAULT__AUDIO__*``）

第 1、2 層存在 ``LLMSVC_STATE_DIR`` 底下的一個小 JSON 檔，重啟後還在。這是這個服務唯一寫到磁碟的狀態。檔案以原子
的方式替換（先寫暫存檔再改名），而服務只跑一個 worker，不會有兩個行程同時寫。

存起來的預設在讀取時不檢查：端點或模型之後可能被移出白名單。使用的地方以
``app.selection.check_selection`` 檢查；不再合格的預設會被回報，不會悄悄換成別的模型。
"""

import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import settings

logger = logging.getLogger(__name__)

SLOT_TEXT = "text"
SLOT_AUDIO = "audio"
SLOTS: tuple[str, ...] = (SLOT_TEXT, SLOT_AUDIO)

# 一格的值是哪一層給的
# Which layer a slot's value comes from.
SOURCE_APP = "app"
SOURCE_SERVICE = "service"
SOURCE_ENV = "env"

STATE_FILE_NAME = "defaults.json"

_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})

_reported_problems: set[str] = set()


@dataclass(frozen=True)
class DefaultChoice:
    """One stored default: an endpoint, a model, and for text the effort.

    存起來的一個預設：端點、模型，文字那一格另有 effort。

    Attributes:
        endpoint: the endpoint ID
            端點 ID
        model: the model name
            模型名
        effort: the effort asked for when the default was set; ``None`` lets the service decide, as for a request
            that gives none
            設定預設時指定的 effort；``None`` 表示由服務決定，和請求沒給 effort 時相同
        omit_effort: whether the default explicitly sends no effort
            這個預設是否明確不傳 effort
        updated_at: when it was set, as an ISO 8601 string with offset; ``None`` for the ``.env`` initial value
            設定的時間（帶時區的 ISO 8601 字串）；``.env`` 的初始值為 ``None``
        updated_by: the application that set it; ``None`` for the ``.env`` initial value
            設定它的應用；``.env`` 的初始值為 ``None``
    """

    endpoint: str
    model: str
    effort: str | None = None
    omit_effort: bool = False
    updated_at: str | None = None
    updated_by: str | None = None


def _report(message: str) -> None:
    """Log a configuration problem only once per message.

    同一則設定問題只記一次。
    """
    if message in _reported_problems:
        return
    _reported_problems.add(message)
    logger.error(message)


def _choice_from(raw: Any) -> DefaultChoice | None:
    """Build a choice from a stored or configured mapping; ``None`` when it has no endpoint and model.

    從存起來或設定檔裡的對照表建立一個選擇；沒有端點與模型時回 ``None``。
    """
    if not isinstance(raw, dict):
        return None
    values = {str(key).strip().lower(): value for key, value in raw.items()}
    endpoint = str(values.get("endpoint") or "").strip().lower()
    model = str(values.get("model") or "").strip()
    if not endpoint or not model:
        return None
    effort = str(values.get("effort") or "").strip().lower() or None
    omit = values.get("omit_effort")
    return DefaultChoice(
        endpoint=endpoint,
        model=model,
        effort=effort,
        omit_effort=omit if isinstance(omit, bool) else str(omit or "").strip().lower() in _TRUE_WORDS,
        updated_at=values.get("updated_at") or None,
        updated_by=values.get("updated_by") or None,
    )


def env_default(slot: str) -> DefaultChoice | None:
    """Return the initial value of a slot from ``.env`` (``LLMSVC_DEFAULT__<SLOT>__*``).

    回傳某一格在 ``.env`` 的初始值（``LLMSVC_DEFAULT__<格>__*``）。

    Settings are re-read on every call. A slot that gives only one of endpoint and model is ignored and reported
    once.

    每次呼叫重新讀設定。只給了端點或只給了模型的那一格會被忽略，並記一次錯誤。

    Args:
        slot: ``text`` or ``audio``
            ``text`` 或 ``audio``

    Returns:
        the configured choice; ``None`` when the slot is not configured
        設定的選擇；這一格沒有設定時為 ``None``
    """
    raw = settings.LLMSVC_DEFAULT
    if not isinstance(raw, dict):
        _report(
            f"LLMSVC_DEFAULT 不應直接設值（目前為 {str(raw)[:40]!r}），"
            "請改用 LLMSVC_DEFAULT__TEXT__ENDPOINT 等；已忽略。"
        )
        return None
    entry = next((value for key, value in raw.items() if str(key).strip().lower() == slot), None)
    if entry is None:
        return None
    choice = _choice_from(entry)
    if choice is None:
        _report(
            f"LLMSVC_DEFAULT__{slot.upper()} 要同時給 ENDPOINT 與 MODEL（目前為 {str(entry)[:80]}），已忽略這一格。"
        )
    return choice


class DefaultsStore:
    """The defaults set through the API, kept in memory and in the state file.

    經由 API 設定的預設，存在記憶體與狀態檔。

    Safe to use from several threads; every read and write holds one lock.

    可以從多個執行緒使用；每次讀寫都持有同一個鎖。
    """

    def __init__(self, path: Path) -> None:
        """Open the store, reading the state file when it exists.

        開啟儲存區；狀態檔存在時讀進來。

        A file that cannot be read as the expected structure is left in place and the store starts empty; the
        next successful write replaces it.

        狀態檔讀不成預期的結構時，檔案留在原地、儲存區從空的開始；下一次成功的寫入會取代它。

        Args:
            path: the state file; its directory is created on the first write
                狀態檔；所在的目錄在第一次寫入時建立
        """
        self._path = path
        self._lock = threading.Lock()
        self._version = 0
        self._service: dict[str, DefaultChoice] = {}
        self._apps: dict[str, dict[str, DefaultChoice]] = {}
        self._read()

    @property
    def path(self) -> Path:
        """The state file.

        狀態檔。
        """
        return self._path

    @property
    def version(self) -> int:
        """The number of changes made so far; callers compare it to know whether to fetch again.

        到目前為止修改過幾次；呼叫端比對這個值來判斷要不要重抓。
        """
        with self._lock:
            return self._version

    def _read(self) -> None:
        """Load the state file into memory, when there is one.

        有狀態檔時把它讀進記憶體。
        """
        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            self._version = int(data.get("version", 0))
            self._service = self._slots_from(data.get("service"))
            self._apps = {
                str(app).strip().lower(): self._slots_from(slots)
                for app, slots in (data.get("apps") or {}).items()
            }
        except (OSError, ValueError, AttributeError, TypeError) as error:
            logger.error(
                "預設模型的狀態檔 %s 讀不出來（%s: %s），先當成沒有設定過；下一次設定預設模型時會覆寫它。",
                self._path,
                type(error).__name__,
                error,
            )
            self._version = 0
            self._service = {}
            self._apps = {}

    @staticmethod
    def _slots_from(raw: Any) -> dict[str, DefaultChoice]:
        """Read the slots of one layer from the state file's structure.

        從狀態檔的結構讀出某一層的各格。
        """
        slots: dict[str, DefaultChoice] = {}
        for slot in SLOTS:
            choice = _choice_from((raw or {}).get(slot))
            if choice is not None:
                slots[slot] = choice
        return slots

    def _write(self) -> None:
        """Replace the state file with the current contents; the caller holds the lock.

        以目前的內容取代狀態檔；呼叫端持有鎖。

        Raises:
            OSError: if the directory cannot be created or the file cannot be written
                若建不出目錄或寫不進檔案
        """
        data = {
            "version": self._version,
            "service": {slot: asdict(choice) for slot, choice in self._service.items()},
            "apps": {
                app: {slot: asdict(choice) for slot, choice in slots.items()}
                for app, slots in self._apps.items()
                if slots
            },
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_name(self._path.name + ".tmp")
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, self._path)

    def lookup(self, slot: str, app_name: str) -> tuple[DefaultChoice, str] | None:
        """Find the default an application gets for a slot, and which layer it comes from.

        找出一個應用在某一格會用的預設，以及它來自哪一層。

        Args:
            slot: ``text`` or ``audio``
                ``text`` 或 ``audio``
            app_name: the calling application's name
                呼叫的應用的名字

        Returns:
            ``(choice, source)`` with ``source`` one of ``app``, ``service``, ``env``; ``None`` when no layer has
            a value
            ``(選擇, 來源)``，來源是 ``app``、``service``、``env`` 之一；每一層都沒有值時為 ``None``
        """
        with self._lock:
            own = self._apps.get(app_name, {}).get(slot)
            shared = self._service.get(slot)
        if own is not None:
            return own, SOURCE_APP
        if shared is not None:
            return shared, SOURCE_SERVICE
        initial = env_default(slot)
        return (initial, SOURCE_ENV) if initial is not None else None

    def set(self, slot: str, choice: DefaultChoice, *, app_name: str | None) -> None:
        """Store a default and write the state file.

        存入一個預設並寫入狀態檔。

        Memory is changed only after the file is written, so a failed write leaves the previous default in
        effect.

        檔案寫成功之後才改記憶體，所以寫入失敗時原本的預設照舊生效。

        Args:
            slot: ``text`` or ``audio``
                ``text`` 或 ``audio``
            choice: the default to store (already checked by the caller)
                要存的預設（呼叫端已經檢查過）
            app_name: the application whose own default this is; ``None`` stores the default shared by the whole
                service
                這是哪個應用自己的預設；``None`` 表示存成整個服務共用的預設

        Raises:
            OSError: if the state file cannot be written
                若寫不進狀態檔
        """
        with self._lock:
            target = self._service if app_name is None else self._apps.setdefault(app_name, {})
            previous = target.get(slot)
            target[slot] = choice
            self._version += 1
            try:
                self._write()
            except OSError:
                self._version -= 1
                if previous is None:
                    del target[slot]
                else:
                    target[slot] = previous
                raise

    def clear(self, slot: str, *, app_name: str | None) -> bool:
        """Remove a default set through the API and write the state file.

        拿掉一個經由 API 設定的預設並寫入狀態檔。

        The ``.env`` initial value is not affected.

        不影響 ``.env`` 的初始值。

        Args:
            slot: ``text`` or ``audio``
                ``text`` 或 ``audio``
            app_name: the application whose own default to remove; ``None`` removes the shared one
                要拿掉哪個應用自己的預設；``None`` 表示拿掉共用的那一個

        Returns:
            ``True`` if there was a value to remove; ``False`` when nothing was set (nothing is written)
            有值可以拿掉時為 ``True``；本來就沒設時為 ``False``（不寫檔）

        Raises:
            OSError: if the state file cannot be written
                若寫不進狀態檔
        """
        with self._lock:
            target = self._service if app_name is None else self._apps.get(app_name, {})
            previous = target.pop(slot, None)
            if previous is None:
                return False
            self._version += 1
            try:
                self._write()
            except OSError:
                self._version -= 1
                target[slot] = previous
                raise
            return True


def now_iso() -> str:
    """Return the current local time as an ISO 8601 string with offset, to the second.

    回傳目前的本地時間（帶時區的 ISO 8601 字串，到秒）。

    Returns:
        for example ``2026-12-02T10:15:00+09:00``
        例如 ``2026-12-02T10:15:00+09:00``
    """
    return datetime.now().astimezone().isoformat(timespec="seconds")


_store: DefaultsStore | None = None
_store_lock = threading.Lock()


def get_store() -> DefaultsStore:
    """Return the store for the configured state directory, opening it on first use.

    回傳設定的狀態目錄對應的儲存區；第一次使用時開啟。

    Changing ``LLMSVC_STATE_DIR`` (as tests do) opens a new store.

    ``LLMSVC_STATE_DIR`` 變了（例如測試）就開一個新的儲存區。

    Returns:
        the store
        儲存區
    """
    global _store
    path = Path(settings.LLMSVC_STATE_DIR or "state") / STATE_FILE_NAME
    with _store_lock:
        if _store is None or _store.path != path:
            _store = DefaultsStore(path)
        return _store
