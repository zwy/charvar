"""主体档案图片：槽位/模板/上传/生成（MockTransport 全链路，不发真网）。"""
from __future__ import annotations

import io
import json
import pathlib

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from charvar.api import build_app
from charvar import llm, openrouter_image, paths, storage


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    app = build_app(static_dir=None, db_path=pathlib.Path(tmp_path) / "test.db")
    return TestClient(app)


def _png_bytes(color=(200, 100, 50), size=(64, 96)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _setup_workflows(tmp_path, monkeypatch, with_latent: bool = False) -> pathlib.Path:
    workflows_dir = tmp_path / "workflows"
    workflows_dir.mkdir()
    workflows: dict[str, dict] = {
        "11": {"class_type": "CLIPTextEncode", "inputs": {"text": "x"}},
        "470": {"class_type": "LoadImage", "inputs": {"image": "ref.png"}},
        "47": {"class_type": "SaveImage", "inputs": {"filename_prefix": "p"}},
    }
    if with_latent:
        workflows["55"] = {"class_type": "EmptyLatentImage", "inputs": {"width": 1024, "height": 1024, "batch_size": 1}}
    (workflows_dir / "TestT2I.json").write_text(json.dumps(workflows), encoding="utf-8")
    t2i_mappings = [
        {"field": "prompt", "node_id": "11", "input_key": "text", "required": True},
        {"field": "filename_prefix", "node_id": "47", "input_key": "filename_prefix"},
    ]
    edit_mappings = [
        {"field": "image", "node_id": "470", "input_key": "image", "required": False},
        {"field": "prompt", "node_id": "11", "input_key": "text", "required": True},
        {"field": "filename_prefix", "node_id": "47", "input_key": "filename_prefix"},
    ]
    if with_latent:
        # 注入 target：EmptyLatentImage 的 width/height（真实 edit workflow 的出图尺寸入口）
        latent_mappings = [
            {"field": "width", "node_id": "55", "input_key": "width", "default": 1024},
            {"field": "height", "node_id": "55", "input_key": "height", "default": 1024},
        ]
        t2i_mappings += latent_mappings
        edit_mappings += latent_mappings
    (workflows_dir / "TestT2I.mapping.json").write_text(json.dumps({"output_nodes": ["47"], "mappings": t2i_mappings}), encoding="utf-8")
    (workflows_dir / "TestEdit.json").write_text(json.dumps(workflows), encoding="utf-8")
    (workflows_dir / "TestEdit.mapping.json").write_text(json.dumps({"output_nodes": ["47"], "mappings": edit_mappings}), encoding="utf-8")
    monkeypatch.setenv("COMFYUI_WORKFLOWS_DIR", str(workflows_dir))
    client_settings = {"comfy_t2i_workflow": "TestT2I", "comfy_edit_workflow": "TestEdit"}
    return client_settings


def _mock_comfy(monkeypatch, uploads: list[str], payloads: list[dict], state: dict | None = None):
    """mock /upload/image + /prompt + /history + /view；state["complete"]=False 时 history 不完成。"""
    queued: list = []
    state = state if state is not None else {"complete": True}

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
            if not state.get("complete", True):
                return httpx.Response(200, json={pid: {"status": {}}})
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

    from charvar.exporters import comfyui as comfyui_exporter

    monkeypatch.setattr(comfyui_exporter, "_httpx_client", lambda **kw: FakeClient(**kw))
    return queued


def test_slots_and_template_roundtrip(client):
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    data = client.get("/subjects/demo_witch/images").json()
    assert data["kinds"] == ["character_sheet", "headshot", "portrait", "front", "side", "behind"]
    assert len(data["slots"]) == 6
    assert all(slot["status"] == "empty" and not slot["is_ready"] for slot in data["slots"])
    assert data["slots"][0]["label"] == "人物半身像＋三视图"

    assert client.get("/subjects/demo_witch/template").status_code == 404
    put = client.put("/subjects/demo_witch/template", json={"template_md": "# 模板\n正文"})
    assert put.status_code == 200
    assert client.get("/subjects/demo_witch/template").text == "# 模板\n正文"
    assert client.get("/subjects/missing/images").status_code == 404
    # 未知 kind
    assert client.get("/subjects/demo_witch/images/other/file").status_code == 400


def test_upload_and_delete(client, tmp_path):
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/front/upload",
        files={"file": ("front.png", _png_bytes(), "image/png")},
    )
    assert resp.status_code == 200
    slot = resp.json()
    assert slot["status"] == "ready" and slot["source"] == "uploaded" and slot["is_ready"]
    original = paths.subjects_dir() / "demo_witch" / "front.png"
    assert original.exists()
    assert (paths.subjects_dir() / "demo_witch" / "thumbs" / "front.webp").exists()
    assert client.get("/subjects/demo_witch/images/front/file").status_code == 200
    assert client.get("/subjects/demo_witch/images/front/thumb").status_code == 200

    # 非图片内容被拒
    bad = client.post(
        "/subjects/demo_witch/images/headshot/upload",
        files={"file": ("a.png", b"not-an-image", "image/png")},
    )
    assert bad.status_code == 400

    delete = client.delete("/subjects/demo_witch/images/front").json()
    assert delete["removed"] is True
    assert not original.exists()
    assert client.get("/subjects/demo_witch/images/front/file").status_code == 404


