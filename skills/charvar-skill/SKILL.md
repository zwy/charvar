---
name: charvar-skill
description: Generate images/videos/audio with charvar's ComfyUI, OpenRouter, or Dreamina backends: "用 comfyui 生图", "用 openrouter 生图", "用即梦生图", "charvar 帮我出图"; short videos, upscaling (2K/4K), OpenRouter TTS, Lyria music, animated GIF; subject profile / subject prompt / subject sheet (四/六视图); extract prompt cards from text or reverse from images via `charvar extract --image` ("图片反推提示词"); classify posts (`charvar classify`); apply prompt-writing standards via `charvar prompt apply-standard` ("按标准改写提示词", "应用标准", "把胸部改成 L3"); polish reference-edit instructions via `charvar polish`; costume convert.
---

# charvar 生图

版本：1.27.0  
更新：2026-12-26

通过 charvar 项目的 CLI 出图。三条后端：**comfyui**（本机/局域网 ComfyUI）、
**openrouter**（OpenRouter 在线生图）和 **dreamina**（即梦官方画布 CLI `dreamina-canvas`，消耗即梦积分）。
用户会明确说用哪条 —— 别自己猜。

## 何时用

用户说「用 comfyui 帮我生图」「用 openrouter 生图」「用即梦生图」「charvar 出张图」，
或给出一段提示词并要求出图时。

## 前置

CLI 由 `scripts/install_cli.sh` 装到 `~/.local/bin/charvar`；**用绝对路径 `~/.local/bin/charvar` 调，别用裸 `charvar`**（不同 agent 的 PATH 未必含 `~/.local/bin`）；命令找不到先跑 `/path/to/charvar/scripts/install_cli.sh`。

## 用法

**ComfyUI**（本机或局域网；无参考图走文生图 workflow，有参考图自动切图像编辑 workflow）：

```bash
~/.local/bin/charvar image comfyui --prompt "a red apple on a wooden table" --aspect 1:1 --out out.png
```

**OpenRouter**（在线）：

```bash
~/.local/bin/charvar image openrouter --prompt "a red apple on a wooden table" --aspect 1:1 --out out.png
```

**透明背景**（无背景贴纸/表情包，免抠图）：加 `--background transparent`（自动配 png，产物带 alpha 通道；模型清单声明 background 才生效，`charvar image models --transparent` 查名单）。

**即梦 Dreamina**（官方画布 CLI；需本机已 `dreamina-canvas auth login`，每张消耗即梦积分）：

```bash
~/.local/bin/charvar image dreamina --prompt "a red apple on a wooden table" --aspect 1:1 --out out.png
```

**带参考图**（最多 4 张，按顺序对应提示词里的 `<image1>`/`<image2>`）：

```bash
~/.local/bin/charvar image comfyui --prompt "same character, different pose" --ref ref1.png --ref ref2.png --out out.png
```

**长提示词**（别塞进 shell 历史）：

```bash
~/.local/bin/charvar image comfyui --prompt-file prompt.md --out out.png
# 或从 stdin
cat prompt.md | ~/.local/bin/charvar image comfyui --prompt-file - --out out.png
```

## 给用户交付产物

- `--out` 指定的文件就是最终产物（后缀按你给的写）。
- 不给 `--out` 时产物在 `data/generated/adhoc/{时间戳}/original/000000.png`，
  同目录有 `manifest.json` 记录完整请求与结果。
- 出图后把路径告诉用户，并在合适的时候展示图片。

## 常用参数

| 参数 | 说明 |
|---|---|
| `--prompt` / `--prompt-file` | 提示词，二选一；`--prompt-file -` 读 stdin |
| `--ref` | 参考图路径，可重复，最多 4 张 |
| `--aspect` | `1:1` `3:4` `16:9` `4:3` `9:16` `2:3` `3:2` `21:9`（默认 `3:4`） |
| `--resolution` | `1k` `2k`（默认 `1k`）或模型声明枚举值（512/1K/1.5K/2K/4K…；OpenRouter 通路）。即梦画布通路收 `1K`/`1.5K`/`2K`/`4K`，按所选模型档位（字面值按目录透传），空 = 设置页/env 默认 2K。**2K 的像素表只对 ComfyUI 成立**（Qwen-Image-2.1 官方像素，面积恒定 ~4.2MP）；OpenRouter 通路走通用长边归一，别拿 Qwen 像素表去推算 |
| `--seed` | 采样种子，默认 `0`（固定复现）；要新图就换种子。**即梦通路没有 `--seed`**（即梦不暴露 seed） |
| `--out` | 产物路径 |
| `--json` | 结果以 JSON 输出（给脚本消费时用） |
| `--negative` | 负向提示词（仅 ComfyUI 支持） |
| `--workflow` | 指定 ComfyUI workflow 名或 JSON 路径 |
| `--model` | OpenRouter 模型 slug（默认按模式取 `OP_IMAGE_T2I_MODEL` / `OP_IMAGE_I2I_MODEL`）；即梦通路填画布模型 id（`seedream_4.7`/`seedream_5.5` 等，默认 `seedream_4.7`，旧名 `3.0`–`5.0Pro` 自动映射，即 `DREAMINA_IMAGE_MODEL`） |
| `--quality` | OpenRouter 质量档（模型声明支持才生效） |
| `--background` | OpenRouter 背景处理 `auto`/`transparent`/`opaque`（空或 `auto` = 不发送；`transparent` = 透明无背景，模型声明才生效） |
| `--output-format` | OpenRouter 输出格式 `png`/`jpeg`/`webp`/`gif`/`svg`（模型声明枚举内才生效；空 = 不发送；`transparent` 自动选 png/webp，jpeg 不支持透明） |

完整参数见 `references/cli.md`。

## 用户想在网页上出图

charvar 的网页顶栏也有「图片」页签（`http://127.0.0.1:8710`），走的是同一条通路。
用户明确说「在网页上出图 / 用 charvar 的网页」时指那个 —— 告诉用户地址即可，别自己用 CLI 顶替。

## 视频（OpenRouter / 即梦通路）

