"""从一段帖子原文（X 等）里提取可复用的生成提示词，出结构化卡片。

入口： ``charvar extract <文本文件>``（缺省读 stdin）；图无提示词时
``charvar extract --image <图片>``（可重复 ≤4 张，同一对象多角度一起反推）走图片反推通路。
不落 DB、不落 run —— 产物 JSON 直接 stdout，落盘归档由调用方自己重定向。

文本输入常带正文闲聊 / hashtag / 发布说明 / 生成参数说明，LLM 负责把提示词
原样剥离出来（raw_prompt，保留原文语言），再产出一份全中文结构化分段版
（keypoints_prompt，每行「标签：内容」，可直接当改写 LLM 的输入材料）。
图片反推（--image）输出同一套 5 字段卡片，但 raw_prompt 是**新写**的完整
可复用提示词（不复制任何原文），kind 恒为 image。
输出 5 字段： title / tags / kind(image|video|other) / raw_prompt / keypoints_prompt。

LLM 链与其余环节一致（social_copy.py 同骨架）：config（settings_service.llm_overrides，
调用方传入）> env。值级清洗集中在 validate_card。
"""
from __future__ import annotations

import base64
import tempfile
from pathlib import Path

from charvar import llm, reference_images

_TITLE_MAX = 20
_TAGS_MAX = 10
_TAG_MAX_LEN = 12

_KINDS = ("image", "video", "other")

# 签名/落款处理模式（--signature，缺省 remove）。用户签名固定 JingWei_AI
# （2026-12-14 拍板）；keep=原样保留（raw_prompt 逐字规则不变），
# replace/remove 会让 LLM 动提示词原文（raw 与 keypoints 两字段同受控）。
SIGNATURE_MODES = ("keep", "replace", "remove")

# keypoints_prompt 的固定中文标签与顺序（全中文策略，用户 2026-12-13 拍板）；
# 不适用的段由 LLM 省略，顺序不许乱。
_KEYPOINT_IMAGE_LABELS = (
    "主题", "主体", "服装", "动作", "场景", "光影", "构图", "质感", "风格",
)
_KEYPOINT_VIDEO_LABELS = (
    "主题", "主体", "服装", "动作", "场景", "光影", "镜头", "质感", "风格",
)

# 图片反推（--image）：raw_prompt 的语言选项（keypoints_prompt 恒为中文）。
IMAGE_LANGUAGES = ("en", "zh")
# 图片送多模态 LLM 的预处理规格（与 subject sheet 的 --image 同款：
# 长边 1024 / JPEG q85，走 reference_images 统一缩放 + 透明白底合成）。
LLM_IMAGE_MAX_SIDE = 1024
LLM_IMAGE_QUALITY = 85
# 图片反推最多几张原图（与 subject sheet / costume convert 的 --image 上限一致）
MAX_IMAGES = 4

_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "kind": {"type": "string", "enum": list(_KINDS)},
        "raw_prompt": {"type": "string"},
        "keypoints_prompt": {"type": "string"},
    },
    "required": ["title", "tags", "kind", "raw_prompt", "keypoints_prompt"],
    "additionalProperties": False,
}


def _image_section_example() -> str:
    return "、".join(f"{label}：…" for label in _KEYPOINT_IMAGE_LABELS)


def _video_section_example() -> str:
    return "、".join(f"{label}：…" for label in _KEYPOINT_VIDEO_LABELS)


_SIGNATURE_NAME = "JingWei_AI"

_SIGNATURE_RULES = {
    "keep": "",
    "replace": (
        "   另注：原文提示词里若有签名/落款/水印标注（如「除左下角「××」纤巧清晰手写"
        f"落款外…」这类整段要求），把所有签名文本统一替换成「{_SIGNATURE_NAME}」，"
        "保留位置描述与该段其余措辞不变（例句会变成「除左下角「"
        f"{_SIGNATURE_NAME}」纤巧清晰手写落款外，画面其余区域不要出现任何其他文字、"
        "水印或标志」）；原文没有签名标注时保持原样，不要主动加签名；"
        "这是 raw_prompt「原样一字不改」的唯一允许偏差；\n"
    ),
    "remove": (
        "   另注：原文提示词里若有签名/落款/水印标注（含指向任何作者名、水印文本"
        "「不要出现其他文字」之类的整段要求），删掉这些整段要求，并原地改写成"
        "一句「画面中不要出现任何文字、水印或标志」；签名文本本身（作者名）"
        "一并删掉；原文没有就保持原样不改写；"
        "这是 raw_prompt「原样一字不改」的唯一允许偏差；\n"
    ),
}