def test_generate_requires_ready_sheet(client, tmp_path, monkeypatch):
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    _mock_comfy(monkeypatch, [], [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "edit headshot"},
    )
    assert resp.status_code == 409
    assert "character_sheet" in resp.json()["detail"]


def test_generate_edit_uses_uploaded_sheet(client, tmp_path, monkeypatch):
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    up = client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )
    assert up.json()["is_ready"]

    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "chest-up portrait of the same character", "seed": 3},
    )
    assert resp.status_code == 200, resp.text
    slot = resp.json()
    assert slot["status"] == "ready" and slot["source"] == "generated"
    assert uploads == ["demo_witch_character_sheet.jpg"]
    injected = queued[0]["prompt"]
    assert injected["470"]["inputs"]["image"] == "demo_witch_character_sheet.jpg"
    assert injected["11"]["inputs"]["text"] == "chest-up portrait of the same character"
    assert injected["47"]["inputs"]["filename_prefix"] == "demo_witch_000_headshot"
    assert (paths.subjects_dir() / "demo_witch" / "headshot.png").exists()
    assert (paths.subjects_dir() / "demo_witch" / "thumbs" / "headshot.webp").exists()
    slots = {s["kind"]: s for s in client.get("/subjects/demo_witch/images").json()["slots"]}
    assert slots["headshot"]["is_ready"] and slots["character_sheet"]["is_ready"]

    # 重新生成：同 remote_name 覆盖上传
    resp2 = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "v2", "seed": 4},
    )
    assert resp2.status_code == 200
    assert uploads == ["demo_witch_character_sheet.jpg", "demo_witch_character_sheet.jpg"]


def test_generate_sheet_uses_t2i_and_settings_size(client, tmp_path, monkeypatch):
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    queued = _mock_comfy(monkeypatch, [], [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate",
        json={"prompt": "character sheet, three views", "seed": 1},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "ready"
    # t2i：image 节点保持 workflow 内置默认（未注入参考图）
    payload = queued[0]["prompt"]
    assert payload["470"]["inputs"]["image"] == "ref.png"
    assert payload["47"]["inputs"]["filename_prefix"] == "demo_witch_000_character_sheet"


def test_generate_timeout_then_sync(client, tmp_path, monkeypatch):
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    monkeypatch.setenv("COMFYUI_TIMEOUT", "0.5")
    from charvar.exporters import comfyui as comfyui_exporter

    monkeypatch.setattr(comfyui_exporter.time, "sleep", lambda s: None)
    uploads: list[str] = []
    state = {"complete": False}
    _mock_comfy(monkeypatch, uploads, [], state)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )
    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "p", "seed": 9},
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "queued"
    assert resp.json()["prompt_id"] == "pid-0"

    state["complete"] = True
    synced = client.post("/subjects/demo_witch/images/headshot/sync").json()
    assert synced["status"] == "ready"
    assert (paths.subjects_dir() / "demo_witch" / "headshot.png").exists()


