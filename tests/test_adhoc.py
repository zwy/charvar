"""图片页（charvar.adhoc）：ComfyUI / OpenRouter 两条通路（MockTransport，不发真网）。"""
from __future__ import annotations

import io
import json
import pathlib

import httpx
import pytest
from PIL import Image

from charvar import adhoc, openrouter_image, storage
from charvar.exporters import comfyui as comfyui_exporter


def _png_bytes(color=(200, 100, 50), size=(64, 96)) -> bytes:
    # mock 产物要 ≥2 色：纯色会被 adhoc 的纯色帧检测当黑帧挡下（黑帧是坏产物）。
    # 用一块真色块而非单像素扰动 —— 缩到 32×32 时单像素差异会被均值抹平。
    buf = io.BytesIO()
    image = Image.new("RGB", size, color)
    image.paste(
        (max(color[0] - 60, 0), color[1], color[2]),
        (max(size[0] - 8, 0), 0, size[0], size[1]),
    )
    image.save(buf, format="PNG")
    return buf.getvalue()


def _ref_image(tmp_path, name="ref.png", size=(3000, 2000)) -> pathlib.Path:
    path = tmp_path / name
    Image.new("RGB", size, (10, 20, 30)).save(path, format="PNG")
    return path


def _setup_workflows(tmp_path, monkeypatch) -> pathlib.Path:
    """造两对 workflow + mapping（t2i / edit），结构照真实内置 workflow 的关键部分。"""
    workflows_dir = tmp_path / "workflows"
    workflows_dir.mkdir()
    t2i_workflows: dict[str, dict] = {
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}},
        "47": {"class_type": "SaveImage", "inputs": {"filename_prefix": "p"}},
        "55": {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
    }
    # edit workflow 多两个 LoadImage 槽位（对应 image / image2）
    edit_workflows: dict[str, dict] = {
        **t2i_workflows,
        "470": {"class_type": "LoadImage", "inputs": {"image": "ref.png"}},
        "471": {"class_type": "LoadImage", "inputs": {"image": "ref.png"}},
    }
    (workflows_dir / "TestT2I.json").write_text(json.dumps(t2i_workflows), encoding="utf-8")
    (workflows_dir / "TestEdit.json").write_text(json.dumps(edit_workflows), encoding="utf-8")
    latent = [
        {"field": "width", "node_id": "55", "input_key": "width", "default": 1024},
        {"field": "height", "node_id": "55", "input_key": "height", "default": 1024},
    ]
    t2i_mappings = [
        {"field": "prompt", "node_id": "11", "input_key": "text", "required": True},
        {"field": "filename_prefix", "node_id": "47", "input_key": "filename_prefix"},
        {"field": "seed", "node_id": "55", "input_key": "seed", "mode": "increment", "default": 0},
        *latent,
    ]
    edit_mappings = [
        {"field": "image", "node_id": "470", "input_key": "image", "required": False,
         "on_missing": {"remove_node": True}},
        {"field": "image2", "node_id": "471", "input_key": "image", "required": False,
         "on_missing": {"remove_node": True}},
        {"field": "prompt", "node_id": "11", "input_key": "text", "required": True},
        {"field": "filename_prefix", "node_id": "47", "input_key": "filename_prefix"},
        {"field": "seed", "node_id": "55", "input_key": "seed", "mode": "increment", "default": 0},
        *latent,
    ]
    (workflows_dir / "TestT2I.mapping.json").write_text(
        json.dumps({"output_nodes": ["47"], "mappings": t2i_mappings}), encoding="utf-8"
    )
    (workflows_dir / "TestEdit.mapping.json").write_text(
        json.dumps({"output_nodes": ["47"], "mappings": edit_mappings}), encoding="utf-8"
    )
    monkeypatch.setenv("COMFYUI_WORKFLOWS_DIR", str(workflows_dir))
    return workflows_dir


def _mock_comfy(monkeypatch, uploads: list[str], payloads: list[dict]):
    """mock /upload/image + /prompt + /history + /view（照 tests/test_subject_images.py 的做法）。"""
    queued: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/upload/image":
            import re

            m = re.search(rb'filename="([^"]+)"', request.content)
            name = m.group(1).decode() if m else "uploaded.png"
            uploads.append(name)
            return httpx.Response(200, json={"name": name, "subfolder": "", "type": "input"})
        if request.url.path == "/prompt":
            body = json.loads(request.content.decode())
            pid = f"pid-{len(queued)}"
            queued.append(body)
            return httpx.Response(200, json={"prompt_id": pid})
        if request.url.path.startswith("/history/"):
            pid = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    pid: {
                        "status": {"completed": True},
                        "outputs": {
                            "47": {"images": [{"filename": pid + ".png", "subfolder": "", "type": "output"}]}
                        },
                    }
                },
            )
        if request.url.path == "/view":
            return httpx.Response(200, content=_png_bytes(), headers={"content-type": "image/png"})
        return httpx.Response(404)

    class FakeClient:
        def __init__(self, **kw):
            self._inner = httpx.Client(transport=httpx.MockTransport(handler))

        def __enter__(self):
            return self._inner

        def __exit__(self, *args):
            self._inner.close()

    monkeypatch.setattr(comfyui_exporter, "_httpx_client", lambda **kw: FakeClient(**kw))
    return queued