给一段提示词出**一段视频**（异步作业；OpenRouter 按秒计费 —— 提交成功就开始计费，
长跑前提醒用户；即梦按积分计费）。OpenRouter 默认模型 `heygen/heygen-video-1`
（便宜档 480p $0.02/s），设置里可用 `OP_VIDEO_MODEL` 换：

```bash
~/.local/bin/charvar video openrouter --prompt "a young woman performs a smooth dance" --aspect 9:16 --resolution 480p --duration 5
```

带**首帧图**（图生视频，主体一致靠它；用单人全身照，别用四视图拼图）：

```bash
~/.local/bin/charvar video openrouter --prompt "the woman dances, spins, ends in a pose" --first-frame out/character_front.png --duration 8
```

带**音频参考**（heygen avatar 系对口型：1 段音频驱动口型/动作 + 1 张参考图；
视频时长 = 音频时长，prompt 是动作提示；avatar 系不收 duration/aspect/size，
`--aspect` 必须给空串，且账户余额要够它的预检估价）：

```bash
~/.local/bin/charvar video openrouter --prompt "the orange cat sings to the camera" --audio ~/voice/song.mp3 --ref out/cat.png --resolution 1080p --aspect ""
```

- 时长/分辨率/画幅的合法值随所选模型目录变（超枚举提交前会报错）：先跑
  `~/.local/bin/charvar video models` 看清单，heygen 支持 5–15s、480p/768p/2K。
- 生成要 1–3 分钟，命令阻塞轮询（`--timeout` 默认 900s）；`--json` 给脚本消费。
- 网页顶栏「视频」页签是同一条通路（`http://127.0.0.1:8710`）。

即梦（Dreamina）走官方画布 CLI，输入按画布 mode 自动分派：纯文生 `t2v`、首帧
`first_last_frame`、`--ref`/`--video-ref`（≤4/≤2）走 `m2v`（全能参考）；
默认模型 `seedance_2.0_fast_vip`（最低价档：720p / 4–15s）；**没有 `--seed`**：

```bash
~/.local/bin/charvar video dreamina --prompt "the woman performs a smooth dance" --aspect 9:16 --duration 5
```

- 枚举两处同源（`_VIDEO_MODELS` / tables.js `DREAMINA_VIDEO_MODELS`），细节与坑见
  `references/cli.md`；首用合规确认（`AigcComplianceConfirmationRequired`）要去即梦网页端过一次。
## 放大（视频 / 图片，SeedVR2 / FFmpeg 通路）

给一段已有的视频（把**短边**放大到 720p/1080p/4k）或一张已有的图片（按**面积档**
放大：2K ≈ 4MP / 4K ≈ 8MP）放大；输入是视频还是图片按文件魔数自动判别，同一条命令。后端两选一：
`comfyui` = SeedVR2 超分修复（视频 3B / 图片 7B workflow，ComfyUI 队列作业，可能几分钟）；
`ffmpeg` = 本机 lanczos 插值（视频重编码 / 图片 PNG 无损，秒级）。**源已达标
（视频短边 ≥ 目标短边 / 图片长边 ≥ 目标长边）时原样复制返回，不跑放大** ——
SeedVR2 是超分模型，别拿它做缩小或者无增益的重跑。

```bash
~/.local/bin/charvar upscale comfyui input.mp4 --target 1080p --out out/upscaled.mp4
~/.local/bin/charvar upscale ffmpeg input.mp4 --target 1080p
~/.local/bin/charvar upscale comfyui photo.png --target 4k --out out/upscaled.png
~/.local/bin/charvar upscale ffmpeg photo.png --target 2k
```

- `--target`：视频 720p / 1080p / 4k（短边 2160）；图片 2k / 4k（**面积档**：
  2K ≈ 4MP（16:9 2728×1536）/ 4K ≈ 8MP（16:9 3864×2176），内置 9 种画幅像素表，
  按源图最近画幅算 multiplier 注入 workflow）；缺省按媒体走设置页默认（视频 1080p / 图片 2k）。
- 图片 SeedVR2 的采样 seed 缺省随机 15 位大种子（如 `286246136164436`），
  `--seed <int>` 可显式复现；实际 seed 记在 manifest/输出里。
- SeedVR2 走 ComfyUI 队列：`--timeout` 默认 1800s；超时时作业还在跑，
  网页「放大」页签可续查。
- 网页顶栏「放大」页签（视频/图片分段切换）是同一条通路；「设置」页有「放大页默认」组。

## 语音（OpenRouter TTS 通路）

给一段文本出**一段音频**（同步：命令块到响应为止，一般几秒到几十秒）。
默认模型 `heygen/heygen-voice-1-turbo:free`（免费，实测一句 5 秒文本 ~15s 出片），
设置里可用 `OP_TTS_MODEL` 换（付费版 heygen-voice-1 $15/百万字符）：

```bash
~/.local/bin/charvar tts openrouter --prompt "欢迎收听本期的角色播报。" --voice sabrina --out out/narration.wav
```

- voice：`~/.local/bin/charvar tts models` 看清单（heygen 10 个默认 voice：
  nadine/tabitha/bram/gareth/noelle/meredith/sabrina/lucian/weston/vincent）。
  **voice 实测必填** —— 目录枚举非空的模型不给 `--voice` 时自动用枚举第一项兜底；
  fish/seed 这类没列枚举的不发送、交 provider 默认。
- 格式自动协商：输出一律是落地可播的 wav（裸 PCM 按响应头采样率封装）或 mp3；
  HeyGen 只出 pcm、MiniMax 只出 mp3（给错自动换档重试）。`--format mp3|pcm` 可显式指定。
- **HeyGen 系 5000 字符单次上限**（提交前拦截，超了会报错；其他模型上限未知交给 provider）。
- 语音落盘 `data/generated/adhoc_tts/<run_id>/original/000000.wav|mp3` + manifest.json，不落 runs 表。
- 网页顶栏「语音」页签是同一条通路（`http://127.0.0.1:8710`），可直接试放/下载。
- 声音克隆（参考音频音色复刻）暂未接入；需要时先在网页/CLI 里用默认 voice。

