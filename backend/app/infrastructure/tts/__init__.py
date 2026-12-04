"""Speech synthesis (TTS) engines behind one interface.

以同一個介面接上的語音合成（TTS）引擎。

Each engine lives in its own module under ``engines/``; the module name is the engine type, and its settings come
from ``TTS_ENGINES__<ID>__<FIELD>`` in ``.env``. :mod:`registry` finds the modules, builds the enabled engines and
merges their voices into one catalog, filtered by language. Callers (``app.services.tts_service``) never import an
engine directly. Plan: ``docs/wip/tts_voicepeak_FEAT_2026-12-02.md`` §4.1.

每個引擎各自是 ``engines/`` 底下的一個模組；模組名就是引擎類型，設定來自 ``.env`` 的
``TTS_ENGINES__<ID>__<欄位>``。``registry`` 找出這些模組、建立啟用的引擎，並把各引擎的角色合成一份依語言篩選的
目錄。呼叫端（``app.services.tts_service``）不直接 import 任何引擎。計畫書：
``docs/wip/tts_voicepeak_FEAT_2026-12-02.md`` §4.1。
"""
