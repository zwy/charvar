# charvar image / video 命令参考

完整参数说明。日常用 `SKILL.md` 里的速查即可。

## charvar image comfyui

用 ComfyUI 出图。无参考图走文生图 workflow，有参考图自动切图像编辑 workflow
（workflow 名从 charvar「设置」页取，可用 `--workflow` 覆盖）。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 图片提示词 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--ref` | list | — | 参考图路径，可重复，最多 4 张 |
| `--aspect` | str | `3:4` | `1:1` `3:4` `4:5` `16:9` `4:3` `9:16` `2:3` `3:2` `21:9` |
| `--resolution` | str | `1k` | `1k` `2k` |
| `--seed` | int | `0` | 采样种子。0 = 固定复现 |
| `--negative` | str | — | 负向提示词。给空串 `--negative ""` = 明确不要负向词 |
| `--workflow` | str | — | workflows 目录里的名称，或 workflow JSON 路径 |
| `--comfy-url` | str | — | 覆盖 `COMFYUI_HOST`/`COMFYUI_PORT` 组装的地址 |
| `--out` / `-o` | path | — | 另外落一份到这个路径（后缀按你给的写） |
| `--wait` / `--no-wait` | flag | wait | `--no-wait` 只入队并回 prompt_id |
| `--json` | flag | — | 结果以 JSON 输出 |

`--prompt` 与 `--prompt-file` 只能给一个。

参考图按顺序对应提示词里的标签：第 1 张 → `<image1>`，第 2 张 → `<image2>`，依此类推。
走 OpenRouter 时这些标签会被自动换成序数词（"the first reference image"）。

## charvar image openrouter

用 OpenRouter 在线生图。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 图片提示词 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--ref` | list | — | 参考图路径，可重复，最多 4 张 |
| `--aspect` | str | `3:4` | 同上 |
| `--resolution` | str | `1k` | 1k/2k 或模型声明枚举值（512/1K/1.5K/2K/4K…）；空串 = 用设置页/env 的模式默认 |
| `--seed` | int | `0` | 采样种子 |
| `--model` | str | — | 模型 slug（默认按模式取 `OP_IMAGE_T2I_MODEL` / `OP_IMAGE_I2I_MODEL` 或设置页） |
| `--quality` | str | — | 质量档（模型声明支持 quality 才生效；空 = 设置页/env 模式默认） |
| `--background` | str | 空/auto=不发送 | 背景处理 `auto`/`transparent`/`opaque`（模型清单声明 `background` 才生效；`transparent` = 透明无背景，做表情包免抠图） |
| `--output-format` | str | 空=不发送 | 输出格式 `png`/`jpeg`/`webp`/`gif`/`svg`（模型清单枚举内才生效；`transparent` 自动挑 png/webp，显式给 jpeg 提交前拦） |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出 |

API Key 取值顺序：显式参数 > 设置页「OpenRouter 凭据」> `OP_API_KEY` > `OP_IMAGE_API_KEY`（旧名）。**不回退 `LLM_API_KEY`**（LLM 与 OpenRouter 凭据分开）。
画幅走显式像素 `size`（provider 的 `aspect_ratio` 枚举不含 21:9）。

**透明背景（无背景贴纸）**：

```bash
~/.local/bin/charvar image openrouter --prompt "cute sticker of a cat waving, thick outline" --aspect 1:1 --background transparent --out sticker.png
```

- 只有清单声明 `background` 含 `transparent` 的模型能出透明图；`charvar image models --transparent` 查名单。
- 显式要 `transparent` 但模型不支持 → 提交前报错（不静默给不透明图，也不浪费计费提交）。
- provider 拒收 `background`/`output_format` 时自动摘掉重试一次并记进探测缓存（`capabilities.json`）。
- 透明产物的缩略图 / WebP 版保留 alpha；结果与 manifest 记 `background`/`output_format`/`has_alpha`。

## charvar image dreamina

用即梦官方画布 CLI `dreamina-canvas` 出图（每个请求一张新画布，节点工作流）。
前置：本机装好 CLI（`curl -fsSL https://jimeng.jianying.com/canvas-cli/install.sh
| bash`）并完成 `dreamina-canvas auth login`（**授权要在浏览器手动完成**）。

带参考图自动走 `i2i`，不带走 `t2i`；seedream 4.6/4.7/5.x 支持 t2i 兼收参考
（上限更高），超 i2i 上限且 t2i 兼收的模型会自动降档到 t2i。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 图片提示词 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--ref` | list | — | 参考图路径，可重复，最多 4 张 |
| `--aspect` | str | `3:4` | 画幅；合法值按所选模型（多数 8 档、5.0 Pro 9 档、美学 V8.2 15 档） |
| `--resolution` | str | 空 | 按模型目录：`1K`/`2K`/`4K`/`1.5K` 大小写字面值透传；空 = 设置页/env 默认 2K |
| `--model` | str | — | 即梦画布模型 id：`seedream_4.0`–`4.7`、`seedream_5.0_lite/pro`、`seedream_5.5`、`jimeng_smart_image_v1` 等；默认 `seedream_4.7`（旧名 `3.0`–`5.0Pro` 自动映射） |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出 |

**没有 `--seed`**：即梦不暴露 seed，同提示词每次出图都不同；`prompt_id`
存画布运行的 submitId，manifest 里另存 `canvas.project_id`（画布续查键）。

- 提示词硬上限按模型（画布目录）：seedream 4.x=2000、5.x 与智能图片=5000、
  美学 V8.2=1024；超限提交前报错，别浪费积分。
- 活动目录真源 `dreamina-canvas model list --type image`；charvar 静态表在
  `charvar/dreamina_canvas.py` `_IMAGE_MODELS`，CLI 升级后要同步。
- 每张消耗即梦积分（自动过报价→批准闸门，用户点生成即授权扣费）。
- 单张约 10–60 秒；等待总预算默认 300s（`DREAMINA_IMAGE_TIMEOUT` 可调）。

## charvar image models

列 OpenRouter 可用的生图模型（`id<TAB>名称`，有声明时下一行附 `background:` / `output_format:` 枚举）。
加 `--transparent` 只列 `background` 支持 `transparent` 的模型（能做透明背景贴纸的）；
加 `--json` 输出 JSON（含 `backgrounds` / `output_formats` 列表）。
读本地缓存 `data/openrouter/api-response.json`，无缓存时才联网拉。

## charvar video openrouter

用 OpenRouter 出一段视频。**异步作业**：提交成功就按秒计费，所以提交前先想清楚
时长、分辨率和画幅。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 视频提示词 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--first-frame` | path | — | 首帧图（1 张）。图生视频，**主体一致性靠它** |
| `--ref` | list | — | 参考图路径，可重复，最多 4 张（`input_references`） |
| `--video-ref` | list | — | 参考视频路径，可重复，≤2 条 mp4/mov/webm |
| `--audio` | path | — | 音频参考（1 条 mp3/m4a/wav/ogg）。heygen avatar 系对口型：视频时长＝音频时长 |
| `--aspect` | str | `9:16` | 画幅；合法值随所选模型变（heygen：21:9/16:9/4:3/1:1/3:4/9:16） |
| `--duration` | int | 不发送 | 时长秒数；合法值随模型变（heygen 支持 5–15） |
| `--resolution` | str | 不发送 | 分辨率档（480p/768p/2K…）；合法值随模型变 |
| `--seed` | int | `0` | 采样种子（0 = 固定复现） |
| `--model` | str | 设置页/`OP_VIDEO_MODEL`/兜底 `heygen/heygen-video-1` | 模型 slug |
| `--timeout` | float | `900` | 轮询超时秒数；超时作业**仍在跑**（网页可续查） |
| `--poll-interval` | float | `5` | 轮询间隔秒数 |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

