"""按标准改写提示词（x-post 标准模块用）：原 kp 提示词 + 1~N 条标准 + 要求 → 新版提示词。

入口 CLI：``charvar prompt apply-standard <payload.json>``（缺省读 stdin）。
payload = {
  "prompt": "<原提示词全文>",
  "standards": [{
    "code": "chest.L3.general", "dimension": "胸部", "level": "L3",
    "scope": "general", "title": "L3 大胸 · 通用写法",
    "template": "统一写法正文（L0 可为空）",
    "instruction": "该标准怎么改（可选）",
    "negative": "排除写法（可选）"
  }, ...],   # 至少 1 条；同一维度只能出现一次
  "requirement": "可选补充要求",
  "target_model": "可选：目标生图模型（仅作为上下文）"
}
返回 {"prompt": "<新版全文>", "summary": "...", "changes": [{"dimension", "level", "action", "detail"}]}。
只返回文本，不落库、不落 runs 表（同 costume convert / extract / polish 口径）。

硬约束（validate_result 逐条校验）：
  - 标准列表非空，同一维度不能重复；
  - 输出必须是合法 JSON，带非空 prompt 字符串（20–12000 字）；
  - prompt 不得带 Markdown 代码围栏 / 外层引号；
  - changes 必须覆盖本次传入的每一条标准的维度（用标准里的 dimension 原样）；
    输出固定按传入标准顺序、每条标准一条（未知维度丢弃、缺失的按标准补齐）。
"""
from __future__ import annotations

import json
import re

from charvar import llm

MIN_OUT_CHARS = 20
MAX_OUT_CHARS = 12000
MAX_IN_CHARS = 8000

_SCHEMA = {
    "type": "object",
    "properties": {
        "prompt": {"type": "string"},
        "summary": {"type": "string"},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "dimension": {"type": "string"},
                    "level": {"type": "string"},
                    "action": {"type": "string", "enum": ["替换", "补充", "删除", "未改动"]},
                    "detail": {"type": "string"},
                },
                "required": ["dimension", "level", "action", "detail"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["prompt", "summary", "changes"],
    "additionalProperties": False,
}

_SYSTEM = (
    "你是生图提示词改写助手，按给定的「标准」改写一段中文结构化提示词（通常包含 主题/主体/服装/动作/场景/光影/构图/质感/风格 等段落）。\n"
    "输入 JSON 里有：原提示词 prompt；标准列表 standards（每条指定一个维度 dimension、等级 level、统一写法 template、"
    "改写要求 instruction、排除写法 negative）；可选补充要求 requirement 与目标模型 target_model。\n"
    "改写规则：\n"
    "1. 只改写 standards 列出的维度（如胸部/臀部/肤色等）相关的描述，其余内容严格保持原样——"
    "未列出的维度、人物五官/发型/服装/动作/场景/光影/构图/质感/风格/比例/避免项等段落逐字保留，"
    "不删改、不重排、不润色、不新增无关细节；\n"
    "2. 对每条标准：如果原提示词里已有该维度描述，就用该标准的 template 语义替换（按 instruction/negative 调整）；"
    "如果原提示词里没有该维度描述，就按标准把描述补充到最合适的段落（通常是主体段），保持语句自然、与上下文连贯；\n"
    "3. template 为空且 instruction 要求不写/删除该维度时，删除原提示词里所有该维度相关描述，不要换成别的说法；\n"
    "4. 同时应用多条标准时，每条标准各自独立改写对应维度，互不干扰；等级越高按标准原文表达强度，不要自行加码或减弱；\n"
    "5. 不要写负面提示词章节、不要英文翻译、不要解释、不要 Markdown；输出一段中文提示词全文；\n"
    "6. 只输出一个 JSON 对象，不要用代码围栏包裹：{\"prompt\": \"改写后的提示词全文\", "
    "\"summary\": \"一句话总结改了什么\", \"changes\": [{\"dimension\": \"标准里的 dimension 原样\", "
    "\"level\": \"标准里的 level\", \"action\": \"替换|补充|删除|未改动\", \"detail\": \"简述改了什么\"}]}；"
    "每条标准都必须对应 changes 里的一个条目，dimension 必须与输入标准里的 dimension 完全一致。"
)


def _clean_standards(standards) -> list[dict]:
    if not isinstance(standards, list) or not standards:
        raise ValueError("standards 必须是非空数组（至少 1 条标准）")
    out: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(standards, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"standards[{i - 1}] 必须是对象")
        dim = str(raw.get("dimension") or "").strip()
        if not dim:
            raise ValueError(f"standards[{i - 1}] 缺少 dimension")
        if dim in seen:
            raise ValueError(f"同一维度在 standards 里出现了多次：{dim}（每个维度只能选一条标准）")
        seen.add(dim)
        item = {
            "code": str(raw.get("code") or "").strip(),
            "dimension": dim,
            "level": str(raw.get("level") or "").strip(),
            "scope": str(raw.get("scope") or "").strip(),
            "title": str(raw.get("title") or "").strip(),
            "template": str(raw.get("template") or "").strip(),
            "instruction": str(raw.get("instruction") or "").strip(),
            "negative": str(raw.get("negative") or "").strip(),
        }
        if not item["template"] and not item["instruction"]:
            raise ValueError(f"标准 {item['code'] or dim} 既没有 template 也没有 instruction")
        out.append(item)
    return out


def build_messages(payload: dict) -> list[dict]:
    prompt = str(payload.get("prompt") or "").strip()
    standards = _clean_standards(payload.get("standards"))
    ctx = {
        "原提示词": prompt,
        "标准列表": [
            {k: s[k] for k in ("code", "dimension", "level", "scope", "title",
                               "template", "instruction", "negative") if s.get(k)}
            for s in standards
        ],
        "补充要求": str(payload.get("requirement") or "").strip(),
        "目标模型": str(payload.get("target_model") or "").strip(),
    }
    user = (
        "请按下列标准改写原提示词，只输出 JSON 对象（prompt / summary / changes）：\n"
        + json.dumps(ctx, ensure_ascii=False, indent=1)
    )
    return [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}]