def test_generate_batch(client, tmp_path, monkeypatch):
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    uploads: list[str] = []
    _mock_comfy(monkeypatch, uploads, [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    storage.upsert_subject_image(conn, {"subject_id": "demo_witch", "kind": "headshot", "prompt": "p-head"})
    storage.upsert_subject_image(conn, {"subject_id": "demo_witch", "kind": "front", "prompt": "p-front"})
    # 缺 prompt 的 kind 触发 400
    resp = client.post("/subjects/demo_witch/images/generate-batch", json={"kinds": ["headshot", "side"]})
    assert resp.status_code == 400
    resp = client.post("/subjects/demo_witch/images/generate-batch", json={"kinds": ["headshot", "front"]})
    assert resp.status_code == 200
    slots = resp.json()["slots"]
    assert {s["kind"]: s["status"] for s in slots} == {"headshot": "ready", "front": "ready"}
    assert uploads == ["demo_witch_character_sheet.jpg"]  # 批量只上传一次参考图
    # character_sheet 不属于批量（edit）类型
    bad = client.post("/subjects/demo_witch/images/generate-batch", json={"kinds": ["character_sheet"]})
    assert bad.status_code == 400


def test_write_replaces_other_suffix_files(client, tmp_path, monkeypatch):
    """换后缀写入时旧文件必须清理：_original_file 按后缀序取图，残留会展示旧图。"""
    settings = _setup_workflows(tmp_path, monkeypatch)
    client.put("/settings", json=settings)
    _mock_comfy(monkeypatch, [], [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    def _jpeg_bytes() -> bytes:
        buf = io.BytesIO()
        Image.new("RGB", (64, 96), (10, 20, 30)).save(buf, format="JPEG")
        return buf.getvalue()

    # 上传路径：png → jpg
    client.post("/subjects/demo_witch/images/front/upload", files={"file": ("front.png", _png_bytes(), "image/png")})
    resp = client.post("/subjects/demo_witch/images/front/upload", files={"file": ("front.jpg", _jpeg_bytes(), "image/jpeg")})
    assert resp.status_code == 200
    assert (paths.subjects_dir() / "demo_witch" / "front.jpg").exists()
    assert not (paths.subjects_dir() / "demo_witch" / "front.png").exists()
    assert client.get("/subjects/demo_witch/images/front/file").status_code == 200

    # 生成路径：先上传 jpg 占位，生成（png 输出）后旧 jpg 被清理
    client.post("/subjects/demo_witch/images/character_sheet/upload", files={"file": ("sheet.png", _png_bytes(), "image/png")})
    client.post("/subjects/demo_witch/images/headshot/upload", files={"file": ("headshot.jpg", _jpeg_bytes(), "image/jpeg")})
    resp = client.post("/subjects/demo_witch/images/headshot/generate", json={"prompt": "p", "seed": 1})
    assert resp.status_code == 200, resp.text
    assert (paths.subjects_dir() / "demo_witch" / "headshot.png").exists()
    assert not (paths.subjects_dir() / "demo_witch" / "headshot.jpg").exists()
    assert client.get("/subjects/demo_witch/images/headshot/file").status_code == 200


def test_subject_delete_cascades(client, tmp_path):
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/front/upload",
        files={"file": ("front.png", _png_bytes(), "image/png")},
    )
    client.put("/subjects/demo_witch/template", json={"template_md": "# t"})
    assert client.delete("/subjects/demo_witch").status_code == 200
    assert not (paths.subjects_dir() / "demo_witch").exists()
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    assert storage.list_subject_images(conn, "demo_witch") == []
    assert storage.get_subject_template(conn, "demo_witch") is None

def test_suggest_prompt_persists_to_db(client, tmp_path, monkeypatch):
    """AI 起草结果必须落库（否则生成任一图后其他草稿会被前端态冲掉）。"""
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    monkeypatch.setattr(llm, "chat_json", lambda messages, **kwargs: {"prompt": "Drafted prompt only."})
    resp = client.post("/subjects/demo_witch/images/front/suggest-prompt")
    assert resp.status_code == 200
    assert resp.json()["prompt"] == "Drafted prompt only."
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    row = storage.get_subject_image(conn, "demo_witch", "front")
    assert row["prompt"] == "Drafted prompt only."
    assert row["status"] == "empty"  # 只写 prompt，状态机不动


def test_suggest_prompt_does_not_cap_max_tokens(client, monkeypatch):
    """起草请求不设 max_tokens：默认 None 会把长 JSON 截断成非法响应。

    与 llm_compose 的改写路径同理（见 _REWRITE_MAX_TOKENS 注释）。
    """
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    seen: dict = {}

    def _fake_chat_json(messages, **kwargs):
        seen.update(kwargs)
        return {"prompt": "Drafted."}

    monkeypatch.setattr(llm, "chat_json", _fake_chat_json)
    assert client.post("/subjects/demo_witch/images/front/suggest-prompt").status_code == 200
    assert seen.get("max_tokens", "missing") is None


def test_prompt_put_upsert_and_preserve(client, tmp_path):
    """手工编辑提示词落库：无行时建 empty 行；ready 行只改 prompt 不动文件/状态。"""
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    put1 = client.put("/subjects/demo_witch/images/front/prompt", json={"prompt": "  hand written  "})
    assert put1.status_code == 200
    assert put1.json()["prompt"] == "hand written"
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    row = storage.get_subject_image(conn, "demo_witch", "front")
    assert row["prompt"] == "hand written" and row["status"] == "empty"

    client.post(
        "/subjects/demo_witch/images/front/upload",
        files={"file": ("front.png", _png_bytes(), "image/png")},
    )
    put2 = client.put("/subjects/demo_witch/images/front/prompt", json={"prompt": "edited after upload"})
    row = storage.get_subject_image(conn, "demo_witch", "front")
    assert row["prompt"] == "edited after upload"
    assert row["status"] == "ready" and row["file_path"]  # 文件与 ready 状态原样保留

    assert client.put("/subjects/demo_witch/images/other/prompt", json={"prompt": "x"}).status_code == 400
    assert client.put("/subjects/missing/images/front/prompt", json={"prompt": "x"}).status_code == 404


def test_generate_edit_injects_slot_size(client, tmp_path, monkeypatch):
    """回归：edit 槽位生成必须注入「主体图默认尺寸」里的画幅——
    edit workflow 的出图 latent 是 EmptyLatentImage（不随参考图尺寸），
    不注入就落到 workflow 内置 1024×1024（1:1）。请求显式画幅优先于设置。"""
    settings = _setup_workflows(tmp_path, monkeypatch, with_latent=True)
    client.put("/settings", json=settings)
    queued = _mock_comfy(monkeypatch, [], [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )

    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "chest-up portrait of the same character", "seed": 3},
    )
    assert resp.status_code == 200, resp.text
    payload = queued[0]["prompt"]
    # headshot 默认 3:4/1k → 768×1024（长边 1024，短边取 64 倍数）
    assert payload["55"]["inputs"]["width"] == 768
    assert payload["55"]["inputs"]["height"] == 1024

    # 请求显式画幅优先于设置
    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate",
        json={"prompt": "p", "seed": 4, "aspect_ratio": "1:1"},
    )
    assert resp.status_code == 200
    payload = queued[1]["prompt"]
    assert payload["55"]["inputs"]["width"] == 1024
    assert payload["55"]["inputs"]["height"] == 1024


def test_generate_batch_injects_per_kind_size(client, tmp_path, monkeypatch):
    """批量生成按各槽位自己的画幅注入 width/height（3:4 headshot → 768×1024，
    2:3 front → 704×1024），参考图只上传一次，种子跨槽位递增。"""
    settings = _setup_workflows(tmp_path, monkeypatch, with_latent=True)
    client.put("/settings", json=settings)
    uploads: list[str] = []
    queued = _mock_comfy(monkeypatch, uploads, [])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )
    conn = storage.connect(pathlib.Path(tmp_path) / "test.db")
    storage.upsert_subject_image(conn, {"subject_id": "demo_witch", "kind": "headshot", "prompt": "p-head"})
    storage.upsert_subject_image(conn, {"subject_id": "demo_witch", "kind": "front", "prompt": "p-front"})

    resp = client.post("/subjects/demo_witch/images/generate-batch", json={"kinds": ["headshot", "front"], "seed": 5})
    assert resp.status_code == 200, resp.text
    assert uploads == ["demo_witch_character_sheet.jpg"]
    head, front = queued[0]["prompt"], queued[1]["prompt"]
    assert head["55"]["inputs"]["width"] == 768 and head["55"]["inputs"]["height"] == 1024
    assert front["55"]["inputs"]["width"] == 704 and front["55"]["inputs"]["height"] == 1024
    # 逐槽位提交 + index 递增 → 前缀序号与旧的单次提交一致
    assert head["47"]["inputs"]["filename_prefix"] == "demo_witch_000_headshot"
    assert front["47"]["inputs"]["filename_prefix"] == "demo_witch_001_front"


