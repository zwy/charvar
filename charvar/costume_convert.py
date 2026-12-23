"""服装制图提示词转化：服装原图 + 该图的提示词 → 幽灵/平铺/人台制图提示词。

入口 CLI：``charvar costume convert <来源文件> --display ghost|flat_lay --image <服装图>``。
只返回提示词本身（默认 stdout 只放 prompt，说明/警告写 stderr），**不落 DB、不落 runs 表**
（同 subject sheet 口径）。产物是 ``costume_prompts.ref_prompt`` 可直接用的 t2i 单段英文
提示词（可 ``--out`` 落文件，或管道接 ``charvar image comfyui --prompt-file -``）。

输入：
- 服装原图（``--image``，必填，可重复 ≤4）：视觉事实来源（件数/款式/配色/材质/图案/配件）；
  统一走 reference_images 预处理（长边 1024 / JPEG q85）以 data URL 进多模态 LLM；
- 该图的提示词（位置参数文件 / stdin / ``extract --image`` 的卡片 JSON）：补充细节与名称；
  文字与原图冲突时以原图为准。

目标展示形态（``--display``）：
- ``ghost`` = 隐形模特（幽灵图）：无头无身悬空陈列，服装保持穿着立体形态；
- ``flat_lay`` = 平铺俯拍：头锚 ``Flat lay clothing product photography, top-down view,
  on a pure white background:`` + 逐件清单 + 平铺规则 + 方向 + 光影 + 边界句（写法规范见
  docs/服饰库.md「平铺参考图提示词规范」）；
- ``mannequin`` = 假人台（无头无脸假模特身体陈列）。
"""
from __future__ import annotations

import base64
import re
import tempfile
from pathlib import Path

from charvar import llm, reference_images
from charvar.sheet_prompt import parse_source

DISPLAY_CHOICES: tuple[str, ...] = ("ghost", "flat_lay", "mannequin")
DISPLAY_LABELS = {
    "ghost": "隐形模特（幽灵图）",
    "flat_lay": "服装平铺",
    "mannequin": "假人台",
}

MAX_IMAGES = 4
MAX_PROMPT_CHARS = 4000
MIN_PROMPT_CHARS = 40
WARN_PROMPT_CHARS = 2400
LLM_IMAGE_MAX_SIDE = 1024
LLM_IMAGE_QUALITY = 85

_CJK_RE = re.compile(r"[一-鿿]")
_IMAGE_REF_RE = re.compile(r"<\s*image\s*\d*\s*>|image\s*\d+|参考图|原图|原提示词", re.IGNORECASE)
_NEGATIVE_RE = re.compile(
    r"^\s*(negative\s*prompt|负向提示词|反向提示词|负面提示词|负向\s*prompt)\s*[:：]", re.IGNORECASE
)
_LABEL_PREFIX_RE = re.compile(
    r"^(prompt|提示词|制图提示词|平铺制图提示词|幽灵制图提示词|ref\s*prompt)\s*[:：]\s*",
    re.IGNORECASE,
)

# 拍摄/后期/画质词（软告警）：制图提示词应去掉；画风类别词（摄影/插画等）不在此列
_FILTER_TERMS: tuple[tuple[str, str], ...] = (
    ("滤镜", r"滤镜|\bfilters?\b|\bfiltered\b"),
    ("CCD", r"\bccd\b"),
    ("Lomo", r"\blomo\b"),
    ("HDR", r"\bhdr\b"),
    ("美颜/磨皮", r"美颜|磨皮|\bskin smoothing\b"),
    ("低画质", r"低画质|低清|\blowres\b|\blow[- ]quality\b|\blow[- ]resolution\b"),
    ("压缩", r"压缩|\bjpeg artifacts?\b|\bcompression artifacts?\b"),
    ("噪点/颗粒", r"噪点|颗粒|\bnoise\b|\bgrain\b"),
    ("模糊", r"模糊|\bblurry\b|\bblur\b"),
    ("调色", r"调色|\bcolor grading\b"),
)

_SCHEMA: dict = {
    "type": "object",
    "properties": {"prompt": {"type": "string"}},
    "required": ["prompt"],
    "additionalProperties": False,
}

