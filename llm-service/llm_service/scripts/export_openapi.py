"""Export the service's OpenAPI document to ``docs/design/openapi.json``.

把服務的 OpenAPI 文件匯出到 ``docs/design/openapi.json``。

Run it from the service root after changing a route or a model in ``app/schemas.py``; a test fails when the
committed file no longer matches the application.

改了路由或 ``app/schemas.py`` 的模型之後，在服務的根目錄執行；提交的檔案和應用對不上時測試會失敗。

.. code-block:: bash

    python scripts/export_openapi.py
"""

import json
import sys
from pathlib import Path

_SERVICE_DIR = Path(__file__).resolve().parent.parent
if str(_SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVICE_DIR))

OPENAPI_PATH = _SERVICE_DIR / "docs" / "design" / "openapi.json"


def render_openapi() -> str:
    """Return the OpenAPI document of the application as the text that is written to the file.

    回傳應用的 OpenAPI 文件，內容就是寫進檔案的文字。

    Returns:
        JSON with sorted keys, two-space indentation, non-ASCII characters kept as they are, and a trailing
        newline
        JSON：鍵排序、縮排兩格、非 ASCII 字元原樣保留、結尾有換行
    """
    from app.main import create_app

    document = create_app().openapi()
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main() -> None:
    """Write the OpenAPI document to ``docs/design/openapi.json``.

    把 OpenAPI 文件寫到 ``docs/design/openapi.json``。
    """
    OPENAPI_PATH.parent.mkdir(parents=True, exist_ok=True)
    OPENAPI_PATH.write_text(render_openapi(), encoding="utf-8", newline="\n")
    print(f"已寫入 {OPENAPI_PATH}")


if __name__ == "__main__":
    main()
