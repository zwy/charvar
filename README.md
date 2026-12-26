# 角色变体提示词生成器 charvar

本地运行的角色变体提示词工厂：输入一个「主体档案」，一键生成 N 条（默认 30）变体提示词。变体由**维度组合**（景别 × 朝向 × 表情）驱动，背景/光照按种子稳定随机，每条输出附带结构化元数据与训练 caption。

本模块只负责**生成提示词**，不负责出图；输出格式可直接被 ComfyUI 消费（Text Multiline 逐行粘贴，或 API 排队）。

> 抽离自 ComfyUI 工作流 `characterDataset_q21Chardatasetbuilder.json`（Character Dataset Builder – Q21），并修复其已知缺陷：拼接分隔符缺失导致 `camera.put them` 粘连、主体称谓硬编码、随机背景/光照不可复现、caption 未接线。

## 功能

- **生成**：选主体 + 预设 + 种子 → 30 条变体（可设条数/采样），表格逐条展示提示词、背景、光照、caption
- **主体档案 CRUD**：id/称谓/触发词/风格锁定/外貌锁定/服饰锁定/自由补充，支持粘贴 YAML 导入
- **历史记录**：每次生成存 SQLite，可回看、重新下载
- **导出**：TXT（每行一条贴 ComfyUI）、JSONL、captions.zip（`000_full_front.txt …` 与图片同名）、ComfyUI API 逐条入队
- **内置预设**：`q21_default_30`（原工作流 30 条，逐字保留）、`matrix_basic`（3 景别 × 8 朝向 + 6 表情的矩阵版）、`yoga_basic`（瑜伽动作 9 式：全身景别，角度/表情留空，由各条 text 自述观察方向）、`yoga_complete`（同上九式 + 手倒立/下犬式/侧板式/船式/屈膝头倒立共 14 式）；`q21_legacy_30`（残留旧版 30 条）已退役删除——动作库文本动作走自建库（见 docs/姿势库.md）

## 页面一览

| 页面 | 说明 |
|---|---|
| 预设 | 三步工作流：① 生图设置（主体 + 供应商 + 参数 + 参考图）→ ② 生成提示词（预设 + 模式）→ ③ 推送生图（单一按钮，结果表 + 导出） |
| 图片 | 给一段提示词直接出一张图（跨项目调用通路；五种生图模式：自由生图 + 单主体/双主体/人脸动作 + 换装） |
| 视频 | OpenRouter / 即梦视频直出（异步作业）；「最近生成」卡可一键「AI 文案」 |
| 放大 | 视频短边放大到目标档位（SeedVR2 超分 / FFmpeg 插值） |
| 语音 | OpenRouter TTS：文本 → 音频（同步，无轮询） |
| 配方 | 配方定义 / 运行 / 检查点续跑 |
| 主体档案 | 档案列表 + 详情表单 + 粘贴 YAML 导入 |
| 姿势 | 姿势库浏览 + 动作描述编辑（`role=pose` 参考图来源） |
| 服饰 | 服饰库浏览 + 文本层编辑 / 收藏（换装家族） |
| 人脸 | 人脸库浏览 + 收藏（`role=face` 参考图来源） |
| 历史记录 | 历次生成，查看 / 删除，导出链接长期有效 |
| 设置 | LLM / 主体图尺寸 / workflow / OpenRouter / 即梦 / 视频模型 |

## 预设页与网页交互约定

预设页的三步工作流细节、参考图三种来源与 role（分工）、页面分组与文案策略，是给编码代理的工作约定，**统一以仓库根 [AGENTS.md](AGENTS.md) 为准**——本 README 不再镜像那些内容（重复维护会漂移）。相关的细则文档：

- 生图参数档位（面板约定）：[docs/生图参数档位.md](docs/生图参数档位.md)
- 库组合拼装（图片页四种固定构成）：[docs/图片页库组合.md](docs/图片页库组合.md)
- 服饰家族 / 贴字 / 发型 / sticker：[docs/贴字与服饰预设.md](docs/贴字与服饰预设.md)
- 配方系统：[docs/配方系统.md](docs/配方系统.md)
- 视频放大：[docs/视频放大.md](docs/视频放大.md)、语音：[docs/语音通路.md](docs/语音通路.md)、即梦视频：[docs/即梦视频.md](docs/即梦视频.md)

## ComfyUI 配置（.env）

```env
COMFYUI_HOST=127.0.0.1
COMFYUI_PORT=8188
COMFYUI_TIMEOUT=180
COMFYUI_WORKFLOWS_DIR=./data/workflows
```

- `.env` 不进 git（`.env.example` 给模板）；已存在的环境变量优先。
- 请求一律绕过代理直连（trust_env=False），shell 的 `ALL_PROXY` 不影响内网调用。
- workflow 采用与 `shared/comfy_client` 相同的成对约定：`data/workflows/{name}.json` + `{name}.mapping.json`；mapping 格式见 `presets/workflows/comfy_mapping.example.json`（`mappings` 列表 + `output_nodes`）。
- 网页「预设页 → ① 生图设置 → ③ 推送生图」与 CLI 共用这套配置。
- 推送前可选择 `智能 / 1:1 / 3:4 / 4:5 / 16:9 / 4:3 / 9:16 / 2:3 / 3:2 / 21:9` 与 `1K / 2K`；`智能` 会按景别使用全身 `2:3`、胸像/头像/表情 `3:4`。
- **2K 用 Qwen-Image-2.1 官方像素**（面积恒定 ~4.2MP，如 16:9 = 2752×1536、1:1 = 2048×2048）——模型原生的就是这个尺寸；早期按「长边 2048」算的 2K 只有原生面积的 56%，图会糊。4K 档已下线：远超模型 2K 训练尺寸会丢提示词遵循度。