**首帧图与参考图不是一回事。**

- `--first-frame` = `frame_images`，**图生视频**。主体一致性能保住，**用单人全身正面照**。
  别用 character_sheet（四视图拼图会出多人）。
- `--ref` = `input_references`（≤4 张），只做风格／内容参考。
- 两者同给时官方语义**首帧优先**。
- `--video-ref` 只有 OpenRouter 侧的 Seedance gen2+ 系认，其它 provider 忽略；即梦侧走全能参考（`charvar video dreamina`，见下）。
- `--audio` = `input_references` 里的 `audio_url`（≤1 条），**只 heygen avatar 系收**
  （如 `heygen/heygen-avatar-6-turbo`：1 段音频 + 1 张参考图/1 段参考视频）。
  avatar 系是音频驱动：时长＝音频时长（别发 `--duration`）、画幅跟随参考素材（`--aspect ""`）、
  prompt 是动作提示；账户 credits 要过它的最大花费预检（真价≈目录价/秒）。

时长／分辨率／画幅**超枚举会在提交前被拒**（不扣费），所以提交前先列一次目录：

```bash
~/.local/bin/charvar video models
~/.local/bin/charvar video models --json     # 原始目录
~/.local/bin/charvar video models --refresh   # 忽略本地缓存重拉
```

输出里每个模型带**时长／分辨率／画幅枚举**和**按秒价目**（`480p $0.0200/s` 这类）。
价目来自 `pricing_skus`，各 provider 键名不同（heygen 美元/秒、grok 美分/秒），
charvar 已统一换算成美元/秒。

## charvar video dreamina

用即梦官方画布 CLI `dreamina-canvas` 出一段视频（每个请求一张新画布）。
前置同 `charvar image dreamina`：CLI 已装 + `dreamina-canvas auth login` 已登录
（`dreamina-canvas auth account` 能返回积分即就绪）。
**没有 `--seed`（即梦视频不暴露 seed）；按即梦积分计费，报价只有上界口径。**

mode 按输入自动分派（charvar 内部处理，调的人不用选）：