def _transparent_png_bytes() -> bytes:
    """带透明通道的贴纸图：透明底 + 彩色块（>1 色，躲过纯色帧检测）。"""
    buf = io.BytesIO()
    image = Image.new("RGBA", (64, 96), (0, 0, 0, 0))
    image.paste((200, 100, 50, 255), (8, 8, 56, 88))
    image.paste((30, 90, 200, 255), (20, 20, 44, 40))
    image.save(buf, format="PNG")
    return buf.getvalue()


def _fake_openrouter(monkeypatch, *, images=None, error=None, request_body=None):
    """打桩 openrouter_image.generate_image，记录每次调用的参数。"""
    calls: list[dict] = []

    def fake_generate(**kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        return openrouter_image.GenerateImageResult(
            generation_id="g1",
            created=1,
            images=images if images is not None else [_png_bytes()],
            media_types=["image/png"],
            usage={"cost": 0.01},
            request_body=dict(request_body) if request_body is not None else {},
        )

    monkeypatch.setattr(openrouter_image, "generate_image", fake_generate)
    return calls


@pytest.fixture()
def env(tmp_path, monkeypatch):
    """隔离数据目录 + 准备 workflow 与设置。"""
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    _setup_workflows(tmp_path, monkeypatch)
    with storage.connect() as conn:
        storage.set_setting(conn, "comfy_t2i_workflow", "TestT2I")
        storage.set_setting(conn, "comfy_edit_workflow", "TestEdit")
    return tmp_path


# ---------- ComfyUI 通路 ----------

def test_comfy_t2i_injects_dimensions(env, monkeypatch):
    """无参考图 → 选 t2i workflow；画幅按 --aspect 注入 EmptyLatentImage。"""
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="a red apple", backend="comfyui", aspect_ratio="16:9", resolution="1k",
    ))
    assert result.status == "ready"
    assert result.provider == "comfyui"
    assert result.width == 64 and result.height == 96  # mock 返回的图片实际尺寸
    assert queued and "470" not in queued[0]["prompt"]  # 没带参考图 → LoadImage 不在 payload
    assert queued[0]["prompt"]["55"]["inputs"]["width"] == 1024
    assert queued[0]["prompt"]["55"]["inputs"]["height"] == 576


def test_comfy_edit_uploads_unique_remote_names(env, tmp_path, monkeypatch):
    """两次生成的参考图 remote_name 必须不同（upload 用 overwrite=true，同名会互相覆盖）。"""
    uploads: list[str] = []
    _mock_comfy(monkeypatch, uploads, [])
    ref = _ref_image(tmp_path)
    for _ in range(2):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="same character", backend="comfyui", reference_paths=[ref],
        ))
    assert len(uploads) == 2
    assert uploads[0] != uploads[1]
    assert all(name.startswith("adhoc_") for name in uploads)


def test_comfy_edit_maps_refs_to_slots_in_order(env, tmp_path, monkeypatch):
    """参考图按序映射到 image / image2 槽位。"""
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    ref1 = _ref_image(tmp_path, "r1.png")
    ref2 = _ref_image(tmp_path, "r2.png")
    adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="comfyui", reference_paths=[ref1, ref2],
    ))
    assert queued
    payload = queued[0]["prompt"]
    assert payload["470"]["inputs"]["image"] == uploads[0]
    assert payload["471"]["inputs"]["image"] == uploads[1]
    # 未注入的槽位按 mapping 的 on_missing 摘掉
    assert "471" not in payload or payload["471"]["inputs"]["image"] == uploads[1]


def test_comfy_edit_removes_unused_slots(env, tmp_path, monkeypatch):
    """只给 1 张参考图时，没注入的 LoadImage 节点被摘掉。"""
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    ref = _ref_image(tmp_path)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="comfyui", reference_paths=[ref],
    ))
    payload = queued[0]["prompt"]
    assert "470" in payload
    assert "471" not in payload


def test_comfy_negative_prompt_explicit_empty_string(env, monkeypatch):
    """负向词传空串 = 明确不要（不能被 "if not value" 吞掉）。"""
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="comfyui", negative_prompt="",
    ))
    assert queued[0]["prompt"]["11"]["inputs"]["text"] == "p"
    # 空串仍要传下去：submit 内部按三态处理
    assert "negative_prompt" not in queued[0]["prompt"]["11"]["inputs"]


def test_comfy_seed_is_injected_verbatim(env, monkeypatch):
    """seed 走 mapping 的 increment 模式，index=0 时注入值 = 用户给的 seed。"""
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="comfyui", seed=4242))
    assert queued[0]["prompt"]["55"]["inputs"]["seed"] == 4242