## OpenRouter 生图（可选）

除 ComfyUI 外还有第二条出图通路：直接调 OpenRouter 的在线生图 API，不用自建 workflow、不用排队。

```env
OP_API_KEY=sk-or-v1-******            # OpenRouter 凭据（生图/视频/语音/音乐/GIF 共用；不回退 LLM_API_KEY）
OP_BASE_URL=https://openrouter.ai/api/v1
OP_IMAGE_T2I_MODEL=meta/muse-image-2 # 默认模型（缺省也是它）
OP_IMAGE_TIMEOUT=300                 # 秒，可选
```

- 写 `.env`，或在网页「设置 → OpenRouter 凭据」填 Base URL / Key、在「OpenRouter 生图」填模型（DB 设置优先于环境变量）。Key 读接口永远掩码，留空 = 用环境变量。OpenRouter 凭据（`OP_BASE_URL` / `OP_API_KEY`，旧名 `OP_IMAGE_API_KEY`）是生图/视频/语音/音乐/GIF 共用的一套，与 LLM 的 `LLM_*` **完全分开、互不回退**。
- 网页「预设页 → ① 生图设置」切到 OpenRouter：画幅比例、分辨率/质量档位按当前模型的能力动态显示（模型不支持就整个不显示，避免给出选了也不生效的选项）；参考图取第 ① 步选的那几张，有参考图 = 图片编辑（`i2i` 组），无参考图 = 文生图（`t2i` 组）。第 ③ 步「推送生图」按这里的选择走 OpenRouter 通路。
- 网页「主体档案 → 档案图片」每个槽位卡片上有「用 OpenRouter 生成」按钮：跟 ComfyUI 的「生成」按钮并列，两条通路互不影响，槽位状态机和落盘位置完全一样（`data/subjects/{id}/{kind}.{ext}`）。两步流程也一致——先就绪「人物半身像＋三视图」，其余 4 种以它为参考图。槽位徽章会标出这张图是哪个后端出的（已生成（OpenRouter））。
- 模型清单在 `data/openrouter/api-response.json`（可点设置页「拉取模型清单」强制刷新）。**清单是参数能力的唯一标准**——每个模型的 `supported_parameters` 决定它能用哪些参数、用哪些枚举值。面板按它生成可选项。
- 产物落在和 ComfyUI 同一个目录（`data/generated/{run_id}/original/`），图片墙 / contact sheet / 合成视频全部复用；单条「重新生成」按上次用的通路（provider）重放。

限制（与 ComfyUI 的差异，先知道再用）：

- **没有负向提示词**：OpenRouter Images API 无此字段，推送面板不提供负向词栏。
- **只发模型清单声明支持的参数**：画幅优先走 `aspect_ratio` + `resolution`（模型声明了 `resolution` 枚举且 aspect 合法时，由 provider 按自己的档位算像素；muse-image-2 有 4,608,000px 面积上限），否则发像素 `size`（模型支持/未知时），否则只发 `aspect_ratio`；都没有就不发。缺省档位补模型默认：`meta/muse-image-2` → resolution **4K** + output_format **png**（各档同价 $0.01）；模型清单不支持的参数不发送。
- **参数会被自动降级**：provider 拒收某个参数时（实测 grok 声明支持 `quality` 但 provider 拒收），自动摘掉该参数重试，并记进 `data/openrouter/capabilities.json`，下次同一模型直接不发了。`size` 被拒则退到 `aspect_ratio`（画幅从像素精确退化为比例枚举）。
- **清单不是永远准**：`supported_parameters` 是目录级声明。muse-image 声明为空但实际接受 `size` / `aspect_ratio` / `resolution` / `output_format` / `seed`；反过来 grok 声明 `quality` 但 provider 拒收。**以清单为基准 + 探测修正**。
- **参考图按顺序对应**：勾选的参考图依次对应提示词里的 the first / second… reference image；提示词里的 `<imageN>` 标签会被替换成序数词（不替换的话模型会把字面标签画进图里）。没有参考图时指向句整段摘掉。只支持文生图的模型（如 `recraft/recraft-v4.1-flash`，清单里没有 image 输入）不发送参考图。
- **参考图统一压缩**：主体档案里的参考图普遍是 2.4–3.5MB 的全尺寸 PNG。统一压到长边 1536 / JPEG q88（带透明通道的先白底合成——直接转 RGB 会把透明变黑污染参考图），缓存到 `data/subjects/{id}/_ref_cache/`，**ComfyUI 上传和 OpenRouter 发送共用这一份**。实测 3460KB → 195KB，请求体 517KB → 283KB，出图耗时基本不变。
- **seed 不保证确定性**：同一 seed 两次请求可能返回不同的图（provider 侧不保证），「重新生成」不保证同种子出同图。
- **没有排队**：一次请求内并发 4 路同步出图。单价约 **$0.01/张**（muse-image）、$0.024/张（hy-image）；30 条约 $0.3。
- **分辨率档位可能无效**：muse-image 接受 `resolution` 但输出像素不变（1K 与 4K 同为 1920×1280），所以面板按清单隐藏该档位——清单没声明就不发。
- **输出格式**：默认请求 png（模型清单声明 `output_format` 且含 png 才发，没声明不发）。

## LLM 配置（可选）

「LLM 优化」生成模式与主体图「一键 AI 起草」需要一个 OpenAI 规范 chat completions 的 API；不配置则网页两处 LLM 功能不可用（经典模板模式不受影响）。

