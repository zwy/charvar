"""OpenRouter GIF 通路单测：目录过滤、请求体组装、sniff、同步生成与拒参降级。

HTTP 层全走 MockTransport（不发真网）；模型目录用本地缓存文件注入（镜像 test_openrouter_music）。
"""
from __future__ import annotations

import base64
import io
import json
import pathlib

import httpx
import pytest
from PIL import Image

from charvar import openrouter_image


_REAL_HTTP_CLIENT = openrouter_image._http_client

# sunburst 系的目录条目形状（supported_parameters 是 dict；output_format 声明 gif）
CATALOG = {
    "data": [
        {
            "id": "openai/gpt-image-2.6-flare",
            "name": "OpenAI: GPT Image 2.6 Flare",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
            "supported_parameters": {
                "aspect_ratio": {"type": "enum", "values": ["1:1", "16:9", "9:16"]},
                "output_format": {"type": "enum", "values": ["png", "jpeg", "webp", "gif"]},
                "quality": {"type": "enum", "values": ["auto", "low", "medium", "high"]},
                "background": {"type": "enum", "values": ["auto", "transparent", "opaque"]},
                "n": {"type": "range", "min": 1, "max": 10},
            },
        },
        {
            "id": "google/gemini-3-pro-image",
            "name": "Google: Gemini 3 Pro Image",
            "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["image"]},
            "supported_parameters": {
                "aspect_ratio": {"type": "enum", "values": ["1:1"]},
                "resolution": {"type": "enum", "values": ["1K", "2K"]},
            },
        },
    ]
}


GIF_BYTES = b"GIF89a" + b"\x00" * 8


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    cache = pathlib.Path(tmp_path) / "openrouter" / "api-response.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(CATALOG), encoding="utf-8")
    return tmp_path


def _install(env, handler):
    transport = httpx.MockTransport(handler)

    def factory(timeout: float, proxy: str | None = None) -> httpx.Client:
        return httpx.Client(transport=transport, timeout=httpx.Timeout(timeout, write=60.0))

    openrouter_image._http_client = factory  # type: ignore[assignment]


@pytest.fixture()
def restore_factory(env):
    yield
    openrouter_image._http_client = _REAL_HTTP_CLIENT  # type: ignore[assignment]


# ---------- 目录过滤 ----------


@pytest.mark.usefixtures("env")
def test_list_gif_models_filters_by_output_format():
    ids = [m["id"] for m in openrouter_image.list_gif_models()]
    assert ids == ["openai/gpt-image-2.6-flare"]
    # 非 gif 模型（gemini 没有 output_format）被滤掉


@pytest.mark.usefixtures("env")
def test_resolve_gif_model_default():
    assert openrouter_image.resolve_gif_model("") == "openai/gpt-image-2.6-flare"
    assert openrouter_image.resolve_gif_model("custom/model") == "custom/model"


# ---------- sniff ----------


@pytest.mark.usefixtures("env")
def test_sniff_image_ext_gif():
    assert openrouter_image.sniff_image_ext(GIF_BYTES) == "gif"
    assert openrouter_image.sniff_image_ext(b"\x89PNG\r\n\x1a\n") == "png"
    assert openrouter_image.sniff_image_ext(b"not an image") == "bin"


# ---------- build_gif_body ----------


@pytest.mark.usefixtures("env")
def test_gif_body_base_fields():
    body = openrouter_image.build_gif_body(prompt="waving storefront", model="openai/gpt-image-2.6-flare")
    assert body["model"] == "openai/gpt-image-2.6-flare"
    assert body["prompt"] == "waving storefront"
    assert body["output_format"] == "gif"
    # sprite sheet 语义：不发像素 size，也不发画幅（值空）
    assert "size" not in body
    assert "aspect_ratio" not in body
    assert "frame_count" not in body
    assert "output_compression" not in body
    # seed：声明集非空且没有 seed → 不发
    assert "seed" not in body


@pytest.mark.usefixtures("env")
def test_gif_body_frame_params():
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", frame_count=8, frame_duration_ms=100
    )
    assert body["frame_count"] == 8
    assert body["frame_duration_ms"] == 100
    # 边界：2-64 合法（含两端），越界/越下都拦
    ok_low = openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_count=2)
    ok_high = openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_count=64)
    assert ok_low["frame_count"] == 2 and ok_high["frame_count"] == 64
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_count=65)
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_count=1)
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_duration_ms=10)
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", frame_duration_ms=2001)


