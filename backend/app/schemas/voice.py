"""Pydantic V2 schemas for audio processing.

音訊處理相關的 Pydantic V2 Schema。

Defines the FFmpeg audio merge request and result. Speech synthesis has its own types in
``app.infrastructure.tts``.

定義 FFmpeg 音訊合併的請求與結果。語音合成的型別在 ``app.infrastructure.tts``。
"""

from pydantic import BaseModel, Field


# ============================================================================
# FFmpeg 音訊合併 Schema
# ============================================================================

class FfmpegMergeRequest(BaseModel):
    """The request parameters for an FFmpeg audio merge.

    FFmpeg 音訊合併請求參數結構。

    Wraps all parameters needed to concatenate several WAV files. The order of
    ``input_paths`` is the output order, and ``silence_seconds`` of silence is
    inserted between every two segments.

    封裝多段 WAV 音檔拼接所需的所有參數。``input_paths`` 的順序即輸出順序，
    每兩段音訊之間插入 ``silence_seconds`` 秒的靜音。
    """

    input_paths: list[str] = Field(
        ...,
        min_length=1,
        description="需要拼接的音檔路徑清單，至少一個",
    )
    output_path: str = Field(
        ...,
        min_length=1,
        description="最終輸出的 WAV 檔路徑",
    )
    silence_seconds: float = Field(
        default=0.5,
        ge=0.0,
        description="句間靜音秒數，預設 0.5 秒",
    )


class FfmpegMergeResult(BaseModel):
    """The result of an FFmpeg audio merge.

    FFmpeg 音訊合併結果結構。

    Wraps the information returned after the merge completes.

    封裝合併操作完成後的回傳資訊。

    Attributes:
        success: whether the merge succeeded
            合併是否成功
        output_path: the path of the merged file actually written
            實際輸出的合併後檔案路徑
    """

    success: bool
    output_path: str
    segment_count: int = Field(
        default=0,
        ge=0,
        description="拼接的音訊段數（含靜音段）",
    )
    error_message: str | None = Field(
        default=None,
        description="失敗時的錯誤訊息",
    )
