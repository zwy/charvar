"""主体角色设定图提示词（四视图默认 / 六视图可选）：kp/raw 提示词 → 一张文生图设定板提示词。

入口 CLI：``charvar subject sheet <来源文件>``（缺省读 stdin）。
不落 DB、不落 runs 表 —— 默认 stdout 只输出提示词本身（可管道接 charvar image），
编辑说明（补全 / 去掉 / 待确认 / 警告）写 stderr；``--json`` 输出完整结构。

输入（自动识别）：
- ``charvar extract`` 的卡片 JSON：raw_prompt + keypoints_prompt 一起交给 LLM（kp 为主）；
- kp 提示词 / raw 提示词 / 任意一段角色描述文本。
可选输入：
- ``--image``：原图，垫给多模态 LLM 读角色外观（脸、发、肤色、服装、配饰以图为准），
  只作视觉事实，不进最终提示词；
- ``--subject``：主体档案（YAML 路径或已入库 id），作人设约束（补全与冲突时以档案为准）。

LLM 的编辑任务（一个结构化 JSON 调用）：保留身份/服装/画风事实，去掉场景、摆拍动作、
手持道具、镜头构图、氛围光影、签名水印；半身/近景提示词缺的下装、袜、鞋等按已有设定
协调补全；套进设定板版式（默认四视图：左侧放大正面半身像 + 右侧正面/侧面/背面三个全身；
可选六视图：两行三列，上排正面/侧面/背面三个全身 + 下排正面/侧面/背面三个半身像）。
补了 / 去掉 / 不确定的内容如实写进 filled / removed / assumptions（中文）。
"""
from __future__ import annotations

import base64
import json
import re
import tempfile
from pathlib import Path

from charvar import llm, reference_images
from charvar.models import SubjectProfile

# ---- 视图版式：四视图（默认）与六视图；三视图以后再在这里加条目 + 放开 VIEWS_SUPPORTED ----

VIEWS_SUPPORTED: tuple[int, ...] = (4, 6)