_COMMON_RULES = (
    "通用规则：\n"
    "1. 原图是服装外观的视觉事实（件数、款式、配色、材质、图案、配件、开合状态以原图为准）；"
    "给定的原提示词补充细节与名称；文字与原图冲突时以原图为准。\n"
    "2. 只保留服装与配件本身：去掉人物/穿着者/姿势/场景/构图/镜头/氛围/签名水印等非服装内容，"
    "不写「原图」「参考图」「<image1>」之类的引用。\n"
    "3. 不增删件、不发明原图和提示词里都没有的服装/配件；整套服装与全部配件都要列入清单。\n"
    "4. 画风/质感跟随原图：真人实拍感服装图→写实商品摄影质感；动漫插画→对应的动漫插画质感；"
    "不混搭、不漂移；不写滤镜、CCD、Lomo、HDR、美颜、磨皮、低画质、低清、压缩、噪点、颗粒、"
    "模糊、调色等词。\n"
    "5. 输出英文（与库内 ref_prompt 一致），一段可直接提交给文生图模型的完整提示词："
    "不分小节标题、不用花括号占位符、不写 Negative Prompt 段；必要边界写成句尾的 No ... 短句。\n"
    "6. 长度建议 90–260 个英文词，硬上限 4000 字符。\n"
)

_DISPLAY_SPECS: dict[str, str] = {
    "flat_lay": (
        "目标形态：服装平铺展示图（flat lay）制图提示词。必须按以下固定结构写成一段英文提示词：\n"
        "1. 第一句头锚逐字使用：Flat lay clothing product photography, top-down view, "
        "on a pure white background:\n"
        "2. 冒号后紧跟逐件清单：每件写 类别+数量、展示面（正面朝上）、颜色、材质、剪裁、"
        "开合状态（前襟展开/拉链闭合）；图案写位置与内容；连体兜帽/连脚连裤袜/连体衣写成一件整体，"
        "不拆两条；鞋/袜件必须带量词锚（a pair of … / exactly two stockings）；"
        "把原提示词的 wearing 句改写成平铺单品清单，不保留 wearing/穿着者措辞；\n"
        "3. 平铺规则（正向短句）：Laid flat and separated with a clear gap between pieces, "
        "no pieces overlapping, all edges fully inside the frame with margin around them, "
        "realistic relative sizes.\n"
        "4. 方向：Necklines and waistbands toward the top of the frame, hems toward the bottom. "
        "有鞋时加 A pair of shoes, side by side, toes toward the bottom of the frame. "
        "袜类写 exactly two stockings 同区并列；连裤袜作一件整体。\n"
        "5. 光影：Soft diffused studio lighting from the upper left, faint contact shadows.\n"
        "6. 边界句逐字使用：No people, no mannequin, no hangers, no text.\n"
        "7. 长度锚：长袍/长裙/短裤类把长度词贴在服装名称上（如 mid-calf-length wrap robe；"
        "very short … shorts ending at mid-thigh (halfway between the crotch and the knee)）；"
        "袖长写 sleeves reaching the wrists，不写 full-length sleeves。\n"
    ),
    "ghost": (
        "目标形态：隐形模特（幽灵图，ghost mannequin）展示图制图提示词。必须按以下结构写成一段英文提示词：\n"
        "1. 第一句头锚逐字使用：Ghost mannequin product photography, front view, "
        "on a pure white background:\n"
        "2. 冒号后紧跟整套服装清单：逐件写类别、颜色、材质、剪裁、层次、穿着位置、开合状态、"
        "图案位置与内容；配饰（鞋、袜、帽、包、围巾、手套等）按穿戴方位写清"
        "（帽子在上方、包挎在侧边等）；整套服装是同一套搭配；\n"
        "3. 隐形模特形态：服装保持穿上时的立体形态悬空陈列（衣领/领口撑起、袖子有体积、"
        "衣摆自然垂坠），整套服装与配件悬空组合成完整造型；\n"
        "4. 构图：整套服装从领口到衣摆/鞋底完整入镜，居中，四周留白，不裁切、不叠放、不拆分；\n"
        "5. 光影与背景：纯白无缝背景，柔和均匀影棚光，用轻微明暗表现面料体积与褶皱；\n"
        "6. 边界句逐字使用：No person, no head, no face, no skin, no body, no mannequin, "
        "no hangers, no text, no watermark.\n"
    ),
    "mannequin": (
        "目标形态：假人台（mannequin）展示图制图提示词。必须按以下结构写成一段英文提示词：\n"
        "1. 开头逐字使用：Apparel design illustration of\n"
        "2. 紧跟服装清单（类别、数量、颜色、材质、剪裁、图案位置、配件），然后写："
        "Shown worn on a headless, faceless mannequin torso, <画风，跟随原图> with subtle shading, "
        "plain pure white background, garment front centered, all edges fully inside the frame with margin. "
        "No text, no numbers, no decorations.\n"
        "3. 假人台有身体形但无头无脸无皮肤无四肢；服装保持穿上时的立体形态；\n"
        "4. 整套服装与配件完整入镜，居中留白。\n"
    ),
}


