"""ComfyUI 集成（设计文档 §8，调用约定对齐 shared/comfy_client）。

- 服务地址来自环境变量（COMFYUI_HOST / COMFYUI_PORT / COMFYUI_TIMEOUT），
  默认 http://127.0.0.1:8188；显式 comfy_url 参数优先。
- 请求一律 bypass 代理（httpx trust_env=False）：本机 shell 的 ALL_PROXY
  会劫持局域网地址，ComfyUI 走内网直连。
- workflow 采用成对文件约定：{workflows_dir}/{name}.json + {name}.mapping.json；
  mapping.json 使用 shared 客户端的字段注入格式（mappings[] + output_nodes）。
- 队列：逐条 POST /prompt 记录 prompt_id；可选 wait=true 轮询 /history/{prompt_id}
  直到完成并记录输出文件名（用于以后关联图片与 caption）。
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, Field

from charvar.composer import render
from charvar.models import GenerateResult, PromptItem

_FILENAME_PREFIX_RE = re.compile(r"[^A-Za-z0-9_.-]+")
_COMFY_TIMEOUT_DEFAULT = 180


def workflow_json_name(path: Path) -> str:
    stem = path.stem
    if stem.endswith(".mapping"):
        raise ValueError(f"workflow 文件不能是 mapping sidecar：{path.name}")
    return stem


def list_workflows(workflows_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """列出 workflows_dir 下的 workflow + mapping 成对文件。"""
    from charvar import paths

    base = Path(workflows_dir) if workflows_dir else paths.comfy_workflows_dir()
    if not base.is_dir():
        return []
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(base.iterdir()):
        if not f.is_file() or not f.name.lower().endswith(".json"):
            continue
        if f.name.lower().endswith(".mapping.json"):
            stem = f.name[: -len(".mapping.json")]
            entry = out.setdefault(stem, {"name": stem, "has_workflow": False, "has_mapping": False})
            entry["has_mapping"] = True
        else:
            stem = f.stem
            entry = out.setdefault(stem, {"name": stem, "has_workflow": False, "has_mapping": False})
            entry["has_workflow"] = True
    return [out[k] for k in sorted(out)]


def load_workflow_pair(name: str, workflows_dir: str | Path | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """按名称加载 workflow + mapping 成对文件；支持直接给 workflow JSON 路径。"""
    from charvar import paths

    base = Path(workflows_dir) if workflows_dir else paths.comfy_workflows_dir()
    workflow_path = Path(name)
    if not workflow_path.exists():
        workflow_path = base / f"{name}.json"
    if not workflow_path.exists():
        available = ", ".join(w["name"] for w in list_workflows(base)) or "（目录为空）"
        raise FileNotFoundError(f"找不到 workflow：{name}（查找 {base}；可用：{available}）")
    mapping_path = workflow_path.parent / f"{workflow_json_name(workflow_path)}.mapping.json"
    if not mapping_path.exists():
        raise FileNotFoundError(f"workflow 需要同名 mapping 配置：{mapping_path}")
    workflow = json.loads(workflow_path.read_text(encoding="utf-8"))
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    if not isinstance(mapping, dict) or not isinstance(mapping.get("mappings"), list):
        raise ValueError(f"mapping 格式错误：{mapping_path} 需要 {{\"mappings\": [...]}}")
    return workflow, mapping


class InlineWorkflow(BaseModel):
    """直传 workflow dict + mapping dict（绕过 workflows 目录）。"""

    model_config = ConfigDict(extra="forbid")

    workflow: dict[str, Any]
    mapping: dict[str, Any]


def filename_prefix(result: GenerateResult, item: PromptItem) -> str:
    safe_subject = _FILENAME_PREFIX_RE.sub("_", result.subject_id)
    return f"{safe_subject}_{item.index:03d}_{item.variant_id}"


SUPPORTED_ASPECT_RATIOS = (
    "auto",
    "1:1",
    "3:4",
    "4:5",
    "16:9",
    "4:3",
    "9:16",
    "9:20",
    "2:3",
    "3:2",
    "21:9",
)

_RESOLUTION_LONG_SIDE = {"1k": 1024, "2k": 2048}

# Qwen-Image-2.1 官方推荐像素（README 的 WH_RATIO_TO_SIZE）。
# 模型原生 2K：面积恒定 ~4.2MP（不是长边恒定），各比例只微调边长凑面积。
# 2k 档必须用这张表 —— 旧实现按"长边归一"给 2048 长边，16:9 只有 2.4MP
# （原生的 56%），模型被迫上采样 → 糊。
# 4:5 不在官方 README（官方只列了 7 档），按同规则补：边取 16 倍数、面积贴 ~4.2MP
#（1856×2320 = 4.306MP，与 4:3 的 4.301MP 同级；1800×2250 非 16 倍数不用）。
# 9:20 同规则补：1376×3072 = 4.225MP（与 9:16 的 4.228MP 同级）；比例严格的
# 16 倍数组合只剩 1440×3200（4.6MP，比全表面积高 9%）/ 1296×2880（低 12%），
# 都不如 1376×3072（比例偏差 0.5%，面积最贴）。
# 4k 档已下线：官方明说远超 2K 训练尺寸会丢提示词遵循度（实测 4096×4096
# 耗时 75s 且细节崩坏），且 ComfyUI 侧上限 4096。
_QWEN_2K_SIZES = {
    "1:1": (2048, 2048),
    "4:3": (2400, 1792),
    "3:4": (1792, 2400),
    "9:20": (1376, 3072),
    "4:5": (1856, 2320),
    "3:2": (2528, 1696),
    "2:3": (1696, 2528),
    "16:9": (2752, 1536),
    "9:16": (1536, 2752),
}


def parse_aspect_ratio(value: str | None) -> tuple[int, int] | None:
    """解析 16:9 型比例，空值和 auto 由调用方处理。"""
    if not value or value == "auto" or not isinstance(value, str):
        return None
    parts = value.strip().lower().replace("×", ":").replace("x", ":").split(":")
    if len(parts) != 2:
        return None
    try:
        w, h = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    return (w, h) if w > 0 and h > 0 else None


def _smart_ratio(item: PromptItem) -> str:
    """按景别自动选比例：全身 2:3，近景/头像/表情 3:4。

    预设声明了 preferred_aspect_ratio（带字表情包 1:1、动作预设 4:3 等）时，
    生成时快照进 item.meta——auto 时优先采用快照，不被景别规则覆盖。
    显式比例由调用方传入，永远优先于快照（在 submit 里判断，不经此处）。
    """
    preferred = str((item.meta or {}).get("preferred_aspect_ratio") or "").strip().lower()
    if preferred and preferred != "auto":
        return preferred
    framing = str((item.meta or {}).get("framing") or (item.meta or {}).get("tags", [None])[0] or "")
    return "2:3" if framing == "full" else "3:4"


def dimensions_for(
    aspect_ratio: str | None,
    resolution_tier: str | None,
    item: PromptItem | None = None,
    *,
    use_model_native: bool = True,
) -> tuple[int, int]:
    """按比例和分辨率档位计算宽高；auto 时按景别映射，短边取 64 倍数。

    ``use_model_native=True``（ComfyUI 通路）时，2k 档走 Qwen-Image-2.1 官方
    像素表 —— 面积恒定 ~4.2MP，是模型训练时见过的尺寸。
    ``use_model_native=False``（OpenRouter 通路）时用通用"长边归一"算法：
    那边跑的是 muse/grok/gpt-image，Qwen 的尺寸表对它们无意义。档位除了
    charvar 的 1k/2k，还收 provider 清单里的枚举写法（512 / 1K / 1.5K / 4K…，
    1K=1024 长边）。这里不做 4K 限档 —— OpenRouter 模型各自声明自己的
    resolution 枚举，能不能传由 charvar.openrouter_image 按清单校验。
    """
    ratio = str(aspect_ratio or "").strip().lower()
    if ratio == "auto":
        ratio = _smart_ratio(item) if item is not None else "3:4"
    if ratio not in tuple(SUPPORTED_ASPECT_RATIOS[1:]):
        raise ValueError(f"aspect_ratio 只支持 {'/'.join(SUPPORTED_ASPECT_RATIOS)}，当前：{aspect_ratio}")
    parsed = parse_aspect_ratio(ratio)
    if parsed is None:
        raise ValueError(f"aspect_ratio 非法：{aspect_ratio}")
    w_ratio, h_ratio = parsed
    tier = (resolution_tier or "1k").strip().lower()
    if use_model_native:
        if tier not in _RESOLUTION_LONG_SIDE:
            raise ValueError(f"resolution 只支持 {'/'.join(_RESOLUTION_LONG_SIDE)}，当前：{resolution_tier}")
        if tier == "2k" and ratio in _QWEN_2K_SIZES:
            return _QWEN_2K_SIZES[ratio]
        long_side = _RESOLUTION_LONG_SIDE[tier]
    else:
        long_side = _generic_long_side(tier)
        if long_side is None:
            raise ValueError(
                f"resolution 非法：{resolution_tier}（OpenRouter 通路支持 1k/2k 及"
                " provider 枚举值，如 512 / 1K / 1.5K / 2K / 4K）"
            )
    short_side = max(64, int(round(long_side * min(w_ratio, h_ratio) / max(w_ratio, h_ratio) / 64.0)) * 64)
    return (long_side, short_side) if w_ratio >= h_ratio else (short_side, long_side)


_PROVIDER_RES_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*([kK])?$")


def _generic_long_side(tier: str) -> int | None:
    """OpenRouter 通路的档位 → 长边：1k/2k 走老表，其他按 provider 写法解析。"""
    if tier in _RESOLUTION_LONG_SIDE:
        return _RESOLUTION_LONG_SIDE[tier]
    match = _PROVIDER_RES_RE.fullmatch(str(tier).strip())
    if match is None:
        return None
    number = float(match.group(1))
    # "512"/"768" 这类纯数字按像素本身算；"1K"/"1.5K"/"4K" 按 1024 倍算
    return max(64, int(round(number * (1024.0 if match.group(2) else 1.0))))


def dimensions_for_item(
    aspect_ratio: str | None,
    resolution_tier: str | None,
    item: PromptItem,
    *,
    use_model_native: bool = True,
) -> tuple[int, int]:
    return dimensions_for(
        aspect_ratio, resolution_tier, item, use_model_native=use_model_native
    )


def _injected_values(
    result: GenerateResult,
    item: PromptItem,
    overrides: dict[str, Any],
) -> dict[str, Any]:
    return {
        "prompt": item.prompt,
        "seed": result.seed,
        "index": item.index,
        "variant_id": item.variant_id,
        "subject": result.subject_id,
        "background": item.background,
        "lighting": item.lighting,
        "caption": item.caption,
        "filename_prefix": filename_prefix(result, item),
        **overrides,
    }


def build_payload(
    workflow: dict[str, Any],
    mapping: dict[str, Any],
    result: GenerateResult,
    item: PromptItem,
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """按 mapping.json 注入字段，返回可直接 POST /prompt 的 payload。

    mapping 条目：
      {"field": "prompt", "node_id": "11", "input_key": "text", "required": true}
      {"field": "seed",   "node_id": "70", "input_key": "seed",
       "mode": "increment"|"fixed", "default": -1, "template": "{seed}+{index}"}
    - mode 只对 seed 生效：increment → result.seed + index；fixed → result.seed；
    - template 存在时优先用模板渲染（变量见 _injected_values）；-1 保留由
      ComfyUI 侧随机（与 shared/comfy_client 语义一致）；
    - field 不在 values 且无 default → None，按 required 决定跳过或报错；跳过时若
      entry 带 on_missing，先完成全部注入再执行清理：remove_node=true 删掉该节点，
      unlink 断开消费者对它的连接（如多参考图槽位未选用时，避免消费者带着
      workflow 内置默认图参与运行）。
    """
    wf = copy.deepcopy(workflow)
    values = _injected_values(result, item, overrides or {})
    skipped: list[dict[str, Any]] = []

    for raw_entry in mapping.get("mappings", []):
        entry: dict[str, Any] = dict(raw_entry) if isinstance(raw_entry, dict) else {}
        field = str(entry.get("field"))
        node_id = str(entry.get("node_id"))
        input_key = str(entry.get("input_key"))
        node = wf.get(node_id)
        if node is None:
            raise ValueError(f"workflow 缺少 mapping 指向的节点：{node_id}（field={field}）")

        template = entry.get("template")
        if template is not None:
            value: Any = render(str(template), values)
        elif field == "seed":
            mode = entry.get("mode")
            if mode == "fixed":
                value = values["seed"]
            elif explicit_default_is_random := (mode is None and "default" in entry and entry["default"] == -1):
                value = -1  # 无 mode 且 default=-1 → 交给 ComfyUI 侧随机
            else:
                value = values["seed"] + values["index"]  # 默认 increment
        else:
            value = values.get(field, entry.get("default"))

        if value is None:
            if entry.get("required"):
                raise ValueError(f"required 字段缺失：{field}（无 default）")
            skipped.append(entry)  # optional 且无值 → 不注入
            continue
        if field == "seed" and value == -1:
            continue  # 交给 ComfyUI 侧随机
        node.setdefault("inputs", {})[input_key] = value

    for entry in skipped:  # 未注入槽位的清理（injection 全部完成后再动图）
        on_missing = entry.get("on_missing") or {}
        if on_missing.get("remove_node"):
            wf.pop(str(entry.get("node_id")), None)
        for link in on_missing.get("unlink") or []:
            consumer = wf.get(str(link.get("node_id")))
            if consumer is not None:
                consumer.setdefault("inputs", {}).pop(str(link.get("input_key")), None)
    return wf


def _output_filenames(history_entry: dict[str, Any], output_nodes: list[str] | None) -> list[dict[str, str]]:
    outputs = history_entry.get("outputs") or {}
    if output_nodes:
        allowed = {str(n) for n in output_nodes}
        outputs = {nid: out for nid, out in outputs.items() if nid in allowed}
    files: list[dict[str, str]] = []
    for _nid, node_output in outputs.items():
        # SaveVideo（视频类输出节点）的 history 输出键与图片节点不同：实测兼容三个键 ——
        # images（图片节点）/ gifs（Video 类输出节点的常用键）/ videos（预留）。谁有货用谁。
        for key in ("images", "gifs", "videos"):
            for item in node_output.get(key, []):
                if isinstance(item, dict):
                    files.append(
                        {
                            "filename": item.get("filename", ""),
                            "subfolder": item.get("subfolder", ""),
                            "type": item.get("type", "output"),
                        }
                    )
    return files


def _httpx_client(**kw: Any) -> httpx.Client:
    # trust_env=False：忽略 shell 的 ALL_PROXY 等环境代理（内网直连，同 shared/comfy_client）
    return httpx.Client(trust_env=False, **kw)


def submit(
    result: GenerateResult,
    workflow: dict[str, Any],
    mapping: dict[str, Any],
    comfy_url: str | None = None,
    overrides: dict[str, Any] | None = None,
    wait: bool = False,
    aspect_ratio: str | None = None,
    resolution: str | None = None,
    on_submitted=None,
    poll_interval: float = 1.5,
) -> list[dict[str, Any]]:
    """逐条入队，返回每条 {index, variant_id, filename_prefix, prompt_id?, ok, error?, files?}。

    - wait=False：只排队（默认，30 条一次性进队列）；
    - wait=True：等待每条执行完成并记录输出文件名（output_nodes 里配置的节点）；
    - 单条失败不中断整批。
    """
    from charvar import paths

    settings_url = paths.comfy_base_url()
    base = (comfy_url or settings_url).rstrip("/")
    client_id = f"charvar-{uuid.uuid4().hex[:8]}"
    submissions: list[dict[str, Any]] = []

    timeout = paths.comfy_timeout()
    with _httpx_client(timeout=httpx.Timeout(timeout, write=60.0)) as client:
        for item in result.items:
            prefix = filename_prefix(result, item)
            submission: dict[str, Any] = {
                "index": item.index,
                "variant_id": item.variant_id,
                "filename_prefix": prefix,
            }
            try:
                item_overrides = dict(overrides or {})
                # 负向词三态：显式值（含空串）生效；None/缺失才继承默认来源。
                # （旧实现 if not get 会把显式空串当作缺失——显式空 = 明确不用负向。）
                if "negative_prompt" not in item_overrides or item_overrides["negative_prompt"] is None:
                    item_overrides["negative_prompt"] = item.meta.get(
                        "negative_prompt",
                        "full body, lower body, hips, waist, shorts, socks, shoes, legs, feet, knees, thighs, floor, ground"
                    ) if item.meta.get("framing") in ("chest", "head") else ""
                effective_ratio = aspect_ratio
                if not effective_ratio:
                    # 预设快照：生成时写入 meta.preferred_aspect_ratio（sticker 1:1、
                    # 动作预设 4:3 等）；未指定比例时按快照注入，旧预设 meta 无此键 → 行为不变。
                    effective_ratio = str((item.meta or {}).get("preferred_aspect_ratio") or "")
                if effective_ratio:
                    # "auto" 由 _smart_ratio 读 meta 快照（无快照才按景别推导）
                    width, height = dimensions_for_item(effective_ratio, resolution, item)
                    item_overrides["width"] = width
                    item_overrides["height"] = height
                payload = {
                    "prompt": build_payload(workflow, mapping, result, item, item_overrides),
                    "client_id": client_id,
                }
                resp = client.post(f"{base}/prompt", json=payload, timeout=15)
                resp.raise_for_status()
                data = resp.json()
                prompt_id = data.get("prompt_id")
                if not prompt_id:
                    raise ValueError(f"ComfyUI 未返回 prompt_id：{data}")
                submission["prompt_id"] = prompt_id
                if on_submitted:
                    on_submitted(item, prompt_id, prefix)
                if wait:
                    files = _poll_entry(client, base, prompt_id, timeout, poll_interval, mapping.get("output_nodes"))
                    submission["files"] = files
                submission["ok"] = True
            except ValueError as exc:
                submission["ok"] = False
                submission["error"] = str(exc)
            except httpx.HTTPError as exc:
                submission["ok"] = False
                submission["error"] = f"{type(exc).__name__}: {exc}"
            submissions.append(submission)
    return submissions


def upload_image(base: str, path: Path, *, remote_name: str | None = None) -> str:
    """上传本地图片到 ComfyUI input 目录（POST /upload/image，multipart）。

    返回 ComfyUI 侧文件名，可直接喂给 LoadImage 类节点的 mapping field（如 image）。
    remote_name 默认取文件名；传入固定名字（如 {subject_id}_{kind}{ext}）可让
    重复上传覆盖而不是堆积。请求走 _httpx_client（trust_env=False，内网直连）。
    """
    if not path.exists():
        raise FileNotFoundError(f"本地图片不存在：{path}")
    name = remote_name or path.name
    with _httpx_client(timeout=httpx.Timeout(30.0, write=60.0)) as client:
        resp = client.post(
            f"{base.rstrip('/')}/upload/image",
            data={"overwrite": "true", "type": "input"},
            files={"image": (name, path.read_bytes())},
            timeout=30,
        )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("name"):
        raise ValueError(f"ComfyUI upload 未返回文件名：{data}")
    return str(data["name"])


def upload_video(base: str, path: Path, *, remote_name: str | None = None) -> str:
    """上传本地视频到 ComfyUI input 目录（POST /upload/image，multipart）。

    ComfyUI 只有一个通用文件上传端点（/upload/image），视频同样从它进 input 目录
    —— LoadVideo 类节点的 file 字段（widget 带 video_upload）吃的就是这个。
    语义与 upload_image 完全一致：remote_name 必须唯一（overwrite=true，同名覆盖
    会让队列里上一轮未执行的 prompt 取到新视频）。
    """
    if not path.exists():
        raise FileNotFoundError(f"本地视频不存在：{path}")
    name = remote_name or path.name
    with _httpx_client(timeout=httpx.Timeout(30.0, write=600.0)) as client:
        resp = client.post(
            f"{base.rstrip('/')}/upload/image",
            data={"overwrite": "true", "type": "input"},
            files={"image": (name, path.read_bytes())},
            timeout=600,
        )
    resp.raise_for_status()
    data = resp.json()
    if not data.get("name"):
        raise ValueError(f"ComfyUI upload 未返回文件名：{data}")
    return str(data["name"])


def _poll_entry(
    client: httpx.Client,
    base: str,
    prompt_id: str,
    timeout: float,
    interval: float,
    output_nodes: list[str] | None,
) -> list[dict[str, str]]:
    """轮询 /history/{prompt_id} 直到完成或超时（对齐 shared/comfy_client）。"""
    url = f"{base}/history/{prompt_id}"
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(url, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            entry = data.get(prompt_id)
            if entry is not None:
                status = entry.get("status") or {}
                for msg_type, msg_data in status.get("messages", []):
                    if msg_type == "execution_error":
                        raise ValueError(f"ComfyUI execution error: {msg_data}")
                if status.get("completed") or "outputs" in entry:
                    return _output_filenames(entry, output_nodes)
        time.sleep(interval)
    raise TimeoutError(f"ComfyUI 任务 {prompt_id} 在 {timeout}s 内未完成")