VIEW_LAYOUTS: dict[int, str] = {
    4: (
        "- 横版单页角色设定图：画面共 4 个角色描绘，不多不少，从左到右依次是"
        "① 左侧 1 个放大的正面半身像、② 正面全身像、③ 侧面全身像、④ 背面全身像；"
        "「正面半身像」与「正面全身像」是两个独立的描绘，两个都要画；"
        "侧面全身像只画 1 个、背面全身像只画 1 个，不重复、不多画；\n"
        "- 左侧放大正面半身像（约占画面宽度 1/3）：正面证件照式角度——头与身体都正对镜头、平视，头端正不偏转、不侧脸、"
        "不回头，双眼直视镜头；表情自然放松（不侧目、不抿嘴、不皱眉）；"
        "从头顶完整画到腰部，下沿在上衣下摆（腰线）附近裁切，"
        "露出双肩、胸部与腰部；下装（裙/裤）与腿完全不在画面内；脸部明显大于右侧全身人物的脸部；\n"
        "- 右侧 3 个全身像（约占画面宽度 2/3）横向并排、大小相同，从左到右唯一顺序："
        "正面全身像（正对镜头、双眼直视镜头、表情自然放松）→ 角色自身左侧朝向观众的 90° 侧面全身像"
        "（鼻尖朝画面左方，头与身体同步转向，不转头看镜头）→ 完整背面全身像"
        "（完全背对镜头，不回头、不露出正面五官）；\n"
        "- 右侧 3 个全身像从头顶到鞋底完整入镜（含手指与鞋跟），头顶与鞋底分别对齐；"
        "4 个描绘都是自然站姿，双臂自然垂在身体两侧、双手放松、双脚自然分开，"
        "不抬手、不碰脸或眼镜、不拿东西；\n"
        "- 4 个描绘是同一身份、同一五官比例、同一发型发色、同一体型、同一套服装"
        "（含全部补全配件与鞋履），仅景别与观察方向不同；\n"
        "- 描绘之间留白、轮廓分开、不重叠；纯白或浅灰无缝背景，均匀柔和的平光，无强烈阴影；\n"
        "- 画面中不出现文字、标注、分格线、边框、水印、签名、logo，不出现任何其他人物、道具或家具；\n"
        "- 配饰与不对称细节（发饰、耳饰、胸针、图案）跟随角色自身左右，侧面与背面不镜像、"
        "不强行转体摆到可见侧。"
    ),
    6: (
        "- 横版单页角色设定图（宽高比约 4:3）：画面按 2 行 × 3 列排成 6 格网格，每格大小相同、"
        "上下左右对齐、格间以窄缝分开；6 格共用同一整块纯白或浅灰无缝背景（与四视图一致）、"
        "统一的柔和平光；\n"
        "- 上排 3 格为全身像，从左到右唯一顺序：全身正面像（正对镜头、双眼直视镜头、表情自然放松）→ "
        "全身侧面像（角色自身左侧朝向观众，鼻尖朝画面左方，头与身体同步转向，不转头看镜头）→ "
        "全身背面像（完全背对镜头，不回头、不露出正面五官）；3 个全身从头顶到鞋底完整入镜"
        "（含手指与鞋跟），大小相同，头顶与鞋底分别对齐；\n"
        "- 下排 3 格为半身像，从左到右唯一顺序：正面半身像（正面证件照式角度——头与身体都正对镜头、平视，"
        "头端正不偏转、不侧脸、不回头，双眼直视镜头；表情自然放松（不侧目、不抿嘴、不皱眉））→ "
        "侧面半身像（与上排侧面同方向，鼻尖朝画面左方，头与身体同步转向，不转头看镜头）→ "
        "背面半身像（后脑与后背上部朝向镜头，不回头、不露出正面五官）；3 个半身像从头顶画到腰部，"
        "下沿在上衣下摆（腰线）附近裁切，露出双肩、胸部与腰部，下装（裙/裤）与腿完全不在画面内；"
        "同样大小、头顶对齐；\n"
        "- 6 个描绘是同一身份、同一五官比例、同一发型发色、同一体型、同一套服装"
        "（含全部补全配件与鞋履），仅景别与观察方向不同；正面半身像与上排正面全身像是两个独立描绘，"
        "上排 3 个与下排 3 个都要画，各画 1 个、不重复、不多画；\n"
        "- 6 个描绘都是自然站姿，双臂自然垂在身体两侧、双手放松、双脚自然分开，"
        "不抬手、不碰脸或眼镜、不拿东西；\n"
        "- 画面中不出现文字、标注、数字、分格标题、边框文字、水印、签名、logo，"
        "不出现任何其他人物、道具或家具；\n"
        "- 配饰与不对称细节（发饰、耳饰、胸针、图案）跟随角色自身左右，侧面与背面不镜像、"
        "不强行转体摆到可见侧。"
    ),
}

# 视图相关的 brief 文案（四视图/六视图各一套；加新视图时连同 VIEW_LAYOUTS 一起加）
VIEW_META: dict[int, dict[str, str]] = {
    4: {
        "arrangement": (
            "横版角色设定图，画面共 4 个角色描绘：左侧 1 个放大的正面半身像，"
            "右侧依次为正面、侧面、背面 3 个等大全身像"
        ),
        "wording_rule": (
            "不要写「四视图」「四个视图」「四个全身视图」这类容易被画成四个全身像、"
            "重复侧面或漏掉正面全身的说法；统一写「共 4 个角色描绘：1 个放大的正面半身像 + "
            "3 个全身像（正面、侧面、背面各 1 个）」"
        ),
        "guard": (
            "（正好 4 个描绘、半身像正面朝向镜头且只画到腰部、正面/侧面/背面各 1 个、"
            "无文字/其他人物/道具）"
        ),
        "detail_rule": (
            "半身像必须写明「正面证件照式角度：头与身体正面朝向镜头、平视、双眼直视镜头、头不偏转不侧脸」、"
            "「表情自然放松（不侧目、不抿嘴、不皱眉）」、下沿在腰部（上衣下摆）裁切、"
            "下装与腿不入画；正面全身像也写「正对镜头、双眼直视镜头、表情自然放松」；"
            "四个描绘都双臂自然垂下、不抬手、不碰脸和眼镜；"
            "并写明「正面全身像与左侧半身像是两个独立描绘，正面全身像不能省略」；"
        ),
    },
    6: {
        "arrangement": (
            "横版角色设定图（宽高比约 4:3，两行三列），画面共 6 个角色描绘："
            "上排依次为全身正面、全身侧面、全身背面 3 个等大全身像，"
            "下排依次为正面、侧面、背面 3 个等大半身像"
        ),
        "wording_rule": (
            "不要写「六视图」「六个视图」「六个全身像」这类容易被画成六个全身像或漏掉一排的说法；"
            "统一写「两行三列共 6 个描绘：上排 3 个全身像（正面、侧面、背面），"
            "下排 3 个半身像（正面、侧面、背面）」"
        ),
        "guard": (
            "（正好 6 个描绘、两行三列、上排 3 个全身 + 下排 3 个半身像、"
            "下排正面半身像正面朝向镜头且只画到腰部、无文字/其他人物/道具）"
        ),
        "detail_rule": (
            "下排正面半身像必须写明「正面证件照式角度：头与身体正面朝向镜头、平视、双眼直视镜头、"
            "头不偏转不侧脸」、「表情自然放松（不侧目、不抿嘴、不皱眉）」、"
            "下沿在腰部（上衣下摆）裁切、下装与腿不入画；"
            "上排正面全身像也写「正对镜头、双眼直视镜头、表情自然放松」；"
            "六个描绘都双臂自然垂下、不抬手、不碰脸和眼镜；"
            "并写明「上排 3 个全身与下排 3 个半身像都要画，各画 1 个、不重复、不多画」；"
        ),
    },
}

