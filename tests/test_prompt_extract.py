"""extract（提示词提取卡片）：validate_card 清洗 + CLI 输入输出约定（CuiRunner，不发真网）。"""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from charvar import cli, llm, prompt_extract

runner = CliRunner()


def _stderr(result) -> str:
    try:
        return result.stderr
    except ValueError:
        return result.output


def _result():
    return {
        "title": "蕾丝·树影",
        "tags": ["蕾丝", "上衣", "树影", "蕾丝"],
        "kind": "image",
        "raw_prompt": "masterpiece, 1girl, lace top, tree shade",
        "keypoints_prompt": "主题：树影下的人像\n主体：一位女性\n质感：柔和",
    }


def test_validate_card_normalizes_fields():
    data = prompt_extract.validate_card(_result())
    assert data["title"] == "蕾丝·树影"
    # 去 #、去重、保序
    assert data["tags"] == ["蕾丝", "上衣", "树影"]
    assert data["kind"] == "image"
    assert data["raw_prompt"].startswith("masterpiece")
    # keypoints 空行行剔除、原文内部换行保留
    assert data["keypoints_prompt"].count("\n") == 2


def test_validate_card_title_truncated_and_unwrapped():
    card = _result()
    card["title"] = "”很长的中文标题超过二十个字符上限会被直接截断保前缀“"
    data = prompt_extract.validate_card(card)
    assert data["title"].startswith("很长的中文标题") and len(data["title"]) == prompt_extract._TITLE_MAX


def test_validate_card_unknown_kind_coerced_to_other():
    card = _result()
    card["kind"] = "song"
    assert prompt_extract.validate_card(card)["kind"] == "other"
    card["kind"] = "VIDEO"
    assert prompt_extract.validate_card(card)["kind"] == "video"


def test_validate_card_tags_capped():
    card = _result()
    card["tags"] = [f"标签{i:02d}" for i in range(15)]
    data = prompt_extract.validate_card(card)
    assert len(data["tags"]) == prompt_extract._TAGS_MAX


def test_validate_card_rejects_empty_prompt_and_keypoints():
    card = _result()
    card["raw_prompt"] = "  "
    with pytest.raises(ValueError, match="raw_prompt"):
        prompt_extract.validate_card(card)
    card["raw_prompt"] = "x"
    card["keypoints_prompt"] = ""
    with pytest.raises(ValueError, match="keypoints_prompt"):
        prompt_extract.validate_card(card)
    with pytest.raises(ValueError, match="标题"):
        prompt_extract.validate_card({"tags": [], "raw_prompt": "x", "keypoints_prompt": "y"})


def test_brief_carries_original_and_label_vocabulary():
    brief = prompt_extract._brief("示例原文")
    assert "示例原文" in brief
    for label in prompt_extract._KEYPOINT_IMAGE_LABELS:
        assert label in brief
    assert "镜头" not in prompt_extract._KEYPOINT_IMAGE_LABELS
    assert "镜头" in prompt_extract._KEYPOINT_VIDEO_LABELS
    # 模型名入 tags 的规则要写进 brief（保留原文写法、不受中文标签限制、别臆测）
    for phrase in ("生成模型", "常见写法", "臆测"):
        assert phrase in brief
    for model in ("ChatGPT", "Grok", "Muse", "即梦"):
        assert model in brief


def _fake_chat_json(monkeypatch, card=None, store=None):
    def fake(messages, **kw):
        if store is not None:
            store.append(messages)
        return card if card is not None else _result()

    monkeypatch.setattr(llm, "chat_json", fake)


def test_signature_modes_inject_rule():
    # replace/remove 进 brief，keep 不提及签名名；非法模式报错
    assert "JingWei_AI" not in prompt_extract._brief("示例原文", "keep")
    replace = prompt_extract._brief("示例原文", "replace")
    assert "JingWei_AI" in replace and "唯一允许偏差" in replace
    remove = prompt_extract._brief("示例原文", "remove")
    assert "不要出现任何文字、水印或标志" in remove and "JingWei_AI" not in remove
    with pytest.raises(ValueError, match="签名模式"):
        prompt_extract.extract_card(text="x", signature="sign")


def test_cli_signature_passthrough(_extract_env, monkeypatch):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    result = runner.invoke(cli.app, ["extract", "-", "--signature", "replace"], input="落款「DDCherry」\nprompt text\n")
    assert result.exit_code == 0, result.output
    assert "JingWei_AI" in calls[0][0]["content"]
    # 缺省 = remove：brief 里带删签名规则
    calls.clear()
    result = runner.invoke(cli.app, ["extract", "-"], input="no prompt here\n")
    assert result.exit_code == 0, result.output
    assert "不要出现任何文字、水印或标志" in calls[0][0]["content"]

    result = runner.invoke(cli.app, ["extract", "-", "--signature", "sign"], input="x")
    assert result.exit_code == 1 and "只支持" in _stderr(result)


@pytest.fixture()
def _extract_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHARVAR_PRESETS_DIR", str(tmp_path / "presets"))
    return tmp_path


def test_extract_from_stdin(_extract_env, monkeypatch):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    result = runner.invoke(cli.app, ["extract", "-"], input="#AIart\nmasterpiece, 1girl, lace top\n")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["kind"] == "image" and "raw_prompt" in data
    assert "masterpiece, 1girl" in calls[0][0]["content"]


