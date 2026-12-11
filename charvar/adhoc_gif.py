"""GIF：给一段提示词出一张动画图（OpenRouter gpt-image-2.6 系原生动画输出）。

与音乐（``charvar.adhoc_music``）/ 语音（``adhoc_tts``）同构的**同步**通路：
网页「GIF」页与 CLI ``charvar gif`` 是同一套参数语义、同一套落盘、同一份 manifest；
不进主体档案 6 槽位、不跑预设批量、不落 runs 表。

API 语义（见 docs/GIF通路.md）：
- 触发 = ``POST /api/v1/images`` 请求体里 ``output_format: "gif"``（模型目录
  ``output_format.values`` 含 gif 才有动画能力，全库只有 gpt-image-2.6 声明）；
- ``frame_count``（2-64）/ ``frame_duration_ms``（20-2000）是 API 层全局参数，
  目录不声明逐模型值，越界由 provider 拒收 → openrouter_image 自动降级兜底；
- 帧渲染拼在一张 sprite sheet 上（固定像素预算），画幅只给 ``aspect_ratio``
  不发 ``size`` —— 由 ``openrouter_image.build_gif_body`` 执行，这里不管；
- 产物按魔数嗅探：正常是 ``.gif`` 动画；个别 provider 返回静态图也算成功，
  记实际帧数让前端/CLI 能看出差别。

参考图：上传暂存（五件套，独立 ``_refs/`` 池 —— 与图片页 ``adhoc._refs``、
视频页 ``adhoc_video._refs`` 分开，互相清理不误删）；spec→路径的解析在 api 层
（只认 id 不认路径）。服务层收已解析好的 ``reference_paths``。

红线（同 AGENTS.md / adhoc_music）：
- 出网走 ``charvar.openrouter_image`` 客户端（trust_env=False + resolve_proxy）；
- 不引入随机源：seed 由调用方显式给（空 = 不发送）；
- run_id 直接拼路径（``gif_`` 前缀 + 自拦 ``..``，别退回 assets.safe_run_id）；
- 失败也写 manifest 留痕；staged 参考图成功即清、失败保留以便重试。
"""
from __future__ import annotations

import json
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from charvar import assets, paths, settings_service
from charvar.openrouter_image import OpenRouterImageError as _ORImageError

Backend = Literal["openrouter"]


class AdhocGifError(ValueError):
    """参数或环境错误（API 层转 400，CLI 层转友好提示）。"""


class GifRequest(BaseModel):
    """一次 GIF 生成的请求。"""

    prompt: str
    backend: Backend = "openrouter"
    model: str | None = None  # OpenRouter slug；空 = 设置页/env 默认（flare）
    frame_count: int | None = None  # 2-64；None = 不发（provider 默认 ~9）
    frame_duration_ms: int | None = None  # 20-2000；None = 不发（~200）
    aspect_ratio: str = ""  # 空 = 不发（auto 语义交给 provider）；值须在模型枚举
    background: str = ""  # auto/transparent/opaque；空或 auto = 不发
    n: int | None = None  # 张数 1-10（>1 时多张动画一起出，按整张 sheet 计费×N）；None = 不发（=1）
    quality: str | None = None  # 目录声明才发
    seed: str = ""  # 空 = 不发送；显式给才透传
    reference_paths: list[Path] = Field(default_factory=list)  # ≤4（spec 在 api 层解析）
    staged_ref_ids: list[str] = Field(default_factory=list)  # 暂存参考图 id，成功后清理
    out: Path | None = None

    def request_model(self) -> str:
        """请求里给的模型（空串/None = None，让上层走设置页链路）。"""
        return (self.model or "").strip() or None

    def request_seed(self) -> int | None:
        """请求里给的 seed（空串 = None = 不发送；非法整数 = 原样报 400）。"""
        raw = str(self.seed or "").strip()
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError as exc:
            raise AdhocGifError(f"seed 必须是整数，收到：{raw!r}") from exc


class GifResult(BaseModel):
    """一次 GIF 生成的结果。"""

    run_id: str
    gif_path: str  # 第一张（单张场景即唯一产物）
    gif_paths: list[str] = Field(default_factory=list)  # 全部产物（n>1 时多个）
    thumb_path: str = ""  # 第一张的缩略图
    provider: Backend
    manifest_path: str = ""
    model: str | None = None
    image_count: int = 1
    seed_sent: int | None = None  # 实际发送的 seed（None = 没发，清单没声明就不发）
    ext: str = ""
    media_type: str = ""
    background: str = ""  # 实际发送的 background（空 = 没发）
    frame_count: int | None = None  # 请求的帧数（None = 不发）
    frame_duration_ms: int | None = None
    frames_actual: int = 0  # PIL 数出的实际帧数（静态图 = 1）；取第一张
    aspect_ratio: str = ""
    quality: str | None = None
    size_bytes: int = 0  # 全部产物合计
    cost_real: float | None = None  # 实收（usage.cost；n>1 时为整单）
    duration_ms: int = 0