LANGUAGE_CHOICES: tuple[str, ...] = ("zh", "en", "any")

MAX_SOURCE_CHARS = 12000
MAX_PROMPT_CHARS = 4000
WARN_PROMPT_CHARS = 3200
MIN_PROMPT_CHARS = 60
MAX_IMAGES = 4
MAX_REQUIREMENT_CHARS = 2000
# 垫图给 LLM 视觉输入用的压缩规格（复用 reference_images 同一套逻辑）：
# 出图参考图的 1536/q88 对视觉模型没必要（实测一张 864×1536 154KB 的 webp 转完 181KB 反而更大）；
# 1024/q85 实测 80KB，服装/配饰/脸部细节仍清晰。
LLM_IMAGE_MAX_SIDE = 1024
LLM_IMAGE_QUALITY = 85

_CJK_RE = re.compile(r"[一-鿿]")
_IMAGE_REF_RE = re.compile(r"<\s*image\s*\d*\s*>|image\s*\d+|参考图", re.IGNORECASE)
_NEGATIVE_RE = re.compile(
    r"^\s*(negative\s*prompt|负向提示词|反向提示词|负面提示词|负向\s*prompt)\s*[:：]", re.IGNORECASE
)
_LABEL_PREFIX_RE = re.compile(r"^(prompt|提示词|设定图提示词|角色设定图提示词)\s*[:：]\s*", re.IGNORECASE)

# 拍摄/后期/画质词（软告警）：设定图里应去掉；画风类别词（摄影/动漫/插画等）不在此列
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
    "properties": {
        "prompt": {"type": "string"},
        "filled": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "part": {"type": "string"},
                    "detail": {"type": "string"},
                    "basis": {"type": "string"},
                },
                "required": ["part", "detail", "basis"],
                "additionalProperties": False,
            },
        },
        "removed": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "item": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["item", "reason"],
                "additionalProperties": False,
            },
        },
        "assumptions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["prompt", "filled", "removed", "assumptions"],
    "additionalProperties": False,
}


# ---------- 输入解析 ----------

def parse_source(raw_text: str) -> dict:
    """来源文本 → 材料字典。

    - 合法 JSON 对象的 extract 卡片（含 raw_prompt / keypoints_prompt）→
      ``{"title", "raw_prompt", "keypoints_prompt"}``；
    - 其他文本（kp / raw 提示词 / 任意描述）→ ``{"text": ...}``。
    空输入抛 ValueError。
    """
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("输入为空")
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if isinstance(data, dict) and (
            str(data.get("keypoints_prompt") or "").strip()
            or str(data.get("raw_prompt") or "").strip()
        ):
            return {
                "title": str(data.get("title") or "").strip(),
                "raw_prompt": str(data.get("raw_prompt") or "").strip(),
                "keypoints_prompt": str(data.get("keypoints_prompt") or "").strip(),
            }
    if len(text) > MAX_SOURCE_CHARS:
        text = text[:MAX_SOURCE_CHARS] + "\n…（已截断）"
    return {"text": text}