```env
LLM_BASE_URL=https://openrouter.ai/api/v1
LLM_API_KEY=sk-or-v1-******
LLM_MODEL=deepseek/deepseek-v4.1-flash
```

- 写 `.env`（不进 git，`.env.example` 是模板），或直接在网页「设置 → LLM」页填 Base URL / 模型 / Key——DB 设置优先于环境变量，改后重启生效。`LLM_*` 与 OpenRouter 凭据（`OP_*`）互不共用：LLM 可接任意 OpenAI 兼容供应商（如 Ollama Cloud），OpenRouter 通路只认 `OP_API_KEY` / 设置页「OpenRouter 凭据」。
- LLM 都要求返回 JSON：优先发 `json_schema`（strict 结构化输出），供应商不支持时自动降级 `json_object`；改写输出不设 max_tokens，截断时自动抢救已完整条目并对缺失条目缩批补调。

### 提示词语言（LLM 优化模式）

「生成 → 生成参数 → LLM 优化」面板里可选改写输出的语言（`llm_language`，API 字段同名）：

| 值 | 含义 | 实际行为 |
| --- | --- | --- |
| `any` | **不做强制性限制**（缺省） | 提示词里不写任何语言规定，输出语言由模型自行决定。实测：注入的规范材料本身是英文，多数情况仍出英文 |
| `zh` | 强制中文 | 让模型把视角规范、背景光照、framing_guard、参考图锚定句这些**英文材料译写成中文**再采用 |
| `en` | 强制英文 | 旧行为，逐字抄英文材料（系统提示词与旧版逐字一致） |

**为什么中文模式值得用**：改写管线注入的材料全是英文（视角规范句、背景/光照池、锚定句都是英文），所以英文改写出来的提示词很长——实测同一条 3 变体预设下英文版 1656–2538 字符，而中文版只有 527–636 字符。**即梦 text2image 上限 1592 字符**，英文版会被 `dreamina_image.validate_prompt` 直接拒掉（白扣一次提交费），中文版稳过。即梦是中文原生后端，中文提示词也更贴合。

- 变更只影响 LLM 模式的改写提示词，不动经典模板模式。
- 带字表情包预设（`chat_replies`，中文文案由程序按原文追加）**强制按英文改写**——LLM 段一旦输出中文就会被 sticker 禁字规则判为不合格。此时选「中文」会被忽略，并在 run 的 `warnings` 里给出声明。
- caption 列不受影响，仍是英文训练格式。

## 安装

```bash
python3 -m venv .venv                          # 建议建 venv：CLI 与 start.sh 都按它找解释器
.venv/bin/python -m pip install -r requirements.txt   # 项目根目录执行
brew install ffmpeg                           # 可选：合成视频需要（macOS Homebrew）
cp .env.example .env                          # 填 LLM_API_KEY 等（.env 不进 git，改完要重启）
```

完整部署步骤（前置条件、参考库初始化、首次检查清单、已知问题）见 **[部署指南](docs/部署.md)**。

## 启动 / 停止

```bash
./scripts/start.sh            # 后台启动（screen 会话 charvar-8710），打开 http://127.0.0.1:8710
./scripts/stop.sh             # 停止；./scripts/stop.sh 9000 可停指定端口
CHARVAR_WEB_PORT=8799 ./scripts/start.sh   # 换端口多开；停止时同款环境变量或传端口参数
```

- `start.sh` 优先用仓库内的 `.venv/bin/python`，没有 venv 才退回系统 `python3`；
  `install_cli.sh` 生成的 `~/.local/bin/charvar` 同理。
- `CHARVAR_WEB_PORT`（默认 8710）：`start.sh` / `stop.sh` 只认 shell 环境变量；`python3 -m web.app` 前台模式也会读 `.env` 里的该键。换端口建议统一用 `CHARVAR_WEB_PORT=8799 ./scripts/start.sh`。
- stop.sh 优先按 PID 文件停止，再按「端口 + 本仓库 cwd」安全匹配进程，不会误杀无关进程；无论哪种路径命中都会顺带清理同名 screen 会话。
- 手动前台运行 / 热重载开发：

```bash
python3 -m web.app                             # 前台运行（export CHARVAR_WEB_PORT=8710 换端口）
uvicorn web.app:app --reload --port 8710       # 热重载（先 stop.sh 释放端口）
```

- 改了 Python 代码（`charvar/**`、`web/app.py`）后必须重启才生效；只改 `web/static/**` 刷新页面即可。
- 服务只监听 `127.0.0.1`。日志：`/tmp/charvar-web-8710.log`（端口跟随 `CHARVAR_WEB_PORT`）。

## 命令行

```bash
python3 -m charvar.cli subject add presets/subjects/silver_witch.yaml   # 建档＋同目录 <id>.md 模板一起入库（--overwrite 覆盖）
python3 -m charvar.cli subject list | show <id> | remove <id>
python3 -m charvar.cli presets list | show <name> [--limit N]
python3 -m charvar.cli gen --subject silver_witch --preset q21_default_30 --seed 42 --out ./out
#  → out/silver_witch_42/prompts.txt / prompts.jsonl / captions/000_full_front.txt …

# sampling：all（默认顺序）/ first（前 N 条）/ random（按种子抽取）
python3 -m charvar.cli gen -s silver_witch --count 10 --sampling random --seed 1

# 推送 ComfyUI：--workflow 用 data/workflows 里的名称（或 workflow JSON 路径）
# 默认只排队并记录 prompt_id；--wait 会轮询每条直到完成并记录输出文件名
python3 -m charvar.cli gen -s silver_witch --format comfyui --workflow <name> --count 30
python3 -m charvar.cli gen -s silver_witch --format comfyui --workflow <name> --wait --count 3
```