def image_data_url(path: Path) -> str:
    """服装原图 → data URL（走 reference_images 统一预处理：长边 1024 / JPEG q85）。"""
    with tempfile.TemporaryDirectory(prefix="charvar-costume-convert-") as tmp:
        prepared = reference_images.prepare_reference(
            Path(path),
            Path(tmp) / "ref.jpg",
            max_side=LLM_IMAGE_MAX_SIDE,
            quality=LLM_IMAGE_QUALITY,
        )
        data = prepared.read_bytes()
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def _source_block(source: dict) -> str:
    parts: list[str] = []
    if source.get("title"):
        parts.append(f"【标题】{source['title']}")
    if source.get("keypoints_prompt"):
        parts.append(f"【结构化提示词 keypoints_prompt】\n{source['keypoints_prompt']}")
    if source.get("raw_prompt"):
        parts.append(f"【原始提示词 raw_prompt】\n{source['raw_prompt']}")
    if source.get("text"):
        parts.append(f"【服装提示词】\n{source['text']}")
    if not parts:
        raise ValueError("没有可用的服装提示词")
    return "\n\n".join(parts)


def _brief(source: dict, *, display: str, image_count: int) -> str:
    spec = _DISPLAY_SPECS[display]
    return (
        "你是服装制图提示词的转化编辑。用户给了你一张服装原图（以及它的文字提示词），"
        f"请把它转化成「{DISPLAY_LABELS[display]}」展示形态的文生图制图提示词。\n\n"
        f"【服装原图】附带 {image_count} 张图片：原图是视觉事实来源（件数、款式、配色、材质、"
        "图案、配件、开合状态以原图为准），文字与原图冲突时以原图为准。"
        "不要照搬原图里可能有的人/姿势/场景/背景/光影。\n\n"
        f"{_source_block(source)}\n\n"
        f"{_COMMON_RULES}\n"
        f"{spec}\n"
        "只输出 JSON：{\"prompt\": \"…\"}"
    )


def build_messages(
    source: dict,
    *,
    display: str,
    image_data_urls: list[str] | None = None,
) -> list[dict]:
    """组装 LLM messages（单条 user：文本 + 服装原图 image_url）。"""
    if display not in _DISPLAY_SPECS:
        raise ValueError(f"未知展示形态：{display}（支持 {'/'.join(DISPLAY_CHOICES)}）")
    urls = list(image_data_urls or [])
    if not urls:
        raise ValueError("至少需要一张服装原图（--image）")
    if len(urls) > MAX_IMAGES:
        raise ValueError(f"服装原图最多 {MAX_IMAGES} 张（收到 {len(urls)}）")
    text = _brief(source, display=display, image_count=len(urls))
    content: list[dict] = [{"type": "text", "text": text}]
    for url in urls:
        content.append({"type": "image_url", "image_url": {"url": url}})
    return [{"role": "user", "content": content}]