def test_comfy_reference_is_preprocessed(env, tmp_path, monkeypatch):
    """参考图被压到长边 1536 / JPEG q88（统一预处理，不传原图）。"""
    uploads: list[str] = []
    _mock_comfy(monkeypatch, uploads, [])
    ref = _ref_image(tmp_path)
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="comfyui", reference_paths=[ref]))
    assert uploads[0].endswith(".jpg")  # 预处理输出恒为 JPEG
    cached = list((env / "generated" / "adhoc").glob("*/_ref_cache/*.jpg"))
    assert cached, "参考图预处理缓存没落盘"
    with Image.open(cached[0]) as image:
        assert max(image.size) <= 1536


# ---------- OpenRouter 通路 ----------

def test_openrouter_uses_explicit_pixels(env, monkeypatch):
    """画幅走显式像素（provider 的 aspect_ratio 枚举不含 21:9）。"""
    calls = _fake_openrouter(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="a red apple", backend="openrouter", aspect_ratio="16:9", resolution="1k",
    ))
    assert calls
    assert calls[0]["width"] == 1024
    assert calls[0]["height"] == 576
    assert result.provider == "openrouter"
    assert result.model


def test_openrouter_rewrites_reference_tags(env, tmp_path, monkeypatch):
    """有参考图 → <image1> 换成序数词。"""
    calls = _fake_openrouter(monkeypatch)
    ref = _ref_image(tmp_path)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="exactly as shown in <image1>", backend="openrouter", reference_paths=[ref],
    ))
    assert "the first reference image" in calls[0]["prompt"]
    assert "<image1>" not in calls[0]["prompt"]


def test_openrouter_strips_tags_without_refs(env, monkeypatch):
    """没参考图 → <image1> 指向子句整段摘掉。"""
    calls = _fake_openrouter(monkeypatch)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="Use <image1> as the reference for the identity.", backend="openrouter",
    ))
    assert "<image1>" not in calls[0]["prompt"]
    assert "reference" not in calls[0]["prompt"]


def test_openrouter_seed_is_normalized(env, monkeypatch):
    """超 2^53 的 seed 收敛到安全范围（provider 会 400）。"""
    calls = _fake_openrouter(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="openrouter", seed=2**60,
    ))
    # 发给 provider 的 seed 由 build_generate_body 内部收敛
    assert calls[0]["seed"] == 2**60  # generate_image 收到的是原始 seed
    assert result.seed == openrouter_image.normalize_seed(2**60)
    assert result.seed <= 2**53 - 1


def test_openrouter_background_transparent_passed_and_alpha_detected(env, monkeypatch):
    """background/output_format 透传给 generate_image；透明产物 has_alpha=True 并落 manifest。"""
    calls = _fake_openrouter(
        monkeypatch,
        images=[_transparent_png_bytes()],
        request_body={"background": "transparent", "output_format": "png"},
    )
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="sticker of a cat", backend="openrouter",
        background="transparent", output_format="png",
    ))
    assert calls[0]["background"] == "transparent"
    assert calls[0]["output_format"] == "png"
    assert result.background == "transparent"
    assert result.output_format == "png"
    assert result.has_alpha is True
    # 缩略图保 alpha（透明底不能压成黑底）
    with Image.open(result.thumb_path) as thumb:
        assert thumb.mode == "RGBA"
        assert thumb.convert("RGBA").getchannel("A").getextrema()[0] < 250
    manifest = json.loads(pathlib.Path(result.manifest_path).read_text(encoding="utf-8"))
    assert manifest["request"]["background"] == "transparent"
    assert manifest["request"]["output_format"] == "png"
    assert manifest["result"]["has_alpha"] is True


def test_openrouter_result_background_reflects_degraded_body(env, monkeypatch):
    """provider 拒收 background 降级后：result 记的是实际生效的请求体（空 = 没发）。"""
    calls = _fake_openrouter(monkeypatch, request_body={"output_format": "png"})
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="openrouter", background="transparent",
    ))
    assert calls[0]["background"] == "transparent"
    assert result.background == ""
    assert result.output_format == "png"
    assert result.has_alpha is False


def test_background_only_supported_on_openrouter(env):
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="comfyui", background="transparent",
        ))
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="comfyui", output_format="png",
        ))


def test_invalid_background_and_output_format_rejected(env, monkeypatch):
    _fake_openrouter(monkeypatch)
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="openrouter", background="pink",
        ))
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="openrouter", output_format="PNG!",
        ))


# ---------- 落盘与契约 ----------

def test_manifest_written(env, monkeypatch):
    """manifest.json 落盘且含请求与结果。"""
    _fake_openrouter(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="a red apple", backend="openrouter", seed=7,
    ))
    manifest_path = pathlib.Path(result.manifest_path)
    assert manifest_path.exists()
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert data["request"]["prompt"] == "a red apple"
    assert data["request"]["seed"] == 7
    assert data["request"]["backend"] == "openrouter"
    assert data["result"]["provider"] == "openrouter"
    assert data["error"] == ""