`pip install -e .` 后上述命令可用 `charvar …` 直接调用。同一 CLI 还带其余通路（细节见各自 docs 与 `--help`）：

```bash
charvar image comfyui|openrouter|dreamina   # 单图（见下方「图片页（跨项目调用）」）
charvar video openrouter|dreamina           # 短视频（异步作业；--timeout 阻塞轮询）
charvar upscale comfyui|ffmpeg              # 视频放大（SeedVR2 画质修复 / FFmpeg 插值）
charvar tts openrouter                      # 文本 → 语音（同步）
charvar recipes list|run|status             # 配方执行（--continue 续跑检查点）
charvar pose action|prompt|describe         # 姿势库动作描述（docs/姿势库.md）
charvar costume prompt|import               # 服饰库（docs/服饰库.md）
charvar costume convert <提示词> --display ghost|flat_lay --image <服装图>  # 服装图+提示词 → 幽灵/平铺制图提示词
charvar face import|list                    # 人脸库（docs/人脸库.md）
charvar overlay <run_id> --overlay <preset> # 贴字（docs/贴字与服饰预设.md）
charvar extract <帖子原文.txt>               # 帖子原文 → 提示词卡片（title/tags/raw_prompt/keypoints_prompt）
charvar extract --image <图片>                # 图片没有提示词 → 反推同结构提示词卡片（需视觉模型；可重复 ≤4 张多角度合并）
charvar classify <payload.json>             # 帖子/提示词 → 结构化分类（docs/帖子分类.md）
charvar polish <payload.json>               # 参考图编辑指令润色（docs/提示词标准与润色.md）
charvar prompt apply-standard <payload.json> # 提示词按标准改写（docs/提示词标准与润色.md）
charvar subject sheet <kp/raw/卡片.json>     # kp/raw → 主体设定图提示词（四/六视图，docs/角色设定图提示词.md）
```

## 帖子提取与分类（extract / classify）

几条给 agent / 下游项目用的纯 LLM 通路，都**不落 DB、不落 runs 表**，stdout 直接打印 JSON，LLM 默认链同设置页 > env：

- `charvar extract <帖子原文.txt>`：从混着闲聊 / hashtag 的帖子原文里提取可复用提示词，出卡片
  （`title` / `tags` / `kind` / `raw_prompt` 原文 / `keypoints_prompt` 全中文结构化）；
  原文无提示词报错退出。`--signature remove|replace|keep` 控制签名/落款处理（缺省 remove）。
  **图片没有提示词时**用 `--image <图片>` 反推同一套 5 字段卡片（`raw_prompt` 是新写的完整提示词，
  `--lang en|zh` 选语言，缺省英文；需视觉模型，可用 `--model` 指定）。`--image` 可重复传
  **≤4 张**（同一对象的不同角度/局部细节），合并成一条完整提示词。细则见
  [docs/提示词提取.md](docs/提示词提取.md)。
- `charvar classify <payload.json|->`：给「帖子原文 + 已提取提示词 + 代码线索」出分类标签
  （`post_type` / `model`（只认正文明确提及）/ `subject` / `style` / `layout` / `needs_reference` /
  `ratio_orientation` / 10 维 `facets` 等），输出经确定性清洗可直接落库；当前调用方是 hot-engine 的
  `x-post/tools/classify_post.py`（写 `post_analysis` 表）。字段、校验与枚举同步规则见
  [docs/帖子分类.md](docs/帖子分类.md)。

两者都已写进 `skills/charvar-skill`（CLI 用法见 skill 的 `references/cli.md`）。

同一族还有两条（细则见 [docs/提示词标准与润色.md](docs/提示词标准与润色.md)）：

- `charvar prompt apply-standard <payload.json|->`：原提示词 + 1~N 条标准（同一维度一条，可同时改多个维度）
  → LLM 只改写指定维度、其余逐字保留，输出 `{prompt, summary, changes}`；调用方是 hot-engine 的
  `x-post/tools/standard_apply.py`（标准模块）。
- `charvar polish <payload.json|->`：把「底图 + 参考图」的编辑出图指令润色得更清楚、更可执行
  （图号引用原样保留、设定图参考不照搬排版），输出 `{"prompt": "..."}`；调用方是
  `x-post/tools/mix_prompt.py --llm`（MIX 编辑指令）。


## 角色设定图提示词（subject sheet）

给 agent / 下游项目用的纯 LLM 通路，**只出提示词、不出图**，不落 DB、不落 runs 表：把一段带场景的
成图提示词（x-post 的 `keypoints_prompt` / `raw_prompt` 或 `charvar extract` 的卡片 JSON）改写成一张
**主体角色设定图**文生图提示词——默认**四视图**（左侧放大正面半身像 + 右侧正面/侧面/背面三个全身），
`--views 6` 可选**六视图**（两行三列：上排正面/侧面/背面三个全身 + 下排正面/侧面/背面三个半身像，
纯白/浅灰无缝背景）。

```bash
charvar subject sheet kp.txt                           # stdout 只输出提示词，编辑说明写 stderr
charvar subject sheet card.json --views 6 --json       # prompt/filled/removed/assumptions/warnings/requirement
charvar subject sheet kp.txt --image orig.jpg          # 原图垫给多模态 LLM 当视觉事实（不进成稿）
charvar subject sheet kp.txt --requirement "不穿鞋"     # 用户补充要求（可重复，最高优先级）
```

