"""The result one generation hands back inside this service.

一次生成在這個服務內部交回的結果。

Every client returns :class:`LLMGenerateResult`; :mod:`app.generation` turns it into the answer of the API
(``StructuredResponse`` / ``TextResponse`` in :mod:`app.schemas`). It is not part of the contract itself.

每個客戶端都回 ``LLMGenerateResult``；``app.generation`` 再把它轉成 API 的回答（``app.schemas`` 的
``StructuredResponse`` / ``TextResponse``）。它本身不是契約的一部分。

Design decisions:
    - It keeps the raw text next to the parsed result, so a bad answer can be logged and debugged.
    - ``attempt_count`` records how many times the content layer asked the model (counting from 1), for
      watching how stable a model is.

設計決策：
    - 原始文字和解析結果放在一起，回答有問題時可以記 log、除錯。
    - ``attempt_count`` 記錄內容層一共問了模型幾次（從 1 起算），用來觀察模型穩不穩定。
"""

from pydantic import BaseModel, Field


class LLMGenerateResult(BaseModel):
    """The wrapper model for LLM structured-output results.

    LLM 結構化輸出的結果封裝模型。

    Combines the raw text returned by the LLM, the parsed JSON data, and the
    retry statistics into one structured Pydantic model, instead of returning
    a raw dict.

    將 LLM 回傳的原始文字、解析後的 JSON 資料、以及重試統計
    整合為一個結構化的 Pydantic 模型，取代裸字典回傳。
    """

    raw_content: str = Field(
        ...,
        description="LLM 回傳的原始文字（含可能的 Markdown 標記）",
    )
    parsed_data: dict[str, object] = Field(
        ...,
        description="解析與清理後的 JSON 字典",
    )
    model_name: str = Field(
        ...,
        description="實際使用的模型標籤（``(端點)模型@effort``，見 app.labels），不是裸模型名",
    )
    attempt_count: int = Field(
        ...,
        ge=1,
        description="達成有效 JSON 輸出所經歷的請求次數",
    )
