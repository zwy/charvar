"""GIF 通路单测：run_id 拦截、validate、暂存参考图五件套、同步生成落盘、失败留痕、列表。

openrouter_image.generate_gif 全打桩（不发自网请求）；模型目录注入本地缓存。
"""
from __future__ import annotations

import io
import json
import pathlib
import time
from pathlib import Path

import pytest
from PIL import Image

from charvar import adhoc_gif, openrouter_image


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
    ]
}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    cache = pathlib.Path(tmp_path) / "openrouter" / "api-response.json"
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(CATALOG), encoding="utf-8")
    return tmp_path


def _animated_gif_bytes() -> bytes:
    """真动画 GIF（3 帧）：验证 sniff/落盘/首帧缩略图/帧数统计。"""
    buffer = io.BytesIO()
    frames = [Image.new("RGB", (24, 24), (i * 60, 0, 0)) for i in range(3)]
    frames[0].save(buffer, format="GIF", save_all=True, append_images=frames[1:], duration=80, loop=0)
    return buffer.getvalue()


def fake_generate_gif(**kw):
    body = {"model": "openai/gpt-image-2.6-flare", "prompt": kw.get("prompt", "")}
    if kw.get("seed") is not None:
        body["seed"] = kw["seed"]  # 模拟清单声明了 seed 的模型把值带进请求体
    return openrouter_image.GenerateImageResult(
        generation_id="1_abcd",
        created=1,
        images=[_animated_gif_bytes()],
        media_types=["image/gif"],
        usage={"cost": 0.0631},
        request_body=body,
    )


# ---------- run_id 与目录 ----------


def test_run_dir_rejects_bad_ids(env):
    for bad in ("adhoc_x", "../etc", "gif_..evil", "", "gif_", "music_x"):
        with pytest.raises(adhoc_gif.AdhocGifError):
            adhoc_gif.run_dir(bad)
    good = adhoc_gif.run_dir("gif_20261210-101010_abcd1234")
    assert good == adhoc_gif.gif_root() / "gif_20261210-101010_abcd1234"


def test_gif_file_missing_raises(env):
    adhoc_gif.run_dir("gif_20261210-101010_abcd1234").mkdir(parents=True, exist_ok=True)
    with pytest.raises(FileNotFoundError):
        adhoc_gif.gif_file("gif_20261210-101010_abcd1234")
    with pytest.raises(FileNotFoundError):
        adhoc_gif.thumb_file("gif_20261210-101010_abcd1234")


# ---------- validate ----------


def test_validate_rejects_empty_prompt(env):
    with pytest.raises(adhoc_gif.AdhocGifError):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt="   "))
    with pytest.raises(adhoc_gif.AdhocGifError):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt=""))


def test_validate_rejects_bad_seed(env):
    req = adhoc_gif.GifRequest(prompt="x", seed="abc")
    with pytest.raises(adhoc_gif.AdhocGifError, match="seed"):
        adhoc_gif.validate(req)


def test_validate_rejects_bad_frame_params(env):
    with pytest.raises(adhoc_gif.AdhocGifError, match="frame_count"):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt="x", frame_count=65))
    with pytest.raises(adhoc_gif.AdhocGifError, match="frame_duration_ms"):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt="x", frame_duration_ms=10))


def test_validate_rejects_bad_n_and_background(env):
    with pytest.raises(adhoc_gif.AdhocGifError, match="张数"):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt="x", n=11))
    with pytest.raises(adhoc_gif.AdhocGifError, match="background"):
        adhoc_gif.validate(adhoc_gif.GifRequest(prompt="x", background="striped"))


def test_validate_rejects_missing_reference(env):
    req = adhoc_gif.GifRequest(prompt="x", reference_paths=[Path("/nonexistent/ref.png")])
    with pytest.raises(adhoc_gif.AdhocGifError, match="参考图不存在"):
        adhoc_gif.validate(req)


def test_validate_rejects_too_many_references(env):
    req = adhoc_gif.GifRequest(prompt="x", reference_paths=[Path("/nonexistent") for _ in range(5)])
    with pytest.raises(adhoc_gif.AdhocGifError, match="最多"):
        adhoc_gif.validate(req)


def test_request_seed_roundtrip(env):
    assert adhoc_gif.GifRequest(prompt="x", seed="").request_seed() is None
    assert adhoc_gif.GifRequest(prompt="x", seed="42").request_seed() == 42


# ---------- 暂存参考图（独立池） ----------


