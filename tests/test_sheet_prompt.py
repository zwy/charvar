"""subject sheet（角色设定图提示词）：parse_source / brief / validate_result / CLI 约定（不发真网）。"""
from __future__ import annotations

import json

import pytest
from PIL import Image
from typer.testing import CliRunner

from charvar import cli, llm, sheet_prompt
from charvar.models import SubjectProfile

runner = CliRunner()

_GOOD_PROMPT = (
    "一位 25 岁东亚女性，黑色长直发，精致五官，自然妆容，身穿米白色针织开衫与同色系缎面短裙，"
    "搭配肤色丝袜与黑色高跟鞋。横版角色设定图，画面共 4 个角色描绘："
    "左侧 1 个放大的正面半身像，头与身体正面朝向镜头、平视、双眼直视镜头、表情自然放松，"
    "从头顶展示至腰部、下装与腿不入画；右侧为正面、90 度侧面、完整背面 3 个等大的全身视图"
    "横向并排，双臂自然垂下，从头顶到鞋底完整入镜。"
    "统一自然站姿，纯白无缝背景，均匀柔和平光，画面中不出现文字、水印或其他人物。"
)

_CARD = {
    "title": "咖啡店白裙",
    "tags": ["白裙", "咖啡店"],
    "kind": "image",
    "raw_prompt": "1girl, white dress, holding a phone, cozy cafe, soft window light",
    "keypoints_prompt": "主题：咖啡店人像\n主体：年轻女性，黑色长直发\n服装：白色连衣裙\n动作：手持手机\n场景：咖啡店\n光影：窗边柔光",
}


def _result(**overrides):
    data = {
        "prompt": _GOOD_PROMPT,
        "filled": [{"part": "下装", "detail": "白色缎面短裙", "basis": "延续白裙配色"}],
        "removed": [{"item": "手机", "reason": "手持道具不属于角色设定"}],
        "assumptions": ["裙长为膝上短裙（提案）"],
    }
    data.update(overrides)
    return data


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
        return result if result is not None else _result()

    monkeypatch.setattr(llm, "chat_json", fake)
    return captured