## 音乐（OpenRouter Lyria 通路）

给一段提示词出**一首歌/一段曲子**（同步：SSE 流收完才返回，整曲可能要几分钟，别中途打断）。
默认模型 `google/lyria-3-clip-preview`（30 秒片段 $0.04/条；`-pro-preview` 整曲 $0.08，
`OP_MUSIC_MODEL` 可换）。流派/节奏/乐器/是否人声/歌词都写在提示词里：

```bash
~/.local/bin/charvar music openrouter --prompt "An upbeat 1970s funk groove, instrumental, 112 BPM" --out out/funk.mp3
```

- 模型清单：`~/.local/bin/charvar music models`（output_modalities=audio 目录，含预估价）。
- **出口走系统代理**（自动跟随；`OP_MUSIC_PROXY` 可覆写）：直连被 OpenRouter 按地区
  403（Lyria provider 有限制），这点与其他 OpenRouter 通路的 bypass 代理红线相反。
  系统代理没开时 Lyria 报「not available in your region」，先开代理再试。
- `--seed 整数` 复现用（空 = 不发送；Lyria 声明支持 seed，效果由 provider 裁决）。
- 产物按魔数嗅探落盘（Lyria 实测完整 MP3）：
  `data/generated/adhoc_music/<run_id>/original/000000.mp3` + manifest.json，不落 runs 表；
  manifest 里有实收费用（流末 usage.cost）。
- 网页顶栏「音乐」页签是同一条通路（`http://127.0.0.1:8710`），可直接试放/下载。
- 提示词为空 / seed 非整数都在提交前拦截（不浪费流式提交）。

## GIF（OpenRouter gpt-image-2.6 动画通路）

给一段提示词出**一张动画图**（同步：多帧渲染比单张图慢，别中途打断）。
默认模型 `openai/gpt-image-2.6-flare`（快档；sunburst 细节更多，`OP_GIF_MODEL` 可换）。
触发 = 请求体 `output_format: "gif"`，帧全画在一张 sprite sheet 上（固定像素预算：
边 ≤3840px、总面积 ≤8.3MP、比例 ≤3:1）—— **画幅只发枚举比例，别发像素 size**：

```bash
~/.local/bin/charvar gif openrouter --prompt "cozy storefront at dusk, neon flickering, snow falling, looping" --frames 8 --frame-ms 200 --out out/loop.gif
```

- 模型清单：`~/.local/bin/charvar gif models`（目录 `output_format` 含 gif 的过滤清单；
  现阶段只有 flare / sunburst 两个）。
- `--frames 2-64`（缺省不发 ≈9 帧）、`--frame-ms 20-2000`（缺省不发 ≈200ms）。
  帧越多可用画面越小、计费按整张 sheet。
- `--background auto/transparent/opaque`（空/auto = 不发送；transparent 对 gif 可能被拒，
  自动降级摘掉）；`--images 1-10` 一次出几张（>1 费用 ×N，全部落盘，`--out` 只落第一张）。
- `--aspect-ratio` 值须在模型枚举（1:1/16:9/9:16…）；空 = 不发送（provider 按 sheet 自动适配）。
- **参考图（i2i）**：`--ref`/`-r` ≤4 张，可把已有图动画化（上传暂存 / 主体档案 /
  最近生成在网页 GIF 页操作；CLI 直接给路径）。参考图只当图发，不做锚定分工。
- **seed 现阶段不透传**：gpt-image-2.6 的目录声明集不含 seed，`--seed` 给了也不发
  （目录声明后自动生效）。
- 产物落 `data/generated/adhoc_gif/<run_id>/original/000000.gif` + 首帧静态缩略图
  + manifest.json（记实收费 `usage.cost` 与实际帧数），不落 runs 表。
- 网页顶栏「GIF」页签是同一条通路（`http://127.0.0.1:8710`）；「设置」页有
  「OpenRouter GIF」组。

## 提示词提取（extract；帖子原文 / 图片 → 结构化卡片）

用 LLM 从帖子原文提取可复用提示词，或（`--image`）从没有提示词的图片（1~4 张，同一对象多角度）反推提示词，同出 5 字段卡片 JSON：

```bash
~/.local/bin/charvar extract <帖子原文.txt>       # 或 cat post.txt | ~/.local/bin/charvar extract
~/.local/bin/charvar extract --image picture.jpg # 图片无提示词 → 反推（需视觉模型，必要时 --model；可重复 --image ≤4 张多角度合并）
# --signature remove|replace|keep（缺省 remove，仅文本模式）：签名/落款处理——remove 改写为「画面中不要出现任何文字、水印或标志」/ replace 换 JingWei_AI / keep 原样
# --lang en|zh（缺省 en，仅图片模式）：反推的 raw_prompt 语言；keypoints_prompt 恒中文
```

stdout 打印卡片 JSON（pretty、中文），5 字段：

- `title`：中文标题 ≤20 字；`tags`：civitai 式标签 1–10 个；`kind`：image / video / other（图片模式恒 image）；
- `raw_prompt`：文本模式 = **原样提取**（保留原文语言与换行，一字不改）；图片模式 = **新写**的完整提示词；
- `keypoints_prompt`：全中文结构化分段，每行「标签：内容」，顺序固定
  （图片：主题/主体/服装/动作/场景/光影/构图/质感/风格；视频把「构图」换「镜头」）。

不落 DB、不落 runs 表 —— 归档由调用方自己重定向。原文无提示词 / 反推字段为空时命令报错退出。
LLM 默认链同其余环节（设置页 > env）。图片模式细节与完整字段见 `references/cli.md` 与仓库 `docs/提示词提取.md`。

## 帖子结构化分类（classify；帖子/提示词 → 分类标签）

要给帖子打结构化标签（帖子性质 / 主体 / 风格 / 模型 / 布局 / 画幅 / 10 维 facets）时：

```bash
~/.local/bin/charvar classify payload.json
# 或从 stdin：echo '{"text": "帖子原文", "raw_prompt": "…"}' | ~/.local/bin/charvar classify
```