def _source_block(source: dict) -> str:
    parts: list[str] = []
    if source.get("title"):
        parts.append(f"【标题】{source['title']}")
    if source.get("keypoints_prompt"):
        parts.append(f"【结构化提示词 keypoints_prompt】\n{source['keypoints_prompt']}")
    if source.get("raw_prompt"):
        parts.append(f"【原始提示词 raw_prompt】\n{source['raw_prompt']}")
    if source.get("text"):
        parts.append(f"【原提示词】\n{source['text']}")
    if not parts:
        raise ValueError("没有可用的来源提示词")
    return "\n\n".join(parts)


def image_data_url(path: Path) -> str:
    """原图 → data URL（走 reference_images 同一套预处理：长边 1024 / JPEG q85）。"""
    with tempfile.TemporaryDirectory(prefix="charvar-sheet-") as tmp:
        prepared = reference_images.prepare_reference(
            Path(path),
            Path(tmp) / "ref.jpg",
            max_side=LLM_IMAGE_MAX_SIDE,
            quality=LLM_IMAGE_QUALITY,
        )
        data = prepared.read_bytes()
    return "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")


# ---------- 提示词构建 ----------

def _language_rule(lang: str) -> str:
    if lang == "zh":
        return "成稿用中文（服装/画风专有名词可保留原文写法），不写英文整句"
    if lang == "en":
        return "成稿用英文（可多句自然衔接），不出现中文句子"
    return "成稿语言跟随原提示词（原提示词中文就写中文，英文就写英文）"


