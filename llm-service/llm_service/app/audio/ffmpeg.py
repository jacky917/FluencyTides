"""Convert audio to MP3 with FFmpeg, in memory.

用 FFmpeg 把音訊轉成 MP3，全程在記憶體裡。

Only one transport needs it: relays that accept audio disguised as an image take MP3, and voice messages arrive
as OGG. Carried over from the FluencyTides backend's FFmpeg client, keeping the one conversion this service
uses.

只有一種送法需要它：收「偽裝成圖片的音檔」的中轉站要 MP3，而語音訊息送來的是 OGG。從 FluencyTides 後端的 FFmpeg
客戶端搬過來，只留這個服務用到的那一種轉檔。
"""

import asyncio
import logging
import shutil

logger = logging.getLogger(__name__)

#: How long one conversion may take, in seconds. A voice message converts in well under a second; the limit only
#: keeps a stuck FFmpeg from holding a request (and its slot) forever.
#: 一次轉檔最多可以花的秒數。一段語音訊息不到一秒就轉完；這個上限只是不讓卡住的 FFmpeg 永遠佔著一個請求
#: （與它的位子）。
CONVERT_TIMEOUT_SECONDS = 60.0


class FfmpegError(Exception):
    """An FFmpeg execution error.

    FFmpeg 執行錯誤。

    Raised when FFmpeg fails (a non-zero exit code), runs past its time limit, or cannot be started. When it
    cannot be started, ``__cause__`` is the ``OSError``.

    FFmpeg 執行失敗（非零返回碼）、超過時間上限，或無法啟動時拋出。無法啟動時，``__cause__`` 是那個 ``OSError``。

    Attributes:
        message: the error message
            錯誤訊息
        return_code: FFmpeg's exit code; ``None`` when it did not exit by itself
            FFmpeg 的返回碼；不是自己結束的時候為 ``None``
    """

    def __init__(self, message: str, return_code: int | None = None) -> None:
        """Create the error.

        建立錯誤。

        Args:
            message: the error message
                錯誤訊息
            return_code: FFmpeg's exit code; ``None`` when it is not available
                FFmpeg 的返回碼；無法取得時為 ``None``
        """
        super().__init__(message)
        self.message = message
        self.return_code = return_code


def find_ffmpeg(ffmpeg_bin: str = "ffmpeg") -> str | None:
    """Return the path of the FFmpeg executable.

    回傳 FFmpeg 執行檔的路徑。

    Args:
        ffmpeg_bin: the executable name or an absolute path
            執行檔名稱或絕對路徑

    Returns:
        the resolved path; ``None`` when it cannot be found
        解析出來的路徑；找不到時為 ``None``
    """
    return shutil.which(ffmpeg_bin)


async def convert_to_mp3(audio_data: bytes, *, ffmpeg_bin: str = "ffmpeg") -> bytes:
    """Convert audio bytes to MP3 through pipes; no temporary file is created.

    經由 pipe 把音訊轉成 MP3，不產生暫存檔。

    When the caller is cancelled or the time limit expires, the FFmpeg process is killed, so none is left behind
    using CPU.

    呼叫端被取消或超過時間上限時會結束 FFmpeg 行程，不留下繼續佔用 CPU 的行程。

    Args:
        audio_data: the source audio bytes (for example OGG or WAV)
            來源音訊的位元組（例如 OGG 或 WAV）
        ffmpeg_bin: the executable name or an absolute path
            執行檔名稱或絕對路徑

    Returns:
        the MP3 bytes
        MP3 的位元組

    Raises:
        FileNotFoundError: if the FFmpeg executable cannot be found
            若找不到 FFmpeg 執行檔
        FfmpegError: if FFmpeg cannot be started (``__cause__`` is the ``OSError``), exits with an error, or runs
            past :data:`CONVERT_TIMEOUT_SECONDS` (``__cause__`` is the ``TimeoutError``, itself an ``OSError``)
            若 FFmpeg 無法啟動（``__cause__`` 是那個 ``OSError``）、以錯誤結束，或超過
            :data:`CONVERT_TIMEOUT_SECONDS`（``__cause__`` 是 ``TimeoutError``，它也是 ``OSError``）
    """
    if find_ffmpeg(ffmpeg_bin) is None:
        raise FileNotFoundError(f"找不到 FFmpeg 執行檔: {ffmpeg_bin}")
    # -i pipe:0 從 stdin 讀；-f mp3 強制輸出格式；pipe:1 寫到 stdout
    command = [ffmpeg_bin, "-y", "-i", "pipe:0", "-f", "mp3", "pipe:1"]
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as error:
        raise FfmpegError(f"無法啟動 FFmpeg 子程序: {error}") from error
    try:
        stdout_data, stderr_data = await asyncio.wait_for(
            process.communicate(input=audio_data), CONVERT_TIMEOUT_SECONDS
        )
    except (TimeoutError, asyncio.CancelledError) as error:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if isinstance(error, asyncio.CancelledError):
            raise
        raise FfmpegError(f"FFmpeg 執行超過 {CONVERT_TIMEOUT_SECONDS:g} 秒，已中止") from error
    if process.returncode != 0:
        stderr_text = stderr_data.decode("utf-8", errors="replace").strip()
        raise FfmpegError(f"FFmpeg 執行失敗 (Exit {process.returncode}): {stderr_text[-500:]}", process.returncode)
    logger.info("音訊 MP3 轉檔完成：%d → %d bytes", len(audio_data), len(stdout_data))
    return stdout_data
