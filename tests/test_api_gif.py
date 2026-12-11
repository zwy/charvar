"""GIF 的网页入口：/gifs/* 接口（打桩 + 本地目录注入，不发真网；镜像 test_api_music）。"""
from __future__ import annotations

import io
import json
import pathlib

import pytest
from PIL import Image
from fastapi.testclient import TestClient

from charvar import adhoc_gif, openrouter_image
from charvar.api import build_app


CATALOG = {
    "data": [
        {
            "id": "openai/gpt-image-2.6-flare",
            "name": "OpenAI: GPT Image 2.6 Flare",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
            "supported_parameters": {
                "aspect_ratio": {"type": "enum", "values": ["1:1", "16:9"]},
                "output_format": {"type": "enum", "values": ["png", "gif"]},
                "quality": {"type": "enum", "values": ["auto", "high"]},
            },
        },
        {
            "id": "openai/gpt-image-2.6-sunburst",
            "name": "OpenAI: GPT Image 2.6 Sunburst",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
            "supported_parameters": {
                "aspect_ratio": {"type": "enum", "values": ["1:1"]},
                "output_format": {"type": "enum", "values": ["png", "gif"]},
            },
        },
    ]
}


def _animated_gif_bytes() -> bytes:
    buffer = io.BytesIO()
    frames = [Image.new("RGB", (16, 16), (i * 80, 0, 0)) for i in range(2)]
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:], duration=80, loop=0)
    return buffer.getvalue()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    cache = pathlib.Path(tmp_path) / "openrouter" / "api-response.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(CATALOG), encoding="utf-8")
    # openrouter_image.generate_gif 打桩（adhoc_gif 与 api 层都经它）
    gif_bytes = _animated_gif_bytes()

    def fake_generate_gif(**kw):
        body = {"model": kw.get("model", ""), "prompt": kw.get("prompt", "")}
        return openrouter_image.GenerateImageResult(
            generation_id="1_abcd",
            created=1,
            images=[gif_bytes],
            media_types=["image/gif"],
            usage={"cost": 0.0631},
            request_body=body,
        )

    monkeypatch.setattr(openrouter_image, "generate_gif", fake_generate_gif)
    app = build_app(static_dir=None, db_path=pathlib.Path(tmp_path) / "test.db")
    return TestClient(app)


def test_gif_models_endpoint(client):
    resp = client.get("/gifs/models")
    assert resp.status_code == 200
    data = resp.json()
    assert data["default_model"] == "openai/gpt-image-2.6-flare"
    ids = [m["id"] for m in data["data"]]
    assert ids == ["openai/gpt-image-2.6-flare", "openai/gpt-image-2.6-sunburst"]
    flare = data["data"][0]
    assert "16:9" in flare["supported_aspect_ratios"]
    assert "high" in flare["supported_qualities"]


def test_gif_generate_returns_urls(client):
    resp = client.post(
        "/gifs/generate",
        json={"prompt": "接口实测", "frame_count": 8, "frame_duration_ms": 120, "seed": "7"},
    )
    assert resp.status_code == 200
    payload = resp.json()  # 同步通路：result 直接就是终态
    assert payload["model"] == "openai/gpt-image-2.6-flare"
    assert payload["frames_actual"] == 2
    assert payload["cost_real"] == 0.0631
    assert payload["gif_url"] == f"/gifs/{payload['run_id']}/image"
    assert payload["thumb_url"] == f"/gifs/{payload['run_id']}/thumb"
    image_resp = client.get(payload["gif_url"])
    assert image_resp.status_code == 200
    assert image_resp.headers["content-type"].startswith("image/gif")
    thumb_resp = client.get(payload["thumb_url"])
    assert thumb_resp.status_code == 200
    assert thumb_resp.headers["content-type"].startswith("image/webp")