def clean_prompt(text: str) -> tuple[str, list[str]]:
    """剥代码围栏/前缀、砍掉误加的 Negative Prompt 段；返回 (prompt, 清理说明)。"""
    notes: list[str] = []
    value = str(text or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```[a-zA-Z]*\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
        notes.append("已剥掉代码围栏")
    kept: list[str] = []
    for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if _NEGATIVE_RE.match(line):
            notes.append("已移除成稿里误加的 Negative Prompt 段")
            break
        kept.append(line)
    value = "\n".join(kept).strip()
    value = _LABEL_PREFIX_RE.sub("", value, count=1).strip()
    value = value.strip("“”\"'「」 ")
    return value, notes


def validate_result(data: dict, *, display: str) -> dict:
    """清洗 LLM 返回；prompt 不合格抛 ValueError。"""
    if display not in _DISPLAY_SPECS:
        raise ValueError(f"未知展示形态：{display}（支持 {'/'.join(DISPLAY_CHOICES)}）")
    data = data if isinstance(data, dict) else {}
    prompt, clean_notes = clean_prompt(data.get("prompt") or "")
    if not prompt:
        raise ValueError("LLM 未返回提示词（prompt 为空）")
    if len(prompt) < MIN_PROMPT_CHARS:
        raise ValueError(f"提示词过短（{len(prompt)} 字符，至少 {MIN_PROMPT_CHARS}）")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"提示词过长（{len(prompt)} 字符，上限 {MAX_PROMPT_CHARS}）")
    if _IMAGE_REF_RE.search(prompt):
        raise ValueError("成稿里出现 <imageN> / 参考图 / 原图 引用：制图提示词是纯文生图，不得依赖参考图")
    low = prompt.lower()
    warnings: list[str] = list(clean_notes)
    if _CJK_RE.search(prompt):
        warnings.append("制图提示词应为英文（成稿出现中文）")
    filter_hits = [label for label, pattern in _FILTER_TERMS if re.search(pattern, low, re.IGNORECASE)]
    if filter_hits:
        warnings.append(
            "成稿出现拍摄/后期/画质词（" + "、".join(filter_hits) + "）：制图提示词应去掉"
            "（画风类别词可保留）"
        )
    if len(prompt) > WARN_PROMPT_CHARS:
        warnings.append(f"提示词 {len(prompt)} 字符，偏长（建议 ≤ {WARN_PROMPT_CHARS}）")
    if display == "flat_lay":
        if not ("flat lay" in low or "top-down" in low):
            warnings.append("未见平铺头锚（Flat lay / top-down）")
        if "no people" not in low:
            warnings.append("未见边界句 No people（平铺图应无人物）")
        if "wearing" in low:
            warnings.append("成稿仍出现 wearing：平铺图应写成单品清单，不是穿着效果")
    elif display == "ghost":
        if not ("ghost mannequin" in low or "invisible mannequin" in low):
            warnings.append("未见隐形模特头锚（Ghost mannequin / Invisible mannequin）")
        if "no head" not in low and "no body" not in low:
            warnings.append("未见边界句 No head / No body（幽灵图无头无身）")
    elif display == "mannequin":
        if "mannequin" not in low:
            warnings.append("未见 mannequin 描述（假人台）")
        if "headless" not in low and "faceless" not in low:
            warnings.append("未见 headless / faceless（假人台无头无脸）")
    return {"prompt": prompt, "display": display, "warnings": warnings}


def generate_costume_prompt(
    *,
    source: dict,
    display: str,
    image_data_urls: list[str],
    model: str | None = None,
    config: dict | None = None,
) -> dict:
    """服装图 + 原提示词 → 目标展示形态的制图提示词（只出提示词，不落 DB/runs）。

    LLM 失败抛 llm.LLMError；输出不合格抛 ValueError。无随机源（转化性质调用）。
    """
    messages = build_messages(source, display=display, image_data_urls=image_data_urls)
    data = llm.chat_json(
        messages,
        config=config,
        model=model or None,
        schema=_SCHEMA,
        schema_name="costume_ref_prompt",
    )
    result = validate_result(data, display=display)
    result.update({"image_used": bool(image_data_urls), "image_count": len(image_data_urls)})
    return result


def format_notes(result: dict) -> str:
    """编辑说明（stderr 用，中文多行文本）。"""
    display = str(result.get("display") or "")
    head = (
        f"已生成{DISPLAY_LABELS.get(display, display)}制图提示词"
        f"（{len(result.get('prompt') or '')} 字符）"
    )
    lines = [head]
    if result.get("warnings"):
        lines.append("警告：")
        for item in result["warnings"]:
            lines.append(f"  - {item}")
    return "\n".join(lines)
