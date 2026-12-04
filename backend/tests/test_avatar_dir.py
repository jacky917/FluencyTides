"""頭像目錄在版控之外：位置由 ``AVATARS_DIR`` 設定決定，資料夾不存在時清單是空的，TG 的自訂照片會把它建出來。

The avatar directory lives outside version control: where it is, and what happens while it does not exist yet.
"""

import asyncio
import logging
from pathlib import Path
from unittest import mock

from app.core.config import Settings, settings
from app.services import avatar_service
from app.services.avatar_service import resolve_avatars_dir

BACKEND = Path(__file__).resolve().parents[1]


def test_blank_setting_means_the_data_folder_of_the_backend():
    """留空：``<backend>/data/avatars``。容器裡後端在 ``/app``，就是 docker-compose.yml 掛載主機資料夾的位置。"""
    assert resolve_avatars_dir("") == BACKEND / "data" / "avatars"
    assert resolve_avatars_dir("   ") == BACKEND / "data" / "avatars"


def test_the_default_is_not_inside_the_source_tree():
    """預設位置不在 ``app/`` 底下：原始碼會被打包進映像、也在版控裡，頭像兩邊都不該進去。"""
    assert (BACKEND / "app") not in resolve_avatars_dir("").parents


def test_relative_setting_starts_at_the_backend_root(tmp_path, monkeypatch):
    """相對路徑從 backend 目錄算起，從哪個工作目錄啟動都一樣。"""
    monkeypatch.chdir(tmp_path)
    assert resolve_avatars_dir("data/my-avatars") == BACKEND / "data" / "my-avatars"


def test_absolute_setting_is_used_as_is(tmp_path):
    assert resolve_avatars_dir(f"  {tmp_path}  ") == tmp_path


def test_the_setting_defaults_to_blank():
    """正式機不設這個值：預設位置就是掛載點。"""
    assert Settings.model_fields["AVATARS_DIR"].default == ""


def test_the_service_reads_the_setting():
    assert avatar_service.AVATARS_DIR == resolve_avatars_dir(settings.AVATARS_DIR)


def test_compose_mounts_the_default_location_writable():
    """正式機的頭像資料夾掛在容器裡的預設位置，而且可寫（TG 的自訂照片存在這裡）。"""
    compose = (BACKEND / "docker-compose.yml").read_text(encoding="utf-8")
    mounts = [line.strip().removeprefix("- ") for line in compose.splitlines() if line.strip().startswith("- /")]
    avatar_mounts = [mount for mount in mounts if "avatars" in mount]
    assert avatar_mounts == ["/DATA/AppData/FluencyTides/backend/data/avatars:/app/data/avatars"]


def test_missing_directory_gives_an_empty_list_and_says_where_to_put_avatars(tmp_path, caplog):
    """資料夾還沒建（剛部署、還沒放頭像）：清單是空的，log 說明頭像要自己放、位置由哪個設定決定。"""
    missing = tmp_path / "not-yet"
    with mock.patch.object(avatar_service, "AVATARS_DIR", missing), caplog.at_level(logging.WARNING):
        assert avatar_service.system_avatars() == []
        assert avatar_service.web_avatars() == []
        assert avatar_service.avatar_path("coach.jpg") is None
    assert str(missing) in caplog.text
    assert "AVATARS_DIR" in caplog.text


def test_a_tg_photo_creates_the_directory(tmp_path):
    """資料夾不存在時，TG 傳來的第一張自訂照片會把它建出來，之後就在清單上。"""
    folder = tmp_path / "data" / "avatars"
    anki = mock.Mock()
    anki.store_media_file = mock.AsyncMock()
    with mock.patch.object(avatar_service, "AVATARS_DIR", folder):
        name = asyncio.run(avatar_service.save_custom_avatar(anki, b"\xff\xd8\xff\xe0photo", 7))
        assert (folder / name).read_bytes() == b"\xff\xd8\xff\xe0photo"
        assert avatar_service.system_avatars() == [name]


def test_no_avatar_image_is_left_in_the_source_tree():
    """原始碼裡的舊位置不放頭像：角色圖有版權，repo 是公開的，``app/`` 也會整個打包進映像。

    2026-12-02 以前有兩張頭像在 ``app/assets/avatars``，已搬到版控外。本機若還留著那個資料夾，這裡會提醒搬走。
    """
    old_location = BACKEND / "app" / "assets" / "avatars"
    left = [file.name for file in old_location.glob("*") if file.suffix.lower() in avatar_service.AVATAR_SUFFIXES]
    assert left == [], f"請把這些頭像搬到 AVATARS_DIR 指的資料夾：{left}"