payload 是 JSON 对象：`text` 帖原文（可省 `raw_prompt` / `keypoints_prompt` / `hints` 代码线索）。
stdout 打印分类 JSON（pretty、中文）：

- `post_type`（prompt/showcase/chatter/promo/other）、`prompt_count` + `prompts`（多提示词帖才非空）、
  `prompt_language`；`model` + `model_evidence`（**只认正文明确提及**，没提 = unknown）；
- `subject`（画什么）、`style`（怎么画）、`layout` + `view_count`、`has_person`/`person_count`、
  `needs_reference`、`ratio_orientation`；
- `facets`：10 个固定键（主体/服装/场景/光影/构图/镜头/色彩/质感/风格/道具）各 0–6 个短词；
- `confidence` / `notes`。

输出已过确定性清洗（枚举越界落兜底、人数与 has_person 一致、非 prompt 帖条数归 0 等），可直接落库。
不落 DB —— 当前调用方是 hot-engine 的 `x-post/tools/classify_post.py`（写 `post_analysis` 表）。
字段枚举、校验规则与下游画幅推荐见 `references/cli.md` 与仓库 `docs/帖子分类.md`。

## 提示词加工：按标准改写 / 润色编辑指令（prompt apply-standard / polish）

两条给 x-post 用的纯 LLM 文本通路（JSON 进、JSON 出，不落 DB，`--model` 覆盖 LLM；字段/校验细则见 `references/cli.md` 与仓库 `docs/提示词标准与润色.md`）：

- `~/.local/bin/charvar prompt apply-standard payload.json`（或 stdin）：原 kp + 1~N 条标准（每条 `{code, dimension, level, scope, title, template, instruction, negative}`，同一维度只出一条，可同时改胸部 L3 + 臀部 L5）+ `requirement` / `target_model` → LLM 只改指定维度、其余逐字保留，输出 `{prompt, summary, changes}`；调用方 `x-post/tools/standard_apply.py`。
- `~/.local/bin/charvar polish payload.json`（或 stdin）：`{prompt, op_label, base_label, refs}` 的底图 + 参考图编辑指令 → 更清楚可执行的一段中文指令（图号引用原样保留、设定图参考不照搬排版），输出 `{prompt}`；调用方 `x-post/tools/mix_prompt.py --llm`。

## 主体档案：从模板导入（subject derive / add / verify）

手里只有「角色全场景通用提示词模板」.md、要建主体档案时：

```bash
~/.local/bin/charvar subject derive <模板.md> --id <slug>
# 默认只写 presets/subjects/<id>.yaml（带出处注释头），不落库；--apply 才入库
# --apply 会把模板全文一并入库（档案 subjects + 模板 subject_templates 两张表都写）
# 模板含多版本时会列候选并拒绝 → 用 --version <关键词> 指定抽哪个
# 锁定项默认从模板原文摘录（防幻觉核对）；--lang en 才翻译成英文
```

已有 YAML 档案要建档或改档时：

```bash
~/.local/bin/charvar subject add presets/subjects/<slug>.yaml --overwrite
# 档案与**同目录同名 <slug>.md 模板一起入库**；--template <路径> 可指定别的模板
# 找不到模板会告警（只导档案）；--json 给脚本消费
```

⚠️ **只改仓库里的 yaml/md 而不入库，网页与出图仍读 DB 旧档案**（DB 是运行时真源）。
改完仓库文件必须 `subject add` 回灌，档案与模板两边才算同步。

已入库档案 ↔ 模板的审计（漏抽/矛盾/违例）：

```bash
~/.local/bin/charvar subject verify <id> --json
```

exit 0 = 通过，exit 1 = 有问题单。完整参数与 `--json` 字段见 `references/cli.md`。

### 交付包图片导入（槽位图 → 运行时）

交付包目录（`final/<id>/`）里的槽位图，一条命令装进运行时：**落盘 + 生成缩略图 + 建槽位行**。

```bash
~/.local/bin/charvar subject image import <目录> --subject <id>
# 目录导入缺省用目录名当主体 id；单文件用 --kind <kind> 指定槽位
# --json：{"subject_id","imported":[{"kind","source_file","file_path","thumb"}],"skipped":[...]}
```

也可在 `subject add` 时一并装图：`~/.local/bin/charvar subject add <yaml> --overwrite --images <目录>`。

⚠️ **手动把 PNG 拷进 `data/subjects/<id>/` 不会建槽位行** —— 网页仍显示空槽。
缩略图缺失会在读取时自动补，但槽位行只能由导入命令或网页上传产生。

⚠️ **`verify` 是 LLM 判定，不是确定性检查**：同一个档案连跑几次，报出的条目不一样，
一轮「通过」不等于档案完整。正确做法是跑多次 → 汇总各轮条目去重 → 逐条对照模板补全 → 再跑。

⚠️ **`derive` 的抽取同样非确定**：它按「识别锚点表」＋「固定前缀」两节把锚点分配进锁项，
同一份模板连跑几次，**同一行锚点表可能这次进 `outfit_lock`、下次被判「已在别处覆盖」而漏掉**，
审计随即报 `[omission]`，且 derive 失败时不写任何文件。
实测连续 5 次分别在「背面补全」「配饰无」「金属拉链」上摇摆。
**连续失败不要反复重跑**（每次要几分钟 LLM 调用）：核对锚点表里那几行是不是与固定前缀
「说法冲突」——例如锚点表写「裤脚自然落在靴口外侧」而固定前缀写「塞进靴筒」，
模型会判成矛盾而摇摆。**先把模板内部矛盾修掉**。
若模板无矛盾仍摇摆，可按 derive 自己给出的提示**手写 YAML**：沿用上一轮已通过审计的锁定项，
只更新溯源注释里的来源 sha，再用 `subject add --overwrite` 入库；
`subject_templates.template_md` 只由 `derive --apply` 或 `storage.save_subject_template` 写入，
手写 YAML 路径下要单独同步，否则三方 sha 会对不上。

### 还有一个确定性闸门：`quality_issues`

