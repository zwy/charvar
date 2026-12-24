"""设置服务：默认值、partial 合并、api_key 掩码、llm_overrides。"""
from __future__ import annotations

import pathlib

import pytest
from fastapi.testclient import TestClient

from charvar.api import build_app
from charvar.settings_service import default_image_sizes, get_settings, llm_overrides
from charvar import storage


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)
    app = build_app(static_dir=None, db_path=pathlib.Path(tmp_path) / "test.db")
    return TestClient(app)


def test_defaults(client):
    data = client.get("/settings").json()
    assert data["comfy_t2i_workflow"] == "image_qwen_image_2_1_turbo_t2i_easy_api"
    assert data["comfy_edit_workflow"] == "image_qwen_image_2_1_turbo_image_edit_easy_api"
    assert set(data["image_sizes"].keys()) == {"character_sheet", "headshot", "portrait", "front", "side", "behind"}
    assert data["image_sizes"]["front"]["aspect_ratio"] == "2:3"
    assert data["image_sizes"]["character_sheet"]["aspect_ratio"] == "3:4"
    assert data["image_sizes"]["portrait"]["aspect_ratio"] == "4:5"
    assert data["llm_configured"] is False
    assert data["llm"]["api_key"] == ""


def test_partial_merge_persists(client, tmp_path):
    client.put("/settings", json={"default_negative_prompt": "blurry"})
    client.put("/settings", json={"llm": {"model": "m-1"}})
    data = client.get("/settings").json()
    assert data["default_negative_prompt"] == "blurry"
    assert data["llm"]["model"] == "m-1"
    # 直接读库确认持久化
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    assert get_settings(conn).default_negative_prompt == "blurry"


def test_api_key_masked(client):
    put = client.put("/settings", json={"llm": {"api_key": "sk-secret"}}).json()
    assert put["llm"]["api_key"] == ""
    assert put["llm_configured"] is True
    got = client.get("/settings").json()
    assert got["llm"]["api_key"] == ""
    assert got["llm_configured"] is True
    # 未知键被忽略而不是报错
    client.put("/settings", json={"bogus_key": 1})


def test_llm_overrides_blank_means_none(client, tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    assert llm_overrides(conn) is None
    storage.set_setting(conn, "llm", {"model": "m", "api_key": "k"})
    overrides = llm_overrides(conn)
    assert overrides == {"model": "m", "api_key": "k"}


def test_llm_api_key_kept_when_blank(client, tmp_path):
    db = pathlib.Path(tmp_path) / "test.db"
    client.put("/settings", json={"llm": {"api_key": "sk-keep", "base_url": "https://old"}})
    # 整行覆盖 + api_key 空 = 保留已存 key（读接口掩码无法回填，空串只能是「没改」）
    data = client.put("/settings", json={"llm": {"base_url": "https://new", "model": "m"}}).json()
    assert data["llm_configured"] is True
    settings = get_settings(storage.connect(db))
    assert settings.llm.api_key == "sk-keep"
    assert settings.llm.base_url == "https://new"
    assert settings.llm.model == "m"
    # 显式传新 key 正常覆盖
    client.put("/settings", json={"llm": {"api_key": "sk-new"}})
    settings = get_settings(storage.connect(db))
    assert settings.llm.api_key == "sk-new"


def test_openrouter_api_key_kept_when_blank_and_isolated_from_llm(client, tmp_path):
    """openrouter 留空保留它自己的 key；存 LLM 不会把 LLM key 抄进 openrouter。"""
    db = pathlib.Path(tmp_path) / "test.db"
    # 先只配 LLM key，再存 openrouter（api_key 留空）→ openrouter 保持为空，不借 LLM 的 key
    client.put("/settings", json={"llm": {"api_key": "sk-llm-only"}})
    client.put("/settings", json={"openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key": ""}})
    settings = get_settings(storage.connect(db))
    assert settings.openrouter.api_key == ""
    # 显式配好 openrouter key 后，整页保存（两边 api_key 都留空 / llm 换新 key）各自保留
    client.put("/settings", json={"openrouter": {"api_key": "sk-or-keep"}})
    client.put(
        "/settings",
        json={
            "llm": {"api_key": "sk-llm-new", "base_url": "https://ollama.example/v1", "model": "m"},
            "openrouter": {"api_key": "", "i2i_model": "meta/muse-image-2"},
        },
    )
    settings = get_settings(storage.connect(db))
    assert settings.llm.api_key == "sk-llm-new"
    assert settings.openrouter.api_key == "sk-or-keep"
    assert settings.openrouter.i2i_model == "meta/muse-image-2"