def _png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (10, 20, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


def test_staged_reference_roundtrip(env):
    path = adhoc_gif.save_staged_reference(_png_bytes(), "pic.png")
    staged = adhoc_gif.staged_reference(path.stem)
    assert staged.exists() and staged.suffix == ".png"
    assert staged.parent == adhoc_gif.refs_dir()
    assert str(adhoc_gif.refs_dir()).endswith("adhoc_gif/_refs")
    # 清掉
    adhoc_gif.clear_staged_references([path.stem])
    with pytest.raises(adhoc_gif.AdhocGifError):
        adhoc_gif.staged_reference(path.stem)


def test_staged_reference_rejects_gif_as_input(env):
    # GIF 作为参考图被拒（参考图是静态输入，动画帧没有意义）
    with pytest.raises(adhoc_gif.AdhocGifError, match="格式"):
        adhoc_gif.save_staged_reference(_animated_gif_bytes(), "anim.gif")


def test_staged_reference_rejects_bad_id(env):
    for bad in ("../etc/passwd", "zzz", "ab@cd", ""):
        with pytest.raises(adhoc_gif.AdhocGifError):
            adhoc_gif.staged_reference(bad)


def test_prune_staged_references(env):
    old = adhoc_gif.save_staged_reference(_png_bytes())
    fresh = adhoc_gif.save_staged_reference(_png_bytes())
    import os

    stale_time = time.time() - 25 * 3600
    os.utime(old, (stale_time, stale_time))
    removed = adhoc_gif.prune_staged_references()
    assert removed == 1
    assert not old.exists()
    assert fresh.exists()


# ---------- generate（同步全流程） ----------


def test_generate_happy_path(env, monkeypatch):
    monkeypatch.setattr(openrouter_image, "generate_gif", fake_generate_gif)
    result = adhoc_gif.generate(adhoc_gif.GifRequest(prompt="waving", frame_count=8, frame_duration_ms=100))
    assert result.provider == "openrouter"
    assert result.model == "openai/gpt-image-2.6-flare"
    assert result.seed_sent is None
    gif = Path(result.gif_path)
    assert gif.exists() and gif.suffix == ".gif"
    assert result.size_bytes == len(gif.read_bytes())
    assert result.frames_actual == 3  # PIL 数出真帧数
    assert result.cost_real == 0.0631
    assert result.run_id.startswith("gif_")
    thumb = Path(result.thumb_path)
    assert thumb.exists() and thumb.suffix == ".webp"

    with Image.open(gif) as probe:
        assert probe.is_animated
    manifest = adhoc_gif.read_manifest(result.run_id)
    assert manifest["status"] == "ready"
    assert manifest["request"]["prompt"] == "waving"
    assert manifest["result"]["gif_path"] == result.gif_path


def test_generate_clears_staged_refs_on_success(env, monkeypatch):
    monkeypatch.setattr(openrouter_image, "generate_gif", fake_generate_gif)
    staged = adhoc_gif.save_staged_reference(_png_bytes())
    result = adhoc_gif.generate(
        adhoc_gif.GifRequest(prompt="x", reference_paths=[staged], staged_ref_ids=[staged.stem])
    )
    assert result.run_id
    assert not staged.exists()  # 成功即清（失败则保留以便重试）


def test_generate_seed_passthrough(env, monkeypatch):
    seen = {}

    def spy_generate(**kw):
        seen.update(kw)
        return fake_generate_gif(**kw)

    monkeypatch.setattr(openrouter_image, "generate_gif", spy_generate)
    result = adhoc_gif.generate(adhoc_gif.GifRequest(prompt="x", seed="123"))
    assert seen["seed"] == 123
    assert result.seed_sent == 123


def test_generate_failure_leaves_manifest(env, monkeypatch):
    def boom(**kw):
        raise openrouter_image.OpenRouterAuthError("鉴权失败", http_status=401)

    monkeypatch.setattr(openrouter_image, "generate_gif", boom)
    with pytest.raises(adhoc_gif.AdhocGifError):
        adhoc_gif.generate(adhoc_gif.GifRequest(prompt="x"))
    records = adhoc_gif.list_recent()
    failed = [r for r in records if r["status"] == "failed"]
    assert failed and "鉴权失败" in json.dumps(failed[0]["error"], ensure_ascii=False)
    assert failed[0]["has_gif"] is False


def test_generate_rejects_bad_seed_before_submit(env, monkeypatch):
    seen = {"called": False}

    def spy(**kw):
        seen["called"] = True
        return fake_generate_gif(**kw)

    monkeypatch.setattr(openrouter_image, "generate_gif", spy)
    with pytest.raises(adhoc_gif.AdhocGifError, match="seed"):
        adhoc_gif.generate(adhoc_gif.GifRequest(prompt="x", seed="0x10"))
    assert seen["called"] is False  # 提交前拦，没烧一次计费


def test_generate_out_copy(env, monkeypatch):
    monkeypatch.setattr(openrouter_image, "generate_gif", fake_generate_gif)
    out = env / "exported" / "anim.gif"
    result = adhoc_gif.generate(adhoc_gif.GifRequest(prompt="x", out=out))
    assert out.exists()
    assert result.gif_path == str(out)


def test_generate_multi_image_n(env, monkeypatch):
    # n>1：data[] 多张 → 逐张落盘 original/000000..00000N + 缩略图
    gif_bytes = _animated_gif_bytes()

    def fake_two(**kw):
        return openrouter_image.GenerateImageResult(
            generation_id="2_abcd",
            created=1,
            images=[gif_bytes, gif_bytes, gif_bytes],
            media_types=["image/gif"] * 3,
            usage={"cost": 0.3},
            request_body={
                "model": "openai/gpt-image-2.6-flare",
                "n": kw.get("n"),
                "background": kw.get("background") or "",
            },
        )

    monkeypatch.setattr(openrouter_image, "generate_gif", fake_two)
    result = adhoc_gif.generate(
        adhoc_gif.GifRequest(prompt="x", n=3, background="transparent")
    )
    assert result.image_count == 3
    assert len(result.gif_paths) == 3
    for i, path in enumerate(result.gif_paths):
        assert Path(path).name == f"{i:06d}.gif"
        assert Path(path).exists()
        assert Path(result.thumb_path).parent.name == "thumbs"
        thumb = Path(path).parent.parent / "thumbs" / f"{i:06d}.webp"
        assert thumb.exists()
    assert result.size_bytes == len(gif_bytes) * 3
    assert result.background == "transparent"  # 实际发送了（桩的 request_body 有就记）
    manifest = adhoc_gif.read_manifest(result.run_id)
    assert manifest["request"]["n"] == 3
    # 按索引取图
    assert adhoc_gif.gif_file(result.run_id, 1) == Path(result.gif_paths[1])
    with pytest.raises(FileNotFoundError):
        adhoc_gif.gif_file(result.run_id, 3)
    with pytest.raises(FileNotFoundError):
        adhoc_gif.thumb_file(result.run_id, 3)


# ---------- list_recent ----------


def test_list_recent_order_and_fields(env, monkeypatch):
    monkeypatch.setattr(openrouter_image, "generate_gif", fake_generate_gif)
    first = adhoc_gif.generate(adhoc_gif.GifRequest(prompt="第一条", frame_count=6))
    second = adhoc_gif.generate(adhoc_gif.GifRequest(prompt="第二条", seed="7"))
    records = adhoc_gif.list_recent()
    runs = {r["run_id"]: r for r in records}
    assert first.run_id in runs and second.run_id in runs
    for run_id, prompt in ((first.run_id, "第一条"), (second.run_id, "第二条")):
        rec = runs[run_id]
        assert rec["prompt"] == prompt
        assert rec["has_gif"] is True
        assert rec["status"] == "ready"
        assert rec["cost_real"] == 0.0631
        assert rec["frames_actual"] == 3
    assert runs[first.run_id]["model"] == "openai/gpt-image-2.6-flare"


def test_list_recent_offset_paging(env):
    root = adhoc_gif.gif_root()
    ids = [f"gif_20300101-0000{i:02d}_gg{i}" for i in range(1, 6)]
    for run_id in ids:
        d = root / run_id
        d.mkdir(parents=True)
        (d / "manifest.json").write_text(
            json.dumps({"created_at": "", "status": "ready", "request": {"prompt": run_id}}),
            encoding="utf-8",
        )
    assert adhoc_gif.count_recent() == 5
    page1 = adhoc_gif.list_recent(limit=3)
    assert [r["run_id"] for r in page1] == list(reversed(ids[2:]))
    assert [r["run_id"] for r in adhoc_gif.list_recent(limit=3, offset=3)] == [
        "gif_20300101-000002_gg2",
        "gif_20300101-000001_gg1",
    ]
    assert adhoc_gif.list_recent(limit=3, offset=99) == []
    # 没有 manifest 的目录不算记录
    (root / "gif_20300101-000099_zz").mkdir()
    assert adhoc_gif.count_recent() == 5