def _brief(text: str, signature_mode: str = "keep") -> str:
    return (
        "你是提示词整理员。下面是一段发布的帖子原文（可能混着闲聊、hashtag、"
        "发布说明），里面有一个可复用的图片或视频生成提示词。请提取并整理。\n"
        f"【帖子原文】\n{text.strip()}\n"
        '输出 JSON：{"title": "…", "tags": ["…"], "kind": "image|video|other", '
        '"raw_prompt": "…", "keypoints_prompt": "…"}\n'
        "要求：\n"
        "1. title：中文标题，最多 20 字，概括这个提示词画/拍的是什么（内容为主，"
        "点出主体与场景即可）；不带引号书名号、不带 # 话题；\n"
        "2. tags：标签 1–10 个，每个 2–8 字，裸词不带 # 号，仿 civitai 提示词标签"
        "（主题/主体/服装/材质/构图/风格/光照等维度）；"
        "语言只收中文与英文：内容词一律译写成中文（hashtag 也翻译），"
        "专有名词保留英文原文（模型名、风格流派、镜头/软件术语等，如 ChatGPT、"
        "cyberpunk、bokeh），不引入英文专有名以外的任何外文标签；"
        "帖子原文里提到生成模型（如 ChatGPT、GPT Image、Grok、Muse、Midjourney、"
        "Stable Diffusion、Qwen、即梦、Nano Banana 等，含提示词标注、正文自述"
        "「我用 XX 生成」或 hashtag 暗示）时，必须把该模型名也作为一个 tag，"
        "保留它的常见写法（英文原名/中文俗称如「即梦」，大小写照原文惯例），"
        "此 tag 不受「中文标签」限制；提到几个工具就标几个，别臆测未提及的；\n"
        "3. kind：image=图片提示词，video=视频提示词，other=都不是"
        "（音乐音频/纯创意文本等）；\n"
        "4. raw_prompt：把原文里的提示词【原样】提取出来——保留原文语言、原文措辞"
        "与换行，一字不改；只去掉闲聊、hashtag 行、发布说明这类非提示词内容；"
        "正文里完全没有提示词时留空字符串；\n"
        "5. keypoints_prompt：把 raw_prompt 整理成【全中文】结构化分段提示词，"
        "每行一段、格式「标签：内容」，只可用以下标签且顺序不变：\n"
        "   摄影术语按摄影惯例翻译，景别与身体朝向分开写，别混："
        "three-quarter shot 指「三分之四身长取景」（头顶到大腿/膝部附近入画，"
        "是景别不是侧身），身体朝向按正文里的姿势/视线描述单独判断"
        "（head is turned slightly as she looks directly into the camera 这类"
        "写的是头微转、正对镜头，不是侧身）；\n"
        f"   image 用：{_image_section_example()}\n"
        f"   video 用：{_video_section_example()}\n"
        "   不适用的段整行省略；所有描述译写成中文、不留外文；"
        "内容要自含完整（不依赖读原文也能直接复用），保持每段的描述粒度，"
        "不要扩写成散文也不要丢细节；\n"
        f"{_SIGNATURE_RULES[signature_mode]}"
        "6. 只输出 JSON。"
    )


def _image_language_rule(lang: str) -> str:
    if lang == "zh":
        return (
            "raw_prompt 用中文自然句（服装/画风/镜头专有名词可保留英文原文），"
            "不要整段英文；keypoints_prompt 仍为中文"
        )
    return (
        "raw_prompt 用英文写（逗号分隔的提示词短语与自然句混合，按英文生图提示词惯例），"
        "不出现中文字符；keypoints_prompt 仍为中文"
    )