# ---------- 落盘目录 ----------


def gif_root() -> Path:
    """GIF 根目录：``<data>/generated/adhoc_gif/``。"""
    return paths.data_dir() / "generated" / "adhoc_gif"


def _new_run_id() -> str:
    """本次生成的 id：只含 ``[A-Za-z0-9_.-]``。"""
    return f"gif_{time.strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:8]}"


# run_id 必须是「gif_ 前缀 + 安全字符集」。与 adhoc / music / video 同款：
# run_id 直接拼进路径，assets.safe_run_id 的正则放行 ".."，这里必须自己拦。
_RUN_ID_RE = re.compile(r"^gif_[A-Za-z0-9_.-]+$")


def run_dir(run_id: str) -> Path:
    """公开的 run 目录（对外服务产物用；非法 id 直接报错，不拼路径）。"""
    if not _RUN_ID_RE.fullmatch(str(run_id)) or ".." in str(run_id):
        raise AdhocGifError(f"非法 run_id：{run_id}")
    return gif_root() / str(run_id)


def gif_file(run_id: str, index: int = 0) -> Path:
    """某次生成的第 ``index`` 张产物（``original/`` 按落盘顺序；n>1 时有多张）。"""
    directory = run_dir(run_id) / "original"
    files = sorted(path for path in directory.iterdir() if path.is_file()) if directory.is_dir() else []
    if not files:
        raise FileNotFoundError(f"没有 GIF 产物：{run_id}")
    if index < 0 or index >= len(files):
        raise FileNotFoundError(f"这次生成没有第 {index + 1} 张产物（共 {len(files)} 张）：{run_id}")
    return files[index]


def thumb_file(run_id: str, index: int = 0) -> Path:
    """某次生成的第 ``index`` 张缩略图（``thumbs/``，首帧静态 WebP）。"""
    directory = run_dir(run_id) / "thumbs"
    files = sorted(path for path in directory.iterdir() if path.is_file()) if directory.is_dir() else []
    if not files:
        raise FileNotFoundError(f"没有缩略图：{run_id}")
    if index < 0 or index >= len(files):
        raise FileNotFoundError(f"这次生成没有第 {index + 1} 张缩略图（共 {len(files)} 张）：{run_id}")
    return files[index]


# ---------- 暂存参考图（五件套，照 adhoc_video；独立池不与 _refs/_vrefs 混用） ----------

_STAGED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}


def refs_dir() -> Path:
    """网页上传的参考图暂存目录（``_refs/``）—— 提交成功就没用了，可随时清。"""
    return gif_root() / "_refs"


def save_staged_reference(data: bytes, filename: str = "") -> Path:
    """把上传的图存到暂存目录，返回路径。

    后缀按**实际图片格式**判（用 PIL 读），不信任上传时的文件名；
    GIF 不作参考图（参考图是给模型的静态输入，动画帧没有意义）。
    """
    import io

    from PIL import Image

    if not data:
        raise AdhocGifError("参考图是空的")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.load()
            fmt = (image.format or "").upper()
    except Exception as exc:  # noqa: BLE001
        raise AdhocGifError(f"参考图不是可识别的图片：{exc}") from exc
    suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(fmt)
    if suffix is None:
        raise AdhocGifError(f"不支持的参考图格式：{fmt or '未知'}")
    target = refs_dir() / f"{uuid.uuid4().hex}{suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def staged_reference(ref_id: str) -> Path:
    """按 id 取暂存图路径（非法 id 报错）。"""
    if not re.fullmatch(r"[0-9a-f]{32}", str(ref_id or "")):
        raise AdhocGifError(f"非法参考图 id：{ref_id}")
    matches = sorted(refs_dir().glob(f"{ref_id}.*"))
    for path in matches:
        if path.suffix.lower() in _STAGED_SUFFIXES and path.is_file():
            return path
    raise AdhocGifError(f"参考图不存在或已清理：{ref_id}")


def clear_staged_references(ref_ids: list[str]) -> None:
    """删掉用完的暂存图（生成成功后调用，失败时保留以便重试）。"""
    for ref_id in ref_ids or []:
        try:
            staged_reference(ref_id).unlink(missing_ok=True)
        except AdhocGifError:
            continue