`verify` 查「档案与模板一致吗」，`quality_issues` 查「档案本身合不合格」。后者纯规则、
每次结果一样，不消耗额度：

| 检查 | 软上限 | 为什么 |
|---|---|---|
| 每组锁项条数 | `MAX_LOCK_COUNT = 10` | 锁项逐条拼进**每张图**的提示词 |
| 单条锁项长度 | `MAX_LOCK_CHARS = 200` | 单条过长会挤掉别的信息 |
| `extra` 长度 | `MAX_EXTRA_CHARS = 300` | 兜底句建议短 |

```bash
python3 - <<'PY'
from charvar import storage
from charvar.subject_derive import quality_issues
conn = storage.connect()
for sid, pj in conn.execute("SELECT id, profile_json FROM subjects ORDER BY id"):
    p = storage.SubjectProfile.model_validate_json(pj)
    for w in quality_issues(p):
        print(sid, w)
PY
```

**两个闸门要一起看。** `verify` 过了但 `quality_issues` 报的条目才是真正影响出图的
（锁项每条都会进每张图的提示词）。

**锁项抽取丢条的最常见原因：模板里的锚点没逐锚点成句。** 用分号把多个锚点串成一整段
（`丰满有肉感的成年女性体型：肩线窄、胸量大、腰细、臀宽`），LLM 抽取时只取走第一个子句，
后面的锚点整段丢失。改成每个锚点独立成句、以名词开头（「肩线窄而舒展。」「胸部体量很大，……」）
就能完整抽出来。锁项条数或内容对不上模板时，先查这一条。

## 起草主体图提示词（subject prompt；没档案没模板也能用）

网页主体档案的「AI 起草」同一条链路。**手头只有一段角色描述、或一张 character_sheet 的文生图提示词、或任何资料** ——
没有主体档案、没有模板也能起草 6 槽位图片提示词（character_sheet / headshot / portrait / front / side / behind）：

```bash
~/.local/bin/charvar subject prompt front --material "一位银发巫女少女，银白长发，尖顶帽……"
# stdout 只放提示词本身，可直接管道接 charvar image
~/.local/bin/charvar subject prompt --all --material-file 资料.md --json
# 6 槽全起草（6 次独立 LLM 调用）；--json 给脚本消费
```

没有档案、从零跑完一套定妆图（两步，第二步必须把设定图当参考图）：

```bash
# 1) 设定图（character_sheet）是文生图，直接出
~/.local/bin/charvar subject prompt character_sheet --material "..." | \
  ~/.local/bin/charvar image comfyui --prompt-file - --out sheet.png
# 2) 其余 5 槽的草稿含 <image1>（以设定图为基准的编辑指令）—— 把设定图成品 --ref 进去
~/.local/bin/charvar subject prompt front --material "..." | \
  ~/.local/bin/charvar image comfyui --prompt-file - --ref sheet.png --out front.png
```

要点：

- **语言不钉死**：缺省不做语言规定，输出跟随你给的材料（中文资料出中文草稿，推即梦顺手）；要英文加 `--lang en`。
- **默认不碰 DB**；`--apply` 才写回本机 DB 的槽位草稿（需 `--subject <已入库id或yaml>`，未入库会明确报错）。
  主体与模板是可选加权项：`--subject <yaml路径或id>`、`--template <md>`（缺省链：显式 > 档案同目录同名 `<id>.md` > DB 模板）。
- **槽位规则**：只写该槽位看得见的内容（headshot 腰以上、portrait 锁骨以上不写衣物、behind 不写表情/正面五官）；
  人设配饰取景内保留、服装穿好、画风锁定、去滤镜/CCD/低画质词、鞋袜照搬 `<image1>`（赤足不补鞋）；
  `--requirement "不穿鞋"`（可重复，最高优先级；本槽位不展示的部位自动忽略）。
- **即梦长度警告**：起草稿常超即梦 text2image 1592 / image2image 1992 字符上限，推即梦前先压缩过线。
- LLM 配置与 `subject derive` 同链路（`LLM_API_KEY` 等，见排错表）；`--out`：单槽=文件路径，`--all` 时要目录落 `<kind>.txt`；完整参数见 `references/cli.md`。

## 角色设定图提示词（subject sheet；kp/raw → 四视图/六视图提示词）

把一段带场景的成图提示词（x-post 的 `keypoints_prompt` / `raw_prompt` / `charvar extract`
的卡片 JSON）改写成一张**主体角色设定图**的文生图提示词（默认四视图，`--views 6` 可选六视图）：
LLM 保留身份/服装/配饰/画风事实（人设相关的墨镜/头盔等一律保留；服装须正常穿好，不留滑落/抱在手里），
去掉场景/摆拍动作/手持道具/镜头构图/氛围光影/滤镜 CCD 低画质词；补全按场景补鞋袜（泳装/内衣/睡衣赤足），
不改变服装类别与暴露度；优先级：用户补充要求 > 角色档案 > 原图 > 原提示词，套进版式——四视图：左侧放大正面半身像 + 右侧正/侧/背三个全身；
六视图：两行三列（上排正/侧/背三个全身 + 下排正/侧/背三个半身像，纯白/浅灰背景与四视图一致，出图建议 `--aspect 4:3`）。
**只出提示词，不出图**，不落 DB：

```bash
~/.local/bin/charvar subject sheet kp.txt                 # stdout 只有提示词，说明走 stderr
~/.local/bin/charvar subject sheet card.json --json       # prompt/filled/removed/assumptions/warnings/requirement
~/.local/bin/charvar subject sheet kp.txt --image orig.jpg --subject <id|yaml>  # 垫原图 + 人设约束
~/.local/bin/charvar subject sheet kp.txt --requirement "不穿鞋"   # 用户补充要求（可重复，最高优先级）
```

- `--image` 原图垫给多模态 LLM 读角色外观（不进最终提示词）；当前 LLM 不支持视觉时用 `--model` 换视觉模型。
- `--requirement` 非必填、可重复：加道具 / 换衣服 / 改鞋或不穿鞋 / 摘墨镜 / 改画风等，冲突时以它为准；`--views`：`4`（默认）/ `6`（六视图，画幅用 4:3；四视图用 16:9）；`--lang zh|en|any`；`--out` 写文件。完整参数见 `references/cli.md`。

