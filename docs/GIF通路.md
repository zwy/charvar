# GIF 通路（OpenRouter gpt-image-2.6 动画）

`charvar/adhoc_gif.py`：给一段提示词出**一张动画图**（OpenRouter `gpt-image-2.6-sunburst` /
`-flare` 原生动画输出）。与音乐（`adhoc_music`）/ 语音（`adhoc_tts`）同构的**同步**通路；
CLI/网页/skill 三处同源：`charvar gif openrouter|models` + 顶栏「GIF」页签（`web/static/gif.js`，
后端 `/gifs/*`）。

## API 语义（官方已核实）

- **触发**：仍是生图的 `POST /api/v1/images`，请求体多带 `output_format: "gif"` 即出动画
  （`build_gif_body` 组装；响应结构与生图同型 `data[].b64_json` + `media_type: image/gif`）。
- **帧参数**（API 层全局 schema，模型目录**不声明**逐模型值）：
  - `frame_count`：2–64；缺省 ≈9。各模型自收范围，越界 provider 拒收 →
    `openrouter_image._post_generate` 拒参降级自动兜（`build_gif_body` 也在 2–64 预拦）。
  - `frame_duration_ms`：20–2000；缺省 ≈200。
- **sprite sheet 限制**：帧全画在**一张**图上，像素预算固定（边 ≤3840、总面积 ≤8,294,400、
  比例 ≤3:1）→ **画幅只发 `aspect_ratio` 枚举，绝不发像素 `size`**；帧越多可用画面越小。
  `output_compression` 对 gif 不收（OpenAI 只认 jpeg/webp），`build_gif_body` 不发。
- **计费**：按整张 sprite sheet 计（目录 pricing：input_text $5e-6、input_image $8e-6、
  output_image $3e-05/ token）；实收回写 manifest 的 `result.cost_real`（`usage.cost`）。
- **与 Playground 参数面对齐**（2026-12-10 对齐）：Prompt / Source image（=input_references）/
  Aspect ratio / Quality / **Background**（auto/transparent/opaque；目录声明且非 auto 才发；
  transparent 对 gif 输出可能被 provider 拒 → 降级重试摘掉）/ **Format**（固定 gif）/
  **Images = n**（1-10 张；目录声明 `n` range 才发，>1 按整张 sheet 计费 ×N，全部落盘
  `original/00000{i}.{ext}` + 各自首帧缩略图；`/gifs/{id}/image|thumb` 支持 `?index=`）/
  Frames / Frame duration(ms)。Playground 没有 seed 字段 —— 与 charvar「目录没声明就不发」一致。

## 模型清单（目录真源）

全目录只有 `supported_parameters.output_format.values` 含 `"gif"` 的模型有动画能力。
**机读过滤即清单**（`openrouter_image.list_gif_models`，复用 `list_models()` 的
`data/openrouter/api-response.json` 缓存）——现阶段只有 gpt-image-2.6 太阳系两个
（flare/sunburst），2.5 系不声明。不需要静态表；目录更新时清单自动跟着变，新增动画模型
不用改代码。

## 默认链

- 模型：请求显式 > 设置页「OpenRouter GIF」组（DB `openrouter_gif.model`）>
  env `OP_GIF_MODEL` > **`openai/gpt-image-2.6-flare`**（快档；sunburst 细节更多）。
- 帧参数/画幅/质量：请求显式 > 不发送（`auto` 语义交给 provider）。质量/画幅值须在
  所选模型目录枚举内才发（`model_capabilities`）。
- **seed 现阶段不透传**：gpt-image-2.6 目录声明集不含 seed，按「声明支持才发」的家规
  直接不发（`--seed` 会记 manifest 的 `request`，不进请求体；目录声明后自动生效）。

## 落盘与 manifest

```
data/generated/adhoc_gif/{gif_时间戳_uuid8}/
├── original/000000.gif    ← 动画原图（魔数嗅探定后缀；个别 provider 返静态图也成功，
│   ...                       result.frames_actual 用 PIL 数出真实帧数供前端/CLI 展示）
│                             n>1 时多张：000000/000001/… 各自落盘
├── thumbs/000000.webp     ← 首帧静态 WebP（assets.make_thumb；**动画由原图 <img> 播**），
│   ...                       多张同构 000000/000001/…
├── _ref_cache/            ← 参考图预处理缓存（reference_images 统一规格）
└── manifest.json          ← request{model/帧参数/aspect/background/n/seed/参考图数/
                              staged_ref_ids/request_body} + result（含 cost_real/
                              frames_actual/image_count/gif_paths），失败也留痕
```