# ---------- OpenRouter 通路 ----------

def _fake_openrouter(monkeypatch, *, images=None, error=None):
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
            request_body={},
        )

    monkeypatch.setattr(openrouter_image, "generate_image", fake_generate)
    return calls


def test_subject_image_openrouter_generates_and_saves(client, tmp_path, monkeypatch):
    """OpenRouter 出图：落盘 + 缩略图 + 槽位状态机，provider 记 openrouter。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    calls = _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter",
        json={"prompt": "character sheet, three views", "seed": 3},
    )
    assert resp.status_code == 200, resp.text
    slot = resp.json()
    assert slot["status"] == "ready"
    assert slot["source"] == "generated"
    assert slot["provider"] == "openrouter"

    # 产物落 data/subjects/{id}/character_sheet.png + 缩略图
    assert (paths.subjects_dir() / "demo_witch" / "character_sheet.png").exists()
    assert (paths.subjects_dir() / "demo_witch" / "thumbs" / "character_sheet.webp").exists()

    # 文生图：不带参考图；画幅走 size 显式像素
    assert calls[0]["reference_paths"] == []
    assert calls[0]["width"] > 0 and calls[0]["height"] > 0
    assert calls[0]["seed"] == 3

    # 槽位接口能读回来
    slots = {s["kind"]: s for s in client.get("/subjects/demo_witch/images").json()["slots"]}
    assert slots["character_sheet"]["is_ready"]
    assert slots["character_sheet"]["provider"] == "openrouter"


def test_subject_image_openrouter_dependent_kind_uses_sheet_reference(client, tmp_path, monkeypatch):
    """其余 4 种：以 character_sheet 为参考图，并改写 <image1> 标签。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    calls = _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )

    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate-openrouter",
        json={"prompt": "chest-up portrait, same identity as <image1>", "seed": 1},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "ready"

    # 参考图 = 预处理过的 character_sheet（.jpg 压缩版）
    refs = calls[0]["reference_paths"]
    assert len(refs) == 1
    assert refs[0].name == "character_sheet.jpg"
    assert refs[0].exists()
    # 提示词里的 <image1> 换成序数词
    assert "<image1>" not in calls[0]["prompt"]
    assert "the first reference image" in calls[0]["prompt"]


