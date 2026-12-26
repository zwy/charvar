"""prompt apply-standard（按标准改写提示词）：入参清洗 / validate_result / CLI 约定（不打真网）。"""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from charvar import cli, llm, prompt_standard

runner = CliRunner()

_NEW_PROMPT = (
    "主题：单人写真。\n主体：年轻女性，长直黑发，胸部丰满（L3 大胸·通用写法），臀部曲线自然。\n"
    "服装：白色针织衫。\n场景：室内窗边。\n光影：柔和侧光。\n构图：半身人像。"
)


def _standards():
    return [
        {
            "code": "chest.L3.general", "dimension": "胸部", "level": "L3", "scope": "general",
            "title": "L3 大胸 · 通用写法", "template": "胸部丰满自然，曲线柔和",
            "instruction": "把胸部描述改成 L3 统一写法", "negative": "避免夸张巨乳",
        },
        {
            "code": "hips.L5.general", "dimension": "臀部", "level": "L5", "scope": "general",
            "title": "L5 臀部 · 通用写法", "template": "臀部曲线自然",
            "instruction": "", "negative": "",
        },
    ]


def _payload(**over):
    payload = {"prompt": "主题：单人写真。\n主体：年轻女性，长直黑发。\n服装：白色针织衫。",
               "standards": _standards(), "requirement": "罩杯改成 I", "target_model": "muse"}
    payload.update(over)
    return payload


def _result(**over):
    data = {
        "prompt": _NEW_PROMPT,
        "summary": "胸部改为 L3、补充臀部描述",
        "changes": [
            {"dimension": "臀部", "level": "L5", "action": "补充", "detail": "补进主体段"},
            {"dimension": "胸部", "level": "L3", "action": "替换", "detail": "替换为统一写法"},
        ],
    }
    data.update(over)
    return data


def test_clean_standards_requires_and_dedupes():
    with pytest.raises(ValueError, match="非空数组"):
        prompt_standard._clean_standards([])
    with pytest.raises(ValueError, match="非空数组"):
        prompt_standard._clean_standards(None)
    with pytest.raises(ValueError, match="必须是对象"):
        prompt_standard._clean_standards(["x"])
    with pytest.raises(ValueError, match="缺少 dimension"):
        prompt_standard._clean_standards([{"template": "t"}])
    dup = _standards()
    dup[1]["dimension"] = "胸部"
    with pytest.raises(ValueError, match="同一维度"):
        prompt_standard._clean_standards(dup)
    with pytest.raises(ValueError, match="既没有 template 也没有 instruction"):
        prompt_standard._clean_standards([{"dimension": "肤色", "level": "L1"}])


def test_build_messages_contains_prompt_standards_and_context():
    messages = prompt_standard.build_messages(_payload())
    assert messages[0]["role"] == "system"
    user = messages[1]["content"]
    for needle in ("年轻女性", "胸部", "L3", "胸部丰满自然", "臀部", "罩杯改成 I", "muse", "chest.L3.general"):
        assert needle in user
    assert "改写后的提示词全文" in messages[0]["content"]


def test_validate_result_cleans_and_passes_through():
    payload = _payload()
    clean = prompt_standard.validate_result(_result(), payload)
    assert clean["prompt"] == _NEW_PROMPT
    assert clean["summary"] == "胸部改为 L3、补充臀部描述"
    assert [c["dimension"] for c in clean["changes"]] == ["胸部", "臀部"]
    # 代码围栏 / 前缀 / 外层引号都剥掉
    wrapped = _result(prompt="```text\n提示词：“" + _NEW_PROMPT + "”\n```")
    assert prompt_standard.validate_result(wrapped, payload)["prompt"] == _NEW_PROMPT


def test_validate_result_length_and_empty():
    payload = _payload()
    with pytest.raises(ValueError, match="未返回"):
        prompt_standard.validate_result(_result(prompt="  "), payload)
    with pytest.raises(ValueError, match="过短"):
        prompt_standard.validate_result(_result(prompt="太短"), payload)
    with pytest.raises(ValueError, match="过长"):
        prompt_standard.validate_result(
            _result(prompt="长" * (prompt_standard.MAX_OUT_CHARS + 1)), payload)
    with pytest.raises(ValueError, match="不是 JSON 对象"):
        prompt_standard.validate_result("text", payload)


