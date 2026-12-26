"""polish（参考图编辑指令润色）：build_messages / validate_result / CLI 约定（不打真网）。"""
from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from charvar import cli, llm, prompt_polish

runner = CliRunner()

_OK_TEXT = "保留图1的构图与人物姿势，按图2的主体替换人物：以图2的脸型、发型与体型为准，不要照搬设定图的白底与分格。只做上述替换，输出一张完整画面。"


def _payload(**over):
    payload = {
        "prompt": "按图2的人物替换图1中的人物，保留图1场景。只做上述替换，输出一张完整画面。",
        "op": "replace_subject",
        "op_label": "换主体",
        "base_label": "原图",
        "refs": [
            {"slot": 2, "role": "face", "role_label": "主体参考", "label": "角色A", "kind": "character_sheet",
             "kind_label": "设定板", "is_sheet": True},
        ],
    }
    payload.update(over)
    return payload


def test_build_messages_carries_refs_and_filters_non_dicts():
    payload = _payload(refs=[
        {"slot": 2, "role_label": "主体参考", "label": "角色A", "kind_label": "设定板", "is_sheet": True},
        "garbage",
        {"role": "costume", "label": "女仆装"},
    ])
    messages = prompt_polish.build_messages(payload)
    assert messages[0]["role"] == "system"
    user = messages[1]["content"]
    for needle in ("图1", "图2", "图3", "主体参考", "角色A", "女仆装", "设定板"):
        assert needle in user
    # 非对象 refs 被丢弃 → 只有两条参考图条目
    assert '"槽位": "图3"' in user
    assert '"槽位": "图4"' not in user


def test_validate_result_cleans_wrappers():
    payload = _payload()
    wrapped = "```text\n润色后的编辑指令: “" + _OK_TEXT + "”\n```"
    assert prompt_polish.validate_result(wrapped, payload)["prompt"] == _OK_TEXT
    assert prompt_polish.validate_result({"prompt": _OK_TEXT}, payload)["prompt"] == _OK_TEXT
    # 模型不守纯文本要求回了 JSON 也能拆出 prompt
    assert prompt_polish.validate_result(json.dumps({"prompt": _OK_TEXT}, ensure_ascii=False),
                                         payload)["prompt"] == _OK_TEXT


def test_validate_result_length_bounds():
    payload = _payload()
    with pytest.raises(ValueError, match="过短"):
        prompt_polish.validate_result("太短", payload)
    with pytest.raises(ValueError, match="过长"):
        prompt_polish.validate_result(_OK_TEXT + "补" * prompt_polish.MAX_OUT_CHARS, payload)
    assert prompt_polish.MAX_OUT_CHARS == 600


def test_validate_result_keeps_slot_numbers_honest():
    payload = _payload()
    # 丢图号 → 不合格
    with pytest.raises(ValueError, match="丢失"):
        prompt_polish.validate_result("把底图里的人物换成参考图的人物，保留构图与光影，输出一张完整画面，不要分格排版。",
                                      payload)
    # 引用不存在的图号 → 不合格
    with pytest.raises(ValueError, match="不存在"):
        prompt_polish.validate_result(_OK_TEXT + "图3也参考一下。", payload)
    # 非对象 refs 不计入槽位数
    loose = _payload(refs=[{"slot": 2, "label": "角色A"}, None, "x"])
    with pytest.raises(ValueError, match="不存在"):
        prompt_polish.validate_result(_OK_TEXT + "图3也参考一下。", loose)


def _fake_chat(monkeypatch, reply=_OK_TEXT, store=None):
    def fake(messages, **kw):
        if store is not None:
            store.append((messages, kw))
        return reply

    monkeypatch.setattr(llm, "chat", fake)


@pytest.fixture()
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("CHARVAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHARVAR_PRESETS_DIR", str(tmp_path / "presets"))
    return tmp_path


def test_polish_uses_plain_text_chat(monkeypatch):
    calls: list = []
    _fake_chat(monkeypatch, store=calls)
    result = prompt_polish.polish(_payload(), model="m1")
    assert result == {"prompt": _OK_TEXT}
    assert calls[0][1]["json_mode"] is False
    assert calls[0][1]["model"] == "m1"


def test_polish_rejects_bad_input():
    with pytest.raises(ValueError, match="缺少"):
        prompt_polish.polish({"prompt": "  "})
    with pytest.raises(ValueError, match="过长"):
        prompt_polish.polish({"prompt": "长" * (prompt_polish.MAX_IN_CHARS + 1)})


def test_polish_cli_from_stdin(_env, monkeypatch):
    calls: list = []
    _fake_chat(monkeypatch, store=calls)
    result = runner.invoke(cli.app, ["polish"], input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["prompt"] == _OK_TEXT
    assert '"refs"' in calls[0][0][1]["content"] or "参考图" in calls[0][0][1]["content"]


def test_polish_cli_from_file_with_model(_env, monkeypatch, tmp_path):
    calls: list = []
    _fake_chat(monkeypatch, store=calls)
    src = tmp_path / "payload.json"
    src.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
    result = runner.invoke(cli.app, ["polish", str(src), "--model", "m2"])
    assert result.exit_code == 0, result.output
    assert calls[0][1]["model"] == "m2"


def test_polish_cli_bad_input_fails(_env, monkeypatch):
    _fake_chat(monkeypatch)
    assert runner.invoke(cli.app, ["polish"], input="   ").exit_code == 1
    assert runner.invoke(cli.app, ["polish"], input="not json").exit_code == 1
    assert runner.invoke(cli.app, ["polish"], input='["a"]').exit_code == 1
    assert runner.invoke(cli.app, ["polish"], input='{"op": "x"}').exit_code == 1


def test_polish_cli_llm_error_and_invalid_output(_env, monkeypatch):
    def boom(messages, **kw):
        raise llm.LLMError("rate limited")

    monkeypatch.setattr(llm, "chat", boom)
    result = runner.invoke(cli.app, ["polish"], input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 1
    assert "LLM 调用失败" in result.output

    _fake_chat(monkeypatch, reply="丢了图号的一句太短的润色")
    result = runner.invoke(cli.app, ["polish"], input=json.dumps(_payload(), ensure_ascii=False))
    assert result.exit_code == 1
    assert "润色失败" in result.output
