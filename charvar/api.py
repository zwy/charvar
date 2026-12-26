"""HTTP API（设计文档 §7.2，默认 127.0.0.1:8710）。

build_app() 返回 FastAPI 应用：业务路由 + 可选静态管理页。
web/app.py 负责启动（uvicorn），与其他本机工具栈一致。
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from contextlib import closing

import httpx
from fastapi import FastAPI, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from charvar import __version__, assets, llm, paths, settings_service, storage, subject_images
from charvar import adhoc as adhoc_service
from charvar import adhoc_compose as adhoc_compose_service
from charvar import adhoc_upscale as adhoc_upscale_service
from charvar import adhoc_video as adhoc_video_service
from charvar import adhoc_tts as adhoc_tts_service
from charvar import adhoc_music as adhoc_music_service
from charvar import adhoc_gif as adhoc_gif_service
from charvar import knowledge as knowledge_service
from charvar import dreamina_image
from charvar import dreamina_video
from charvar import openrouter_image
from charvar import openrouter_music
from charvar import openrouter_tts
from charvar import openrouter_video
from charvar import social_copy
from charvar import costumes as costumes_service
from charvar import faces as faces_service
from charvar import poses as poses_service
from charvar import reference_images
from charvar.assets import ensure_thumb, resolve_run_asset, sheet_path, thumb_path

from charvar.composer import expand_matrix, generate as compose_generate
from charvar.exporters import captions as captions_exporter
from charvar.exporters import comfyui as comfyui_exporter
from charvar.exporters import jsonl as jsonl_exporter
from charvar.exporters import txt as txt_exporter
from charvar.llm_compose import generate_llm
from charvar.llm_prompts import DRAFT_SCHEMA, draft_subject_image_prompt_messages
from charvar.models import GenerateRequest, GenerateResult, PromptItem, ReferenceSpec, SubjectProfile
from charvar.preset_loader import (
    ListPreset,
    MatrixPreset,
    PresetError,
    load,
    load_file,
    list_presets,
)
from charvar import sticker_policy
from charvar import outfit as outfit_service
from charvar import hairstyle as hairstyle_service
from charvar import overlay as overlay_service
from charvar import recipes as recipes_service
from charvar import video as video_service

EXPORT_FORMATS = ("txt", "jsonl", "captions_zip", "captions")

_TEMPLATE_MAX_BYTES = 200_000

# OpenRouter 批量生图的并发路数。实测单张 1K 约 14s、4K 约 45s；
# 30 条 4 路并发约 2 分钟（1K），比串行（8 分钟）可接受。
_OPENROUTER_CONCURRENCY = 4

# 页面路由表（真多页）：路由 → static 下的 html 文件名。
# 页面统一挂 /ui/ 前缀 —— 根路径已被 API 占用（/subjects /runs /settings /tts /adhoc /
# /poses /costumes /recipes 都是数据接口），改 API 前缀要动后端生成 URL 与 CLI 兼容，不做。
# / 与 /ui/gen 都是预设页。与 web/static/nav.js 的 NAV_PAGES 同源约定 —— 加/改页面时三处同步。
_PAGE_ROUTES = {
    "/": "gen.html",
    "/ui/gen": "gen.html",
    "/ui/adhoc": "adhoc.html",
    "/ui/video": "video.html",
    "/ui/upscale": "upscale.html",
    "/ui/tts": "tts.html",
    "/ui/music": "music.html",
    "/ui/gif": "gif.html",
    "/ui/recipes": "recipes.html",
    "/ui/subjects": "subjects.html",
    "/ui/poses": "poses.html",
    "/ui/costumes": "costumes.html",
    "/ui/faces": "faces.html",
    "/ui/runs": "runs.html",
    "/ui/knowledge": "knowledge.html",
    "/ui/settings": "settings.html",
}

# 即梦批量生图的并发路数。单张 2K 约 60s（即梦侧排队 + 生成），
# 2 路并发 30 条约 15 分钟；每张消耗即梦积分/权益，保守开 2（env 可调）。
_DREAMINA_CONCURRENCY = max(1, int(os.environ.get("DREAMINA_CONCURRENCY") or 2))


class PoseActionUpdate(BaseModel):
    """动作描述写入（PUT /poses/{pose_id}/action）：action_text 空串 = 清掉条目；angle 缺省正面。"""

    angle: str = ""
    action_text: str = ""


class PoseAspectUpdate(BaseModel):
    """默认画幅写入（PUT /poses/{source}/{pose_id}/aspect）：空串 = 清掉；仅自建库。"""

    aspect: str = ""


class CostumePromptTextUpdate(BaseModel):
    """服饰文本层写入（PUT /costumes/{source}/{item}/prompt-text）：text 空串 = 清掉。"""

    text: str = ""


class CostumeKeywordsUpdate(BaseModel):
    """自建条目关键词写入（PUT …/keywords）：站点条目拒绝。"""

    keywords: str = ""


class CostumeRefPromptUpdate(BaseModel):
    """平铺制图提示词写入（PUT /costumes/{source}/{item}/ref-prompt）。"""

    ref_prompt: str = ""


class CostumePolicyUpdate(BaseModel):
    """条目换装策略写入（PUT /costumes/{source}/{item}/subject-policy）：clothing/accessories。"""

    clothing: str = ""
    accessories: str = ""


class CostumeRegenerateRequest(BaseModel):
    """参考图重生成（POST /costumes/{source}/{item}/regenerate）：seed 缺省 = 条目固定种子。"""

    seed: int | None = None


class ComfyQueueRequest(BaseModel):
    workload: str | None = Field(
        default=None,
        description="workflows 目录里的 workflow 名称；缺省时按参考图自动选（有→图片编辑，无→文生图）",
    )
    negative_prompt: str | None = None
    wait: bool = False
    comfy_url: str | None = None
    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    resolution: Literal["1k", "2k"] | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)
    reference_kinds: list[str] = Field(default_factory=list, description="主体图参考（兼容旧调用），按序注入 image/image2/…")
    references: list[ReferenceSpec] = Field(default_factory=list, description="参考图（adhoc 式来源 + role 分工）；给了它就不看 reference_kinds")


class OpenRouterQueueRequest(BaseModel):
    """推送 OpenRouter 在线生图（与 ComfyUI 入队同一套语义）。

    画幅换算成显式像素（``size``）——``size`` 是 OpenRouter 层的通用参数，
    比各模型自己的 ``aspect_ratio`` 枚举更可靠（枚举不含 charvar 支持的 21:9）。
    ``resolution`` / ``quality`` 只在模型清单声明支持时才真正生效。
    """

    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    resolution: str | None = Field(default=None, description="charvar 档位（1k/2k）或模型声明枚举值（1K/1.5K/2K/4K…）；空 = 用设置页/env 的模式默认")
    reference_kinds: list[str] = Field(default_factory=list, description="主体图参考（兼容旧调用），按序对应提示词里的 the first/second… reference image")
    references: list[ReferenceSpec] = Field(default_factory=list, description="参考图（adhoc 式来源 + role 分工）；给了它就不看 reference_kinds")
    model: str | None = Field(default=None, description="覆盖默认模型（按模式取设置页/OP_IMAGE_T2I_MODEL、OP_IMAGE_I2I_MODEL）")
    seed: int | None = Field(default=None, description="覆盖种子；缺省用条目自带的稳定子种子")
    quality: str | None = Field(default=None, description="质量档；只在模型清单声明 quality 时生效，空 = 用模式默认")
    background: str = Field(default="", description="背景处理 auto/transparent/opaque；空或 auto = 不发送；模型清单声明才生效")
    output_format: str = Field(default="", description="输出格式 png/jpeg/webp/gif/svg；空 = 不发送；transparent 自动挑 png/webp")


class RunRegenerateRequest(BaseModel):
    """单条重新生成（图片墙卡片按钮）：同一 prompt、原出图设置，只换采样种子。"""

    item_index: int
    # None = 沿用原 run.seed（等价重推）；前端点按钮时传随机新种子（0–100000）
    seed: int | None = None
    comfy_url: str | None = None
    wait: bool = True


class SyncOutputsRequest(BaseModel):
    build_sheets: bool = True


class ContactSheetRequest(BaseModel):
    mode: Literal["contact", "face"] = "contact"


class VideoRenderRequest(BaseModel):
    preset: str = "q21_turnaround"
    # None/"" = 用预设内置音乐；"none" = 本次不加；其余 = presets/video/music/ 文件名
    music: str | None = None


class OverlayApplyRequest(BaseModel):
    """贴字后处理（presets/overlays/ 预设，PIL 渲染，不改原图）。"""
    overlay: str
    text_from: Literal["outfit_label", "pose_tag", "variant_id", "fixed"] = "outfit_label"
    fixed: str | None = None           # text_from=fixed 的固定文本
    items: list[int] | None = None     # 缺省 = 全部成品图条目


class RecipeRunRequest(BaseModel):
    seed: int | None = None            # 缺省 = 配方级 seed
    gen: recipes_service.GenParams | None = None  # 运行级生成参数（生图/生视频各一组；空 = 跟随默认链）


class SubjectImageGenerateRequest(BaseModel):
    prompt: str | None = None
    seed: int = 0
    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    resolution: Literal["1k", "2k"] | None = None
    comfy_url: str | None = None
    wait: bool = True


class SubjectImageOpenRouterRequest(BaseModel):
    """档案图片走 OpenRouter 出图（与 ComfyUI 通路同语义）。"""

    prompt: str | None = None
    seed: int = 0
    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    # charvar 档位（1k/2k）或模型声明枚举值（1K/4K…）；空 = 用设置页/env 的模式默认
    resolution: str | None = None
    model: str | None = None
    quality: str | None = None


class SubjectImageDreaminaRequest(BaseModel):
    """档案图片走即梦（dreamina CLI）出图（与 OpenRouter 通路同语义）。

    即梦不区分文生图/图片编辑配置组（带参考图自动走 i2i）；
    不暴露 seed（仅存档）；画幅用 --ratio。
    """

    prompt: str | None = None
    seed: int = 0
    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    resolution: str | None = Field(default=None, description="1K/1.5K/2K/4K 按模型档位；空 = 设置页/env（DREAMINA_IMAGE_RESOLUTION）默认")
    model: str | None = Field(default=None, description="即梦画布模型 id；空 = 设置页/env（DREAMINA_IMAGE_MODEL）默认 seedream_4.7")


class DreaminaQueueRequest(BaseModel):
    """推送即梦在线生图（与 OpenRouter 入队同一套语义）。

    即梦不区分 t2i/i2i 配置组：带参考图走 i2i、不带走 t2i，
    配置共用一组（设置页「即梦 Dreamina 生图」/ env DREAMINA_IMAGE_*）。
    画幅用 --ratio（charvar 10 档（即梦按模型原生枚举另拦））；不暴露 seed。
    """

    aspect_ratio: Literal["auto","1:1","3:4","4:5","16:9","4:3","9:16","9:20","2:3","3:2","21:9"] | None = None
    resolution: str | None = Field(default=None, description="1K/1.5K/2K/4K 按模型档位；空 = 用设置页/env 默认")
    reference_kinds: list[str] = Field(default_factory=list, description="主体图参考（兼容旧调用）：带 = i2i，不带 = t2i")
    references: list[ReferenceSpec] = Field(default_factory=list, description="参考图（adhoc 式来源 + role 分工）；给了它就不看 reference_kinds")
    model: str | None = Field(default=None, description="即梦画布模型 id；空 = 设置页/env（DREAMINA_IMAGE_MODEL）默认 seedream_4.7")
    seed: int | None = Field(default=None, description="仅存档；即梦不暴露 seed")


class SubjectImageBatchRequest(BaseModel):
    kinds: list[str]
    seed: int = 0
    comfy_url: str | None = None
    wait: bool = True


class SubjectPromptPutRequest(BaseModel):
    prompt: str = ""


class TemplatePutRequest(BaseModel):
    template_md: str


class Message(BaseModel):
    detail: str


class AdhocReferenceSpec(ReferenceSpec):
    """一张参考图的来源：上传暂存（staged_id）、主体档案（subject_id + kind）

    或 图片页「最近生成」的原图（run_id，服务端从该 run 的 original/
    目录定文件名 —— 不接受任意路径）。
    顺序即提示词里 ``<image1>`` / ``<image2>`` 的顺序。
    """


# 参考图在提示词里的分工（role）：与主体档案的图片槽位同名，
# 决定 LLM 改写的锚定句里这张图管哪一摊；pose = 姿势库人偶线稿（只锚姿势构图）；
# face = 人脸库虚构人物参考图（锚脸部身份 / styling 锚整体造型）；
# costume = 服饰库服装参考图（只锚服装与整套配件）；
# 其余缺省按 front 处理，pose/face/costume 来源缺省各按 pose/face/costume 处理。
REFERENCE_ROLES = ("character_sheet", "headshot", "portrait", "front", "side", "behind", "pose", "face", "costume")
DEFAULT_REFERENCE_ROLE = "front"


def _reference_paths_from_specs(
    specs: list[ReferenceSpec],
    db_path=None,
) -> tuple[list[Path], list[str], list[str]]:
    """参考图规格 → (本地文件路径, role 列表, 暂存 id 列表)。

    六种来源与 图片页同源：上传暂存（staged_id）、主体档案槽位
    （subject_id + kind）、最近生成的原图（run_id；adhoc run 取唯一原图，
    charvar run 按 index 取第几张）、姿势库（pose_id + angle —— 灰人偶线稿，
    role 固定 pose）、人脸库（face_id —— AI 架构人物，role 固定 face）、
    服饰库（costume_id + source —— 服装参考图，role 固定 costume）。
    role 缺省 front（pose/face/costume 来源各按 pose/face/costume）。
    不接受任意路径 —— 那是把文件读权限开给了浏览器。
    """
    paths: list[Path] = []
    roles: list[str] = []
    staged_ids: list[str] = []
    for spec in specs:
        default_role = DEFAULT_REFERENCE_ROLE
        if spec.pose_id:
            default_role = "pose"
        elif spec.face_id:
            default_role = "face"
        elif spec.costume_id:
            default_role = "costume"
        role = (spec.role or "").strip() or default_role
        if role not in REFERENCE_ROLES:
            raise HTTPException(
                400, f"参考图分工不合法：{role}（支持 {' / '.join(REFERENCE_ROLES)}）"
            )
        if spec.staged_id:
            try:
                paths.append(adhoc_service.staged_reference(spec.staged_id))
            except adhoc_service.AdhocError as exc:
                raise HTTPException(400, str(exc)) from exc
            staged_ids.append(spec.staged_id)
        elif spec.subject_id and spec.kind:
            if spec.kind not in subject_images.IMAGE_KINDS:
                raise HTTPException(
                    400, f"未知图片类型：{spec.kind}（支持 {'/'.join(subject_images.IMAGE_KINDS)}）"
                )
            local = subject_images.find_reference_file(spec.subject_id, spec.kind)
            if local is None:
                raise HTTPException(
                    400, f"参考图不存在：{spec.subject_id} / {spec.kind}（请先在主体档案里生成或上传）"
                )
            # 走预处理过的压缩版（长边 1536 / JPEG q88），与 ComfyUI 上传同一份
            subject_dir = subject_images.subject_dir(spec.subject_id)
            paths.append(reference_images.prepared_reference(local, subject_dir, spec.kind))
        elif spec.run_id:
            paths.append(_run_reference_file(spec.run_id, spec.index))
        elif spec.pose_id:
            try:
                paths.append(
                    poses_service.prepared_reference_file(
                        spec.pose_id, spec.angle, db_path, source=spec.pose_source()
                    )
                )
            except poses_service.PoseError as exc:
                raise HTTPException(400, str(exc)) from exc
        elif spec.face_id:
            try:
                paths.append(
                    faces_service.prepared_reference_file(
                        spec.face_id, db_path, source=spec.face_source()
                    )
                )
            except faces_service.FaceError as exc:
                raise HTTPException(400, str(exc)) from exc
        elif spec.costume_id:
            # 服饰库参考图：预处理压缩版与两条生图通路共用；纯文本条目（无图）在
            # prepared_reference_file 里报 CostumeError —— 图锚定用不了
            ref = f"{spec.costume_source()}/{spec.costume_id}"
            try:
                paths.append(costumes_service.prepared_reference_file(ref, db_path))
            except costumes_service.CostumeError as exc:
                raise HTTPException(400, str(exc)) from exc
        else:
            raise HTTPException(
                400,
                "参考图缺少来源：需要 staged_id / subject_id+kind / run_id / pose_id+angle / face_id 之一",
            )
        roles.append(role)
    return paths, roles, staged_ids


def _run_reference_file(run_id: str, index: int | None = None) -> Path:
    """最近生成的原图 → 本地文件。

    adhoc run（图片页）original/ 下只有一个文件；charvar run 按条目顺序
    取第 index 张（缺省第一张）。文件名由服务端从 run 目录定 —— 不收浏览器给的路径。
    """
    run_id = str(run_id or "").strip()
    if not run_id:
        raise HTTPException(400, "参考图缺少 run_id")
    if run_id.startswith("adhoc_"):
        try:
            return adhoc_service.original_file(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(400, str(exc)) from exc
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
    try:
        files = assets.list_originals(run_id)
    except ValueError as exc:
        raise HTTPException(400, f"非法 run_id：{run_id}") from exc
    if not files:
        raise HTTPException(400, f"这次生成没有原图可用：{run_id}")
    position = 0 if index is None else int(index)
    if position < 0 or position >= len(files):
        raise HTTPException(400, f"这次生成没有第 {position + 1} 张原图（共 {len(files)} 张）")
    return files[position]


class AdhocGenerateRequest(BaseModel):
    """网页「图片」的请求（与 CLI ``charvar image`` 同一套参数）。"""

    prompt: str
    backend: Literal["comfyui", "openrouter", "dreamina"] = "comfyui"
    negative_prompt: str | None = None
    references: list[AdhocReferenceSpec] = Field(default_factory=list)
    aspect_ratio: str = "3:4"
    resolution: str = ""  # 空 = 用设置页/env 的模式默认；1k/2k 或模型声明枚举值（1K/4K…）
    seed: int = 0
    model: str | None = None
    quality: str | None = None
    background: str = ""  # auto/transparent/opaque；空或 auto = 不发送（仅 OpenRouter）
    output_format: str = ""  # png/jpeg/webp/gif/svg；空 = 不发送（仅 OpenRouter）
    comfy_url: str | None = None
    workflow: str | None = None
    wait: bool = True


class StagedVideoRefSpec(BaseModel):
    """一条参考视频的来源（v1 只认「上传暂存」；配方里的视频素材走 refs 通道）。"""

    staged_id: str


class StagedAudioRefSpec(BaseModel):
    """一条音频参考的来源（v1 只认「上传暂存」；heygen avatar 系对口型）。"""

    staged_id: str


class VideoGenerateRequest(BaseModel):
    """网页「视频」页的请求（与 CLI ``charvar video`` 同一套参数；OpenRouter / 即梦两路）。

    视频是异步作业：本端点只提交，前端按 /videos/{run_id}/status 轮询。
    首帧图 = 图生视频（OpenRouter frame_images / 即梦 image2video）；参考图 =
    参考生成（OpenRouter input_references / 即梦 multimodal2video 全能参考）。
    都只认「上传暂存 / 主体档案就绪图 / 图片页最近生成原图 / 姿势库 / 人脸库 /
    服饰库」六种来源（与 /adhoc 同一套 spec 规则，role 在视频通路被忽略 ——
    视频没有 LLM 锚定句，参考图只当图发）。
    参考视频 = OpenRouter input_references 的 video_url（Seedance gen2+ 才接）/
    即梦 multimodal2video 的 --video（≤2 条，只认上传暂存）。
    音频参考 = input_references 的 audio_url（heygen avatar 系对口型，≤1 条，
    只认上传暂存）——成片时长跟随音频，provider 不收 duration/画幅时自动降级。
    OpenRouter 侧首帧与参考图同给时首帧优先（官方语义）；即梦侧该组合**提交前
    直接拦**（首帧与全能参考互斥）。last_frame 尾帧图：模型声明支持才发
    （OpenRouter 按 supported_frame_images；即梦必须与首帧成对，单独尾帧被拦）。
    """

    prompt: str
    backend: Literal["openrouter", "dreamina"] = "openrouter"
    model: str | None = None  # 空 = 设置页/env 默认（OpenRouter heygen 系 / 即梦 seedance_2.0_fast_vip）
    duration: int | None = None  # 秒；None = OpenRouter 不发（跟随 provider），即梦解析成 5s
    resolution: str | None = None  # 档位；None = OpenRouter 不发，即梦必填解析成 720p
    aspect_ratio: str = "9:16"
    seed: int = 0
    first_frame: AdhocReferenceSpec | None = None
    last_frame: AdhocReferenceSpec | None = None
    references: list[AdhocReferenceSpec] = Field(default_factory=list)
    video_references: list[StagedVideoRefSpec] = Field(default_factory=list)
    audio: StagedAudioRefSpec | None = None


class UpscaleGenerateRequest(BaseModel):
    """网页「放大」页的请求（与 CLI ``charvar upscale`` 同一套参数；SeedVR2 / ffmpeg 两路）。

    输入三个来源、**只认 id 不认路径**（和参考图同一条纪律）：
    - ``staged_id``：``POST /upscales/upload`` 的上传暂存 id（视频或图片，魔数判别）；
    - ``video_run_id``：视频 run（``GET /videos`` 榜单里的 run_id，产物在
      落盘布局里，服务端从 ``adhoc_video.video_file`` 取真实路径 —— 浏览器永远不给路径）；
    - ``image_run_id``：图片 run（``GET /adhoc`` 榜单里的 run_id，服务端从
      ``adhoc.original_file`` 取真实路径）。
    三者只能给一个。媒体按输入文件魔数自动判定。异步作业：本端点只提交（源已达标时
    同步返回原样复制结果），前端按 /upscales/{run_id}/status 轮询。
    backend/target 空串 = 设置页「放大」默认（target 按媒体各有一档）。
    """

    staged_id: str = ""
    video_run_id: str = ""
    image_run_id: str = ""
    backend: str = ""  # 空 = 设置页；显式值 comfyui(SeedVR2) / ffmpeg
    target: str = ""  # 空 = 设置页；视频 720p/1080p/4k，图片 2k/4k
    seed: int | None = None  # 仅 comfyui 图片生效；空 = 随机 15 位大种子


class TtsGenerateRequest(BaseModel):
    """网页「语音」页的请求(与 CLI ``charvar tts`` 同一套参数;OpenRouter 同步通路)。

    语音合成是**同步**的:本端点等 OpenRouter 返回音频字节后再响应(几十秒封顶),
    不需要视频那套 status 轮询。voice / response_format 空串 = 自动
    (枚举兜底第一项 / 格式自动协商)。
    """

    text: str
    model: str | None = None  # 空 = 设置页/env 默认(免费 turbo:free)
    voice: str = ""  # 空 = 不发(目录枚举非空时 client 兜底第一项)
    response_format: str = ""  # 空 = 自动(探测缓存 > 静态表 > API 默认 pcm)


class MusicGenerateRequest(BaseModel):
    """网页「音乐」页的请求(与 CLI ``charvar music`` 同一套参数;OpenRouter 同步通路)。

    音乐生成是**同步**的:本端点等 SSE 流收完再响应(整曲可能要几分钟,前端 hint
    说明等待),不需要视频那套 status 轮询。seed 空串 = 不发送;显式给才透传
    (目录声明 seed 的模型,如 Lyria)。
    """

    prompt: str
    model: str | None = None  # 空 = 设置页/env 默认(lyria-3-clip-preview)
    seed: str = ""  # 空 = 不发送


class GifGenerateRequest(BaseModel):
    """网页「GIF」页的请求（与 CLI ``charvar gif`` 同一套参数；OpenRouter 同步通路）。

    动画 GIF = ``POST /api/v1/images`` 带 ``output_format: "gif"``（gpt-image-2.6 系
    原生动画）。同步通路：本端点等渲染收完再响应。frame_count（2-64）/
    frame_duration_ms（20-2000）是 API 层全局参数，目录不声明逐模型值。
    参考图 spec 与 /videos 同一套规则（六种来源，role ignored —— GIF 没有锚定句，
    参考图只当图发）；产物落 ``data/generated/adhoc_gif/``，不落 runs 表。
    """

    prompt: str
    model: str | None = None  # 空 = 设置页/env 默认（flare）
    frame_count: int | None = None  # 2-64；None = 不发（provider 默认 ~9）
    frame_duration_ms: int | None = None  # 20-2000；None = 不发
    aspect_ratio: str = ""  # 空 = 不发（auto）；值须在模型枚举
    background: str = ""  # auto/transparent/opaque；空或 auto = 不发
    n: int | None = None  # 张数 1-10；None = 不发（=1）；>1 按整张 sheet 计费×N
    quality: str | None = None  # 目录声明才发
    seed: str = ""  # 空 = 不发送
    references: list[AdhocReferenceSpec] = Field(default_factory=list)


class KnowledgeCreateRequest(BaseModel):
    """「知识」页的存档请求：url 自动抓（X/GitHub），或 raw 手动贴文本；digest 可选当场整理。"""

    url: str = ""  # 空 = 手动模式（raw 必给）
    raw: str = ""  # 手动原文；url 给了时服务端抓取结果覆盖它
    title: str = ""
    tags: str = ""  # 逗号分隔
    item_id: str = ""  # 缺省按标题 slug
    overwrite: bool = False
    digest: bool = False  # True = 存完当场调 LLM 整理（覆盖 content）


class KnowledgeUpdateRequest(BaseModel):
    title: str | None = None  # None = 不改
    tags: str | None = None
    raw: str | None = None
    content: str | None = None
    content_source: str = "manual"  # content 改动时记 manual / ai


def build_app(static_dir: Path | None = None, db_path=None) -> FastAPI:
    app = FastAPI(title="charvar 角色变体提示词生成器", version=__version__)

    def _db():
        return closing(storage.connect(db_path))

    def _preset(name: str):
        try:
            return load(name)
        except PresetError as exc:
            # 预设缺失 = 404；配置/格式错误（如无效 schema 2）= 明确的 400 配置错误
            raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc

    # ---- 页面（真多页：每页面一个 html，路由表与 web/static/nav.js 的 NAV_PAGES 三处同步） ----
    if static_dir is not None and Path(static_dir).exists():
        static_dir = Path(static_dir)

        class _NoCacheStaticFiles(StaticFiles):
            """每个响应加 no-cache：浏览器带 ETag 回源校验。

            2026-11-15 实锤：浏览器缓存旧 JS → 设置页下拉没有 4:5 → 保存把
            portrait 画幅写回 3:4。starlette 1.2 的 StaticFiles 无 headers 参数，用子类。
            """

            def file_response(self, *args, **kwargs):  # noqa: ANN002, ANN003
                response = super().file_response(*args, **kwargs)
                response.headers["Cache-Control"] = "no-cache"
                return response

        app.mount("/static", _NoCacheStaticFiles(directory=static_dir), name="static")

        for route, filename in _PAGE_ROUTES.items():
            page_file = static_dir / Path(filename).name

            def _page(page_file: "Path" = page_file) -> FileResponse:
                return FileResponse(page_file)

            app.get(route, include_in_schema=False)(_page)

    # ---- 预设 ----
    @app.get("/presets")
    def api_presets() -> list[dict[str, Any]]:
        return list_presets()

    @app.get("/outfit-presets")
    def api_outfit_presets() -> list[dict[str, Any]]:
        return outfit_service.list_outfit_presets()

    @app.get("/hairstyle-presets")
    def api_hairstyle_presets() -> list[dict[str, Any]]:
        return hairstyle_service.list_hairstyle_presets()

    @app.get("/presets/{name}")
    def api_preset_detail(name: str, expand: bool = Query(True, description="展开变体列表")) -> dict[str, Any]:
        preset = _preset(name)
        detail: dict[str, Any] = {
            "name": preset.name,
            "type": preset.type,
            "version": preset.version,
            "master_template": preset.master_template,
            "suffix_template": preset.suffix_template,
            "backgrounds": preset.backgrounds,
            "lighting": preset.lighting,
            "caption_tags": preset.caption_tags,
            "caption_background_suffix": preset.caption_background_suffix,
            "reference_order": preset.reference_order,
            "schema_version": preset.schema_version,
            "purpose": preset.purpose,
            "text_policy": preset.text_policy,
            "composition_policy": preset.composition_policy,
            "preferred_aspect_ratio": preset.preferred_aspect_ratio,
            "lettering": preset.lettering.model_dump() if preset.lettering is not None else None,
        }
        if isinstance(preset, ListPreset):
            detail["variants"] = [v.model_dump() for v in preset.variants]
            detail["count"] = len(preset.variants)
        elif isinstance(preset, MatrixPreset):
            specs = expand_matrix(preset) if expand else []
            detail["dimensions"] = {d: list(vals.keys()) for d, vals in preset.dimensions.items()}
            detail["rules"] = preset.rules
            detail["exclude"] = preset.exclude
            detail["join"] = preset.join
            detail["end"] = preset.end
            detail["variants"] = [v.model_dump() for v in specs]
            detail["count"] = len(specs)
        return detail

    # ---- ComfyUI ----
    @app.get("/comfy/workflows")
    def api_comfy_workflows(workflows_dir: str = Query("", description="覆盖 COMFYUI_WORKFLOWS_DIR")) -> dict[str, Any]:
        return {
            "workflows_dir": str(paths.comfy_workflows_dir() if workflows_dir == "" else workflows_dir),
            "base_url": paths.comfy_base_url(),
            "workflows": comfyui_exporter.list_workflows(workflows_dir or None),
        }

    @app.get("/comfy/status")
    def api_comfy_status(comfy_url: str = Query("")) -> dict[str, Any]:
        base = paths.comfy_base_url(comfy_url or None)
        try:
            with comfyui_exporter._httpx_client(timeout=6.0) as client:
                resp = client.get(f"{base}/system_stats", timeout=6)
                resp.raise_for_status()
                return {"ok": True, "base_url": base, "system_stats": resp.json()}
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(502, f"无法连接 ComfyUI {base}：{exc}") from exc

    # ---- 主体档案 ----
    @app.get("/subjects")
    def api_subjects() -> list[SubjectProfile]:
        with _db() as conn:
            return storage.list_subjects(conn)

    @app.post("/subjects", status_code=201)
    def api_subject_create(profile: dict[str, Any]) -> SubjectProfile:
        try:
            subject = SubjectProfile.model_validate(profile)
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()) from exc  # type: ignore[arg-type]
        with _db() as conn:
            if storage.get_subject(conn, subject.id) is not None:
                raise HTTPException(409, f"主体档案已存在：{subject.id}")
            storage.save_subject(conn, subject, replace=False)
        return subject

    @app.get("/subjects/{subject_id}")
    def api_subject_get(subject_id: str) -> SubjectProfile:
        with _db() as conn:
            subject = storage.get_subject(conn, subject_id)
        if subject is None:
            raise HTTPException(404, f"主体档案不存在：{subject_id}")
        return subject

    @app.put("/subjects/{subject_id}")
    def api_subject_update(subject_id: str, profile: dict[str, Any]) -> SubjectProfile:
        data = {**profile}
        try:
            data.setdefault("id", subject_id)
            subject = SubjectProfile.model_validate(data)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        if subject.id != subject_id:
            raise HTTPException(400, "body.id 与 URL id 不一致")
        with _db() as conn:
            storage.save_subject(conn, subject, replace=True)
        return subject

    @app.delete("/subjects/{subject_id}")
    def api_subject_delete(subject_id: str) -> dict[str, Any]:
        with _db() as conn:
            ok = storage.delete_subject(conn, subject_id)
            if ok:
                storage.delete_subject_images(conn, subject_id)
                storage.delete_subject_template(conn, subject_id)
        if not ok:
            raise HTTPException(404, f"主体档案不存在：{subject_id}")
        subject_images.delete_subject_tree(subject_id)
        return {"ok": True, "deleted": subject_id}

    # ---- 主体档案图片（5 种固定槽位） ----
    def _require_subject(subject_id: str) -> SubjectProfile:
        with _db() as conn:
            subject = storage.get_subject(conn, subject_id)
        if subject is None:
            raise HTTPException(404, f"主体档案不存在：{subject_id}")
        return subject

    @app.get("/subjects/{subject_id}/images")
    def api_subject_images(subject_id: str) -> dict[str, Any]:
        _require_subject(subject_id)
        with _db() as conn:
            settings = settings_service.get_settings(conn)
            slots = subject_images.list_slots(conn, subject_id, settings)
        return {
            "subject_id": subject_id,
            "kinds": list(subject_images.IMAGE_KINDS),
            "slots": [slot.model_dump() for slot in slots],
        }

    @app.post("/subjects/{subject_id}/images/{kind}/suggest-prompt")
    def api_subject_suggest_prompt(subject_id: str, kind: str) -> dict[str, str]:
        subject = _require_subject(subject_id)
        try:
            subject_images._validate_kind(kind)
        except subject_images.SubjectImageError as exc:
            raise HTTPException(400, str(exc)) from exc
        with _db() as conn:
            template = storage.get_subject_template(conn, subject_id) or ""
            config = settings_service.llm_overrides(conn)
        messages = draft_subject_image_prompt_messages(subject, kind, template)
        try:
            data = llm.chat_json(
                messages,
                config=config,
                schema=DRAFT_SCHEMA,
                schema_name="subject_image_prompt",
                max_tokens=None,
            )
        except llm.LLMError as exc:
            raise HTTPException(502, f"LLM 起草提示词失败：{exc}") from exc
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(502, "LLM 未返回提示词")
        # 起草结果立即落库：只写 prompt，不动状态机（否则草稿只在前端，会丢）
        with _db() as conn:
            subject_images.save_subject_prompt(conn, subject_id, kind, prompt)
        return {"kind": kind, "prompt": prompt}

    @app.put("/subjects/{subject_id}/images/{kind}/prompt")
    def api_subject_prompt_put(subject_id: str, kind: str, req: SubjectPromptPutRequest) -> dict[str, Any]:
        """手工编辑提示词落库（textarea 失焦时前端调用）。"""
        _require_subject(subject_id)
        with _db() as conn:
            try:
                slot = subject_images.save_subject_prompt(conn, subject_id, kind, req.prompt)
            except subject_images.SubjectImageError as exc:
                raise HTTPException(400, str(exc)) from exc
        return slot.model_dump()

    @app.post("/subjects/{subject_id}/images/{kind}/generate")
    def api_subject_image_generate(subject_id: str, kind: str, req: SubjectImageGenerateRequest) -> dict[str, Any]:
        subject = _require_subject(subject_id)
        with _db() as conn:
            settings = settings_service.get_settings(conn)
            previous = storage.get_subject_image(conn, subject_id, kind) or {}
            prompt = (req.prompt if req.prompt is not None else previous.get("prompt", "")) or ""
            try:
                slot = subject_images.generate_subject_image(
                    conn,
                    subject,
                    kind,
                    prompt=prompt,
                    seed=req.seed,
                    aspect_ratio=req.aspect_ratio,
                    resolution=req.resolution,
                    comfy_url=req.comfy_url,
                    wait=req.wait,
                    settings=settings,
                )
            except subject_images.SubjectImageError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        return slot.model_dump()

    @app.post("/subjects/{subject_id}/images/{kind}/generate-openrouter")
    def api_subject_image_generate_openrouter(
        subject_id: str, kind: str, req: SubjectImageOpenRouterRequest
    ) -> dict[str, Any]:
        """档案图片走 OpenRouter 出图。

        与 ComfyUI 通路同语义：两步流程（character_sheet 先出，其余 4 种以它
        为参考图）、同槽位状态机、同落盘位置（``data/subjects/{id}/{kind}.{ext}``）。
        """
        subject = _require_subject(subject_id)
        with _db() as conn:
            settings = settings_service.get_settings(conn)
            # 模式对齐 ComfyUI：character_sheet 是文生图（t2i / t2i workflow），
            # 其余 4 槽以它为参考图 = 图片编辑（i2i / edit workflow）；
            # 参数默认链：请求显式 > 设置页/env 的模式默认
            mode = "t2i" if kind == "character_sheet" else "i2i"
            mcfg = settings_service.openrouter_mode_config(conn)[mode]
            previous = storage.get_subject_image(conn, subject_id, kind) or {}
            prompt = (req.prompt if req.prompt is not None else previous.get("prompt", "")) or ""
            try:
                slot = subject_images.generate_subject_image_openrouter(
                    conn,
                    subject,
                    kind,
                    prompt=prompt,
                    seed=req.seed,
                    aspect_ratio=req.aspect_ratio,
                    resolution=(req.resolution or "").strip() or mcfg["resolution"],
                    model=(req.model or "").strip() or mcfg["model"],
                    api_key=settings.openrouter.api_key or None,
                    base_url=settings.openrouter.base_url or None,
                    quality=(req.quality or "").strip() or mcfg["quality"],
                    settings=settings,
                )
            except subject_images.SubjectImageError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
            except openrouter_image.OpenRouterImageError as exc:
                raise HTTPException(502, f"OpenRouter 生图失败：{exc}") from exc
        return slot.model_dump()

    @app.post("/subjects/{subject_id}/images/{kind}/generate-dreamina")
    def api_subject_image_generate_dreamina(
        subject_id: str, kind: str, req: SubjectImageDreaminaRequest
    ) -> dict[str, Any]:
        """档案图片走即梦出图（与 OpenRouter 通路同语义：两步流程 + 同槽位状态机）。

        即梦不分组：character_sheet 走 t2i，其余 4 槽以它为参考自动走
        i2i；不暴露 seed（仅存档）。
        """
        subject = _require_subject(subject_id)
        with _db() as conn:
            settings = settings_service.get_settings(conn)
            mcfg = settings_service.dreamina_config(conn)
            previous = storage.get_subject_image(conn, subject_id, kind) or {}
            prompt = (req.prompt if req.prompt is not None else previous.get("prompt", "")) or ""
            try:
                slot = subject_images.generate_subject_image_dreamina(
                    conn,
                    subject,
                    kind,
                    prompt=prompt,
                    seed=req.seed,
                    aspect_ratio=req.aspect_ratio,
                    resolution=(req.resolution or "").strip() or mcfg["resolution"],
                    model=(req.model or "").strip() or mcfg["model"],
                    settings=settings,
                )
            except subject_images.SubjectImageError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        return slot.model_dump()

    @app.post("/subjects/{subject_id}/images/{kind}/sync")
    def api_subject_image_sync(subject_id: str, kind: str, comfy_url: str = Query("")) -> dict[str, Any]:
        _require_subject(subject_id)
        with _db() as conn:
            try:
                slot = subject_images.sync_subject_image(conn, subject_id, kind, comfy_url or None)
            except subject_images.SubjectImageError as exc:
                raise HTTPException(400, str(exc)) from exc
        return slot.model_dump()

    @app.post("/subjects/{subject_id}/images/{kind}/upload")
    def api_subject_image_upload(subject_id: str, kind: str, file: UploadFile) -> dict[str, Any]:
        _require_subject(subject_id)
        data = file.file.read()
        with _db() as conn:
            try:
                slot = subject_images.save_uploaded_image(conn, subject_id, kind, file.filename or "", data)
            except subject_images.SubjectImageError as exc:
                raise HTTPException(400, str(exc)) from exc
        return slot.model_dump()

    @app.delete("/subjects/{subject_id}/images/{kind}")
    def api_subject_image_delete(subject_id: str, kind: str) -> dict[str, Any]:
        _require_subject(subject_id)
        with _db() as conn:
            try:
                removed = subject_images.delete_subject_image_files(conn, subject_id, kind)
            except subject_images.SubjectImageError as exc:
                raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "removed": removed, "kind": kind}

    @app.get("/subjects/{subject_id}/images/{kind}/file")
    def api_subject_image_file(subject_id: str, kind: str) -> FileResponse:
        _require_subject(subject_id)
        try:
            subject_images._validate_kind(kind)
        except subject_images.SubjectImageError as exc:
            raise HTTPException(400, str(exc)) from exc
        for suffix in (".png", ".jpg", ".jpeg", ".webp"):
            candidate = subject_images.subject_dir(subject_id) / f"{kind}{suffix}"
            if candidate.exists():
                return FileResponse(candidate)
        raise HTTPException(404, f"该类型还没有图片：{kind}")

    @app.get("/subjects/{subject_id}/images/{kind}/thumb")
    def api_subject_image_thumb(subject_id: str, kind: str) -> FileResponse:
        _require_subject(subject_id)
        try:
            subject_images._validate_kind(kind)
        except subject_images.SubjectImageError as exc:
            raise HTTPException(400, str(exc)) from exc
        thumb = subject_images.ensure_thumb(subject_id, kind)
        if thumb is None:
            raise HTTPException(404, f"该类型还没有缩略图：{kind}")
        return FileResponse(thumb, media_type="image/webp")

    @app.post("/subjects/{subject_id}/images/generate-batch")
    def api_subject_image_batch(subject_id: str, req: SubjectImageBatchRequest) -> dict[str, Any]:
        subject = _require_subject(subject_id)
        with _db() as conn:
            settings = settings_service.get_settings(conn)
            try:
                slots = subject_images.generate_subject_images_batch(
                    conn,
                    subject,
                    req.kinds,
                    seed=req.seed,
                    comfy_url=req.comfy_url,
                    wait=req.wait,
                    settings=settings,
                )
            except subject_images.SubjectImageError as exc:
                raise HTTPException(exc.status, str(exc)) from exc
        return {"subject_id": subject_id, "slots": [slot.model_dump() for slot in slots]}

    # ---- 主体通用模板（角色全场景通用提示词模板 markdown） ----
    @app.get("/subjects/{subject_id}/template")
    def api_subject_template_get(subject_id: str) -> PlainTextResponse:
        _require_subject(subject_id)
        with _db() as conn:
            template = storage.get_subject_template(conn, subject_id)
        if template is None:
            raise HTTPException(404, "该主体还没有上传通用提示词模板")
        return PlainTextResponse(template, media_type="text/markdown; charset=utf-8")

    @app.put("/subjects/{subject_id}/template")
    def api_subject_template_put(subject_id: str, req: TemplatePutRequest) -> dict[str, Any]:
        _require_subject(subject_id)
        if len(req.template_md.encode("utf-8")) > _TEMPLATE_MAX_BYTES:
            raise HTTPException(413, f"模板过大（上限 {_TEMPLATE_MAX_BYTES // 1024}KB）")
        with _db() as conn:
            storage.save_subject_template(conn, subject_id, req.template_md)
        return {"ok": True, "subject_id": subject_id, "bytes": len(req.template_md.encode("utf-8"))}

    # ---- 姿势库（多库：线稿 pose-db-01 / 深度图 pose-db-02）；用户层按库分键 ----
    @app.get("/poses")
    def api_poses_list(
        line: str = Query("", description="按系統原文过滤"),
        category: str = Query("", description="按分類原文过滤"),
        q: str = Query("", max_length=60, description="按动作名/编号/id 过滤"),
    ) -> dict[str, Any]:
        """姿势库浏览：动作清单（按动作分组）+ 每库系統/分類元数据。

        全库一次返回（来源页签在客户端过滤）；视角全量返回；图片 URL 经
        /poses/image/{source}/… 端点伺服，浏览器不给磁盘路径。
        """
        with _db() as conn:
            return poses_service.list_poses(conn, line=line, category=category, q=q)

    def _pose_image_response(
        source: str, pose_id: str, angle: str, variant: str
    ) -> FileResponse:
        try:
            path = (
                poses_service.thumb_image_file(pose_id, angle, db_path, source=source)
                if variant == "thumb"
                else poses_service.full_image_file(pose_id, angle, db_path, source=source)
            )
        except poses_service.PoseError as exc:
            raise HTTPException(404, str(exc)) from exc
        return FileResponse(
            path, media_type="image/jpeg" if variant == "thumb" else "image/png"
        )

    @app.get("/poses/image/{source}/{pose_id}/{angle}/thumb")
    def api_pose_image_thumb(source: str, pose_id: str, angle: str) -> FileResponse:
        return _pose_image_response(source, pose_id, angle, "thumb")

    @app.get("/poses/image/{source}/{pose_id}/{angle}/full")
    def api_pose_image_full(source: str, pose_id: str, angle: str) -> FileResponse:
        return _pose_image_response(source, pose_id, angle, "full")

    # ---- 人脸库（face_items 索引层；由 face import 重灌） ----
    @app.get("/faces")
    def api_faces_list(
        source: str = Query("", description="按库 id 过滤（face-db-01/…）"),
        section: str = Query("", description="按形态过滤（face/styling）"),
        hair: str = Query("", description="按发型类别原文过滤"),
        media: str = Query("", description="按 media_type 过滤（real=真人/anime=动漫；空=全部）"),
        q: str = Query("", max_length=60, description="按 style/hair/id 过滤"),
    ) -> dict[str, Any]:
        """人脸库浏览：全量清单 + 库/形态/发型元数据（页签过滤在客户端）。

        图片 URL 经 /faces/image/{source}/… 端点伺服，浏览器不给磁盘路径。
        """
        with _db() as conn:
            try:
                if source:
                    faces_service._source_or_raise(source)  # 未知库显式 404（不静默当空库）
                return faces_service.list_faces(
                    conn, source=source, section=section, hair=hair, media=media, q=q
                )
            except faces_service.FaceError as exc:
                raise HTTPException(404, str(exc)) from exc

    def _face_image_response(source: str, face_id: str, variant: str) -> FileResponse:
        try:
            path = (
                faces_service.thumb_image_file(face_id, db_path, source=source)
                if variant == "thumb"
                else faces_service.full_image_file(face_id, db_path, source=source)
            )
        except faces_service.FaceError as exc:
            raise HTTPException(404, str(exc)) from exc
        return FileResponse(
            path, media_type="image/webp" if variant == "thumb" else "image/png"
        )

    @app.get("/faces/image/{source}/{face_id}/thumb")
    def api_face_image_thumb(source: str, face_id: str) -> FileResponse:
        return _face_image_response(source, face_id, "thumb")

    @app.get("/faces/image/{source}/{face_id}/full")
    def api_face_image_full(source: str, face_id: str) -> FileResponse:
        return _face_image_response(source, face_id, "full")

    @app.post("/faces/{source}/{face_id}/favorite")
    def api_face_favorite_post(source: str, face_id: str) -> dict[str, Any]:
        """收藏 / 取消收藏（切换，按库分键；face_favorites 用户层，重灌不碰）。"""
        if not faces_service.FACE_ID_RE.fullmatch(face_id):
            raise HTTPException(400, f"非法人脸条目 id：{face_id[:60]}")
        with _db() as conn:
            try:
                result = faces_service.toggle_favorite(conn, face_id, source=source)
            except faces_service.FaceError as exc:
                raise HTTPException(404, str(exc)) from exc
        return {"favorited": result["favorite"]}

    # ---- 服饰库（costume_items/costume_prompts 双表；索引层由 costume import 重灌） ----
    @app.get("/costumes")
    def api_costumes_list(
        source: str = Query("", description="按库 id 过滤（costume-db-01/costume-anime-db-01/studio）"),
        category: str = Query("", description="按目录原文过滤"),
        media: str = Query("", description="按 media_type 过滤（real=真人/anime=动漫；空=全部）"),
        q: str = Query("", max_length=60, description="按 id/英文关键词过滤（日文词经站点词表扩写）"),
    ) -> dict[str, Any]:
        """服饰库浏览：全量清单 + 目录元数据 + 检索词表（客户端过滤）。

        图片 URL 经 /costumes/image/{source}/… 端点伺服，浏览器不给磁盘路径。
        """
        with storage.connect() as conn:
            try:
                if source:
                    costumes_service._source_or_raise(source)  # 未知库显式 404
                return costumes_service.list_items(
                    conn, source_id=source, category=category, media=media, q=q
                )
            except costumes_service.CostumeError as exc:
                raise HTTPException(404, str(exc)) from exc

    def _costume_image_response(source: str, item_id: str, variant: str) -> FileResponse:
        try:
            path = costumes_service.image_file(f"{source}/{item_id}", variant)
        except costumes_service.CostumeError as exc:
            raise HTTPException(404, str(exc)) from exc
        return FileResponse(path, media_type="image/webp")

    @app.get("/costumes/image/{source}/{item_id}/thumb")
    def api_costume_image_thumb(source: str, item_id: str) -> FileResponse:
        return _costume_image_response(source, item_id, "thumb")

    @app.get("/costumes/image/{source}/{item_id}/full")
    def api_costume_image_full(source: str, item_id: str) -> FileResponse:
        return _costume_image_response(source, item_id, "full")

    # ---- 服饰条目编辑（文本层 / 关键词 / 换装策略 / 收藏 / 参考图重生成） ----
    # id 只认安全字符（ITEM_ID_RE）；studio 条目写完自动同步镜像 yaml（DB 真源）。
    def _costume_ids(source: str, item_id: str) -> tuple[str, str]:
        if not source or not costumes_service.ITEM_ID_RE.fullmatch(item_id):
            raise HTTPException(400, f"非法服饰引用：{source}/{item_id[:60]}")
        return str(source), str(item_id)

    def _costume_export_mirror(conn: object, source_id: str, item_id: str) -> None:
        if source_id in costumes_service.STUDIO_SOURCE_IDS:
            costumes_service.export_item(conn, f"{source_id}/{item_id}")

    @app.put("/costumes/{source_id}/{item_id}/prompt-text")
    def api_costume_prompt_text_put(
        source_id: str, item_id: str, req: CostumePromptTextUpdate
    ) -> dict[str, Any]:
        """写/清（空串 = 清掉）一条服饰的文本层（prompt_text，服饰段原料）。"""
        s, i = _costume_ids(source_id, item_id)
        with storage.connect() as conn:
            try:
                result = costumes_service.set_costume_prompt(conn, s, i, req.text)
            except costumes_service.CostumeError as exc:
                raise HTTPException(404, str(exc)) from exc
            _costume_export_mirror(conn, s, i)
        return result

    @app.put("/costumes/{source_id}/{item_id}/keywords")
    def api_costume_keywords_put(
        source_id: str, item_id: str, req: CostumeKeywordsUpdate
    ) -> dict[str, Any]:
        """写自建条目的关键词（部件短清单）；站点条目是站点数据，拒绝。"""
        s, i = _costume_ids(source_id, item_id)
        with storage.connect() as conn:
            try:
                return costumes_service.set_keywords(conn, s, i, req.keywords)
            except costumes_service.CostumeError as exc:
                raise HTTPException(400, str(exc)) from exc

    @app.put("/costumes/{source_id}/{item_id}/ref-prompt")
    def api_costume_ref_prompt_put(
        source_id: str, item_id: str, req: CostumeRefPromptUpdate
    ) -> dict[str, Any]:
        """写/清（空串 = 清掉）平铺制图提示词（ref_prompt，参考图重生成的原料）。"""
        s, i = _costume_ids(source_id, item_id)
        with storage.connect() as conn:
            try:
                result = costumes_service.set_ref_prompt(conn, s, i, req.ref_prompt)
            except costumes_service.CostumeError as exc:
                raise HTTPException(404, str(exc)) from exc
            _costume_export_mirror(conn, s, i)
        return result

    @app.put("/costumes/{source_id}/{item_id}/subject-policy")
    def api_costume_policy_put(
        source_id: str, item_id: str, req: CostumePolicyUpdate
    ) -> dict[str, Any]:
        """写条目的换装策略（叠加/替换/保留；站点条目也可手动标记叠加型）。"""
        s, i = _costume_ids(source_id, item_id)
        with storage.connect() as conn:
            try:
                row = costumes_service.item_row(conn, f"{s}/{i}")
            except costumes_service.CostumeError as exc:
                raise HTTPException(404, str(exc)) from exc
            current = dict(json.loads(row["subject_policy"])) if str(row["subject_policy"] or "").strip() else {}
            policy = dict(current)
            if req.clothing:
                policy["clothing"] = req.clothing
            if req.accessories:
                policy["accessories"] = req.accessories
            try:
                normalized = costumes_service.set_item_policy(conn, s, i, policy)
            except (costumes_service.CostumeError, ValueError) as exc:
                raise HTTPException(400, f"策略不合法：{exc}") from exc
            _costume_export_mirror(conn, s, i)
        return normalized

    @app.post("/costumes/{source_id}/{item_id}/favorite")
    def api_costume_favorite_post(source_id: str, item_id: str) -> dict[str, Any]:
        """收藏 / 取消收藏（切换）。"""
        s, i = _costume_ids(source_id, item_id)
        with storage.connect() as conn:
            try:
                result = costumes_service.toggle_favorite(conn, s, i)
            except costumes_service.CostumeError as exc:
                raise HTTPException(404, str(exc)) from exc
        return {"favorited": result["favorite"]}

    @app.post("/costumes/{source_id}/{item_id}/regenerate")
    def api_costume_regenerate_post(
        source_id: str, item_id: str, req: CostumeRegenerateRequest
    ) -> dict[str, Any]:
        """按 ref_prompt 重生成自建条目的参考图（同步等待 ComfyUI，约 10-15s）。

        没有制图提示词（ref_prompt 空）报 400 —— 没有提示词不能出图。
        """
        s, i = _costume_ids(source_id, item_id)
        try:
            return costumes_service.regenerate_reference(s, i, seed=req.seed)
        except costumes_service.CostumeError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ---- 动作描述 / 收藏（按库分键；库里没有该组合 → 404） ----
    @app.get("/poses/{source}/{pose_id}/action")
    def api_pose_action_get(source: str, pose_id: str, angle: str = Query("")) -> dict[str, Any]:
        """单个动作某视角的动作描述；angle 缺省正面，没写过给空串。"""
        if not poses_service.POSE_ID_RE.fullmatch(pose_id):
            raise HTTPException(400, f"非法动作 id：{pose_id[:60]}")
        with _db() as conn:
            try:
                return poses_service.pose_action(conn, pose_id, angle, source)
            except poses_service.PoseError as exc:
                raise HTTPException(404, str(exc)) from exc

    @app.put("/poses/{source}/{pose_id}/action")
    def api_pose_action_put(source: str, pose_id: str, req: PoseActionUpdate) -> dict[str, Any]:
        """写/清（action_text 空串 = 清掉条目）单个动作某视角的动作描述。"""
        if not poses_service.POSE_ID_RE.fullmatch(pose_id):
            raise HTTPException(400, f"非法动作 id：{pose_id[:60]}")
        if req.angle and req.angle not in poses_service.ANGLE_ORDER:
            raise HTTPException(400, f"未知视角：{req.angle[:30]}")
        with _db() as conn:
            try:
                return poses_service.set_pose_action(
                    conn, pose_id, req.angle, req.action_text, source_id=source
                )
            except poses_service.PoseError as exc:
                raise HTTPException(404, str(exc)) from exc

    @app.put("/poses/{source}/{pose_id}/aspect")
    def api_pose_aspect_put(source: str, pose_id: str, req: PoseAspectUpdate) -> dict[str, Any]:
        """写/清（aspect 空串 = 清掉）一个自建动作的默认画幅（生成时自动带出）。"""
        if not poses_service.POSE_ID_RE.fullmatch(pose_id):
            raise HTTPException(400, f"非法动作 id：{pose_id[:60]}")
        with _db() as conn:
            try:
                return poses_service.set_aspect(conn, pose_id, req.aspect, source=source)
            except poses_service.PoseError as exc:
                raise HTTPException(404 if "没有这个动作" in str(exc) else 400, str(exc)) from exc

    @app.post("/poses/{source}/{pose_id}/favorite")
    def api_pose_favorite_post(source: str, pose_id: str) -> dict[str, Any]:
        """收藏 / 取消收藏（切换，按库分键）。"""
        if not poses_service.POSE_ID_RE.fullmatch(pose_id):
            raise HTTPException(400, f"非法动作 id：{pose_id[:60]}")
        with _db() as conn:
            try:
                result = poses_service.toggle_favorite(conn, pose_id, source=source)
            except poses_service.PoseError as exc:
                raise HTTPException(404, str(exc)) from exc
        return {"favorited": result["favorite"]}

    # ---- 全局设置 ----
    def _settings_payload(settings: settings_service.AppSettings) -> dict[str, Any]:
        data = settings.model_dump()
        data["llm"]["api_key"] = ""
        data["llm_configured"] = bool(settings.llm.api_key) or bool(llm.get_llm_config().get("api_key"))
        data["openrouter"]["api_key"] = ""
        data["openrouter_configured"] = bool(
            openrouter_image.resolve_api_key(settings.openrouter.api_key or None)
        )
        # 模型默认按模式给（env 兜底链在 resolve_model 里），供设置页占位提示
        data["openrouter_default_t2i_model"] = openrouter_image.resolve_model(mode="t2i")
        data["openrouter_default_i2i_model"] = openrouter_image.resolve_model(mode="i2i")
        # 生图生效默认（DB > env > 模型默认），供面板「跟随设置默认（4K）」标签显示真实默认
        data["openrouter_image_default"] = settings_service.openrouter_image_defaults(settings)
        # 视频：默认链 DB > OP_VIDEO_MODEL > heygen，供设置页占位提示
        data["openrouter_video_default_model"] = openrouter_video.resolve_model(
            settings.openrouter_video.model
        )
        # 即梦视频：默认链 DB > DREAMINA_VIDEO_MODEL > seedance_2.0_fast_vip
        data["dreamina_video_default_model"] = dreamina_video.resolve_model(
            settings.dreamina_video.model
        )
        # 音乐：默认链 DB > OP_MUSIC_MODEL > lyria-3-clip（供设置页/音乐页占位提示）
        data["openrouter_music_default_model"] = openrouter_music.resolve_model(
            settings.openrouter_music.model
        )
        # 即梦生图：生效默认（DB > env > 缺省，settings_service.dreamina_image_defaults），
        # 供前端下拉空值标签/说明行显示真实默认，别在前端写死「默认 5.0 · 2K」这类过期字样
        data["dreamina_image_default"] = settings_service.dreamina_image_defaults(settings)
        # 即梦：CLI 是否可用（登录态在 dreamina-canvas auth login 侧查，这里只探文件在不在）
        try:
            dreamina_image.resolve_binary()
            data["dreamina_cli_available"] = True
        except dreamina_image.DreaminaCliError:
            data["dreamina_cli_available"] = False
        return data

    @app.get("/settings")
    def api_settings_get() -> dict[str, Any]:
        with _db() as conn:
            settings = settings_service.get_settings(conn)
        return _settings_payload(settings)

    @app.put("/settings")
    def api_settings_put(patch: dict[str, Any]) -> dict[str, Any]:
        with _db() as conn:
            settings = settings_service.save_settings(conn, patch)
        return _settings_payload(settings)

    # ---- 生成 ----
    def _resolve_subject(req: GenerateRequest) -> SubjectProfile:
        if req.subject is not None and req.subject_id is None:
            return req.subject
        if req.subject is not None and req.subject_id is not None:
            if req.subject.id != req.subject_id:
                raise HTTPException(400, "subject.id 与 subject_id 不一致")
            return req.subject
        if req.subject_id:
            with _db() as conn:
                subject = storage.get_subject(conn, req.subject_id)
            if subject is None:
                raise HTTPException(404, f"主体档案不存在：{req.subject_id}")
            return subject
        raise HTTPException(400, "需要 subject（临时档案）或 subject_id（引用已存档案）")

    @app.post("/generate")
    def api_generate(req: GenerateRequest) -> GenerateResult:
        subject = _resolve_subject(req)
        preset = _preset(req.preset)
        if req.outfit_preset or req.hairstyle_preset:
            if sticker_policy.is_sticker_preset(preset):
                raise HTTPException(
                    400, "sticker 预设（带字表情包）不支持服饰/发型组合：图片文案与服饰段语义冲突"
                )
            try:
                # 层级固定 动作→发型→服饰：发型层先并、服饰层后并（outfit.combine
                # 把发型层产物当输入继续叠），id/text 层级由两层 combine 自然落位。
                if req.hairstyle_preset:
                    hairstyle_obj = hairstyle_service.load_hairstyle(req.hairstyle_preset)
                    preset = hairstyle_service.combine(preset, hairstyle_obj)
                if req.outfit_preset:
                    outfit_obj = outfit_service.load_outfit(req.outfit_preset)
                    preset = outfit_service.combine(preset, outfit_obj, req.outfit_order)
            except PresetError as exc:
                raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
        sticker_warnings: list[str] = []
        if sticker_policy.is_sticker_preset(preset):
            # 生成期冲突检查：主体档案锁定项为阻断错误；模板条款作用域无法机械
            # 判断 → 不阻断，作为 run 声明返回给前端提示人工确认。classic 不强制模板，
            # 有就顺带查一次。
            with _db() as conn:
                template = storage.get_subject_template(conn, subject.id)
            issues = sticker_policy.validate_sticker_conflicts(subject, template)
            if issues["errors"]:
                raise HTTPException(400, "\n".join(issues["errors"]))
            sticker_warnings = issues["warnings"]
        if req.mode == "llm":
            return _generate_llm_mode(subject, req, preset, sticker_warnings)
        # 参考图先校验（来源合法 / 文件在 / role 合法）：经典模式也要当场报错，
        # 别等到第 ③ 步推送生图才发现这张图选不出来。
        if req.references:
            _reference_paths_from_specs(req.references, db_path=db_path)
        try:
            result = compose_generate(subject, preset, req)
        except (ValueError, PresetError) as exc:
            raise HTTPException(400, str(exc)) from exc
        result.warnings = sticker_warnings
        # 参考图规格存进结果：推送生图时按它取图（页面刷新也不丢）
        result.references = [spec.model_dump() for spec in req.references]
        with _db() as conn:
            storage.save_run(conn, result)
        return result

    def _generate_llm_mode(
        subject: SubjectProfile, req: GenerateRequest, preset, sticker_warnings: list[str] | None = None
    ) -> GenerateResult:
        if not req.subject_id:
            raise HTTPException(400, "LLM 模式需要 subject_id：参考图来自主体档案的图片槽位")
        # 参考图：新流程给 references（adhoc 式来源 + role 分工），
        # 提示词阶段只用 role 定锚定句分工；没给就回退旧的 reference_kinds。
        roles: list[str] = []
        pose_types: dict[int, str] = {}
        face_types: dict[int, str] = {}
        if req.references:
            _paths, roles, _staged = _reference_paths_from_specs(req.references, db_path=db_path)
            # 姿势库参考的展示形态（line/depth）：位置索引 → display_type。
            # LLM 锚定句按它换 depth 版分句（深度图不是线稿，措辞不同）。
            for i, spec in enumerate(req.references):
                if spec.pose_id:
                    reg = poses_service.POSE_SOURCES.get(spec.pose_source()) or {}
                    pose_types[i] = str(reg.get("display_type") or "line")
                elif spec.face_id:
                    # 人脸库参考的展示形态 = 条目 section（face/styling，随条目存）。
                    try:
                        with _db() as conn:
                            face_types[i] = faces_service.item_section(
                                conn, spec.face_id, source=spec.face_source()
                            )
                    except faces_service.FaceError as exc:
                        raise HTTPException(400, str(exc)) from exc
            if not 1 <= len(roles) <= 4:
                raise HTTPException(400, "LLM 模式需要 1–4 张参考图")
        else:
            for kind in req.reference_kinds:
                if kind not in subject_images.IMAGE_KINDS:
                    raise HTTPException(400, f"未知参考图类型：{kind}（支持 {'/'.join(subject_images.IMAGE_KINDS)}）")
                if kind not in roles:
                    roles.append(kind)
            if not 1 <= len(roles) <= 4:
                raise HTTPException(400, "LLM 模式需要 1–4 个参考图类型（reference_kinds）")
        with _db() as conn:
            if not req.references:
                for kind in roles:
                    slot = subject_images.get_slot(conn, subject.id, kind, settings_service.get_settings(conn))
                    if not slot.is_ready:
                        raise HTTPException(400, f"参考图未就绪：{kind}（请先在主体档案里生成或上传）")
            template = storage.get_subject_template(conn, subject.id)
            if not template:
                raise HTTPException(400, f"主体 {subject.id} 还没有上传「角色全场景通用提示词模板」")
            if sticker_warnings:
                result_warnings = list(sticker_warnings)
            else:
                issues = sticker_policy.validate_sticker_conflicts(subject, template) if sticker_policy.is_sticker_preset(preset) else {"errors": [], "warnings": []}
                if issues["errors"]:
                    raise HTTPException(400, "\n".join(issues["errors"]))
                result_warnings = issues["warnings"]
            try:
                result = generate_llm(
                    subject,
                    preset,
                    req,
                    template,
                    roles,
                    config=settings_service.llm_overrides(conn),
                    pose_types=pose_types or None,
                    face_types=face_types or None,
                )
            except llm.LLMError as exc:
                raise HTTPException(502, f"LLM 改写提示词失败：{exc}") from exc
            except (ValueError, PresetError) as exc:
                raise HTTPException(400, str(exc)) from exc
            # 合并而不是覆盖：generate_llm 自己也可能带声明（如 sticker 忽略「中文」）
            result.warnings = [*result_warnings, *(result.warnings or [])]
            # 参考图规格存进结果：推送生图时按它取图（页面刷新也不丢）
            result.references = [spec.model_dump() for spec in req.references]
            storage.save_run(conn, result)
        return result

    # ---- 历史记录 ----
    @app.get("/runs")
    def api_runs(limit: int = Query(50, ge=1, le=500)) -> list[dict[str, Any]]:
        with _db() as conn:
            return storage.list_runs(conn, limit)

    @app.get("/runs/{run_id}")
    def api_run_get(run_id: str) -> GenerateResult:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
        if result is None:
            raise HTTPException(404, f"生成记录不存在：{run_id}")
        return result

    @app.delete("/runs/{run_id}")
    def api_run_delete(run_id: str) -> dict[str, Any]:
        with _db() as conn:
            ok = storage.delete_run(conn, run_id)
        if not ok:
            raise HTTPException(404, f"生成记录不存在：{run_id}")
        return {"ok": True, "deleted": run_id}

    @app.get("/runs/{run_id}/export")
    def api_run_export(
        run_id: str,
        format: str = Query("txt"),
        download: bool = Query(False),
    ) -> Response:
        if format not in EXPORT_FORMATS:
            raise HTTPException(400, f"format 只支持 {'/'.join(EXPORT_FORMATS)}")
        with _db() as conn:
            result = storage.get_run(conn, run_id)
        if result is None:
            raise HTTPException(404, f"生成记录不存在：{run_id}")
        disposition = f'attachment; filename="{run_id}.{ "zip" if format.endswith("zip") else ("jsonl" if format == "jsonl" else "txt")}"'
        headers = {"Content-Disposition": disposition} if download else None
        if format == "txt":
            return PlainTextResponse(txt_exporter.render(result), headers=headers)
        if format == "jsonl":
            return PlainTextResponse(jsonl_exporter.render(result), headers=headers, media_type="application/x-ndjson")
        data = captions_exporter.write_zip_bytes(result)
        return Response(data, media_type="application/zip", headers=headers)

    @app.get("/runs/{run_id}/comfyui")
    def api_run_comfy_submissions(run_id: str) -> list[dict[str, Any]]:
        with _db() as conn:
            if storage.get_run(conn, run_id) is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            return storage.list_comfy_submissions(conn, run_id)

    def _submit_to_comfy(
        conn,
        result: GenerateResult,
        *,
        workload: str | None,
        negative_prompt: str | None,
        reference_paths: list[Path],
        aspect_ratio: str | None,
        resolution: str | None,
        comfy_url: str | None,
        wait: bool,
        overrides_extra: dict[str, Any] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """批量入队 / 单条重新生成共用的提交流水线。

        workflow 解析（显式名 > 按参考图自动选，未配置 → 400）→ sticker 负向预检 →
        参考图上传注入 image1..N → submit → 记录落库。submit 的 on_submitted 回调
        提交即落库单条记录（prompt_id + 空 output_files）：批量 wait 遇到超时/中断
        时记录不丢，凭 prompt_id 可补拉。返回（解析后 workload 名, submissions）。
        """
        workload_name = workload
        if not workload_name:
            # 自动选择：入了参考图 = 图片编辑；否则文生图（选型依据统一在「设置」页）
            settings = settings_service.get_settings(conn)
            workload_name = (
                settings.comfy_edit_workflow if reference_paths else settings.comfy_t2i_workflow
            )
            if not workload_name:
                raise HTTPException(
                    400, "未指定 workflow：请先在「设置」里配置（文生图 / 图片编辑）workflow"
                )
        try:
            workflow, mapping = comfyui_exporter.load_workflow_pair(workload_name)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise HTTPException(400, f"workflow/mapping 无效：{exc}") from exc

        overrides = dict(overrides_extra or {})
        if negative_prompt is not None:
            overrides["negative_prompt"] = negative_prompt

        if any((item.meta or {}).get("purpose") == "sticker" for item in result.items):
            # 带字预设（按生成时 meta 快照识别；老记录无快照 → legacy，不走此预检）：
            # 校验最终生效的负向词；mapping 无注入字段且 workflow 自带禁字默认 → 阻断。
            negative_entry = next(
                (e for e in mapping.get("mappings", [])
                 if isinstance(e, dict) and str(e.get("field")) == "negative_prompt"),
                None,
            )
            default_bans = sticker_policy.workflow_default_negative_bans(workflow, mapping)
            if negative_entry is None:
                if default_bans:
                    raise HTTPException(400, (
                        "带字预设入队阻断：workflow 自带禁字默认（"
                        + "、".join(f"「{b}」" for b in default_bans[:4])
                        + "），而 mapping.json 没有 negative_prompt 注入字段，无法在提交时清空。"
                        "请给 mapping.json 补上实际负向节点的 negative_prompt 字段，"
                        "或去掉 workflow 里的禁字默认（不要硬编码节点 id）"
                    ))
            else:
                existing = overrides.get("negative_prompt")
                effective = existing if existing is not None else ""
                # 空串 = 明确清空内置禁字默认；None/缺失 = 继承（sticker 场景下按空串处理）
                bans = sticker_policy.find_negative_bans(effective)
                if bans:
                    raise HTTPException(400, (
                        "负向提示词与带字预设冲突（禁字 token："
                        + "、".join(f"「{b}」" for b in bans)
                        + "）。如只想禁止多余文字请写成 no extra text / no unrelated writing，"
                        "或清空负向输入（继承默认会注入空负向以清掉 workflow 内置禁字默认）"
                    ))
                overrides["negative_prompt"] = effective
        if reference_paths:
            # 把参考图上传到 ComfyUI input，按序注入 image/image2/…（对应 <image1>..）
            # remote_name 必须唯一：upload_image 发 overwrite: true，同名会互相覆盖
            base = paths.comfy_base_url(comfy_url)
            for index, prepared in enumerate(reference_paths):
                try:
                    remote = comfyui_exporter.upload_image(
                        base, prepared, remote_name=f"charvar_{result.run_id}_{index}{prepared.suffix}"
                    )
                except (httpx.HTTPError, ValueError) as exc:
                    raise HTTPException(502, f"上传参考图到 ComfyUI 失败：{exc}") from exc
                overrides["image" if index == 0 else f"image{index + 1}"] = remote

        def _on_submitted(item, prompt_id: str, prefix: str) -> None:
            storage.save_comfy_submission(
                conn, result.run_id, item.index, item.variant_id, prompt_id, prefix, []
            )
            conn.commit()  # 落库要当场生效（超时/中断后凭 prompt_id 补拉）

        try:
            submissions = comfyui_exporter.submit(
                result,
                workflow,
                mapping,
                comfy_url=comfy_url,
                overrides=overrides,
                wait=wait,
                aspect_ratio=aspect_ratio,
                resolution=resolution,
                on_submitted=_on_submitted,
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, f"mapping 注入失败：{exc}") from exc
        storage.save_comfy_submissions(conn, result.run_id, submissions)
        return workload_name, submissions

    @app.post("/runs/{run_id}/comfyui")
    def api_run_comfyui(run_id: str, req: ComfyQueueRequest) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            reference_paths = _resolve_run_references(
                req.references, req.reference_kinds, result.subject_id
            )
            workload_name, submissions = _submit_to_comfy(
                conn,
                result,
                workload=req.workload,
                negative_prompt=req.negative_prompt,
                reference_paths=reference_paths,
                aspect_ratio=req.aspect_ratio,
                resolution=req.resolution,
                comfy_url=req.comfy_url,
                wait=req.wait,
                overrides_extra=dict(req.overrides),
            )
            # 快照本次最终生效的入队参数：图片墙单条「重新生成」原样重放（种子除外）
            storage.save_queue_settings(conn, run_id, {
                "provider": "comfyui",
                "workload": workload_name,
                "negative_prompt": req.negative_prompt,
                "aspect_ratio": req.aspect_ratio,
                "resolution": req.resolution,
                "reference_kinds": list(req.reference_kinds),
                "references": [spec.model_dump() for spec in req.references],
                "comfy_url": req.comfy_url,
            })
        ok_count = sum(1 for s in submissions if s.get("ok"))
        return {
            "run_id": run_id,
            "comfy_url": paths.comfy_base_url(req.comfy_url),
            "workload": workload_name,
            "wait": req.wait,
            "succeeded": ok_count,
            "failed": len(submissions) - ok_count,
            "submissions": submissions,
        }

    def _openrouter_reference_paths(
        subject_id: str, reference_kinds: list[str]
    ) -> list[Path]:
        """按勾选顺序取主体图（顺序 = 提示词里的 the first/second… reference image）。

        走预处理过的压缩版（长边 1536 / JPEG q88），与 ComfyUI 上传同一份 ——
        原始 PNG 有 2.4–3.5MB，转 data URL 会让请求体涨到十几 MB。
        """
        paths: list[Path] = []
        seen: set[str] = set()
        subject_dir = subject_images.subject_dir(subject_id)
        for kind in reference_kinds:
            if kind not in subject_images.IMAGE_KINDS or kind in seen:
                continue
            seen.add(kind)
            local = subject_images.find_reference_file(subject_id, kind)
            if local is None:
                raise HTTPException(400, f"参考图不存在：{kind}（请先在主体档案里生成或上传）")
            paths.append(reference_images.prepared_reference(local, subject_dir, kind))
        return paths

    def _resolve_run_references(
        references: list[ReferenceSpec],
        reference_kinds: list[str],
        subject_id: str,
    ) -> list[Path]:
        """推送生图时的参考图 → 本地文件列表。

        新流程（references，adhoc 式来源）优先；没给就回退旧接口的
        主体档案槽位（reference_kinds），老调用不受影响。
        """
        if references:
            paths, _roles, _staged = _reference_paths_from_specs(references, db_path=db_path)
            return paths
        return _openrouter_reference_paths(subject_id, reference_kinds)

    def _openrouter_prompt(item: PromptItem, reference_paths: list[Path]) -> str:
        """条目提示词 → OpenRouter 提示词。

        OpenRouter 没有「标签→图片」绑定语义，参考图靠 input_references 的顺序传，
        所以提示词里的 ``<imageN>`` 要换成序数词（the first reference image…）。
        一张参考图都没有时，指向子句整段摘掉（留着会变成 "as ." 这种残句）。
        """
        if reference_paths:
            return openrouter_image.rewrite_reference_tags(item.prompt)
        return openrouter_image.strip_reference_tags(item.prompt)

    def _openrouter_generate_one(
        result: GenerateResult,
        item: PromptItem,
        *,
        aspect_ratio: str | None,
        resolution: str | None,
        reference_paths: list[Path],
        model: str,
        api_key: str | None,
        base_url: str | None = None,
        seed: int | None,
        quality: str | None = None,
        background: str | None = None,
        output_format: str | None = None,
    ) -> dict[str, Any]:
        """生成一条并落盘；返回 {index, variant_id, ok, status, error?, cost?, generation_id?}。"""
        entry: dict[str, Any] = {
            "index": item.index,
            "variant_id": item.variant_id,
            "ok": False,
            "status": "error",
        }
        try:
            ratio = aspect_ratio or str((item.meta or {}).get("preferred_aspect_ratio") or "")
            # resolution 是合并后的输入（charvar 档位或 provider 枚举值）；
            # 像素档位按模型枚举归一，provider 参数能不能发也由它定
            pixel_tier = openrouter_image.pixel_resolution_tier(model, resolution)
            width, height = comfyui_exporter.dimensions_for_item(
                ratio or "auto", pixel_tier, item, use_model_native=False
            )
            effective_seed = seed if seed is not None else (item.meta or {}).get("subseed")
            op_result = openrouter_image.generate_image(
                prompt=_openrouter_prompt(item, reference_paths),
                width=width,
                height=height,
                model=model,
                api_key=api_key,
                base_url=base_url,
                seed=int(effective_seed) if effective_seed is not None else None,
                reference_paths=reference_paths,
                aspect_ratio=ratio or None,
                resolution=resolution,
                quality=quality,
                background=background,
                output_format=output_format,
            )
            if not op_result.images:
                raise openrouter_image.OpenRouterImageError("OpenRouter 未返回图片")
            data = op_result.images[0]
            suffix = openrouter_image.sniff_image_ext(data)
            assets.save_run_image(result.run_id, item.index, data, suffix)
            entry.update(
                {
                    "ok": True,
                    "status": "done",
                    "cost": op_result.cost,
                    "generation_id": op_result.generation_id,
                    "model": model,
                }
            )
        except openrouter_image.OpenRouterImageError as exc:
            entry["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            entry["error"] = f"{type(exc).__name__}: {exc}"
        return entry

    def _submit_to_openrouter(
        conn,
        result: GenerateResult,
        *,
        aspect_ratio: str | None,
        resolution: str | None,
        reference_paths: list[Path],
        model: str | None,
        seed: int | None,
        quality: str | None = None,
        background: str | None = None,
        output_format: str | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """批量走 OpenRouter 生图：并发 4 路，逐条落盘 + 落库。

        单条失败不中断整批（与 ComfyUI 批量入队同一语义）。
        """
        mcfg = settings_service.openrouter_mode_config(conn)["t2i" if not reference_paths else "i2i"]
        # 模式对齐 ComfyUI：带参考图 = 图片编辑（i2i / edit workflow），否则文生图（t2i）；
        # 参数默认链：请求显式 > 设置页/env 的模式默认，枚举校验留给 openrouter_image
        effective_model = openrouter_image.resolve_model(
            (model or "").strip() or mcfg["model"], mode="i2i" if reference_paths else "t2i"
        )
        effective_resolution = (resolution or "").strip() or mcfg["resolution"]
        effective_quality = (quality or "").strip() or mcfg["quality"]
        effective_output_format = (output_format or "").strip() or mcfg.get("output_format", "")
        creds = settings_service.openrouter_credentials(conn)
        api_key, base_url = creds["api_key"], creds["base_url"]
        entries: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=_OPENROUTER_CONCURRENCY) as pool:
            futures = {
                pool.submit(
                    _openrouter_generate_one,
                    result,
                    item,
                    aspect_ratio=aspect_ratio,
                    resolution=effective_resolution,
                    reference_paths=reference_paths,
                    model=effective_model,
                    api_key=api_key,
                    base_url=base_url,
                    seed=seed,
                    quality=effective_quality,
                    background=background,
                    output_format=effective_output_format,
                ): item
                for item in result.items
            }
            for future in as_completed(futures):
                entries.append(future.result())
        entries.sort(key=lambda e: int(e["index"]))
        storage.save_openrouter_images(conn, result.run_id, entries)
        return effective_model, entries

    @app.post("/runs/{run_id}/openrouter")
    def api_run_openrouter(run_id: str, req: OpenRouterQueueRequest) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            reference_paths = _resolve_run_references(
                req.references, req.reference_kinds, result.subject_id
            )
            model, entries = _submit_to_openrouter(
                conn,
                result,
                aspect_ratio=req.aspect_ratio,
                resolution=req.resolution,
                reference_paths=reference_paths,
                model=req.model,
                seed=req.seed,
                quality=req.quality,
                background=req.background or None,
                output_format=req.output_format or None,
            )
            # 快照本次最终生效的入队参数（含模式默认合并后的参数）：
            # 图片墙单条「重新生成」原样重放（种子除外）
            storage.save_queue_settings(conn, run_id, {
                "provider": "openrouter",
                "model": model,
                "aspect_ratio": req.aspect_ratio,
                "resolution": req.resolution,
                "reference_kinds": list(req.reference_kinds),
                "references": [spec.model_dump() for spec in req.references],
                "quality": req.quality,
                "background": req.background,
                "output_format": req.output_format,
            })
        ok_count = sum(1 for e in entries if e.get("ok"))
        return {
            "run_id": run_id,
            "provider": "openrouter",
            "model": model,
            "succeeded": ok_count,
            "failed": len(entries) - ok_count,
            "items": entries,
        }

    def _dreamina_generate_one(
        result: GenerateResult,
        item: PromptItem,
        *,
        aspect_ratio: str | None,
        resolution: str,
        reference_paths: list[Path],
        model: str,
    ) -> dict[str, Any]:
        """生成一条即梦图并落盘；返回 {index, variant_id, ok, status, error?, submit_id?}。"""
        entry: dict[str, Any] = {
            "index": item.index,
            "variant_id": item.variant_id,
            "ok": False,
            "status": "error",
        }
        import shutil

        try:
            ratio = aspect_ratio or str((item.meta or {}).get("preferred_aspect_ratio") or "")
            if ratio in ("", "auto"):
                ratio = "3:4"  # 即梦没有 auto：退到 charvar 默认档
            # 提示词处理与 OpenRouter 通路一致：<imageN> 有参考图换序数词，无参考图摘掉
            prompt = (
                openrouter_image.rewrite_reference_tags(item.prompt)
                if reference_paths
                else openrouter_image.strip_reference_tags(item.prompt)
            )
            download_dir = assets.original_dir(result.run_id).parent / f"_dreamina_dl_{item.index}"
            try:
                dm_result = dreamina_image.generate(
                    prompt=prompt,
                    download_dir=download_dir,
                    resolution=resolution,
                    model=model,
                    ratio=ratio,
                    reference_paths=reference_paths or None,
                )
                if not dm_result.images:
                    raise dreamina_image.DreaminaCliError("即梦任务成功但未落盘图片")
                # 先把产物字节拷出来，再清临时下载目录
                data = dm_result.images[0].read_bytes()
            finally:
                shutil.rmtree(download_dir, ignore_errors=True)
            suffix = openrouter_image.sniff_image_ext(data)
            if suffix == ".bin":
                raise dreamina_image.DreaminaCliError("即梦返回的不是可识别的图片格式")
            assets.save_run_image(result.run_id, item.index, data, suffix)
            entry.update(
                {
                    "ok": True,
                    "status": "done",
                    "submit_id": dm_result.submit_id,
                    "width": dm_result.width,
                    "height": dm_result.height,
                    "model": model,
                }
            )
        except dreamina_image.DreaminaImageError as exc:
            entry["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            entry["error"] = f"{type(exc).__name__}: {exc}"
        return entry

    def _submit_to_dreamina(
        conn,
        result: GenerateResult,
        *,
        aspect_ratio: str | None,
        resolution: str | None,
        reference_paths: list[Path],
        model: str | None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """批量走即梦生图：小并发（_DREAMINA_CONCURRENCY），逐条落盘。

        单条失败不中断整批（与 OpenRouter 批量同一语义）；每张消耗即梦积分/权益。
        """
        mcfg = settings_service.dreamina_config(conn)
        effective_model = (model or "").strip() or mcfg["model"]
        effective_resolution = (resolution or "").strip() or mcfg["resolution"]
        entries: list[dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=_DREAMINA_CONCURRENCY) as pool:
            futures = {
                pool.submit(
                    _dreamina_generate_one,
                    result,
                    item,
                    aspect_ratio=aspect_ratio,
                    resolution=effective_resolution,
                    reference_paths=reference_paths,
                    model=effective_model,
                ): item
                for item in result.items
            }
            for future in as_completed(futures):
                entries.append(future.result())
        entries.sort(key=lambda e: int(e["index"]))
        return effective_model, entries

    @app.post("/runs/{run_id}/dreamina")
    def api_run_dreamina(run_id: str, req: DreaminaQueueRequest) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            reference_paths = _resolve_run_references(
                req.references, req.reference_kinds, result.subject_id
            )
            model, entries = _submit_to_dreamina(
                conn,
                result,
                aspect_ratio=req.aspect_ratio,
                resolution=req.resolution,
                reference_paths=reference_paths,
                model=req.model,
            )
            # 快照本次最终生效的入队参数（图片墙单条「重新生成」原样重放，种子除外）
            storage.save_queue_settings(conn, run_id, {
                "provider": "dreamina",
                "model": model,
                "aspect_ratio": req.aspect_ratio,
                "resolution": req.resolution,
                "reference_kinds": list(req.reference_kinds),
                "references": [spec.model_dump() for spec in req.references],
            })
        ok_count = sum(1 for e in entries if e.get("ok"))
        return {
            "run_id": run_id,
            "provider": "dreamina",
            "model": model,
            "succeeded": ok_count,
            "failed": len(entries) - ok_count,
            "items": entries,
        }

    @app.get("/openrouter/models")
    def api_openrouter_models(refresh: bool = False) -> dict[str, Any]:
        """模型清单。``refresh=true`` 强制重新拉取并覆盖本地缓存。

        默认读本地缓存（``data/openrouter/api-response.json``），模型换了才需要
        手动刷新一次 —— 清单是参数能力的唯一标准来源。
        """
        try:
            if refresh:
                with _db() as conn:
                    creds = settings_service.openrouter_credentials(conn)
                openrouter_image.list_models(
                    force_refresh=True,
                    api_key=creds["api_key"],
                    base_url=creds["base_url"],
                )
            return {"models": openrouter_image.model_choices()}
        except openrouter_image.OpenRouterImageError as exc:
            raise HTTPException(502, f"读 OpenRouter 模型清单失败：{exc}") from exc

    @app.get("/openrouter/capabilities")
    def api_openrouter_capabilities(model: str) -> dict[str, Any]:
        """某模型的能力：清单声明 + 探测缓存。

        前端据此动态生成面板（画幅档位 / 质量档 / 参考图开关）——
        声明为空或缺项的模型（如 muse-image）走实际能力，而不是硬编码。
        """
        caps = openrouter_image.model_capabilities(model)
        return {
            "model": caps.model_id,
            "declared": sorted(caps.declared),
            "allowed": sorted(caps.allowed),
            "rejected": sorted(caps.rejected),
            "aspect_ratios": list(caps.aspect_ratios),
            "resolutions": list(caps.resolutions),
            "qualities": list(caps.qualities),
            "backgrounds": list(caps.backgrounds),
            "output_formats": list(caps.output_formats),
            "supports_references": caps.supports_refs,
        }

    # ---- 图片页（跨项目调用同一通路的网页入口） ----

    def _adhoc_reference_paths(
        references: list[AdhocReferenceSpec],
    ) -> tuple[list[Path], list[str]]:
        """参考图 spec → 本地路径列表（+ 暂存 id 列表，出图成功后清理）。

        只认六种来源：上传暂存的（staged_id）、主体档案里的（subject_id + kind）、
        图片页「最近生成」的原图（run_id，文件名由服务端从该 run 目录取）、
        姿势库（pose_id + angle + source）、人脸库（face_id + source）、
        服饰库（costume_id + source）。
        不接受任意路径 —— 那是把文件读权限开给了浏览器。
        """
        paths_found: list[Path] = []
        staged_ids: list[str] = []
        for spec in references:
            if spec.staged_id:
                try:
                    paths_found.append(adhoc_service.staged_reference(spec.staged_id))
                except adhoc_service.AdhocError as exc:
                    raise HTTPException(400, str(exc)) from exc
                staged_ids.append(spec.staged_id)
                continue
            if spec.subject_id and spec.kind:
                _require_subject(spec.subject_id)
                if spec.kind not in subject_images.IMAGE_KINDS:
                    raise HTTPException(
                        400, f"未知图片类型：{spec.kind}（支持 {'/'.join(subject_images.IMAGE_KINDS)}）"
                    )
                local = subject_images.find_reference_file(spec.subject_id, spec.kind)
                if local is None:
                    raise HTTPException(
                        400, f"参考图不存在：{spec.subject_id} / {spec.kind}（请先在主体档案里生成或上传）"
                    )
                # 走预处理过的压缩版（长边 1536 / JPEG q88），与 ComfyUI 上传同一份
                subject_dir = subject_images.subject_dir(spec.subject_id)
                paths_found.append(
                    reference_images.prepared_reference(local, subject_dir, spec.kind)
                )
                continue
            if spec.run_id:
                # 最近生成的原图：run_id 过 adhoc 自己的严格正则（挡 ".."），
                # 文件从该 run 的 original/ 目录按落盘布局定 —— 不收浏览器给的路径
                try:
                    paths_found.append(adhoc_service.original_file(spec.run_id))
                except FileNotFoundError as exc:
                    raise HTTPException(400, str(exc)) from exc
                except adhoc_service.AdhocError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.pose_id:
                # 姿势库的无细节灰人偶（线稿/深度图）：预处理压缩版与两条生图通路共用
                try:
                    paths_found.append(
                        poses_service.prepared_reference_file(
                            spec.pose_id, spec.angle, db_path, source=spec.pose_source()
                        )
                    )
                except poses_service.PoseError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.face_id:
                # 人脸库的 AI 架构人物参考图：预处理压缩版与两条生图通路共用
                try:
                    paths_found.append(
                        faces_service.prepared_reference_file(
                            spec.face_id, db_path, source=spec.face_source()
                        )
                    )
                except faces_service.FaceError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.costume_id:
                # 服饰库的服装参考图：纯文本条目（无图）在 prepared_reference_file 里报错
                try:
                    paths_found.append(
                        costumes_service.prepared_reference_file(
                            f"{spec.costume_source()}/{spec.costume_id}", db_path
                        )
                    )
                except costumes_service.CostumeError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            raise HTTPException(
                400,
                "参考图缺少来源（staged_id、subject_id + kind、run_id、pose_id + angle、"
                "face_id 或 costume_id + source）",
            )
        return paths_found, staged_ids

    @app.post("/adhoc/compose")
    def api_adhoc_compose(req: adhoc_compose_service.ComposeRequest) -> dict[str, Any]:
        """拼装库组合工作流的提示词（五种构成的四工作流模式；自由生图不经拼装）。

        编排与校验在 ``charvar.adhoc_compose``（文案来自 pose_prompt，与 CLI
        ``pose prompt`` / ``costume prompt`` 同源）；返回 prompt + 参考图规格
        （顺序即 ``<image1>``…）+ meta。出图把两者原样发 ``/adhoc/generate``。
        """
        with _db() as conn:
            try:
                result = adhoc_compose_service.compose(conn, req)
            except adhoc_compose_service.ComposeError as exc:
                raise HTTPException(400, str(exc)) from exc
        return result

    @app.post("/adhoc/references")
    def api_adhoc_reference_upload(file: UploadFile) -> dict[str, Any]:
        """上传一张参考图 → 暂存并返回 id（出图时按 id 取）。"""
        data = file.file.read()
        try:
            path = adhoc_service.save_staged_reference(data, file.filename or "")
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
        # 顺带清掉过期的暂存图（用户传了没出图就走了的那些）
        adhoc_service.prune_staged_references()
        return {"id": path.stem, "name": file.filename or path.name, "path": str(path)}

    @app.delete("/adhoc/references/{ref_id}")
    def api_adhoc_reference_delete(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_service.staged_reference(ref_id).unlink(missing_ok=True)
        except adhoc_service.AdhocError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/adhoc/reference/{ref_id}")
    def api_adhoc_reference_file(ref_id: str) -> FileResponse:
        """暂存参考图的预览（出图成功后会被清掉，404 是正常的）。"""
        try:
            return FileResponse(adhoc_service.staged_reference(ref_id))
        except adhoc_service.AdhocError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/adhoc/generate")
    def api_adhoc_generate(req: AdhocGenerateRequest) -> dict[str, Any]:
        """图片：给一段提示词出一张图。

        走的是 CLI ``charvar image`` 同一套（``charvar.adhoc``），不落 runs 表。
        """
        reference_paths, staged_ids = _adhoc_reference_paths(req.references)
        adhoc_req = adhoc_service.AdhocRequest(
            prompt=req.prompt,
            backend=req.backend,
            negative_prompt=req.negative_prompt,
            reference_paths=reference_paths,
            aspect_ratio=req.aspect_ratio,
            resolution=req.resolution,
            seed=req.seed,
            model=req.model,
            quality=req.quality,
            background=req.background,
            output_format=req.output_format,
            comfy_url=req.comfy_url,
            workflow=req.workflow,
            wait=req.wait,
        )
        try:
            result = adhoc_service.generate(adhoc_req, db_path)
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 后端出图失败统一转 502
            raise HTTPException(502, f"生图失败：{exc}") from exc
        # 暂存参考图用完了就清掉（失败时保留，方便重试）
        if result.status == "ready":
            adhoc_service.clear_staged_references(staged_ids)
        payload = result.model_dump()
        run_id = Path(result.manifest_path).parent.name if result.manifest_path else ""
        payload["run_id"] = run_id
        payload["image_url"] = f"/adhoc/{run_id}/image" if run_id else ""
        payload["thumb_url"] = f"/adhoc/{run_id}/thumb" if run_id else ""
        return payload

    @app.get("/adhoc")
    def api_adhoc_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        q: str = Query("", description="搜索词（空白分词 AND；匹配提示词/run_id/日期/seed/模型/供应商…）"),
        backend: str = Query("", description="按供应商筛（comfyui / openrouter / dreamina；空=全部）"),
        favorite: bool = Query(False, description="只看已收藏"),
        exclude_failed: bool = Query(False, description="隐藏失败记录（status=error）"),
    ) -> list[dict[str, Any]]:
        """最近的 图片记录（读 manifest.json；不落 runs 表），支持搜索/供应商/收藏/隐藏失败筛选。

        列表本体保持裸数组（老调用方不受影响）；总数走 X-Total-Count 响应头（过滤后），给「最近生成」翻页。
        记录带 favorited（adhoc_favorites 用户层表）。
        """
        with _db() as conn:
            favorites = adhoc_service.favorite_run_ids(conn)
        response.headers["X-Total-Count"] = str(
            adhoc_service.count_recent(
                q=q, backend=backend, favorite_only=favorite,
                exclude_failed=exclude_failed, favorites=favorites,
            )
        )
        return adhoc_service.list_recent(
            limit, offset, q=q, backend=backend, favorite_only=favorite,
            exclude_failed=exclude_failed, favorites=favorites,
        )

    @app.get("/adhoc/{run_id}/image")
    def api_adhoc_image(run_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_service.original_file(run_id))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/adhoc/{run_id}/thumb")
    def api_adhoc_thumb(run_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_service.thumb_file(run_id), media_type="image/webp")
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/adhoc/{run_id}/image.webp")
    def api_adhoc_image_webp(run_id: str, download: bool = Query(False)) -> FileResponse:
        """WebP 版原图（原尺寸，按需生成）。作为其他平台的参考图用 —— 缩略图太小。"""
        try:
            path = adhoc_service.webp_file(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 原图坏了转不动 WebP → 500
            raise HTTPException(500, f"WebP 转换失败：{exc}") from exc
        headers = None
        if download:
            headers = {
                "Content-Disposition": f'attachment; filename="{run_id}.webp"'
            }
        return FileResponse(path, media_type="image/webp", headers=headers)

    @app.get("/adhoc/{run_id}/manifest")
    def api_adhoc_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_service.run_dir(run_id) / "manifest.json"
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/adhoc/{run_id}")
    def api_adhoc_run_delete(run_id: str) -> dict[str, Any]:
        """删一条图片生成记录（产物目录整个移除，含 manifest；不可恢复）。"""
        try:
            adhoc_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_service.AdhocError as exc:
            raise HTTPException(400, str(exc)) from exc
        with _db() as conn:
            adhoc_service.clear_favorite(conn, run_id)
        return {"ok": True, "deleted": run_id}

    @app.post("/adhoc/{run_id}/favorite")
    def api_adhoc_favorite_post(run_id: str) -> dict[str, Any]:
        """收藏 / 取消收藏（切换；adhoc_favorites 用户层，不写 manifest）。"""
        with _db() as conn:
            try:
                result = adhoc_service.toggle_favorite(conn, run_id)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc
            except adhoc_service.AdhocError as exc:
                raise HTTPException(400, str(exc)) from exc
        return {"favorited": result["favorite"]}

    # ---- 视频（charvar.adhoc_video：web 与 CLI charvar video 同一通路） ----
    # 注意路由声明顺序：字面路径（/videos/models、/videos/references…）必须在
    # /videos/{run_id}/… 之前，否则 run_id 通配会把它们吞掉。

    def _video_reference_spec_paths(
        specs: list[AdhocReferenceSpec],
    ) -> tuple[list[Path], list[str]]:
        """参考图 spec → 本地路径列表（+ 暂存 id 列表，成片 ready 后清理）。

        与 /adhoc 的 `_adhoc_reference_paths` 同一套规则：只认上传暂存（staged_id）、
        主体档案就绪图（subject_id + kind）、图片页「最近生成」的原图（run_id）、
        姿势库（pose_id + angle + source）、人脸库（face_id + source）、
        服饰库（costume_id + source），**不接受任意路径** —— 那是把文件读权限
        开给了浏览器。暂存池走 adhoc_video 自己的（出图/出片各自清理，互不误删）。
        """
        paths_found: list[Path] = []
        staged_ids: list[str] = []
        for spec in specs:
            if spec.staged_id:
                try:
                    paths_found.append(adhoc_video_service.staged_reference(spec.staged_id))
                except adhoc_video_service.AdhocVideoError as exc:
                    raise HTTPException(400, str(exc)) from exc
                staged_ids.append(spec.staged_id)
                continue
            if spec.subject_id and spec.kind:
                _require_subject(spec.subject_id)
                if spec.kind not in subject_images.IMAGE_KINDS:
                    raise HTTPException(
                        400, f"未知图片类型：{spec.kind}（支持 {'/'.join(subject_images.IMAGE_KINDS)}）"
                    )
                local = subject_images.find_reference_file(spec.subject_id, spec.kind)
                if local is None:
                    raise HTTPException(
                        400,
                        f"参考图不存在：{spec.subject_id} / {spec.kind}（请先在主体档案里生成或上传）",
                    )
                # 走预处理过的压缩版（长边 1536 / JPEG q88），与出图通路同一份
                subject_dir = subject_images.subject_dir(spec.subject_id)
                paths_found.append(
                    reference_images.prepared_reference(local, subject_dir, spec.kind)
                )
                continue
            if spec.run_id:
                # 图片页最近生成的原图：run_id 过严格正则，文件名服务端定
                try:
                    paths_found.append(adhoc_service.original_file(spec.run_id))
                except FileNotFoundError as exc:
                    raise HTTPException(400, str(exc)) from exc
                except adhoc_service.AdhocError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.pose_id:
                # 姿势库的无细节灰人偶（线稿/深度图）：预处理压缩版与出图通路共用
                try:
                    paths_found.append(
                        poses_service.prepared_reference_file(
                            spec.pose_id, spec.angle, db_path, source=spec.pose_source()
                        )
                    )
                except poses_service.PoseError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.face_id:
                # 人脸库的 AI 架构人物参考图：预处理压缩版与出图通路共用
                try:
                    paths_found.append(
                        faces_service.prepared_reference_file(
                            spec.face_id, db_path, source=spec.face_source()
                        )
                    )
                except faces_service.FaceError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.costume_id:
                # 服饰库的服装参考图：纯文本条目（无图）在 prepared_reference_file 里报错
                try:
                    paths_found.append(
                        costumes_service.prepared_reference_file(
                            f"{spec.costume_source()}/{spec.costume_id}", db_path
                        )
                    )
                except costumes_service.CostumeError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            raise HTTPException(
                400,
                "参考图缺少来源（staged_id、subject_id + kind、run_id、pose_id、face_id 或 costume_id）",
            )
        return paths_found, staged_ids

    @app.get("/videos/models")
    def api_video_models(refresh: bool = Query(False)) -> dict[str, Any]:
        """视频模型目录（每模型的时长/分辨率/画幅枚举 + 价格 SKU；缓存本地 JSON）。"""
        try:
            with _db() as conn:
                creds = settings_service.openrouter_credentials(conn)
            data = openrouter_video.list_models(
                force_refresh=refresh, api_key=creds["api_key"], base_url=creds["base_url"]
            )
        except openrouter_video.OpenRouterVideoError as exc:
            raise HTTPException(502, f"读视频模型目录失败：{exc}") from exc
        models: list[dict[str, Any]] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            models.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "supported_durations": item.get("supported_durations"),
                    "supported_resolutions": item.get("supported_resolutions"),
                    "supported_aspect_ratios": item.get("supported_aspect_ratios"),
                    "supported_frame_images": item.get("supported_frame_images"),
                    "seed": bool(item.get("seed")),
                    # 音频参考（audio_url；目录无声明字段，id 含 avatar 判 —— heygen avatar 系）
                    "supports_audio": openrouter_video.supports_audio_ref(str(item.get("id") or "")),
                    "pricing_skus": item.get("pricing_skus") or {},
                    # 实测价缓存（成片 usage.cost 折算的每秒实收率；估算优先用它）
                    "learned_rates": openrouter_video.learned_rates_for(str(item.get("id") or "")),
                }
            )
        with _db() as conn:
            default_model = settings_service.openrouter_video_config(conn)["model"]
        # 目录顺序多 provider 混排，下拉展示统一按 id 排序（缓存 JSON 保持上游原样）
        models.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
        return {"data": models, "default_model": default_model}

    @app.post("/videos/references")
    def api_video_reference_upload(file: UploadFile) -> dict[str, Any]:
        """上传一张参考图/首帧图 → 暂存并返回 id（提交作业时按 id 取）。"""
        data = file.file.read()
        try:
            path = adhoc_video_service.save_staged_reference(data, file.filename or "")
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        # 顺带清掉过期的暂存图（用户传了没出片就走了的那些）
        adhoc_video_service.prune_staged_references()
        return {"id": path.stem, "name": file.filename or path.name, "path": str(path)}

    @app.delete("/videos/references/{ref_id}")
    def api_video_reference_delete(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_video_service.staged_reference(ref_id).unlink(missing_ok=True)
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/videos/reference/{ref_id}")
    def api_video_reference_file(ref_id: str) -> FileResponse:
        """暂存参考图的预览（提交成功并成片后会被清掉，404 是正常的）。"""
        try:
            return FileResponse(adhoc_video_service.staged_reference(ref_id))
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/videos/video-references")
    def api_video_reference_upload_video(file: UploadFile) -> dict[str, Any]:
        """上传一条参考视频 → 暂存并返回 id（input_references 的 video_url；Seedance gen2+）。"""
        data = file.file.read()
        try:
            path = adhoc_video_service.save_staged_video_reference(data, file.filename or "")
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        adhoc_video_service.prune_staged_video_references()
        return {"id": path.stem, "name": file.filename or path.name, "path": str(path)}

    @app.delete("/videos/video-references/{ref_id}")
    def api_video_reference_delete_video(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_video_service.staged_video_reference(ref_id).unlink(missing_ok=True)
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/videos/video-reference/{ref_id}")
    def api_video_reference_file_video(ref_id: str) -> FileResponse:
        """暂存参考视频的预览/试放（提交成功并成片后会被清掉，404 是正常的）。"""
        try:
            return FileResponse(adhoc_video_service.staged_video_reference(ref_id))
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/videos/audio-references")
    def api_video_reference_upload_audio(file: UploadFile) -> dict[str, Any]:
        """上传一段音频参考 → 暂存并返回 id（input_references 的 audio_url；heygen avatar 系）。"""
        data = file.file.read()
        try:
            path = adhoc_video_service.save_staged_audio_reference(data, file.filename or "")
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        adhoc_video_service.prune_staged_audio_references()
        return {"id": path.stem, "name": file.filename or path.name, "path": str(path)}

    @app.delete("/videos/audio-references/{ref_id}")
    def api_video_reference_delete_audio(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_video_service.staged_audio_reference(ref_id).unlink(missing_ok=True)
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/videos/audio-reference/{ref_id}")
    def api_video_reference_file_audio(ref_id: str) -> FileResponse:
        """暂存音频参考的试放（提交成功并成片后会被清掉，404 是正常的）；媒体类型按魔数判。"""
        try:
            path = adhoc_video_service.staged_audio_reference(ref_id)
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(404, str(exc)) from exc
        try:
            media_type = openrouter_video.sniff_audio_ref(path)
        except openrouter_video.OpenRouterVideoError:
            media_type = "application/octet-stream"
        return FileResponse(path, media_type=media_type)

    @app.post("/videos/generate")
    def api_video_generate(req: VideoGenerateRequest) -> dict[str, Any]:
        """视频：给一段提示词出一段视频（异步作业，提交即返回）。

        走的是 CLI ``charvar video`` 同一套（``charvar.adhoc_video``），不落 runs 表。
        """
        reference_paths, staged_ids = _video_reference_spec_paths(req.references)
        first_frames, first_staged = (
            _video_reference_spec_paths([req.first_frame]) if req.first_frame else ([], [])
        )
        last_frames, last_staged = (
            _video_reference_spec_paths([req.last_frame]) if req.last_frame else ([], [])
        )
        video_ref_paths: list[Path] = []
        video_staged_ids: list[str] = []
        for spec in req.video_references:
            try:
                video_ref_paths.append(adhoc_video_service.staged_video_reference(spec.staged_id))
            except adhoc_video_service.AdhocVideoError as exc:
                raise HTTPException(400, str(exc)) from exc
            video_staged_ids.append(spec.staged_id)
        audio_path: Path | None = None
        audio_staged_ids: list[str] = []
        if req.audio is not None:
            try:
                audio_path = adhoc_video_service.staged_audio_reference(req.audio.staged_id)
            except adhoc_video_service.AdhocVideoError as exc:
                raise HTTPException(400, str(exc)) from exc
            audio_staged_ids.append(req.audio.staged_id)
        video_req = adhoc_video_service.VideoRequest(
            prompt=req.prompt,
            backend=req.backend,
            model=(req.model or "").strip() or None,
            duration=req.duration,
            resolution=(req.resolution or "").strip() or None,
            aspect_ratio=req.aspect_ratio,
            seed=req.seed,
            first_frame=first_frames[0] if first_frames else None,
            last_frame=last_frames[0] if last_frames else None,
            reference_paths=reference_paths,
            reference_video_paths=video_ref_paths,
            audio_path=audio_path,
            wait=False,
            staged_ref_ids=staged_ids + first_staged + last_staged,
            staged_video_ref_ids=video_staged_ids,
            staged_audio_ref_ids=audio_staged_ids,
        )
        try:
            result = adhoc_video_service.generate(video_req, db_path)
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 提交失败统一转 502
            raise HTTPException(502, f"视频提交失败：{exc}") from exc
        payload = result.model_dump()
        payload["status_url"] = f"/videos/{result.run_id}/status"
        return payload

    @app.get("/videos/{run_id}/status")
    def api_video_status(run_id: str) -> dict[str, Any]:
        """查一次作业状态并把成片收下来（前端每 8s 轮询；ready 后不再打 OpenRouter）。"""
        try:
            summary = adhoc_video_service.refresh(run_id, db_path)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        if summary.get("status") == "ready":
            summary["video_url"] = f"/videos/{run_id}/video"
            summary["poster_url"] = f"/videos/{run_id}/poster"
        return summary

    @app.get("/videos")
    def api_video_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        """最近的 视频记录（读 manifest.json；不落 runs 表）。

        列表本体保持裸数组（老调用方不受影响）；总数走 X-Total-Count 响应头，给「最近生成」翻页。
        """
        response.headers["X-Total-Count"] = str(adhoc_video_service.count_recent())
        return adhoc_video_service.list_recent(limit, offset)

    @app.get("/videos/{run_id}/video")
    def api_video_file(run_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_video_service.video_file(run_id))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/videos/{run_id}/poster")
    def api_video_poster(run_id: str) -> FileResponse:
        try:
            return FileResponse(
                adhoc_video_service.poster_file(run_id), media_type="image/jpeg"
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/videos/{run_id}/manifest")
    def api_video_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_video_service.run_dir(run_id) / "manifest.json"
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/videos/{run_id}")
    def api_video_run_delete(run_id: str) -> dict[str, Any]:
        """删一条视频生成记录（成片/海报帧/manifest 整目录移除；作业在跑时拒绝）。"""
        try:
            adhoc_video_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    @app.post("/videos/{run_id}/copy")
    def api_video_copy(run_id: str) -> dict[str, Any]:
        """给该视频 run 生成一套发布文案（标题/简介/话题），结果写进 manifest["copy"]。"""
        try:
            manifest = adhoc_video_service.read_manifest(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_video_service.AdhocVideoError as exc:
            raise HTTPException(400, str(exc)) from exc
        prompt = str((manifest.get("request") or {}).get("prompt") or "").strip()
        if not prompt:
            raise HTTPException(400, "该视频记录没有提示词，无法生成文案")
        with _db() as conn:
            config = settings_service.llm_overrides(conn)
        try:
            copy = social_copy.generate_copy(video_prompt=prompt, config=config)
        except llm.LLMError as exc:
            raise HTTPException(502, f"LLM 生成文案失败：{exc}") from exc
        except (ValueError, TypeError) as exc:
            raise HTTPException(502, f"LLM 文案输出不合格：{exc}") from exc
        return adhoc_video_service.save_copy(run_id, copy)

    # ---- 放大（charvar.adhoc_upscale：web 与 CLI charvar upscale 同一通路） ----
    # 同 /videos 的路由纪律：字面路径必须放在 {run_id} 通配可用到它们之前；
    # 这里 /upscales/upload 单段不会撞 /upscales/{run_id}/xxx 双段，仍按纪律归组。

    @app.post("/upscales/upload")
    def api_upscale_input_upload(file: UploadFile) -> dict[str, Any]:
        """上传一段要放大的输入（视频或图片）→ 暂存并返回 id（≤200MB，按魔数判格式）。"""
        data = file.file.read()
        try:
            path = adhoc_upscale_service.save_staged_input(data, file.filename or "")
            media = adhoc_upscale_service.detect_media(path)
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc
        adhoc_upscale_service.prune_staged_inputs()
        return {
            "id": path.stem,
            "name": path.name,
            "size": path.stat().st_size,
            "media": media,
        }

    @app.delete("/upscales/upload/{ref_id}")
    def api_upscale_input_delete(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_upscale_service.staged_input(ref_id).unlink(missing_ok=True)
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/upscales/upload/{ref_id}")
    def api_upscale_input_file(ref_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_upscale_service.staged_input(ref_id))
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/upscales/generate")
    def api_upscale_generate(req: UpscaleGenerateRequest) -> dict[str, Any]:
        """放大：给视频/图片放大到目标档位（异步作业，提交即返回）。

        走的是 CLI ``charvar upscale`` 同一套（``charvar.adhoc_upscale``），不落 runs 表。
        """
        sources = [bool(req.staged_id), bool(req.video_run_id), bool(req.image_run_id)]
        if sum(sources) != 1:
            raise HTTPException(400, "staged_id / video_run_id / image_run_id 必须三选一（只给一个，二选一以上都拒）")
        if req.staged_id:
            try:
                input_path = adhoc_upscale_service.staged_input(req.staged_id)
            except adhoc_upscale_service.UpscaleError as exc:
                raise HTTPException(400, str(exc)) from exc
            input_label = ""
        elif req.video_run_id:
            # 来源是 视频产片：run_id 过严格正则后从落盘布局取真实路径
            try:
                adhoc_video_service.run_dir(req.video_run_id)
            except adhoc_video_service.AdhocVideoError as exc:
                raise HTTPException(400, str(exc)) from exc
            try:
                input_path = adhoc_video_service.video_file(req.video_run_id)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc
            input_label = req.video_run_id
        else:
            # 来源是 图片产片（/adhoc run）：同样只认 id，严格正则 + 落盘布局解析
            try:
                adhoc_service.run_dir(req.image_run_id)
                input_path = adhoc_service.original_file(req.image_run_id)
            except FileNotFoundError as exc:
                raise HTTPException(404, str(exc)) from exc
            except adhoc_service.AdhocError as exc:
                raise HTTPException(400, str(exc)) from exc
            input_label = req.image_run_id
        with _db() as conn:
            defaults = settings_service.get_settings(conn).upscale
        backend = (req.backend or "").strip().lower() or defaults.backend
        # target 空串 = 模块按媒体（视频/图片）各取设置页默认
        target = (req.target or "").strip().lower()
        upscale_req = adhoc_upscale_service.UpscaleRequest(
            backend=backend,  # type: ignore[arg-type]
            input_path=input_path,
            input_label=input_label,
            target=target,
            seed=req.seed,
            wait=False,
            staged_input_id=req.staged_id,
        )
        try:
            result = adhoc_upscale_service.generate(upscale_req, db_path)
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 提交失败统一转 502
            raise HTTPException(502, f"放大提交失败：{exc}") from exc
        payload = result.model_dump()
        payload["status_url"] = f"/upscales/{result.run_id}/status"
        return payload

    @app.get("/upscales")
    def api_upscale_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
        media: str = Query("", description="按媒体筛（video / image；空=全部）"),
    ) -> list[dict[str, Any]]:
        """最近的 放大记录（读 manifest.json；不落 runs 表），可按媒体过滤。

        列表本体保持裸数组；总数走 X-Total-Count 响应头，给「最近生成」翻页。
        """
        response.headers["X-Total-Count"] = str(adhoc_upscale_service.count_recent(media))
        return adhoc_upscale_service.list_recent(limit, offset, media=media)

    @app.get("/upscales/{run_id}/status")
    def api_upscale_status(run_id: str) -> dict[str, Any]:
        """查一次放大作业状态并收片（前端每 8s 轮询；ready/failed 后不再打上游）。"""
        try:
            summary = adhoc_upscale_service.refresh(run_id, db_path)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc
        if summary.get("status") == "ready":
            if summary.get("media") == "image":
                summary["image_url"] = f"/upscales/{run_id}/image"
                summary["thumb_url"] = f"/upscales/{run_id}/thumb"
            else:
                summary["video_url"] = f"/upscales/{run_id}/video"
                summary["poster_url"] = f"/upscales/{run_id}/poster"
        return summary

    @app.get("/upscales/{run_id}/video")
    def api_upscale_file(run_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_upscale_service.video_file(run_id))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/upscales/{run_id}/poster")
    def api_upscale_poster(run_id: str) -> FileResponse:
        try:
            return FileResponse(
                adhoc_upscale_service.poster_file(run_id), media_type="image/jpeg"
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/upscales/{run_id}/image")
    def api_upscale_image(run_id: str) -> FileResponse:
        try:
            return FileResponse(adhoc_upscale_service.image_file(run_id))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/upscales/{run_id}/thumb")
    def api_upscale_thumb(run_id: str) -> FileResponse:
        try:
            return FileResponse(
                adhoc_upscale_service.thumb_file(run_id), media_type="image/webp"
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/upscales/{run_id}/manifest")
    def api_upscale_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_upscale_service.run_dir(run_id) / "manifest.json"
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/upscales/{run_id}")
    def api_upscale_run_delete(run_id: str) -> dict[str, Any]:
        """删一条放大记录（成片/manifest 整目录移除；作业在跑时拒绝）。"""
        try:
            adhoc_upscale_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_upscale_service.UpscaleError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    # ---- 语音（charvar.adhoc_tts：web 与 CLI charvar tts 同一通路） ----
    # 同步生成（与视频的异步作业不同）：/tts/generate 等音频字节返回后再响应，
    # 没有 status 轮询。与 /videos 同款路由声明纪律：字面路径（/tts/models、/tts）
    # 必须在 /tts/{run_id}/… 之前，否则 run_id 通配会把它们吞掉。

    _AUDIO_MEDIA_TYPES = {
        "wav": "audio/wav",
        "mp3": "audio/mpeg",
        "ogg": "audio/ogg",
        "flac": "audio/flac",
    }

    @app.get("/tts/models")
    def api_tts_models(refresh: bool = Query(False)) -> dict[str, Any]:
        """语音模型目录（每模型的 voice 枚举 + 目录价；缓存本地 JSON）。"""
        try:
            with _db() as conn:
                creds = settings_service.openrouter_credentials(conn)
            data = openrouter_tts.list_models(
                force_refresh=refresh, api_key=creds["api_key"], base_url=creds["base_url"]
            )
        except openrouter_tts.OpenRouterTtsError as exc:
            raise HTTPException(502, f"读语音模型目录失败：{exc}") from exc
        models: list[dict[str, Any]] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            models.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "supported_voices": item.get("supported_voices") or [],
                    "pricing": item.get("pricing") or {},
                }
            )
        with _db() as conn:
            default_model = settings_service.openrouter_tts_config(conn)["model"]
        # 目录顺序多 provider 混排，下拉展示统一按 id 排序（缓存 JSON 保持上游原样）
        models.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
        return {"data": models, "default_model": default_model}

    @app.post("/tts/generate")
    def api_tts_generate(req: TtsGenerateRequest) -> dict[str, Any]:
        """语音：给一段文本出一行语音（同步，等音频字节返回）。

        走的是 CLI ``charvar tts`` 同一套（``charvar.adhoc_tts``），不落 runs 表。
        """
        tts_req = adhoc_tts_service.TtsRequest(
            text=req.text,
            model=(req.model or "").strip() or None,
            voice=(req.voice or "").strip(),
            response_format=(req.response_format or "").strip(),
        )
        try:
            result = adhoc_tts_service.generate(tts_req, db_path)
        except adhoc_tts_service.AdhocTtsError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 网络/后端异常统一转 502
            raise HTTPException(502, f"语音合成失败：{exc}") from exc
        payload = result.model_dump()
        payload["audio_url"] = f"/tts/{result.run_id}/audio"
        return payload

    @app.get("/tts")
    def api_tts_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        """最近的 语音记录（读 manifest.json；不落 runs 表）。

        列表本体保持裸数组（老调用方不受影响）；总数走 X-Total-Count 响应头，给「最近生成」翻页。
        """
        response.headers["X-Total-Count"] = str(adhoc_tts_service.count_recent())
        return adhoc_tts_service.list_recent(limit, offset)

    @app.get("/tts/{run_id}/audio")
    def api_tts_audio(run_id: str) -> FileResponse:
        try:
            path = adhoc_tts_service.audio_file(run_id)
        except adhoc_tts_service.AdhocTtsError as exc:
            raise HTTPException(400, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        media_type = _AUDIO_MEDIA_TYPES.get(
            path.suffix.lower().lstrip("."), "application/octet-stream"
        )
        return FileResponse(path, media_type=media_type)

    @app.get("/tts/{run_id}/manifest")
    def api_tts_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_tts_service.run_dir(run_id) / "manifest.json"
        except adhoc_tts_service.AdhocTtsError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/tts/{run_id}")
    def api_tts_run_delete(run_id: str) -> dict[str, Any]:
        """删一条语音记录（音频/manifest 整目录移除，不可恢复）。"""
        try:
            adhoc_tts_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_tts_service.AdhocTtsError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    # ---- 音乐（charvar.adhoc_music：web 与 CLI charvar music 同一通路） ----
    # 同步生成（像语音）：/music/generate 等 SSE 流收完再响应，没有 status 轮询。
    # 整曲可能要几分钟，前端按钮旁 hint 说明等待。路由声明纪律同 /tts 段：
    # 字面路径（/music/models、/music）必须在 /music/{run_id}/… 之前。

    @app.get("/music/models")
    def api_music_models(refresh: bool = Query(False)) -> dict[str, Any]:
        """音乐模型目录（output_modalities=audio；缓存本地 JSON）。"""
        try:
            with _db() as conn:
                creds = settings_service.openrouter_credentials(conn)
            data = openrouter_music.list_models(
                force_refresh=refresh, api_key=creds["api_key"], base_url=creds["base_url"]
            )
        except openrouter_music.OpenRouterMusicError as exc:
            raise HTTPException(502, f"读音乐模型目录失败：{exc}") from exc
        models: list[dict[str, Any]] = []
        for item in data.get("data") or []:
            if not isinstance(item, dict):
                continue
            models.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "pricing": item.get("pricing") or {},
                }
            )
        with _db() as conn:
            default_model = settings_service.openrouter_music_config(conn)["model"]
        # 目录顺序多 provider 混排，下拉展示统一按 id 排序（缓存 JSON 保持上游原样）
        models.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
        return {"data": models, "default_model": default_model}

    @app.post("/music/generate")
    def api_music_generate(req: MusicGenerateRequest) -> dict[str, Any]:
        """音乐：给一段提示词出一行歌曲（同步，等 SSE 流收完）。

        走的是 CLI ``charvar music`` 同一套（``charvar.adhoc_music``），不落 runs 表。
        """
        music_req = adhoc_music_service.MusicRequest(
            prompt=req.prompt,
            model=(req.model or "").strip() or None,
            seed=(req.seed or "").strip(),
        )
        try:
            result = adhoc_music_service.generate(music_req, db_path)
        except adhoc_music_service.AdhocMusicError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 网络/后端异常统一转 502
            raise HTTPException(502, f"音乐生成失败：{exc}") from exc
        payload = result.model_dump()
        payload["audio_url"] = f"/music/{result.run_id}/audio"
        return payload

    @app.get("/music")
    def api_music_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        """最近的 音乐记录（读 manifest.json；不落 runs 表）。

        列表本体保持裸数组；总数走 X-Total-Count 响应头，给「最近生成」翻页。
        """
        response.headers["X-Total-Count"] = str(adhoc_music_service.count_recent())
        return adhoc_music_service.list_recent(limit, offset)

    @app.get("/music/{run_id}/audio")
    def api_music_audio(run_id: str) -> FileResponse:
        try:
            path = adhoc_music_service.audio_file(run_id)
        except adhoc_music_service.AdhocMusicError as exc:
            raise HTTPException(400, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        media_type = _AUDIO_MEDIA_TYPES.get(
            path.suffix.lower().lstrip("."), "application/octet-stream"
        )
        return FileResponse(path, media_type=media_type)

    @app.get("/music/{run_id}/manifest")
    def api_music_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_music_service.run_dir(run_id) / "manifest.json"
        except adhoc_music_service.AdhocMusicError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/music/{run_id}")
    def api_music_run_delete(run_id: str) -> dict[str, Any]:
        """删一条音乐记录（音频/manifest 整目录移除，不可恢复）。"""
        try:
            adhoc_music_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_music_service.AdhocMusicError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    # ---- GIF（charvar.adhoc_gif：web 与 CLI charvar gif 同一通路） ----
    # 同步生成（像语音/音乐）：/gifs/generate 等动画渲染收完再响应，没有 status 轮询。
    # 路由声明纪律同 /tts /music 段：字面路径（/gifs/models、/gifs、/gifs/references…）
    # 必须在 /gifs/{run_id}/… 之前。

    _GIF_MEDIA_TYPES = {
        "gif": "image/gif",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "webp": "image/webp",
    }

    def _gif_reference_spec_paths(
        specs: list[AdhocReferenceSpec],
    ) -> tuple[list[Path], list[str]]:
        """参考图 spec → 本地路径列表（+ 暂存 id 列表，生成成功后清理）。

        与 /videos 的 `_video_reference_spec_paths` 同一套规则（六种来源，
        role 在 GIF 通路被忽略 —— 没有锚定句，参考图只当图发），暂存池走
        adhoc_gif 自己的。**不接受任意路径** —— 那是把文件读权限开给了浏览器。
        """
        paths_found: list[Path] = []
        staged_ids: list[str] = []
        for spec in specs:
            if spec.staged_id:
                try:
                    paths_found.append(adhoc_gif_service.staged_reference(spec.staged_id))
                except adhoc_gif_service.AdhocGifError as exc:
                    raise HTTPException(400, str(exc)) from exc
                staged_ids.append(spec.staged_id)
                continue
            if spec.subject_id and spec.kind:
                _require_subject(spec.subject_id)
                if spec.kind not in subject_images.IMAGE_KINDS:
                    raise HTTPException(
                        400, f"未知图片类型：{spec.kind}（支持 {'/'.join(subject_images.IMAGE_KINDS)}）"
                    )
                local = subject_images.find_reference_file(spec.subject_id, spec.kind)
                if local is None:
                    raise HTTPException(
                        400,
                        f"参考图不存在：{spec.subject_id} / {spec.kind}（请先在主体档案里生成或上传）",
                    )
                # 走预处理过的压缩版（长边 1536 / JPEG q88），与出图通路同一份
                subject_dir = subject_images.subject_dir(spec.subject_id)
                paths_found.append(
                    reference_images.prepared_reference(local, subject_dir, spec.kind)
                )
                continue
            if spec.run_id:
                # 图片页最近生成的原图：run_id 过严格正则，文件名服务端定
                try:
                    paths_found.append(adhoc_service.original_file(spec.run_id))
                except FileNotFoundError as exc:
                    raise HTTPException(400, str(exc)) from exc
                except adhoc_service.AdhocError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.pose_id:
                try:
                    paths_found.append(
                        poses_service.prepared_reference_file(
                            spec.pose_id, spec.angle, db_path, source=spec.pose_source()
                        )
                    )
                except poses_service.PoseError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.face_id:
                try:
                    paths_found.append(
                        faces_service.prepared_reference_file(
                            spec.face_id, db_path, source=spec.face_source()
                        )
                    )
                except faces_service.FaceError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            if spec.costume_id:
                try:
                    paths_found.append(
                        costumes_service.prepared_reference_file(
                            f"{spec.costume_source()}/{spec.costume_id}", db_path
                        )
                    )
                except costumes_service.CostumeError as exc:
                    raise HTTPException(400, str(exc)) from exc
                continue
            raise HTTPException(
                400,
                "参考图缺少来源（staged_id、subject_id + kind、run_id、pose_id、face_id 或 costume_id）",
            )
        return paths_found, staged_ids

    @app.get("/gifs/models")
    def api_gif_models(refresh: bool = Query(False)) -> dict[str, Any]:
        """GIF 模型目录（output_format 含 gif = animation-capable；生图清单的机读过滤）。"""
        try:
            with _db() as conn:
                creds = settings_service.openrouter_credentials(conn)
            entries = openrouter_image.list_gif_models(
                force_refresh=refresh, api_key=creds["api_key"], base_url=creds["base_url"]
            )
        except openrouter_image.OpenRouterImageError as exc:
            raise HTTPException(502, f"读 GIF 模型目录失败：{exc}") from exc
        models: list[dict[str, Any]] = []
        for item in entries:
            params = item.get("supported_parameters") or {}
            models.append(
                {
                    "id": str(item.get("id") or ""),
                    "name": str(item.get("name") or ""),
                    "supported_aspect_ratios": params.get("aspect_ratio", {}).get("values") or [],
                    "supported_qualities": params.get("quality", {}).get("values") or [],
                    "supported_backgrounds": params.get("background", {}).get("values") or [],
                    "n_range": params.get("n") or None,
                }
            )
        with _db() as conn:
            default_model = settings_service.openrouter_gif_config(conn)["model"]
        models.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
        return {"data": models, "default_model": default_model}

    @app.post("/gifs/references")
    def api_gif_reference_upload(file: UploadFile) -> dict[str, Any]:
        """上传一张参考图 → 暂存并返回 id（提交生成时按 id 取，成功后自动清理）。"""
        data = file.file.read()
        try:
            path = adhoc_gif_service.save_staged_reference(data, file.filename or "")
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc
        # 顺带清掉过期的暂存图（用户传了图没点生成就走了的那些）
        adhoc_gif_service.prune_staged_references()
        return {"id": path.stem, "name": file.filename or path.name, "path": str(path)}

    @app.delete("/gifs/references/{ref_id}")
    def api_gif_reference_delete(ref_id: str) -> dict[str, Any]:
        try:
            adhoc_gif_service.staged_reference(ref_id).unlink(missing_ok=True)
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.get("/gifs/reference/{ref_id}")
    def api_gif_reference_file(ref_id: str) -> FileResponse:
        """暂存参考图的预览（提交成功并生成后会被清掉，404 是正常的）。"""
        try:
            return FileResponse(adhoc_gif_service.staged_reference(ref_id))
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/gifs/generate")
    def api_gif_generate(req: GifGenerateRequest) -> dict[str, Any]:
        """GIF：给一段提示词出一张动画图（同步，等渲染收完）。

        走的是 CLI ``charvar gif`` 同一套（``charvar.adhoc_gif``），不落 runs 表。
        """
        reference_paths, staged_ids = _gif_reference_spec_paths(req.references)
        gif_req = adhoc_gif_service.GifRequest(
            prompt=req.prompt,
            model=(req.model or "").strip() or None,
            frame_count=req.frame_count,
            frame_duration_ms=req.frame_duration_ms,
            aspect_ratio=(req.aspect_ratio or "").strip(),
            background=(req.background or "").strip(),
            n=req.n,
            quality=req.quality,
            seed=(req.seed or "").strip(),
            reference_paths=reference_paths,
            staged_ref_ids=staged_ids,
        )
        try:
            result = adhoc_gif_service.generate(gif_req, db_path)
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - 网络/后端异常统一转 502
            raise HTTPException(502, f"GIF 生成失败：{exc}") from exc
        payload = result.model_dump()
        payload["gif_url"] = f"/gifs/{result.run_id}/image"
        payload["thumb_url"] = f"/gifs/{result.run_id}/thumb"
        # n>1：全部产物（image_urls/thumb_urls 与 gif_paths 一一对应）
        payload["image_urls"] = [f"/gifs/{result.run_id}/image?index={i}" for i in range(result.image_count)]
        payload["thumb_urls"] = [f"/gifs/{result.run_id}/thumb?index={i}" for i in range(result.image_count)]
        return payload

    @app.get("/gifs")
    def api_gif_list(
        response: Response,
        limit: int = Query(20, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ) -> list[dict[str, Any]]:
        """最近的 GIF 记录（读 manifest.json；不落 runs 表）。

        列表本体保持裸数组；总数走 X-Total-Count 响应头，给「最近生成」翻页。
        """
        response.headers["X-Total-Count"] = str(adhoc_gif_service.count_recent())
        return adhoc_gif_service.list_recent(limit, offset)

    @app.get("/gifs/{run_id}/image")
    def api_gif_file(run_id: str, index: int = Query(0, ge=0)) -> FileResponse:
        """某次生成的第 index 张动画原图（按后缀定媒体类型；正常是 image/gif）。"""
        try:
            path = adhoc_gif_service.gif_file(run_id, index)
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        media_type = _GIF_MEDIA_TYPES.get(
            path.suffix.lower().lstrip("."), "application/octet-stream"
        )
        return FileResponse(path, media_type=media_type)

    @app.get("/gifs/{run_id}/thumb")
    def api_gif_thumb(run_id: str, index: int = Query(0, ge=0)) -> FileResponse:
        """某次生成的第 index 张首帧静态缩略图（WebP）——列表卡片用，动画由原图弹层播。"""
        try:
            return FileResponse(
                adhoc_gif_service.thumb_file(run_id, index), media_type="image/webp"
            )
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/gifs/{run_id}/manifest")
    def api_gif_manifest(run_id: str) -> dict[str, Any]:
        try:
            path = adhoc_gif_service.run_dir(run_id) / "manifest.json"
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not path.exists():
            raise HTTPException(404, f"没有 manifest：{run_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    @app.delete("/gifs/{run_id}")
    def api_gif_run_delete(run_id: str) -> dict[str, Any]:
        """删一条 GIF 记录（原图/缩略图/manifest 整目录移除，不可恢复）。"""
        try:
            adhoc_gif_service.delete_run(run_id)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except adhoc_gif_service.AdhocGifError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    @app.post("/runs/{run_id}/regenerate")
    def api_run_regenerate(run_id: str, req: RunRegenerateRequest) -> dict[str, Any]:
        """单条重新生成：同一 prompt / 出图设置（重放上批入队快照），只换采样种子。

        filename_prefix 只由 subject/index/variant_id 组成，单条视图不变 → ComfyUI
        产物命名不漂移，同步仍按 item_index 归位；换种子经由单条视图的 result.seed
        （_injected_values → mapping fixed/increment/template 三种模式全部生效）。
        新图未落盘前旧原图照常显示（sync 的 mtime 刷新规则负责覆盖）。
        """
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            item = next((it for it in result.items if it.index == req.item_index), None)
            if item is None:
                raise HTTPException(404, f"生成记录没有条目：#{req.item_index}")
            seed = req.seed if req.seed is not None else result.seed
            single = result.model_copy(update={"seed": seed, "items": [item]})
            queued = storage.get_queue_settings(conn, run_id) or {}
            meta = item.meta or {}
            # 快照缺失（老 run）回退：LLM 模式生成时 meta 已带 reference_kinds
            reference_kinds = list(queued.get("reference_kinds") or []) or list(meta.get("reference_kinds") or [])
            # 参考图：优先用快照里的新规格（adhoc 式来源），否则回退旧的主体槽位
            queued_references = [
                ReferenceSpec.model_validate(spec) for spec in (queued.get("references") or [])
            ]
            reference_paths = _resolve_run_references(
                queued_references, reference_kinds, result.subject_id
            )

            if queued.get("provider") == "dreamina":
                # 即梦通路：同一提示词 + 同一画幅/参考图重出一张。
                # 即梦不暴露 seed —— 请求里的 seed 仅记录，实际每次都是新图。
                mcfg = settings_service.dreamina_config(conn)
                entry = _dreamina_generate_one(
                    single,
                    item,
                    aspect_ratio=queued.get("aspect_ratio"),
                    resolution=(str(queued.get("resolution") or "")).strip() or mcfg["resolution"],
                    reference_paths=reference_paths,
                    model=(str(queued.get("model") or "")).strip() or mcfg["model"],
                )
                if not entry.get("ok"):
                    raise HTTPException(502, f"重新生成失败：{entry.get('error') or '未知错误'}")
                item.meta = {
                    **meta,
                    "regen": {
                        "provider": "dreamina",
                        "seed": seed,
                        "submit_id": entry.get("submit_id"),
                        "submitted_at": storage.utcnow(),
                    },
                }
                storage.save_run(conn, result)
                return {
                    "ok": True,
                    "run_id": run_id,
                    "item_index": item.index,
                    "variant_id": item.variant_id,
                    "seed": seed,
                    "provider": "dreamina",
                    "model": entry.get("model") or "",
                }

            if queued.get("provider") == "openrouter":
                # OpenRouter 通路：同一提示词 + 同一画幅/参考图，只换种子重出一张。
                # provider 不保证同种子出同图（实测两次同参请求返回不同图），
                # 种子只是尽量可复现。快照里的是当时的请求参数，模式默认在此重放一遍。
                mode = "i2i" if reference_paths else "t2i"
                mcfg = settings_service.openrouter_mode_config(conn)[mode]
                model = openrouter_image.resolve_model(
                    (str(queued.get("model") or "")).strip() or mcfg["model"], mode=mode
                )
                creds = settings_service.openrouter_credentials(conn)
                entry = _openrouter_generate_one(
                    single,
                    item,
                    aspect_ratio=queued.get("aspect_ratio"),
                    resolution=(str(queued.get("resolution") or "")).strip() or mcfg["resolution"],
                    reference_paths=reference_paths,
                    model=model,
                    api_key=creds["api_key"],
                    base_url=creds["base_url"],
                    seed=seed,
                    quality=(str(queued.get("quality") or "")).strip() or mcfg["quality"],
                    background=(str(queued.get("background") or "")).strip() or None,
                    output_format=(str(queued.get("output_format") or "")).strip() or mcfg.get("output_format", "") or None,
                )
                if not entry.get("ok"):
                    raise HTTPException(502, f"重新生成失败：{entry.get('error') or '未知错误'}")
                item.meta = {
                    **meta,
                    "regen": {
                        "provider": "openrouter",
                        "seed": seed,
                        "generation_id": entry.get("generation_id"),
                        "submitted_at": storage.utcnow(),
                    },
                }
                storage.save_run(conn, result)
                return {
                    "ok": True,
                    "run_id": run_id,
                    "item_index": item.index,
                    "variant_id": item.variant_id,
                    "seed": seed,
                    "provider": "openrouter",
                    "model": model,
                    "cost": entry.get("cost"),
                }

            try:
                workload_name, submissions = _submit_to_comfy(
                    conn,
                    single,
                    workload=queued.get("workload"),
                    negative_prompt=queued.get("negative_prompt"),
                    reference_paths=reference_paths,
                    aspect_ratio=queued.get("aspect_ratio"),
                    resolution=queued.get("resolution"),
                    comfy_url=req.comfy_url,
                    wait=req.wait,
                )
            except TimeoutError as exc:
                # 已入队（on_submitted 已落库），只是等待出图超时：凭 prompt_id 可补拉
                records = storage.list_comfy_submissions(conn, run_id)
                record = next((r for r in records if r["item_index"] == req.item_index), {})
                return {
                    "ok": False,
                    "timed_out": True,
                    "run_id": run_id,
                    "item_index": req.item_index,
                    "variant_id": item.variant_id,
                    "seed": seed,
                    "prompt_id": record.get("prompt_id"),
                    "error": f"已入队但等待出图超时：{exc}。稍后点「同步图片」取图。",
                }
            submission = submissions[0] if submissions else {}
            if not submission.get("ok"):
                # 提交失败（旧记录/旧图未动）：原样返回提交错误
                raise HTTPException(502, f"重新提交失败：{submission.get('error') or '未知错误'}")
            # provenance：把本次种子与 prompt_id 打回 item.meta（历史可查）
            item.meta = {
                **meta,
                "regen": {
                    "seed": seed,
                    "prompt_id": submission.get("prompt_id"),
                    "submitted_at": storage.utcnow(),
                },
            }
            storage.save_run(conn, result)
        return {
            "ok": True,
            "run_id": run_id,
            "item_index": req.item_index,
            "variant_id": item.variant_id,
            "seed": seed,
            "workload": workload_name,
            "prompt_id": submission.get("prompt_id"),
        }

    # ---- 图片资产：历史回看 + contact sheet ----
    @app.post("/runs/{run_id}/sync-outputs")
    def api_run_sync_outputs(run_id: str, req: SyncOutputsRequest | None = None) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            records = storage.list_comfy_submissions(conn, run_id)
            try:
                summary = assets.sync_run_outputs(
                    conn,
                    result,
                    paths.comfy_base_url(),
                    records=records,
                    build_sheets=(req.build_sheets if req else True),
                )
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(400, f"同步 ComfyUI outputs 失败：{exc}") from exc
            refreshed = storage.list_comfy_submissions(conn, run_id)
            items = [assets.image_entry(run_id, item.index, item.variant_id, refreshed, item.prompt) for item in result.items]
        completed = sum(1 for entry in items if entry["status"] == "done")
        queued = sum(1 for entry in items if entry["status"] == "queued")
        errors = sum(1 for entry in items if entry["status"] == "error")
        return {
            "run_id": run_id,
            "summary": summary,
            "items": items,
            "completed": completed,
            "queued": queued,
            "errors": errors,
        }

    @app.get("/runs/{run_id}/images")
    def api_run_images(run_id: str) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            records = storage.list_comfy_submissions(conn, run_id)
            items = []
            for item in result.items:
                ensure_thumb(run_id, item.index)
                items.append(assets.image_entry(run_id, item.index, item.variant_id, records, item.prompt))
        contact_sheet = sheet_path(run_id, "contact")
        face_sheet = sheet_path(run_id, "face")
        return {
            "run_id": run_id,
            "completed": sum(1 for entry in items if entry["status"] == "done"),
            "queued": sum(1 for entry in items if entry["status"] == "queued"),
            "errors": sum(1 for entry in items if entry["status"] == "error"),
            "contact_sheet": contact_sheet.name if contact_sheet.exists() else None,
            "face_sheet": face_sheet.name if face_sheet.exists() else None,
            "videos": video_service.list_videos(run_id),
            "items": items,
        }

    @app.get("/runs/{run_id}/comfy-image/{item_index}")
    def api_run_comfy_image(run_id: str, item_index: int) -> Response:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            records = storage.list_comfy_submissions(conn, run_id)
        entry = assets.image_entry(run_id, item_index, None, records)
        if not entry["primary_url"]:
            raise HTTPException(404, "该条目还没有输出文件")
        for suffix in [".png", ".jpg", ".jpeg", ".webp"]:
            try:
                original = assets.resolve_run_asset(run_id, "original", f"{item_index:06d}{suffix}")
                return FileResponse(original)
            except FileNotFoundError:
                continue
        file = next(iter(entry["files"]), None)
        if not file:
            raise HTTPException(404, "缺少输出文件")
        base = paths.comfy_base_url()
        params = {
            "filename": file.get("filename", ""),
            "subfolder": file.get("subfolder", ""),
            "type": file.get("type", "output"),
        }
        with comfyui_exporter._httpx_client(timeout=10.0) as client:
            resp = client.get(f"{base}/view", params=params, timeout=10)
            resp.raise_for_status()
        media_type = resp.headers.get("content-type") or "image/png"
        if not media_type.startswith("image/"):
            media_type = "image/png"
        return Response(resp.content, media_type=media_type)

    @app.get("/runs/{run_id}/assets/{scene}/{filename}")
    def api_run_asset(run_id: str, scene: str, filename: str) -> FileResponse:
        try:
            return FileResponse(resolve_run_asset(run_id, scene, filename))
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.get("/runs/{run_id}/sheets/{kind}")
    def api_run_sheet(run_id: str, kind: str) -> FileResponse:
        try:
            target = sheet_path(run_id, kind)
            if not target.exists():
                raise FileNotFoundError(target.name)
            return FileResponse(target)
        except FileNotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @app.post("/runs/{run_id}/contact-sheet")
    def api_run_contact_sheet(run_id: str, req: ContactSheetRequest) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            records = storage.list_comfy_submissions(conn, run_id)
            if not records:
                raise HTTPException(404, "run 还没有提交到 ComfyUI")
            try:
                path = assets.make_contact_sheet(run_id, result, records, mode=req.mode)
            except Exception as exc:
                raise HTTPException(400, f"生成 contact sheet 失败：{exc}") from exc
        return {"ok": True, "mode": req.mode, "path": str(path)}

    # ---- 视频合成：预设文件（presets/video/*.yaml）+ 本地 ffmpeg ----

    @app.get("/video-presets")
    def api_video_presets() -> list[dict[str, Any]]:
        presets = []
        for preset in video_service.list_video_presets():
            # aspect: auto 的尺寸取决于渲染时本组图片的实际比例 → size 置 None，前端显示"自适应"
            size = (
                list(video_service.resolution_size(preset.aspect, preset.resolution))
                if preset.aspect != "auto"
                else None
            )
            presets.append(
                {
                    "name": preset.name,
                    "description": preset.description,
                    "aspect": preset.aspect,
                    "resolution": preset.resolution,
                    "size": size,
                    "fps": preset.fps,
                    "seconds_per_image": preset.seconds_per_image,
                    "include_contact_sheet": preset.include_contact_sheet,
                    "contact_sheet_seconds": preset.contact_sheet_seconds,
                    "order_mode": preset.order_mode,
                    "direction": preset.direction,
                    "fit": preset.fit,
                    "music": preset.music,
                }
            )
        return presets

    @app.get("/video-music")
    def api_video_music() -> dict[str, Any]:
        """presets/video/music/ 里的可用音乐文件（视频配置弹窗下拉用）。"""
        return {"files": video_service.music_files()}

    @app.post("/runs/{run_id}/video")
    def api_run_video(run_id: str, req: VideoRenderRequest) -> dict[str, Any]:
        with _db() as conn:
            result = storage.get_run(conn, run_id)
            if result is None:
                raise HTTPException(404, f"生成记录不存在：{run_id}")
            records = storage.list_comfy_submissions(conn, run_id)
            try:
                preset = video_service.load_video_preset(req.preset)
            except video_service.VideoPresetError as exc:
                raise HTTPException(400, str(exc)) from exc
            try:
                # req.music：None/"" = 预设内置音乐；"none" = 不加；文件名 = 覆盖（文件名
                # 合法性与存在性在 render_video 里校验，报错走下方 VideoPresetError → 400）
                info = video_service.render_video(
                    run_id, result, records, preset, music_override=req.music
                )
            except video_service.VideoPresetError as exc:
                raise HTTPException(400, str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(500, f"合成视频失败：{exc}") from exc
        info["run_id"] = run_id
        info["url"] = f"/runs/{run_id}/assets/videos/{info['name']}"
        return info

    # ---- 贴字（presets/overlays/*.yaml，PIL 后处理，不改原图） ----

    @app.get("/overlay-presets")
    def api_overlay_presets() -> list[dict[str, Any]]:
        return overlay_service.list_overlay_presets()

    @app.post("/runs/{run_id}/overlay")
    def api_run_overlay(run_id: str, req: OverlayApplyRequest) -> dict[str, Any]:
        with _db() as conn:
            try:
                return overlay_service.apply_overlay(
                    conn,
                    run_id,
                    overlay=req.overlay,
                    text_from=req.text_from,
                    fixed=req.fixed,
                    items=req.items,
                )
            except overlay_service.PresetError as exc:
                raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(500, f"贴字失败：{exc}") from exc

    # ---- 配方（presets/recipes/*.yaml + 线性执行器，状态落盘不建表） ----

    @app.get("/recipes")
    def api_recipes() -> list[dict[str, Any]]:
        return recipes_service.list_recipes()

    @app.get("/recipes/{name}")
    def api_recipe_detail(name: str) -> dict[str, Any]:
        try:
            recipe = recipes_service.load_recipe(name)
        except recipes_service.PresetError as exc:
            raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
        try:
            doc = recipes_service.read_doc(name)
        except recipes_service.PresetError as exc:
            raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
        return {
            "name": recipe.name,
            "type": recipe.type,
            "version": recipe.version,
            "title": recipe.title,
            "category": recipes_service.category_of(recipe),
            "subject": recipe.subject,
            "seed": recipe.seed,
            "doc": doc,
            "steps": [
                {
                    "index": i,
                    "label": s.label,
                    "kind": s.kind,
                    "manual": recipes_service.manual_default(s),
                    "presets": s.presets,
                    "push": s.push,
                    "overlay": s.overlay,
                    "video_preset": s.video_preset,
                    "text_from": s.text_from,
                    "run_id": s.run_id,
                    "backend": s.backend,
                    "model": s.model,
                    "duration": s.duration,
                    "resolution": s.resolution,
                    "frame_from": s.frame_from,
                    "frame_index": s.frame_index,
                    "frame_ref": s.frame_ref,
                    "reference_labels": s.reference_labels,
                    "video_ref_labels": s.video_ref_labels,
                    "video_from": s.video_from,
                }
                for i, s in enumerate(recipe.steps)
            ],
        }

    @app.post("/recipes/{name}/run")
    def api_recipe_run(name: str, req: RecipeRunRequest) -> dict[str, Any]:
        # 同步执行（auto 步里 push 可能阻塞几分钟 —— 与 /runs/{id}/video 的 ffmpeg 合成同类）
        with _db() as conn:
            try:
                return recipes_service.start_run(conn, name, seed=req.seed, gen=req.gen).model_dump()
            except recipes_service.PresetError as exc:
                raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(500, f"配方执行失败：{exc}") from exc

    @app.get("/recipe-runs")
    def api_recipe_runs() -> list[dict[str, Any]]:
        return recipes_service.list_recipe_runs()

    @app.get("/recipe-runs/{run_id}")
    def api_recipe_run_state(run_id: str) -> dict[str, Any]:
        try:
            return recipes_service.read_state(run_id).model_dump()
        except recipes_service.PresetError as exc:
            raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc

    @app.post("/recipe-runs/{run_id}/continue")
    def api_recipe_run_continue(run_id: str) -> dict[str, Any]:
        with _db() as conn:
            try:
                return recipes_service.advance_state(conn, run_id).model_dump()
            except recipes_service.PresetError as exc:
                raise HTTPException(getattr(exc, "status", 400), str(exc)) from exc
            except Exception as exc:  # noqa: BLE001
                raise HTTPException(500, f"配方继续失败：{exc}") from exc

    @app.delete("/recipe-runs/{run_id}")
    def api_recipe_run_delete(run_id: str) -> dict[str, Any]:
        # 与 /runs DELETE 同语义：清编排状态记录，不碰已生成的图/视频产物
        try:
            recipes_service.delete_run(run_id)
        except recipes_service.PresetError as exc:
            raise HTTPException(getattr(exc, "status", 404), str(exc)) from exc
        return {"ok": True, "deleted": run_id}

    # ---- 知识库（charvar.knowledge：raw 原文存档 + content 整理笔记，无向量化） ----

    @app.get("/knowledge/tags")
    def api_knowledge_tags() -> list[dict[str, Any]]:
        with _db() as conn:
            return knowledge_service.tags_summary(conn)

    @app.get("/knowledge")
    def api_knowledge_list(
        q: str = Query(""),
        tag: str = Query(""),
        source_type: str = Query(""),
        limit: int = Query(200, le=1000),
    ) -> list[dict[str, Any]]:
        with _db() as conn:
            return knowledge_service.list_items(
                conn, q=q, tag=tag, source_type=source_type, limit=limit
            )

    @app.post("/knowledge")
    def api_knowledge_create(req: KnowledgeCreateRequest) -> dict[str, Any]:
        fetched: dict[str, Any] = {}
        raw = req.raw
        if req.url.strip():
            try:
                fetched = knowledge_service.fetch_source(req.url.strip())
            except knowledge_service.KnowledgeError as exc:
                raise HTTPException(400, str(exc)) from exc
            raw = fetched["raw"]
        if not (raw or "").strip():
            raise HTTPException(400, "没有原文：给 url 自动抓取，或贴 raw 手动保存")
        with _db() as conn:
            try:
                item = knowledge_service.add_item(
                    conn,
                    title=req.title or fetched.get("title") or "",
                    raw=raw,
                    source_type=fetched.get("source_type") or ("web" if req.url.strip() else "manual"),
                    source_url=fetched.get("source_url") or req.url.strip(),
                    author=fetched.get("author") or "",
                    tags=req.tags,
                    captured_at=fetched.get("captured_at") or "",
                    item_id=req.item_id or "",
                    overwrite=req.overwrite,
                )
            except knowledge_service.KnowledgeError as exc:
                raise HTTPException(400, str(exc)) from exc
            if req.digest:
                config = settings_service.llm_overrides(conn)
                try:
                    result = knowledge_service.generate_digest(
                        title=item["title"], raw=item["raw"], config=config
                    )
                except Exception as exc:  # noqa: BLE001 - LLM 失败时词条已存好，别 500 丢档
                    item["warning"] = f"已存原文，整理失败：{exc}"
                else:
                    item = knowledge_service.update_item(
                        conn,
                        item["id"],
                        title=result["title"],
                        tags=result["tags"],
                        content=result["content"],
                        content_source="ai",
                    )
        assert item is not None
        return item

    @app.get("/knowledge/{item_id}")
    def api_knowledge_get(item_id: str) -> dict[str, Any]:
        with _db() as conn:
            item = knowledge_service.get_item(conn, item_id)
        if item is None:
            raise HTTPException(404, f"词条不存在：{item_id}")
        return item

    @app.put("/knowledge/{item_id}")
    def api_knowledge_update(item_id: str, req: KnowledgeUpdateRequest) -> dict[str, Any]:
        with _db() as conn:
            try:
                item = knowledge_service.update_item(
                    conn,
                    item_id,
                    title=req.title,
                    tags=req.tags,
                    raw=req.raw,
                    content=req.content,
                    content_source=req.content_source,
                )
            except knowledge_service.KnowledgeError as exc:
                raise HTTPException(400, str(exc)) from exc
        if item is None:
            raise HTTPException(404, f"词条不存在：{item_id}")
        return item

    @app.post("/knowledge/{item_id}/digest")
    def api_knowledge_digest(item_id: str) -> dict[str, Any]:
        with _db() as conn:
            item = knowledge_service.get_item(conn, item_id)
            if item is None:
                raise HTTPException(404, f"词条不存在：{item_id}")
            if not item["raw"]:
                raise HTTPException(400, "该词条没有原文，无法整理")
            config = settings_service.llm_overrides(conn)
        try:
            result = knowledge_service.generate_digest(title=item["title"], raw=item["raw"], config=config)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(400, f"整理失败：{exc}") from exc
        with _db() as conn:
            item = knowledge_service.update_item(
                conn,
                item_id,
                title=result["title"],
                tags=result["tags"],
                content=result["content"],
                content_source="ai",
            )
        assert item is not None
        return item

    @app.delete("/knowledge/{item_id}")
    def api_knowledge_delete(item_id: str) -> dict[str, Any]:
        with _db() as conn:
            deleted = knowledge_service.delete_item(conn, item_id)
        if not deleted:
            raise HTTPException(404, f"词条不存在：{item_id}")
        return {"ok": True, "deleted": item_id}

    @app.get("/api/version")
    def api_version() -> dict[str, str]:
        return {"app": "charvar", "version": __version__}

    return app


app = build_app()