def test_subject_image_openrouter_requires_ready_sheet(client, tmp_path, monkeypatch):
    """其余 4 种仍需先就绪 character_sheet（与 ComfyUI 通路同样的两步流程）。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    calls = _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    resp = client.post(
        "/subjects/demo_witch/images/headshot/generate-openrouter",
        json={"prompt": "p"},
    )
    assert resp.status_code == 409
    assert "character_sheet" in resp.json()["detail"]
    assert calls == []  # 没发请求


def test_subject_image_openrouter_requires_prompt(client, tmp_path, monkeypatch):
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"prompt": "  "}
    )
    assert resp.status_code == 400


def test_subject_image_openrouter_uses_saved_prompt_when_body_omits(client, tmp_path, monkeypatch):
    """请求体不带 prompt 时用槽位里已存的提示词（与 ComfyUI 通路同语义）。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    calls = _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.put("/subjects/demo_witch/images/character_sheet/prompt", json={"prompt": "saved prompt text"})

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"seed": 2}
    )
    assert resp.status_code == 200, resp.text
    assert calls[0]["prompt"] == "saved prompt text"


def test_subject_image_openrouter_surfaces_provider_error(client, tmp_path, monkeypatch):
    """provider 报错 → 502，且提示词/状态不被写坏。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    _fake_openrouter(monkeypatch, error=openrouter_image.OpenRouterFetchError("上游炸了"))
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"prompt": "p"}
    )
    assert resp.status_code == 502
    assert "上游炸了" in resp.json()["detail"]


def test_subject_image_openrouter_replaces_stale_suffix(client, tmp_path, monkeypatch):
    """OpenRouter 出 webp 时要清掉旧的 .png（_original_file 按后缀序取图）。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), (1, 2, 3)).save(buf, format="WEBP")
    _fake_openrouter(monkeypatch, images=[buf.getvalue()])
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"prompt": "p"}
    )
    assert resp.status_code == 200, resp.text
    d = paths.subjects_dir() / "demo_witch"
    assert (d / "character_sheet.webp").exists()
    assert not (d / "character_sheet.png").exists()