def test_validate_result_aligns_changes_to_standards():
    payload = _payload()
    data = _result(changes=[
        {"dimension": "臀部", "level": "", "action": "", "detail": "d"},
        {"dimension": "胸部", "action": "替换", "detail": "替换"},
        {"dimension": "胸部", "level": "L9", "action": "替换", "detail": "重复条目应丢弃"},
        {"dimension": "无关维度", "level": "L1", "action": "替换", "detail": "应丢弃"},
        {"dimension": "", "action": "替换"},
        "garbage",
    ])
    changes = prompt_standard.validate_result(data, payload)["changes"]
    # 固定按标准顺序、每条标准一条；未知维度丢弃、重复取先到、缺 level/action 回落默认
    assert [c["dimension"] for c in changes] == ["胸部", "臀部"]
    assert changes[0] == {"dimension": "胸部", "level": "L3", "action": "替换", "detail": "替换"}
    assert changes[1] == {"dimension": "臀部", "level": "L5", "action": "改写", "detail": "d"}
    # 缺 change 记录 → 按标准补齐
    changes = prompt_standard.validate_result(_result(changes="bad"), payload)["changes"]
    assert changes == [
        {"dimension": "胸部", "level": "L3", "action": "改写", "detail": ""},
        {"dimension": "臀部", "level": "L5", "action": "改写", "detail": ""},
    ]


def test_validate_result_default_summary():
    payload = _payload()
    clean = prompt_standard.validate_result(_result(summary=""), payload)
    assert clean["summary"] == "胸部→L3；臀部→L5"


def test_apply_standard_requests_schema(monkeypatch):
    calls: list = []

    def fake(messages, **kw):
        calls.append((messages, kw))
        return _result()

    monkeypatch.setattr(llm, "chat_json", fake)
    result = prompt_standard.apply_standard(_payload(), model="m1")
    assert result["prompt"] == _NEW_PROMPT
    assert calls[0][1]["schema_name"] == "prompt_apply_standard"
    assert calls[0][1]["model"] == "m1"
    assert calls[0][1]["schema"] is prompt_standard._SCHEMA
    # 入参校验在调 LLM 之前拦
    with pytest.raises(ValueError, match="缺少原提示词"):
        prompt_standard.apply_standard({"prompt": " "})
    with pytest.raises(ValueError, match="过长"):
        prompt_standard.apply_standard(_payload(prompt="长" * (prompt_standard.MAX_IN_CHARS + 1)))
    with pytest.raises(ValueError, match="非空数组"):
        prompt_standard.apply_standard(_payload(standards=[]))


@pytest.fixture()
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHARVAR_PRESETS_DIR", str(tmp_path / "presets"))
    return tmp_path


def _fake_chat_json(monkeypatch, data=None, store=None):
    def fake(messages, **kw):
        if store is not None:
            store.append((messages, kw))
        return data if data is not None else _result()

    monkeypatch.setattr(llm, "chat_json", fake)


def test_cli_from_stdin(_env, monkeypatch):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    result = runner.invoke(cli.app, ["prompt", "apply-standard"],
                           input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 0, result.output
    out = json.loads(result.stdout)
    assert out["prompt"] == _NEW_PROMPT
    assert [c["dimension"] for c in out["changes"]] == ["胸部", "臀部"]
    assert calls[0][1]["schema_name"] == "prompt_apply_standard"


def test_cli_from_file_with_model(_env, monkeypatch, tmp_path):
    calls: list = []
    _fake_chat_json(monkeypatch, store=calls)
    src = tmp_path / "payload.json"
    src.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(cli.app, ["prompt", "apply-standard", str(src), "--model", "m2"])
    assert result.exit_code == 0, result.output
    assert calls[0][1]["model"] == "m2"


def test_cli_bad_input_fails(_env, monkeypatch):
    _fake_chat_json(monkeypatch)
    assert runner.invoke(cli.app, ["prompt", "apply-standard"], input="   ").exit_code == 1
    assert runner.invoke(cli.app, ["prompt", "apply-standard"], input="not json").exit_code == 1
    assert runner.invoke(cli.app, ["prompt", "apply-standard"], input='["a"]').exit_code == 1
    assert runner.invoke(cli.app, ["prompt", "apply-standard"], input='{"standards": []}').exit_code == 1


def test_cli_llm_error_and_invalid_output(_env, monkeypatch):
    def boom(messages, **kw):
        raise llm.LLMError("rate limited")

    monkeypatch.setattr(llm, "chat_json", boom)
    result = runner.invoke(cli.app, ["prompt", "apply-standard"],
                           input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 1
    assert "LLM 调用失败" in result.output

    _fake_chat_json(monkeypatch, data=_result(prompt="  "))
    result = runner.invoke(cli.app, ["prompt", "apply-standard"],
                           input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 1
    assert "改写失败" in result.output