| charvar 输入 | mode |
|---|---|
| 只给提示词 | `t2v` |
| `--first-frame`（1 张） | `first_last_frame`（首帧；画幅缺省按首帧推断） |
| `--first-frame` + `--last-frame`（各 1） | `first_last_frame`（首尾成对，引用按 [首, 尾] 顺序） |
| `--ref`（≤4）/ `--video-ref`（≤2） | `m2v`（全能参考） |

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 视频提示词 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--first-frame` | path | — | 首帧图（1 张；与 `--ref`/`--video-ref` 不可同给） |
| `--ref` | list | — | 参考图路径，可重复，≤4 张（m2v 上限图≤9，charvar 收 4） |
| `--video-ref` | list | — | 参考视频路径，可重复，≤2 条 mp4/mov/mpeg/webm |
| `--aspect` | str | `9:16` | 画幅按模型（seedance 系 6 档、happyhorse/wan 9 档）；传空 = 首帧模式按首帧推断 / 其它走 16:9 |
| `--duration` | int | `5` | 时长秒数（2.0 系 4–15s；seedance_2.5 是 4–30s；seedance_pro_fast 5–10s） |
| `--resolution` | str | `720p` | **必填档**、字面值按模型透传（seedance 系小写 `720p`/`1080p`/`4k`、happyhorse/wan 大写 `720P`/`1080P`） |
| `--model` | str | 设置页/`DREAMINA_VIDEO_MODEL`/兜底 `seedance_2.0_fast_vip` | 画布模型 id（`seedance_2.0_*`、`happyhorse_1.1`、`wan_3.0`；旧名自动映射） |
| `--timeout` | float | `900` | 轮询超时秒数；超时作业仍在跑（网页「视频」页可续查，manifest 记 submit_id） |
| `--poll-interval` | float | `5` | 轮询间隔秒数 |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

```bash
~/.local/bin/charvar video dreamina --prompt "the woman performs a smooth dance" --aspect 9:16 --duration 5
~/.local/bin/charvar video models --provider dreamina   # 即梦画布静态枚举表
```

- 默认模型 `seedance_2.0_fast_vip`（720p / 4–15s，最低价档）。全模型 ratio 必填
  ——首帧画幅留空时 charvar 从首帧图挑最接近档。
- m2v 参考上限按模型：2.0 系 图≤9/视频≤3/合计≤12、`seedance_2.5` ≤50 分
  类更宽、`happyhorse_1.1` 只收图 ≤9、`wan_3.0` ≤20；首帧+参考同给提交前拦。
- 枚举表两处同源（`charvar/dreamina_canvas.py` `_VIDEO_MODELS` 与
  `web/static/tables.js`），目录真源 `dreamina-canvas model list --type video`；
  CLI 升级后要同步。
- 首用合规确认（`AigcComplianceConfirmationRequired`）：去即梦网页端用同一
  账号手动跑一次该模型，再重试；charvar 报错里带指引。
- 作业异步：node run 拿 submitId → `operation status` 轮询 → `resource
  download` 收片；manifest.canvas 里存画布 id（refresh/CLI 都靠它续查）。
- 成片落 `data/generated/adhoc_video/{id}/`（与 openrouter 同布局）；扩展名
  按魔数嗅探，CLI 落盘名不信任。
- 画布不自动清理（canvas CLI 无 delete）；堆积多了在即梦网页端手动删。

## charvar upscale comfyui / ffmpeg

给一段**已有的视频**（短边 → 720p/1080p/4k）或一张**已有的图片**（面积档：2K ≈ 4MP / 4K ≈ 8MP）放大。
媒体按输入文件魔数自动判别（mp4/mov/mpeg/webm = 视频；png/jpg/webp = 图片），
`--target` 语义随媒体分线。两条后端：

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `input_path` | 位置参数 | — | 输入视频或图片（按魔数判格式，不信后缀） |
| `--target` | str | 视频 `1080p` / 图片 `2k`（设置页默认） | 视频：`720p`/`1080p`/`4k`（短边 2160）；图片：`2k`/`4k`（面积档 2K≈4MP / 4K≈8MP，16:9 为 2728×1536 / 3864×2176，内置 9 种画幅像素表） |
| `--workflow` | str | 视频 `utility_seedvr2_3b_int8_upscale_video` / 图片 `utility_seedvr2_7b_int8_upscale_image_api`（设置页可覆写） | 仅 comfyui：SeedVR2 workflow 名（data/workflows/ 成对文件） |
| `--seed` | int | 随机 15 位大种子 | 仅 comfyui 图片：显式采样 seed（非负，≤2^53-1）可复现；缺省 `[10^14,10^15)` 随机大种子（如 `286246136164436`） |
| `--timeout` | float | 1800（comfyui） | 轮询超时秒数；超时时作业还在跑，manifest 保留可续查 |
| `--poll-interval` | float | `5` | 轮询间隔秒数（comfyui） |
| `--out` / `-o` | path | — | 另外落一份到这个路径（成品本体仍落 run 目录） |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

**要点：**

- **源已达标（视频短边 ≥ 目标短边 / 图片长边 ≥ 目标长边）→ 原样复制返回，不入队**
  （SeedVR2 是超分模型，缩小/无增益重跑都不该发生）；ffmpeg 同规则。
- comfyui 后端：输入先上传 ComfyUI input 目录（视频 `upload_video` 注入 `file`，
  图片 `upload_image` 注入 `image`），`multiplier`/`filename_prefix`（图片另有 `seed`）
  按 mapping.json 注入（视频 multiplier = 目标短边/源短边；图片 = 目标长边/源长边，
  节点 id 一律来自 mapping）；成品靠轮询 ComfyUI history 收（prompt_id 在 manifest.job.id）。
- ffmpeg 后端：视频 = lanczos + libx264 crf18 重编码，输出宽高取偶；图片 = lanczos
  单帧 PNG 无损（保留 alpha），长边按画幅表落 2K/4K 档目标长边。
- 产物落 `data/generated/adhoc_upscale/{id}/`（视频 run_id `ups_` / 图片 `upi_`；
  original/ 成品 + thumbs/ 海报或 WebP 缩略图 + manifest），网页「放大」页签（视频/图片
  分段切换）同一条通路；settings「放大页默认」组存默认后端、视频/图片档位与 workflow。

## charvar tts openrouter

用 OpenRouter 出一段语音（文本 → 音频）。**同步**：命令块到音频返回为止，
一般几秒到几十秒（文本越长越慢），不像视频是异步作业。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 要朗读的文本 |
| `--prompt-file` | str | — | 文本文件路径；`-` 表示读 stdin |
| `--voice` | str | 枚举第一项 | voice 标识；**枚举非空的模型 voice 实测必填**，空值自动取目录枚举第一项兜底 |
| `--model` | str | 设置页/`OP_TTS_MODEL`/兜底 `heygen/heygen-voice-1-turbo:free` | 模型 slug |
| `--format` | str | 自动 | `mp3`/`pcm`；空 = 自动协商（heygen 只出 pcm、minimax 只出 mp3，给错自动换档重试并记探测缓存） |
| `--timeout` | float | `300` | HTTP 超时秒数 |
| `--out` / `-o` | path | — | 另外落一份到这个路径（音频本体仍落 run 目录） |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

**上限与自动兜底：**

- HeyGen 系（slug 以 `heygen/` 开头）单次 **5000 字符**上限，提交前拦截（码点计）；
  其他模型上限未知，交给 provider（400 原样报）。
- voice 超枚举提交前报错；`~/.local/bin/charvar tts models` 查清单。
- 输出落盘是可播的 wav（裸 PCM 按响应头 `rate/channels` 封装）或 mp3。

## charvar tts models

列 OpenRouter 可用的语音模型、voice 枚举与每百万字符价目（免费档标「免费」）。
参数与 `video models` 一致：`--refresh`（忽略本地缓存重拉）、`--json`（原始目录）。

## charvar music openrouter

用 OpenRouter 出一段音乐/歌曲（Lyria 3；chat/completions 流式音频）。**同步**：
SSE 流收完才返回，整曲可能要几分钟。流派/节奏/乐器/是否人声/歌词都写在提示词里。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 乐曲描述 |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--model` | str | 设置页/`OP_MUSIC_MODEL`/兜底 `google/lyria-3-clip-preview` | 模型 slug（pro 整曲 $0.08、clip 30 秒 $0.04） |
| `--seed` | int | 空=不发送 | 复现用；目录声明 seed 的模型才透传 |
| `--timeout` | float | `600` | HTTP 超时秒数（整曲较慢，默认比语音长） |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

- `~/.local/bin/charvar music models` 查模型清单（output_modalities=audio 目录 + 预估价）。
- **出口走系统代理**（自动跟随；`OP_MUSIC_PROXY` 覆写）：直连被 OpenRouter 按地区
  403（Lyria provider 限制），与其他 OpenRouter 通路的 bypass 代理红线相反。
- 产物按魔数嗅探落盘（Lyria 实测完整 MP3）；裸流（pcm16 等）第一期不支持。
- manifest 记实收费用（流末 `usage.cost`）与预估价（目录 description 一口价）两层。

## charvar music models

列 OpenRouter 声明音频输出的模型与预估价。参数与 `tts models` 一致：
`--refresh`（忽略本地缓存重拉）、`--json`（原始目录）。

## charvar gif openrouter

用 OpenRouter 出一张**动画 GIF**（gpt-image-2.6 系原生动画；`POST /images` 带
`output_format: "gif"`）。**同步**：多帧渲染比单张图慢。帧全画在一张 sprite sheet 上
（固定像素预算：边 ≤3840px、总面积 ≤8.3MP、比例 ≤3:1）—— 画幅只发枚举比例，
请求体从来不发像素 `size`。

| 参数 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `--prompt` | str | — | 动画描述（场景/动作/循环方式） |
| `--prompt-file` | str | — | 提示词文件路径；`-` 表示读 stdin |
| `--model` | str | 设置页/`OP_GIF_MODEL`/兜底 `openai/gpt-image-2.6-flare` | 模型 slug（flare 快档；sunburst 细节更多） |
| `--frames` | int | 空=不发送 | 动画帧数（2-64；provider 默认 ≈9） |
| `--frame-ms` | int | 空=不发送 | 帧展示时长毫秒（20-2000；默认 ≈200） |
| `--aspect-ratio` | str | 空=不发送 | 画幅比例（值须在模型枚举内；空 = provider 按 sheet 自动适配） |
| `--background` | str | 空/auto=不发送 | 背景处理（auto/transparent/opaque；transparent 对 gif 可能被拒自动降级） |
| `--images` | int | 空=1 张 | 一次出几张（1-10；>1 按整张 sheet 计费×N，全部落盘，`--out` 只落第一张） |
| `--quality` | str | 空=不发送 | 质量档（目录声明才发送） |
| `--seed` | int | 空=不发送 | **现阶段不透传**（gpt-image-2.6 目录声明集不含 seed，声明后自动生效） |
| `--reference` / `-r` | path | — | 参考图路径，可重复，≤4 张（i2i：把已有图动画化；参考图只当图发） |
| `--timeout` | float | `300` | HTTP 超时秒数 |
| `--out` / `-o` | path | — | 另外落一份到这个路径 |
| `--json` | flag | — | 结果以 JSON 输出到终端 |