- LLM 保留身份/服装/配饰/画风事实（人设相关的墨镜/头盔等一律保留；服装须正常穿好，不留滑落/抱在手里），
  去掉场景/摆拍动作/手持道具/镜头构图/氛围光影/滤镜 CCD 低画质词；补全按场景补鞋袜（泳装/内衣/睡衣
  赤足），不改变服装类别与暴露度；优先级：用户补充要求 > 角色档案 > 原图 > 原提示词。
  `--requirement` 可写加道具、换衣服、改鞋/不穿鞋、摘墨镜、改画风等，非必填。
  `--subject` 可挂主体档案作人设约束。
- 出图建议画幅：四视图 `--aspect 16:9`、六视图 `--aspect 4:3`（三列两行每格近方形）。
- 版式规则、软告警与实测经验见 [docs/角色设定图提示词.md](docs/角色设定图提示词.md)；
  CLI 用法同步在 `skills/charvar-skill`。

## 图片页（跨项目调用）

给一段提示词直接出一张图 —— 不进主体档案槽位、不跑预设批量、不进生成历史。
给本项目之外的项目 / 其他 agent 用。

```bash
# ComfyUI（本机或局域网）
charvar image comfyui --prompt "a red apple on a wooden table" --aspect 1:1 --out out.png

# OpenRouter（在线）
charvar image openrouter --prompt "a red apple on a wooden table" --aspect 1:1 --out out.png

# 带参考图（最多 4 张，按序对应提示词里的 <image1>…）
charvar image comfyui --prompt "same character, different pose" --ref ref.png --out out.png

# 长提示词走文件（- 表示读 stdin）
charvar image openrouter --prompt-file prompt.md --out out.png

charvar image models    # 列 OpenRouter 可用模型
```

- `--seed` 默认 `0`（同提示词每次出同一张图）；要新图就换种子。
- `--out` 给的是最终产物（后缀与内容一致，不一致时自动转格式）。
- 不给 `--out` 时产物落 `data/generated/adhoc/{时间戳}/`（图 + 缩略图 + `manifest.json` 记录完整请求）。
- 命令可全局调用：`./scripts/install_cli.sh` 装到 `~/.local/bin/charvar`（`scripts/start.sh` 会顺带装）。

跨项目用还有两个 skill（`./scripts/install_cli.sh` 一次装全）：

- `skills/charvar-skill/`：按提示词实际出图（ComfyUI / OpenRouter / 即梦），装到 `~/.claude/skills/` 后，
  Claude Code 在任何项目里都能调用这条生图通路。
- `skills/character-forge/`：角色开发与提示词资产化 —— 全身正面定妆 → 同图半身＋正侧背设定板 →
  自包含「角色提示词资产文档」。**它不出图**，默认由你自己出图并反馈；要代出图就转 `charvar-skill`。

### 网页入口

网页顶栏「图片」页签是同一条通路的图形界面（后端 `/adhoc/*`，代码走同一个
`charvar/adhoc.py`）：选后端（ComfyUI / OpenRouter）、画幅、分辨率、种子，
写提示词，加参考图（上传本地图，或直接从主体档案里挑已就绪的档案图），出图后
显示结果并可下载原图 / manifest.json。「自由生图」之外的四种模式（单主体动作 /
双主体动作 / 人脸动作 / 换装）由页面从姿势库、人脸库、服饰库选条目后调
`POST /adhoc/compose` 自动拼装提示词——语义与 CLI 的 `charvar pose prompt` /
`charvar costume prompt` 同源，见 [docs/图片页库组合.md](docs/图片页库组合.md)。
页面下方是「最近生成」墙（搜索 / 供应商 / 收藏 / 隐藏失败筛选），条目可以「复用提示词」再改。

## 预设

YAML 预设放 `presets/actions/`（动作预设的唯一归属目录；完整布局与命名规范见 `presets/README.md`），两种类型：

- `type: list`：逐条 `variants` 写死（原工作流 30 条逐字保留）。缺省 framing/angle/expression 会由 id 解析（`full_l45` → full+l45；`expr_smile` → head+front+smile）。
- `type: matrix`：`dimensions` 定义维度文案，`rules` 按顺序做笛卡尔积（`"*"` = 该维度全量），`exclude` 按维度取值排除（`{angle: back, expression: "*"}` 只排除「背面 + 表情」组合）。

背景/光照用 `presets/wildcards/backgrounds_v1.yaml` / `lighting_v1.yaml`（`items` 列表），也可在任意变体文本内使用 Impact Pack 风格的 `{a|b|c}` 内联通配符（按条目种子稳定展开）。

预设根字段 `subject: <id>` 标归属主体（省略 = 通用预设），网页预设下拉按「通用 / 主体专属」分组。

变体可带结构化字段：`framing`（full/chest/head）、`angle`、`expression`（表情）、`pose`（体式/动作，独立于表情语义），后两者分别写进 caption。

预设根字段 `preferred_aspect_ratio`（如 `'4:3'`）声明出图画幅：智能画幅按它出图，不按景别推导；UI 手选的比例仍然优先。**画幅值必须加引号**——YAML 会把未加引号的 `4:3` 读成 sexagesimal 数字。

### 服饰家族与贴字

服装是独立的**服饰家族**（住在服饰库 DB：`costume_items` 条目 + `costume_prompts` 文本层，不进主预设下拉；仓库镜像 `presets/costumes/<source>/<item>.yaml`）。出图请求叠服饰即与动作预设做**笛卡尔积**，变体 id = `{outfit_id}__{pose_id}`；服饰段固定排在提示词**第一句**，LLM 优化模式下走独立通路（分列喂给模型 + 程序兜底补写，防止把服装段当「参考图自带服装」丢弃）。

同一条流水线还包括**贴字**（`presets/overlays/*.yaml`，PIL 确定性后处理）与**发型预设**（`presets/hairstyles/`）；带字表情包（sticker）是提示词驱动的另一套机制。字段、换装策略（`subject_policy`）与完整规则见 **[docs/贴字与服饰预设.md](docs/贴字与服饰预设.md)**。