def prune_staged_references(max_age_s: float = 24 * 3600) -> int:
    """清掉过期未用的暂存图，返回删掉几个（传了图没点生成就走了的兜底）。"""
    directory = refs_dir()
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
    """manifest 留痕的 run 目录名，时间倒序（run_id 自带时间前缀）。"""
    root = gif_root()
    if not root.is_dir():
        return []
    names = sorted(
        d.name
        for d in root.iterdir()
        if d.is_dir() and not d.name.startswith("_") and (d / "manifest.json").exists()
    )
    names.reverse()
    return names


def count_recent() -> int:
    """manifest 留痕的 run 总数（「最近生成」翻页用）。"""
    return len(_recent_run_names())


def list_recent(limit: int = 20, offset: int = 0) -> list[dict[str, Any]]:
    """最近的 GIF 记录（读 manifest.json，按时间倒序）。"""
    root = gif_root()
    if not root.is_dir():
        return []
    start = max(0, int(offset))
    window = _recent_run_names()[start : start + max(1, int(limit))]
    records: list[dict[str, Any]] = []
    for name in window:
        directory = root / name
        try:
            manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        request = manifest.get("request") or {}
        status = str(manifest.get("status") or "")
        has_gif = False
        if status == "ready":
            original = directory / "original"
            has_gif = original.is_dir() and any(original.iterdir())
        result = manifest.get("result") or {}
        records.append(
            {
                "run_id": directory.name,
                "created_at": manifest.get("created_at") or "",
                "backend": request.get("backend") or "openrouter",
                "prompt": request.get("prompt") or "",
                "model": result.get("model") or request.get("model") or "",
                "frame_count": result.get("frame_count") or request.get("frame_count"),
                "frames_actual": result.get("frames_actual"),
                "image_count": result.get("image_count") or 1,
                "size_bytes": result.get("size_bytes") or 0,
                "cost_real": result.get("cost_real"),
                "status": status or "failed",
                "error": manifest.get("error") or "",
                # 只查过（未终态）与失败的记录没有产物 → 前端别去取（否则 404）
                "has_gif": has_gif,
            }
        )
    return records