不落 runs 表；run_id 正则 `^gif_[A-Za-z0-9_.-]+$` 且自拦 `..`（别退回 assets.safe_run_id）。

## 参考图（i2i 动画化）

- 暂存池五件套独立成 `data/generated/adhoc_gif/_refs/`（照 `adhoc_video` 同款四件套 +
  prune；与图片页 `_refs` / 视频页 `_vrefs` 互不误删），24h mtime 兜底清理挂在
  `POST /gifs/references` 上顺带跑；生成成功自动清（失败保留以便重试）。
- spec 六来源与 /videos 同一套（`api.py` `_gif_reference_spec_paths`：staged_id /
  subject_id+kind / run_id / pose_id / face_id / costume_id，**只认 id 不认路径**）；
  role 在 GIF 通路被忽略（没有锚定句，参考图只当图发），上限 `_MAX_REFERENCES`=4
  （sunburst/flare 目录声明到 16，charvar 参考 spec 体系全线限 4，对齐）。
- 进请求体：`reference_images.prepare_reference`（长边 1536/JPEG q88，缓存 run 的
  `_ref_cache/`）→ `openrouter_image.encode_reference` data URL → `input_references`。
- **GIF 文件不作参考图**（PIL 判格式放行 PNG/JPEG/WEBP，`save_staged_reference` 拒 GIF）。

## 端点（`charvar/api.py`）

字面路径（`/gifs/models`、`/gifs`、`/gifs/references`、`/gifs/reference/{id}`）必须排在
`/gifs/{run_id}/…` 通配**之前**（同 /tts /music 纪律）。

- `GET /gifs/models` — 动画模型目录（supported_aspect_ratios/supported_qualities/
  supported_backgrounds 枚举 + n_range + default_model）
- `POST /gifs/generate` — 同步（等渲染收完），返回 payload + `gif_url`/`thumb_url` +
  `image_urls`/`thumb_urls`（n>1 全量）+ `image_count`
- `GET /gifs` — 最近列表（裸数组 + `X-Total-Count` 翻页；含 image_count）
- `GET /gifs/{run_id}/image` — 动画原图（`?index=` 取第几张；后缀定 media_type，
  正常 `image/gif`）
- `GET /gifs/{run_id}/thumb` — 首帧静态 WebP（列表卡片用）
- `GET /gifs/{run_id}/manifest`、`DELETE /gifs/{run_id}`
- `POST /gifs/references`（UploadFile，prune 顺带）/ `DELETE /gifs/references/{id}` /
  `GET /gifs/reference/{id}`（预览；成功即清，404 正常）

## 前端要点（`web/static/gif.js` + `gif.html`）

- 缩略图是首帧静态 WebP；**点卡片弹层播原图**（`Media.showImageModal` 指向
  `/gifs/{id}/image`，`<img src=.gif>` 浏览器原生循环动画）——别把列表卡片直接指原图
  （多张动画 gif 同时播会卡）。
- 模型切换 → 画幅/质量/背景下拉按目录枚举重填（空 = 不发送）；`fillGifParamEnums`。
  下拉选项带中文说明（如 `transparent（透明/无背景）`）。
- 三处同步注册：`gif.html` + `_PAGE_ROUTES`（`/ui/gif`）+ `nav.js` NAV_PAGES；
  `tests/test_web_pages.py` 的 needle 保证。
- 设置页「OpenRouter GIF」组：`settings.html` card + `settings.js`
  （`patch.openrouter_gif = {model}`，模型下拉来自 `/gifs/models`）。

## CLI（`charvar gif`）

- `charvar gif openrouter --prompt … [--frames|--frame-ms|--aspect-ratio|--background|--images|--quality|--seed|--ref ×] [--timeout 300] [--out] [--json]`
  （`--images` n>1 时多张落盘；`--out` 只落到第一张，全部产物路径看输出或 manifest）
- `charvar gif models [--refresh] [--json]`（列 output_format 含 gif 的模型与 background 枚举）

## 测试

- `tests/test_openrouter_gif.py` — 目录过滤 / build_gif_body（帧参数边界、枚举内外、
  seed 规则）/ sniff GIF 魔数 / MockTransport 生成 / frame 参数拒收降级
- `tests/test_adhoc_gif.py` — run_id 拦截 / validate / 暂存五件套（含 GIF 作参考被拒、
  prune）/ 生成落盘（真动画 GIF、首帧缩略、帧数统计）/ 失败留痕 / seed 提前拦 / 分页
- `tests/test_api_gif.py` — models / generate（含 staged 参考图成功即清）/ 列表 /
  manifest / 删除 / 路由顺序 / settings 回灌
