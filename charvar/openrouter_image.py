"""OpenRouter 在线生图客户端（移植自 novel-workspace/shared/openrouter_image_client）。

与参考实现的差异（charvar 侧约束）：

- 画幅走 ``size`` 显式像素而不是 ``aspect_ratio`` 枚举。实测 provider
  (Tencent) 只接受 1:1 / 2:3 / 3:4 / 16:9 等固定比例，charvar 支持的
  ``21:9`` 会被 400 拒绝；而 ``size: "1024x448"`` 对所有比例都生效，
  且与 ``resolution`` / ``aspect_ratio`` 冲突时 provider 明确报 400
  ——避免同时传三个画幅参数。
- 产物直接落 charvar 的图片资产目录（``data/generated/{run_id}/original/``），
  不另开一套落盘目录，这样图片墙 / contact sheet / 合成视频全部复用。
- 出网请求 ``httpx trust_env=False``（本机 shell 的 ALL_PROXY 会劫持地址），但
  OpenRouter 通路的**出口代理**走 :func:`resolve_proxy` 链（显式 > env
  ``OP_IMAGE_PROXY`` > macOS 系统代理 > 直连，与音乐通路同款）：OpenRouter 按请求
  出口 IP 判区，直连出口的推理 POST 被 400 ``Request path cannot be relayed``
  （2026-11-25 实测，语音/视频同受影响）；trust_env=False 保留——环境变量仍被忽略，
  ComfyUI 内网请求不受影响。
- 不传 ``negative_prompt``：OpenRouter Images API 没有这个字段。
- 画幅/分辨率/质量等参数按 ``data/openrouter/api-response.json`` 里每个模型的
  ``supported_parameters`` 动态决定（见 :func:`model_capabilities`），
  provider 拒绝某个参数时自动降级重试（见 :func:`generate_image`）。
"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import threading
import time
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import httpx
from PIL import Image

logger = logging.getLogger(__name__)

_BASE_URL = "https://openrouter.ai/api/v1"

_DEFAULT_MODEL = "meta/muse-image-2"
_DEFAULT_TIMEOUT_S = 300.0
_LIST_MODELS_TIMEOUT_S = 60.0

# 参考图规格交给 charvar.reference_images 统一处理（长边 1536 / JPEG q88），
# ComfyUI 与 OpenRouter 共用同一份压缩结果。
_REFERENCE_MAX_SIDE = 1536
_REFERENCE_JPEG_QUALITY = 88

# 提示词里的 <imageN> → 序数词。删掉会让句子残缺（"exactly as shown in ;"），
# 序数词替换后语法完整，且顺序与 input_references 天然对应。
_IMAGE_TAG_RE = re.compile(r"<image(\d+)>")
# 经典模板的固定句式："in the character sheet in <image1>"。序数词直替会变成
# "in the character sheet in the first reference image"（啰嗦），单独处理。
_CHARACTER_SHEET_RE = re.compile(r"in the character sheet in <image(\d+)>", re.IGNORECASE)
# 无参考图时整句摘掉：这句话只是在指参考图，去掉标签会剩 "for the character's identity." 这种残句。
_NO_REF_SENTENCES = (
    re.compile(r"\s*Use <image\d+> as the reference[^.]*\.", re.IGNORECASE),
)
# 无参考图时摘掉的指向短语（嵌在更长的句子里，不能整句删）。
_NO_REF_PHRASES = (
    re.compile(r"\s*in the character sheet in <image\d+>", re.IGNORECASE),
    re.compile(r"\s*from <image\d+>", re.IGNORECASE),
    re.compile(r"\s*as <image\d+>", re.IGNORECASE),
)
_MAX_REFERENCES = 4
_ORDINALS = (
    "the first reference image",
    "the second reference image",
    "the third reference image",
    "the fourth reference image",
)


class OpenRouterImageError(RuntimeError):
    """OpenRouter 生图失败（基类）。"""

    def __init__(self, message: str, *, http_status: int | None = None) -> None:
        super().__init__(message)
        self.http_status = http_status


class OpenRouterAuthError(OpenRouterImageError):
    """鉴权 / 余额类失败（401 / 402 / 非内容策略的 403）。"""


class OpenRouterFetchError(OpenRouterImageError):
    """网络层失败，或上游 provider 用 403 拒绝了违规 prompt。"""


class OpenRouterRateLimitError(OpenRouterImageError):
    """限流（429）。"""


class OpenRouterNotFoundError(OpenRouterImageError):
    """资源不存在（404，通常是 model slug 写错）。"""


class OpenRouterParseError(OpenRouterImageError):
    """响应不是合法 JSON，或缺 ``data[].b64_json`` 等关键结构。"""


class OpenRouterParamError(OpenRouterImageError):
    """入参 / 配置校验失败。"""


@dataclass
class GenerateImageResult:
    """一次生图的结果。

    Fields:
        generation_id:  本次生成的配对 ID（b64 / usage 文件名共用）。
        created:        OpenRouter 返回的 ``created`` unix 时间戳。
        images:         base64 解码后的图片 bytes 列表。
        media_types:    与 ``images`` 一一对应的 media_type（``image/png`` 等）。
        usage:          OpenRouter 返回的 ``usage`` dict（原样）。
        request_body:   实际发给 OpenRouter 的请求体（调试用）。
    """

    generation_id: str
    created: int
    images: list[bytes]
    media_types: list[str] = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    request_body: dict = field(default_factory=dict)

    @property
    def cost(self) -> float | None:
        value = self.usage.get("cost")
        return float(value) if isinstance(value, (int, float)) else None


# ---------- 配置 ----------


def _env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def resolve_api_key(api_key: str | None = None) -> str:
    """生效的 API Key：显式传入 > ``OP_API_KEY`` > 旧的 ``OP_IMAGE_API_KEY``。

    ``OP_API_KEY`` 是生图/视频/语音/音乐/GIF 共用的 OpenRouter key；
    ``OP_IMAGE_API_KEY`` 是 OpenRouter 家族的旧名，保留为回退。
    **不回退 ``LLM_API_KEY``**：LLM 文本/视觉通路与 OpenRouter 凭据是两套独立配置
    （LLM 可能接别家供应商，如 Ollama Cloud），两边互相混用会把 key 发错供应商。
    """
    for candidate in (api_key, _env("OP_API_KEY"), _env("OP_IMAGE_API_KEY")):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return ""


def resolve_base_url(base_url: str | None = None) -> str:
    """生效的 API 基址：显式传入 > ``OP_BASE_URL`` > 默认 openrouter.ai/api/v1。

    生图 / 视频 / 语音共用（LLM 文本通路有自己的 LLM_BASE_URL，不在此链）。
    尾部 ``/`` 去掉，防 ``/api/v1//images`` 这类拼接事故。
    """
    candidate = (base_url or "").strip() or _env("OP_BASE_URL").strip()
    return (candidate or _BASE_URL).rstrip("/")


def resolve_model(model: str | None = None, mode: str = "t2i") -> str:
    """生效的模型 slug：显式传入 > 模式 env > 旧 OP_IMAGE_MODEL > 默认模型。

    mode="t2i"/"i2i" 对齐 ComfyUI 的文生图 / 图片编辑两组配置；
    旧的 ``OP_IMAGE_MODEL`` 保留为公共兜底，存量 .env 不用立刻改。
    """
    chain = [_MODE_ENV_PREFIX.get(mode, "OP_IMAGE_T2I") + "_MODEL", "OP_IMAGE_MODEL"]
    for candidate in (model, *(_env(name) for name in chain)):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return _DEFAULT_MODEL


# 文生图 t2i（不带参考图）/ 图片编辑 i2i（带参考图）的 env 前缀
_MODE_ENV_PREFIX = {"t2i": "OP_IMAGE_T2I", "i2i": "OP_IMAGE_I2I"}


def env_mode_value(mode: str, param: str) -> str:
    """模式级的 env 默认值（RESOLUTION / QUALITY）；没设返空串。

    这是「请求没显式给时的默认」：请求给了一律不用它。
    值是否能发以所选模型的 supported_parameters 枚举为准。
    """
    return _env(f"{_MODE_ENV_PREFIX.get(mode, 'OP_IMAGE_T2I')}_{param.upper()}")


# 模型级默认请求参数（设置页不再让人选档位，靠默认就行）：
# - muse-image-2 各分辨率档同价 $0.01 → 默认最高档 4K；
# - 输出格式默认 png，只对清单声明了 output_format 且枚举含 png 的模型带（没有就不传）。
_MODEL_DEFAULT_RESOLUTION = {"meta/muse-image-2": "4K"}
_DEFAULT_OUTPUT_FORMAT = "png"


def model_default_resolution(model: str) -> str:
    """模型级默认分辨率档；没有专门默认的模型返空串。"""
    return _MODEL_DEFAULT_RESOLUTION.get(str(model or "").strip(), "")


def model_default_output_format(model: str, caps: ModelCapabilities | None = None) -> str:
    """模型级默认输出格式：清单声明了 output_format 且枚举含 png 才给，否则空（不传）。"""
    caps = caps or model_capabilities(model)
    if "output_format" in caps.rejected:
        return ""
    if "output_format" not in caps.declared and "output_format" not in caps.allowed:
        return ""
    if caps.output_formats and _DEFAULT_OUTPUT_FORMAT not in [
        v.lower() for v in caps.output_formats
    ]:
        return ""
    return _DEFAULT_OUTPUT_FORMAT


def apply_model_defaults(
    model: str,
    *,
    resolution: str | None = None,
    output_format: str | None = None,
    caps: ModelCapabilities | None = None,
) -> tuple[str, str]:
    """把请求里缺省的分辨率 / 输出格式补成模型默认值（显式给了就不动）。"""
    caps = caps or model_capabilities(model)
    res = (resolution or "").strip() or model_default_resolution(model)
    fmt = (output_format or "").strip() or model_default_output_format(model, caps)
    return res, fmt


def resolve_timeout(timeout_s: float | None = None) -> float:
    if timeout_s is not None:
        return float(timeout_s)
    raw = _env("OP_IMAGE_TIMEOUT")
    try:
        return float(raw) if raw else _DEFAULT_TIMEOUT_S
    except ValueError:
        return _DEFAULT_TIMEOUT_S


def models_cache_path() -> Path:
    """模型清单缓存：``{CHARVAR_DATA_DIR}/openrouter/api-response.json``。"""
    from charvar import paths

    return paths.data_dir() / "openrouter" / "api-response.json"


# ---------- HTTP ----------


def resolve_proxy(
    proxy: str | None = None, *, env_key: str = "OP_IMAGE_PROXY"
) -> str | None:
    """OpenRouter 通路的出口代理：显式 > env ``env_key`` > macOS 系统代理 > 直连。

    与音乐通路（``openrouter_music.resolve_proxy``，``OP_MUSIC_PROXY``）同款：
    OpenRouter 按请求出口 IP 判区，本机直连的推理 POST 被 400
    ``Request path cannot be relayed``（2026-11-25 实测），必须走系统代理出口。
    跟随系统代理的当前端口（不写死，QuickQ 端口每次启动会变）；系统代理没开时
    回退直连。生图/视频/语音/LLM 四条通路各自用本函数，env 键不同。
    """
    for candidate in (proxy, _env(env_key)):
        candidate = str(candidate or "").strip()
        if candidate:
            return candidate
    try:
        proxies = urllib.request.getproxies()
    except Exception:  # noqa: BLE001 - 读系统代理失败按直连走
        return None
    value = str(proxies.get("https") or proxies.get("http") or "").strip()
    return value or None


def _http_client(timeout: float, proxy: str | None = None) -> httpx.Client:
    # trust_env=False：忽略 shell 的 ALL_PROXY 等环境代理；出口代理由 resolve_proxy
    # 显式给出（显式 proxy 不算环境劫持，ComfyUI 等内网通路不传 proxy 即直连）
    return httpx.Client(trust_env=False, timeout=httpx.Timeout(timeout, write=60.0), proxy=proxy)


def _error_from_response(resp: httpx.Response) -> OpenRouterImageError:
    """把非 2xx 响应映射成对应异常，message 携带上游 error.message。"""
    try:
        body = resp.json()
        message = body.get("error", {}).get("message") if isinstance(body, dict) else None
    except Exception:  # noqa: BLE001
        message = None
    if not message:
        message = resp.text[:300] or f"HTTP {resp.status_code}"

    if resp.status_code == 403 and _is_provider_policy_rejection(message):
        # 上游 model provider 用 403 拒绝违规 prompt：key 和余额都是好的，
        # 归到 AuthError 会让人误判成 key 问题。
        return OpenRouterFetchError(
            f"上游 model provider 拒绝 prompt（HTTP 403 内容策略）：{message}",
            http_status=403,
        )
    if resp.status_code in (401, 402, 403):
        return OpenRouterAuthError(
            f"OpenRouter 鉴权/余额失败（HTTP {resp.status_code}）：{message}",
            http_status=resp.status_code,
        )
    if resp.status_code == 429:
        return OpenRouterRateLimitError(
            f"OpenRouter 限流（HTTP 429）：{message}", http_status=429
        )
    if resp.status_code == 404:
        return OpenRouterNotFoundError(
            f"OpenRouter 资源不存在（HTTP 404）：{message}", http_status=404
        )
    return OpenRouterFetchError(
        f"OpenRouter API 返回 HTTP {resp.status_code}：{message}",
        http_status=resp.status_code,
    )


def _is_provider_policy_rejection(message: str) -> bool:
    low = str(message or "").lower()
    return any(
        token in low
        for token in (
            "terms of service",
            "content policy",
            "content_policy",
            "safety",
            "prohibited",
            "moderation",
        )
    )


# ---------- 模型清单 ----------


def _read_cache(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("openrouter.models_cache_read_failed | path=%s | err=%s", path, exc)
        return None
    return data if isinstance(data, dict) else None


# 清单缓存与能力缓存的进程内锁。批量生图是 4 线程并发：
# 冷缓存时 4 个线程会同时去拉清单（4 次无用请求），探测结果也是
# 读-改-写（并发写会互相覆盖）。加锁后只有第一个线程真的拉。
_cache_lock = threading.Lock()


def _write_cache_atomic(path: Path, data: dict) -> None:
    """原子写：先写唯一的临时文件再 rename。

    临时文件名必须带唯一后缀 —— 批量生图是 4 线程并发，共用一个固定
    ``.tmp`` 名会让一个线程的 finally 把另一个线程刚写的临时文件删掉，
    导致 osreplace 报 FileNotFoundError。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f"{path.suffix}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def list_models(
    *, force_refresh: bool = False, api_key: str | None = None, base_url: str | None = None
) -> dict:
    """读 ``GET /api/v1/images/models``（本地优先，无则拉取并落盘）。

    冷缓存时并发调用只会真的拉一次（其余线程等锁后直接读缓存）。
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
        return _fetch_and_cache_models(cache_path, api_key, base_url)


def _fetch_and_cache_models(cache_path: Path, api_key: str | None, base_url: str | None = None) -> dict:
    headers = {"Accept": "application/json"}
    key = resolve_api_key(api_key)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    try:
        with _http_client(_LIST_MODELS_TIMEOUT_S, resolve_proxy()) as client:
            resp = client.get(f"{resolve_base_url(base_url)}/images/models", headers=headers)
    except httpx.HTTPError as exc:
        raise OpenRouterFetchError(f"请求 OpenRouter 模型清单失败：{exc}") from exc
    if resp.status_code != 200:
        raise _error_from_response(resp)
    try:
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        raise OpenRouterParseError(f"模型清单响应不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise OpenRouterParseError("模型清单响应顶层不是 dict")
    _write_cache_atomic(cache_path, data)
    return data


def model_choices() -> list[dict[str, Any]]:
    """模型清单精简成 ``[{id, name, backgrounds, output_formats}]``，供设置页下拉/CLI 展示。

    ``backgrounds`` / ``output_formats`` 是清单声明的枚举（没声明为空列表）——
    透明背景贴纸选型靠它过滤（``background`` 含 ``transparent`` 的模型才出无背景图）。
    """
    data = list_models()
    out: list[dict[str, Any]] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id:
            continue
        params = item.get("supported_parameters")
        params = params if isinstance(params, dict) else {}
        out.append(
            {
                "id": model_id,
                "name": str(item.get("name") or model_id),
                "backgrounds": list(_enum_values(params, "background")),
                "output_formats": list(_enum_values(params, "output_format")),
            }
        )
    # 上游清单顺序没有规律（多 provider 混排），下拉/CLI 展示统一按 id 排序
    out.sort(key=lambda m: (m["id"].lower(), m["name"].lower()))
    return out


# ---------- 模型能力（按 api-response.json 动态决定参数） ----------


def _model_entry(model_id: str) -> dict[str, Any]:
    """从模型清单里取某个模型的原始条目；找不到返空 dict。"""
    try:
        data = list_models()
    except OpenRouterImageError:
        return {}
    for item in data.get("data") or []:
        if isinstance(item, dict) and str(item.get("id") or "") == model_id:
            return item
    return {}


def capabilities_cache_path() -> Path:
    """探测出来的能力缓存：``{data_dir}/openrouter/capabilities.json``。

    模型清单（api-response.json）的 ``supported_parameters`` 不总是准：
    muse-image 声明为空却实际接受 size/aspect_ratio/resolution；
    grok 声明支持 quality 但 provider 拒收。所以实际能不能用要探测，
    探测结果落这里，不重复试错。
    """
    from charvar import paths

    return paths.data_dir() / "openrouter" / "capabilities.json"


def _read_capability_cache() -> dict[str, Any]:
    path = capabilities_cache_path()
    cached = _read_cache(path)
    return cached if isinstance(cached, dict) else {}


def _write_capability_cache(data: dict[str, Any]) -> None:
    try:
        _write_cache_atomic(capabilities_cache_path(), data)
    except OSError as exc:
        logger.warning("openrouter.capability_cache_write_failed | err=%s", exc)


@dataclass
class ModelCapabilities:
    """某个生图模型实际支持的参数。

    Attributes:
        model_id:       模型 slug。
        declared:       清单里 ``supported_parameters`` 声明的参数名集合。
        allowed:        实测确认可用的参数名集合（声明 ∪ 探测结果）。
        rejected:       实测确认 provider 拒收的参数名集合。
        aspect_ratios:  可用的 aspect_ratio 枚举值（未知则空）。
        resolutions:    可用的 resolution 枚举值（未知则空）。
        qualities:      可用的 quality 枚举值（未知则空）。
        backgrounds:    可用的 background 枚举值（auto/transparent/opaque；未知则空）。
        output_formats: 可用的 output_format 枚举值（png/jpeg/webp/gif/svg；未知则空）。
        supports_refs:  是否支持参考图输入。
    """

    model_id: str
    declared: frozenset[str] = frozenset()
    allowed: frozenset[str] = frozenset()
    rejected: frozenset[str] = frozenset()
    aspect_ratios: tuple[str, ...] = ()
    resolutions: tuple[str, ...] = ()
    qualities: tuple[str, ...] = ()
    backgrounds: tuple[str, ...] = ()
    output_formats: tuple[str, ...] = ()
    supports_refs: bool = True

    def supports(self, name: str) -> bool:
        if name in self.rejected:
            return False
        if name in self.allowed:
            return True
        # 清单没声明但也没实测拒过：给个机会让 provider 自己裁决
        return True


def _param_supported(caps: ModelCapabilities, name: str) -> bool:
    """该模型能否收某个请求参数（「不支持就不要传」的统一判据）。

    - 探测缓存记过 provider 拒收（rejected）→ 一律不发；
    - 清单声明了参数（declared 非空）→ 只发清单里的（allowed = 声明 ∪ 探测确认）；
    - 清单完全没声明（未知模型）→ 放行，错了由 ``_post_generate`` 降级兜底。
    """
    if name in caps.rejected:
        return False
    if not caps.declared:
        return True
    return name in caps.declared or name in caps.allowed


def _enum_values(params: dict[str, Any], name: str) -> tuple[str, ...]:
    spec = params.get(name)
    if not isinstance(spec, dict):
        return ()
    values = spec.get("values")
    if not isinstance(values, list):
        return ()
    return tuple(str(v) for v in values)


def model_capabilities(model_id: str) -> ModelCapabilities:
    """某模型的能力：清单声明 + 本地探测缓存合并。

    清单是标准（用户明确要求以 api-response.json 为准），探测结果是对
    清单的补充修正 —— 清单漏声明的（muse 的 size）用探测补上，清单声明
    但 provider 拒收的（grok 的 quality）用探测剔除。
    """
    entry = _model_entry(model_id)
    params = entry.get("supported_parameters")
    params = params if isinstance(params, dict) else {}
    declared = frozenset(params.keys())

    cached = _read_capability_cache().get(model_id)
    cached = cached if isinstance(cached, dict) else {}

    allowed = set(declared) | set(cached.get("allowed") or [])
    rejected = set(cached.get("rejected") or [])

    modalities = ((entry.get("architecture") or {}).get("input_modalities") or [])
    supports_refs = "image" in modalities

    return ModelCapabilities(
        model_id=model_id,
        declared=frozenset(declared),
        allowed=frozenset(allowed),
        rejected=frozenset(rejected),
        aspect_ratios=_enum_values(params, "aspect_ratio") or tuple(cached.get("aspect_ratios") or ()),
        resolutions=_enum_values(params, "resolution") or tuple(cached.get("resolutions") or ()),
        qualities=_enum_values(params, "quality") or tuple(cached.get("qualities") or ()),
        backgrounds=_enum_values(params, "background") or tuple(cached.get("backgrounds") or ()),
        output_formats=_enum_values(params, "output_format") or tuple(cached.get("output_formats") or ()),
        supports_refs=supports_refs,
    )


def record_probe(model_id: str, *, allowed: str | None = None, rejected: str | None = None) -> None:
    """记一次探测结果（provider 拒了某个参数 / 接受了某个参数）。"""
    with _cache_lock:
        cache = _read_capability_cache()
        entry = cache.get(model_id)
        entry = dict(entry) if isinstance(entry, dict) else {}
        if allowed:
            entry["allowed"] = sorted(set(entry.get("allowed") or []) | {allowed})
        if rejected:
            entry["rejected"] = sorted(set(entry.get("rejected") or []) | {rejected})
        cache[model_id] = entry
        _write_capability_cache(cache)


def _rejected_parameter(message: str) -> str | None:
    """从 provider 的报错里认出是哪个参数被拒了。"""
    low = str(message or "").lower()
    # "unknown parameter `quality`"
    match = re.search(r"unknown parameter\s+[`'\"]?(\w+)", low)
    if match:
        return match.group(1)
    # "`input_references` is not supported for this model."（视频 API 的参数拒收话式）
    match = re.search(r"`(\w+)`\s+is not supported", low)
    if match:
        return match.group(1)
    # "Black Forest Labs FLUX 3 Image does not support: seed."
    match = re.search(r"does not support:\s*(\w+)", low)
    if match:
        return match.group(1)
    # "No provider ... supports the requested parameter(s): quality \"high\""
    match = re.search(r"parameter\(s\):\s*(\w+)", low)
    if match:
        return match.group(1)
    # "… takes a resolution tier (768, 1K, …) plus aspect_ratio, not pixel
    # dimensions. Received size \"1344x2048\"." —— 拒的是 size（像素画幅）
    match = re.search(r"not pixel dimensions", low)
    if match:
        return "size"
    # "an explicit WIDTHxHEIGHT size cannot be combined with aspect_ratio or
    # resolution"（MiniMax 系）：拒的是 size×resolution 组合。body 组装走
    # 像素精确 size 时不发 resolution（见 build_generate_body），这里兜住
    # 历史组合或缓存旧 body —— 摘 resolution，保住像素精确的画幅。
    match = re.search(r"cannot be combined with aspect_ratio or resolution", low)
    if match:
        return "resolution"
    # "Image size '1024x448' is not supported" / "quality: not supported"
    match = re.search(r"\bsize\b[^.]*is not supported", low)
    if match:
        return "size"
    # "Meta does not support size \"3584x2048\": the image must have 262,144 to
    # 4,608,000 pixels" —— 像素画幅超 provider 面积上限；摘 size，改发
    # aspect_ratio + resolution 让 provider 自己按档位裁到上限内。
    match = re.search(r"does not support size\b", low)
    if match:
        return "size"
    # "transparent background is not supported for gif" / "output_format ... not supported"
    match = re.search(
        r"\b(background|output_format)\b[^.]{0,60}?(?:not supported|unsupported|not available)", low
    )
    if match:
        return match.group(1)
    match = re.search(r"(\w+)\s*:\s*not supported", low)
    if match:
        return match.group(1)
    return None



# ---------- 提示词改写 ----------


def rewrite_reference_tags(text: str) -> str:
    """把提示词里的 ``<imageN>`` 换成序数词，句子保持完整。

    - ``in the character sheet in <image1>`` → ``in the character sheet``
      （指向词去掉、名词保留），再把残留的 ``<imageN>`` 换成序数词。
    - 其余标签一律直替成序数词：``exactly as shown in <image1>`` →
      ``exactly as shown in the first reference image``（语法完整）。
    - 删标签会让句子残缺（"exactly as shown in ;"），序数词不会。
    """
    if not text:
        return ""
    text = _CHARACTER_SHEET_RE.sub("in the character sheet", text)
    text = _IMAGE_TAG_RE.sub(_ordinal, text)
    return re.sub(r"\s+", " ", text).strip()


def strip_reference_tags(text: str) -> str:
    """无参考图时：把 ``<imageN>`` 指向子句整段摘掉。

    预设里的指向句式有几种（``Use <image1> as the reference for …``、
    ``from <image1>``、``as <image1>``…）。只删标签会留下残句
    （"featuring the same single character as ."），整段摘掉才干净。
    """
    if not text:
        return ""
    for pattern in _NO_REF_SENTENCES:
        text = pattern.sub("", text)
    for pattern in _NO_REF_PHRASES:
        text = pattern.sub("", text)
    text = _IMAGE_TAG_RE.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _ordinal(match: re.Match[str]) -> str:
    index = int(match.group(1))
    if 1 <= index <= len(_ORDINALS):
        return _ORDINALS[index - 1]
    return "the reference image"


# OpenRouter 的 seed 是 JSON 整数，provider 侧按 JS 安全整数校验
# （<= 2^53-1），超了直接 400。charvar 的 subseed 是 sha256 前 8 字节
# （64 位），必须收敛到安全范围。
_MAX_SAFE_SEED = 2**53 - 1


def normalize_seed(seed: int) -> int:
    """把种子收敛到 OpenRouter 接受的范围（0 … 2^53-1）。

    取模而不是截断：截断会丢掉高位，模运算保持"同种子 → 同结果"，
    不同种子之间仍散得开。
    """
    return int(seed) % (_MAX_SAFE_SEED + 1)


# ---------- 参考图 ----------


def encode_reference(path: Path, *, max_side: int = _REFERENCE_MAX_SIDE) -> str:
    """本地图片 → data URL（按统一规格压缩后的 JPEG）。

    走 data URL 而不是 HTTP URL：参考图是本机文件，没有对外可访问的地址。

    压缩规格与 ComfyUI 侧共用（见 ``charvar.reference_images``）：长边 1536、
    JPEG q88。带透明通道的参考图先白底合成 —— 直接 ``convert("RGB")``
    会把透明区域变黑，污染参考图内容。
    """
    from charvar import reference_images

    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as image:
        image.load()
        flat = reference_images.flatten_on_white(image)
        if max(flat.size) > max_side:
            flat.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        flat.save(buffer, format="JPEG", quality=_REFERENCE_JPEG_QUALITY, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def build_input_references(paths: list[Path]) -> list[dict[str, Any]]:
    """本地参考图 → OpenRouter ``input_references`` 结构（顺序即标签顺序）。"""
    references: list[dict[str, Any]] = []
    for path in paths[:_MAX_REFERENCES]:
        references.append(
            {"type": "image_url", "image_url": {"url": encode_reference(path)}}
        )
    return references


# ---------- 请求体 ----------


def build_generate_body(
    *,
    prompt: str,
    model: str,
    width: int,
    height: int,
    seed: int | None = None,
    reference_paths: list[Path] | None = None,
    capabilities: ModelCapabilities | None = None,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    quality: str | None = None,
    background: str | None = None,
    output_format: str | None = None,
) -> dict[str, Any]:
    """组装 ``POST /api/v1/images`` 的请求体。

    原则：**只发模型清单声明支持的参数，不支持的不传**（判据见
    :func:`_param_supported`；清单完全没声明 = 未知，放行，错了由
    :func:`generate_image` 的自动降级重试兜底）。

    画幅三选一：
    ① 模型声明了 ``resolution`` 枚举且 ``aspect_ratio`` 合法 → 发
       ``aspect_ratio`` + ``resolution``，**不发像素 ``size``** —— 像素由
       provider 按自己的档位定义算（muse-image-2 有 4,608,000px 面积上限，
       charvar 本地长边表 3.5K=3584 / 4K=4096 算出 7~9MP 会被 400）；
    ② 否则模型支持 ``size``（或清单未知）→ 发 ``size`` 显式像素
       （``"{width}x{height}"``，像素精确）；
    ③ 否则模型声明了 ``aspect_ratio`` → 只发 ``aspect_ratio``；
    ④ 都没有 → 画幅参数一个不发。
    """
    if not prompt or not prompt.strip():
        raise OpenRouterParamError("prompt 不能为空")
    if not model or not str(model).strip():
        raise OpenRouterParamError("model 不能为空（设置 OP_IMAGE_MODEL 或显式传入）")
    if width <= 0 or height <= 0:
        raise OpenRouterParamError(f"画幅尺寸非法：{width}x{height}")

    caps = capabilities or ModelCapabilities(model_id=model)
    body: dict[str, Any] = {
        "model": model,
        "prompt": prompt.strip(),
    }
    # seed 的清单语义：**显式声明了却没列 seed**（如 flux-3-image-klein）→ 不发，
    # provider 会直接 400；清单完全没声明任何参数（如 muse）当未知处理，照发，
    # provider 拒收时由 _post_generate 的自动降级兜底。
    if seed is not None and _param_supported(caps, "seed"):
        body["seed"] = normalize_seed(seed)
    if (
        reference_paths
        and caps.supports_refs
        and _param_supported(caps, "input_references")
    ):
        body["input_references"] = build_input_references(reference_paths)

    # 画幅三选一，只发模型清单声明支持的参数（不支持的不传）：
    # ① 模型声明了 resolution 枚举且 aspect 合法 → aspect_ratio + resolution：
    #    provider 按自己的档位定义算像素（muse-image-2 面积上限 4,608,000px，
    #    本地长边表 3.5K=3584 / 4K=4096 算出 7~9MP 会直接被 400）；不再叠加 size
    # ② 否则模型支持 size（或清单未知）→ 发像素 size（像素精确，老路）
    # ③ 否则发 aspect_ratio
    # ④ 都没有 → 画幅参数一个不发（provider 用默认画幅），别发不支持的参数换 400
    aspect_ok = (
        bool(aspect_ratio)
        and _param_supported(caps, "aspect_ratio")
        and (not caps.aspect_ratios or aspect_ratio in caps.aspect_ratios)
    )
    size_ok = _param_supported(caps, "size")
    provider_resolution = (
        _provider_resolution(resolution, caps)
        if _param_supported(caps, "resolution")
        else None
    )
    if provider_resolution and aspect_ok:
        body["aspect_ratio"] = aspect_ratio
        body["resolution"] = provider_resolution
    elif size_ok:
        body["size"] = f"{width}x{height}"
        # 模型同时声明了 resolution 枚举、但 aspect 不合法（没法走 ①）时才到
        # 这里：保留 resolution（MiniMax 系拒收 size×resolution 时由
        # _post_generate 降级摘掉并记探测缓存）
        if provider_resolution:
            body["resolution"] = provider_resolution
    elif aspect_ok:
        body["aspect_ratio"] = aspect_ratio
        if provider_resolution:
            body["resolution"] = provider_resolution
    elif provider_resolution:
        body["resolution"] = provider_resolution
    else:
        logger.warning(
            "openrouter.framing_dropped | model=%s | aspect=%s | "
            "模型清单未声明 size/aspect_ratio/resolution，画幅参数不发",
            model,
            aspect_ratio,
        )
    provider_quality = _provider_quality(quality, caps)
    if provider_quality:
        body["quality"] = provider_quality
    provider_bg = _provider_background(background, caps)
    provider_fmt = _provider_output_format(output_format, caps)
    if provider_bg == "transparent":
        # 透明背景必须配带 alpha 通道的格式：显式给 jpeg 直接拦（白扣一次提交）；
        # 没给格式时按模型枚举自动挑 png → webp，模型没声明 output_format 就不发
        if provider_fmt in ("jpeg", "jpg"):
            raise OpenRouterParamError(
                "background=transparent 不支持 jpeg 输出格式（jpeg 没有透明通道，请用 png 或 webp）"
            )
        if provider_fmt is None and caps.output_formats:
            lowered = {f.lower(): f for f in caps.output_formats}
            for candidate in ("png", "webp"):
                if candidate in lowered:
                    provider_fmt = candidate
                    break
    if provider_bg:
        body["background"] = provider_bg
    if provider_fmt:
        body["output_format"] = provider_fmt
    return body


# charvar 的分辨率档位 → provider 清单里的写法（大写 K）。
# 4k 不在 charvar 档位表里（主体图已下线该档），但 provider 清单（gemini/flux 等）
# 有 "4K" 枚举值，面板/env 选了就原样发 —— 这里只是值归一，不是开 4K 档。
_RESOLUTION_TO_PROVIDER = {"1k": "1K", "1.5k": "1.5K", "2k": "2K", "4k": "4K"}


def _provider_resolution(resolution: str | None, caps: ModelCapabilities) -> str | None:
    """resolution 输入 → provider 的 resolution 值；不在模型枚举里就不发。

    输入两种写法都收：
    - charvar 档位（"1k" / "2k"，顺带 "1.5k" / "4k"），归一成大写 K；
    - provider 枚举原样（"512" / "1K" / "1.5K" / "4K"，大小写不敏感）。
    枚举匹配时用清单里的原始写法回传（避免大小写被 provider 拒）。
    """
    value = str(resolution or "").strip()
    if not value:
        return None
    value = _RESOLUTION_TO_PROVIDER.get(value.lower(), value)
    if caps.resolutions:
        for allowed in caps.resolutions:
            if allowed.lower() == value.lower():
                return allowed
        return None
    if "resolution" not in caps.declared:
        # 清单完全没声明（如 muse-image）→ 不发：发了也只是 provider 自由裁量
        return None
    return value


def _provider_quality(quality: str | None, caps: ModelCapabilities) -> str | None:
    """质量档：只有模型声明了 quality 且值在枚举内才发；"auto" = 不发。"""
    if not quality:
        return None
    if "quality" in caps.rejected:
        return None
    value = str(quality).strip().lower()
    if not value or value == "auto":
        return None
    if caps.qualities:
        for allowed in caps.qualities:
            if allowed.lower() == value.lower():
                return allowed
        return None
    if "quality" not in caps.declared:
        return None
    return value


def _provider_background(background: str | None, caps: ModelCapabilities) -> str | None:
    """背景处理（auto/transparent/opaque）：空/auto = 不发；显式给但模型不支持 → 报错。

    与 quality 的「静默不发」不同：用户显式要 transparent 是要出无背景图，静默丢掉
    会悄悄返回一张不透明图，比报错更糟。清单完全没声明（未知模型）放行，provider
    拒收时走 _post_generate 降级并记探测缓存。
    """
    if not background:
        return None
    value = str(background).strip().lower()
    if not value or value == "auto":
        return None
    if "background" in caps.rejected:
        raise OpenRouterParamError(
            f"模型 {caps.model_id} 的 provider 曾拒绝 background 参数（已记探测缓存）"
        )
    if caps.declared and "background" not in caps.declared:
        raise OpenRouterParamError(f"模型 {caps.model_id} 不支持 background（清单未声明）")
    if caps.backgrounds:
        for allowed in caps.backgrounds:
            if allowed.lower() == value:
                return allowed.lower()
        raise OpenRouterParamError(
            f"模型 {caps.model_id} 的 background 只支持 {'/'.join(caps.backgrounds)}，收到：{value}"
        )
    return value


def _provider_output_format(output_format: str | None, caps: ModelCapabilities) -> str | None:
    """输出格式（png/jpeg/webp/gif/svg）：空/auto = 不发；显式给但模型不支持 → 报错。"""
    if not output_format:
        return None
    value = str(output_format).strip().lower()
    if not value or value == "auto":
        return None
    if value == "jpg":
        value = "jpeg"
    if "output_format" in caps.rejected:
        raise OpenRouterParamError(
            f"模型 {caps.model_id} 的 provider 曾拒绝 output_format 参数（已记探测缓存）"
        )
    if caps.declared and "output_format" not in caps.declared:
        raise OpenRouterParamError(f"模型 {caps.model_id} 不支持 output_format（清单未声明）")
    if caps.output_formats:
        for allowed in caps.output_formats:
            if allowed.lower() == value:
                return allowed.lower()
        raise OpenRouterParamError(
            f"模型 {caps.model_id} 的 output_format 只支持 {'/'.join(caps.output_formats)}，收到：{value}"
        )
    return value


def pixel_resolution_tier(
    model: str,
    resolution: str | None = None,
    *,
    fallback_tier: str = "1k",
) -> str:
    """选「用来算 size 像素」的档位字符串（长边解析在 exporters.dimensions_for）。

    三条通路（主体档案 / 批量推送 / 图片）同一套规则：
    - `resolution` 输入能映射进模型枚举 → 用归一后的 provider 值
      （"1K"/"2K"/"1.5K"/"4K"…，exporters 会按 1K=1024 长边换算像素）；
    - 输入是 charvar 档位但模型没声明 resolution → 用档位本身
      （照旧只算像素，provider 参数不发）；
    - 都不是（空 / 无效枚举值）→ 回退 ``fallback_tier``，不让无效值撑大画幅。
    """
    raw = str(resolution or "").strip()
    try:
        caps = model_capabilities(model)
    except OpenRouterImageError:
        caps = ModelCapabilities(model_id=model)
    provider_value = _provider_resolution(raw, caps)
    if provider_value:
        return provider_value
    if raw.lower() in _RESOLUTION_TO_PROVIDER:
        return raw.lower()
    return fallback_tier



# ---------- 生图 ----------


def sniff_image_ext(data: bytes) -> str:
    """按魔数嗅探图片格式，返回扩展名（png/jpg/webp/gif/bin）。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] in (b"GIF8",):
        return "gif"
    return "bin"