- `~/.local/bin/charvar gif models` 查模型清单（目录 `output_format` 枚举含 gif 的
  机读过滤；现阶段只有 flare / sunburst）。参数：`--refresh`、`--json`。
- 帧越多可用画面越小、按整张 sheet 计费（manifest 记实收 `usage.cost` 与实际帧数）。
- 提示词为空 / seed 非整数 / 帧参数越界都在提交前拦截（不浪费计费提交）。

## charvar gif models

列 OpenRouter 声明 GIF 输出的模型（`output_format` 枚举含 gif）与各自动画参数
（含 `output_format` 与 `background` 枚举 —— gpt-image-2.6 两个模型都声明
`auto/transparent/opaque`）。
参数：`--refresh`（忽略本地缓存重拉）、`--json`（原始目录）。

## charvar costume convert〈服装图 + 提示词 → 幽灵/平铺/人台制图提示词〉

把已有的服装图及其文生图提示词转化成目标展示形态的**制图提示词**（`ref_prompt` 口径，英文单段
t2i prompt）。**只输出提示词**，不出图、不落 DB、不落 runs 表 —— 默认 stdout 只放提示词本身
（可管道接 `charvar image`），说明/警告写 stderr。实现：`charvar/costume_convert.py`。

```bash
~/.local/bin/charvar costume convert outfit_prompt.txt --display ghost --image outfit.jpg
~/.local/bin/charvar costume convert card.json --display flat_lay --image outfit.jpg --out ref.txt
cat prompt.txt | ~/.local/bin/charvar costume convert - --display ghost --image outfit.jpg --json
```

| 参数 | 说明 |
|---|---|
| `<来源文件>` | 纯文本提示词 / `extract --image` 的卡片 JSON（raw+keypoints 一起给 LLM）/ `costume prompt-text` 原文；缺省或 `-` 读 stdin |
| `--display` | **必填**：`ghost` 幽灵（隐形模特）/ `flat_lay` 平铺俯拍 / `mannequin` 假人台 |
| `--image` | 服装原图，**必填**，可重复 ≤4：原图是视觉事实；需视觉模型，必要时 `--model` 指定 |
| `--model` | LLM 模型覆盖（视觉模型） |
| `--out` / `--json` | 写提示词到文件；`--json` 输出 `{prompt, display, warnings, image_used, image_count}` |

- 原图是视觉事实（件数/款式/配色/材质/图案/配件/开合状态），文字提示词补充细节，冲突以原图为准；
  只保留服装与配件，不增删件、不发明配件；画风/质感跟随原图（实拍→写实商品摄影，动漫→动漫插画），
  不写滤镜/CCD/低画质等词；输出英文单段。
- `flat_lay`：头锚 `Flat lay clothing product photography, top-down view, on a pure white background:`
  + 逐件清单（鞋袜量词锚 `a pair of …`/`exactly two stockings`）+ 平铺规则 + 方向 + 光影 +
  边界 `No people, no mannequin, no hangers, no text.` + 长度锚。
- `ghost`：头锚 `Ghost mannequin product photography, front view, on a pure white background:` +
  整套服装/配饰清单 + 立体形态悬空陈列 + 完整入镜居中 + 纯白无缝背景/柔和影棚光 + 边界
  `No person, no head, no face, no skin, no body, no mannequin, no hangers, no text, no watermark.`
- `mannequin`：`Apparel design illustration of … Shown worn on a headless, faceless mannequin torso …`
  （与自建人台库 ref_prompt 写法一致）。
- 校验：剥围栏/前缀、砍 Negative Prompt 段、长度 40–4000；出现 `<imageN>`/`参考图`/`原图` 判不合格；
  软告警：含中文、滤镜画质词、偏长、缺头锚/边界句、flat_lay 残留 `wearing`。
- 产物可 `charvar costume ref-prompt <ref> --set "$(...)"` 入库后 `charvar costume regen <ref>` 出图；
  细则见仓库 `docs/服饰库.md`「制图提示词转化」。

## charvar extract〈帖子原文 / 图片 → 提示词卡片〉

用 LLM 从一段帖子原文（X 等社交帖，混着闲聊 / hashtag / 发布说明）里提取可复用的
生成提示词，**或（`--image`）从没有提示词的图片（1~4 张，同一对象多角度）反推提示词**，出同一套结构化卡片 JSON。
**不落 DB、不落 runs 表** —— stdout 打印，归档由调用方自己重定向。

```bash
~/.local/bin/charvar extract post.txt                       # 帖子原文 → 卡片
~/.local/bin/charvar extract --image picture.jpg            # 图片无提示词 → 反推卡片
~/.local/bin/charvar extract --image front.jpg --image back.jpg  # 多张(≤4)同一对象多角度/细节 → 合并成一条提示词
~/.local/bin/charvar extract --image picture.jpg --lang zh  # raw_prompt 写中文（缺省英文）
~/.local/bin/charvar extract --image picture.jpg --model <视觉模型>  # 当前 LLM 不支持视觉时指定
```

| 参数 | 类型 | 说明 |
|---|---|---|
| `<text_file>` | path | 帖子原文纯文本文件（.txt/.md/任意文本）；缺省或 `-` 读 stdin；**与 `--image` 二选一** |
| `--image` | path（可重复） | 图片反推模式：给没有原始提示词的图片 → 反推同结构卡片（需**视觉模型**，当前模型不支持视觉时用 `--model` 换）。可重复传 **≤4 张**，约定为同一对象的不同角度/局部细节：把所有图可见的细节合并成一条完整描述（重复细节只写一次、各图独有细节都写进去），不逐张描述、不写拼图布局、不把张数写进提示词。图片统一走 `reference_images` 预处理（长边 1024 / JPEG q85）以 data URL 送 LLM |
| `--lang` | enum(`en` 缺省 / `zh`) | 仅图片模式：`raw_prompt` 语言（`en` 英文提示词 / `zh` 中文自然句）；`keypoints_prompt` 恒为中文 |
| `--model` | str | LLM 模型覆盖（`--image` 需要视觉模型时指定） |
| `--signature` | enum(`remove` 缺省 / `replace` / `keep`) | 仅文本模式：原文提示词里的签名/落款/水印标注处理，raw_prompt 与 keypoints_prompt 同受控：`remove` = 删掉整段签名要求并原地改写成「画面中不要出现任何文字、水印或标志」（作者名一并删）；`replace` = 签名文本统一换成 `JingWei_AI`（保留位置描述与该段其余措辞）；`keep` = 原样保留（本通路 raw_prompt「一字不改」的逐字规则只在此模式下完整成立——replace/remove 是唯一允许偏差）。原文没有签名标注时保持原样，不主动加签名。图片模式不适用（反推时本身就不复刻签名水印） |