def test_does_not_write_runs_row(env, monkeypatch):
    """adhoc 不落 runs 表（不进生成历史 / 图片墙）。"""
    _fake_openrouter(monkeypatch)
    with storage.connect() as conn:
        before = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="openrouter"))
    with storage.connect() as conn:
        after = conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
    assert before == after == 0


def test_out_writes_explicit_path_with_given_suffix(env, tmp_path, monkeypatch):
    """--out 指定的文件确实存在，且后缀与用户指定一致。"""
    _fake_openrouter(monkeypatch)
    out = tmp_path / "deliverables" / "apple.png"
    result = adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="openrouter", out=out,
    ))
    assert out.exists()
    assert out.suffix == ".png"
    assert result.image_path == str(out)
    # manifest 仍在 data 目录（不污染用户目录）
    assert pathlib.Path(result.manifest_path).exists()
    assert str(tmp_path / "generated") in result.manifest_path


def test_out_content_matches_requested_format(env, tmp_path, monkeypatch):
    """后缀与实际格式不符时要转格式 —— 后缀不能骗人（下游按后缀读会出错）。"""
    webp = io.BytesIO()
    image = Image.new("RGB", (32, 32), (200, 30, 30))  # 色块：躲过纯色帧检测
    image.paste((255, 90, 30), (24, 0, 32, 32))
    image.save(webp, format="WEBP")
    _fake_openrouter(monkeypatch, images=[webp.getvalue()])
    out = tmp_path / "apple.png"
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="openrouter", out=out))
    with Image.open(out) as image:
        assert image.format == "PNG"


def test_out_without_suffix_keeps_real_format(env, tmp_path, monkeypatch):
    """--out 不给后缀时补上真实扩展名（内容与后缀仍一致）。"""
    webp = io.BytesIO()
    image = Image.new("RGB", (32, 32), (30, 30, 200))
    image.paste((90, 90, 255), (24, 0, 32, 32))
    image.save(webp, format="WEBP")
    _fake_openrouter(monkeypatch, images=[webp.getvalue()])
    out = tmp_path / "apple"
    result = adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="openrouter", out=out))
    written = pathlib.Path(result.image_path)
    assert written == tmp_path / "apple.webp"
    with Image.open(written) as image:
        assert image.format == "WEBP"


def test_empty_prompt_raises(env):
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(prompt="   ", backend="openrouter"))


def test_too_many_references_raises(env, tmp_path):
    refs = [_ref_image(tmp_path, f"r{i}.png") for i in range(5)]
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="openrouter", reference_paths=refs,
        ))


def test_missing_reference_raises(env, tmp_path):
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="openrouter", reference_paths=[tmp_path / "nope.png"],
        ))


def test_bad_comfy_url_scheme_raises(env):
    """缺 http:// 的地址要在提交前拦下（否则 httpx 报 UnsupportedProtocol）。"""
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(
            prompt="p", backend="comfyui", comfy_url="192.168.1.174:8188",
        ))


def test_bad_aspect_ratio_raises(env):
    with pytest.raises(adhoc.AdhocError):
        adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="openrouter", aspect_ratio="7:3"))


# ---------- 模式默认（t2i 文生图 / i2i 图片编辑） ----------


def test_openrouter_mode_defaults_follow_references(env, monkeypatch):
    """带参考图 = i2i 模式：模型/分辨率/质量按 i2i 组配置取；请求显式值优先。"""
    with storage.connect() as conn:
        storage.set_setting(conn, "openrouter", {
            "t2i_model": "t/t2i", "t2i_resolution": "1K", "t2i_quality": "",
            "i2i_model": "t/i2i", "i2i_resolution": "2K", "i2i_quality": "low",
            "api_key": "",
        })
    calls = _fake_openrouter(monkeypatch)
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="openrouter", resolution=""))
    assert calls[0]["model"] == "t/t2i"
    assert calls[0]["resolution"] == "1K"
    assert not calls[0]["quality"]  # 模式默认空 = 不发 quality 参数

    calls = _fake_openrouter(monkeypatch)
    ref = _ref_image(env)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="openrouter", reference_paths=[ref],
    ))
    assert calls[0]["model"] == "t/i2i"
    assert calls[0]["resolution"] == "2K"
    assert calls[0]["quality"] == "low"


def test_openrouter_explicit_params_beat_mode_defaults(env, monkeypatch):
    """请求显式给了 resolution / quality 就不动模式默认。"""
    with storage.connect() as conn:
        storage.set_setting(conn, "openrouter", {"t2i_model": "t/t2i", "t2i_quality": "high", "api_key": ""})
    calls = _fake_openrouter(monkeypatch)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="p", backend="openrouter", model="x/explicit", resolution="1k", quality="medium",
    ))
    assert calls[0]["model"] == "x/explicit"
    assert calls[0]["resolution"] == "1k"
    assert calls[0]["quality"] == "medium"