def generate_image(
    *,
    prompt: str,
    width: int,
    height: int,
    model: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    seed: int | None = None,
    reference_paths: list[Path] | None = None,
    timeout_s: float | None = None,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    quality: str | None = None,
    background: str | None = None,
    output_format: str | None = None,
) -> GenerateImageResult:
    """调 OpenRouter ``POST /api/v1/images`` 生成一张图。

    Args:
        prompt: 图片提示词（必填）。
        width / height: 输出像素尺寸（必填），拼成 ``size`` 参数。
        model: 模型 slug；缺省用 ``OP_IMAGE_MODEL``。
        api_key: OpenRouter API key；缺省 ``OP_API_KEY`` / ``OP_IMAGE_API_KEY``（旧名）。
        base_url: API 基址；缺省 ``OP_BASE_URL`` / openrouter.ai/api/v1。
        seed: 采样种子（provider 不保证确定性，只是尽量可复现）。
        reference_paths: 本地参考图（按顺序对应提示词里的 the first/second… reference image）。
        timeout_s: HTTP 超时（秒）；缺省 ``OP_IMAGE_TIMEOUT`` 或 300。
        aspect_ratio: 比例（降级重试时用）。
        resolution: 分辨率档（只有模型声明支持才发）。
        quality: 质量档（只有模型声明支持才发）。
        background: 背景处理 auto/transparent/opaque（模型声明才发；transparent 出无背景图）。
        output_format: 输出格式 png/jpeg/webp/gif/svg（模型声明才发；透明背景自动选 png/webp）。

    Raises:
        OpenRouterParamError: 参数缺失 / 非法。
        OpenRouterAuthError: 401 / 402 / 非内容策略的 403。
        OpenRouterFetchError: 网络失败，或 provider 用 403 拒绝违规 prompt。
        OpenRouterRateLimitError: 429。
        OpenRouterNotFoundError: 404。
        OpenRouterParseError: 响应缺 ``data[].b64_json`` 等关键结构。
    """
    model_id = resolve_model(model)
    key = resolve_api_key(api_key)
    if not key:
        raise OpenRouterParamError(
            "缺少 OpenRouter API Key：请在「设置」页配置 OpenRouter 凭据，或设环境变量 OP_API_KEY（旧名 OP_IMAGE_API_KEY）"
        )

    caps = model_capabilities(model_id)
    # 缺省档位补模型默认：muse-image-2 → resolution 4K + output_format png；
    # 显式给了的不动（build_generate_body 再按清单枚举校验能不能发）。
    resolution, output_format = apply_model_defaults(
        model_id, resolution=resolution, output_format=output_format, caps=caps
    )
    body = build_generate_body(
        prompt=prompt,
        model=model_id,
        width=width,
        height=height,
        seed=seed,
        reference_paths=reference_paths,
        capabilities=caps,
        aspect_ratio=aspect_ratio,
        resolution=resolution,
        quality=quality,
        background=background,
        output_format=output_format,
    )

    payload, body = _post_generate(
        body,
        key=key,
        base_url=base_url,
        timeout_s=timeout_s,
        model_id=model_id,
        fallback_aspect_ratio=aspect_ratio,
    )

    created = int(payload.get("created") or int(time.time()))
    raw_items = payload.get("data")
    if not isinstance(raw_items, list) or not raw_items:
        raise OpenRouterParseError(
            f"生图响应缺 data 数组：{json.dumps(payload, ensure_ascii=False)[:300]}"
        )
    images: list[bytes] = []
    media_types: list[str] = []
    for i, item in enumerate(raw_items):
        b64_text = item.get("b64_json") if isinstance(item, dict) else None
        if not isinstance(b64_text, str) or not b64_text:
            raise OpenRouterParseError(f"生图响应 data[{i}] 缺 b64_json 字段")
        try:
            images.append(base64.b64decode(b64_text))
        except Exception as exc:  # noqa: BLE001
            raise OpenRouterParseError(f"b64_json 解码失败：{exc}") from exc
        media_types.append(str(item.get("media_type") or ""))

    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}

    logger.info(
        "openrouter.image_generated | model=%s | n=%d | cost=%s",
        model_id,
        len(images),
        usage.get("cost"),
    )
    return GenerateImageResult(
        generation_id=f"{created}_{uuid.uuid4().hex[:8]}",
        created=created,
        images=images,
        media_types=media_types,
        usage=usage,
        request_body=body,
    )


