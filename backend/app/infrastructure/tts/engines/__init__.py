"""The speech engines; each module is one engine type, found by ``registry`` at start-up.

語音引擎；每個模組是一種引擎類型，啟動時由 ``registry`` 找出來。

A module defines ``ENGINE``, a subclass of ``TTSEngine``. To add an engine, add a module here and its
``TTS_ENGINES__<ID>__*`` settings; nothing else needs to change (plan §7).

模組定義 ``ENGINE``（``TTSEngine`` 的子類別）。要加引擎，就在這裡加一個模組，再加上它的
``TTS_ENGINES__<ID>__*`` 設定，其他地方都不用改（計畫書 §7）。
"""
