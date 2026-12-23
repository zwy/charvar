"""costume convert（服装图 + 提示词 → 幽灵/平铺/人台制图提示词）：brief / 校验 / CLI 约定（不发真网）。"""
from __future__ import annotations

import json

import pytest
from PIL import Image
from typer.testing import CliRunner

from charvar import cli, costume_convert, llm

runner = CliRunner()

_CARD = {
    "title": "白裙蕾丝",
    "tags": ["白裙", "蕾丝"],
    "kind": "image",
    "raw_prompt": "1girl wearing a white lace dress with puff sleeves, holding a bag",
    "keypoints_prompt": "主题：白裙写真\n服装：白色蕾丝连衣裙，泡泡袖\n动作：手提包\n场景：街道",
}

_FLAT_PROMPT = (
    "Flat lay clothing product photography, top-down view, on a pure white background: "
    "one white lace dress with puff sleeves and a fitted waist, and a small white handbag. "
    "Laid flat and separated with a clear gap between pieces, no pieces overlapping, "
    "all edges fully inside the frame with margin around them, realistic relative sizes. "
    "Necklines and waistbands toward the top of the frame, hems toward the bottom. "
    "Soft diffused studio lighting from the upper left, faint contact shadows. "
    "No people, no mannequin, no hangers, no text."
)

_GHOST_PROMPT = (
    "Ghost mannequin product photography, front view, on a pure white background: "
    "a white lace dress with puff sleeves and a fitted waist, a pair of white sneakers floating below, "
    "and a small white handbag floating at the side. The dress keeps its worn three-dimensional shape, "
    "collar held up, sleeves with volume, hem falling naturally, the whole outfit centered and fully inside "
    "the frame with margin. Soft even studio lighting on a pure white seamless background, "
    "gentle shading showing fabric volume and folds. "
    "No person, no head, no face, no skin, no body, no mannequin, no hangers, no text, no watermark."
)


def _stderr(result) -> str:
    try:
        return result.stderr
    except ValueError:
        return result.output


def _fake_chat_json(monkeypatch, result=None, store=None):
    captured = {}

    def fake(messages, **kw):
        captured["messages"] = messages
        captured["kw"] = kw
        if store is not None:
            store.append(captured)
        return result if result is not None else {"prompt": _FLAT_PROMPT}

    monkeypatch.setattr(llm, "chat_json", fake)
    return captured


@pytest.fixture()
def _convert_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHARVAR_PRESETS_DIR", str(tmp_path / "presets"))
    return tmp_path


def _make_image(tmp_path, name="outfit.png"):
    path = tmp_path / name
    Image.new("RGB", (64, 80), (220, 200, 180)).save(path)
    return path


# ---------- parse_source / brief ----------

def test_parse_source_card_json_and_text():
    source = costume_convert.parse_source(json.dumps(_CARD, ensure_ascii=False))
    assert source["raw_prompt"].startswith("1girl")
    assert source["keypoints_prompt"].startswith("主题：")
    assert costume_convert.parse_source("白色蕾丝连衣裙") == {"text": "白色蕾丝连衣裙"}


def test_brief_flat_lay_contains_spec():
    source = costume_convert.parse_source("wearing a white lace dress")
    text = costume_convert.build_messages(
        source, display="flat_lay", image_data_urls=["data:image/jpeg;base64,AA"]
    )[0]["content"][0]["text"]
    for phrase in (
        "Flat lay clothing product photography, top-down view, on a pure white background:",
        "Laid flat and separated with a clear gap",
        "No people, no mannequin, no hangers, no text.",
        "exactly two stockings",
        "wearing",
        "原图是视觉事实",
        "不增删件",
        "不写滤镜",
    ):
        assert phrase in text, phrase


def test_brief_ghost_and_mannequin_anchors():
    source = {"text": "wearing a black dress"}
    ghost = costume_convert.build_messages(
        source, display="ghost", image_data_urls=["data:image/jpeg;base64,AA"]
    )[0]["content"][0]["text"]
    for phrase in (
        "Ghost mannequin product photography, front view, on a pure white background:",
        "No person, no head, no face, no skin, no body, no mannequin",
        "立体形态悬空陈列",
    ):
        assert phrase in ghost, phrase
    mannequin = costume_convert.build_messages(
        source, display="mannequin", image_data_urls=["data:image/jpeg;base64,AA"]
    )[0]["content"][0]["text"]
    for phrase in ("Apparel design illustration of", "headless, faceless mannequin torso", "No text, no numbers"):
        assert phrase in mannequin, phrase