def _brief(
    source: dict,
    *,
    views: int,
    lang: str,
    has_images: bool,
    profile_text: str = "",
    requirement: str = "",
) -> str:
    layout = VIEW_LAYOUTS[views]
    meta = VIEW_META[views]
    parts: list[str] = [
        "你是角色设定图的提示词编辑。把给你的原提示词（可能是一张带场景的成图提示词，"
        "例如半身人像、带手持物的摆拍图）改写成一张可直接提交给文生图模型的"
        f"【主体角色设定图（{views} 视图）】提示词。\n",
    ]
    if requirement.strip():
        parts.append(
            "【用户补充要求】（最高优先级：必须逐条落实。与其他材料或编辑规则冲突时以本要求为准，"
            "并在 assumptions 里说明覆盖了哪条；用户指定保留/添加的道具、衣物、鞋履、画风，"
            "即使原本属于要去掉或不允许的内容，也按用户要求执行）\n"
            f"{requirement.strip()}"
        )
    if profile_text:
        parts.append(
            "【角色档案】（人设约束，权威；style_lock/identity_lock/outfit_lock/body_lock "
            f"是画风/身份/服装/体型的硬事实）\n{profile_text}"
        )
    parts.append(_source_block(source))
    if has_images:
        parts.append(
            "【原图】附带的图片是原提示词对应的成图（可能带场景、摆拍姿势，或被裁成半身/近景）。"
            "原图是角色外观的视觉事实来源：脸型五官、发型发色、肤色妆容、体态、"
            "服装款式与配色材质、配饰位置以原图为准；文字与原图冲突时按优先级取"
            "（用户补充要求 > 角色档案 > 原图 > 原提示词）并在 assumptions 里说明；"
            "原图里被裁掉、被遮挡或看不清的部位（如半身图的下半身）照样按下面的补全规则处理。"
            "不要照搬原图的场景、姿势、构图、光影与道具。"
        )
    parts.append(
        "【编辑规则】\n"
        "1. 保留并写清角色本身：年龄气质、脸型五官、肤色、妆容、发型发色、体态；服装全套"
        "（每件单品的款式、配色、面料、层次、穿着位置，鞋袜与配饰）；画风与画面质感"
        "（真人摄影/动漫/插画，写实度、皮肤与发丝质感等）。原提示词里写明的身份和服装事实"
        "不得改变、不得删减。\n"
        "   与角色人设/身份相关的配饰与装备（墨镜、头盔、面具、护目镜、帽子、头饰、耳饰、项链、"
        "眼镜、手套、腰带、丝袜等）一律保留，写清款式、材质、佩戴位置，不因设定图要露脸而自行摘掉。\n"
        "2. 去掉不属于角色本身的内容：场景与环境、摆拍动作姿势（坐、躺、倚靠、交叉腿、抬手、"
        "扶眼镜、碰脸、撩发等）、"
        "手持物与道具（手机、咖啡杯、包、书、笔、伞等）、镜头与构图（景别、机位、焦段、角度、"
        "画幅比例、景深）、氛围光影（时间、天气、灯光氛围）、签名/水印/文字/logo。"
        "设定图统一改为：自然站姿、双臂自然垂下、双手放松，中性纯色背景、均匀平光。"
        "服装穿着状态：服装一律正常、完整、穿好——不允许外套滑落/半脱/挂在胳膊上、衣服抱在手里、"
        "衣摆裙摆撩起掀起、解开/褪下、叼着衣物配饰这类写真式穿法；本来就是款式设计的"
        "（披肩、开衫敞开穿、露肩/挂脖设计）不算滑落，按设计保留，拿不准时按正常穿好写。"
        "配饰与装备同样戴好（墨镜戴上而不是拿在手里）。抱在手里或搭在手臂上的衣物："
        "属于原穿搭一部分的改为正常穿在身上；纯道具则去掉并记入 removed。"
        "穿戴/佩挂在身上的一律保留（含斜挎包、背包）；手持、抱着、倚靠放置的去掉"
        "（用户补充要求指定的除外）。\n"
        "3. 画风与画面质量：画风按优先级取——用户补充要求指定的画风 > 角色档案 style_lock > "
        "原图所见 > 原提示词；成稿必须带一句明确的画风与质感描述（写实度、笔触/渲染质感），"
        "全图统一，不混搭、不漂移；原提示词没写画风且没给图时，按文字用简洁中性画风并在 "
        "assumptions 里说明。去掉拍摄后期与画质词：滤镜、CCD、胶片滤镜、复古滤镜、Lomo、美颜、"
        "磨皮、低画质、低清、压缩、噪点、颗粒、模糊、HDR、调色；保留画风类别词"
        "（真人摄影、胶片摄影、动漫、插画、3D、水彩等）。\n"
        "4. 补全缺失（核心任务）：原提示词没写到或被裁掉的内容要补全，使全身角色成立——"
        "最常见的是半身/近景提示词缺下装（裙/裤）、袜子、鞋子、外套，或只写「美女」而缺"
        "具体发型/年龄/气质。补全必须与已有设定协调：沿用原有配色与主题意象、同一时代与风格、"
        "同一材质与精致度，自然融入，不引入与已有服装冲突的元素；补全是合理提案，不是新增设定。"
        "补全不得改变原服装类别、风格与暴露度（泳装还是泳装、内衣还是内衣，不擅自加外搭/长裤/"
        "多余遮挡，也不把日常装改成暴露装）。鞋袜按场景补：\n"
        "   - 泳装 / 比基尼 / 泳装秀 / 海滩：赤足，不补鞋袜（原设定已有鞋除外）；\n"
        "   - 内衣 / 内衣秀 / 睡衣 / 居家服 / 浴袍：赤足（或原设定已有拖鞋），不补鞋袜、不加外搭；\n"
        "   - 原设定明确赤足 / 裸足 / barefoot：保持赤足，不补任何鞋袜；\n"
        "   - 其他日常 / 正装 / 校园 / 和风 / 奇幻 / 运动：正常补全套，鞋袜与服装同风格同配色"
        "（通勤高跟/乐福鞋、校园玛丽珍、和风木屐、奇幻长靴、运动鞋；丝袜/短袜/足袋按风格）；\n"
        "   拿不准的补全写进 assumptions；不确定时宁简勿繁，不加明显不属于体系的配饰。\n"
        "5. 优先级与权威：用户补充要求（若给了）> 角色档案 > 原图 > 原提示词。角色档案是权威"
        "（style_lock/identity_lock/outfit_lock/body_lock），与原提示词或原图冲突时以档案为准；"
        "档案未覆盖的部分按原图、原提示词与上述规则处理；不得改写或删减档案已有的锁定设定。"
        "任何冲突都按上述优先级执行，并在 assumptions 里记一句。\n"
        f"6. 设定图版式（必须逐条落实，描绘数量与排布顺序不得改）：\n{layout}\n"
        "7. 成稿要求：\n"
        "   - prompt 字段是一段可直接提交给文生图模型的完整提示词，自含全部信息；\n"
        "   - 版式前置与收束（实测图像模型对首尾最敏感）：第一句先交代设定图类型与版式"
        f"（{meta['arrangement']}），接着写角色外观与服装，结尾再用一两句重申版式护栏"
        f"{meta['guard']}；\n"
        f"   - 用词：{meta['wording_rule']}；\n"
        f"   - {meta['detail_rule']}\n"
        "   - 不分小节标题、不用花括号占位符、不出现「参考图」或 <image1> 之类引用"
        "（成稿是纯文生图，生成时没有参考图）；\n"
        "   - 不写 Negative Prompt / 负向提示词 段落，必要的禁令写成自然句"
        "（如「画面中不出现文字、水印或 logo」）；\n"
        "   - 不提及「原提示词」「原图」，直接描述最终画面；\n"
        f"   - 语言：{_language_rule(lang)}；\n"
        f"   - 建议长度 450–900 个汉字或 300–550 个英文词（服饰细节要写清，不要复述无关细节），硬上限 {MAX_PROMPT_CHARS} 字符。\n"
        "8. 另外用 JSON 报告编辑动作（中文、简短）：\n"
        "   - filled：补全了哪些部位/设定，每条 {\"part\": \"如 下装\", \"detail\": \"补了什么\", "
        "\"basis\": \"补全依据，如 与上衣同色系缎面短裙，延续礼服质感\"}，basis 必填；\n"
        "   - removed：去掉了哪些内容，每条 {\"item\": \"如 手机\", \"reason\": \"为什么去掉\"}；\n"
        "   - 用户补充要求的每处改动都逐条记入 filled（basis 写「用户要求：…」）或 removed；"
        "无法同时满足或冲突的写进 assumptions；\n"
        "   - assumptions：哪些是不确定的提案（没有就空数组 []）。\n"
        '只输出 JSON：{"prompt": "…", "filled": [], "removed": [], "assumptions": []}'
    )
    return "\n\n".join(parts)