def validate_result(data, payload: dict) -> dict:
    """清洗 + 校验 LLM 输出；不合格抛 ValueError。"""
    if not isinstance(data, dict):
        raise ValueError("LLM 输出不是 JSON 对象")
    text = str(data.get("prompt") or "").strip()
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    text = re.sub(r"^(改写后?的?提示词|提示词|prompt)\s*[:：]\s*", "", text, flags=re.IGNORECASE).strip()
    if len(text) >= 2 and text[0] in "\"“「" and text[-1] in "\"”」":
        text = text[1:-1].strip()
    if not text:
        raise ValueError("LLM 未返回 prompt")
    if len(text) < MIN_OUT_CHARS:
        raise ValueError(f"改写结果过短（{len(text)} 字）")
    if len(text) > MAX_OUT_CHARS:
        raise ValueError(f"改写结果过长（{len(text)} 字 > {MAX_OUT_CHARS}）")
    standards = _clean_standards(payload.get("standards"))

    raw_changes = data.get("changes")
    by_dim: dict[str, dict] = {}
    if isinstance(raw_changes, list):
        for c in raw_changes:
            if not isinstance(c, dict):
                continue
            dim = str(c.get("dimension") or "").strip()
            if dim and dim not in by_dim:
                by_dim[dim] = c
    # 每条标准固定对应一条 change（按标准顺序）；LLM 缺记录按标准补齐，未知维度丢弃
    changes: list[dict] = []
    for s in standards:
        dim = s["dimension"]
        c = by_dim.get(dim)
        if c is None:
            changes.append({"dimension": dim, "level": s["level"], "action": "改写", "detail": ""})
            continue
        changes.append({
            "dimension": dim,
            "level": str(c.get("level") or "").strip() or s["level"],
            "action": str(c.get("action") or "").strip() or "改写",
            "detail": str(c.get("detail") or "").strip(),
        })
    summary = str(data.get("summary") or "").strip()
    if not summary:
        summary = "；".join(f"{s['dimension']}→{s['level']}" for s in standards)
    return {"prompt": text, "summary": summary, "changes": changes}


def apply_standard(payload: dict, *, model: str | None = None,
                   config: dict | None = None) -> dict:
    """按标准改写提示词（只出文本，无落库副作用）。LLM 失败抛 llm.LLMError。"""
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("缺少原提示词（prompt）")
    if len(prompt) > MAX_IN_CHARS:
        raise ValueError(f"原提示词过长（{len(prompt)} 字 > {MAX_IN_CHARS}）")
    _clean_standards(payload.get("standards"))
    messages = build_messages(payload)
    raw = llm.chat_json(
        messages, config=config, model=model or None,
        schema=_SCHEMA, schema_name="prompt_apply_standard",
    )
    return validate_result(raw, payload)