def test_openrouter_resolution_accepts_provider_enum(env):
    """provider 枚举写法（512/1K/1.5K/4K…）过格式校验；乱值报错。"""
    req = adhoc.AdhocRequest(prompt="p", backend="openrouter", resolution="1.5K")
    adhoc.validate(req)
    with pytest.raises(adhoc.AdhocError):
        adhoc.validate(adhoc.AdhocRequest(prompt="p", backend="openrouter", resolution="xxl"))
    # 空 = 跟随设置页/env 的模式默认
    adhoc.validate(adhoc.AdhocRequest(prompt="p", backend="openrouter", resolution=""))


# ---------- 即梦（Dreamina）通路 ----------


def _fake_dreamina(monkeypatch, *, error=None):
    """打桩 dreamina_image.generate，记录每次调用的参数；产物落到 download_dir。

    保留真实模块的提交前校验（提示词长度 / 比例 / 模型-分辨率）——
    这些是 generate() 的行为，别让假桩绕掉。
    """
    from charvar import dreamina_image as dm

    calls: list[dict] = []

    def fake_generate(**kwargs):
        calls.append(kwargs)
        has_refs = bool(kwargs.get("reference_paths"))
        dm.validate_prompt(str(kwargs.get("prompt") or ""), has_reference=has_refs)
        dm.validate_ratio(kwargs.get("ratio") or None)
        dm.validate_model_resolution(
            str(kwargs.get("model") or ""),
            dm.resolve_resolution(kwargs.get("resolution")),
            has_reference=has_refs,
        )
        if error is not None:
            raise error
        directory = pathlib.Path(kwargs["download_dir"])
        directory.mkdir(parents=True, exist_ok=True)
        image = directory / "dm-sid_image_1.png"
        dm_image = Image.new("RGB", (48, 72), (90, 40, 20))  # 色块：躲过纯色帧检测
        dm_image.paste((200, 140, 90), (40, 0, 48, 72))
        dm_image.save(image, format="PNG")
        return dm.DreaminaGenerateResult(
            submit_id="dm-sid-1",
            gen_status="success",
            images=[image],
            width=48,
            height=72,
            model=str(kwargs.get("model") or ""),
            ratio=str(kwargs.get("ratio") or ""),
            resolution=str(kwargs.get("resolution") or ""),
        )

    monkeypatch.setattr(dm, "generate", fake_generate)
    return calls