def build_messages(
    source: dict,
    *,
    views: int = 4,
    lang: str = "any",
    image_data_urls: list[str] | None = None,
    profile: SubjectProfile | None = None,
    requirement: str = "",
) -> list[dict]:
    """组装 LLM messages（单条 user：文本 + 可选多张原图 image_url）。"""
    if views not in VIEW_LAYOUTS:
        supported = "/".join(str(v) for v in VIEWS_SUPPORTED)
        raise ValueError(f"views={views} 暂不支持（目前只实现 {supported} 视图设定图）")
    if lang not in LANGUAGE_CHOICES:
        raise ValueError(f"未知语言选项：{lang}（支持 {'/'.join(LANGUAGE_CHOICES)}）")
    urls = list(image_data_urls or [])
    if len(urls) > MAX_IMAGES:
        raise ValueError(f"原图最多 {MAX_IMAGES} 张（收到 {len(urls)}）")
    profile_text = (
        json.dumps(profile.model_dump(), ensure_ascii=False, indent=1) if profile is not None else ""
    )
    req = str(requirement or "").strip()
    if len(req) > MAX_REQUIREMENT_CHARS:
        req = req[:MAX_REQUIREMENT_CHARS] + "\n…（已截断）"
    text = _brief(
        source,
        views=views,
        lang=lang,
        has_images=bool(urls),
        profile_text=profile_text,
        requirement=req,
    )
    content: list[dict] = [{"type": "text", "text": text}]
    for url in urls:
        content.append({"type": "image_url", "image_url": {"url": url}})
    return [{"role": "user", "content": content}]


# ---------- 结果清洗与校验 ----------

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


def _as_list(value) -> list:
    return value if isinstance(value, list) else []


def _normalize_filled(value) -> list[dict]:
    items: list[dict] = []
    for raw in _as_list(value):
        if isinstance(raw, dict):
            part = str(raw.get("part") or "").strip()
            detail = str(raw.get("detail") or "").strip()
            basis = str(raw.get("basis") or "").strip()
            if part or detail:
                items.append({"part": part, "detail": detail, "basis": basis})
        elif str(raw).strip():
            items.append({"part": "", "detail": str(raw).strip(), "basis": ""})
    return items


