"""从一段帖子原文（X 等）里提取可复用的生成提示词，出结构化卡片。

入口： ``charvar extract <文本文件>``（缺省读 stdin）。
不落 DB、不落 run —— 产物 JSON 直接 stdout，落盘归档由调用方自己重定向。

输入常带正文闲聊 / hashtag / 发布说明 / 生成参数说明，LLM 负责把提示词
原样剥离出来（raw_prompt，保留原文语言），再产出一份全中文结构化分段版
（keypoints_prompt，每行「标签：内容」，可直接当改写 LLM 的输入材料）。
输出 5 字段： title / tags / kind(image|video|other) / raw_prompt / keypoints_prompt。

LLM 链与其余环节一致（social_copy.py 同骨架）：config（settings_service.llm_overrides，
调用方传入）> env。值级清洗集中在 validate_card。
"""
from __future__ import annotations

from charvar import llm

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


def extract_card(*, text: str, signature: str = "remove", config: dict | None = None) -> dict:
    """提取并清洗卡片；LLM 失败抛 LLMError，输出非法抛 ValueError。

    signature：remove（删掉所有签名要求，缺省）/ keep（原样——raw_prompt 逐字规则
    只在此模式下完整成立）/ replace（签名统一换成 _SIGNATURE_NAME）；raw_prompt 与
    keypoints_prompt 两字段同受该模式控制。详见 _SIGNATURE_RULES 与 --signature 的 help。
    """
    if signature not in SIGNATURE_MODES:
        raise ValueError(f"未知签名模式 {signature}（只支持 {'/'.join(SIGNATURE_MODES)}）")
    messages = [{"role": "user", "content": _brief(str(text or "").strip(), signature)}]
    data = llm.chat_json(messages, config=config, schema=_SCHEMA, schema_name="prompt_card")
    return validate_card(data)