@pytest.fixture()
def _sheet_env(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHARVAR_PRESETS_DIR", str(tmp_path / "presets"))
    return tmp_path


# ---------- parse_source ----------

def test_parse_source_card_json():
    source = sheet_prompt.parse_source(json.dumps(_CARD, ensure_ascii=False))
    assert source["keypoints_prompt"].startswith("主题：")
    assert source["raw_prompt"].startswith("1girl")
    assert source["title"] == "咖啡店白裙"


def test_parse_source_plain_text():
    source = sheet_prompt.parse_source("主体：一位女性\n服装：白裙")
    assert source == {"text": "主体：一位女性\n服装：白裙"}
    # 非卡片的 JSON 也按纯文本处理
    assert sheet_prompt.parse_source('{"foo": 1}') == {"text": '{"foo": 1}'}


def test_parse_source_rejects_empty():
    with pytest.raises(ValueError, match="输入为空"):
        sheet_prompt.parse_source("   ")


# ---------- brief / messages ----------

def test_brief_contains_layout_and_editing_rules():
    messages = sheet_prompt.build_messages({"text": "一位美女，拿着手机"})
    assert len(messages) == 1 and messages[0]["role"] == "user"
    content = messages[0]["content"]
    assert content[0]["type"] == "text"
    text = content[0]["text"]
    for phrase in ("半身像", "正面", "侧面", "背面", "四个视图", "手持物", "补全", "手机"):
        assert phrase in text
    # 四视图版式文案逐字来自 VIEW_LAYOUTS
    assert sheet_prompt.VIEW_LAYOUTS[4] in text


def test_brief_card_carries_both_prompts():
    source = sheet_prompt.parse_source(json.dumps(_CARD, ensure_ascii=False))
    text = sheet_prompt.build_messages(source)[0]["content"][0]["text"]
    assert "keypoints_prompt" in text and "白裙" in text
    assert "raw_prompt" in text and "holding a phone" in text
    assert "咖啡店白裙" in text


def test_brief_language_rules():
    zh = sheet_prompt.build_messages({"text": "x"}, lang="zh")[0]["content"][0]["text"]
    en = sheet_prompt.build_messages({"text": "x"}, lang="en")[0]["content"][0]["text"]
    any_ = sheet_prompt.build_messages({"text": "x"}, lang="any")[0]["content"][0]["text"]
    assert "成稿用中文" in zh
    assert "成稿用英文" in en
    assert "跟随原提示词" in any_


def test_brief_clothing_and_quality_rules():
    text = sheet_prompt.build_messages({"text": "x"})[0]["content"][0]["text"]
    for phrase in (
        "墨镜", "头盔", "一律保留",
        "正常、完整、穿好", "滑落", "衣服抱在手里", "撩起掀起",
        "滤镜", "CCD", "低画质", "不混搭、不漂移",
        "泳装", "内衣", "赤足", "barefoot", "木屐",
        "用户补充要求（若给了）> 角色档案 > 原图 > 原提示词",
        "450–900", "300–550",
        "用户补充要求",
    ):
        assert phrase in text, phrase
    # 没给要求时不出现【用户补充要求】块
    assert "【用户补充要求】" not in text
    with_req = sheet_prompt.build_messages({"text": "x"}, requirement="加一顶草帽，不穿鞋")[
        0
    ]["content"][0]["text"]
    assert "【用户补充要求】" in with_req and "加一顶草帽，不穿鞋" in with_req
    assert "最高优先级" in with_req


def test_brief_requirement_truncated():
    long_req = "要求" * (sheet_prompt.MAX_REQUIREMENT_CHARS)
    text = sheet_prompt.build_messages({"text": "x"}, requirement=long_req)[0]["content"][0]["text"]
    assert "已截断" in text


def test_brief_profile_block():
    profile = SubjectProfile(
        id="cafe_girl", name="咖啡女孩",
        identity_lock=["黑色长直发"], outfit_lock=["白色连衣裙"],
    )
    text = sheet_prompt.build_messages({"text": "x"}, profile=profile)[0]["content"][0]["text"]
    assert "【角色档案】" in text
    assert "黑色长直发" in text
    assert "权威" in text


def test_messages_append_images_as_data_urls():
    messages = sheet_prompt.build_messages(
        {"text": "x"}, image_data_urls=["data:image/jpeg;base64,AAAA"]
    )
    content = messages[0]["content"]
    assert len(content) == 2
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == "data:image/jpeg;base64,AAAA"
    assert "【原图】" in content[0]["text"]


def test_messages_reject_unsupported_views_and_too_many_images():
    with pytest.raises(ValueError, match="暂不支持"):
        sheet_prompt.build_messages({"text": "x"}, views=3)
    with pytest.raises(ValueError, match="最多"):
        sheet_prompt.build_messages(
            {"text": "x"}, image_data_urls=["data:image/jpeg;base64,AA"] * (sheet_prompt.MAX_IMAGES + 1)
        )
    with pytest.raises(ValueError, match="未知语言"):
        sheet_prompt.build_messages({"text": "x"}, lang="jp")


def test_build_messages_requires_source():
    with pytest.raises(ValueError, match="没有可用的来源"):
        sheet_prompt.build_messages({})


# ---------- 图片预处理（垫图） ----------

def test_image_data_url_returns_jpeg_data_url(tmp_path):
    src = tmp_path / "orig.png"
    Image.new("RGBA", (64, 80), (255, 0, 0, 128)).save(src)
    url = sheet_prompt.image_data_url(src)
    assert url.startswith("data:image/jpeg;base64,")
    assert len(url) > 100


def test_image_data_url_uses_llm_vision_spec(tmp_path):
    """垫图压缩规格：长边 ≤ 1024 / JPEG q85（不是出图参考图的 1536/q88）。"""
    import base64
    import io as _io
    from PIL import Image as _Image

    src = tmp_path / "big.png"
    _Image.new("RGB", (1600, 2400), (120, 80, 60)).save(src)
    url = sheet_prompt.image_data_url(src)
    raw = base64.b64decode(url.split(",", 1)[1])
    with _Image.open(_io.BytesIO(raw)) as image:
        assert image.format == "JPEG"
        assert max(image.size) == sheet_prompt.LLM_IMAGE_MAX_SIDE == 1024


# ---------- validate_result / clean_prompt ----------

def test_validate_result_normalizes_and_keeps_notes():
    data = sheet_prompt.validate_result(
        _result(
            filled=[{"part": "下装", "detail": "白裙"}, "裸字符串条目"],
            removed=[{"item": "手机", "reason": "道具"}],
            assumptions=["提案一", "  ", 3],
        )
    )
    assert data["prompt"] == _GOOD_PROMPT
    assert data["filled"][0] == {"part": "下装", "detail": "白裙", "basis": ""}
    assert data["filled"][1] == {"part": "", "detail": "裸字符串条目", "basis": ""}
    assert data["assumptions"] == ["提案一", "3"]
    assert any("basis" in w for w in data["warnings"])
    assert data["requirement"] == ""


def test_validate_result_requirement_warnings_and_echo():
    # 给了用户补充要求但三类回报全空 → 软告警；要求回显在结果里
    data = sheet_prompt.validate_result(
        _result(filled=[], removed=[], assumptions=[]), requirement="加一顶草帽"
    )
    assert data["requirement"] == "加一顶草帽"
    assert any("用户补充要求" in w for w in data["warnings"])
    # 有回报就不告警
    clean = sheet_prompt.validate_result(_result(), requirement="加一顶草帽")
    assert clean["requirement"] == "加一顶草帽"
    assert not any("用户补充要求" in w for w in clean["warnings"])


def test_clean_prompt_strips_fences_and_negative_section():
    raw = "```text\n提示词：" + _GOOD_PROMPT + "\nNegative Prompt: ugly, lowres\n```"
    cleaned, notes = sheet_prompt.clean_prompt(raw)
    assert cleaned == _GOOD_PROMPT
    assert any("Negative Prompt" in n for n in notes)


def test_validate_result_rejects_bad_prompts():
    with pytest.raises(ValueError, match="为空"):
        sheet_prompt.validate_result(_result(prompt="   "))
    with pytest.raises(ValueError, match="过短"):
        sheet_prompt.validate_result(_result(prompt="太短了"))
    with pytest.raises(ValueError, match="过长"):
        sheet_prompt.validate_result(_result(prompt="长" * (sheet_prompt.MAX_PROMPT_CHARS + 1)))
    with pytest.raises(ValueError, match="参考图"):
        sheet_prompt.validate_result(_result(prompt=_GOOD_PROMPT + " 以 <image1> 参考图为准"))
    with pytest.raises(ValueError, match="参考图"):
        sheet_prompt.validate_result(_result(prompt=_GOOD_PROMPT + " 参考图保持人物一致"))


def test_quality_warnings_report_missing_layout_keywords():
    prompt = "一位女性的单人全身正面站立写真，" + "细节丰富，" * 12
    warnings = sheet_prompt.quality_warnings(prompt)
    assert any("半身像" in w for w in warnings)
    assert any("侧面" in w or "背面" in w for w in warnings)
    # 英文版式关键词同样识别
    en_prompt = (
        "A 25-year-old woman, character reference sheet, bust portrait on the left, "
        "front view, side view and back view full-body figures side by side on the right, white background."
    )
    assert sheet_prompt.quality_warnings(en_prompt) == []


def test_quality_warnings_bust_must_be_front_facing():
    # 半身像没写正面 → 告警
    no_front = _GOOD_PROMPT.replace(
        "放大的正面半身像，头与身体正面朝向镜头、平视、双眼直视镜头、表情自然放松", "放大的半身像"
    )
    assert any("正面朝向镜头" in w for w in sheet_prompt.quality_warnings(no_front))
    # 写「四视图 / 四个视图」措辞 → 告警（容易被画成四个全身像）
    warns4 = sheet_prompt.quality_warnings(_GOOD_PROMPT + " 四视图角色设定。")
    assert any("四视图" in w for w in warns4)


def test_layout_requires_front_bust_and_natural_expression():
    layout = sheet_prompt.VIEW_LAYOUTS[4]
    for phrase in ("正面半身像", "双眼直视镜头", "表情自然放松", "头端正不偏转", "头与身体都正对镜头",
                   "正面证件照式角度", "共 4 个角色描绘", "只画 1 个", "正面全身像", "下装（裙/裤）与腿完全不在画面内"):
        assert phrase in layout
    text = sheet_prompt.build_messages({"text": "x"})[0]["content"][0]["text"]
    for phrase in ("第一句先交代", "四视图", "双眼直视镜头", "表情自然放松", "正面全身像与左侧半身像是两个独立描绘"):
        assert phrase in text


def test_quality_warnings_filter_terms():
    warns = sheet_prompt.quality_warnings(_GOOD_PROMPT + " CCD 滤镜，低画质，颗粒感")
    assert any("滤镜" in w and "CCD" in w and "低画质" in w for w in warns)
    # 画风类别词不算滤镜词
    ok = sheet_prompt.quality_warnings(_GOOD_PROMPT + " 真人摄影风格，胶片摄影质感")
    assert not any("画质词" in w for w in ok)


def test_quality_warnings_length_threshold_relaxed():
    filler = "服装细节写清，" * 260  # ~1800 字 → 总长 ~2000+，旧阈值 2400 之内也仍不告警；这里验证新阈值 3200
    mid = _GOOD_PROMPT + filler
    assert len(mid) < sheet_prompt.WARN_PROMPT_CHARS
    assert not any("偏长" in w for w in sheet_prompt.quality_warnings(mid))
    long = mid + "细节丰富，" * 400
    assert len(long) > sheet_prompt.WARN_PROMPT_CHARS
    assert any("偏长" in w for w in sheet_prompt.quality_warnings(long))


def test_quality_warnings_language_mismatch():
    en_prompt = _GOOD_PROMPT.replace("半身像", "bust").replace("正面", "front")
    assert sheet_prompt.quality_warnings(en_prompt, lang="en")
    # --lang en 但成稿含中文
    assert any("中文" in w for w in sheet_prompt.quality_warnings(_GOOD_PROMPT, lang="en"))
    # --lang zh 但成稿无中文
    assert any("没有中文" in w for w in sheet_prompt.quality_warnings("pure english prompt text", lang="zh"))


# ---------- generate_sheet_prompt ----------

def test_generate_sheet_prompt_passes_schema_and_model(monkeypatch):
    captured = _fake_chat_json(monkeypatch)
    result = sheet_prompt.generate_sheet_prompt(
        source={"text": "一位美女"}, views=4, lang="zh", model="google/gemini-2.5-flash", config={"model": "x"}
    )
    assert result["prompt"] == _GOOD_PROMPT
    assert result["views"] == 4 and result["language"] == "zh" and result["image_used"] is False
    assert captured["kw"]["model"] == "google/gemini-2.5-flash"
    assert captured["kw"]["schema"] is sheet_prompt._SCHEMA
    assert captured["kw"]["config"] == {"model": "x"}


def test_generate_sheet_prompt_marks_image_used_and_reports():
    captured_holder = {}
    monkeypatch = pytest.MonkeyPatch()
    try:
        def fake(messages, **kw):
            captured_holder["messages"] = messages
            return _result()
        monkeypatch.setattr(llm, "chat_json", fake)
        result = sheet_prompt.generate_sheet_prompt(
            source={"text": "美女拿手机"}, image_data_urls=["data:image/jpeg;base64,AA"]
        )
        assert result["image_used"] is True
        assert len(captured_holder["messages"][0]["content"]) == 2
        notes = sheet_prompt.format_notes(result)
        assert "已垫原图" in notes and "补全：" in notes and "去掉：" in notes and "待确认：" in notes
    finally:
        monkeypatch.undo()


# ---------- CLI ----------

_GOOD_PROMPT_6 = (
    "一位 25 岁东亚女性，黑色长直发，精致五官，自然妆容，身穿米白色针织开衫与同色系缎面短裙，"
    "搭配肤色丝袜与黑色高跟鞋。横版角色设定图（宽高比约 4:3），按 2 行 × 3 列排成 6 格，"
    "两行三列共 6 个角色描绘：上排 3 个全身像依次为正面、侧面、背面，从头顶到鞋底完整入镜；"
    "下排 3 个半身像依次为正面半身像（头与身体正面朝向镜头、平视、双眼直视镜头、表情自然放松，"
    "从头顶画到腰部，下装与腿不入画）、侧面半身像、背面半身像。"
    "6 个描绘同一身份、同一服装，统一纯白无缝背景、均匀柔和平光，双臂自然垂下，"
    "画面中不出现文字、水印或其他人物。"
)


def test_views_supported_are_four_and_six():
    assert sheet_prompt.VIEWS_SUPPORTED == (4, 6)
    assert set(sheet_prompt.VIEW_LAYOUTS) == {4, 6}
    assert set(sheet_prompt.VIEW_META) == {4, 6}


def test_six_view_layout_and_brief():
    layout = sheet_prompt.VIEW_LAYOUTS[6]
    for phrase in ("2 行 × 3 列", "6 格", "上排 3 格为全身像", "下排 3 格为半身像",
                   "正面半身像", "双眼直视镜头", "表情自然放松", "4:3", "纯白或浅灰无缝背景",
                   "6 个描绘"):
        assert phrase in layout
    text = sheet_prompt.build_messages({"text": "x"}, views=6)[0]["content"][0]["text"]
    for phrase in ("两行三列", "6 个角色描绘", "下排正面半身像", "不要写「六视图」", "4:3"):
        assert phrase in text
    assert "画面共 4 个角色描绘" not in text
    # 默认仍是四视图
    default_text = sheet_prompt.build_messages({"text": "x"})[0]["content"][0]["text"]
    assert "画面共 4 个角色描绘" in default_text and "两行三列" not in default_text


def test_validate_result_six_views_warnings():
    data = sheet_prompt.validate_result(
        {"prompt": _GOOD_PROMPT_6, "filled": [], "removed": [], "assumptions": []}, views=6
    )
    assert data["warnings"] == []
    # 写「六视图」措辞 → 告警
    warn6 = sheet_prompt.quality_warnings(_GOOD_PROMPT_6 + " 六视图设定。", views=6)
    assert any("六视图" in w for w in warn6)
    # 缺网格/数量描述 → 告警
    no_grid = sheet_prompt.quality_warnings(
        "一位女性，正面半身像，正面、侧面、背面全身，" + "细节丰富，" * 12, views=6
    )
    assert any("两行三列" in w for w in no_grid)


def test_cli_views_six(_sheet_env, monkeypatch, tmp_path):
    captured = _fake_chat_json(monkeypatch, result={
        "prompt": _GOOD_PROMPT_6,
        "filled": [{"part": "鞋袜", "detail": "白鞋", "basis": "协调"}],
        "removed": [{"item": "手机", "reason": "道具"}],
        "assumptions": [],
    })
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--views", "6", "--json"], input="一位美女\n")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["views"] == 6 and data["prompt"] == _GOOD_PROMPT_6 and data["warnings"] == []
    assert "两行三列" in captured["messages"][0]["content"][0]["text"]


def test_cli_stdin_prints_prompt_only(_sheet_env, monkeypatch):
    _fake_chat_json(monkeypatch)
    result = runner.invoke(cli.app, ["subject", "sheet", "-"], input="一位美女，拿着手机\n")
    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == _GOOD_PROMPT
    err = _stderr(result)
    assert "已生成 4 视图设定图提示词" in err
    assert "补全：" in err and "去掉：" in err and "待确认：" in err


def test_cli_card_json_file_and_json_output(_sheet_env, monkeypatch, tmp_path):
    captured = _fake_chat_json(monkeypatch)
    card_path = tmp_path / "card.json"
    card_path.write_text(json.dumps(_CARD, ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(cli.app, ["subject", "sheet", str(card_path), "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["prompt"] == _GOOD_PROMPT
    assert data["filled"][0]["part"] == "下装"
    assert data["removed"][0]["item"] == "手机"
    assert data["assumptions"] == ["裙长为膝上短裙（提案）"]
    assert data["views"] == 4 and data["image_used"] is False
    text = captured["messages"][0]["content"][0]["text"]
    assert "holding a phone" in text and "咖啡店" in text


def test_cli_image_option_sends_data_url(_sheet_env, monkeypatch, tmp_path):
    captured = _fake_chat_json(monkeypatch)
    img = tmp_path / "orig.png"
    Image.new("RGB", (32, 48), (200, 100, 50)).save(img)
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--image", str(img), "--json"], input="一位美女\n")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["image_used"] is True
    content = captured["messages"][0]["content"]
    assert len(content) == 2 and content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "【原图】" in content[0]["text"]


def test_cli_out_writes_file(_sheet_env, monkeypatch, tmp_path):
    _fake_chat_json(monkeypatch)
    out = tmp_path / "sheet.txt"
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--out", str(out)], input="一位美女\n")
    assert result.exit_code == 0, result.output
    assert out.read_text(encoding="utf-8").strip() == _GOOD_PROMPT
    assert "已写入" in _stderr(result)


def test_cli_requirement_option(_sheet_env, monkeypatch):
    captured = _fake_chat_json(monkeypatch)
    result = runner.invoke(
        cli.app,
        [
            "subject", "sheet", "-", "--json",
            "--requirement", "加一顶草帽",
            "--requirement", "不穿鞋",
        ],
        input="一位美女\n",
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["requirement"] == "加一顶草帽\n不穿鞋"
    text = captured["messages"][0]["content"][0]["text"]
    assert "【用户补充要求】" in text and "加一顶草帽" in text and "不穿鞋" in text
    # 非 JSON 模式下 stderr 也回显用户要求
    _fake_chat_json(monkeypatch)
    result = runner.invoke(
        cli.app, ["subject", "sheet", "-", "--requirement", "摘掉墨镜"], input="一位美女\n"
    )
    assert result.exit_code == 0, result.output
    assert "用户要求：摘掉墨镜" in _stderr(result)


def test_cli_subject_profile_constraint(_sheet_env, monkeypatch, tmp_path):
    captured = _fake_chat_json(monkeypatch)
    yml = tmp_path / "cafe_girl.yaml"
    yml.write_text(
        "id: cafe_girl\nname: 咖啡女孩\nidentity_lock:\n  - 黑色长直发\noutfit_lock:\n  - 白色连衣裙\n",
        encoding="utf-8",
    )
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--subject", str(yml), "--json"], input="一位美女\n")
    assert result.exit_code == 0, result.output
    text = captured["messages"][0]["content"][0]["text"]
    assert "【角色档案】" in text and "黑色长直发" in text


def test_cli_rejects_bad_options(_sheet_env, monkeypatch):
    _fake_chat_json(monkeypatch)
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--views", "3"], input="美女\n")
    assert result.exit_code == 1 and "暂不支持" in _stderr(result)
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--lang", "jp"], input="美女\n")
    assert result.exit_code == 1 and "只支持" in _stderr(result)
    result = runner.invoke(cli.app, ["subject", "sheet", "-"], input="   \n")
    assert result.exit_code == 1 and "输入为空" in _stderr(result)
    result = runner.invoke(cli.app, ["subject", "sheet", "/nonexistent/file.txt"])
    assert result.exit_code == 1 and "来源文件不存在" in _stderr(result)
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--image", "/nonexistent/x.png"], input="美女\n")
    assert result.exit_code == 1 and "原图不存在" in _stderr(result)


def test_cli_llm_error_hints_vision_model(_sheet_env, monkeypatch, tmp_path):
    def fake(messages, **kw):
        raise llm.LLMError("vision not supported")

    monkeypatch.setattr(llm, "chat_json", fake)
    img = tmp_path / "orig.png"
    Image.new("RGB", (16, 16), (0, 0, 0)).save(img)
    result = runner.invoke(cli.app, ["subject", "sheet", "-", "--image", str(img)], input="美女\n")
    assert result.exit_code == 1
    assert "视觉模型" in _stderr(result)


def test_cli_invalid_llm_output_dies(_sheet_env, monkeypatch):
    _fake_chat_json(monkeypatch, result=_result(prompt="太短"))
    result = runner.invoke(cli.app, ["subject", "sheet", "-"], input="美女\n")
    assert result.exit_code == 1 and "生成结果不合格" in _stderr(result)