def read_manifest(run_id: str) -> dict[str, Any]:
    """读某个 run 的 manifest。"""
    path = run_dir(run_id) / "manifest.json"
    if not path.exists():
        raise FileNotFoundError(f"没有 manifest：{run_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def delete_run(run_id: str) -> None:
    """删掉一个 run 的产物目录（原图/缩略图/manifest 一并）。非法 id 报错。"""
    directory = run_dir(run_id)
    if not directory.is_dir():
        raise FileNotFoundError(f"没有记录：{run_id}")
    shutil.rmtree(directory)


def _write_manifest(run_dir_path: Path, manifest: dict[str, Any]) -> None:
    path = run_dir_path / "manifest.json"
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


def _new_manifest(req: GifRequest, run_id: str, *, model: str = "") -> dict[str, Any]:
    return {
        "run_id": run_id,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "request": {
            "backend": req.backend,
            "prompt": req.prompt,
            "model": req.model,
            "frame_count": req.frame_count,
            "frame_duration_ms": req.frame_duration_ms,
            "aspect_ratio": req.aspect_ratio,
            "background": req.background,
            "n": req.n,
            "quality": req.quality,
            "seed": req.seed,
            "reference_count": len(req.reference_paths),
            "staged_ref_ids": list(req.staged_ref_ids),
            "out": str(req.out or ""),
        },
        "job": {"model": model},
        "status": "in_progress",
        "result": None,
        "error": "",
    }


def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
    """精简摘要（URL 由 api 层拼，这里只给数据）。"""
    result = manifest.get("result") or {}
    request = manifest.get("request") or {}
    job = manifest.get("job") or {}
    return {
        "run_id": manifest.get("run_id") or "",
        "status": manifest.get("status") or "failed",
        "error": manifest.get("error") or "",
        "model": result.get("model") or job.get("model") or request.get("model") or "",
        "prompt": request.get("prompt") or "",
        "seed_sent": result.get("seed_sent"),
        "ext": result.get("ext") or "",
        "image_count": result.get("image_count") or 1,
        "background": result.get("background") or request.get("background") or "",
        "frame_count": result.get("frame_count") or request.get("frame_count"),
        "frame_duration_ms": result.get("frame_duration_ms") or request.get("frame_duration_ms"),
        "frames_actual": result.get("frames_actual"),
        "aspect_ratio": result.get("aspect_ratio") or request.get("aspect_ratio") or "",
        "quality": result.get("quality") or request.get("quality"),
        "size_bytes": result.get("size_bytes") or 0,
        "cost_real": result.get("cost_real"),
        "duration_ms": result.get("duration_ms") or 0,
    }


# ---------- 校验与模型链 ----------


# 参考图上限与生图通路共用（openrouter_image._MAX_REFERENCES = 4）；
# sunburst/flare 目录其实声明到 16，但 charvar 参考 spec 体系全线限 4，这里对齐。
_MAX_REFERENCES = 4

_FRAME_COUNT_RANGE = (2, 64)
_FRAME_DURATION_RANGE = (20, 2000)
_N_RANGE = (1, 10)
_BACKGROUNDS = ("auto", "transparent", "opaque")


def validate(req: GifRequest, model: str | None = None) -> None:
    """请求自检：能在发请求前发现的错就别浪费一次提交（提交即计费）。"""
    if not req.prompt or not req.prompt.strip():
        raise AdhocGifError("提示词（prompt）为空")
    model_id = (model or "").strip()
    if not model_id:
        model_id = _resolve_model(req)
    if not model_id:
        raise AdhocGifError("解析不出生效的 GIF 模型（检查设置页 / OP_GIF_MODEL）")
    if req.frame_count is not None:
        low, high = _FRAME_COUNT_RANGE
        if not low <= int(req.frame_count) <= high:
            raise AdhocGifError(f"frame_count 必须在 {low}-{high} 之间，收到 {req.frame_count}")
    if req.frame_duration_ms is not None:
        low, high = _FRAME_DURATION_RANGE
        if not low <= int(req.frame_duration_ms) <= high:
            raise AdhocGifError(f"frame_duration_ms 必须在 {low}-{high} 之间，收到 {req.frame_duration_ms}")
    if req.n is not None:
        low, high = _N_RANGE
        if not low <= int(req.n) <= high:
            raise AdhocGifError(f"张数（n）必须在 {low}-{high} 之间，收到 {req.n}")
    bg = (req.background or "").strip().lower()
    if bg and bg not in _BACKGROUNDS:
        raise AdhocGifError(f"background 只支持 {' / '.join(_BACKGROUNDS)}，收到：{req.background!r}")
    if len(req.reference_paths) > _MAX_REFERENCES:
        raise AdhocGifError(f"参考图最多 {_MAX_REFERENCES} 张，收到 {len(req.reference_paths)} 张")
    for path in req.reference_paths:
        if not Path(path).exists():
            raise AdhocGifError(f"参考图不存在：{path}")
    # seed 提前验型（非法整数在这里拦，不浪费一次计费提交）
    req.request_seed()


def _conn(db_path: Path | None = None):
    from charvar import storage

    return storage.connect(db_path)


def _resolve_model(req: GifRequest, db_path: Path | None = None) -> str:
    """模型默认链：请求显式 > 设置页（DB） > env（OP_GIF_MODEL） > 缺省 flare。

    设置页的 ``openrouter_gif_config`` 收口了 DB > env > 缺省整条链，
    这里不再叠 env 读取。
    """
    with _conn(db_path) as conn:
        cfg = settings_service.openrouter_gif_config(conn)
    return (req.request_model() or "").strip() or str(cfg["model"]).strip()


# ---------- --out 与收尾 ----------


def _write_out(result: GifResult, out: Path | None) -> None:
    """``--out`` 指定路径时再落一份出去（产物本体不动，只是复制）。"""
    if out is None or not result.gif_path:
        return
    source = Path(result.gif_path)
    destination = Path(out).expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    result.gif_path = str(destination)


def _mark(run_dir_path: Path, manifest: dict[str, Any], **patch: Any) -> dict[str, Any]:
    """小工具：就地改 manifest 若干键并落盘。"""
    patch.setdefault("finalized_at", time.strftime("%Y-%m-%d %H:%M:%S"))
    manifest.update(patch)
    _write_manifest(run_dir_path, manifest)
    return manifest


# ---------- 对外入口 ----------


def generate(req: GifRequest, db_path: Path | None = None, *, timeout_s: float | None = None) -> GifResult:
    """跑一次 GIF 生成，返回结果（含落盘路径与 manifest 路径）。

    同步一步到终态：调 ``openrouter_image.generate_gif`` → 落盘 → 缩略图 →
    manifest 收尾，失败也留痕（manifest 记下失败原因方便回头查）。
    sprite sheet 渲染（多帧）比单张静态图慢，请求超时默认沿用生图 300s。
    """
    from charvar import openrouter_image
    from PIL import Image

    model = _resolve_model(req, db_path)
    validate(req, model)
    seed = req.request_seed()
    run_id = _new_run_id()
    run_dir_path = gif_root() / run_id
    run_dir_path.mkdir(parents=True, exist_ok=True)
    started = time.time()

    manifest = _new_manifest(req, run_id, model=model)
    manifest["submitted_at"] = started
    _write_manifest(run_dir_path, manifest)

    with _conn(db_path) as conn:
        creds = settings_service.openrouter_credentials(conn)
    try:
        outcome = openrouter_image.generate_gif(
            prompt=req.prompt,
            model=model,
            aspect_ratio=req.aspect_ratio or None,
            quality=req.quality,
            background=req.background or None,
            n=req.n,
            seed=seed,
            frame_count=req.frame_count,
            frame_duration_ms=req.frame_duration_ms,
            reference_paths=req.reference_paths,
            api_key=creds["api_key"],
            base_url=creds["base_url"],
            timeout_s=timeout_s,
        )
    except Exception as exc:  # noqa: BLE001 - 失败也要留痕（历史列表里能看见失败原因）
        message = str(exc)
        if isinstance(exc, _ORImageError):
            message = f"OpenRouter GIF 生成失败：{message}"
        manifest = _mark(run_dir_path, manifest, status="failed", error=f"{type(exc).__name__}: {message}")
        raise AdhocGifError(message) from exc

    # 多张（n>1）逐张嗅探落盘；全批有不可识别的产物就整单失败（不落半个半成品）
    payloads: list[tuple[str, bytes, str]] = []
    for position, data in enumerate(outcome.images):
        ext = openrouter_image.sniff_image_ext(data)
        if ext == "bin":
            media_type = outcome.media_types[position] if position < len(outcome.media_types) else ""
            message = f"产物不是可识别的图片格式（第 {position + 1} 张，media_type={media_type or '未知'}）"
            manifest = _mark(run_dir_path, manifest, status="failed", error=message)
            raise AdhocGifError(message)
        payloads.append((ext, data, outcome.media_types[position] if position < len(outcome.media_types) else ""))
    gif_paths: list[str] = []
    size_total = 0
    frames_actual = 1
    ext = payloads[0][0]
    for position, (image_ext, data, _media_type) in enumerate(payloads):
        destination = run_dir_path / "original" / f"{position:06d}.{image_ext}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        assets.make_thumb(destination, run_dir_path / "thumbs" / f"{position:06d}.webp")
        gif_paths.append(str(destination))
        size_total += len(data)
        if position == 0:
            try:
                with Image.open(destination) as probe:
                    if getattr(probe, "is_animated", False):
                        frames_actual = max(1, int(probe.n_frames))
            except Exception:  # noqa: BLE001 - 帧数只是展示信息，读不出来不挡结果
                frames_actual = 1
    result = GifResult(
        run_id=run_id,
        gif_path=gif_paths[0],
        gif_paths=gif_paths,
        thumb_path=str(run_dir_path / "thumbs" / "000000.webp"),
        provider=req.backend,
        manifest_path="",
        model=model,
        image_count=len(gif_paths),
        seed_sent=(getattr(outcome, "request_body", {}) or {}).get("seed"),
        ext=ext,
        media_type=payloads[0][2],
        background=(req.background or "").strip().lower() if outcome.request_body.get("background") else "",
        frame_count=req.frame_count,
        frame_duration_ms=req.frame_duration_ms,
        frames_actual=frames_actual,
        aspect_ratio=req.aspect_ratio.strip(),
        quality=req.quality,
        size_bytes=size_total,
        cost_real=outcome.cost,
        duration_ms=int((time.time() - started) * 1000),
    )
    out = req.out
    _write_out(result, Path(out).expanduser() if out else None)
    result.manifest_path = str(run_dir_path / "manifest.json")
    manifest["result"] = result.model_dump()
    manifest["request_body"] = outcome.request_body
    manifest = _mark(run_dir_path, manifest, status="ready", error="")
    clear_staged_references(req.staged_ref_ids)
    return result


__all__ = [
    "AdhocGifError",
    "GifRequest",
    "GifResult",
    "clear_staged_references",
    "delete_run",
    "generate",
    "gif_file",
    "gif_root",
    "list_recent",
    "prune_staged_references",
    "read_manifest",
    "refs_dir",
    "run_dir",
    "save_staged_reference",
    "staged_reference",
    "thumb_file",
    "validate",
]