## 注意

- **seed 默认 0 = 同提示词每次出同一张图**。用户要「再来一张」时换 `--seed`。
  （ComfyUI 出的 PNG 里嵌了当次的 workflow 元数据，所以文件 md5 会不一样 —— 像素是一样的。
  OpenRouter/即梦不保证同 seed 复现。）
- ComfyUI 出图要 20~60 秒，命令会阻塞等待；`--no-wait` 只入队并回 prompt_id。
  即梦要 40~90 秒（异步任务：提交 + 轮询），命令总是阻塞等完。
- 一次只出一张图。要多张就跑多次（换 seed）。
- 参考图会被压到长边 1536 / JPEG q88 —— 这是项目统一规格，不用自己压。
- 列 OpenRouter 可用模型：`charvar image models`。
- 即梦的前置：本机装好官方画布 CLI 并已 `dreamina-canvas auth login`（没登录先让用户手动跑；`dreamina-canvas auth account` 可查积分）。
- 即梦提示词上限按模型（seedream 4.x=2000、5.x/智能图片=5000、美学 V8.2=1024）；charvar `validate_prompt` 提交前拦，超了不会白扣即梦积分。

## 排错

| 现象 | 原因 |
|---|---|
| `charvar: command not found` | 用绝对路径 `~/.local/bin/charvar`；还不行就跑 `scripts/install_cli.sh` |
| ComfyUI 连不上 | 检查 `COMFYUI_HOST` / `COMFYUI_PORT`（`.env`）与 ComfyUI 是否在跑 |
| OpenRouter 报 key 缺失 | 设 `OP_API_KEY`（或旧名 `OP_IMAGE_API_KEY`），或在设置页「OpenRouter 凭据」填；不回退 `LLM_API_KEY` |
| 即梦报登录态无效 | 让用户手动跑 `dreamina-canvas auth login`（授权 URL 手动在浏览器打开），别由 agent 代登 |
| 即梦报找不到 dreamina-canvas CLI | 跑 `curl -fsSL https://jimeng.jianying.com/canvas-cli/install.sh \| bash` 安装，或设 `DREAMINA_CLI` 指向可执行文件 |
| 即梦报提示词超限 | 画布生图按模型限长（2000/5000/1024，见 `charvar image dreamina --help`），先压缩提示词 |
| 参考图超 4 张 | ComfyUI edit workflow 只有 4 个参考图槽位 |
| workflow 找不到 | `data/workflows/` 里没有该名字；用 `--workflow` 给 JSON 路径 |

## 版本记录