def test_subject_image_openrouter_returns_consistent_is_ready(client, tmp_path, monkeypatch):
    """返回的槽位必须自洽：status="ready" 时 is_ready 也要为 True。

    is_ready / original_url / thumb_url 只在 build_slot 里算，直接返回裸 slot
    会带上 is_ready=False（与 status="ready" 自相矛盾）。
    """
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"prompt": "p"}
    )
    slot = resp.json()
    assert slot["status"] == "ready"
    assert slot["is_ready"] is True
    assert slot["original_url"] == "/subjects/demo_witch/images/character_sheet/file"
    assert slot["thumb_url"] == "/subjects/demo_witch/images/character_sheet/thumb"


def test_subject_image_openrouter_uses_per_kind_default_size(client, tmp_path, monkeypatch):
    """每个槽位用自己配置的画幅（主体图默认尺寸），不是全局一套。"""
    monkeypatch.setenv("OP_IMAGE_API_KEY", "sk-test")
    calls = _fake_openrouter(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    client.put(
        "/settings",
        json={
            # 显式把模式分辨率定为 1k（覆盖 muse-image-2 的模型默认 4K），
            # 才能验证槽位各用各的画幅 / 档位
            "openrouter": {"t2i_resolution": "1k", "i2i_resolution": "1k"},
            "image_sizes": {
                "character_sheet": {"aspect_ratio": "16:9", "resolution": "1k"},
                "headshot": {"aspect_ratio": "3:4", "resolution": "1k"},
                "front": {"aspect_ratio": "2:3", "resolution": "1k"},
                "side": {"aspect_ratio": "2:3", "resolution": "1k"},
                "behind": {"aspect_ratio": "2:3", "resolution": "1k"},
            },
        },
    )

    client.post(
        "/subjects/demo_witch/images/character_sheet/generate-openrouter", json={"prompt": "p"}
    )
    client.post(
        "/subjects/demo_witch/images/character_sheet/upload",
        files={"file": ("sheet.png", _png_bytes(), "image/png")},
    )
    client.post(
        "/subjects/demo_witch/images/front/generate-openrouter", json={"prompt": "p"}
    )

    sheet, front = calls[0], calls[1]
    # 16:9 / 1k → 1024x576
    assert (sheet["width"], sheet["height"]) == (1024, 576)
    # 2:3 / 1k → 704x1024
    assert (front["width"], front["height"]) == (704, 1024)


# ---------- 即梦（Dreamina）通路 ----------

def _fake_dreamina(monkeypatch, *, error=None):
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
        Image.new("RGB", (40, 60), (5, 5, 5)).save(image, format="PNG")
        return dm.DreaminaGenerateResult(
            submit_id="dm-sid-1", gen_status="success", images=[image],
            width=40, height=60, model=str(kwargs.get("model") or ""),
            ratio=str(kwargs.get("ratio") or ""), resolution=str(kwargs.get("resolution") or ""),
        )

    monkeypatch.setattr(dm, "generate", fake_generate)
    return calls


def test_generate_dreamina_slots_two_step_flow(client, tmp_path, monkeypatch):
    """character_sheet 走 text2image（无参考图），其余槽以它为参考走 image2image。"""
    _setup_workflows(tmp_path, monkeypatch)
    calls = _fake_dreamina(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})

    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-dreamina",
        json={"prompt": "a character sheet of the same character"},
    )
    assert resp.status_code == 200, resp.text
    slot = resp.json()
    assert slot["status"] == "ready" and slot["provider"] == "dreamina"
    assert calls[0]["reference_paths"] is None
    assert calls[0]["ratio"] == "3:4"       # character_sheet 槽位默认画幅
    assert calls[0]["resolution"] == "2K"   # 设置/env 默认链的缺省档
    assert calls[0]["prompt"] == "a character sheet of the same character"  # 无标签句 → 原样
    assert (paths.subjects_dir() / "demo_witch" / "character_sheet.png").exists()
    assert (paths.subjects_dir() / "demo_witch" / "thumbs" / "character_sheet.webp").exists()

    # front 槽：自动带 character_sheet 作参考（image2image），画幅按槽位默认 2:3
    calls.clear()
    resp = client.post(
        "/subjects/demo_witch/images/front/generate-dreamina",
        json={"prompt": "full body front view <image1> same character"},
    )
    assert resp.status_code == 200, resp.text
    slot = resp.json()
    assert slot["provider"] == "dreamina"
    assert len(calls[0]["reference_paths"]) == 1
    assert calls[0]["ratio"] == "2:3"
    assert "the first reference image" in calls[0]["prompt"]
    assert "<image1>" not in calls[0]["prompt"]
    assert (paths.subjects_dir() / "demo_witch" / "front.png").exists()

    slots = {s["kind"]: s for s in client.get("/subjects/demo_witch/images").json()["slots"]}
    assert slots["character_sheet"]["is_ready"] and slots["front"]["is_ready"]