@pytest.mark.usefixtures("env")
def test_gif_body_aspect_ratio_in_enum_only():
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", aspect_ratio="16:9"
    )
    assert body["aspect_ratio"] == "16:9"
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", aspect_ratio="5:7"
    )
    assert "aspect_ratio" not in body


@pytest.mark.usefixtures("env")
def test_gif_body_quality_enum():
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", quality="high"
    )
    assert body["quality"] == "high"
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", quality="auto"
    )
    assert "quality" not in body
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", quality="max"
    )
    assert "quality" not in body  # 不在枚举（auto/low/medium/high）就不发


@pytest.mark.usefixtures("env")
def test_gif_body_background():
    # 目录声明了 background（auto/transparent/opaque）：非 auto 才发
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", background="transparent"
    )
    assert body["background"] == "transparent"
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", background="auto"
    )
    assert "background" not in body  # auto = 不发送
    body = openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare")
    assert "background" not in body


@pytest.mark.usefixtures("env")
def test_gif_body_n():
    body = openrouter_image.build_gif_body(
        prompt="x", model="openai/gpt-image-2.6-flare", n=3
    )
    assert body["n"] == 3  # 目录声明了 n（range 1-10）→ 发
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", n=0)
    with pytest.raises(openrouter_image.OpenRouterParamError):
        openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", n=11)
    # n=1 显式给也透传（语义与缺省等价）
    body = openrouter_image.build_gif_body(prompt="x", model="openai/gpt-image-2.6-flare", n=1)
    assert body["n"] == 1


def test_gif_generate_mock_transport(env, restore_factory):
    b64 = base64.b64encode(GIF_BYTES).decode("ascii")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/images")
        body = json.loads(request.content)
        assert body["output_format"] == "gif"
        return httpx.Response(
            200,
            json={
                "created": 1794000000,
                "data": [{"b64_json": b64, "media_type": "image/gif"}],
                "usage": {"cost": 0.0631},
            },
        )

    _install(env, handler)
    outcome = openrouter_image.generate_gif(
        prompt="x", model="openai/gpt-image-2.6-flare", frame_count=8
    )
    assert outcome.images[0] == GIF_BYTES
    assert outcome.media_types == ["image/gif"]
    assert outcome.cost == pytest.approx(0.0631)
    assert outcome.request_body["frame_count"] == 8


def test_gif_generate_degrades_rejected_frame_param(env, restore_factory):
    b64 = base64.b64encode(GIF_BYTES).decode("ascii")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        if "frame_count" in body:
            return httpx.Response(
                400,
                json={"error": {"message": "unknown parameter `frame_count` for this model"}},
            )
        return httpx.Response(
            200,
            json={
                "created": 1,
                "data": [{"b64_json": b64, "media_type": "image/gif"}],
                "usage": {"cost": 0.05},
            },
        )

    _install(env, handler)
    outcome = openrouter_image.generate_gif(
        prompt="x", model="openai/gpt-image-2.6-flare", frame_count=8
    )
    assert calls["n"] == 2  # 第一次带 frame_count 被拒，摘掉重试成功
    assert "frame_count" not in outcome.request_body


def test_gif_generate_degrades_rejected_transparent_background(env, restore_factory):
    """transparent 背景对 gif 被 provider 拒收 → 摘掉 background 重试一次。"""
    b64 = base64.b64encode(GIF_BYTES).decode("ascii")
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content)
        if "background" in body:
            return httpx.Response(
                400,
                json={"error": {"message": "transparent background is not supported for gif"}},
            )
        return httpx.Response(
            200,
            json={
                "created": 1,
                "data": [{"b64_json": b64, "media_type": "image/gif"}],
                "usage": {"cost": 0.05},
            },
        )

    _install(env, handler)
    outcome = openrouter_image.generate_gif(
        prompt="x", model="openai/gpt-image-2.6-flare", background="transparent"
    )
    assert calls["n"] == 2
    assert "background" not in outcome.request_body