1.27.0（2026-12-26）：新增 `charvar prompt apply-standard`（提示词按标准改写）：原 kp + 1~N 条标准（每条含 dimension/level/template/instruction/negative，同一维度只出一条）+ requirement → LLM 只改写指定维度、其余逐字保留，输出 `{prompt, summary, changes}`；支持同时改多个维度（如胸部 L3 + 臀部 L5）。另新增 `charvar polish`：底图 + 参考图编辑指令 → 更清楚可执行的一段中文指令（图号引用原样保留）。两者都不落库，调用方是 x-post（`standard_apply.py` / `mix_prompt.py --llm`）。
1.26.0（2026-12-24）：LLM 与 OpenRouter 凭据彻底分开：`LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` 只服务文本/视觉 LLM 通路；OpenRouter（生图/视频/语音/音乐/GIF）共用一套 `OP_API_KEY` / `OP_BASE_URL`（旧名 `OP_IMAGE_API_KEY` 保留为别名），**不再回退 `LLM_API_KEY`**；设置页拆卡并修复保存设置时 openrouter key 被 LLM key 覆盖的 bug。细则 README.md。
1.25.0（2026-12-24）：`charvar extract --image` 支持可重复多张（**≤4 张**）：同一对象的不同角度/局部细节一起反推，合并成一条完整提示词（重复细节只写一次、各图独有细节都写进去，不逐张描述、不写拼图布局、不把张数写进提示词）；超过 4 张 exit 1。细则 docs/提示词提取.md。
1.24.0（2026-12-23）：新增 `charvar costume convert <提示词> --display ghost|flat_lay|mannequin --image <服装图>`：服装原图 + 该图提示词 → 幽灵/平铺/人台制图提示词（只输出英文单段 t2i 提示词，不落 DB/runs；原图视觉事实优先、提示词补细节、冲突以原图为准；平铺按 `Flat lay clothing product photography...` 规范结构、幽灵按 `Ghost mannequin product photography...` 头锚与无头无身边界句、人台按自建库 ref_prompt 写法；含头锚/边界句/滤镜词/中文软告警）。细则 docs/服饰库.md。
1.23.0（2026-12-23）：`charvar subject prompt` 槽位提示词按服饰/画风新规则优化：共享规则（画风固定、去滤镜/CCD/低画质词、服装穿好、人设配饰取景内保留、服饰照搬 `<image1>`/赤足不补鞋、character_sheet 按场景补鞋袜）＋每槽位取景范围（headshot 只写腰部以上、portrait 只写锁骨以上不写衣物、behind 只写背面不写表情与正面五官、side 只写侧面可见项、front 完整全身）；新增 `--requirement` 用户补充要求（可重复，最高优先级，槽位不展示的部位自动忽略）。细则 docs/槽位图出图.md。
1.22.0（2026-12-23）：`charvar subject sheet` 服饰/画风策略加强：人设相关配饰与装备（墨镜/头盔等）一律保留；服装须正常完整穿好（去掉滑落/半脱/抱在手里/撩起等状态，穿戴在身上保留、手持抱着去掉）；画风按优先级锁定并去掉滤镜/CCD/低画质等后期画质词；补全按场景补鞋袜（泳装/内衣/睡衣/赤足场景不补鞋袜，不改变服装类别与暴露度）；优先级统一为用户补充要求 > 角色档案 > 原图 > 原提示词；新增 `--requirement` 用户补充要求（可重复，最高优先级）；建议长度放宽到 450–900 汉字 / 300–550 英文词，偏长软告警阈值 3200；新增滤镜词、filled 缺 basis、要求未落实等软告警。细则 docs/角色设定图提示词.md。
1.21.0（2026-12-23）：`charvar extract` 新增图片反推通路 `--image <图片>`：给一张没有提示词的图片，走多模态 LLM 反推同一套 5 字段卡片（title/tags/kind 恒 image/raw_prompt 新写的完整提示词/keypoints_prompt 全中文结构化分段）。`--lang en|zh`（缺省 en）选 raw_prompt 语言；`--model` 指定视觉模型；图片走 reference_images 预处理（长边 1024 / JPEG q85）；不复刻签名水印、不臆测生成模型 tag；`--signature` 仅文本模式。细则 docs/提示词提取.md。
1.20.0（2026-12-19）：**OpenRouter 生图接入透明背景与输出格式**：`charvar image openrouter --background transparent [--output-format png]`（自动配 png/webp、jpeg+透明提交前拦；模型清单声明 `background`/`output_format` 才发，被 provider 拒收自动降级记探测缓存）；`charvar image models [--transparent]` 列枚举/筛透明模型；图片页与预设页 OpenRouter 面板新增「背景」「输出格式」下拉（随模型能力显隐）；透明产物的缩略图/WebP 版保留 alpha，结果/manifest 记 background/output_format/has_alpha。GIF 通路已有 `--background`（gpt-image-2.6 声明 transparent），`gif models` 同步显示背景枚举。细则 docs/透明背景与输出格式.md。
1.19.0（2026-12-18）：**新增图片放大通路**（与视频放大同一条 adhoc 通路）：`charvar upscale comfyui|ffmpeg <图片>` 自动识别图片，目标档位 2k/4k 按面积定义（2K ≈ 4MP / 4K ≈ 8MP，16:9 分别落 2728×1536 / 3864×2176；内置 9 种画幅像素表，按目标长边/源长边算 multiplier 注入 ResizeImageMaskNode）；SeedVR2 换用 7B 图片 workflow（新 mapping：image/multiplier/seed/filename_prefix），seed 缺省随机 15 位大种子（`--seed` 可复现）；另加 FFmpeg 图片放大（lanczos → PNG 保留 alpha）；源长边已达标原样返回；网页「放大」页签新增视频/图片切换 + 图片最近生成/缩略图/下载，设置页「放大页默认」可配图片档位与 workflow。细则 docs/图片放大.md。
1.18.0（2026-12-18）：`charvar subject sheet` 新增六视图版式 `--views 6`（默认仍 4）：参照示例图 2 行 × 3 列共 6 格、纯白或浅灰无缝背景（与四视图一致）——上排正面/侧面/背面三个全身像 + 下排正面/侧面/背面三个半身像（半身像裁到腰部、下装不入画、正面半身像正对镜头直视眼睛）；成稿禁用「六视图/六个视图」措辞（改写为「两行三列共 6 个描绘」），版式前置+收束、软告警同 4 视图；六视图出图建议 `--aspect 4:3`（示例图 2000×1481）。
1.17.0（2026-12-17）：**新增角色设定图提示词生成** `charvar subject sheet <来源文件>`（kp/raw/卡片 JSON → 四视图设定图文生图提示词，只出提示词不出图，不落 DB）：LLM 保留身份/服装/画风、去掉场景动作手持道具镜头光影、协调补全半身缺的下装鞋袜，套四视图版式（左放大正面半身像+右正/侧/背三全身）；`--image` 垫原图给视觉 LLM 读外观（不进成稿）、`--subject` 人设约束、`--lang zh|en|any`、`--json` 回报 filled/removed/assumptions/warnings；成稿出现 `<imageN>`/参考图判不合格，误加 Negative Prompt 段自动砍掉。
- **1.13.0**（2026-12-10）**新增动画 GIF 通路（OpenRouter gpt-image-2.6 原生动画）**：`charvar gif openrouter`（提示词 → 动画 gif，`POST /images` 带 `output_format: "gif"`，同步一步到终态）与 `charvar gif models`。默认模型 `openai/gpt-image-2.6-flare`（快档；sunburst 细节更多，`OP_GIF_MODEL` 可换），模型清单由目录 `output_format` 含 gif 机读过滤。要点：`--frames 2-64` / `--frame-ms 20-2000` 缺省不发（provider 默认 ~9 帧 ~200ms）；帧画在一张 sprite sheet 上（固定像素预算），画幅只发枚举比例不发像素 size；`--ref` ≤4 张 i2i 动画化（参考图只当图发）；目录未声明 seed，`--seed` 现阶段不透传；产物落 `data/generated/adhoc_gif/`（original GIF + 首帧静态 WebP 缩略图 + manifest 记实收费用与实际帧数），不落 runs 表；网页顶栏新增「GIF」页签 + 设置页「OpenRouter GIF」组同一条通路。
- **1.12.0**（2026-11-23）**新增音乐生成通路（OpenRouter Lyria 3）**：`charvar music openrouter`（提示词 → mp3，chat/completions 流式音频：`stream: true` 必开，SSE 分片 `delta.audio.data` 拼接；同步一步到终态，整曲可能要几分钟）与 `charvar music models`。默认模型 `google/lyria-3-clip-preview`（$0.04/条，30 秒；pro 整曲 $0.08，`OP_MUSIC_MODEL` 可换）。要点：seed 显式给且目录声明才透传（不引入随机源）；产物按魔数嗅探（实测完整 MP3，裸流第一期不支持）；实收费用回写（流末 usage.cost）+ 目录 description 一口价预估两层分开记；网页顶栏新增「音乐」页签同一条通路。
- **1.10.0**（2026-11-15）**主体档案新增「人脸头像」槽位（`portrait`）＋生图画幅新增 4:5**：6 槽位（character_sheet → headshot → portrait → front → side → behind，portrait 基于三视图编辑、默认 4:5）；`--aspect` 枚举加 4:5（ComfyUI 2K 像素表 1856×2320；即梦仅「图片美学 V8.2」收 4:5，其他模型提交前拦截）。