## 主体档案

档案分两处：`presets/subjects/*.yaml`（随仓库走的样例档案，`charvar subject add <file>` 建档）与 SQLite `subjects` 表（实际生效的档案）。每份档案还能带一份**全场景通用提示词模板**（Markdown，存 `subject_templates` 表），作为 LLM 起草角色提示词时的参考资料。

档案与模板是**两张表**，`charvar subject add` 会把档案同目录的同名 `<id>.md` 模板一并入库（`--template` 可指定别的路径；找不到模板时告警）。模板也能用网页「主体档案 → 编辑模板」或「从 .md 文件载入」维护。

**两张表都入库才算导入完整** —— 只改 `presets/subjects/` 下的文件而不入库，网页与出图仍读 DB 里的旧档案，新文案不生效。仓库 → DB 的完整步骤见 [docs/主体档案.md](docs/主体档案.md)。

仓库内置档案：

| id | 角色 | 媒介 |
|---|---|---|
| `autumn_birch_girl` | 秋日枫林女孩 | imaishi 风格手绘漫画 |
| `mustard_cap_girl` | 黄帽红夹克女孩 | 二维手绘漫画 |
| `yoga_teacher` | 瑜伽老师 | 自然真实摄影 |
| `silver_witch` / `silver_girl_v1` | 银白女巫 / 银白女孩 | 水彩混合媒介 |
| `tvelo_illustration` / `tvelo_photoreal` | 缇珞（星际迷航同人 OC） | 插画版 / 真人版 |
| `pingpong_kid_v1` / `pingpong_kid_v2` | 乒乓小子 | 极简平涂 / 数字绘本 |
| `black_cat_v1` / `black_cat_v21` | 黑白燕尾服猫 / 黑白猫 | 水彩混合媒介 |

锁定项（`style_lock` / `identity_lock` / `outfit_lock`）是**英文**条目：每条会被拼成一句 `Maintain ...`，再与 `extra` 一起进主提示词。中文锁定项会让生成的提示词中英夹杂。

> `autumn_birch_girl` 与 `mustard_cap_girl` 是同一角色的两份资产文档（都源自同一张海报参考），按用户决定拆成两份独立档案：二者在**右手手套、包的肩侧（左肩 vs 右肩）、耳钉侧、帽上皮质标牌**上互相矛盾，各自只对自己的模板负责，不互相继承。

## 可复现与子种子

- 同一档案 + 同一预设 + 同一种子 → 输出完全一致；
- 每条变体的子种子 = `sha256(f"{seed}:{variant_id}")` 前 8 字节，**增删变体不影响其他条目的背景/光照**（与原 Impact Pack 按行自增的方式不同，这是刻意的改进）；
- 全程不使用全局 `random`。

## caption 规则

```
{trigger_word}, {framing_tag}, {angle_tag}[, {pose_tag}], {expression_tag}, {background} background, {lighting_short}
例：sw1tch, full body, three-quarter view from left, gray background, soft natural window light
```

- `lighting_short` 取逗号前的短句；
- angle ∈ {l135, r135, back} 时省略表情标签；
- `pose`（体式/动作标签）写在角度之后、表情之前，映射取 `caption_tags.pose`；
- 标签映射可用预设 `caption_tags` 字段覆盖。
- **caption 标签一律用英文**（`tree pose` / `warrior II pose`）：caption 是训练标签，中英夹杂会污染训练信号。

## ComfyUI 集成

- 推送前端已内置比例与分辨率：`智能 / 1:1 / 3:4 / 4:5 / 16:9 / 4:3 / 9:16 / 2:3 / 3:2 / 21:9` + `1K / 2K`；2K 走 Qwen-Image-2.1 官方像素（面积恒定 ~4.2MP）。`智能` 会按景别使用全身 `2:3`、近景 `3:4`。

- **模式 A（零改动）**：`prompts.txt` 每行一条完整提示词，直接贴进原工作流的 `Text Multiline`（把 Master Prompt 清空、wildcard 节点旁路），队列次数 = 行数。
- **模式 B（API 排队，推荐）**：workflow 用 ComfyUI「导出 (API)」保存到 `data/workflows/{name}.json`，并写同名 `{name}.mapping.json` 指明注入节点（示例见 `presets/workflows/comfy_mapping.example.json`）。`filename_prefix` 默认写成 `{subject}_{index:03d}_{variant_id}`，与 captions 文件一一对应；逐条 `POST /prompt`，返回的 `prompt_id`（以及 `--wait` 时的输出文件名）记入 SQLite `comfy_prompts` 表，供后续关联图片与 caption。
- 连接检查：`GET /comfy/status`（网页面板「检查连接」）；队列记录：`GET /runs/{run_id}/comfyui`。
- 已验证链路：charvar → ComfyUI（0.40.0 / win32），单条排队 → 轮询完成 → 拿到输出文件名；`192.168.x.x` 属于你的本地网段，请自行替换。
- 支持 `aspect_ratio` + `resolution`：比例可选拍档里的 `auto / 1:1 / 3:4 / 4:5 / 16:9 / 4:3 / 9:16 / 2:3 / 3:2 / 21:9`，分辨率支持 `1k / 2k`（2K 为 Qwen 官方像素，面积恒定 ~4.2MP）；`auto` 按景别自动用 2:3（全身）或 3:4（胸像/头像/表情）。

## HTTP API（127.0.0.1:8710）