输出（pretty JSON，5 字段，两模式相同）：

| 字段 | 说明 |
|---|---|
| `title` | 中文标题 ≤20 字（超长截断，不整单失败） |
| `tags` | civitai 式标签 1–10 个（去 `#`、去重）；图片模式不臆测生成模型，不加模型名 tag |
| `kind` | `image` / `video` / `other`（enum 之外的值收编 `other`）；**图片模式恒为 `image`** |
| `raw_prompt` | 文本模式 = 原文提示词**原样提取**（保留原文语言与换行，一字不改）；图片模式 = **新写**的完整可复用提示词（按画面内容反推：主体/服装/动作/场景/机位/光影/色彩/质感/画风；不提及原图/参考图；不写 Negative Prompt 段；语言由 `--lang` 决定，建议 150–350 英文词 / 250–600 汉字） |
| `keypoints_prompt` | 全中文结构化分段，每行「标签：内容」，标签顺序固定 —— 图片：主题→主体→服装→动作→场景→光影→构图→质感→风格；视频把「构图」换「镜头」；不适用的段整行省略 |

- 文本模式原文里没有提示词（raw_prompt 为空 / keypoints 为空 / 标题为空）→ 报错退出（exit 1）。
- 图片模式：反推结果不合格（空字段）、图片不存在 / 无法读取、同时给了原文文件和 `--image`、`--lang` 非法、`--image` 超过 4 张 → exit 1。
- 输出卡片可直接喂给下游（如 `charvar subject sheet card.json`）。
- LLM 默认链与其余环节同：设置页 > env（`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL`）。
- 细则见仓库 `docs/提示词提取.md`。

## charvar classify〈帖子/提示词 → 结构化分类〉

给一条帖子（原文 + 已提取的提示词 + 代码线索）出结构化分类 JSON。**不落 DB、不落 runs 表** ——
stdout 打印，落库由调用方负责（当前调用方：hot-engine `x-post/tools/classify_post.py` → `post_analysis` 表）。

| 参数 | 类型 | 说明 |
|---|---|---|
| `<payload_file>` | path | JSON 对象：`text` 帖原文（≤6000 字符）/ `raw_prompt`（≤8000）/ `keypoints_prompt`（≤5000）/ `hints` 代码预抽线索（任意对象）。缺省或 `-` 读 stdin。超长截断并追加「…（已截断）」 |

输入为空 / 非 JSON / 非对象 / LLM 失败 → exit 1。

输出（pretty JSON）：

| 字段 | 取值 / 说明 |
|---|---|
| `post_type` | `prompt` / `showcase` / `chatter` / `promo` / `other` |
| `prompt_count` | 独立提示词条数 0–20；非 `prompt` 帖恒 0，`prompt` 帖 ≥1 |
| `prompts` | 仅 `prompt_count > 1` 时非空（每条的原文，≤20 条 × 20000 字符，去重） |
| `model` | `gpt-image` / `grok` / `muse` / `nano-banana` / `gemini` / `midjourney` / `flux` / `sd` / `dreamina` / `kling` / `veo` / `sora` / `other` / `unknown` —— **只认正文明确提及**，没提 = `unknown` |
| `model_evidence` | 模型依据的原文片段（≤300 字） |
| `prompt_language` | `zh` / `en` / `ja` / `mixed` / `none`（非 `prompt` 帖恒 `none`） |
| `subject` | `person_portrait` / `person_fashion` / `landscape` / `cityscape` / `architecture` / `interior_scene` / `character_sheet` / `still_life_product` / `food` / `illustration_character` / `fantasy_concept` / `abstract_other` |
| `style` | `photoreal` / `film_photo` / `illustration` / `anime` / `3d_render` / `painterly` / `graphic_design` / `other` |
| `layout` / `view_count` | `single` / `grid` / `character_sheet` / `before_after` / `collage`；`view_count` 是设定图视图数（≤12），非 `character_sheet` 恒 0 |
| `has_person` / `person_count` | `person_count` ∈ `0` / `1` / `2+`，与 `has_person` 恒一致 |
| `needs_reference` | 提示词必须配参考图才能用（图生图 / 换装 / 保持角色 / `<<<image_1>>>` 等） |
| `ratio_orientation` | `vertical` / `horizontal` / `square` / `none` |
| `facets` | 固定 10 键（主体/服装/场景/光影/构图/镜头/色彩/质感/风格/道具），每维 ≤6 个 ≤10 字短词，剔除模型名 |
| `confidence` / `notes` | 0–1 把握度（NaN → 0）/ 一句依据或疑点（≤300 字） |

- 输出已经 `validate_classify` 确定性清洗：枚举越界落兜底（`other`/`unknown`/`abstract_other`/`single`/`none`）、
  字符串布尔（`"false"`）正确识别、`prompt_count` 与 `prompts` 对齐（声称多条却没给原文 → 降回 1）、
  非 `prompt` 帖条数/语言归零、`person_count` 与 `has_person` 互推一致。
- 别名归一：GPT / ChatGPT / DALL·E → `gpt-image`；Nano Banana → `nano-banana`；
  Grok Imagine → `grok`；即梦 / Seedance → `dreamina`；可灵 → `kling`。
- LLM 默认链同 extract（设置页 > env）。规则/字段/下游画幅推荐细则见仓库 `docs/帖子分类.md`。

## 产物落盘（生图）

不给 `--out` 时：

```
data/generated/adhoc/{时间戳}_{短id}/
├── original/000000.png    ← 产物
├── thumbs/000000.webp     ← 缩略图
├── _ref_cache/            ← 参考图预处理缓存（长边 1536 / JPEG q88）
└── manifest.json          ← 完整请求与结果，便于复现
```

图片 **不落 runs 表** —— 不进生成历史、不进图片墙。

## 产物落盘（视频）

不给 `--out` 时：

```
data/generated/adhoc_video/{id}/
├── original/000000.mp4    ← 成片
├── thumbs/000000.jpg      ← 海报帧
└── manifest.json          ← 完整请求 + 作业 id，便于复现与续查
```

视频同样**不落 runs 表**。暂存参考图在 `_refs/`，参考视频在 `_vrefs/`。

## 产物落盘（语音）

不给 `--out` 时：

```
data/generated/adhoc_tts/{id}/
├── original/000000.wav    ← 音频（裸 PCM 已封装；mp3 模型落 000000.mp3）
└── manifest.json          ← 完整请求 + X-Generation-Id，失败也留痕
```

语音同样**不落 runs 表**；没有 thumbs（音频没有海报帧）。