def _normalize_removed(value) -> list[dict]:
    items: list[dict] = []
    for raw in _as_list(value):
        if isinstance(raw, dict):
            item = str(raw.get("item") or "").strip()
            reason = str(raw.get("reason") or "").strip()
            if item or reason:
                items.append({"item": item, "reason": reason})
        elif str(raw).strip():
            items.append({"item": str(raw).strip(), "reason": ""})
    return items


def quality_warnings(prompt: str, *, views: int = 4, lang: str = "any") -> list[str]:
    """软校验：版式关键词 / 长度 / 语言，只告警不阻断。"""
    warnings: list[str] = []
    low = prompt.lower()
    if views in (4, 6):
        bust_desc = "左侧放大正面半身像" if views == 4 else "下排正面半身像"
        if not any(k in low for k in ("半身", "bust", "half-body", "half body", "upper body", "upper-body")):
            warnings.append(f"未见「半身像」描述（{views} 视图版式要求{bust_desc}）")
        elif not (
            re.search(r"正面[^，。；]{0,8}半身|半身[^，。；]{0,8}正面", prompt)
            or re.search(r"front[.,;\s-]{0,4}(bust|half[- ]?body|upper[- ]?body)|(bust|half[- ]?body|upper[- ]?body)[^.]{0,24}front", low)
        ):
            warnings.append("半身像未写明「正面朝向镜头」（半身像必须是正面，不偏头不侧脸）")
        if views == 4 and ("四视图" in prompt or "四个视图" in prompt):
            warnings.append(
                "成稿用了「四视图/四个视图」措辞：容易被画成四个全身像或重复侧面；"
                "建议写「共 4 个角色描绘：1 个放大正面半身像 + 3 个全身像（正面、侧面、背面各 1 个）」"
            )
        if views == 6 and ("六视图" in prompt or "六个视图" in prompt):
            warnings.append(
                "成稿用了「六视图/六个视图」措辞：容易被画成六个全身像或漏掉一排；"
                "建议写「两行三列共 6 个描绘：上排 3 个全身像 + 下排 3 个半身像」"
            )
        checks = (
            ("正面", ("正面",) , r"\bfront\b"),
            ("侧面", ("侧面", "侧身"), r"\b(side|profile)\b"),
            ("背面", ("背面", "背部", "背对", "后脑"), r"\b(back|rear|from behind)\b"),
        )
        missing = [
            label
            for label, zh_keys, en_re in checks
            if not (any(k in prompt for k in zh_keys) or re.search(en_re, low))
        ]
        if missing:
            where = "右侧三个全身：正面、侧面、背面" if views == 4 else "上排三个全身与下排三个半身像：正面、侧面、背面"
            warnings.append(
                "未见「" + "/".join(missing) + "」视图关键词"
                f"（{views} 视图版式要求{where}）"
            )
        if views == 6 and not (
            any(k in low for k in ("两行", "2 行", "2行", "三列", "3 列", "3列", "六格", "6 格", "6格", "6 个", "6个", "六个"))
            or re.search(r"(two rows|three columns|2\s*[x×]\s*3|3\s*[x×]\s*2|six views)", low)
        ):
            warnings.append(
                "未见「两行三列 / 6 个描绘」版式关键词（六视图版式要求 2 行 × 3 列共 6 格）"
            )
    if len(prompt) > WARN_PROMPT_CHARS:
        warnings.append(
            f"提示词 {len(prompt)} 字符，偏长（建议 ≤ {WARN_PROMPT_CHARS}，过长容易稀释版式要求）"
        )
    filter_hits = [label for label, pattern in _FILTER_TERMS if re.search(pattern, low, re.IGNORECASE)]
    if filter_hits:
        warnings.append(
            "成稿出现拍摄/后期/画质词（" + "、".join(filter_hits) + "）：设定图应去掉"
            "（画风类别词如真人摄影/动漫/插画可保留）"
        )
    if lang == "zh" and not _CJK_RE.search(prompt):
        warnings.append("--lang zh 但成稿里没有中文")
    if lang == "en" and _CJK_RE.search(prompt):
        warnings.append("--lang en 但成稿里出现中文")
    return warnings