下表只列**生成工作流**（预设批量出图）的核心端点。其余通路的端点——图片 `/adhoc/*`（含 `POST /adhoc/compose` 库组合）、视频 `/videos/*`（含 `GET /videos/{id}/status` 与 `POST /videos/{id}/copy`）、语音 `/tts/*`、放大 `/upscale*`、三库 `/pose*` `/costume*` `/face*`、配方 `/recipes*`、语音合成 `POST /audio/speech`——见 `charvar/api.py` 顶部与 `web/static/nav.js`，页面与端点的对应关系由 `docs/` 各细则文件说明。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/presets` | 预设列表（名称/类型/条数） |
| GET | `/presets/{name}?expand=false` | 预设详情（可展开变体列表） |
| GET/POST/PUT/DELETE | `/subjects[/{id}]` | 主体档案 CRUD |
| POST | `/generate` | body = GenerateRequest（可带 `references` 参考图规格），返回 GenerateResult，自动存历史 |
| GET | `/runs`、`/runs/{run_id}`、`DELETE /runs/{run_id}` | 历史记录 |
| GET | `/runs/{run_id}/export?format=txt\|jsonl\|captions_zip` | 导出（`&download=1` 触发下载） |
| GET/POST | `/runs/{run_id}/comfyui` | 查看 ComfyUI 提交记录 / 逐条入队（`workload` + 可选 `wait` / `references`） |
| POST | `/runs/{run_id}/openrouter` | 推送 OpenRouter 在线生图（`aspect_ratio` / `resolution` / `quality` / `references` / `reference_kinds` / `model`），并发 4 路同步出图 |
| POST | `/runs/{run_id}/dreamina` | 推送即梦出图（`aspect_ratio` / `resolution` / `references`），走本机 `dreamina` CLI |
| GET | `/openrouter/models` | OpenRouter 可用生图模型清单（`?refresh=1` 强制重新拉取） |
| GET | `/openrouter/capabilities` | 某模型的参数能力（按模型清单推导，供面板动态生成可选项） |
| GET | `/comfy/workflows`、`/comfy/status` | workflows 目录清单 / ComfyUI 连接检查 |
| POST | `/runs/{run_id}/sync-outputs` | 按 ComfyUI history 同步输出图，生成缩略图和 contact sheet |
| GET | `/runs/{run_id}/images` | 图片墙数据（本地原图/缩略图/sheet 状态） |
| GET | `/runs/{run_id}/comfy-image/{item_index}` | 单条输出图（优先本地资产，缺失时代理 ComfyUI） |
| GET | `/runs/{run_id}/assets/{scene}/{filename}`、`/runs/{run_id}/sheets/{kind}` | 本地原图/缩略图/拼图资产 |
| POST | `/runs/{run_id}/contact-sheet` | 手动生成 `contact_sheet.png` |
| POST | `/subjects/{subject_id}/images/{kind}/generate-openrouter` | 档案图片槽位走 OpenRouter 出图（`prompt` / `seed` / `aspect_ratio` / `resolution` / `model` / `quality`），同步返回固化后的槽位 |

## 数据文件

| 路径 | 说明 |
|---|---|
| `data/charvar.db` | 主体档案、生成记录、comfy_prompts（JSON 全量存储，可整库备份） |
| `data/workflows/` | ComfyUI API workflow + mapping 成对文件（README 说明约定） |
| `data/poses/` `data/costumes/` `data/faces/` | 用户本地参考图目录，不随本仓库分发。用户可导入自行制作、合法取得或已获授权的素材；第三方素材的来源与使用限制见下文“第三方素材与使用边界”。 |
| `out/` | CLI 默认输出目录（`--out` 可改） |
| `presets/` | YAML 预设（`actions/`）、通配符、主体档案样例、服装/贴字/视频/配方预设（规范见 `presets/README.md`） |

删除 `data/charvar.db` 即重置（预设是代码外文件，不受影响）。

## 目录结构

```
charvar/            核心包：models/preset_loader/wildcard/composer/caption
│                   exporters（txt/jsonl/captions/comfyui）/storage/api/cli
│                   adhoc（单图）/adhoc_video/adhoc_tts/adhoc_upscale/adhoc_compose
│                   recipes/casting/sticker_policy/social_copy/poses/costumes/faces
presets/            actions/（动作预设）+ wildcards/ + subjects/ + costumes/ + hairstyles/
                    + overlays/ + video/ + recipes/ + workflows/（规范见 presets/README.md）