def test_generate_dreamina_prompt_limit_is_client_error(client, tmp_path, monkeypatch):
    """提示词超限是 400（输入错误），不是 502。"""
    _setup_workflows(tmp_path, monkeypatch)
    _fake_dreamina(monkeypatch)
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-dreamina",
        json={"prompt": "x" * 3000},
    )
    assert resp.status_code == 400, resp.text
    assert "上限" in resp.json()["detail"]


def test_generate_dreamina_auth_error_is_409(client, tmp_path, monkeypatch):
    _setup_workflows(tmp_path, monkeypatch)
    from charvar import dreamina_image as dm

    _fake_dreamina(monkeypatch, error=dm.DreaminaAuthError("即梦登录态无效"))
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    resp = client.post(
        "/subjects/demo_witch/images/character_sheet/generate-dreamina",
        json={"prompt": "x"},
    )
    assert resp.status_code == 409, resp.text


# ---------- 交付包图片导入（CLI/脚本侧） ----------

def test_import_image_file_creates_original_thumb_and_row(tmp_path, monkeypatch):
    """从磁盘装图：落盘 + 缩略图 + 槽位行一起到位（不用再手动补缩略图）。"""
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    from charvar import subject_images as service

    source = tmp_path / "pkg" / "front.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(_png_bytes())

    with storage.connect() as conn:
        slot = service.import_image_file(conn, "demo_witch", "front", source)

    assert slot.status == "ready"
    assert slot.source == "uploaded"
    assert (paths.subjects_dir() / "demo_witch" / "front.png").exists()
    thumb = paths.subjects_dir() / "demo_witch" / "thumbs" / "front.webp"
    assert thumb.exists() and thumb.stat().st_size > 0
    assert slot.thumb_url == "/subjects/demo_witch/images/front/thumb"