## 产物落盘（音乐）

不给 `--out` 时：

```
data/generated/adhoc_music/{id}/
├── original/000000.mp3    ← 音频（Lyria 完整 MP3；按魔数嗅探定后缀）
└── manifest.json          ← 完整请求 + 实收费用（usage.cost），失败也留痕
```

音乐同样**不落 runs 表**，没有 thumbs。

## 产物落盘（GIF）

不给 `--out` 时：

```
data/generated/adhoc_gif/{id}/
├── original/000000.gif    ← 动画原图（个别 provider 静态图按魔数嗅探定后缀）
├── thumbs/000000.webp     ← 首帧静态缩略图（动画由原图 <img> 播）
├── _ref_cache/            ← 参考图预处理缓存（长边 1536 / JPEG q88）
└── manifest.json          ← 完整请求 + 实收费用（usage.cost）+ 实际帧数，失败也留痕
```

GIF 同样**不落 runs 表**；暂存参考图在 `_refs/`。

## JSON 输出格式

```json
{
  "image_path": "/abs/path/out.png",
  "thumb_path": "/abs/path/out.webp",
  "provider": "comfyui",
  "manifest_path": "/abs/path/manifest.json",
  "width": 1024,
  "height": 1024,
  "seed": 0,
  "model": null,
  "prompt_id": "abc-123",
  "cost": null,
  "duration_ms": 21345,
  "status": "ready"
}
```

`--no-wait` 时 `status` 是 `queued`、`image_path` 为空、`prompt_id` 有值。

## 确定性

同提示词 + 同 seed → 同样的画面。ComfyUI 出的 PNG 嵌了当次的 workflow 元数据，
所以**文件 md5 每次不同，但像素完全一致**。要判断是不是同一张图，比像素而不是比 md5。

## 相关环境变量

| 变量 | 用途 |
|---|---|
| `COMFYUI_HOST` / `COMFYUI_PORT` | ComfyUI 地址（默认 `127.0.0.1:8188`） |
| `COMFYUI_WORKFLOWS_DIR` | workflow + mapping 成对文件目录（默认 `data/workflows`） |
| `OP_API_KEY` / `OP_BASE_URL` | OpenRouter 凭据（生图/视频/语音/音乐/GIF 共用一套；旧名 `OP_IMAGE_API_KEY`；不回退 `LLM_API_KEY`） |
| `OP_IMAGE_T2I_MODEL` | 文生图默认模型（默认 `meta/muse-image`） |
| `OP_IMAGE_T2I_RESOLUTION` / `OP_IMAGE_T2I_QUALITY` | 文生图分辨率/质量默认（模型声明枚举时才发送） |
| `OP_IMAGE_I2I_MODEL` / `OP_IMAGE_I2I_RESOLUTION` / `OP_IMAGE_I2I_QUALITY` | 图片编辑（带参考图）默认模型 / 分辨率 / 质量 |
| `OP_VIDEO_MODEL` | 视频默认模型（默认 `heygen/heygen-video-1`；设置页 DB 值优先） |
| `OP_VIDEO_TIMEOUT` | 视频单次提交轮询超时秒数 |
| `OP_TTS_MODEL` | 语音默认模型（默认免费档 `heygen/heygen-voice-1-turbo:free`；设置页 DB 值优先） |
| `OP_TTS_TIMEOUT` | 语音单次合成 HTTP 超时秒数（默认 300） |
| `OP_MUSIC_MODEL` | 音乐默认模型（默认 `google/lyria-3-clip-preview`；设置页 DB 值优先） |
| `OP_MUSIC_TIMEOUT` | 音乐单次生成 HTTP 超时秒数（默认 600，整曲较慢） |
| `DREAMINA_IMAGE_MODEL` | 即梦 model_version 默认（默认 5.0） |
| `DREAMINA_IMAGE_RESOLUTION` | 即梦分辨率档默认（2K/4K，默认 2K；小写大写都收） |
| `DREAMINA_IMAGE_TIMEOUT` | 即梦单次生图总等待预算秒数（默认 300） |
| `DREAMINA_POLL` | 即梦提交后 CLI 内首轮等待秒数（默认 60） |
| `DREAMINA_CLI` | 覆盖 dreamina 可执行文件路径（默认 PATH 或 `~/.local/bin/dreamina`） |
| `CHARVAR_DATA_DIR` | 数据目录（默认仓库 `data/`） |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | LLM 文本/视觉通路（改写、derive/verify、extract、classify 等；也可在网页设置页配置；与 OpenRouter 凭据分开，互不回退） |

## charvar subject add〈YAML 档案 → 入库（档案＋模板）〉

把仓库里的主体档案导入 DB。**档案与通用提示词模板是两张表**（`subjects` / `subject_templates`），
本命令两张都写：

```bash
~/.local/bin/charvar subject add presets/subjects/<slug>.yaml --overwrite
# 模板来源：--template <路径>，缺省自动取档案同目录的同名 <slug>.md
# 找不到模板 → 告警，只导档案（DB 里原有模板保持不变，可能已过期）
# 档案头里的 sha256 指纹与模板实际内容不符 → 告警（溯源链断了）
# --images <目录>：同时把交付包里的槽位图装进运行时（落盘 + 缩略图 + 建槽位行）
# --json：{"subject_id","name","template_path","template_chars","template_updated","fingerprint_mismatch","images"}
```

同 id 已存在要 `--overwrite`，否则报错退出 1。

**DB 是运行时真源**：只改 `presets/subjects/` 下的文件而不跑这条命令，网页与出图仍读 DB 旧档案。

## charvar subject image import〈交付包槽位图 → 运行时〉

把交付包目录（`final/<id>/`）里的槽位图装进 `data/subjects/<id>/`：

```bash
~/.local/bin/charvar subject image import <目录> --subject <id>
# 目录导入缺省用目录名当主体 id（final/<id>/ → <id>）
# 单文件：--kind <kind> 指定槽位（character_sheet / headshot / portrait / front / side / behind）
# --json：{"subject_id","imported":[{"kind","source_file","file_path","thumb"}],"skipped":[...]}
```

- 按文件名认槽位，落盘 `data/subjects/<id>/<kind>.{ext}` + 生成 `thumbs/<kind>.webp` + 写
  `subject_images` 行（status=ready、source=uploaded）。
- 非槽位图（如模板 `.md`）跳过，在结果里列出。
- 装的是**同一张图**时保留原来的 `source`/`provider`/`prompt_id`；换成不同的图才回到
  `source=uploaded`、`provider` 清空。
- 手动拷 PNG 进 `data/subjects/<id>/` **不会建槽位行**（网页仍显示空槽）；缩略图缺失会在
  读取时自动补，但槽位行只能由本命令或网页上传产生。

## charvar subject prompt〈起草 6 槽位图片提示词〉