web/                web/app.py（uvicorn 启动）+ web/static/（无构建步骤）
tests/              pytest：逐字一致性/可复现/子种子/拼接/矩阵/导出/API/adhoc/CLI
scripts/            start.sh / stop.sh（默认端口 8710）/ install_cli.sh（装全局 CLI + skill）
skills/             charvar-skill（出图/出视频）+ character-forge（角色开发与资产文档）
```

## 测试

```bash
.venv/bin/python -m pytest -q
```

覆盖：`q21_default_30` 与原 JSON 逐字一致、matrix 30 条 id 唯一且顺序稳定、同种子完全相等、删除变体不影响其他条目背景/光照、无 `.`/`..`/双空格/花括号残留、`subject_noun=man` 不出现 woman、ComfyUI payload 注入与 filename_prefix 唯一、API 冒烟。

## 致谢

- [Character Dataset Builder - Q21](https://civitai.red/models/2719177/character-dataset-builder)（作者 [AirbagGuy](https://civitai.com/user/AirbagGuy)，Qwen 2.1 Workflows）——本项目的提示词生成体系抽离并改造自该 ComfyUI 工作流：`q21_default_30`（V1 30 条变体）与 `q21_v2_30`（V2 30 条）的逐条文本、景别/朝向/表情编排与参考图分工结构均逐字保留自其 Text Multiline 设计，并在此之上修复了分隔符缺失、随机不可复现、caption 未接线等已知缺陷（见文档开头）。
- 原工作流 JSON 文件不随本仓库分发（第三方产物，版权归原作者）；预设文本的回归测试以 sha256 基准锁定逐字一致性，仓库内不保留其文件副本。

### 第三方参考资源

本项目提供本地参考图管理与使用功能。以下链接用于标明第三方资源来源，
不表示本项目获得其图片的托管、镜像、再分发或批量获取授权。
本项目与以下站点及其运营者不存在隶属或官方合作关系；列出来源不代表作者为本项目背书。

#### 姿势与服饰参考资源

作者：ギア（[@giaaibusi](https://x.com/giaaibusi)）。

- [ポーズ集 POSE-DB-01](https://ai-pose-gallery.pages.dev/)：人偶线稿姿势参考。
- [ポーズ集 depthデータベース POSE-DB-02](https://ai-pose-depth-gallery.pages.dev/)：深度图姿势参考。
- [衣装集 COSTUME-DB-01](https://ai-costume-gallery.pages.dev/)：AI 生成的架空服饰参考。

截至 2026-11-02 本项目核对时，上游公开规则包括：

- 允许免费用于作品制作，包括商用、编辑和参考利用。
- 禁止图片数据本身的再分发、转载和转售，包括原尺寸及加工后的图片。
- 禁止批量下载，包括通过工具等自动获取；允许逐张用于生成参考。
- 其他用途限制及无保证说明，以各原站“注意点”为准。

本项目不将“商用利用 OK”“编辑、二次利用 OK”解释为允许图片再分发
或批量下载，也未确认取得覆盖上述行为的额外授权。
请在使用前查阅原站当前规则；本说明仅为摘要，不取代原站条款。

#### 人脸参考资源

运营者：あぎ（[@agi_aibusi](https://x.com/agi_aibusi)）。

- [AIモデル顔データベース](https://ai-portrait-gallery.pages.dev/)。

截至 2026-11-02 本项目核对时，该站标示 CC0 1.0，
同时请求使用者不要再分发、转载图片数据，并列有其他使用注意事项。
CC0 标示与站方“不再分发”的请求在此分别记录，不将该请求表述为 CC0 的附加许可条件。

本项目不随仓库分发该站图片。使用者应自行阅读其“利用ルール”
及 CC0 原文，确认具体使用方式涉及的权利和限制。

## 第三方素材与使用边界

### 项目提供的内容

本项目提供软件代码、本地素材管理及相关工具，不随 Git 仓库分发上述第三方图库图片。

`data/poses/`、`data/costumes/`、`data/faces/` 是本地素材目录，
目录名称、导入接口及兼容能力不代表相应素材已获授权，
也不表示用户必须获取上述第三方图库才能使用本项目。

本项目的软件许可证不授予任何第三方素材的下载、复制、公开展示、
再分发或商业使用权利。

### 用户自行获取与使用

用户自行决定导入哪些素材、从何处取得素材，以及如何使用素材。
对于用户主动在其运行环境中执行的本项目下载工具，
下载请求由该运行环境直接发送至素材来源，文件保存于本地目录。
项目维护者不接收或转发该下载请求，不代为托管下载所得图片，
也不提供第三方图片镜像或下载包。

用户应在获取和使用前自行确认：
- 对素材及其获取方式具有必要授权或其他合法依据；
- 遵守适用法律及相关来源的有效使用规则；
- 不将“公开可访问”“免费下载”或“注明来源”视为自动获得批量获取、
  再分发或其他未明确授予的权限。

仅在本地使用、由用户手动启动工具，或声明不用于商业用途，
均不应被理解为自动免除相关来源对获取方式的限制。

### 下载工具的适用范围

仓库中的下载工具不会替代素材来源的授权。
仅应在相关来源允许相应获取方式，或用户已取得必要许可的范围内使用。

对于明确禁止批量下载或自动获取的来源，请勿使用本项目工具执行此类操作。
如某个下载脚本与上游当前规则存在冲突，该脚本的存在不表示该用途获准，
也不构成项目维护者对该用途的推荐或授权。

### 责任说明

用户应对其自主选择的素材来源、获取操作及后续使用承担依法应由其承担的责任。
在适用法律允许的范围内，本项目不对第三方素材的可用性、
权利状态或特定用途适用性作出保证。

本说明旨在明确软件提供者、素材来源与使用者的行为边界，
不排除或限制任何依法不得排除或限制的责任。

### 权利与来源反馈

如相关作者或权利人认为本项目中的来源说明、索引、示例或工具
与其权利或使用规则存在冲突，请通过 GitHub Issue 联系维护者。
维护者将核实并视情况更正说明、调整或移除相关内容。

## 许可证

- 本项目代码与配置按 [MIT License](LICENSE) 发布（`Copyright (c) 2026 zwy`）。
- q21 系预设中逐字保留的原工作流变体文本不属于本许可证覆盖范围，版权归原工作流作者。
- 本项目的 MIT License 不覆盖第三方素材，也不因本项目提供本地目录、
  索引、适配或工具而授予任何第三方素材权利。
- 姿势、深度图与服饰参考资源的来源及当前使用限制，
  见[第三方参考资源](#第三方参考资源)；本项目不声称拥有其图片再分发或批量获取授权。
- 人脸参考站当前标示 CC0 1.0，并另有不再分发图片的请求及其他使用说明；
  本项目不随仓库分发其图片。具体权利状态应结合原站说明及 CC0 原文核对。
- 用户自行导入或获取的素材不因存放在本项目目录中而自动适用 MIT License。