- **1.9.0**（2026-11-11）**新增视频放大通路**：`charvar upscale comfyui|ffmpeg`（短边放大到 720p/1080p/4k；SeedVR2 超分走 ComfyUI 队列，ffmpeg 本机插值秒级）；源短边已达标原样返回；网页新增「放大」页签（同一条通路）与设置页「放大页默认」组。
- **1.8.0**（2026-11-11）即梦底层整体换到官方画布 CLI `dreamina-canvas`：生图/视频每请求一张新画布（节点→报价→批准→运行→下载），旧 `dreamina` CLI 直发通路下线；模型目录换新（seedream_4.6/4.7/5.0/5.5、happyhorse/wan 等），旧模型名自动映射；视频 mode 分派 `t2v/first_last_frame/m2v`（尾帧首获支持）；manifest 新增 `canvas` 续查键。
- **1.7.0**（2026-11-04）视频接入即梦（Dreamina CLI）：`charvar video dreamina`（子命令按输入分派，默认 seedance2.0fast_vip）；`video models --provider dreamina`；网页视频页供应商切换；设置页「即梦视频」组。

1.6.0（2026-10-28）：**新增语音生成通路（OpenRouter TTS）**：`charvar tts openrouter`（文本 → wav/mp3，同步）与 `charvar tts models`（模型/voice 清单）。默认模型免费档 `heygen/heygen-voice-1-turbo:free`（`OP_TTS_MODEL` 可换），网页顶栏新增「语音」页签同一条通路。要点：voice 目录枚举非空时实测必填（空值自动取第一项兜底）；HeyGen 系 5000 字符单次上限提交前拦截；裸 PCM 按响应头采样率封装成 wav，MiniMax 只出 mp3（格式给错自动换档重试并记探测缓存）。声音克隆（参考音频）第二期再接。
1.5.0（2026-10-26）：**主体图槽位提示词起草开放到 CLI**（网页「AI 起草」同一条链路）。此前起草
槽位提示词只能在网页上对「已入库 + 有模板」的主体做；现在 `charvar subject prompt` 支持
`--material` / `--material-file` 自定义参考资料 —— **没有主体档案、没有模板，只有一段角色描述
或现成提示词也能起草** 6 槽位（character_sheet 是文生图；headshot/portrait/front/side/behind 是含
`<image1>` 的编辑指令，生成时必须把设定图成品 `--ref` 进去）。两处行为变化：① 起草语言不再钉死
英文 —— 缺省不写语言规定、输出跟随材料语言（网页同链生效），要英文加 `--lang en`；② CLI 缺省
不落库，`--apply` 才写回 DB 槽位草稿（网页仍即时落库）。**推即梦注意**：英文草稿实测常超
1592/1992 字符上限，先压缩再提交。

1.4.0（2026-10-26）：**补上 CLI 导入槽位图** —— 此前 `charvar subject add` 只导档案与模板，
**完全没有导入图片的命令**：交付包（`final/<id>/`）里的槽位图只能靠网页上传，或手写脚本拷进
`data/subjects/<id>/`。手写脚本那条路有两个坑：不会生成 WebP 缩略图（缩略图端点 404、网页
不显示预览），也不会建 `subject_images` 行（网页仍显示空槽）。现在新增
`charvar subject image import <目录> --subject <id>`：按文件名认槽位，一次做完
落盘 + 生成缩略图 + 建槽位行；`subject add` 也可加 `--images <目录>` 一条命令连档案带图一起导。
装的是同一张图时保留原来的 `source`/`provider`/`prompt_id`（交付包回灌不该抹掉出处），
换成不同的图才回到 `source=uploaded`。另补一层兜底：读取槽位时若发现原图在、缩略图缺，
自动补出（`subject_images.ensure_thumb`）—— 手动拷进来的图也能出预览。

1.3.0（2026-10-26）：主体档案补两个闸门说明与一条抽取规则：`verify` 是 LLM 判定、非确定性
（连跑多次汇总去重再逐条对照）；新增确定性闸门 `quality_issues`（纯规则、不耗额度）；
锁项抽取丢条的最常见原因是模板锚点没逐锚点成句。

1.2.0（2026-10-25）：**主体档案导入补全** —— 此前 `charvar subject add` 只写档案（`subjects` 表），**从不写模板表**，且不报错、不警告，退出码还是 0。于是「改了仓库里的 yaml/md → 跑一次 subject add」这条路只导了一半：档案更新了，通用提示词模板仍停在旧版，网页与出图继续用旧文案。现在 `subject add` 会把**同目录同名 `<id>.md` 模板一并入库**（`--template` 可指定别的路径），找不到模板时明确告警并提示 DB 里旧模板可能已过期；`--json` 输出给脚本消费；档案头里的 `sha256` 指纹与模板实际内容不符时告警（溯源链断了）。`subject derive --apply` 此前也只入档案，现一并写入模板全文。SKILL.md 此前完全没提 `subject add`，也没提模板要单独上传 —— 按旧描述走的 agent 会以为导入已完成。

1.1.0（2026-10-25）：规范对齐体检后的修正。补上 `references/cli.md` 缺失的视频章节 —— 此前 SKILL.md 说「完整参数见 `references/cli.md`」，但该文件里一条 `charvar video` 命令都没有；另补 `OP_VIDEO_MODEL` / `OP_VIDEO_TIMEOUT` 两个环境变量。**即梦提示词上限改成可执行数字**：此前写「约 1600 / 2000」，但 charvar 实际在 **1592 / 1992** 就拦（上游硬上限 1600 / 2000，留了 8 字符余量防字节／码点计数口径差异），照 1600 写会被拒。`--resolution` 一行补明 **2K 像素表只对 ComfyUI 成立**（OpenRouter 通路走通用长边归一，别拿 Qwen 像素表推算）。

1.0.0（2026-10-25）：补齐 `manifest.json` 与版本号，使两个 skill 结构统一（此前 charvar-skill 没有 manifest，版本纪律无从校验）。