def test_extract_from_text_file(_extract_env, monkeypatch, tmp_path):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    src = tmp_path / "post.txt"
    src.write_text("树影下的蕾丝写真\n【画像生成プロンプト】\n1girl, lace top, tree shade\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["extract", str(src)])
    assert result.exit_code == 0, result.output
    assert "树影下的蕾丝写真" in calls[0][0]["content"]


def test_extract_empty_input_fails(_extract_env):
    result = runner.invoke(cli.app, ["extract", "-"], input="   \n")
    assert result.exit_code == 1 and "输入文本为空" in _stderr(result)


def test_extract_no_prompt_in_text_fails(_extract_env, monkeypatch):
    card = _result()
    card["raw_prompt"] = ""
    _fake_chat_json(monkeypatch, card=card)
    result = runner.invoke(cli.app, ["extract", "-"], input="纯聊天没有提示词")
    assert result.exit_code == 1, result.output
    assert "raw_prompt" in _stderr(result)


def test_image_brief_rules():
    brief = prompt_extract._image_brief("en")
    for label in prompt_extract._KEYPOINT_IMAGE_LABELS:
        assert label in brief
    for phrase in ("英文", "模型名", "水印", "参考图"):
        assert phrase in brief
    assert "中文自然句" in prompt_extract._image_brief("zh")
    assert "raw_prompt 用英文" not in prompt_extract._image_brief("zh")


def test_image_data_url_converts_to_jpeg(tmp_path):
    from PIL import Image

    src = tmp_path / "transparent.png"
    Image.new("RGBA", (64, 48), (255, 0, 0, 0)).save(src)
    url = prompt_extract.image_data_url(src)
    assert url.startswith("data:image/jpeg;base64,")


def test_image_mode_unknown_lang_rejected():
    with pytest.raises(ValueError, match="语言"):
        prompt_extract.extract_card_from_image(image_data_url="data:image/jpeg;base64,AA", lang="ja")


def test_extract_image_mode(_extract_env, monkeypatch, tmp_path):
    from PIL import Image

    img = tmp_path / "pic.jpg"
    Image.new("RGB", (32, 32), (10, 20, 30)).save(img)
    calls: list = []
    card = _result()
    card["kind"] = "video"
    _fake_chat_json(monkeypatch, card=card, store=calls)
    result = runner.invoke(cli.app, ["extract", "--image", str(img), "--lang", "zh"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    # 图片反推恒为 image，即便 LLM 给了别的 kind
    assert data["kind"] == "image"
    content = calls[0][0]["content"]
    assert isinstance(content, list)
    assert "中文自然句" in content[0]["text"]
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_extract_image_mode_model_passthrough(_extract_env, monkeypatch, tmp_path):
    from PIL import Image

    img = tmp_path / "pic.png"
    Image.new("RGB", (16, 16), (0, 0, 0)).save(img)
    kwargs: list = []

    def fake(messages, **kw):
        kwargs.append(kw)
        return _result()

    monkeypatch.setattr(llm, "chat_json", fake)
    result = runner.invoke(cli.app, ["extract", "--image", str(img), "--model", "vision-x"])
    assert result.exit_code == 0, result.output
    assert kwargs[0]["model"] == "vision-x"
    assert kwargs[0]["schema_name"] == "prompt_card"


def test_extract_image_mode_input_errors(_extract_env, monkeypatch, tmp_path):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    missing = tmp_path / "missing.jpg"
    result = runner.invoke(cli.app, ["extract", "--image", str(missing)])
    assert result.exit_code == 1 and "图片不存在" in _stderr(result)

    img = tmp_path / "pic.jpg"
    from PIL import Image

    Image.new("RGB", (8, 8), (0, 0, 0)).save(img)
    src = tmp_path / "post.txt"
    src.write_text("prompt text", encoding="utf-8")
    result = runner.invoke(cli.app, ["extract", str(src), "--image", str(img)])
    assert result.exit_code == 1 and "二选一" in _stderr(result)

    result = runner.invoke(cli.app, ["extract", "--image", str(img), "--lang", "ja"])
    assert result.exit_code == 1 and "只支持" in _stderr(result)
    assert not calls


def test_extract_image_mode_multi_images(_extract_env, monkeypatch, tmp_path):
    from PIL import Image

    imgs = []
    for i in range(2):
        img = tmp_path / f"pic{i}.jpg"
        Image.new("RGB", (32, 32), (10 + i, 20, 30)).save(img)
        imgs.append(str(img))
    calls: list = []
    _fake_chat_json(monkeypatch, card=_result(), store=calls)
    result = runner.invoke(
        cli.app, ["extract", "--image", imgs[0], "--image", imgs[1], "--lang", "zh"]
    )
    assert result.exit_code == 0, result.output
    content = calls[0][0]["content"]
    assert content[0]["type"] == "text" and "2 张" in content[0]["text"]
    assert "不同角度" in content[0]["text"]
    assert [c["type"] for c in content[1:]] == ["image_url", "image_url"]

    # 超过上限（4 张）报错
    extra = imgs * 3
    args = ["extract"]
    for e in extra[:5]:
        args += ["--image", e]
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 1 and "最多" in _stderr(result)