def test_build_messages_requires_image_and_valid_display():
    with pytest.raises(ValueError, match="服装原图"):
        costume_convert.build_messages({"text": "x"}, display="ghost", image_data_urls=[])
    with pytest.raises(ValueError, match="展示形态"):
        costume_convert.build_messages(
            {"text": "x"}, display="flat", image_data_urls=["data:image/jpeg;base64,AA"]
        )
    with pytest.raises(ValueError, match="最多"):
        costume_convert.build_messages(
            {"text": "x"},
            display="ghost",
            image_data_urls=["data:image/jpeg;base64,AA"] * (costume_convert.MAX_IMAGES + 1),
        )
    with pytest.raises(ValueError, match="服装提示词"):
        costume_convert.build_messages({}, display="ghost", image_data_urls=["data:image/jpeg;base64,AA"])


def test_image_data_url_uses_llm_vision_spec(tmp_path):
    import base64
    import io as _io

    src = tmp_path / "big.png"
    Image.new("RGB", (1600, 2400), (120, 80, 60)).save(src)
    url = costume_convert.image_data_url(src)
    assert url.startswith("data:image/jpeg;base64,")
    raw = base64.b64decode(url.split(",", 1)[1])
    with Image.open(_io.BytesIO(raw)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == costume_convert.LLM_IMAGE_MAX_SIDE == 1024


# ---------- validate_result / clean_prompt ----------

def test_validate_result_clean_and_warnings():
    data = costume_convert.validate_result({"prompt": "```text\nprompt: " + _FLAT_PROMPT + "\nNegative Prompt: ugly\n```"}, display="flat_lay")
    assert data["prompt"] == _FLAT_PROMPT
    assert data["display"] == "flat_lay"
    assert any("Negative Prompt" in w for w in data["warnings"])

    ghost = costume_convert.validate_result({"prompt": _GHOST_PROMPT}, display="ghost")
    assert ghost["prompt"] == _GHOST_PROMPT and ghost["warnings"] == []


def test_validate_result_rejects_bad_prompts_and_warns():
    with pytest.raises(ValueError, match="为空"):
        costume_convert.validate_result({"prompt": "  "}, display="flat_lay")
    with pytest.raises(ValueError, match="过短"):
        costume_convert.validate_result({"prompt": "too short"}, display="flat_lay")
    with pytest.raises(ValueError, match="过长"):
        costume_convert.validate_result(
            {"prompt": _FLAT_PROMPT + "x" * costume_convert.MAX_PROMPT_CHARS}, display="flat_lay"
        )
    with pytest.raises(ValueError, match="参考图"):
        costume_convert.validate_result(
            {"prompt": _FLAT_PROMPT + " 以 <image1> 参考图为准"}, display="flat_lay"
        )

    warns = costume_convert.validate_result(
        {"prompt": "A white dress on a hanger, wearing it, CCD 滤镜, 低画质, 中文"}, display="flat_lay"
    )["warnings"]
    assert any("平铺头锚" in w for w in warns)
    assert any("No people" in w for w in warns)
    assert any("wearing" in w for w in warns)
    assert any("英文" in w for w in warns)
    assert any("滤镜" in w for w in warns)

    ghost_warn = costume_convert.validate_result(
        {"prompt": "A white dress product photo on a white background, detailed fabric texture and soft light."},
        display="ghost",
    )["warnings"]
    assert any("隐形模特头锚" in w for w in ghost_warn)
    assert any("No head" in w for w in ghost_warn)

    man_warn = costume_convert.validate_result(
        {"prompt": "Apparel design illustration of a dress shown on a torso with white background and soft shading."},
        display="mannequin",
    )["warnings"]
    assert any("mannequin" in w for w in man_warn)
    assert any("headless" in w for w in man_warn)


# ---------- generate_costume_prompt ----------

def test_generate_costume_prompt_passes_schema_and_model(monkeypatch):
    captured = _fake_chat_json(monkeypatch)
    result = costume_convert.generate_costume_prompt(
        source={"text": "白色蕾丝连衣裙"},
        display="flat_lay",
        image_data_urls=["data:image/jpeg;base64,AA"],
        model="google/gemini-2.5-flash",
        config={"model": "x"},
    )
    assert result["prompt"] == _FLAT_PROMPT
    assert result["display"] == "flat_lay"
    assert result["image_used"] is True and result["image_count"] == 1
    assert captured["kw"]["model"] == "google/gemini-2.5-flash"
    assert captured["kw"]["schema"] is costume_convert._SCHEMA
    assert captured["kw"]["config"] == {"model": "x"}
    content = captured["messages"][0]["content"]
    assert len(content) == 2 and content[1]["type"] == "image_url"
    assert "白色蕾丝连衣裙" in content[0]["text"]
    assert "制图提示词" in costume_convert.format_notes(result)


# ---------- CLI ----------

def test_cli_convert_prints_prompt_only(_convert_env, monkeypatch):
    img = _make_image(_convert_env)
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    result = runner.invoke(
        cli.app,
        ["costume", "convert", "-", "--display", "flat_lay", "--image", str(img)],
        input="wearing a white lace dress\n",
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == _FLAT_PROMPT
    assert "已生成服装平铺制图提示词" in _stderr(result)
    assert "wearing a white lace dress" in calls[0]["messages"][0]["content"][0]["text"]


def test_cli_convert_card_json_and_json_output(_convert_env, monkeypatch):
    img = _make_image(_convert_env)
    _fake_chat_json(monkeypatch, result={"prompt": _GHOST_PROMPT})
    card = _convert_env / "card.json"
    card.write_text(json.dumps(_CARD, ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(
        cli.app,
        ["costume", "convert", str(card), "--display", "ghost", "--image", str(img), "--json"],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["prompt"] == _GHOST_PROMPT
    assert data["display"] == "ghost" and data["image_used"] is True and data["warnings"] == []


def test_cli_convert_out_writes_file(_convert_env, monkeypatch, tmp_path):
    img = _make_image(_convert_env)
    _fake_chat_json(monkeypatch)
    out = tmp_path / "ref.txt"
    result = runner.invoke(
        cli.app,
        ["costume", "convert", "-", "--display", "flat_lay", "--image", str(img), "--out", str(out)],
        input="白色蕾丝连衣裙\n",
    )
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").strip() == _FLAT_PROMPT
    assert "已写入" in _stderr(result)


def test_cli_convert_errors(_convert_env, monkeypatch):
    img = _make_image(_convert_env)
    result = runner.invoke(cli.app, ["costume", "convert", "-", "--image", str(img)], input="x\n")
    assert result.exit_code == 1 and "--display 必填" in _stderr(result)
    result = runner.invoke(
        cli.app, ["costume", "convert", "-", "--display", "flat", "--image", str(img)], input="x\n"
    )
    assert result.exit_code == 1 and "--display 必填" in _stderr(result)
    result = runner.invoke(cli.app, ["costume", "convert", "-", "--display", "ghost"], input="x\n")
    assert result.exit_code == 1 and "--image" in _stderr(result)
    result = runner.invoke(
        cli.app,
        ["costume", "convert", "-", "--display", "ghost", "--image", str(_convert_env / "missing.jpg")],
        input="x\n",
    )
    assert result.exit_code == 1 and "原图不存在" in _stderr(result)
    result = runner.invoke(
        cli.app,
        ["costume", "convert", str(_convert_env / "missing.txt"), "--display", "ghost", "--image", str(img)],
    )
    assert result.exit_code == 1 and "来源文件不存在" in _stderr(result)
    result = runner.invoke(cli.app, ["costume", "convert", "-", "--display", "ghost", "--image", str(img)], input="  \n")
    assert result.exit_code == 1 and "输入为空" in _stderr(result)


def test_cli_convert_llm_error_hints_vision_model(_convert_env, monkeypatch):
    img = _make_image(_convert_env)

    def fake(messages, **kw):
        raise llm.LLMError("vision not supported")

    monkeypatch.setattr(llm, "chat_json", fake)
    result = runner.invoke(
        cli.app, ["costume", "convert", "-", "--display", "ghost", "--image", str(img)], input="白裙\n"
    )
    assert result.exit_code == 1
    assert "视觉模型" in _stderr(result)