def test_gif_generate_n_and_background_passthrough(client):
    # client fixture 的桩只回一张：这里验端点透传与 payload 形状（越界提交前拦）
    resp = client.post(
        "/gifs/generate",
        json={"prompt": "参数实测", "n": 2, "background": "opaque"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["image_count"] == 1  # fixture 桩只回一张
    assert payload["image_urls"] == [f"/gifs/{payload['run_id']}/image?index=0"]
    # 越界在提交前拦
    bad = client.post("/gifs/generate", json={"prompt": "x", "n": 11})
    assert bad.status_code == 400


def test_gif_image_index_param(client):
    created = client.post("/gifs/generate", json={"prompt": "索引实测"}).json()
    run_id = created["run_id"]
    # 只有 1 张：index 1 越界 404
    assert client.get(f"/gifs/{run_id}/image?index=1").status_code == 404
    resp = client.get(f"/gifs/{run_id}/thumb?index=0")
    assert resp.status_code == 200
    # index 必须 ≥0
    assert client.get(f"/gifs/{run_id}/image?index=-1").status_code == 422


def test_gif_generate_with_reference(client):
    # 暂存一张参考图 → staged_id 引用 → 生成成功后被清理
    png = io.BytesIO()
    Image.new("RGB", (8, 8), (1, 2, 3)).save(png, format="PNG")
    upload = client.post(
        "/gifs/references",
        files={"file": ("ref.png", png.getvalue(), "image/png")},
    )
    assert upload.status_code == 200
    ref_id = upload.json()["id"]
    created = client.post(
        "/gifs/generate",
        json={"prompt": "参考实测", "references": [{"staged_id": ref_id}]},
    ).json()
    assert created["status"] == "ready" if "status" in created else True
    preview = client.get(f"/gifs/reference/{ref_id}")
    assert preview.status_code == 404  # 成功即清


def test_gif_generate_empty_prompt_is_400(client):
    resp = client.post("/gifs/generate", json={"prompt": "   "})
    assert resp.status_code == 400


def test_gif_generate_bad_frames_is_400(client):
    resp = client.post("/gifs/generate", json={"prompt": "x", "frame_count": 100})
    assert resp.status_code == 400


def test_gif_generate_bad_reference_is_400(client):
    resp = client.post("/gifs/generate", json={"prompt": "x", "references": [{"staged_id": "ff" * 16}]})
    assert resp.status_code == 400


def test_gif_recent_list(client):
    client.post("/gifs/generate", json={"prompt": "列表实测"})
    resp = client.get("/gifs")
    assert resp.status_code == 200
    records = resp.json()
    assert records and records[0]["prompt"] == "列表实测"
    assert records[0]["has_gif"] is True
    assert resp.headers["X-Total-Count"] == "1"


def test_gif_manifest_endpoint(client):
    created = client.post("/gifs/generate", json={"prompt": "manifest 实测"}).json()
    resp = client.get(f"/gifs/{created['run_id']}/manifest")
    assert resp.status_code == 200
    assert resp.json()["request"]["prompt"] == "manifest 实测"


def test_gif_routes_order_literal_paths_first(client):
    # 字面路径不能被 /gifs/{run_id}/… 的通配吞掉
    assert client.get("/gifs/models").status_code == 200
    # 暂存图预览（GET /gifs/reference/{id}，单数）未知 id → 404
    assert client.get("/gifs/reference/ff" + "0" * 30).status_code == 404


def test_gif_image_rejects_bad_run_id(client):
    resp = client.get("/gifs/..%2Fetc/image")
    assert resp.status_code in (400, 404)


def test_gif_image_unknown_run_404(client):
    resp = client.get("/gifs/gif_20991231-000000_unknown/image")
    assert resp.status_code == 404


def test_gif_delete(client):
    created = client.post("/gifs/generate", json={"prompt": "删除实测"}).json()
    resp = client.delete(f"/gifs/{created['run_id']}")
    assert resp.status_code == 200
    assert client.get(f"/gifs/{created['run_id']}/image").status_code == 404
    assert client.get("/gifs").json() == []


def test_gif_reference_upload_rejects_gif(client):
    gif = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 0, 0)).save(gif, format="GIF")
    resp = client.post(
        "/gifs/references",
        files={"file": ("anim.gif", gif.getvalue(), "image/gif")},
    )
    assert resp.status_code == 400


def test_gif_settings_roundtrip(client):
    # 设置页保存 openrouter_gif.model → /settings 回读一致
    resp = client.put("/settings", json={"openrouter_gif": {"model": "openai/gpt-image-2.6-sunburst"}})
    assert resp.status_code == 200
    assert resp.json()["openrouter_gif"]["model"] == "openai/gpt-image-2.6-sunburst"
    # 默认链生效：/gifs/models 的 default_model 跟着换
    assert client.get("/gifs/models").json()["default_model"] == "openai/gpt-image-2.6-sunburst"