def _post_generate(
    body: dict[str, Any],
    *,
    key: str,
    base_url: str | None = None,
    timeout_s: float | None,
    model_id: str,
    fallback_aspect_ratio: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """POST 生图；provider 拒了某个参数就摘掉它重试一次（自动降级）。

    降级顺序按"对画幅影响从小到大"：先摘 ``quality`` / ``resolution``
    （锦上添花），再摘 ``size`` 改用 ``aspect_ratio``（画幅从像素精确退化为
    比例枚举）。被摘掉的参数记进能力缓存，下次同一模型直接不发了。

    Returns:
        (响应 payload, 实际发出去并成功的请求体)
    """
    attempts: list[dict[str, Any]] = [dict(body)]
    tried: set[str] = set()

    while True:
        current = attempts[-1]
        try:
            with _http_client(resolve_timeout(timeout_s), resolve_proxy()) as client:
                resp = client.post(
                    f"{resolve_base_url(base_url)}/images",
                    headers={
                        "Authorization": f"Bearer {key}",
                        "Content-Type": "application/json",
                    },
                    json=current,
                )
        except httpx.HTTPError as exc:
            raise OpenRouterFetchError(f"请求 OpenRouter 生图失败：{exc}") from exc

        if resp.status_code == 200:
            try:
                payload = resp.json()
            except Exception as exc:  # noqa: BLE001
                raise OpenRouterParseError(f"生图响应不是合法 JSON：{exc}") from exc
            if isinstance(payload, dict):
                return payload, current
            raise OpenRouterParseError("生图响应顶层不是 dict")

        error = _error_from_response(resp)
        # 只对"参数不被接受"降级；鉴权/限流/内容策略这类重试没意义
        if not isinstance(error, OpenRouterFetchError):
            raise error
        rejected = _rejected_parameter(str(error))
        if not rejected or rejected in tried:
            raise error
        tried.add(rejected)
        record_probe(model_id, rejected=rejected)
        logger.info(
            "openrouter.param_degraded | model=%s | rejected=%s", model_id, rejected
        )

        degraded = dict(current)
        degraded.pop(rejected, None)
        if rejected == "size" and fallback_aspect_ratio:
            # size 被拒 → 换成 aspect_ratio（画幅从像素精确退化为比例枚举）
            degraded["aspect_ratio"] = fallback_aspect_ratio
        attempts.append(degraded)


# ---------- 动画 GIF（output_format=gif；仅 animation-capable 模型） ----------

# 动画 GIF 的默认模型：flare 快一档（官方：比 2.5 快约 50%），做缺省比 sunburst 合适。
_GIF_DEFAULT_MODEL = "openai/gpt-image-2.6-flare"


def resolve_gif_model(model: str | None = None) -> str:
    """GIF 生效模型：显式传入 > env ``OP_GIF_MODEL`` > 默认 flare。"""
    for candidate in (model, _env("OP_GIF_MODEL")):
        if candidate and str(candidate).strip():
            return str(candidate).strip()
    return _GIF_DEFAULT_MODEL


def list_gif_models(
    *, force_refresh: bool = False, api_key: str | None = None, base_url: str | None = None
) -> list[dict[str, Any]]:
    """目录里声明 ``output_format`` 含 ``gif`` 的模型（= animation-capable）。

    目录是唯一真源：全库只有 gpt-image-2.6 太阳系（sunburst/flare）声明了 gif
    （2.5 系不声明），机读过滤即模型列表，无需静态表。返回清单原样条目。
    """
    data = list_models(force_refresh=force_refresh, api_key=api_key, base_url=base_url)
    out: list[dict[str, Any]] = []
    for item in data.get("data") or []:
        if not isinstance(item, dict):
            continue
        params = item.get("supported_parameters")
        if not isinstance(params, dict):
            continue
        formats = params.get("output_format")
        values = formats.get("values") if isinstance(formats, dict) else None
        if isinstance(values, list) and "gif" in (str(v).lower() for v in values):
            out.append(item)
    out.sort(key=lambda m: (str(m.get("id") or "").lower(), str(m.get("name") or "").lower()))
    return out


def build_gif_body(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str | None = None,
    quality: str | None = None,
    background: str | None = None,
    n: int | None = None,
    seed: int | None = None,
    frame_count: int | None = None,
    frame_duration_ms: int | None = None,
    reference_paths: list[Path] | None = None,
    capabilities: ModelCapabilities | None = None,
) -> dict[str, Any]:
    """组装动画 GIF 的 ``POST /api/v1/images`` 请求体。

    与 :func:`build_generate_body` 的差异（sprite sheet 语义）：

    - **不发 ``size``**：帧全画在一张 sprite sheet 上（固定像素预算：边 ≤3840、
      总面积 ≤8,294,400px、比例 ≤3:1），画幅只能给 ``aspect_ratio`` 比例枚举
      （``auto`` = 由 provider 自行适配 sheet）；
    - ``frame_count``（2-64）／``frame_duration_ms``（20-2000）按 API 层全局
      schema 发（目录不声明逐模型值，越界由 provider 拒收 → 降级重试兜底）；
    - ``output_format: "gif"`` 固定发送 —— 这就是动画开关；
    - ``output_compression`` 不发（OpenAI 只收 jpeg/webp）；
    - ``background``（auto/transparent/opaque）与 ``n``（1-10 张）对齐 Playground：
      声明支持且值在枚举/range 内才发（``auto`` = 不发，transparent + gif 组合
      可能被 provider 拒 → 降级重试摘掉兜底）；
    - seed / quality / 参考图沿用既有清单语义（声明支持才发、枚举内才发）。
    """
    if not prompt or not prompt.strip():
        raise OpenRouterParamError("prompt 不能为空")
    if not model or not str(model).strip():
        raise OpenRouterParamError("model 不能为空（设置 OP_GIF_MODEL 或显式传入）")
    if frame_count is not None and not 2 <= int(frame_count) <= 64:
        raise OpenRouterParamError(f"frame_count 必须在 2-64 之间，收到 {frame_count}")
    if frame_duration_ms is not None and not 20 <= int(frame_duration_ms) <= 2000:
        raise OpenRouterParamError(f"frame_duration_ms 必须在 20-2000 之间，收到 {frame_duration_ms}")
    if n is not None and not 1 <= int(n) <= 10:
        raise OpenRouterParamError(f"n（张数）必须在 1-10 之间，收到 {n}")

    caps = capabilities or model_capabilities(model)
    body: dict[str, Any] = {
        "model": model,
        "prompt": prompt.strip(),
        "output_format": "gif",
    }
    if seed is not None and _param_supported(caps, "seed"):
        body["seed"] = normalize_seed(seed)
    if (
        reference_paths
        and caps.supports_refs
        and _param_supported(caps, "input_references")
    ):
        body["input_references"] = build_input_references(reference_paths)
    # 画幅只走比例枚举：值不在模型枚举里就不发（auto 语义交给 provider）
    if aspect_ratio:
        aspect = str(aspect_ratio).strip()
        if not caps.aspect_ratios or aspect in caps.aspect_ratios:
            body["aspect_ratio"] = aspect
    provider_quality = _provider_quality(quality, caps)
    if provider_quality:
        body["quality"] = provider_quality
    if background and str(background).strip().lower() != "auto":
        # 目录声明 background 且值在枚举内才发；transparent 对 gif 输出可能被
        # provider 拒收 —— 由 _post_generate 的降级摘掉 兜底
        value = str(background).strip().lower()
        declared_ok = not caps.declared or "background" in caps.declared
        if declared_ok:
            body["background"] = value
    if n is not None and (not caps.declared or "n" in caps.declared):
        body["n"] = int(n)
    if frame_count is not None:
        body["frame_count"] = int(frame_count)
    if frame_duration_ms is not None:
        body["frame_duration_ms"] = int(frame_duration_ms)
    return body


def generate_gif(
    *,
    prompt: str,
    model: str,
    aspect_ratio: str | None = None,
    quality: str | None = None,
    background: str | None = None,
    n: int | None = None,
    seed: int | None = None,
    frame_count: int | None = None,
    frame_duration_ms: int | None = None,
    reference_paths: list[Path] | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    timeout_s: float | None = None,
) -> GenerateImageResult:
    """调 OpenRouter ``POST /api/v1/images`` 生成一张（或多张）动画 GIF。

    响应结构与生图完全同型（``data[].b64_json`` + ``media_type``，GIF 是
    ``image/gif``），解析复用 :func:`generate_image` 的分支；``n`` > 1 时
    ``data[]`` 是多张。参数被 provider 拒收时走 :func:`_post_generate` 的
    自动降级重试（frame 参数越界、transparent+gif 这类一起兜）。
    """
    key = resolve_api_key(api_key)
    if not key:
        raise OpenRouterParamError(
            "缺少 OpenRouter API Key：请在「设置」页配置 OpenRouter 凭据，或设环境变量 OP_API_KEY（旧名 OP_IMAGE_API_KEY）"
        )
    caps = model_capabilities(model)
    body = build_gif_body(
        prompt=prompt,
        model=model,
        aspect_ratio=aspect_ratio,
        quality=quality,
        background=background,
        n=n,
        seed=seed,
        frame_count=frame_count,
        frame_duration_ms=frame_duration_ms,
        reference_paths=reference_paths,
        capabilities=caps,
    )
    payload, body = _post_generate(
        body,
        key=key,
        base_url=base_url,
        timeout_s=timeout_s,
        model_id=model,
        fallback_aspect_ratio=aspect_ratio,
    )

    created = int(payload.get("created") or int(time.time()))
    raw_items = payload.get("data")
    if not isinstance(raw_items, list) or not raw_items:
        raise OpenRouterParseError(
            f"GIF 响应缺 data 数组：{json.dumps(payload, ensure_ascii=False)[:300]}"
        )
    images: list[bytes] = []
    media_types: list[str] = []
    for i, item in enumerate(raw_items):
        b64_text = item.get("b64_json") if isinstance(item, dict) else None
        if not isinstance(b64_text, str) or not b64_text:
            raise OpenRouterParseError(f"GIF 响应 data[{i}] 缺 b64_json 字段")
        try:
            images.append(base64.b64decode(b64_text))
        except Exception as exc:  # noqa: BLE001
            raise OpenRouterParseError(f"b64_json 解码失败：{exc}") from exc
        media_types.append(str(item.get("media_type") or ""))
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = {}
    logger.info(
        "openrouter.gif_generated | model=%s | frames=%s | n=%s | cost=%s",
        model,
        frame_count,
        n,
        usage.get("cost"),
    )
    return GenerateImageResult(
        generation_id=f"{created}_{uuid.uuid4().hex[:8]}",
        created=created,
        images=images,
        media_types=media_types,
        usage=usage,
        request_body=body,
    )

