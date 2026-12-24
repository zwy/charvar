"""OpenRouter 视频生成客户端（镜像 ``openrouter_image`` 的骨架，语义按官方视频 API）。

与生图（``openrouter_image``）的差异：

- 作业是**异步**的：``POST /api/v1/videos`` 提交后立刻返回 202 + job id，
  要轮询 ``GET /api/v1/videos/{id}`` 到 completed / failed，再从
  ``GET /api/v1/videos/{id}/content`` 下载成片；
- 画幅不讲 ``size`` 像素，讲 ``resolution`` 档（480p/768p/2K…）+ ``aspect_ratio``，
  校验依据是 ``GET /api/v1/videos/models`` 目录里每模型的 supported_* 枚举
  （超枚举是 400，白扣一次提交 —— 尽量在提交前拦截）；
- 图参与两种方式：``frame_images``（首帧/末帧，图生视频）、``input_references``
  （参考图，仅供参考）；同给时 frame_images 优先（官方文档语义）。
- 音频参考也走 ``input_references``：``{"type": "audio_url", "audio_url": {...}}``
  （heygen avatar 系官方示例格式）。avatar 系是音频驱动的对口型模型——
  需要「恰好 1 段音频 + 1 张参考图（或 1 段参考视频）」，视频时长 = 音频时长，
  prompt 在那边变成动作提示。
- 与生图一致的红线：httpx ``trust_env=False``（shell 的 ALL_PROXY 会劫持地址；出口
  代理走 :func:`resolve_proxy` 链，``OP_VIDEO_PROXY`` > 系统代理 > 直连，与音乐通路
  同款——OpenRouter 按出口 IP 判区，直连推理 POST 被 400）、
  seed 收敛到 2^53-1、API key 复用 ``openrouter_image.resolve_api_key``
  （``OP_API_KEY`` / 旧名 ``OP_IMAGE_API_KEY``）。不回退 ``LLM_API_KEY``（LLM 与 OpenRouter 凭据分开）。

模型目录缓存在 ``data/openrouter/video-models.json``——与生图的
``api-response.json`` 是两个端点、两份缓存。
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from charvar import openrouter_image
from charvar.openrouter_image import (
    _cache_lock,
    _env,
    _read_cache,
    _write_cache_atomic,
)

logger = logging.getLogger(__name__)

_BASE_URL = openrouter_image._BASE_URL

_DEFAULT_MODEL = "heygen/heygen-video-1"
_DEFAULT_TIMEOUT_S = 300.0
_LIST_MODELS_TIMEOUT_S = 60.0

# input_references 上限与生图一致（openrouter_image._MAX_REFERENCES）
_MAX_REFERENCES = 4

_TERMINAL_OK = "completed"
_TERMINAL_FAIL = ("failed", "cancelled", "expired")  # 官方 202 语义：cancelled/expired 也是终态


class OpenRouterVideoError(RuntimeError):
    """OpenRouter 视频作业失败（基类）。"""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


class OpenRouterVideoAuthError(OpenRouterVideoError):
    """鉴权 / 余额类失败（401 / 402 / 非内容策略的 403）。"""


class OpenRouterVideoFetchError(OpenRouterVideoError):
    """网络层失败，或上游 provider 用 403 拒绝了违规 prompt。"""


class OpenRouterVideoRateLimitError(OpenRouterVideoError):
    """限流（429）。"""


class OpenRouterVideoNotFoundError(OpenRouterVideoError):
    """资源不存在（404，通常是 model slug 或 job id 写错）。"""


class OpenRouterVideoParseError(OpenRouterVideoError):
    """响应不是合法 JSON，或缺 id / status 等关键结构。"""


class OpenRouterVideoParamError(OpenRouterVideoError):
    """入参 / 配置校验失败（提交前就该拦下的那类）。"""


# ---------- 配置 ----------


def resolve_model(model: str | None = None) -> str:
    """生效的模型 slug：显式传入 > env ``OP_VIDEO_MODEL`` > 默认 heygen-video-1。

    设置页的 DB 值由上层（``settings_service.openrouter_video_config``）先合并进
    ``model`` 再调这里，本函数只收「已经过 DB 一层」的候选。
    """
    for candidate in (model, _env("OP_VIDEO_MODEL")):
        candidate = str(candidate or "").strip()
        if candidate:
            return candidate
    return _DEFAULT_MODEL


def resolve_api_key(api_key: str | None = None) -> str:
    """API key 与生图/语音/音乐共用同一套 OpenRouter 凭据：显式 > OP_API_KEY > OP_IMAGE_API_KEY（旧）。"""
    return openrouter_image.resolve_api_key(api_key)


def resolve_base_url(base_url: str | None = None) -> str:
    """生效的 API 基址（与生图同链）：显式 > ``OP_BASE_URL`` > 默认。"""
    return openrouter_image.resolve_base_url(base_url)


def resolve_timeout(timeout_s: float | None = None) -> float:
    if timeout_s is not None:
        return float(timeout_s)
    raw = _env("OP_VIDEO_TIMEOUT")
    try:
        return float(raw) if raw else _DEFAULT_TIMEOUT_S
    except ValueError:
        return _DEFAULT_TIMEOUT_S


def models_cache_path() -> Any:
    """视频模型目录缓存：``{CHARVAR_DATA_DIR}/openrouter/video-models.json``。"""
    from charvar import paths

    return paths.data_dir() / "openrouter" / "video-models.json"


# ---------- HTTP ----------


def resolve_proxy(proxy: str | None = None) -> str | None:
    """视频通路的出口代理：显式 > env ``OP_VIDEO_PROXY`` > 系统代理 > 直连（与生图同链）。"""
    return openrouter_image.resolve_proxy(proxy, env_key="OP_VIDEO_PROXY")


def _http_client(timeout: float, proxy: str | None = None) -> httpx.Client:
    # trust_env=False：忽略 shell 的 ALL_PROXY 等环境代理（与 openrouter_image 同一策略）
    return httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, write=60.0), proxy=proxy)


def _error_from_response(resp: httpx.Response) -> OpenRouterVideoError:
    """把非 2xx 响应映射成对应异常，message 携带上游 error.message。"""
    try:
        body = resp.json()
        message = body.get("error", {}).get("message") if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001
        message = None
    if not message:
        message = resp.text[:300] or f"HTTP {resp.status_code}"

    if resp.status_code == 403 and openrouter_image._is_provider_policy_rejection(str(message)):
        return OpenRouterVideoFetchError(
            f"上游 model provider 拒绝 prompt（HTTP 403 内容策略）：{message}",
            http_status=403,
        )
    if resp.status_code in (401, 402, 403):
        return OpenRouterVideoAuthError(
            f"OpenRouter 鉴权/余额失败（HTTP {resp.status_code}）：{message}",
            http_status=resp.status_code,
        )
    if resp.status_code == 429:
        return OpenRouterVideoRateLimitError(
            f"OpenRouter 限流（HTTP 429）：{message}", http_status=429
        )
    if resp.status_code == 404:
        return OpenRouterVideoNotFoundError(
            f"OpenRouter 资源不存在（HTTP 404）：{message}", http_status=404
        )
    return OpenRouterVideoFetchError(
        f"OpenRouter API 返回 HTTP {resp.status_code}：{message}",
        http_status=resp.status_code,
    )


# ---------- 模型目录 ----------


def list_models(
    *, force_refresh: bool = False, api_key: str | None = None, base_url: str | None = None
) -> dict:
    """读 ``GET /api/v1/videos/models``（本地缓存优先，无则拉取并落盘）。

    与生图共用锁与原子写逻辑（``openrouter_image``）：冷缓存并发只拉一次。
    """
    cache_path = models_cache_path()
    if not force_refresh:
        cached = _read_cache(cache_path)
        if cached is not None:
            return cached

    with _cache_lock:
        if not force_refresh:
            cached = _read_cache(cache_path)
            if cached is not None:
                return cached
        headers = {"Accept": "application/json"}
        key = resolve_api_key(api_key)
        if key:
            headers["Authorization"] = f"Bearer {key}"
        try:
            with _http_client(_LIST_MODELS_TIMEOUT_S, resolve_proxy()) as client:
                resp = client.get(f"{resolve_base_url(base_url)}/videos/models", headers=headers)
        except httpx.HTTPError as exc:
            raise OpenRouterVideoFetchError(f"请求 OpenRouter 视频模型目录失败：{exc}") from exc
        if resp.status_code != 200:
            raise _error_from_response(resp)
        try:
            data = resp.json()
        except Exception as exc:  # noqa: BLE001
            raise OpenRouterVideoParseError(f"视频模型目录响应不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise OpenRouterVideoParseError("视频模型目录响应顶层不是 dict")
        _write_cache_atomic(cache_path, data)
        return data


def video_model_entry(model_id: str) -> dict[str, Any]:
    """目录条目（含 supported_* 枚举与 pricing_skus）；未知模型返空 dict。"""
    try:
        data = list_models()
    except OpenRouterVideoError:
        return {}
    for item in data.get("data") or []:
        if isinstance(item, dict) and str(item.get("id") or "") == model_id:
            return item
    return {}


def model_choices() -> list[dict[str, str]]:
    """ 目录精简成 ``[{id, name}]``，供下拉。"""
    data = list_models()
    out: list[dict[str, str]] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        out.append({"id": model_id, "name": str(item.get("name") or model_id)})
    # 目录顺序多 provider 混排，下拉/CLI 展示统一按 id 排序
    out.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
    return out


def _str_list(entry: dict[str, Any], key: str) -> tuple[str, ...]:
    values = entry.get(key)
    if not isinstance(values, list):
        return ()
    return tuple(str(v) for v in values)


def _int_list(entry: dict[str, Any], key: str) -> tuple[int, ...]:
    values = entry.get(key)
    if not isinstance(values, list):
        return ()
    out: list[int] = []
    for v in values:
        try:
            out.append(int(v))
        except (TypeError, ValueError):
            continue
    return tuple(out)


def supported_durations(entry: dict[str, Any]) -> tuple[int, ...]:
    """时长档（秒，整数）；未知返空（空 = 提交前不校验，交给 provider/降级）。"""
    return _int_list(entry, "supported_durations")


def supports_first_frame(entry: dict[str, Any]) -> bool:
    frame_types = _str_list(entry, "supported_frame_images")
    return not frame_types or "first_frame" in frame_types


def supports_last_frame(entry: dict[str, Any]) -> bool:
    frame_types = _str_list(entry, "supported_frame_images")
    return not frame_types or "last_frame" in frame_types


# ---------- 视频参考（input_references 里的 video_url；Seedance gen2+ 才接） ----------

_VIDEO_MIME = {
    "mp4": "video/mp4",
    "mov": "video/mov",
    "webm": "video/webm",
    "mpeg": "video/mpeg",
    "mpg": "video/mpeg",
}


def sniff_video_ref(path: Path) -> str:
    """参考视频文件的容器格式 → mime（官方仅收 mp4/mpeg/mov/webm）。

    按魔数判，不按后缀（后缀骗人的例子生图侧已经踩过）：MP4/MOV 是 ftyp 盒子，
    MKV/WebM 是 EBML 魔数。
    """
    head = path.read_bytes()[:12]
    if len(head) >= 8 and head[4:8] == b"ftyp":
        brand = bytes(head[8:12]).lower()
        return "video/mov" if brand.startswith(b"qt") else "video/mp4"
    if head.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    raise OpenRouterVideoParamError(
        f"参考视频不是可识别的容器（mp4/mov/mpeg/webm）：{path.name}"
    )


def encode_video_reference(path: Any) -> str:
    """参考视频 → data URL（本地文件；远程 URL 由调用方直接当 url 传）。"""
    source = Path(path)
    if not source.exists():
        raise OpenRouterVideoParamError(f"参考视频不存在：{source}")
    mime = sniff_video_ref(source)
    import base64

    return f"data:{mime};base64,{base64.b64encode(source.read_bytes()).decode('ascii')}"


# ---------- 音频参考（input_references 里的 audio_url；heygen avatar 系才接） ----------


def sniff_audio_ref(path: Path) -> str:
    """音频参考文件的容器格式 → mime（按魔数判，不按后缀）。

    常见音频容器都放行：mp3（ID3 头 / MPEG 帧同步）、m4a・mp4 音频（ftyp 盒子）、
    wav（RIFF....WAVE）、ogg（OggS）。HeyGen avatar 官方示例用的是 mp3。
    """
    head = path.read_bytes()[:12]
    if head.startswith(b"ID3"):
        return "audio/mpeg"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "audio/mpeg"
    if head.startswith(b"OggS"):
        return "audio/ogg"
    if head.startswith(b"RIFF") and head[8:12] == b"WAVE":
        return "audio/wav"
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "audio/mp4"
    raise OpenRouterVideoParamError(
        f"音频参考不是可识别的容器（mp3/m4a/wav/ogg）：{path.name}"
    )


def encode_audio_reference(path: Any) -> str:
    """音频参考 → data URL（本地文件；远程 URL 由调用方直接当 url 传）。"""
    source = Path(path)
    if not source.exists():
        raise OpenRouterVideoParamError(f"音频参考不存在：{source}")
    mime = sniff_audio_ref(source)
    import base64

    return f"data:{mime};base64,{base64.b64encode(source.read_bytes()).decode('ascii')}"


def supports_audio_ref(model_id: str) -> bool:
    """模型是否接音频参考（audio_url）。

    目录没有独立声明字段，按 id 含「avatar」判 —— 官方示例与实测口径里只有
    heygen avatar 系（音频驱动对口型：avatar-iv / heygen-avatar-6 / -turbo）接；
    其它模型发了会被 provider 拒、``_DEGRADABLE`` 自动降级悄悄摘掉，面板先别亮。
    """
    return "avatar" in str(model_id or "").lower()


# ---------- 请求体 ----------


def build_body(
    *,
    prompt: str,
    model: str,
    duration: int | None = None,
    resolution: str | None = None,
    aspect_ratio: str | None = None,
    seed: int | None = None,
    first_frame_path: Any = None,
    last_frame_path: Any = None,
    reference_paths: list[Any] | None = None,
    audio_path: Any = None,
    reference_videos: list[Any] | None = None,
) -> dict[str, Any]:
    """组装 ``POST /api/v1/videos`` 请求体；提交前按目录枚举校验（超枚举 400 白扣钱）。

    - duration：正整数，且在模型 ``supported_durations`` 内（目录没收录的模型不拦）；
    - resolution / aspect_ratio：值在模型枚举内才发，枚举外直接 ParamError；
    - seed：目录标 ``seed: false`` 的模型不发（如 avatar-iv）；目录没收录的模型
      照发，被 provider 拒收时由 :func:`submit` 自动降级；
    - first_frame_path / last_frame_path：成对或单独的首帧/尾帧图 →
      ``frame_images``（frame_type=first_frame/last_frame）；模型声明了
      supported_frame_images 且不含对应档 → ParamError；
    - reference_paths / reference_videos：``input_references``（与首帧同给时
      frame_images 优先，这里不拦，由 provider 语义裁决）。图按 data URL 发；
      视频（Seedance gen2+ 才接）按 magic 嗅探容器后编码进 video_url data URL。
    - audio_path：音频参考（heygen avatar 系才接）→ 同一份 ``input_references``
      里的 audio_url data URL（官方示例：1 图 + 1 音频）；图无音频的 avatar
      请求由 provider 拒，这里不做跨模型强校验。
    """
    if not prompt or not prompt.strip():
        raise OpenRouterVideoParamError("prompt 不能为空")
    if not model or not str(model).strip():
        raise OpenRouterVideoParamError(
            "model 不能为空（设置 OP_VIDEO_MODEL 或显式传入）"
        )

    body: dict[str, Any] = {"model": model, "prompt": prompt.strip()}
    entry = video_model_entry(model)

    if duration is not None:
        try:
            duration_value = int(duration)
        except (TypeError, ValueError) as exc:
            raise OpenRouterVideoParamError(f"时长必须是整数秒：{duration!r}") from exc
        if duration_value <= 0:
            raise OpenRouterVideoParamError(f"时长必须为正整数秒：{duration_value}")
        allowed = supported_durations(entry)
        if allowed and duration_value not in allowed:
            raise OpenRouterVideoParamError(
                f"模型 {model} 不支持时长 {duration_value}s（支持 {'/'.join(map(str, allowed))}）"
            )
        body["duration"] = duration_value

    resolutions = _str_list(entry, "supported_resolutions")
    if resolution is not None and str(resolution).strip():
        value = str(resolution).strip()
        if resolutions and value not in resolutions:
            raise OpenRouterVideoParamError(
                f"模型 {model} 不支持分辨率 {value}（支持 {'/'.join(resolutions)}）"
            )
        body["resolution"] = value

    aspects = _str_list(entry, "supported_aspect_ratios")
    if aspect_ratio is not None and str(aspect_ratio).strip():
        value = str(aspect_ratio).strip()
        if aspects and value not in aspects:
            raise OpenRouterVideoParamError(
                f"模型 {model} 不支持画幅 {value}（支持 {'/'.join(aspects)}）"
            )
        body["aspect_ratio"] = value

    if seed is not None and (not entry or entry.get("seed")):
        body["seed"] = openrouter_image.normalize_seed(seed)

    if first_frame_path is not None or last_frame_path is not None:
        if first_frame_path is not None and not supports_first_frame(entry):
            raise OpenRouterVideoParamError(
                f"模型 {model} 不支持首帧图（图生视频），请去掉首帧或换模型"
            )
        if last_frame_path is not None and not supports_last_frame(entry):
            raise OpenRouterVideoParamError(
                f"模型 {model} 不支持尾帧图（last_frame），请去掉尾帧或换模型"
            )
        frames: list[dict[str, Any]] = []
        if first_frame_path is not None:
            frames.append(
                {
                    "type": "image_url",
                    "image_url": {"url": openrouter_image.encode_reference(first_frame_path)},
                    "frame_type": "first_frame",
                }
            )
        if last_frame_path is not None:
            frames.append(
                {
                    "type": "image_url",
                    "image_url": {"url": openrouter_image.encode_reference(last_frame_path)},
                    "frame_type": "last_frame",
                }
            )
        body["frame_images"] = frames

    parts: list[dict[str, Any]] = []
    for p in list(reference_paths or [])[:_MAX_REFERENCES]:
        parts.append({"type": "image_url", "image_url": {"url": openrouter_image.encode_reference(p)}})
    if audio_path is not None:
        parts.append({"type": "audio_url", "audio_url": {"url": encode_audio_reference(audio_path)}})
    for v in list(reference_videos or []):
        parts.append({"type": "video_url", "video_url": {"url": encode_video_reference(v)}})
    if len(parts) > _MAX_REFERENCES:
        raise OpenRouterVideoParamError(
            f"input_references 最多 {_MAX_REFERENCES} 项（图+视频合计），收到 {len(parts)}"
        )
    if parts:
        body["input_references"] = parts
    return body


# ---------- 作业（submit / poll / download） ----------


@dataclass
class VideoJob:
    """一次提交返回的作业句柄。"""

    job_id: str
    status: str
    polling_url: str = ""


def _extract_job(payload: dict[str, Any]) -> VideoJob:
    job_id = str(payload.get("id") or "").strip()
    if not job_id:
        raise OpenRouterVideoParseError(
            f"提交响应缺 id：{json.dumps(payload, ensure_ascii=False)[:300]}"
        )
    return VideoJob(
        job_id=job_id,
        status=str(payload.get("status") or "pending"),
        polling_url=str(payload.get("polling_url") or ""),
    )


# 提交后被 provider 拒了可以摘掉重试的参数（画幅枚举这些提交前已校验，
# 这里只兜「目录没收录的参数」：seed / duration / frame_images / input_references）。
_DEGRADABLE = ("seed", "duration", "resolution", "aspect_ratio", "frame_images", "input_references")


def _rejected_video_params(message: str, sent_keys: set[str]) -> set[str]:
    """从错误信息里解析被 provider 拒收的参数名（可能一次点名多个）。

    heygen avatar 系实测消息形如 ``…does not support duration (the audio track
    sets the length); aspect_ratio (the output follows the reference media);
    size (…)`` —— 截 ``does not support`` 之后、按分号切分去括号取首词，只认
    确实发过（``sent_keys``）的名字；切不出来时回落生图侧的单参数解析。
    """
    import re

    candidates: set[str] = set()
    marker = "does not support"
    idx = message.find(marker)
    if idx >= 0:
        tail = message[idx + len(marker):].strip()
        for chunk in re.sub(r"\([^)]*\)", " ", tail).split(";"):
            words = re.findall(r"[A-Za-z_0-9]+", chunk)
            if words:
                candidates.add(words[0])
    hits = candidates & sent_keys
    if hits:
        return hits
    single = openrouter_image._rejected_parameter(message)
    return {single} if single else set()


def submit(
    body: dict[str, Any],
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> VideoJob:
    """提交视频作业；provider 拒了某个参数就摘掉重试（自动降级）。

    与生图 :meth:`openrouter_image._post_generate` 同思路：只对「参数不被接受」
    降级，鉴权/限流/内容策略直接抛。视频没有独立的能力缓存文件
    （生图的 capabilities.json 只记生图参数），这里当场降级不记档。
    """
    key = resolve_api_key(api_key)
    if not key:
        raise OpenRouterVideoParamError(
            "缺少 OpenRouter API Key：请在「设置」页配置 OpenRouter 凭据，或设环境变量 OP_API_KEY（旧名 OP_IMAGE_API_KEY）"
        )
    current = dict(body)
    tried: set[str] = set()
    while True:
        try:
            with _http_client(resolve_timeout(timeout_s), resolve_proxy()) as client:
                resp = client.post(
                    f"{resolve_base_url(base_url)}/videos",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json=current,
                )
        except httpx.HTTPError as exc:
            raise OpenRouterVideoFetchError(f"请求 OpenRouter 视频提交失败：{exc}") from exc
        if resp.status_code in (200, 201, 202):
            try:
                payload = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise OpenRouterVideoParseError(f"提交响应不是合法 JSON：{exc}") from exc
            if not isinstance(payload, dict):
                raise OpenRouterVideoParseError("提交响应顶层不是 dict")
            return _extract_job(payload)

        error = _error_from_response(resp)
        if not isinstance(error, OpenRouterVideoFetchError):
            raise error
        rejected = _rejected_video_params(str(error), set(current))
        fresh = {name for name in rejected if name in _DEGRADABLE and name not in tried}
        if not fresh:
            raise error
        tried.update(fresh)
        logger.info(
            "openrouter_video.param_degraded | model=%s | rejected=%s",
            current.get("model"), ",".join(sorted(fresh)),
        )
        for name in fresh:
            current.pop(name, None)
        if not current:
            raise error


def poll(
    job_id: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> dict[str, Any]:
    """轮询一次作业状态：返回原 payload（含 status / error? / usage? / unsigned_urls?）。"""
    key = resolve_api_key(api_key)
    if not key:
        raise OpenRouterVideoParamError("缺少 OpenRouter API Key")
    if not str(job_id or "").strip():
        raise OpenRouterVideoParamError("job_id 不能为空")
    try:
        with _http_client(resolve_timeout(timeout_s), resolve_proxy()) as client:
            resp = client.get(
                f"{resolve_base_url(base_url)}/videos/{job_id}",
                headers={"Authorization": f"Bearer {key}"},
            )
    except httpx.HTTPError as exc:
        raise OpenRouterVideoFetchError(f"请求 OpenRouter 视频状态失败：{exc}") from exc
    if resp.status_code != 200:
        raise _error_from_response(resp)
    try:
        payload = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise OpenRouterVideoParseError(f"状态响应不是合法 JSON：{exc}") from exc
    if not isinstance(payload, dict) or not str(payload.get("status") or "").strip():
        raise OpenRouterVideoParseError(f"状态响应缺 status：{json.dumps(payload, ensure_ascii=False)[:200]}")
    return payload


def wait_for_job(
    job_id: str,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    poll_interval: float = 5.0,
    timeout_s: float = 900.0,
    sleep: Any = time.sleep,
    timeout_error: type[Exception] | None = None,
) -> dict[str, Any]:
    """轮询到终态（completed / failed）返回最终 payload。

    ``sleep`` 参数给测试替换；``timeout_error`` 给调用方（adhoc_video）换成自己的异常类型。
    """
    deadline = time.monotonic() + max(1.0, timeout_s)
    while True:
        payload = poll(job_id, api_key=api_key, base_url=base_url)
        status = str(payload.get("status") or "")
        if status in (_TERMINAL_OK, *_TERMINAL_FAIL):
            return payload
        if time.monotonic() >= deadline:
            name = timeout_error or TimeoutError
            raise name(f"视频作业 {job_id} 超时未完成（>{int(timeout_s)}s，状态 {status}）")
        sleep(max(0.5, poll_interval))


def download(
    job_id: str,
    *,
    url: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> bytes:
    """下载成片字节（未签名 URL 也要带 Authorization：与轮询同一把 key）。"""
    key = resolve_api_key(api_key)
    if not key:
        raise OpenRouterVideoParamError("缺少 OpenRouter API Key")
    if not str(job_id or "").strip() and not url:
        raise OpenRouterVideoParamError("job_id 不能为空")
    target = url or f"{resolve_base_url(base_url)}/videos/{job_id}/content?index=0"
    try:
        with _http_client(resolve_timeout(timeout_s), resolve_proxy()) as client:
            resp = client.get(target, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as exc:
        raise OpenRouterVideoFetchError(f"下载视频失败：{exc}") from exc
    if resp.status_code != 200:
        raise _error_from_response(resp)
    if not resp.content:
        raise OpenRouterVideoParseError("视频内容为空")
    return resp.content


# ---------- 费用预估 ----------


def _sku_price(skus: dict[str, Any], *keys: str) -> float | None:
    for k in keys:
        value = skus.get(k)
        if value is None:
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return None


def estimate_cost(
    entry: dict[str, Any],
    *,
    seconds: float,
    resolution: str | None = None,
    n_refs: int = 0,
    model_id: str | None = None,
) -> float | None:
    """按实测价缓存 / ``pricing_skus`` 估算一条片子的钱（美元）；算不出返 None。

    实测优先：``model_id`` 有成片历史（``record_observed_cost`` 写入的每秒实收率）
    就按实测率 × 秒数（全包价，不再加图费）；没历史按目录 SKU。目录分档语义按
    2026-11-06 全部成片账单对账（只做展示预估，不参与提交校验）：
    - heygen 系（``duration_seconds_*`` 美元/秒）：**输入图 ≥2 才走
      ``reference_duration_seconds_*``，且参考图档无「每张图」加费**；只带首帧/
      单张图按普档计（实测：heygen 单图 = 目录普档价、无每张图费）；
    - grok 系（``cents_per_video_output_second_*`` **美分**/秒）：普档 + 每张
      ``cents_per_image_input``（美分/张，实收逐分吻合）；
    - 参考图每秒档缺失时兜底：普档 + 目录声明的每张图费。
    其它写法（如 avatar-iv 的 ``duration_seconds`` 总价）模糊兜底：找到任何
    以 duration 开头的 SKU 按该值 × 秒数近似。
    """
    skus = entry.get("pricing_skus")
    if not isinstance(skus, dict) or seconds <= 0:
        return None
    res = str(resolution or "").strip().lower()

    observed = observed_rate(model_id, res, n_refs) if model_id else None
    if observed is not None:
        return round(observed * seconds, 4)

    def price(prefix: str) -> float | None:
        candidates = [f"{prefix}_{res}"] if res else []
        # 无分辨率后缀的 SKU 兜底（如 avatar-iv 的 duration_seconds）
        candidates += [k for k in skus if str(k).startswith(prefix)]
        return _sku_price(skus, *candidates)

    ref_rate = price("reference_duration_seconds")
    if ref_rate is not None and n_refs >= 2:
        # 参考图档全包：实测 heygen 的多图计费没有「每张图」附加费
        return round(ref_rate * seconds, 4)

    base = price("duration_seconds")
    if base is not None:
        cost = base * seconds
        if ref_rate is not None:
            # 有参考图档的 USD 家族（heygen 系）：实测单图/无图均按普档计、无每张图费
            return round(cost, 4)
        per_image = 0.0
        if n_refs >= 1:
            # 目录声明的每张图费照旧（参考图档缺失的兜底场景）
            per_image = _sku_price(skus, "reference_input_images") or 0.0
        return round(cost + per_image * n_refs, 4)

    cents = price("cents_per_video_output_second")
    if cents is None:
        return None
    cost = cents / 100 * seconds
    if n_refs >= 1:
        cents_image = _sku_price(skus, "cents_per_image_input")
        cost += (cents_image / 100) * n_refs if cents_image is not None else 0.0
    return round(cost, 4)


# ---------- 实测价缓存（估算的实测优先层） ----------
#
# 目录 ``pricing_skus`` 是列表价，与部分供应商的真实扣费不齐（2026-11-06 对账：
# heygen 全档位实收 = 目录价的一半、只带首帧按普档计且无每张图费；grok/hailuo
# 逐分吻合）。每次成片的 ``usage.cost`` 回写实测每秒率，估算优先用它；没历史
# 再回落目录价。缓存是旁路数据：读写失败一律静默，不挡提交/成片。


def observed_costs_path() -> Path:
    """实测价缓存：``{CHARVAR_DATA_DIR}/openrouter/video-costs.json``。"""
    from charvar import paths

    return paths.data_dir() / "openrouter" / "video-costs.json"


def _image_bucket(n_images: int) -> str:
    """图数 → 缓存键档：0 / 1 / 2+（输入图数；首帧也算一张）。"""
    n = int(n_images or 0)
    return "2+" if n >= 2 else str(max(n, 0))


def _observed_costs_read() -> dict[str, Any]:
    try:
        data = json.loads(observed_costs_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def observed_rate(model_id: str, resolution: str | None, n_images: int) -> float | None:
    """实测每秒率（全包价：已含输入图的影响）；没记录返回 None。"""
    key = f"{str(resolution or '').strip().lower()}|{_image_bucket(n_images)}"
    entry = _observed_costs_read().get(str(model_id or "").strip(), {})
    record = entry.get(key) if isinstance(entry, dict) else None
    if not isinstance(record, dict):
        return None
    try:
        rate = float(record.get("per_s"))
    except (TypeError, ValueError):
        return None
    return rate if rate > 0 else None


def record_observed_cost(
    model_id: str, *, resolution: str | None, n_images: int, seconds: float, cost: float
) -> bool:
    """成片实收（usage.cost）→ 实测价缓存；每秒实收率覆盖写、样本数累加。

    返回 True = 落盘成功；失败/参数非法返回 False（旁路数据，不许挡成片）。
    """
    seconds = float(seconds or 0)
    cost = float(cost or 0)
    model = str(model_id or "").strip()
    if seconds <= 0 or cost <= 0 or not model:
        return False
    key = f"{str(resolution or '').strip().lower()}|{_image_bucket(n_images)}"
    data = _observed_costs_read()
    model_entry = data.setdefault(model, {})
    prev = model_entry.get(key) if isinstance(model_entry.get(key), dict) else {}
    try:
        samples = int(prev.get("samples") or 0) + 1
    except (TypeError, ValueError):
        samples = 1
    model_entry[key] = {"per_s": round(cost / seconds, 6), "samples": samples}
    try:
        observed_costs_path().parent.mkdir(parents=True, exist_ok=True)
        observed_costs_path().write_text(
            json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
        return True
    except OSError:
        return False


def learned_rates_for(model_id: str) -> dict[str, Any]:
    """给 /videos/models 的实测率块：``{"480p|1": {"per_s": …, "samples": …}}``。"""
    data = _observed_costs_read().get(str(model_id or "").strip(), {})
    return data if isinstance(data, dict) else {}


def pricing_hints(entry: dict[str, Any]) -> list[str]:
    """按各分辨率档给出「每秒价」提示（美元/秒），给 CLI 列表用。

    复用 :func:`estimate_cost` 的键名语义（heygen 系美元/秒、grok 系美分/秒），
    但**只对目录里有独立 SKU 的档位出价** —— 没有对应 SKU 的档位宁可不说，
    也不走 estimate_cost 的模糊兜底（兜底会把别的档位的价标到这一档头上）。
    """
    skus = entry.get("pricing_skus")
    if not isinstance(skus, dict) or not skus:
        return []
    out: list[str] = []
    for res in entry.get("supported_resolutions") or []:
        tier = str(res).strip().lower()
        if not tier:
            continue
        has_own_sku = (
            f"duration_seconds_{tier}" in skus
            or f"cents_per_video_output_second_{tier}" in skus
        )
        if not has_own_sku:
            continue
        cost = estimate_cost(entry, seconds=1, resolution=tier)
        if cost is not None:
            out.append(f"{res} ${cost:.4f}/s")
    return out


def sniff_video_ext(data: bytes) -> str:
    """按魔数嗅探视频容器，返回扩展名（mp4/webm/mov/bin）。"""
    # MP4/MOV：偏移 4 起是 ftyp 盒子；MOV 常见 brand qt
    if len(data) >= 12 and data[4:8] == b"ftyp":
        brand = bytes(data[8:12]).lower()
        return "mov" if brand.startswith(b"qt") else "mp4"
    # MKV/WebM：EBML 魔数
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    return "bin"