def _image_brief(lang: str = "en", image_count: int = 1) -> str:
    intro = (
        "你是一位图像提示词反推员。用户只给了一张没有原始提示词的图片，"
        "请根据画面内容反推一份可直接复用的文生图提示词，并整理成结构化卡片。\n"
        if image_count <= 1 else
        f"你是一位图像提示词反推员。用户给了 {image_count} 张没有原始提示词的图片"
        "（同一对象的不同角度/局部细节），"
        "请综合所有图片反推一份可直接复用的文生图提示词，并整理成结构化卡片。\n"
    )
    extra = (
        "多张图是同一张图的不同角度/局部细节（如正面、背面、侧面、特写）："
        "把所有图里看得到的细节合并成一条完整描述（同一个细节在几张图里都出现就只写一次，"
        "各图独有的细节都要写进去），不要按「第一张图/第二张图」逐张描述，"
        "不要描述拼图布局，也不要把多张图的数量写进提示词；\n"
        if image_count > 1 else ""
    )
    return (
        intro
        + "只描述你在画面里确实看得到的内容（主体、外观、服装、动作、场景、构图、"
        "机位视角、光影、色彩、质感、画风）；画面被裁掉或看不清的部位不要硬编。\n"
        '输出 JSON：{"title": "…", "tags": ["…"], "kind": "image", '
        '"raw_prompt": "…", "keypoints_prompt": "…"}\n'
        "要求：\n"
        f"{extra}"
        "1. title：中文标题，最多 20 字，概括这张图画的是什么（内容为主，"
        "点出主体与场景即可）；不带引号书名号、不带 # 话题；\n"
        "2. tags：标签 1–10 个，每个 2–8 字，裸词不带 # 号，仿 civitai 提示词标签"
        "（主题/主体/服装/材质/构图/风格/光照等维度）；"
        "语言只收中文与英文：内容词一律译写成中文，专有名词保留英文原文"
        "（风格流派、镜头/软件术语等，如 cyberpunk、bokeh）；"
        "只标画面里看得到的；图片没有提示词，别臆测生成模型，不要加任何模型名 tag；\n"
        "3. kind：恒为 image；\n"
        "4. raw_prompt：反推一段完整、自含、可直接提交给文生图模型的提示词——"
        "把画面内容写成具体的视觉描述（主体外貌与表情、服装的款式配色材质、"
        "动作姿势、场景环境、景别与机位视角、光影、色彩、质感、画风），"
        "不要写成「这张图展示…」之类的观后感，不提及「原图」「参考图」；"
        "不分小节标题、不出现花括号占位符；不写 Negative Prompt 段，"
        "必要的禁令写成自然句；不要复刻画面里的作者签名、水印、平台 logo，"
        "如画面主体本身就是文字海报/标语，则如实写出文字内容与排版；"
        f"语言：{_image_language_rule(lang)}；"
        "长度建议 150–350 个英文词或 250–600 个汉字；\n"
        "5. keypoints_prompt：把画面整理成【全中文】结构化分段提示词，"
        "每行一段、格式「标签：内容」，只可用以下标签且顺序不变：\n"
        f"   image 用：{_image_section_example()}\n"
        "   不适用的段整行省略；所有描述用中文、不留外文（专有名词除外）；"
        "内容要自含完整（不依赖读图也能直接复用），保持每段的描述粒度，"
        "不要扩写成散文也不要丢细节；"
        "摄影术语按摄影惯例翻译，景别与身体朝向分开写，别混："
        "three-quarter shot 指「三分之四身长取景」（头顶到大腿/膝部附近入画，"
        "是景别不是侧身），身体朝向按画面里的姿势/视线描述单独判断；\n"
        "6. 只输出 JSON。"
    )