def test_default_image_sizes_shape():
    sizes = default_image_sizes()
    assert sizes["character_sheet"].aspect_ratio == "3:4"
    assert sizes["behind"].aspect_ratio == "2:3"
    assert sizes["portrait"].aspect_ratio == "4:5"
    # portrait 人脸特写默认 2k（ celeb100 人脸库 100/100 实测，人像细节需要 2k）
    assert sizes["portrait"].resolution == "2k"
    assert all(s.resolution == "1k" for k, s in sizes.items() if k != "portrait")


# ---------- OpenRouter 按模式配置（t2i 文生图 / i2i 图片编辑） ----------


def test_openrouter_per_mode_fields_and_legacy_migration(client, tmp_path):
    """旧的单模型配置（openrouter.model）迁移进 t2i/i2i_model；新字段各自可覆盖。"""
    db = pathlib.Path(tmp_path) / "test.db"
    client.put("/settings", json={"openrouter": {"model": "qwen/qwen-image-2.1-turbo"}})
    settings = get_settings(storage.connect(db))
    assert settings.openrouter.t2i_model == "qwen/qwen-image-2.1-turbo"
    assert settings.openrouter.i2i_model == "qwen/qwen-image-2.1-turbo"
    # 设置了 t2i_model 后 i2i 仍回退旧值；单独设置 i2i_model 则各自生效
    client.put(
        "/settings",
        json={"openrouter": {"t2i_model": "a/t2i", "i2i_model": "b/i2i"}},
    )
    settings = get_settings(storage.connect(db))
    assert settings.openrouter.t2i_model == "a/t2i"
    assert settings.openrouter.i2i_model == "b/i2i"


def test_openrouter_mode_config_merges_env(client, tmp_path, monkeypatch):
    """openrouter_mode_config：DB > env（model 走 resolve_model 全链路）。"""
    from charvar import settings_service

    monkeypatch.setenv("OP_IMAGE_T2I_MODEL", "env/t2i")
    monkeypatch.setenv("OP_IMAGE_I2I_RESOLUTION", "4K")
    db = pathlib.Path(tmp_path) / "test.db"
    client.put(
        "/settings",
        json={"openrouter": {"t2i_model": "db/t2i", "t2i_resolution": "2K", "t2i_quality": "high"}},
    )
    modes = settings_service.openrouter_mode_config(storage.connect(db))
    assert modes["t2i"] == {
        "model": "db/t2i", "resolution": "2K", "quality": "high", "output_format": ""
    }
    # i2i：模型没配 → env 链（i2i env 缺 → 旧 OP_IMAGE_MODEL 缺 → 默认 muse-image-2）；分辨率取 env
    assert modes["i2i"]["model"] == "meta/muse-image-2"
    assert modes["i2i"]["resolution"] == "4K"
    assert modes["i2i"]["quality"] == ""


def test_openrouter_mode_config_model_default_resolution(client, tmp_path, monkeypatch):
    """没配分辨率/env → 模型默认（muse-image-2 → 4K）。"""
    from charvar import settings_service

    for key in (
        "OP_IMAGE_MODEL", "OP_IMAGE_T2I_MODEL", "OP_IMAGE_I2I_MODEL",
        "OP_IMAGE_T2I_RESOLUTION", "OP_IMAGE_I2I_RESOLUTION",
    ):
        monkeypatch.delenv(key, raising=False)
    db = pathlib.Path(tmp_path) / "test.db"
    modes = settings_service.openrouter_mode_config(storage.connect(db))
    assert modes["i2i"]["model"] == "meta/muse-image-2"
    assert modes["i2i"]["resolution"] == "4K"
    assert modes["t2i"]["model"] == "meta/muse-image-2"
    assert modes["t2i"]["resolution"] == "4K"


# ---------- 即梦（Dreamina）设置 ----------

