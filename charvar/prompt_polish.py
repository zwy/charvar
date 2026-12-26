"""参考图编辑指令润色（x-post MIX 用）：模板/手写编辑指令 → LLM 润色得更清楚、更可执行。

入口 CLI：``charvar polish <payload.json>``（缺省读 stdin；payload = {prompt, op, op_label,
base_label, refs:[{slot, role, role_label, label, kind, kind_label, is_sheet}]}）。
只返回 ``{"prompt": "..."}``，不落 DB、不落 runs 表（同 costume convert / extract 口径）。

硬约束（validate_result 逐条校验）：
  - 原指令里出现的图号（图1 底图 / 图2..N 参考图）在输出里必须全部保留，不得对错；
  - 输出不得出现超出槽位数（1 + len(refs)）的图号；
  - 纯中文编辑指令一段：目标 60–400 字，硬范围 12–600 字（MIN/MAX_OUT_CHARS），
    不要 Markdown / 引号包裹。
"""
from __future__ import annotations

import json
import re

from charvar import llm

MAX_OUT_CHARS = 600
MIN_OUT_CHARS = 12
MAX_IN_CHARS = 4000

_SYSTEM = (
    "你是参考图编辑类生图指令的润色助手。\n"
    "输入：一条用于「底图 + 参考图」编辑出图的指令（中文），以及生成方式与各图身份"
    "（图1 是底图；图2..N 是角色参考图，角色含义：主体参考=取人物、服饰参考=取服装、"
    "风格参考=取画风、整图参考=参考整张图）。\n"
    "任务：在不改变原意、不新增原指令没有的主体/服装/动作/场景细节的前提下，把指令改写得更清楚、更可执行：\n"
    "1. 保留全部图号引用（图1 / 图2 …）及其与参考图的对应关系，绝对不要把图号对错或删掉；\n"
    "2. 明确每张参考图「以它为准」的方面（主体：脸型/发型/体型/肤色；服饰：款式/颜色/材质；"
    "风格：整体画风；整图：主体与画面内容），以及要保留的底图元素（场景、构图、光影、画风、人物姿势）；\n"
    "3. 参考图是设定图/制图（白底、分格、多视角或平铺/人台/幽灵展示）时，明确写「只取其中的人物/服装，"
    "不要照搬它的白底、分格、展示形态与排版」；\n"
    "4. 保留原指令里的全部限制与禁止项；结尾保留「只做上述替换/编辑，输出一张完整画面，"
    "不要出现设定图排版、分格、文字或水印」类约束（原指令已有等价句时不要重复堆叠）；\n"
    "5. 不要写镜头参数、负面提示词、英文翻译；不要解释、不要 Markdown、不要用引号包裹；\n"
    "6. 输出一段中文编辑指令全文（纯文本），长度 60–400 字，绝不超过 600 字。"
)


def _ref_list(payload: dict) -> list[dict]:
    """refs 只认对象条目（非对象丢弃）；槽位缺省按 2、3… 顺排。"""
    return [r for r in (payload.get("refs") or []) if isinstance(r, dict)]


def build_messages(payload: dict) -> list[dict]:
    prompt = str(payload.get("prompt") or "").strip()
    ctx = {
        "生成方式": payload.get("op_label") or payload.get("op") or "",
        "底图": "图1" + (f"（{payload.get('base_label')}）" if payload.get("base_label") else ""),
        "参考图": [
            {
                "槽位": f"图{r.get('slot') or (i + 2)}",
                "角色": r.get("role_label") or r.get("role") or "",
                "资产": r.get("label") or "",
                "类型": r.get("kind_label") or r.get("kind") or "",
                "是设定图或制图": bool(r.get("is_sheet")),
            }
            for i, r in enumerate(_ref_list(payload))
        ],
        "原指令": prompt,
    }
    user = (
        "请润色下面这条编辑指令，只输出润色后的指令全文（纯中文一段）：\n"
        + json.dumps(ctx, ensure_ascii=False, indent=1)
    )
    return [{"role": "system", "content": _SYSTEM}, {"role": "user", "content": user}]


def _slots(text: str) -> set[int]:
    return {int(m) for m in re.findall(r"图\s*(\d+)", str(text or ""))}


def validate_result(data, payload: dict) -> dict:
    """清洗 + 校验 LLM 输出（data 可为纯文本或 {"prompt"}）；不合格抛 ValueError。"""
    text = data.get("prompt") if isinstance(data, dict) else data
    text = str(text or "").strip()
    # 偶尔模型不守纯文本要求、回了 JSON：拆出 prompt 字段
    if text.startswith("{") and text.endswith("}"):
        try:
            wrapped = json.loads(text)
        except json.JSONDecodeError:
            wrapped = None
        if isinstance(wrapped, dict) and isinstance(wrapped.get("prompt"), str):
            text = wrapped["prompt"].strip()
    # 去掉偶尔包裹的 Markdown 代码围栏 / 外层引号 / 前缀标签
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text).strip()
    text = re.sub(r"^(润色后?的?编辑指令|编辑指令|指令|prompt)\s*[:：]\s*", "", text,
                  flags=re.IGNORECASE).strip()
    if len(text) >= 2 and text[0] in "\"“「" and text[-1] in "\"”」":
        text = text[1:-1].strip()
    if not text:
        raise ValueError("LLM 未返回 prompt")
    if len(text) < MIN_OUT_CHARS:
        raise ValueError(f"润色结果过短（{len(text)} 字）")
    if len(text) > MAX_OUT_CHARS:
        raise ValueError(f"润色结果过长（{len(text)} 字 > {MAX_OUT_CHARS}）")
    src = str(payload.get("prompt") or "")
    missing = sorted(_slots(src) - _slots(text))
    if missing:
        raise ValueError(f"润色结果丢失了原指令里的参考图编号：图{missing[0]}")
    n_refs = len(_ref_list(payload))
    extra = sorted(_slots(text) - set(range(1, n_refs + 2)))
    if extra:
        raise ValueError(f"润色结果出现了不存在的参考图编号：图{extra[0]}（本次共 {n_refs} 张参考图）")
    return {"prompt": text}


def polish(payload: dict, *, model: str | None = None, config: dict | None = None) -> dict:
    """润色编辑指令（只出文本，不花钱以外的副作用）。LLM 失败抛 llm.LLMError。"""
    prompt = str(payload.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("缺少要润色的编辑指令（prompt）")
    if len(prompt) > MAX_IN_CHARS:
        raise ValueError(f"原指令过长（{len(prompt)} 字 > {MAX_IN_CHARS}）")
    text = llm.chat(
        build_messages(payload),
        config=config,
        model=model or None,
        json_mode=False,
    )
    return validate_result(text, payload)
