"""图片资产 API：history 同步 / 本地展示 / contact sheet。"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from charvar.api import build_app
from charvar.assets import ensure_thumb, resolve_run_asset, sheet_path, thumb_path
from charvar import storage
from charvar.models import GenerateResult, PromptItem


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path))
    return TestClient(build_app(static_dir=None, db_path=tmp_path / "test.db"))


def make_result(run_id: str = "demo_run") -> GenerateResult:
    return GenerateResult(
        run_id=run_id,
        subject_id="demo_subject",
        preset="test",
        seed=42,
        items=[
            PromptItem(
                index=0,
                variant_id="full_front",
                prompt="demo prompt",
                master="master",
                variant_text="variant",
                background="gray",
                lighting="soft light",
                caption="demo caption",
                meta={"framing": "full"},
            )
        ],
    )


def test_image_entry_reads_local_assets(tmp_path, monkeypatch, client):
    result = make_result()
    with storage.connect(tmp_path / "test.db") as conn:
        storage.save_run(conn, result)
        storage.save_comfy_submission(
            conn,
            result.run_id,
            0,
            "full_front",
            "prompt-1",
            "demo_subject_000_full_front",
            [{"filename": "a.png", "subfolder": "", "type": "output"}],
        )

    assets_dir = tmp_path / "generated" / result.run_id
    (assets_dir / "original").mkdir(parents=True)
    (assets_dir / "thumbs").mkdir(parents=True)
    Image.new("RGB", (32, 24), "red").save(assets_dir / "original" / "000000.png")

    response = client.get(f"/runs/{result.run_id}/images")
    assert response.status_code == 200
    data = response.json()
    assert data["completed"] == 1
    # 缓存穿透：URL 挂 prompt_id（重新生成换记录后参数变化 → 浏览器重新拉图）
    assert data["items"][0]["primary_url"].endswith("/comfy-image/0?v=prompt-1")
    assert data["items"][0]["thumb_url"].endswith("/assets/thumbs/000000.webp?v=prompt-1")
    assert (assets_dir / "thumbs" / "000000.webp").exists()


def test_comfy_image_serves_local_file(tmp_path, monkeypatch, client):
    result = make_result()
    with storage.connect(tmp_path / "test.db") as conn:
        storage.save_run(conn, result)
        storage.save_comfy_submission(
            conn,
            result.run_id,
            0,
            "full_front",
            "prompt-1",
            "demo_subject_000_full_front",
            [{"filename": "a.png", "subfolder": "", "type": "output"}],
        )
    assets_dir = tmp_path / "generated" / result.run_id
    (assets_dir / "original").mkdir(parents=True)
    Image.new("RGB", (40, 30), "green").save(assets_dir / "original" / "000000.png")

    response = client.get(f"/runs/{result.run_id}/comfy-image/0")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/png")


def test_asset_endpoints_resolve_relative_paths(tmp_path, monkeypatch, client):
    result = make_result()
    with storage.connect(tmp_path / "test.db") as conn:
        storage.save_run(conn, result)
        storage.save_comfy_submission(
            conn,
            result.run_id,
            0,
            "full_front",
            "prompt-1",
            "demo_subject_000_full_front",
            [{"filename": "a.png", "subfolder": "", "type": "output"}],
        )
    assets_dir = tmp_path / "generated" / result.run_id
    (assets_dir / "original").mkdir(parents=True)
    (assets_dir / "thumbs").mkdir(parents=True)
    Image.new("RGB", (8, 8), "blue").save(assets_dir / "thumbs" / "000000.webp")

    assert client.get(f"/runs/{result.run_id}/assets/thumbs/000000.webp").status_code == 200
    assert client.get(f"/runs/{result.run_id}/sheets/contact").status_code == 404
    traversal = client.get(f"/runs/{result.run_id}/assets/thumbs/..%2F..%2Ftest.db")
    assert traversal.status_code in (400, 404)


def test_contact_sheet_endpoint_creates_png(tmp_path, monkeypatch, client):
    result = make_result()
    with storage.connect(tmp_path / "test.db") as conn:
        storage.save_run(conn, result)
        storage.save_comfy_submission(
            conn,
            result.run_id,
            0,
            "full_front",
            "prompt-1",
            "demo_subject_000_full_front",
            [{"filename": "a.png", "subfolder": "", "type": "output"}],
        )
    assets_dir = tmp_path / "generated" / result.run_id
    (assets_dir / "original").mkdir(parents=True)
    Image.new("RGB", (40, 30), "blue").save(assets_dir / "original" / "000000.png")

    response = client.post(f"/runs/{result.run_id}/contact-sheet", json={"mode": "contact"})
    assert response.status_code == 200
    sheet_path = assets_dir / "sheets" / "contact_sheet.png"
    assert sheet_path.exists()


def test_make_thumb_and_webp_preserve_alpha(tmp_path):
    """透明底贴纸：缩略图与 WebP 版都要保住 alpha（不能 convert 成 RGB 压黑底）。"""
    from charvar.assets import make_thumb, make_webp

    source = tmp_path / "sticker.png"
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    image.paste((200, 80, 40, 255), (8, 8, 56, 56))
    image.save(source, format="PNG")

    thumb = make_thumb(source, tmp_path / "thumbs" / "000000.webp")
    with Image.open(thumb) as opened:
        assert opened.mode == "RGBA"
        assert opened.convert("RGBA").getchannel("A").getextrema()[0] == 0

    webp = make_webp(source, tmp_path / "webp" / "000000.webp")
    with Image.open(webp) as opened:
        assert opened.mode == "RGBA"
        assert opened.convert("RGBA").getchannel("A").getextrema()[0] == 0