def test_dreamina_uses_settings_defaults(env, monkeypatch):
    with storage.connect() as conn:
        storage.set_setting(conn, "dreamina", {"model": "4.7", "resolution": "4K"})
    calls = _fake_dreamina(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina"))
    assert calls[0]["model"] == "seedream_4.7"
    assert calls[0]["resolution"] == "4K"
    assert result.provider == "dreamina"
    assert result.model == "seedream_4.7"
    assert result.prompt_id == "dm-sid-1"  # 即梦 submit_id 存 prompt_id 字段
    assert pathlib.Path(result.image_path).suffix == ".png"


def test_dreamina_falls_back_to_cli_defaults(env, monkeypatch):
    monkeypatch.delenv("DREAMINA_IMAGE_MODEL", raising=False)
    monkeypatch.delenv("DREAMINA_IMAGE_RESOLUTION", raising=False)
    calls = _fake_dreamina(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina"))
    assert calls[0]["model"] == "seedream_4.7"  # canvas 默认链：DB/env 都空也是显式默认档
    assert calls[0]["resolution"] == "2K"
    assert result.model == "seedream_4.7"


def test_dreamina_env_beats_cli_default_but_request_beats_all(env, monkeypatch):
    monkeypatch.setenv("DREAMINA_IMAGE_RESOLUTION", "4K")
    calls = _fake_dreamina(monkeypatch)
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina"))
    assert calls[0]["resolution"] == "4K"

    calls.clear()
    adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina", model="5.0Pro", resolution="1.5K"))
    assert calls[0]["model"] == "5.0Pro"
    assert calls[0]["resolution"] == "1.5K"  # 显式值原样传（大小写在 dreamina_image 归一）


def test_dreamina_rewrites_tags_like_openrouter(env, tmp_path, monkeypatch):
    calls = _fake_dreamina(monkeypatch)
    ref = _ref_image(tmp_path)
    adhoc.generate(adhoc.AdhocRequest(
        prompt="in the character sheet in <image1>, change pose", backend="dreamina",
        reference_paths=[ref],
    ))
    assert calls[0]["ratio"] == "3:4"
    assert "in the character sheet" in calls[0]["prompt"]
    assert "<image1>" not in calls[0]["prompt"]
    assert all(path.suffix == ".jpg" for path in calls[0]["reference_paths"])  # 统一预处理

    calls.clear()
    adhoc.generate(adhoc.AdhocRequest(prompt="A red apple. Use <image1> as the reference.", backend="dreamina"))
    assert "<image1>" not in calls[0]["prompt"]
    assert calls[0]["reference_paths"] is None


def test_dreamina_prompt_too_long_raises(env, monkeypatch):
    from charvar import dreamina_image as dm

    _fake_dreamina(monkeypatch)
    with pytest.raises(adhoc.AdhocError) as exc:
        adhoc.generate(adhoc.AdhocRequest(prompt="x" * 2500, backend="dreamina"))
    dm.validate_prompt("x" * 1200, has_reference=False)  # 上限内不报错对照


def test_dreamina_error_passthrough(env, monkeypatch):
    from charvar import dreamina_image as dm

    _fake_dreamina(monkeypatch, error=dm.DreaminaAuthError("即梦登录态无效：请先 dreamina login"))
    with pytest.raises(adhoc.AdhocError) as exc:
        adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina"))
    assert "dreamina login" in str(exc.value)

    _fake_dreamina(monkeypatch, error=dm.DreaminaTaskError("即梦任务失败：内容违规", submit_id="sid"))
    with pytest.raises(adhoc.AdhocError) as exc:
        adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina"))
    assert "内容违规" in str(exc.value)


def test_dreamina_manifest_records_seed_and_backend(env, monkeypatch):
    _fake_dreamina(monkeypatch)
    result = adhoc.generate(adhoc.AdhocRequest(prompt="p", backend="dreamina", seed=77))
    data = json.loads(pathlib.Path(result.manifest_path).read_text(encoding="utf-8"))
    assert data["request"]["backend"] == "dreamina"
    assert data["request"]["seed"] == 77  # 即梦不暴露 seed：请求值仅存档
    assert data["result"]["provider"] == "dreamina"

# ---------- 纯色帧检测（C8：上游偶发黑帧不再被当成功收纳） ----------

def _solid_png_bytes(color=(0, 0, 0), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def test_is_solid_frame_detects_uniform_pixels():
    assert adhoc._is_solid_frame(_solid_png_bytes((0, 0, 0)))
    assert adhoc._is_solid_frame(_solid_png_bytes((250, 250, 252)))
    assert not adhoc._is_solid_frame(_png_bytes())  # 双像素色：正常图放行
    assert not adhoc._is_solid_frame(b"not-an-image")  # 校验自身失败也放行


def _frame_gate(monkeypatch, verdicts: list[bool]) -> list[int]:
    """把纯色帧判定换成按次序回放的桩，并记录调用次数。"""
    calls: list[int] = []

    def fake(data: bytes) -> bool:
        calls.append(len(data))
        return verdicts.pop(0) if verdicts else False

    monkeypatch.setattr(adhoc, "_is_solid_frame", fake)
    return calls


def test_comfy_solid_frame_retried_then_recovers(env, monkeypatch):
    """第一次纯色帧 → 本机通路同参数自动重试一次 → 第二次正常按成功收纳。"""
    _mock_comfy(monkeypatch, [], [])
    _frame_gate(monkeypatch, [True, False])
    result = adhoc.generate(adhoc.AdhocRequest(prompt="x", backend="comfyui"))
    assert result.status == "ready"
    assert result.image_path
    with pathlib.Path(result.manifest_path).open(encoding="utf-8") as fh:
        manifest = json.load(fh)
    assert manifest["error"] == ""


def test_comfy_solid_frame_twice_fails_run(env, monkeypatch):
    """重试后仍纯色 → AdhocError；manifest 记 error 留痕。"""
    _mock_comfy(monkeypatch, [], [])
    _frame_gate(monkeypatch, [True, True])
    with pytest.raises(adhoc.AdhocError, match="自动重试"):
        adhoc.generate(adhoc.AdhocRequest(prompt="x", backend="comfyui"))
    run_dir = sorted((env / "generated" / "adhoc").glob("adhoc_*"))[-1]
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "纯色帧" in manifest["error"]


def test_openrouter_solid_frame_fails_without_retry(env, monkeypatch):
    """付费通路不自动重试（再跑一次就是再扣一次费），判失败留痕。"""
    calls = _fake_openrouter(monkeypatch)
    _frame_gate(monkeypatch, [True])
    with pytest.raises(adhoc.AdhocError, match="纯色帧"):
        adhoc.generate(adhoc.AdhocRequest(prompt="x", backend="openrouter"))
    assert len(calls) == 1


# ---------- 最近生成翻页 ----------


def _touch_recent_run(env, run_id, manifest=None):
    """手造一个只带 manifest.json 的 run 目录（列表只扫 manifest 留痕）。"""
    d = adhoc.run_dir(run_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(
        json.dumps(manifest or {"created_at": "", "request": {"prompt": run_id}}),
        encoding="utf-8",
    )


def test_list_recent_offset_paging(env):
    for i in range(1, 6):
        _touch_recent_run(env, f"adhoc_20300101-0000{i:02d}_aa{i}")
    assert adhoc.count_recent() == 5
    # 名字倒序 = 时间倒序：第一页拿最新 3 条
    page1 = adhoc.list_recent(limit=3)
    assert [r["run_id"] for r in page1] == [
        "adhoc_20300101-000005_aa5",
        "adhoc_20300101-000004_aa4",
        "adhoc_20300101-000003_aa3",
    ]
    assert [r["run_id"] for r in adhoc.list_recent(limit=3, offset=3)] == [
        "adhoc_20300101-000002_aa2",
        "adhoc_20300101-000001_aa1",
    ]
    # 越界返回空页；负 offset 钳到 0
    assert adhoc.list_recent(limit=3, offset=99) == []
    assert [r["run_id"] for r in adhoc.list_recent(limit=3, offset=-5)] == [
        r["run_id"] for r in page1
    ]
    # 只有目录没有 manifest 的不进列表也不进总数（_ 开头的暂存目录同理）
    (adhoc.adhoc_root() / "adhoc_20300101-000099_zz").mkdir()
    assert adhoc.count_recent() == 5
    assert len(adhoc.list_recent(limit=20, offset=99)) == 0


def test_list_recent_search_and_backend_filter(env):
    _touch_recent_run(env, "adhoc_20300101-000001_aa1", {
        "created_at": "2030-01-01 10:00:01",
        "request": {
            "backend": "comfyui", "prompt": "a red apple on a wooden table",
            "seed": 42, "aspect_ratio": "1:1", "resolution": "2k",
        },
    })
    _touch_recent_run(env, "adhoc_20300101-000002_aa2", {
        "created_at": "2030-01-02 11:00:02",
        "request": {
            "backend": "openrouter", "prompt": "a blue cat on a sofa",
            "negative_prompt": "blurry", "seed": 777, "aspect_ratio": "9:16",
            "resolution": "1.5K", "model": "meta/muse-image",
        },
    })
    _touch_recent_run(env, "adhoc_20300101-000003_aa3", {
        "created_at": "2030-01-03 12:00:03",
        "request": {
            "backend": "dreamina", "prompt": "雨中的女孩 RED APPLE",
            "seed": 7, "aspect_ratio": "3:4", "resolution": "2K", "model": "seedream_4.7",
        },
    })

    # 提示词命中（大小写不敏感；时间倒序）
    assert [r["run_id"] for r in adhoc.list_recent(q="apple")] == [
        "adhoc_20300101-000003_aa3",
        "adhoc_20300101-000001_aa1",
    ]
    # 多词 AND 语义（同 core.js matchesQuery）
    assert [r["run_id"] for r in adhoc.list_recent(q="red  APPLE")] == [
        "adhoc_20300101-000003_aa3",
        "adhoc_20300101-000001_aa1",
    ]
    assert adhoc.list_recent(q="red cat") == []
    # 提示词之外的字段：run_id / 日期 / seed / 模型 / 负向提示词 / 供应商中文别名
    assert [r["run_id"] for r in adhoc.list_recent(q="000002")] == ["adhoc_20300101-000002_aa2"]
    assert [r["run_id"] for r in adhoc.list_recent(q="2030-01-02")] == ["adhoc_20300101-000002_aa2"]
    assert [r["run_id"] for r in adhoc.list_recent(q="777")] == ["adhoc_20300101-000002_aa2"]
    assert [r["run_id"] for r in adhoc.list_recent(q="muse")] == ["adhoc_20300101-000002_aa2"]
    assert [r["run_id"] for r in adhoc.list_recent(q="blurry")] == ["adhoc_20300101-000002_aa2"]
    assert [r["run_id"] for r in adhoc.list_recent(q="即梦")] == ["adhoc_20300101-000003_aa3"]
    # backend 精确筛选（空 = 全部；未知值 = 空结果）
    assert [r["run_id"] for r in adhoc.list_recent(backend="openrouter")] == ["adhoc_20300101-000002_aa2"]
    assert adhoc.list_recent(backend="nope") == []
    # 搜索词与 backend 叠加
    assert [r["run_id"] for r in adhoc.list_recent(q="red apple", backend="dreamina")] == [
        "adhoc_20300101-000003_aa3"
    ]
    # 计数与分页走同一过滤口径
    assert adhoc.count_recent(q="apple") == 2
    assert adhoc.count_recent(backend="dreamina") == 1
    assert [r["run_id"] for r in adhoc.list_recent(limit=1, offset=1, q="apple")] == [
        "adhoc_20300101-000001_aa1"
    ]


def test_list_recent_exclude_failed(env):
    _touch_recent_run(env, "adhoc_20300101-000001_aa1", {
        "created_at": "2030-01-01 10:00:01", "request": {"prompt": "ok"},
    })
    _touch_recent_run(env, "adhoc_20300101-000002_aa2", {
        "created_at": "2030-01-02 11:00:02", "request": {"prompt": "bad"},
        "error": "ComfyUI 执行失败：OOM",
    })
    _touch_recent_run(env, "adhoc_20300101-000003_aa3", {
        "created_at": "2030-01-03 12:00:03",
        "request": {"prompt": "queued"},
        "result": {"status": "queued"},
    })
    # 默认全展示（含失败与已入队）
    assert adhoc.count_recent() == 3
    # exclude_failed 只摘掉 status=error 的失败记录，已入队保留
    assert adhoc.count_recent(exclude_failed=True) == 2
    assert [r["run_id"] for r in adhoc.list_recent(exclude_failed=True)] == [
        "adhoc_20300101-000003_aa3",
        "adhoc_20300101-000001_aa1",
    ]
    # 与其他过滤叠加，计数与分页同一口径
    assert [r["run_id"] for r in adhoc.list_recent(q="bad", exclude_failed=True)] == []
    assert adhoc.count_recent(q="bad", exclude_failed=True) == 0
    assert [r["run_id"] for r in adhoc.list_recent(limit=1, offset=1, exclude_failed=True)] == [
        "adhoc_20300101-000001_aa1"
    ]


def test_list_recent_cache_tracks_add_delete_and_rewrite(env):
    _touch_recent_run(env, "adhoc_20300101-000001_aa1", {
        "created_at": "", "request": {"prompt": "apple"},
    })
    assert adhoc.count_recent(q="apple") == 1
    # 新增 run 进缓存
    _touch_recent_run(env, "adhoc_20300101-000002_aa2", {
        "created_at": "", "request": {"prompt": "banana"},
    })
    assert adhoc.count_recent() == 2
    assert adhoc.count_recent(q="banana") == 1
    # manifest 改写后重读（mtime 变化）
    import os

    path = adhoc.run_dir("adhoc_20300101-000002_aa2") / "manifest.json"
    path.write_text(json.dumps({"created_at": "", "request": {"prompt": "cherry"}}), encoding="utf-8")
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 1_000_000))
    assert adhoc.count_recent(q="cherry") == 1
    assert adhoc.count_recent(q="banana") == 0
    # 删除目录后缓存剔除
    import shutil

    shutil.rmtree(adhoc.run_dir("adhoc_20300101-000001_aa1"))
    assert [r["run_id"] for r in adhoc.list_recent()] == ["adhoc_20300101-000002_aa2"]


# ---------- 收藏 ----------


def test_favorites_toggle_and_filter(env):
    _touch_recent_run(env, "adhoc_20300101-000001_aa1", {
        "created_at": "2030-01-01 10:00:01", "request": {"prompt": "a red apple"},
    })
    _touch_recent_run(env, "adhoc_20300101-000002_aa2", {
        "created_at": "2030-01-02 10:00:02", "request": {"prompt": "a blue cat"},
    })
    with storage.connect() as conn:
        # 默认未收藏
        assert [r["favorited"] for r in adhoc.list_recent(favorites=adhoc.favorite_run_ids(conn))] == [
            False, False,
        ]
        # 切换 = 收藏；再切 = 取消
        assert adhoc.toggle_favorite(conn, "adhoc_20300101-000001_aa1")["favorite"] is True
        assert adhoc.toggle_favorite(conn, "adhoc_20300101-000001_aa1")["favorite"] is False
        # 显式设定（幂等）
        assert adhoc.toggle_favorite(conn, "adhoc_20300101-000001_aa1", favorite=True)["favorite"] is True
        assert adhoc.toggle_favorite(conn, "adhoc_20300101-000001_aa1", favorite=True)["favorite"] is True
        favs = adhoc.favorite_run_ids(conn)
        assert favs == {"adhoc_20300101-000001_aa1"}
        # 列表记录带 favorited；favorite_only 过滤；计数同口径
        recs = adhoc.list_recent(favorites=favs)
        assert [(r["run_id"], r["favorited"]) for r in recs] == [
            ("adhoc_20300101-000002_aa2", False),
            ("adhoc_20300101-000001_aa1", True),
        ]
        only = adhoc.list_recent(favorite_only=True, favorites=favs)
        assert [r["run_id"] for r in only] == ["adhoc_20300101-000001_aa1"]
        assert only[0]["favorited"] is True
        assert adhoc.count_recent(favorite_only=True, favorites=favs) == 1
        assert adhoc.count_recent() == 2
        # 收藏筛选与搜索叠加
        assert adhoc.list_recent(q="blue", favorite_only=True, favorites=favs) == []
        # 删记录时清收藏行
        adhoc.clear_favorite(conn, "adhoc_20300101-000001_aa1")
        assert adhoc.favorite_run_ids(conn) == set()
    with storage.connect() as conn:
        with pytest.raises(FileNotFoundError):
            adhoc.toggle_favorite(conn, "adhoc_20300101-000099_nope")
        with pytest.raises(adhoc.AdhocError):
            adhoc.toggle_favorite(conn, "../evil")