def validate_result(
    data: dict, *, views: int = 4, lang: str = "any", requirement: str = ""
) -> dict:
    """清洗 LLM 返回；prompt 不合格抛 ValueError。"""
    data = data if isinstance(data, dict) else {}
    prompt, clean_notes = clean_prompt(data.get("prompt") or "")
    if not prompt:
        raise ValueError("LLM 未返回提示词（prompt 为空）")
    if len(prompt) < MIN_PROMPT_CHARS:
        raise ValueError(f"提示词过短（{len(prompt)} 字符，至少 {MIN_PROMPT_CHARS}）")
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ValueError(f"提示词过长（{len(prompt)} 字符，上限 {MAX_PROMPT_CHARS}）")
    if _IMAGE_REF_RE.search(prompt):
        raise ValueError(
            "成稿里出现 <imageN> / 参考图 引用：设定图提示词是纯文生图，不得依赖参考图"
        )
    req = str(requirement or "").strip()
    filled = _normalize_filled(data.get("filled"))
    removed = _normalize_removed(data.get("removed"))
    assumptions = [str(x).strip() for x in _as_list(data.get("assumptions")) if str(x).strip()]
    warnings = quality_warnings(prompt, views=views, lang=lang) + clean_notes
    missing_basis = sum(
        1 for item in filled if (item["part"] or item["detail"]) and not item["basis"]
    )
    if missing_basis:
        warnings.append(f"filled 有 {missing_basis} 条缺 basis（补全依据）")
    if req and not filled and not removed and not assumptions:
        warnings.append("给出了用户补充要求，但 filled/removed/assumptions 均为空：请确认要求是否已落实")
    return {
        "prompt": prompt,
        "filled": filled,
        "removed": removed,
        "assumptions": assumptions,
        "warnings": warnings,
        "requirement": req,
    }


# ---------- 编排 ----------

def generate_sheet_prompt(
    *,
    source: dict,
    views: int = 4,
    lang: str = "any",
    image_data_urls: list[str] | None = None,
    profile: SubjectProfile | None = None,
    requirement: str = "",
    model: str | None = None,
    config: dict | None = None,
) -> dict:
    """kp/raw 来源（+可选原图/主体档案/用户补充要求）→ 设定图提示词（四/六视图）与编辑报告。

    requirement：用户补充要求（非必填，最高优先级，可覆盖其他材料与编辑规则）。
    LLM 失败抛 llm.LLMError；输出不合格抛 ValueError。无随机源（起草性质调用）。
    """
    messages = build_messages(
        source,
        views=views,
        lang=lang,
        image_data_urls=image_data_urls,
        profile=profile,
        requirement=requirement,
    )
    data = llm.chat_json(
        messages,
        config=config,
        model=model or None,
        schema=_SCHEMA,
        schema_name="subject_sheet_prompt",
    )
    result = validate_result(data, views=views, lang=lang, requirement=requirement)
    result.update({"views": views, "language": lang, "image_used": bool(image_data_urls)})
    return result


def format_notes(result: dict) -> str:
    """编辑说明（stderr 用，中文多行文本）。"""
    head = f"已生成 {result.get('views', 4)} 视图设定图提示词（{len(result.get('prompt') or '')} 字符"
    head += "·已垫原图" if result.get("image_used") else ""
    head += "·含用户补充要求" if result.get("requirement") else ""
    head += "）"
    lines = [head]
    if result.get("requirement"):
        lines.append(f"用户要求：{result['requirement']}")
    if result.get("filled"):
        lines.append("补全：")
        for item in result["filled"]:
            label = item.get("part") or "补全"
            line = f"  - {label}：{item.get('detail') or ''}"
            if item.get("basis"):
                line += f"（依据：{item['basis']}）"
            lines.append(line)
    if result.get("removed"):
        lines.append("去掉：")
        for item in result["removed"]:
            reason = item.get("reason") or ""
            lines.append(f"  - {item.get('item') or ''}" + (f"：{reason}" if reason else ""))
    if result.get("assumptions"):
        lines.append("待确认：")
        for item in result["assumptions"]:
            lines.append(f"  - {item}")
    if result.get("warnings"):
        lines.append("警告：")
        for item in result["warnings"]:
            lines.append(f"  - {item}")
    return "\n".join(lines)
