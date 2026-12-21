"""放大：视频把**短边**、图片把**长边**放大到目标档位（SeedVR2 超分 / FFmpeg 插值）。

与出图（``charvar.adhoc``）/ 出视频（``charvar.adhoc_video``）同构：网页与 CLI
``charvar upscale`` 是同一套参数语义、同一套落盘、同一份 manifest；不进主体档案、
不跑预设批量、不落 runs 表。

媒体（视频/图片）按输入文件魔数自动判定（mp4/mov/mpeg/webm vs png/jpg/webp），
``target`` 语义随媒体分线：视频 720p/1080p/4k = 短边像素；图片 2k/4k = 面积档
（2K ≈ 4MP / 4K ≈ 8MP，按画幅表 ``IMAGE_TARGET_SIZES`` 取目标宽高）。

两条后端，按 ``backend`` 分派（manifest 层已经后端无关）：
- ``comfyui``：SeedVR2 workflow（视频 ``utility_seedvr2_3b_int8_upscale_video`` /
  图片 ``utility_seedvr2_7b_int8_upscale_image_api`` 成对文件）。输入先
  ``upload_video`` / ``upload_image`` 进 ComfyUI input 目录、``file`` / ``image``
  字段按 mapping 注入；**放大倍数不是固定 2x** —— 按「目标短边/源短边」或
  「目标长边/源长边」（图片目标长边按画幅表）算出 multiplier 注入 ResizeImageMaskNode（lanczos），交给
  SeedVR2 单步修复。图片的 seed 注入 Seed (rgthree) 节点（缺省随机 15 位大种子）。
  Submit 之后是 ComfyUI 队列作业：prompt_id 进 manifest.job.id，:func:`refresh`
  轮询 /history 收片 —— 与视频通路一样是异步作业。
- ``ffmpeg``：本地 lanczos 插值（视频 libx264 crf 18 重编码；图片 PNG 无损），
  秒级出片。CLI（``wait=True``）同步 ``subprocess.run``；web（``wait=False``）
  后台线程跑完写终态，:func:`refresh` 对该分支只读 manifest。

「已达标」规则（用户拍板）：源视频短边 ≥ 目标档位 / 源图片长边 ≥ 目标长边时
**不再放大、原样复制当产物** —— SeedVR2 是超分修复模型，缩小/无增益都不该跑；
ffmpeg 同规则保持两条后端语义一致。

落盘：``data/generated/adhoc_upscale/{id}/``（original/ 成品 + thumbs/ 海报帧或
WebP 缩略图 + manifest.json）；视频 run_id ``ups_``、图片 ``upi_``。产物不落
runs 表（临时性质，图片墙不会扫到，这是预期的）。

红线（同 AGENTS.md / adhoc 家族）：
- ComfyUI 请求一律走 ``charvar.exporters.comfyui`` 的客户端（``trust_env=False``，
  绕 shell 代理）；**节点 id 一律来自 mapping.json**，本模块不出现任何节点 id；
- run_id 直接拼路径，校验正则比 ``assets.safe_run_id`` 严（防 ``..``）；
- 上传 ComfyUI 的 remote_name 必须唯一（upload 端点 overwrite=true，同名覆盖）；
- 输入按魔数判格式（视频 ``openrouter_video`` / 图片 PIL），不信任文件名后缀；
- 随机只用于图片 SeedVR2 的采样 seed（15 位大种子，非提示词内容），走 ``secrets``。
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from charvar import paths, settings_service
from charvar.exporters import comfyui as comfyui_exporter
from charvar.openrouter_video import OpenRouterVideoError as _ORError

Backend = Literal["comfyui", "ffmpeg"]
Media = Literal["video", "image"]

# 视频目标档位 = 短边像素。与 charvar.video._RES_SHORT 同值（那边服务合成视频，
# 这里服务放大；两处都按「短边」定义档位）。别只改一处。
_TARGET_SHORT = {"720p": 720, "1080p": 1080, "4k": 2160}

# 图片目标像素表：按**总像素（面积）**定档 —— 2K ≈ 4MP（2048×2048 的面积）、
# 4K ≈ 8MP（面积翻倍）；每个画幅按面积 × 画幅比开方、两边取 8 的倍数（VAE 8x
# 对齐）。16:9 落在 2728×1536（4.19MP）/ 3864×2176（8.41MP）。细则见 docs/图片放大.md。
IMAGE_TARGET_SIZES: dict[str, dict[str, tuple[int, int]]] = {
    "2k": {
        "1:1": (2048, 2048),
        "3:4": (1776, 2368),
        "4:5": (1832, 2288),
        "4:3": (2368, 1776),
        "3:2": (2512, 1672),
        "2:3": (1672, 2512),
        "16:9": (2728, 1536),
        "9:16": (1536, 2728),
        "9:20": (1376, 3056),
        "21:9": (3128, 1344),
    },
    "4k": {
        "1:1": (2896, 2896),
        "3:4": (2512, 3344),
        "4:5": (2592, 3240),
        "4:3": (3344, 2512),
        "3:2": (3544, 2360),
        "2:3": (2360, 3544),
        "16:9": (3864, 2176),
        "9:16": (2176, 3864),
        "9:20": (1944, 4320),
        "21:9": (4424, 1896),
    },
}

# SeedVR2 workflow 的兜底名（成对文件，在 data/workflows/）。
_DEFAULT_WORKFLOW = "utility_seedvr2_3b_int8_upscale_video"
_DEFAULT_IMAGE_WORKFLOW = "utility_seedvr2_7b_int8_upscale_image_api"

# 图片 SeedVR2 采样 seed：缺省随机 15 位大种子 [10^14, 10^15)（如 286246136164436）；
# 显式 seed 上限 2^53-1（JSON 安全整数）。
_SEED_MIN = 10**14
_SEED_MAX = 10**15 - 1
_MAX_SAFE_SEED = 2**53 - 1

# 网页上传的输入上限：放大不经 base64（直接落盘 + 转 ComfyUI input），
# 比 adhoc_video._vrefs 的 48MB（base64 请求体上限）放宽；200MB 拦手机长视频。
_INPUT_MAX_BYTES = 200 * 1024 * 1024
_VIDEO_SUFFIXES = (".mp4", ".mov", ".mpeg", ".mpg", ".webm")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")
_STAGED_SUFFIXES = _VIDEO_SUFFIXES + _IMAGE_SUFFIXES
_IMAGE_FORMAT_SUFFIX = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}


class UpscaleError(ValueError):
    """参数或环境错误（API 层转 400，CLI 层转友好提示）。"""


class UpscaleTimeout(UpscaleError):
    """轮询超时（作业还在跑；manifest 保持 in_progress，refresh 可续）。"""


class UpscaleRequest(BaseModel):
    """一次放大请求（视频或图片；媒体按输入文件魔数自动判定）。"""

    backend: Backend = "comfyui"
    input_path: Path  # 放大源文件；web 层由暂存 id / run_id 解析出路径
    input_label: str = ""  # 展示名（最近生成来源显示 run_id）；空 = input_path 文件名
    target: str = ""  # 空 = 按媒体走设置页默认；视频 720p/1080p/4k，图片 2k/4k
    workflow: str | None = None  # 仅 comfyui；空 = 设置页/兜底 workflow（按媒体）
    seed: int | None = None  # 仅 comfyui 图片生效；None = 随机 15 位大种子
    wait: bool = True  # CLI 默认阻塞到终态；web 恒传 False 走轮询
    staged_input_id: str = ""  # web 暂存输入 id，ready 时清理
    out: Path | None = None

    def request_backend(self) -> str:
        """请求里给的后端（空串/None = None，让上层走设置页链路）。"""
        return (self.backend or "").strip() or None


class UpscaleResult(BaseModel):
    """一次放大的结果（视频用 video_path/poster_path，图片用 image_path/thumb_path）。"""

    run_id: str
    media: Media = "video"
    video_path: str = ""
    poster_path: str = ""
    image_path: str = ""
    thumb_path: str = ""
    backend: Backend
    manifest_path: str = ""
    job_id: str = ""
    status: Literal["pending", "in_progress", "ready", "failed"] = "pending"
    target: str = ""
    source_width: int = 0
    source_height: int = 0
    target_width: int = 0  # 图片目标档位像素（画幅表）；视频为 0
    target_height: int = 0
    source_short: int = 0  # 源视频短边（探测值；图片为 0）
    target_short: int = 0
    multiplier: float = 0.0  # target/source；passthrough 时为 0
    passthrough: bool = False  # 源已达标 → 原样复制返回
    width: int = 0  # 产物实际尺寸（探测值）
    height: int = 0
    seed: int | None = None  # 图片 SeedVR2 实际使用的 seed
    duration_ms: int = 0


# ---------- 落盘目录 ----------


def upscale_root() -> Path:
    """放大根目录：``<data>/generated/adhoc_upscale/``。"""
    return paths.data_dir() / "generated" / "adhoc_upscale"


def inputs_dir() -> Path:
    """网页上传的输入视频暂存目录（``_inputs/``）—— 放完就用不上，可随时清。"""
    return upscale_root() / "_inputs"


def _new_run_id(media: str = "video") -> str:
    """本次放大的 id：视频 ``ups_`` / 图片 ``upi_``，只含 ``[A-Za-z0-9_.-]``。"""
    prefix = "upi" if media == "image" else "ups"
    return f"{prefix}_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"


# run_id 必须是「up(s|i)_ 前缀 + 安全字符集」。与 adhoc 家族同款：run_id 直接拼进路径，
# assets.safe_run_id 的正则放行 ".."，这里必须自己拦。
_RUN_ID_RE = re.compile(r"^up(?:s|i)_[A-Za-z0-9_.-]+$")


def _run_dir(run_id: str) -> Path:
    return upscale_root() / run_id


def run_dir(run_id: str) -> Path:
    """公开的 run 目录（对外服务产物用；非法 id 直接报错，不拼路径）。"""
    if not _RUN_ID_RE.fullmatch(str(run_id)) or ".." in str(run_id):
        raise UpscaleError(f"非法 run_id：{run_id}")
    return _run_dir(run_id)


def _manifest_media(manifest: dict[str, Any] | None) -> str:
    """manifest 记录的媒体；老 manifest 没有 media 键 → 视频。"""
    raw = str(((manifest or {}).get("request") or {}).get("media") or "").strip().lower()
    return "image" if raw == "image" else "video"


def _run_media(run_id: str) -> str:
    """run 的媒体类型：优先读 manifest.request.media，读不到按 run_id 前缀判。"""
    try:
        manifest = read_manifest(run_id)
    except Exception:  # noqa: BLE001 - 读不到 manifest 就按前缀兜底
        manifest = None
    if manifest and (manifest.get("request") or {}).get("media"):
        return _manifest_media(manifest)
    return "image" if str(run_id).startswith("upi_") else "video"


def _original_file(run_id: str) -> Path:
    directory = run_dir(run_id) / "original"
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.is_file() and not path.name.startswith("."):
            return path
    raise FileNotFoundError(f"没有产物：{run_id}")


def video_file(run_id: str) -> Path:
    """某次视频放大的成片（``original/`` 下唯一一个文件）。"""
    if _run_media(run_id) != "video":
        raise FileNotFoundError(f"没有视频产物：{run_id}")
    return _original_file(run_id)


def image_file(run_id: str) -> Path:
    """某次图片放大的成品原图（``original/`` 下唯一一个文件）。"""
    if _run_media(run_id) != "image":
        raise FileNotFoundError(f"没有图片产物：{run_id}")
    return _original_file(run_id)


def poster_file(run_id: str) -> Path:
    """某次视频放大的海报帧（``thumbs/`` 下唯一一个文件）。"""
    if _run_media(run_id) != "video":
        raise FileNotFoundError(f"没有海报帧：{run_id}")
    directory = run_dir(run_id) / "thumbs"
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.is_file():
            return path
    raise FileNotFoundError(f"没有海报帧：{run_id}")


def thumb_file(run_id: str) -> Path:
    """某次图片放大的 WebP 缩略图（``thumbs/`` 下唯一一个文件）。"""
    if _run_media(run_id) != "image":
        raise FileNotFoundError(f"没有缩略图：{run_id}")
    directory = run_dir(run_id) / "thumbs"
    for path in sorted(directory.iterdir()) if directory.is_dir() else []:
        if path.is_file():
            return path
    raise FileNotFoundError(f"没有缩略图：{run_id}")


# ---------- 暂存输入视频（网页上传用；四件套同 adhoc 家族） ----------


def save_staged_input(data: bytes, filename: str = "") -> Path:
    """把上传的输入（视频或图片）存进暂存目录，返回路径。

    后缀按**魔数**判（视频 ``openrouter_video.sniff_video_ext`` / 图片 PIL 实际
    格式），不信任上传时的文件名；大小先拦（放大不跑 base64，上限比参考视频宽）。
    """
    if not data:
        raise UpscaleError("输入是空的")
    if len(data) > _INPUT_MAX_BYTES:
        raise UpscaleError(
            f"输入超过 {_INPUT_MAX_BYTES // (1024 * 1024)}MB 上限"
            f"（收到 {len(data) // (1024 * 1024)}MB）"
        )
    media, ext = sniff_input_bytes(data)
    suffix = f".{ext}"
    target = inputs_dir() / f"{uuid.uuid4().hex}{suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    _ = media  # 媒体在生成时按文件魔数重新判定，落盘只关心后缀
    return target


def sniff_input_bytes(data: bytes) -> tuple[str, str]:
    """按魔数 sniff 输入：返回 (media, ext)。视频优先，再看图片。"""
    from charvar import openrouter_video

    ext = openrouter_video.sniff_video_ext(data)
    if ext != "bin":
        return "video", ext
    image_ext = _sniff_image_ext_bytes(data)
    if image_ext:
        return "image", image_ext.lstrip(".")
    raise UpscaleError("输入不是可识别的视频容器或图片（mp4/mov/mpeg/webm/png/jpg/webp）")


def _sniff_image_ext_bytes(data: bytes) -> str | None:
    """按 PIL 实际格式判图片后缀（png/jpg/webp）；非支持格式返回 None。"""
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(data)) as image:
            fmt = (image.format or "").upper()
    except Exception:  # noqa: BLE001
        return None
    return _IMAGE_FORMAT_SUFFIX.get(fmt)


def _sniff_ext_bytes(data: bytes) -> str:
    """兼容旧调用：返回魔数判出的后缀（视频或图片）。"""
    _media, ext = sniff_input_bytes(data)
    return ext


def staged_input(ref_id: str) -> Path:
    """按 id 取暂存输入路径（视频或图片；非法 id 报错）。"""
    if not re.fullmatch(r"[0-9a-f]{32}", str(ref_id or "")):
        raise UpscaleError(f"非法输入 id：{ref_id}")
    matches = sorted(inputs_dir().glob(f"{ref_id}.*"))
    for path in matches:
        if path.suffix.lower() in _STAGED_SUFFIXES and path.is_file():
            return path
    raise UpscaleError(f"输入不存在或已清理：{ref_id}")


def clear_staged_inputs(ref_ids: list[str]) -> None:
    """删掉用完的暂存输入（ready 时调用，失败时保留以便重试）。"""
    for ref_id in ref_ids or []:
        try:
            staged_input(ref_id).unlink(missing_ok=True)
        except UpscaleError:
            continue


def prune_staged_inputs(max_age_s: float = 24 * 3600) -> int:
    """清掉过期未用的暂存输入，返回删掉几个（传了视频没点放大的兜底）。"""
    directory = inputs_dir()
    if not directory.is_dir():
        return 0
    now = time.time()
    removed = 0
    for path in directory.iterdir():
        if not path.is_file():
            continue
        try:
            if now - path.stat().st_mtime < max_age_s:
                continue
        except OSError:
            continue
        path.unlink(missing_ok=True)
        removed += 1
    return removed


# ---------- 记录列表与 manifest ----------


def _recent_run_names() -> list[str]:
    """manifest 留痕的 run 目录名，时间倒序（run_id 自带时间前缀，倒序即时间倒序）。"""
    root = upscale_root()
    if not root.is_dir():
        return []
    names = sorted(
        d.name
        for d in root.iterdir()
        if d.is_dir() and not d.name.startswith("_") and (d / "manifest.json").exists()
    )
    names.reverse()
    return names


def count_recent(media: str = "") -> int:
    """manifest 留痕的 run 总数（可按 media 过滤；「最近放大」翻页用）。"""
    return len(_recent_records(media))


def _recent_records(media: str = "") -> list[dict[str, Any]]:
    """最近的放大记录（读 manifest.json，按时间倒序），可按 media 过滤。"""
    root = upscale_root()
    if not root.is_dir():
        return []
    wanted = str(media or "").strip().lower()
    records: list[dict[str, Any]] = []
    for name in _recent_run_names():
        directory = root / name
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        request = manifest.get("request") or {}
        result = manifest.get("result") or {}
        status = str(manifest.get("status") or "")
        record_media = _manifest_media(manifest)
        if not (request.get("media")) and name.startswith("upi_"):
            record_media = "image"
        if wanted and record_media != wanted:
            continue
        has_original = False
        if status == "ready":
            original = directory / "original"
            has_original = original.is_dir() and any(
                p.is_file() and not p.name.startswith(".") for p in original.iterdir()
            )
        records.append(
            {
                "run_id": directory.name,
                "media": record_media,
                "created_at": manifest.get("created_at") or "",
                "backend": request.get("backend") or "",
                "target": request.get("target") or "",
                "input_name": str(request.get("input_label") or "") or Path(str(request.get("input_path") or "")).name,
                "status": status or "failed",
                "error": manifest.get("error") or "",
                "has_video": has_original and record_media == "video",
                "has_image": has_original and record_media == "image",
                "multiplier": result.get("multiplier"),
                "source_width": result.get("source_width") or 0,
                "source_height": result.get("source_height") or 0,
                "width": result.get("width") or 0,
                "height": result.get("height") or 0,
                "seed": result.get("seed"),
                "image_ext": Path(str(result.get("image_path") or "")).suffix if record_media == "image" else "",
                "duration_ms": result.get("duration_ms") or 0,
            }
        )
    return records


def list_recent(limit: int = 20, offset: int = 0, media: str = "") -> list[dict[str, Any]]:
    """最近的 放大记录（读 manifest.json，按时间倒序翻页窗口；media 空=全部）。"""
    start = max(0, int(offset))
    return _recent_records(media)[start : start + max(1, int(limit))]


def read_manifest(run_id: str) -> dict[str, Any]:
    """读某个 run 的 manifest（web status 端点与刷新逻辑共用）。"""
    path = run_dir(run_id) / "manifest.json"
    if not path.exists():
        raise FileNotFoundError(f"没有 manifest：{run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def delete_run(run_id: str) -> None:
    """删掉一个 run 的产物目录（成片/manifest 一并）。非法 id 报错。

    作业还在跑（pending/in_progress）时拒绝 —— 删目录会让 status 轮询打在空路径上。
    """
    directory = run_dir(run_id)
    if not directory.is_dir():
        raise FileNotFoundError(f"没有记录：{run_id}")
    try:
        status = str((read_manifest(run_id) or {}).get("status") or "")
    except (OSError, ValueError):
        status = ""
    if status in ("pending", "in_progress"):
        raise UpscaleError(f"作业还在跑（{status}），等出片或失败后再删：{run_id}")
    shutil.rmtree(directory)


def _write_manifest(run_dir: Path, manifest: dict[str, Any]) -> None:
    path = run_dir / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _new_manifest(
    req: UpscaleRequest,
    run_id: str,
    *,
    media: str = "video",
    target: str = "",
    job_id: str = "",
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "request": {
            "media": media,
            "backend": req.backend,
            "input_path": str(req.input_path),
            "input_label": req.input_label,
            "target": target or req.target,
            "workflow": req.workflow,
            "seed": req.seed,
            "wait": req.wait,
            "staged_input_id": req.staged_input_id,
            "out": str(req.out or ""),
        },
        "job": {"id": job_id, "status": "pending"},
        "status": "pending",
        "result": None,
        "error": "",
    }


def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """web status 端点用的精简摘要（URL 由 api 层拼，这里只给数据）。"""
    result = manifest.get("result") or {}
    request = manifest.get("request") or {}
    job = manifest.get("job") or {}
    media = _manifest_media(manifest)
    image_path = str(result.get("image_path") or "") if result else ""
    return {
        "run_id": manifest.get("run_id") or "",
        "media": media,
        "status": manifest.get("status") or "failed",
        "error": manifest.get("error") or "",
        "job_id": job.get("id") or "",
        "job_status": job.get("status") or "",
        "backend": request.get("backend") or "",
        "target": request.get("target") or "",
        "source_width": result.get("source_width") if result else 0,
        "source_height": result.get("source_height") if result else 0,
        "target_width": result.get("target_width") if result else 0,
        "target_height": result.get("target_height") if result else 0,
        "source_short": result.get("source_short") if result else 0,
        "target_short": result.get("target_short") if result else 0,
        "multiplier": result.get("multiplier") if result else None,
        "passthrough": result.get("passthrough") if result else False,
        "width": result.get("width") if result else 0,
        "height": result.get("height") if result else 0,
        "seed": result.get("seed") if result else None,
        "image_ext": Path(image_path).suffix if media == "image" and image_path else "",
        "duration_ms": result.get("duration_ms") or 0,
    }


def _mark(run_dir: Path, manifest: dict[str, Any], **patch: Any) -> dict[str, Any]:
    """小工具：就地改 manifest 若干键并落盘（终态/状态推进共用）。"""
    patch.setdefault("finalized_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    manifest.update(patch)
    _write_manifest(run_dir, manifest)
    return manifest


def _mark_if_open(run_dir: Path, manifest: dict[str, Any], **patch: Any) -> dict[str, Any]:
    """终态写入保护：写前重读盘上 manifest，已是终态（ready/failed）就不覆写。

    CLI 与 web（或两个页签）可能同时盯同一个作业；本路失败不该把另一路刚收好
    的 ready 抹掉（实时踩坑见 adhoc_video 同名函数）。
    """
    try:
        disk = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        disk = None
    if isinstance(disk, dict) and disk.get("status") in ("ready", "failed"):
        return disk
    return _mark(run_dir, manifest, **patch)


# ---------- 校验与探测 ----------


def _ffprobe_bin() -> str:
    found = shutil.which("ffprobe")
    if found:
        return found
    fallback = Path("/opt/homebrew/bin/ffprobe")
    if fallback.exists():
        return str(fallback)
    raise UpscaleError("未找到 ffprobe：请先 brew install ffmpeg")


def probe_video_size(path: Path) -> tuple[int, int]:
    """ffprobe 读视频宽高（探测失败当参数错误，别把坏文件发去上游）。"""
    cmd = [
        _ffprobe_bin(), "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=30)
    except OSError as exc:
        raise UpscaleError(f"探测视频尺寸失败：{exc}") from exc
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    line = text.splitlines()[0].strip() if text else ""
    parts = line.split("x")
    if proc.returncode != 0 or len(parts) != 2:
        raise UpscaleError(f"无法读取视频尺寸（不是有效视频？）：{Path(path).name}")
    try:
        return int(parts[0]), int(parts[1])
    except ValueError as exc:
        raise UpscaleError(f"视频尺寸解析失败：{text[:80]}") from exc


def compute_multiplier(source_short: int, target_short: int) -> float:
    """放大倍数 = 目标短边/源短边（六位小数，注入 resize 的 multiplier）。"""
    if source_short <= 0:
        raise UpscaleError("源视频短边无效")
    return round(target_short / source_short, 6)


def probe_image_size(path: Path) -> tuple[int, int]:
    """PIL 读图片宽高（探测失败当参数错误，别把坏文件发去上游）。"""
    from PIL import Image

    try:
        with Image.open(path) as image:
            width, height = image.size
    except Exception as exc:  # noqa: BLE001
        raise UpscaleError(f"无法读取图片尺寸（不是有效图片？）：{Path(path).name}") from exc
    if width <= 0 or height <= 0:
        raise UpscaleError(f"图片尺寸无效：{Path(path).name}")
    return int(width), int(height)


def detect_media(path: Path) -> str:
    """按文件内容判媒体：mp4/mov/mpeg/webm → video；png/jpg/webp → image。"""
    path = Path(path)
    try:
        with path.open("rb") as fh:
            head = fh.read(64)
    except OSError as exc:
        raise UpscaleError(f"读取输入失败：{exc}") from exc
    from charvar import openrouter_video

    if openrouter_video.sniff_video_ext(head) != "bin":
        return "video"
    try:
        from PIL import Image

        with Image.open(path) as image:
            fmt = (image.format or "").upper()
    except Exception:  # noqa: BLE001
        fmt = ""
    if fmt in _IMAGE_FORMAT_SUFFIX:
        return "image"
    raise UpscaleError(
        "输入不是可识别的视频容器或图片（mp4/mov/mpeg/webm/png/jpg/webp）："
        f"{path.name}"
    )


def image_format_suffix(path: Path) -> str:
    """按 PIL 实际格式给图片后缀（passthrough 复制时保留源格式）。"""
    try:
        from PIL import Image

        with Image.open(path) as image:
            fmt = (image.format or "").upper()
    except Exception:  # noqa: BLE001
        fmt = ""
    return _IMAGE_FORMAT_SUFFIX.get(fmt, Path(path).suffix.lower() or ".png")


def match_aspect_ratio(width: int, height: int) -> str:
    """源图宽高比 → 内置画幅表里最近的一档（按 log 距离比，抗极端比例）。"""
    if width <= 0 or height <= 0:
        raise UpscaleError("源图片尺寸无效")
    ratio = width / height
    sizes = IMAGE_TARGET_SIZES["2k"]

    def _distance(name: str) -> float:
        tw, th = sizes[name]
        return abs(math.log(ratio / (tw / th)))

    return min(sizes, key=_distance)


def image_plan(width: int, height: int, target: str) -> dict[str, Any]:
    """图片放大方案：匹配画幅 → 目标长边 → multiplier / passthrough / 输出尺寸。"""
    tier = str(target or "").strip().lower()
    if tier not in IMAGE_TARGET_SIZES:
        raise UpscaleError(f"图片 target 只支持 {'/'.join(IMAGE_TARGET_SIZES)}，当前：{target}")
    ratio_name = match_aspect_ratio(width, height)
    target_w, target_h = IMAGE_TARGET_SIZES[tier][ratio_name]
    target_long = max(target_w, target_h)
    source_long = max(width, height)
    base: dict[str, Any] = {
        "aspect_ratio": ratio_name,
        "target_width": target_w,
        "target_height": target_h,
    }
    if source_long >= target_long:
        # 与视频同规则：源已达标 → 原样复制，不缩小/不无增益重跑
        return {
            **base,
            "passthrough": True,
            "multiplier": 0.0,
            "output_width": width,
            "output_height": height,
        }
    multiplier = round(target_long / source_long, 6)
    if width >= height:
        out_w, out_h = target_long, max(1, round(height * target_long / width))
    else:
        out_h, out_w = target_long, max(1, round(width * target_long / height))
    return {
        **base,
        "passthrough": False,
        "multiplier": multiplier,
        "output_width": int(out_w),
        "output_height": int(out_h),
    }


def random_large_seed() -> int:
    """15 位随机大种子 [10^14, 10^15)（非提示词内容，用 secrets 生成）。"""
    import secrets

    return _SEED_MIN + secrets.randbelow(_SEED_MAX - _SEED_MIN + 1)


def resolve_seed(seed: int | None) -> int:
    """显式 seed 校验 / None 走随机 15 位大种子。"""
    if seed is None:
        return random_large_seed()
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise UpscaleError(f"seed 必须是整数，当前：{seed!r}")
    if seed < 0 or seed > _MAX_SAFE_SEED:
        raise UpscaleError(f"seed 必须在 0..{_MAX_SAFE_SEED} 之间，当前：{seed}")
    return seed


def _resolve_target(media: str, raw_target: str, cfg: dict[str, Any] | None = None) -> str:
    """档位解析：显式 > 设置页（按媒体）> 兜底（视频 1080p / 图片 2k）。"""
    raw = str(raw_target or "").strip().lower()
    if media == "image":
        if not raw:
            raw = str((cfg or {}).get("image_target") or "2k").strip().lower()
        if raw not in IMAGE_TARGET_SIZES:
            raise UpscaleError(f"图片 target 只支持 {'/'.join(IMAGE_TARGET_SIZES)}，当前：{raw_target}")
        return raw
    if not raw:
        raw = str((cfg or {}).get("target") or "1080p").strip().lower()
    if raw not in _TARGET_SHORT:
        raise UpscaleError(f"target 只支持 {'/'.join(_TARGET_SHORT)}，当前：{raw_target}")
    return raw


def validate(req: UpscaleRequest, db_path: Path | None = None) -> str:
    """请求自检：能在提交前发现的错就别浪费一次入队；返回判定出的 media。"""
    if req.backend not in (("comfyui", "ffmpeg")):
        raise UpscaleError(f"backend 只支持 comfyui/ffmpeg，当前：{req.backend}")
    path = Path(req.input_path)
    if not path.exists():
        raise UpscaleError(f"输入不存在：{path}")
    media = detect_media(path)
    # 显式 target 不读设置；空 target 才按设置页默认解析
    cfg = None if str(req.target or "").strip() else _config(db_path)
    _resolve_target(media, req.target, cfg)
    if media == "image" and req.seed is not None:
        resolve_seed(req.seed)
    return media


def _config(db_path: Path | None = None) -> dict[str, Any]:
    with _conn(db_path) as conn:
        settings = settings_service.get_settings(conn)
    return settings.upscale.model_dump()


def _conn(db_path: Path | None = None):
    from charvar import storage

    return storage.connect(db_path)


# ---------- 合成 GenerateResult（喂给 comfyui_exporter.submit 的占位单条） ----------


def _to_synthetic_result(run_id: str, seed: int = 0) -> "GenerateResult":  # noqa: F821
    from charvar.models import GenerateResult, PromptItem

    item = PromptItem(
        index=0,
        variant_id="upscale",
        prompt="",
        master="",
        variant_text="",
        background=None,
        lighting=None,
        caption="",
        meta={"upscale": True},
    )
    return GenerateResult(
        run_id=run_id,
        subject_id=run_id,
        preset="upscale",
        seed=seed,
        items=[item],
    )


# ---------- 海报与产物 ----------


def _make_poster(video_path: Path, run_dir: Path) -> Path | None:
    """海报帧抽第一帧（复用 adhoc_video 的实现，失败不挡成片）。"""
    from charvar.adhoc_video import _make_poster as _ad_video_poster

    return _ad_video_poster(video_path, run_dir)


def _make_image_thumb(image_path: Path, run_dir: Path) -> Path:
    """图片成品缩略图：``thumbs/000000.webp``（assets.make_thumb，失败不挡成品）。"""
    from charvar import assets

    try:
        return assets.make_thumb(image_path, run_dir / "thumbs" / "000000.webp")
    except Exception:  # noqa: BLE001 - 缩略图失败不该让整次放大失败
        return Path()


def _write_out(result: UpscaleResult, out: Path | None) -> None:
    """``--out`` 指定路径时再落一份出去（成品本体不动，只是复制）。"""
    if out is None:
        return
    source_str = result.image_path if result.media == "image" else result.video_path
    if not source_str:
        return
    source = Path(source_str)
    destination = Path(out).expanduser()
    if destination.resolve() == source.resolve():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    if result.media == "image":
        result.image_path = str(destination)
    else:
        result.video_path = str(destination)


# ---------- comfyui（SeedVR2）后端 ----------


def _submit_comfyui(
    req: UpscaleRequest,
    run_id: str,
    info: dict[str, Any],
    media: str,
    target: str,
    cfg: dict[str, Any],
) -> dict[str, Any]:
    """上传输入 → 算 multiplier（图片另注入 seed）→ 注入提交；返回 in_progress manifest。

    节点 id 全部来自 mapping.json（视频 file → LoadVideo；图片 image → LoadImage；
    multiplier → ResizeImageMaskNode 的 resize_type.multiplier；图片 seed →
    Seed (rgthree)；filename_prefix → SaveVideo/SaveImage）。
    """
    run_dir = _run_dir(run_id)
    if media == "image":
        workflow_name = (
            (req.workflow or "").strip()
            or str(cfg.get("image_workflow") or "").strip()
            or _DEFAULT_IMAGE_WORKFLOW
        )
    else:
        workflow_name = (
            (req.workflow or "").strip()
            or str(cfg.get("workflow") or "").strip()
            or _DEFAULT_WORKFLOW
        )
    try:
        workflow, mapping = comfyui_exporter.load_workflow_pair(workflow_name)
    except FileNotFoundError as exc:
        raise UpscaleError(str(exc)) from exc
    except (json.JSONDecodeError, ValueError) as exc:
        raise UpscaleError(f"workflow/mapping 无效：{exc}") from exc

    base = paths.comfy_base_url(None)
    input_path = Path(req.input_path)
    if media == "image":
        suffix = image_format_suffix(input_path)
        remote = comfyui_exporter.upload_image(
            base, input_path, remote_name=f"{run_id}_input{suffix}"
        )
        overrides = {
            "image": remote,
            "multiplier": info["multiplier"],
            "seed": info["seed"],
            "filename_prefix": f"upscale/{run_id}",
        }
        result_seed = int(info["seed"])
    else:
        remote = comfyui_exporter.upload_video(
            base, input_path, remote_name=f"{run_id}_input{input_path.suffix}"
        )
        overrides = {
            "file": remote,
            "multiplier": info["multiplier"],
            "filename_prefix": f"upscale/{run_id}",
        }
        result_seed = 0
    try:
        submissions = comfyui_exporter.submit(
            _to_synthetic_result(run_id, seed=result_seed),
            workflow,
            mapping,
            overrides=overrides,
            wait=False,
        )
    except Exception as exc:  # noqa: BLE001 - submit 单条外的意外错误也要报原文
        raise UpscaleError(f"ComfyUI 提交失败：{exc}") from exc
    entry = submissions[0] if submissions else {}
    if not entry.get("ok"):
        raise UpscaleError(str(entry.get("error") or "ComfyUI 提交失败"))
    prompt_id = str(entry.get("prompt_id") or "") or ""
    if not prompt_id:
        raise UpscaleError("ComfyUI 未返回 prompt_id")

    manifest = _new_manifest(req, run_id, media=media, target=target, job_id=prompt_id)
    manifest["status"] = "in_progress"
    manifest["job"]["status"] = "queued"
    manifest["job"]["workflow"] = workflow_name
    nodes = mapping.get("output_nodes")
    manifest["job"]["output_nodes"] = [str(n) for n in nodes] if isinstance(nodes, list) and nodes else []
    manifest["compute"] = _compute_block(media, info)
    _write_manifest(run_dir, manifest)
    return manifest


def _compute_block(media: str, info: dict[str, Any]) -> dict[str, Any]:
    """manifest.compute：视频沿用老键，图片用画幅表 + seed 新键。"""
    if media == "image":
        return {
            "source_width": info["width"],
            "source_height": info["height"],
            "target_width": info["target_width"],
            "target_height": info["target_height"],
            "aspect_ratio": info.get("aspect_ratio") or "",
            "multiplier": float(info.get("multiplier") or 0.0),
            "seed": info.get("seed"),
        }
    return {
        "source_width": info["width"],
        "source_height": info["height"],
        "source_short": info["source_short"],
        "target_short": info["target_short"],
        "multiplier": float(info.get("multiplier") or 0.0),
    }


def _info_from_compute(media: str, compute: dict[str, Any]) -> dict[str, Any]:
    """refresh 续查时从 manifest.compute 还原 info（够 _finalize_success 用）。"""
    if media == "image":
        return {
            "width": compute.get("source_width") or 0,
            "height": compute.get("source_height") or 0,
            "target_width": compute.get("target_width") or 0,
            "target_height": compute.get("target_height") or 0,
            "aspect_ratio": compute.get("aspect_ratio") or "",
            "multiplier": compute.get("multiplier") or 1.0,
            "seed": compute.get("seed"),
            "passthrough": False,
        }
    return {
        "width": compute.get("source_width") or 0,
        "height": compute.get("source_height") or 0,
        "source_short": compute.get("source_short") or 0,
        "target_short": compute.get("target_short") or 0,
        "multiplier": compute.get("multiplier") or 1.0,
        "passthrough": False,
    }


def _download_output(client, base: str, file: dict[str, str]) -> bytes:
    params = {
        "filename": file.get("filename", ""),
        "subfolder": file.get("subfolder", ""),
        "type": file.get("type", "output"),
    }
    resp = client.get(f"{base.rstrip('/')}/view", params=params, timeout=60)
    resp.raise_for_status()
    if not resp.content:
        raise UpscaleError(f"ComfyUI 输出为空：{file}")
    return resp.content


def _refresh_comfyui(
    run_id: str, manifest: dict[str, Any], info: dict[str, Any], submitted_at: float
) -> dict[str, Any]:
    """ComfyUI 分支：单次查 /history，终态收片，否则返回当前摘要。"""
    run_dir = _run_dir(run_id)
    job_id = str((manifest.get("job") or {}).get("id") or "")
    base = paths.comfy_base_url(None)
    try:
        with comfyui_exporter._httpx_client(timeout=60.0) as client:
            resp = client.get(f"{base}/history/{job_id}", timeout=30)
        entry = (resp.json() or {}).get(job_id) if resp.status_code == 200 else None
    except Exception as exc:  # noqa: BLE001 - 网络抖动不该打断轮询节奏
        summary = _summary(manifest)
        summary["poll_error"] = str(exc)
        return summary
    if entry is None:
        # 还没进 history（排队中 / 已执行完被清）——状态不变
        return _summary(manifest)
    status = entry.get("status") or {}
    for msg_type, msg_data in status.get("messages", []) or []:
        if msg_type == "execution_error":
            return _mark(
                run_dir, manifest, status="failed",
                error=f"ComfyUI execution error: {json.dumps(msg_data, ensure_ascii=False)[:400]}",
            )
    if not (status.get("completed") or "outputs" in entry):
        manifest["status"] = "in_progress"
        manifest["job"]["status"] = "running"
        _write_manifest(run_dir, manifest)
        return _summary(manifest)

    output_nodes = output_nodes_of(manifest)
    files = comfyui_exporter._output_filenames(entry, output_nodes)
    if not files:
        return _mark(run_dir, manifest, status="failed", error="ComfyUI 执行完成但没有输出文件")
    try:
        with comfyui_exporter._httpx_client(timeout=600.0) as client:
            data = _download_output(client, base, files[0])
    except Exception as exc:  # noqa: BLE001
        return _mark(run_dir, manifest, status="failed", error=f"ComfyUI 输出下载失败：{exc}")
    suffix = Path(str(files[0].get("filename") or "")).suffix
    if not suffix:
        suffix = ".png" if _manifest_media(manifest) == "image" else ".mp4"
    destination = run_dir / "original" / f"000000{suffix}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return _finalize_success(run_dir, manifest, destination, info, submitted_at)


def output_nodes_of(manifest: dict[str, Any]) -> list[str] | None:
    """收片范围：提交时存进 manifest.job.output_nodes 的 mapping 声明。"""
    nodes = (manifest.get("job") or {}).get("output_nodes") or []
    return [str(n) for n in nodes] or None


# ---------- ffmpeg 后端 ----------


def _ffmpeg_command(source: Path, destination: Path, info: dict[str, Any]) -> list[str]:
    """lanczos 等比放大 + libx264 重编码（编码参数对齐 video.render_video）。

    输出宽高按 multiplier 各自取偶（yuv420p 要求偶数边）；音频统一转 aac，
    防源容器（如 webm 的 opus）拷进 mp4 失败。
    """
    width = int(info["width"] * info["multiplier"])
    height = int(info["height"] * info["multiplier"])
    width += width % 2
    height += height % 2
    from charvar.video import _ffmpeg_bin

    return [
        _ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(source),
        "-vf", f"scale={width}:{height}:flags=lanczos",
        "-c:v", "libx264", "-preset", "medium", "-crf", "18",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        "-c:a", "aac", "-b:a", "192k",
        str(destination),
    ]


def _ffmpeg_command_image(source: Path, destination: Path, info: dict[str, Any]) -> list[str]:
    """图片 lanczos 插值，PNG 无损输出（保留 alpha）：单帧，无音频流。"""
    from charvar.video import _ffmpeg_bin

    width = int(info["output_width"])
    height = int(info["output_height"])
    return [
        _ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(source),
        "-vf", f"scale={width}:{height}:flags=lanczos",
        "-frames:v", "1",
        str(destination),
    ]


def _finalize_success(
    run_dir: Path, manifest: dict[str, Any], output_path: Path,
    info: dict[str, Any], submitted_at: float,
) -> dict[str, Any]:
    """成品已落盘：缩略图/海报 → 探测尺寸 → result 写 manifest → ready。"""
    media = _manifest_media(manifest)
    request = manifest.get("request") or {}
    common = dict(
        run_id=str(manifest.get("run_id") or ""),
        media=media,  # type: ignore[arg-type]
        backend=str(request.get("backend") or "comfyui"),  # type: ignore[arg-type]
        manifest_path="",
        job_id=str((manifest.get("job") or {}).get("id") or ""),
        status="ready",
        target=str(request.get("target") or ""),
        source_width=int(info.get("width") or 0),
        source_height=int(info.get("height") or 0),
        multiplier=float(info.get("multiplier") or 0.0),
        passthrough=bool(info.get("passthrough")),
        duration_ms=int((time.time() - submitted_at) * 1000),
    )
    if media == "image":
        thumb = _make_image_thumb(output_path, run_dir)
        try:
            out_w, out_h = probe_image_size(output_path)
        except UpscaleError:
            out_w, out_h = 0, 0
        result = UpscaleResult(
            **common,
            image_path=str(output_path),
            thumb_path=str(thumb) if thumb else "",
            target_width=int(info.get("target_width") or 0),
            target_height=int(info.get("target_height") or 0),
            width=out_w,
            height=out_h,
            seed=info.get("seed"),
        )
    else:
        poster = _make_poster(output_path, run_dir)
        try:
            out_w, out_h = probe_video_size(output_path)
        except UpscaleError:
            out_w, out_h = 0, 0
        result = UpscaleResult(
            **common,
            video_path=str(output_path),
            poster_path=str(poster) if poster else "",
            source_short=info["source_short"],
            target_short=info["target_short"],
            width=out_w,
            height=out_h,
        )
    out = str(request.get("out") or "")
    _write_out(result, Path(out) if out else None)
    result.manifest_path = str(run_dir / "manifest.json")
    manifest["result"] = result.model_dump()
    manifest = _mark(run_dir, manifest, status="ready", error="")
    clear_staged_inputs([str(request.get("staged_input_id") or "")])
    return manifest


def _run_ffmpeg(
    run_id: str, req: UpscaleRequest, info: dict[str, Any], manifest: dict[str, Any], submitted_at: float
) -> UpscaleResult:
    """同步跑 ffmpeg（CLI wait=True 路径）；失败写 manifest failed 并抛错。"""
    run_dir = _run_dir(run_id)
    media = _manifest_media(manifest)
    suffix = ".png" if media == "image" else ".mp4"
    tmp = run_dir / "original" / f".ups-000000{suffix}"  # 先写临时名，成功后原子改名
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.unlink(missing_ok=True)
    cmd = (
        _ffmpeg_command_image(Path(req.input_path), tmp, info)
        if media == "image"
        else _ffmpeg_command(Path(req.input_path), tmp, info)
    )
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=3600)
    except subprocess.TimeoutExpired:
        _mark(run_dir, manifest, status="failed", error="ffmpeg 放大超时（1h）")
        raise UpscaleError("ffmpeg 放大超时（1h）") from None
    if proc.returncode != 0:
        detail = (proc.stderr or b"").decode("utf-8", "replace")[-400:]
        _mark(run_dir, manifest, status="failed", error=f"ffmpeg 放大失败：{detail}")
        raise UpscaleError(f"ffmpeg 放大失败：{detail}")
    destination = run_dir / "original" / f"000000{suffix}"
    tmp.replace(destination)
    final_manifest = _finalize_success(run_dir, manifest, destination, info, submitted_at)
    if final_manifest.get("status") != "ready":
        raise UpscaleError(str(final_manifest.get("error") or "ffmpeg 收尾失败"))
    return UpscaleResult(**(final_manifest.get("result") or {}))


def _ffmpeg_worker(run_id: str, req: UpscaleRequest, info: dict[str, Any]) -> None:
    """web wait=False 的后台线程：跑完写终态（异常也不许裸崩）。"""
    try:
        manifest = read_manifest(run_id)
        _run_ffmpeg(run_id, req, info, manifest, float(manifest.get("submitted_at") or time.time()))
    except Exception as exc:  # noqa: BLE001 - 线程边界：兜一切错并落盘留痕
        try:
            manifest = read_manifest(run_id)
            _mark_if_open(_run_dir(run_id), manifest, status="failed",
                          error=f"{type(exc).__name__}: {exc}")
        except Exception:  # noqa: BLE001
            pass


# ---------- 已达标分支 ----------


def _finalize_passthrough(
    run_id: str, req: UpscaleRequest, info: dict[str, Any], manifest: dict[str, Any], submitted_at: float
) -> UpscaleResult:
    """源已达标（视频短边 / 图片长边 ≥ 目标）：原样复制当产物（两条后端同规则）。"""
    run_dir = _run_dir(run_id)
    media = _manifest_media(manifest)
    input_path = Path(req.input_path)
    if media == "image":
        suffix = image_format_suffix(input_path)
    else:
        ext_map = {"video/mp4": ".mp4", "video/mov": ".mov", "video/webm": ".webm"}
        from charvar import openrouter_video

        mime = openrouter_video.sniff_video_ref(input_path)
        suffix = ext_map.get(mime, ".mp4")
    destination = run_dir / "original" / f"000000{suffix}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if input_path.resolve() != destination.resolve():
        shutil.copyfile(input_path, destination)
    info["passthrough"] = True
    info["multiplier"] = 0.0
    final = _finalize_success(run_dir, manifest, destination, info, submitted_at)
    result = UpscaleResult(**(final.get("result") or {}))
    _write_out(result, req.out)
    return result


# ---------- 对外入口 ----------


def refresh(run_id: str, db_path: Path | None = None) -> dict[str, Any]:
    """查一次作业并收片（web /upscales/{id}/status 的引擎，幂等）。

    终态（ready/failed）或没有 job 的记录：直接读 manifest 返回摘要；
    comfyui 分支查一次 /history（未完成 → 状态不变）；ffmpeg 分支只读
    manifest（后台线程自己会写终态）。网络抖动以 poll_error 暴露，不打断轮询。
    """
    manifest = read_manifest(run_id)
    status = str(manifest.get("status") or "")
    job_id = str((manifest.get("job") or {}).get("id") or "")
    if status in ("ready", "failed") or not job_id:
        if not status:  # 脏数据兜底：有 job 没 status
            manifest = _mark(_run_dir(run_id), manifest, status="failed",
                             error=manifest.get("error") or "提交失败")
        return _summary(manifest)
    backend = str((manifest.get("request") or {}).get("backend") or "comfyui")
    if backend == "ffmpeg":
        return _summary(manifest)  # 后台线程写终态；这里只读
    media = _manifest_media(manifest)
    compute = manifest.get("compute") or {}
    info = _info_from_compute(media, compute)
    try:
        return _refresh_comfyui(run_id, manifest, info, float(manifest.get("submitted_at") or time.time()))
    except Exception as exc:  # noqa: BLE001 - 收片失败的意外错误也落盘留痕
        message = f"{type(exc).__name__}: {exc}"
        manifest = _mark(_run_dir(run_id), manifest, status="failed", error=message)
        return _summary(manifest)


def generate(
    req: UpscaleRequest,
    db_path: Path | None = None,
    *,
    poll_interval: float = 5.0,
    timeout_s: float | None = None,
) -> UpscaleResult:
    """跑一次放大（视频或图片），返回结果（含落盘路径与 manifest 路径）。

    ``wait=True``（CLI 默认）：阻塞到终态（ready → 成品；failed → 抛错）；
    ``wait=False``（web）：提交即返回 pending，后续由 :func:`refresh` 收片
    （ffmpeg 分支是后台线程，comfyui 分支轮询 ComfyUI history）。失败也留痕。
    """
    media = validate(req, db_path)
    cfg = _config(db_path)
    target = _resolve_target(media, req.target, cfg)
    run_id = _new_run_id(media)
    run_dir = _run_dir(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)
    submitted_at = time.time()

    try:
        if media == "image":
            width, height = probe_image_size(Path(req.input_path))
        else:
            width, height = probe_video_size(Path(req.input_path))
    except UpscaleError as exc:
        manifest = _new_manifest(req, run_id, media=media, target=target)
        _mark(run_dir, manifest, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise

    if media == "image":
        plan = image_plan(width, height, target)
        info: dict[str, Any] = {
            "width": width,
            "height": height,
            "target_width": plan["target_width"],
            "target_height": plan["target_height"],
            "aspect_ratio": plan["aspect_ratio"],
            "multiplier": plan["multiplier"],
            "output_width": plan["output_width"],
            "output_height": plan["output_height"],
            "passthrough": plan["passthrough"],
            "seed": None,
        }
    else:
        target_short = _TARGET_SHORT[target]
        source_short = min(width, height)
        info = {
            "width": width,
            "height": height,
            "source_short": source_short,
            "target_short": target_short,
            "passthrough": False,
        }
        if source_short >= target_short:
            info["passthrough"] = True
        else:
            info["multiplier"] = compute_multiplier(source_short, target_short)

    if info.get("passthrough"):
        # 用户拍板：源已达标 → 原样返回不放大（SeedVR2 是超分模型，缩小不出增益）
        manifest = _new_manifest(req, run_id, media=media, target=target)
        manifest["submitted_at"] = submitted_at
        manifest["compute"] = _compute_block(media, info)
        _write_manifest(run_dir, manifest)
        return _finalize_passthrough(run_id, req, info, manifest, submitted_at)

    manifest = _new_manifest(req, run_id, media=media, target=target)
    try:
        if req.backend == "comfyui":
            if media == "image":
                info["seed"] = resolve_seed(req.seed)
            manifest = _submit_comfyui(req, run_id, info, media, target, cfg)
        else:
            manifest["job"]["id"] = "ffmpeg"
            manifest["status"] = "in_progress"
            manifest["job"]["status"] = "running"
            manifest["submitted_at"] = submitted_at
            manifest["compute"] = _compute_block(media, info)
            _write_manifest(run_dir, manifest)
    except Exception as exc:  # noqa: BLE001 - 提交失败也要留痕（历史列表能看见原因）
        _mark(run_dir, manifest, status="failed", error=f"{type(exc).__name__}: {exc}")
        raise
    manifest["submitted_at"] = submitted_at
    _write_manifest(run_dir, manifest)

    def _pending() -> UpscaleResult:
        return UpscaleResult(
            run_id=run_id,
            media=media,  # type: ignore[arg-type]
            backend=req.backend,  # type: ignore[arg-type]
            manifest_path=str(run_dir / "manifest.json"),
            job_id=str((manifest.get("job") or {}).get("id") or ""),
            status="pending",
            target=target,
            source_width=width,
            source_height=height,
            target_width=int(info.get("target_width") or 0),
            target_height=int(info.get("target_height") or 0),
            source_short=int(info.get("source_short") or 0),
            target_short=int(info.get("target_short") or 0),
            multiplier=float((manifest.get("compute") or {}).get("multiplier") or 0),
            seed=info.get("seed"),
        )

    if not req.wait:
        if req.backend == "ffmpeg":
            threading.Thread(
                target=_ffmpeg_worker, args=(run_id, req, info), daemon=True, name=f"upscale-{run_id}"
            ).start()
        return _pending()

    if req.backend == "ffmpeg":
        return _run_ffmpeg(run_id, req, info, manifest, submitted_at)

    # comfyui wait=True：阻塞轮询 refresh 到终态
    timeout = 1800.0 if timeout_s is None else float(timeout_s)
    deadline = time.time() + timeout
    while True:
        summary = refresh(run_id, db_path)
        if summary.get("status") in ("ready", "failed"):
            break
        if time.time() >= deadline:
            manifest["submitted_at"] = submitted_at
            _write_manifest(run_dir, manifest)
            raise UpscaleTimeout(
                f"放大作业 {run_id} 在 {timeout:.0f}s 内未完成（仍在跑，manifest 保留，可再查）"
            )
        time.sleep(poll_interval)
    final = read_manifest(run_id)
    if final.get("status") == "failed":
        raise UpscaleError(str(final.get("error") or "放大作业失败"))
    result = UpscaleResult(**(final.get("result") or {}))
    _write_out(result, req.out)
    return result