def test_dreamina_in_settings_payload(client):
    data = client.get("/settings").json()
    assert data["dreamina"] == {"model": "", "resolution": ""}
    assert isinstance(data["dreamina_cli_available"], bool)


def test_dreamina_roundtrip_and_full_dict_overwrite(client):
    """dreamina 与 llm/openrouter 同一存储惯例：顶层键整行覆盖，调用方要发全量 dict。"""
    client.put("/settings", json={"dreamina": {"model": "5.0Pro", "resolution": "4K"}})
    data = client.get("/settings").json()
    assert data["dreamina"]["model"] == "5.0Pro"
    assert data["dreamina"]["resolution"] == "4K"
    # 整行覆盖（和 openrouter 一样）：新 dict 里没有的子键会被清掉
    client.put("/settings", json={"dreamina": {"resolution": ""}})
    data = client.get("/settings").json()
    assert data["dreamina"]["model"] == ""
    assert data["dreamina"]["resolution"] == ""


def test_dreamina_config_chain(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DREAMINA_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("DREAMINA_IMAGE_RESOLUTION", raising=False)
    from charvar import storage
    from charvar.settings_service import dreamina_config

    conn = storage.connect(pathlib.Path(tmp_path) / "t.db")
    # env > 缺省（model 缺省链最终落到 canvas 默认档 seedream_4.7）
    monkeypatch.setenv("DREAMINA_IMAGE_RESOLUTION", "4K")
    cfg = dreamina_config(conn)
    assert cfg == {"model": "seedream_4.7", "resolution": "4K"}
    monkeypatch.delenv("DREAMINA_IMAGE_RESOLUTION", raising=False)
    # DB > env（旧 CLI 模型名经 LEGACY_ALIAS 映射）
    monkeypatch.setenv("DREAMINA_IMAGE_RESOLUTION", "4K")
    storage.set_setting(conn, "dreamina", {"model": "4.7", "resolution": "2K"})
    cfg = dreamina_config(conn)
    assert cfg == {"model": "seedream_4.7", "resolution": "2K"}


def test_dreamina_video_group(client, tmp_path):
    """即梦视频组：默认链占位（seedance_2.0_fast_vip）+ 保存白名单 + 落库回读。"""
    data = client.get("/settings").json()
    assert data["dreamina_video_default_model"] == "seedance_2.0_fast_vip"
    put = client.put("/settings", json={"dreamina_video": {"model": "seedance2.0_vip"}}).json()
    assert put["dreamina_video"]["model"] == "seedance2.0_vip"
    assert put["dreamina_video_default_model"] == "seedance_2.0_vip"
    got = client.get("/settings").json()
    assert got["dreamina_video"]["model"] == "seedance2.0_vip"
    # 空串落库 = 回默认链
    client.put("/settings", json={"dreamina_video": {"model": ""}})
    got = client.get("/settings").json()
    assert got["dreamina_video_default_model"] == "seedance_2.0_fast_vip"


def test_settings_payload_openrouter_image_default(client, monkeypatch):
    """面板「跟随设置默认（4K / low）」标签的数据源：DB > env > 模型默认。"""
    for key in (
        "OP_IMAGE_MODEL",
        "OP_IMAGE_T2I_MODEL",
        "OP_IMAGE_I2I_MODEL",
        "OP_IMAGE_T2I_RESOLUTION",
        "OP_IMAGE_I2I_RESOLUTION",
        "OP_IMAGE_T2I_QUALITY",
        "OP_IMAGE_I2I_QUALITY",
    ):
        monkeypatch.delenv(key, raising=False)
    client.put(
        "/settings",
        json={
            "openrouter": {
                "t2i_model": "openai/gpt-image-2.6-sunburst",
                "t2i_quality": "low",
                "i2i_model": "meta/muse-image-2",
                "i2i_resolution": "4K",
            }
        },
    )
    defaults = client.get("/settings").json()["openrouter_image_default"]
    assert defaults["t2i"]["model"] == "openai/gpt-image-2.6-sunburst"
    assert defaults["t2i"]["quality"] == "low"
    assert defaults["i2i"]["model"] == "meta/muse-image-2"
    assert defaults["i2i"]["resolution"] == "4K"