def test_import_image_file_replaces_old_suffix(tmp_path, monkeypatch):
    """换图换后缀时清掉旧文件（_original_file 按固定后缀序取图，留着会取错图）。"""
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    from charvar import subject_images as service

    stale = paths.subjects_dir() / "demo_witch" / "front.png"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(_png_bytes())
    source = tmp_path / "front.jpg"
    Image.new("RGB", (32, 32), (1, 2, 3)).save(source, format="JPEG")

    with storage.connect() as conn:
        service.import_image_file(conn, "demo_witch", "front", source)

    assert not stale.exists()
    assert (paths.subjects_dir() / "demo_witch" / "front.jpg").exists()


def test_import_image_file_rejects_broken_file(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    from charvar import subject_images as service

    broken = tmp_path / "front.png"
    broken.write_bytes(b"not an image")
    with storage.connect() as conn:
        with pytest.raises(service.SubjectImageError):
            service.import_image_file(conn, "demo_witch", "front", broken)


def test_detect_kind_recognises_slot_names():
    from charvar import subject_images as service

    assert service.detect_kind("character_sheet.png") == "character_sheet"
    assert service.detect_kind("FRONT.JPG") == "front"
    assert service.detect_kind("全场景通用提示词模板.md") is None


def test_missing_thumb_is_healed_on_read(client):
    """手动拷进目录的图：读槽位时补出缩略图，不再 404 / 不显示空预览。"""
    client.post("/subjects", json={"id": "demo_witch", "name": "演示"})
    target = paths.subjects_dir() / "demo_witch" / "front.png"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_png_bytes())

    slots = {s["kind"]: s for s in client.get("/subjects/demo_witch/images").json()["slots"]}
    assert slots["front"]["original_url"].endswith("/file")
    assert slots["front"]["thumb_url"].endswith("/thumb")
    assert (paths.subjects_dir() / "demo_witch" / "thumbs" / "front.webp").exists()
    assert client.get("/subjects/demo_witch/images/front/thumb").status_code == 200


def test_import_same_image_keeps_provider(tmp_path, monkeypatch):
    """重装同一张图（交付包回灌）不该抹掉「哪个后端出的」。"""
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    from charvar import subject_images as service

    source = tmp_path / "pkg" / "front.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(_png_bytes())
    with storage.connect() as conn:
        service.import_image_file(conn, "demo_witch", "front", source)
        row = storage.get_subject_image(conn, "demo_witch", "front")
        # 模拟「这张图是 ComfyUI 出的」
        row["source"] = "generated"
        row["provider"] = "comfyui"
        storage.upsert_subject_image(conn, row)

        slot = service.import_image_file(conn, "demo_witch", "front", source)
        assert slot.source == "generated"
        assert slot.provider == "comfyui"


def test_import_different_image_resets_provider(tmp_path, monkeypatch):
    """换成不同的图：来源标记回到「uploaded」，provider 清空。"""
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    from charvar import subject_images as service

    first = tmp_path / "a.png"
    first.write_bytes(_png_bytes(color=(200, 100, 50)))
    second = tmp_path / "b.png"
    second.write_bytes(_png_bytes(color=(10, 200, 90)))
    with storage.connect() as conn:
        service.import_image_file(conn, "demo_witch", "front", first)
        row = storage.get_subject_image(conn, "demo_witch", "front")
        row["source"] = "generated"
        row["provider"] = "comfyui"
        storage.upsert_subject_image(conn, row)

        slot = service.import_image_file(conn, "demo_witch", "front", second)
        assert slot.source == "uploaded"
        assert slot.provider is None