网页「主体档案图片 · AI 起草」的同一条链路（网页即时落库，CLI 缺省不落库）。
LLM 一次起草一个槽位的图片提示词：character_sheet / headshot / portrait / front / side / behind。
**没有主体档案、没有模板也能用** —— `--material` 给一段自定义参考资料
（角色描述、character_sheet 的文生图提示词、任何资料）：

```bash
# 单槽：stdout 只放提示词本身，可管道接 charvar image
~/.local/bin/charvar subject prompt front --material "一位银发巫女少女……"
# 6 槽全起草（6 次独立 LLM 调用）
~/.local/bin/charvar subject prompt --all --material-file 资料.md --json
```

| 参数 | 说明 |
|---|---|
| `<kind>` / `--all` | 槽位 6 选 1 或全拿；都缺报错，两者同给报错 |
| `--material` / `--material-file` | 自定义参考资料；`--material-file -` 读 stdin；两者二选一 |
| `--subject` | 可选：YAML 路径或已入库 id（给了在 LLM 输入里拼【角色档案】块，锁项加权） |
| `--template` | 可选：模板 .md；缺省链：显式 > 档案同目录同名 `<id>.md` > DB 模板 |
| `--lang` | 缺省 `any` = 不写语言规定（输出跟随材料语言）；`en` 强制英文（SD 类老模型）/ `zh` 强制中文 |
| `--requirement` | 可选，可重复（多条按换行拼接，上限 2000 字符）：**用户补充要求**，最高优先级；如「不穿鞋」「摘掉墨镜」「加一顶草帽」。涉及本槽位不展示的部位（headshot/portrait 的鞋、portrait 的服装与锁骨以下）时该槽位自动忽略 |
| `--apply` | 起草完写回 DB 槽位草稿（只写 prompt 不动状态机）。**需主体已入库；缺省不碰 DB** |
| `--out` / `--json` | 单槽=写文件；`--all` 时 `--out` 要目录（落 `<kind>.txt`）。`--json` 下 stdout 只有 JSON |

- `--json` 字段：单槽 `{"kind","prompt","db_saved","language","subject_id"(有 subject 时),"requirement"(有要求时)}`；
  `--all` 为 `{"language","items":[{...},...],"subject_id"(同上),"requirement"(同上)}`。材料三选至少一项
  （material / subject / template），全缺报错。
- 依赖 LLM 配置（同 `subject derive`，见「相关环境变量」的 `LLM_*` 行）。
- **4 个编辑槽是编辑指令**：草稿里的 `<image1>` 指设定图参考图，生成时必须带，否则标签悬空：
  `prompt front ... | charvar image comfyui --prompt-file - --ref <设定图.png> --out front.png`。
- **槽位起草规则**（system prompt 共享段 + 每槽位取景范围）：
  - 共享：画风固定（编辑槽以 `<image1>` 为准，character_sheet 以资料/模板为准；写一句明确画风句、不混搭漂移）；
    去掉滤镜/CCD/Lomo/HDR/美颜/低画质/压缩/噪点/模糊/调色等后期画质词；服装正常完整穿好（去掉滑落/半脱/
    抱在手里/撩起等）；人设配饰在**取景范围内**一律保留（墨镜/头盔/帽子/耳饰/项链等）；编辑槽服饰鞋袜配饰照搬
    `<image1>`（赤足/泳装/内衣保持原样，不补鞋袜不加外搭）；character_sheet 需补全时按场景补（泳装/内衣/睡衣/
    赤足不补鞋袜），不改变服装类别与暴露度。
  - 每槽位只写看得见的内容：headshot 只写腰部以上（不写裙/裤/袜/鞋/腿、不补全下半身）；portrait 只写锁骨以上
    面部与发色（不写服装/衣领/肩带/胸部/项链颈饰，也不写帽子/头巾/围巾）；behind 只写背面可见项（后脑、后背、
    服装背面、鞋跟），不写表情与正面五官/胸前细节、不回头；side 只写侧面可见项（远侧被遮部位自然隐藏、不镜像）；
    front 写完整全身；character_sheet 左侧半身像只到腰部、下装鞋袜只在右侧全身视图呈现。
- **即梦长度**：草稿常超 text2image 1592 / image2image 1992 字符，推即梦先压缩过线。

## charvar subject sheet〈kp/raw → 四/六视图设定图提示词〉

把一段带场景的成图提示词（x-post 的 `keypoints_prompt` / `raw_prompt` / `charvar extract`
的卡片 JSON）改写成一张**主体角色设定图（默认四视图，`--views 6` 六视图）**文生图提示词。**只出提示词，不出图**，
不落 DB：默认 stdout 只输出提示词本身，编辑说明（补全/去掉/待确认/警告）写 stderr：

```bash
~/.local/bin/charvar subject sheet kp.txt
~/.local/bin/charvar subject sheet card.json --json
~/.local/bin/charvar subject sheet kp.txt --image orig.jpg --subject <id|yaml> --model <视觉模型>
~/.local/bin/charvar subject sheet kp.txt --requirement "加一顶草帽" --requirement "不穿鞋"
```

| 参数 | 说明 |
|---|---|
| `<来源文件>` | `.txt`/`.md`/卡片 `.json`；缺省或 `-` 读 stdin（自动识别卡片 JSON） |
| `--image` | 原图路径，可重复，≤4：只垫给多模态 LLM 读角色外观，不进最终提示词；当前模型不支持视觉时用 `--model` 换 |
| `--views` | 视图数：`4`（默认：左放大正面半身像 + 右正/侧/背三全身）/ `6`（两行三列六格：上排正/侧/背三全身 + 下排正/侧/背三半身像，纯白/浅灰背景（与四视图一致）；**出图建议 `--aspect 4:3`**，四视图用 16:9） |
| `--lang` | `zh` / `en` / `any`（缺省，跟随原提示词语言） |
| `--subject` | 可选：主体档案 YAML 路径或已入库 id（人设约束，补全与冲突时以档案为准） |
| `--requirement` | 可选，可重复（多条按换行拼接，上限 2000 字符）：**用户补充要求**，最高优先级；可写加道具 / 换衣服 / 改鞋或不穿鞋 / 摘墨镜 / 改画风等，冲突时以它为准并记入 `assumptions` |
| `--model` | LLM 模型覆盖（垫图需视觉模型） |
| `--out` / `--json` | 写提示词到文件；`--json` 输出 `prompt/filled/removed/assumptions/warnings/requirement/views/language/image_used` |

- **优先级**：用户补充要求 > 角色档案 > 原图 > 原提示词；冲突按此链执行并记入 `assumptions`。
- LLM 编辑任务：保留身份/服装/配饰/画风事实——**人设相关的配饰与装备（墨镜、头盔等）一律保留**；
  **服装须正常完整穿好**（不允许滑落/半脱/抱在手里/撩起等）；去掉场景/摆拍动作/手持道具/镜头构图/
  氛围光影/签名水印/滤镜 CCD 低画质等后期画质词；**画风按优先级锁定**、成稿带明确画风句、不混搭不漂移；
  按已有设定协调补全半身提示词缺的下装袜鞋等：**不改变原服装类别/风格/暴露度**，鞋袜按场景补
  （泳装/内衣/睡衣/赤足设定 → 赤足不补鞋袜；其他正常补全套同风格鞋袜）；没把握的进 `assumptions`；
  套四视图或六视图版式。`filled` 每条须带 `basis`。