def validate_card(data: dict) -> dict:
    """清洗并限制 LLM 输出；raw_prompt 或 keypoints_prompt 缺失抛 ValueError。"""
    data = data or {}
    title = str(data.get("title") or "").strip().strip("“”\"' 「」《》")
    if not title:
        raise ValueError("标题为空")
    if len(title) > _TITLE_MAX:
        title = title[:_TITLE_MAX]
    tags: list[str] = []
    for raw_ in (data.get("tags") if isinstance(data.get("tags"), list) else []):
        tag = str(raw_).strip().lstrip("#").strip().strip(" ")
        if tag and tag not in tags:
            tags.append(tag)
    tags = tags[:_TAGS_MAX]
    kind = str(data.get("kind") or "").strip().lower()
    if kind not in _KINDS:
        kind = "other"
    raw_prompt = str(data.get("raw_prompt") or "").strip()
    if not raw_prompt:
        raise ValueError("原文里没有提取到提示词（raw_prompt 为空）")
    keypoints = str(data.get("keypoints_prompt") or "").strip()
    if not keypoints:
        raise ValueError("keypoints_prompt 为空")
    keypoints = "\n".join(
        line
        for line in (ln.strip() for ln in keypoints.replace("\r", "").split("\n"))
        if line
    )
    return {
        "title": title,
        "tags": tags,
        "kind": kind,
        "raw_prompt": raw_prompt,
        "keypoints_prompt": keypoints,
    }


def extract_card(
    *,
    text: str,
    signature: str = "remove",
    model: str | None = None,
    config: dict | None = None,
) -> dict:
    """提取并清洗卡片；LLM 失败抛 LLMError，输出非法抛 ValueError。

    signature：remove（删掉所有签名要求，缺省）/ keep（原样——raw_prompt 逐字规则
    只在此模式下完整成立）/ replace（签名统一换成 _SIGNATURE_NAME）；raw_prompt 与
    keypoints_prompt 两字段同受该模式控制。详见 _SIGNATURE_RULES 与 --signature 的 help。
    """
    if signature not in SIGNATURE_MODES:
        raise ValueError(f"未知签名模式 {signature}（只支持 {'/'.join(SIGNATURE_MODES)}）")
    messages = [{"role": "user", "content": _brief(str(text or "").strip(), signature)}]
    data = llm.chat_json(
        messages, config=config, model=model or None, schema=_SCHEMA, schema_name="prompt_card"
    )
    return validate_card(data)


def image_data_url(path: Path) -> str:
    """图片 → data URL（走 reference_images 统一预处理：长边 1024 / JPEG q85）。"""
    with tempfile.TemporaryDirectory(prefix="charvar-extract-") as tmp:
        prepared = reference_images.prepare_reference(
            Path(path),
            Path(tmp) / "ref.jpg",
            max_side=LLM_IMAGE_MAX_SIDE,
            quality=LLM_IMAGE_QUALITY,
        )
        data = prepared.read_bytes()
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


def extract_card_from_image(
    *,
    image_data_url: str | None = None,
    image_data_urls: list[str] | None = None,
    lang: str = "en",
    model: str | None = None,
    config: dict | None = None,
) -> dict:
    """看没有提示词的图片（1~4 张，同一对象多角度），反推同结构的提示词卡片（kind 恒为 image）。

    image_data_url（单张，兼容旧调用）/ image_data_urls（多张，≤ MAX_IMAGES）二选一；
    raw_prompt = 新写的完整提示词（语言 en/zh，由 lang 决定）；
    keypoints_prompt 恒为全中文结构化分段。LLM 失败抛 LLMError，输出非法抛 ValueError。
    """
    if lang not in IMAGE_LANGUAGES:
        raise ValueError(f"未知语言 {lang}（只支持 {'/'.join(IMAGE_LANGUAGES)}）")
    urls = list(image_data_urls) if image_data_urls is not None else (
        [image_data_url] if image_data_url else [])
    if not urls:
        raise ValueError("没有可反推的图片")
    if len(urls) > MAX_IMAGES:
        raise ValueError(f"图片最多 {MAX_IMAGES} 张（收到 {len(urls)} 张）")
    content: list[dict] = [{"type": "text", "text": _image_brief(lang, len(urls))}]
    content += [{"type": "image_url", "image_url": {"url": u}} for u in urls]
    messages = [{"role": "user", "content": content}]
    data = llm.chat_json(
        messages, config=config, model=model or None, schema=_SCHEMA, schema_name="prompt_card"
    )
    card = validate_card(data)
    card["kind"] = "image"
    return card