- 六视图：`--views 6`，成稿写「两行三列共 6 个描绘」、禁用「六视图/六个视图」措辞；
- 确定性校验：去代码围栏与误加的 Negative Prompt 段；长度 60–4000 字符（建议 450–900 汉字 /
  300–550 英文词）；成稿出现 `<imageN>` / 参考图 判不合格（纯文生图）。软告警：版式关键词缺失 /
  > 3200 字符偏长 / 语言不符 / 成稿出现滤镜、CCD、低画质等拍摄后期画质词 / `filled` 缺 `basis` /
  给了 `--requirement` 但 filled/removed/assumptions 全空。
- 依赖 LLM 配置（同 `subject derive`，见「相关环境变量」的 `LLM_*` 行）；细则见仓库
  `docs/角色设定图提示词.md`。

## charvar subject derive〈MD 模板 → 档案〉

手里只有「角色全场景通用提示词模板」.md 时，用它派生主体档案 YAML
（LLM 抽取 + 引用核对 + 独立审计；锁定项必须能回指模板原文，防编造）：

```bash
~/.local/bin/charvar subject derive template.md --id yoga_teacher --json
# 默认只写 presets/subjects/<id>.yaml（带出处注释头），不碰 DB；
# 加 --apply 才入库（**档案与模板全文两张表都写**）；同 id 已存在要 --overwrite；多版本模板要 --version <关键词>。
```

- `--lang`：`zh`（默认，模板原文摘录，防幻觉核对最强）/ `en`（翻译成英文）。
- 输出报告含质量警告与审计问题单；`--json` 的字段：profile / draft_rounds / verify_pass / citation_* 等。

## charvar subject verify〈档案 ↔ 模板审计〉

### 对已入库的主体

```bash
~/.local/bin/charvar subject verify <id> --json
```

读 DB 里已入库档案 + 它的模板（网页「主体档案」上传的），检查漏抽（omission）、
与模板矛盾、把背景布光写成锁定。exit 0 = 通过，exit 1 = 有问题单。

## charvar subject export〈DB 快照 → 仓库〉

对已入库的主体（含只在 DB 里建过、仓库没有 YAML 的），把档案回写仓库做备份：

```bash
~/.local/bin/charvar subject export <id>            # → presets/subjects/<id>.yaml + <id>.md（模板逐字）
```

目标文件已存在要 `--overwrite`；没有模板时只导出 YAML 并警告。DB 是运行时真源，
新建/网建档案后记得 export，否则清库即失。

## charvar prompt apply-standard〈按标准改写提示词〉

把一段中文结构化提示词（x-post 的 kp）按「标准库」里的 1~N 条标准改写，可同时改多个维度（如胸部 L3 + 臀部 L5），也可只改一条。

```bash
~/.local/bin/charvar prompt apply-standard payload.json
cat payload.json | ~/.local/bin/charvar prompt apply-standard   # stdin
~/.local/bin/charvar prompt apply-standard payload.json --model <LLM 模型>
```

payload（JSON 对象）：

- `prompt`：原提示词全文（非空，≤8000 字）。
- `standards`：非空数组，每条 `{code, dimension, level, scope, title, template, instruction, negative}`。
  - `dimension`：维度中文名（如 胸部 / 臀部 / 肤色）；**同一维度只能出现一次**；
  - `template`：统一写法正文（L0 不写时可空，但 `instruction` 需说明怎么删）；
  - `instruction` / `negative`：该标准的改写要求与排除写法。
- `requirement`：可选补充要求（如「罩杯改成 I」）。
- `target_model`：可选目标生图模型（仅作上下文）。

规则：只改写 standards 列出的维度，其余段落/维度逐字保留；原文已有该维度按 template 替换，原文没有则补进最合适段落（通常主体段）；template 为空 + instruction 要求删除时删掉所有该维度描述。输出 JSON：

```json
{"prompt": "改写后的提示词全文", "summary": "一句话总结", "changes": [{"dimension": "胸部", "level": "L3", "action": "替换", "detail": "……"}]}
```

校验：`prompt` 非空 20–12000 字、去掉代码围栏/外层引号；`changes` 固定按传入标准顺序、每条标准一条
（缺失按标准补齐、同维度重复取先到、未知维度丢弃；缺 `level` 取标准值、缺 `action` 记 `改写`）；
LLM 请求 strict `json_schema`（不支持自动降级 `json_object`）。不落 DB、无副作用；调用方是 hot-engine
`x-post/tools/standard_apply.py`（新版提示词存成手动条目 `mn_<id>` + `standard_tests` 测试记录）。

## charvar polish〈参考图编辑指令润色〉

把一条「底图 + 参考图」的编辑出图指令（x-post MIX 的模板/手写指令）润色得更清楚、更可执行。

```bash
~/.local/bin/charvar polish payload.json
cat payload.json | ~/.local/bin/charvar polish   # stdin
~/.local/bin/charvar polish payload.json --model <LLM 模型>
```

payload（JSON 对象）：

- `prompt`：要润色的编辑指令（非空，≤4000 字）。
- `op` / `op_label`：生成方式键与中文名（仅上下文）。
- `base_label`：底图（图1）说明（仅上下文）。
- `refs`：参考图数组（图2..N，按序；非对象条目丢弃），每条 `{slot, role, role_label, label, kind, kind_label, is_sheet}`
  —— `slot` 缺省按 2、3… 顺排；`role_label` 取 主体参考 / 服饰参考 / 风格参考 / 整图参考；
  `is_sheet=true` 表示设定图/制图（白底、分格、多视角或平铺/人台/幽灵展示）。

规则：不改原意、不加原指令没有的细节；保留全部图号引用与对应关系；写明每张参考图「以它为准」的方面与
要保留的底图元素；设定图参考要求「只取其中的人物/服装，不要照搬白底、分格、展示形态与排版」；保留原限制
与禁止项；目标 60–400 字、绝不超过 600 字；纯文本一段（`json_mode=False`）。输出 JSON：

```json
{"prompt": "润色后的编辑指令全文"}
```

校验：剥代码围栏/前缀/外层引号（模型回了 `{"prompt": …}` 也会拆出）；长度 12–600 字；
**图号硬约束**——原指令里出现的 `图N` 必须全部保留（丢了报错），且不得出现超出槽位数
（1 + refs 对象条数）的图号。不落 DB、无副作用；调用方是 `x-post/tools/mix_prompt.py --llm`。
字段/规则的完整说明见仓库 `docs/提示词标准与润色.md`。
