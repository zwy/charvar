# AGENTS.md

本仓库给编码代理的工作约定。**只写当前有效的规则**——不记版本历史、不记改了什么、不记日期。
历史在 git log 与各包自己的 `manifest.json` 里。

## 启动 / 重启 / 停止

- 启动：`./scripts/start.sh`（后台，端口 `CHARVAR_WEB_PORT`，默认 8710，仅监听 127.0.0.1）
- 停止：`./scripts/stop.sh`（默认 8710；只杀 `python3 -m web.app` 的本仓库进程）
- 没有热重载：改了 `charvar/**`、`web/app.py` 或直接改环境变量后必须先停再起；只改 `web/static/**` 刷新页面即可。
- 后台启动用 screen 会话 `charvar-8710`；stop.sh 优先读 `.charvar-web-8710.pid`，否则按端口 + 本仓库 cwd 匹配。
- 手动验证：`curl -s --noproxy '*' http://127.0.0.1:8710/api/version`
- `start.sh` 顺带跑 `scripts/install_cli.sh`（幂等，见「仓库里的 skills」）；失败不阻断启动。

## 姿势库

- 参考图第四来源 `pose_id`+`angle`+`source`（细则见 `docs/姿势库.md`）：线稿 pose-db-01 / 深度图 pose-db-02 同 id 分键（新库/自建进 `POSE_SOURCES`）；**role=pose 只锚姿势不锚身份**，尾句按 display_type 分线稿/深度版；图库为本地素材；描述/收藏用户层重灌不碰；整页/弹层共用 posegallery.js。
- CLI：`charvar pose action <id> [--angle 视角] --set '描述'`（空串=清除）、`charvar pose prompt <id> --subject <主体>` 直通出图、`charvar pose describe` LLM 批量起稿（source=ai_draft）；库灌入/浏览 `charvar pose import|list`。

## 服饰库

実写版 costume-db-01/动漫版 costume-anime-db-01 多源（`COSTUME_SOURCES`；
细则见 `docs/服饰库.md`）；**裸 item 引用写全 `source/item`（id 两站重叠）**。换装语义（`subject_policy.clothing`）：`replace`（缺省）/ `add` 叠加 / `keep`；服饰文本三层 keywords / prompt_text（服饰段）/ ref_prompt（制图提示词），**站点 keywords
逐字不可改**；网页可编辑文本/策略/收藏/重生成（自建）。

## 人脸库

face-db-01（AIモデル顔データベース，运营 あぎ；CC0 但站方请求图像数据不再配布 →
**不随仓库分发**；见 `docs/人脸库.md`）：face=锚脸 /
styling=锚脸+发型+服装（section 随条目存，锚定分句 `face`/`face_styling` 二选一）；
参考图 role=`face`；浏览 `/faces` 与「人脸」页签；收藏
`face_favorites` 用户层重灌不碰；新库/自建进 `FACE_SOURCES`。

## 图片页（跨项目调用）

`charvar/adhoc.py` 是「给一段提示词出一张图」的独立通路：不进主体档案 6 槽位、不跑预设批量、不落 runs 表。

- CLI：`charvar image comfyui|openrouter|dreamina|models`（flags 见 `-h`；`dreamina` 没有 `--seed`，即梦不暴露）。产物默认落 `data/generated/adhoc/{id}/`（图 + 缩略图 + manifest.json）。
- **网页入口**：顶栏「图片」页签（`web/static/adhoc.js`），后端 `/adhoc/*`（`charvar/api.py`）。走的是**同一个** `charvar/adhoc.py` —— 网页与 CLI 是同一套参数语义、同一套落盘、同一份 manifest。改动 `charvar/adhoc.py` 的参数名或输出格式时，CLI、网页、skill 三处都要同步。
- 网页的参考图只认三种来源：上传暂存（`/adhoc/references`）、主体档案里已就绪的档案图、图片页「最近生成」的原图（spec 带 `run_id`；run_id 过该模块自己的严格正则，文件名由服务端从该 run 的 `original/` 目录按落盘布局定 —— 浏览器永远不给路径）。**不接受任意路径** —— 那是把文件读权限开给了浏览器。
- 本项目外的项目/其他 agent 也调它；参数名与输出格式是对外契约，改动要兼容。
- **库组合**：图片页五种生图模式（自由生图 = 平铺参考图手写锚定句；单主体动作/双主体动作/人脸动作/换装 = 固定槽位 → `POST /adhoc/compose`，`adhocflow.js` + `charvar/adhoc_compose.py`）。拼装**只做编排**，文案一律来自 `pose_prompt.build_prompt` / `build_costume_prompt`（与 CLI 同源，别在拼装层另造锚定句）；约束与同步细则见 `docs/图片页库组合.md`。
- **放大**：`charvar upscale` CLI + 「放大」页签（`charvar/adhoc_upscale.py`）：视频短边 / 图片长边放大（SeedVR2 / FFmpeg，2K/4K 画幅表），不落 runs 表；见 `docs/视频放大.md`、`docs/图片放大.md`。

### 视频

`charvar/adhoc_video.py` 是「给一段提示词出一段视频」的同构通路，双供应商：OpenRouter
（`charvar/openrouter_video.py`）与即梦（`charvar/dreamina_video.py`，细则见 `docs/即梦视频.md`）。

- CLI：`charvar video openrouter|dreamina`（flags 见 `-h`；`--seed` 仅 openrouter）与 `charvar video models --provider openrouter|dreamina`（列枚举/价目）；产物落 `data/generated/adhoc_video/{id}/`，不落 runs 表。即梦按输入分派画布 mode：文生 `t2v` / 首帧 `first_last_frame`/ 参考图·视频 = `m2v`（全能参考）；默认 `seedance_2.0_fast_vip`（旧名自动映射）。
- **网页入口**：顶栏「视频」页签（`web/static/video.js`），后端 `/videos/*`（`charvar/api.py`），同一套 `charvar/adhoc_video.py`；改参数名/输出格式时 CLI、网页、skill 三处同步。
- 视频是**异步作业**：web 提交即返回 pending，前端每 8s 打 `GET /videos/{run_id}/status`（引擎 `adhoc_video.refresh`，幂等，终态后不打上游）；CLI `--timeout`（默认 900s）阻塞轮询，超时作业仍在跑；作业 id/收片按供应商（docs 详情）。
- 参数枚举**提交前校验**（超档 400 白扣提交费）：OpenRouter 按 `GET /api/v1/videos/models` 目录（缓存 `data/openrouter/video-models.json`；目录标 `seed: false` 不发；拒参自动降级重试）；即梦按 `_VIDEO_MODELS` 静态表拦（分辨率/时长/ratio 必填、字面值按模型目录透传；`dreamina_canvas.py` 与 tables.js 两处同源，CLI 升级同步）。
- 首帧图 = 图生视频（主体一致性靠它；**别用 character_sheet，四视图拼图会出多人**——用单人全身正面/front 槽位）；参考图 = `input_references`（≤4）；首帧与参考图同给首帧优先（i2v 页签不并送参考图；即梦该组合提交前拦）。
- 默认链两边 = 请求显式 > 设置页（DB） > env > 兜底：OpenRouter `OP_VIDEO_MODEL`/heygen-video-1（key 与生图同链路）；即梦 `DREAMINA_VIDEO_MODEL`/`seedance_2.0_fast_vip`（无 key=本机 `dreamina-canvas auth login`；无 seed 不发送；按积分计费；首用合规需网页端先过一次；详见 docs/即梦视频.md）。
- **AI 文案**：视频页「最近生成」卡 → `POST /videos/{run_id}/copy`（`social_copy.py`，无 CLI）：LLM 按 run 的 prompt 写标题/简介/话题，写进 `manifest["copy"]`已有文案直出不重调 LLM。细则见 `docs/视频文案.md`。

### 语音（OpenRouter TTS 通路）

`charvar/adhoc_tts.py`：给一段文本出一段音频，只接 OpenRouter。**同步通路**（与视频
不同）：`POST /audio/speech` 直接返回音频字节流，web 等音频返回再响应，**无 status 轮询**；
细则见 `docs/语音通路.md`。

- CLI：`charvar tts openrouter|models`；产物落 `data/generated/adhoc_tts/{id}/`（无
  thumbs；落盘永远可播的 wav/mp3）；**网页入口**：顶栏「语音」页签 + `/tts/*`。
- **voice 实测必填**（heygen/minimax 不带一律 400）：目录枚举非空时空值自动取首项
  兜底，枚举为空的不发送；目录缓存 speech-models.json。
- **格式协商**：请求显式 > 探测缓存（值级，别与生图 capabilities.json 混）>
  静态表 > API 默认；被拒按 400 话术换值重试记档。
- HeyGen 系 5000 字符提交前拦；响应无费用头按目录价估算；默认链 请求显式 > 设置页
  「OpenRouter 语音」组 > `OP_TTS_MODEL` > 免费档 turbo:free；声音克隆第二期。

### 音乐（OpenRouter Lyria 通路）

`charvar/adhoc_music.py`：给一段提示词出一行歌曲（Lyria 3；同构语音，细则见
`docs/音乐通路.md`）。

- **同步**（像语音）：走 `POST /api/v1/chat/completions` 流式音频（modalities
  text+audio，**`stream: true` 必开**；SSE 分片 `delta.audio.data` 拼接后一次 decode）；
  产物按魔数嗅探（Lyria 实测完整 MP3，裸流第一期不支持）。
- **出口必须走系统代理**（`OP_MUSIC_PROXY` 覆写，自动跟随系统代理端口，没开回退
  直连）——直连被按地区 403；与 bypass 代理红线**相反**。
- CLI：`charvar music openrouter|models`；产物落 `data/generated/adhoc_music/{id}/`；**网页入口**：顶栏「音乐」页签 + `/music/*`；三处同步。
- 目录 `output_modalities=audio` 缓存 `data/openrouter/music-models.json`（第四份）；
  预估价从 description 抽一口价（pricing 恒 0），实收回写 `usage.cost`，两层分开记；
  seed 显式给且目录声明才发送。
- 默认链：请求显式 > 设置页「OpenRouter 音乐」组 > `OP_MUSIC_MODEL` >
  `google/lyria-3-clip-preview`；超时 `OP_MUSIC_TIMEOUT` 默认 600s。

## 仓库里的 skills（`skills/`）

**开发或改 skill 前先读 `docs/skill 开发规范.md`**（✅ 项由 `tests/test_skills.py` 校验，`pytest -q` 会跑）。

| skill | 干什么 | 不干什么 |
|---|---|---|
| `charvar-skill` | 按提示词实际出图（ComfyUI / OpenRouter / 即梦）、出视频、主体档案 CLI | 不做角色开发流程 |
| `character-forge` | 角色开发：全身正面定妆 → 同图半身＋正侧背设定板 → 自包含「角色提示词资产文档」 | **不出图**（默认由用户自己出图并反馈） |

- 两个 skill 配套：character-forge 产提示词与资产文档，charvar-skill 把提示词变成图；**别互相越界**（出图逻辑不进 character-forge，角色开发流程不进 charvar-skill）。
- `skills/charvar-skill/` 改 CLI 参数时要同步改 skill 里的命令示例。
- **安装**：`scripts/install_cli.sh`（幂等，`start.sh` 会调）按 `SKILL_NAMES` 数组装**所有** skill，装法**三处**一致：
  1. `~/.claude/skills/<name>`（软链到仓库）→ Claude Code CLI + Claude Desktop 的 **Code 标签页**；
  2. `<repo>/.claude/skills/<name>`（相对软链）→ 本项目内 Claude Code 自动发现；
  3. Claude Desktop 的**聊天面**（3p 部署的 local agent mode）**不读 `~/.claude/skills/`** —— 它用自己的一套：
     `<Application Support>/Claude*/local-agent-mode-sessions/skills-plugin/<workspace>/<account>/`，
     技能 = `skills/` 下的**真实目录** + `manifest.json` 里一条 `creatorType: "user"` 记录
     （`ensurePluginStructure` 会清掉 app 没登记过的东西，所以必须同时写 manifest）。
- 改名/合并后把旧名写进 `RETIRED_SKILL_NAMES`（新旧描述几乎相同会抢同一个请求）。
- skill 里调 CLI 一律用绝对路径 `~/.local/bin/charvar` —— Desktop 聊天面的 shell 不保证把 `~/.local/bin` 加进 PATH。
- `character-forge` 静态检查（`run_checks.py --record`）已接 `tests/test_skills.py` 门禁，不用单独跑；改 skill **版本号**要 SKILL.md / README.md / manifest.json 三处同步。
- **character-forge 交付校验**：提示词代码块预设为 `text template`（不计入预算），填完必须改成 `text submit`；`prompt_budget.py` 校验提示词块**必须加 `--markdown`**（不加会把整份文档误判为失败）。

## 文本通路（extract / classify / polish / prompt）

`charvar extract`/`classify`（`docs/帖子分类.md`）；`charvar polish` 润色编辑指令；`charvar prompt apply-standard` 按标准改写（`docs/提示词标准与润色.md`）；不落 DB（x-post）。

## 预设页（生成工作流）

页面按图片页的交互排成三步：

1. **① 生图设置**：主体档案 + 供应商（ComfyUI / OpenRouter / 即梦）+ 该供应商的生图参数（画幅/分辨率/质量/模型版本/**种子**/负向/等待完成）+ 参考图。
2. **② 生成提示词**：预设（可叠发型/服饰预设）+ 生成模式（经典模板 / LLM 优化）+ 模板参数（条数/采样/分隔符/背景光照）。
3. **③ 生成结果**：「推送生图」**单一**按钮，随后是结果表 + 导出。卡标题行给只读摘要（主体·预设·种子·条数）。

- **不保留文生图 / 图片编辑切换**：有参考图 = 图片编辑（ComfyUI 走图片编辑 workflow / OpenRouter 走 `i2i` 组 / 即梦走 `i2i`），无参考图 = 纯文生图，后端按「有没有参考图」自动分流。
- **主体无下拉**：经「从主体档案加入」弹层选定（对齐图片页；种子在参数组内），提示词主体与参考图主体必须一致；**换主体时旧主体的档案参考图自动清掉**（`GenRefs.dropSubjectRefs()`，上传暂存 / 最近生成的不受主体约束，保留）；主体专属预设自动带入且不随清理丢。
- **参考图来源与图片页同源**（`ReferenceSpec`）：`staged_id`（上传暂存）/ `subject_id`+`kind`（主体档案槽位）/ `run_id`（+`index`，最近生成原图；`adhoc_*` 取唯一原图，charvar run 按 index 取第 N 张）。**只认 id 不认路径**。
- **role（分工）**：每张参考图一个 role（`front`/`headshot`/`portrait`/`side`/`behind`/`character_sheet`，缺省 `front`），决定 LLM 锚定句里这张图管哪一摊；主体档案来源自动取槽位 kind 当 role。
- references 随 `/generate` 存进 run（`GenerateResult.references`），推送生图与单条「重新生成」都按它取图；`regenerate` 优先重放快照里的 references。
- `reference_kinds` 与 CLI 调用路径**向后兼容保留**（`charvar gen --outfit` 同一套语义）。
- OpenRouter 参数档位按 `data/openrouter/api-response.json` 的 `supported_parameters` 动态加载（同图片页）；即梦模型目录两表放 `web/static/tables.js`（gen.js 与 adhoc.js 共用，别再各写一份）。面板约定细则见 `docs/生图参数档位.md`。
### 前端是真多页

- 页面= `web/static/<name>.html` 挂 `/ui/<name>`；`/` 同预设页。
- **三处同步**：页面 html + `_PAGE_ROUTES` + `nav.js` `NAV_PAGES`；顶栏由 nav.js 渲染；`tests/test_web_pages.py` 兜底一致性
- **core.js 独占全站 helper**（`$`/`api`/`escapeHtml`/`SLOT_*`）；页面加载即初始化本页；轮次条 sessionStorage 恢复；历史「查看」=`/ui/gen?run=`。

## 全站视觉分组与文案

- **分组容器全站唯一** = `.form-section`（flex column + gap sp-2），组标题 `.form-section-title`（右侧可放状态，如「已选 0 张」）；组间用 `margin-top sp-3 + padding-top sp-3 + 1px 分隔线`，**不要**给 `.card` 的直接子元素手写 margin。
  各页分组拆法以 design-system.md 的清单为准。**别新造 `.gen-group` 这类第二套分组类。**
- **间距只在 4/8/12/16 阶梯内收紧**：`.card` padding `14px 16px`、`.card > * + *` 用 sp-3、`.form-grid` 行距 sp-2、`.settings-grid`（设置页专用）行距 sp-3（列距均 sp-4）；`.segmented .seg` padding `4px 12px`。500px 断点要同步。
- **灰字只写「控件里看不到的信息」**（枚举/像素/数量/不可逆后果），删掉复述控件、导航说明与实现细节长段落；每块最多一句，宁可删（细则见 design-system.md）。
- 参考图区统一形态：组标题 + 右侧「已选 N 张」+ `.ref-empty` 虚线空态框（`#gen-ref-count` / `#adhoc-ref-count` / `#video-ref-count`）。
- 参考图条目宽度限 `max-width: 240px` + 名字换行；「随机背景 / 随机光照」checkbox 在固定背景 / 固定光照之后单独成行（`label.check` 行内排版，与普通 label 同排底边错位）。
- `.gen-mode-row`（小标题 + 分段控件同一行）、`.form-grid-2`（只有两个字段的组固定 2 列）。
- 视觉方向与文案策略固化在 `.superdesign/design-system.md` + `.superdesign/init/*.md`；**改任何页面的分组 / 间距 / 文案前先读 design-system.md**，别自创一套。

## 测试

- `python3 -m pytest -q` 必须全绿再交付。
- 与原工作流逐字相关的红线：`presets/actions/q21_default_30.yaml` 的 30 条 variants 文本不许改动。`tests/test_presets.py` 用 sha256 文本基准锁定，**不得把原工作流 JSON 加回仓库根**。

## 预设存储（`presets/`）

布局与命名规范见 `presets/README.md`，结构契约由 `tests/test_presets_structure.py` 校验。

- **名是标识，路径不是**：yaml 的 `name:` 就是标识（配方 `presets:`、历史 run 的 `preset` 列都存它）——改路径零影响，**改名等于换标识**。
- 动作预设只放 `presets/actions/`；条目数不进文件名（count 现算），版本在 `version:`、文件名 `_vN` 与之一致；`subject:` 标归属主体，前端按它分「通用 / 主体专属」。
- `presets/subjects/<id>.md` 是**交付文档**：只写当前态、身份只写一次、≤ 10,000 字符（模板见 `skills/character-forge/templates/character-document.md`）。
- 主体档案**一个主体一套默认服装**：`outfit_lock` 不并列第二套（`_MULTI_OUTFIT_RE` 告警 + `tests/test_presets_structure.py` 拦截）。

## 实现红线

- 随机一律从 `charvar.wildcard.seed_for(seed, key)` 派生，禁止全局 `random` / `os.urandom` 参与提示词内容。
- 模板渲染只允许 `charvar.composer.render`（缺失占位符保留原样并记 warning），禁止 eval / Jinja 执行任意代码。
- ComfyUI 节点 id 一律来自用户提供的 mapping.json，不许硬编码。
- ComfyUI 请求必须 bypass 代理（exporter 里 httpx trust_env=False）：本机 shell 的 ALL_PROXY 会劫持内网地址。
- OpenRouter 生图（`openrouter_image.py`）走系统代理链；**只发模型清单声明支持的参数，不支持的不传**（`_param_supported`：rejected 不发、清单外不发、空=未知放行，错了降级）。画幅：有 `resolution` 枚举且 aspect 合法 → `aspect_ratio`+`resolution`、**不发 `size`**（muse 上限 4.6MP）；否则有 `size`/未知 → `size`；否则 `aspect_ratio`；否则不发；其余参数同判据。缺省默认 muse-image-2→4K+png（`apply_model_defaults`）；默认模型 `meta/muse-image-2`；设置页只选模型 muse-image-2 / gpt-image-2.6-sunburst。seed ≤ 2^53-1。
- OpenRouter 生图按**模式分两组配置**（对齐 ComfyUI 文生图 / 图片编辑 workflow）：带参考图 = `i2i`（图片编辑），不带 = `t2i`（文生图）；能否带参考图按清单 `architecture.input_modalities` 判断（没有 `image` 就不能当图片编辑模型）。
  env 为 `OP_IMAGE_T2I_MODEL/RESOLUTION/QUALITY` + `OP_IMAGE_I2I_MODEL/…`（`OP_IMAGE_MODEL` 保留为兜底）；设置页同名两组（DB > env）。
  三个生图环节的默认链一律是：**请求显式 > 设置页 > env > 不发送**，且值要在所选模型声明的枚举里才真正发（设置页/env 的 RESOLUTION/QUALITY 只是「请求没显式给时的默认」）。
- OpenRouter 生图的参数以 `data/openrouter/api-response.json` 里每个模型的 `supported_parameters` 为准（`resolution`/`quality`/`aspect_ratio`/`background`/`output_format` 枚举都从那里取，没声明不发）。清单未必准（muse 声明为空但收 `size`；grok 声明 `quality` 但 provider 拒收），provider 拒收时自动降级重试并记进 `data/openrouter/capabilities.json`；透明细则见 `docs/透明背景与输出格式.md`。
  OpenRouter 通路的面板档位可用 provider 枚举值（512/1K/1.5K/2K/4K…，1K=1024 长边）—— 这不是开 4K 档：主体图的 charvar 档位仍只有 1k/2k。
- 参考图统一走 `charvar/reference_images.py` 预处理（长边 1536 / JPEG q88 / 透明白底合成），ComfyUI 上传与 OpenRouter 发送共用同一份缓存 —— 别再写新的压缩逻辑。
- 即梦生图/生视频（`dreamina_image.py`/`dreamina_video.py`）走本机官方 **`dreamina-canvas`** 画布 CLI（旧 `dreamina` 直发已下线）：一次请求一张新画布，参考图/首帧先 `resource upload` 登记，节点走 报价→自动批准→运行（用户点生成=授权扣费），`resource download` 收片；manifest 落 `manifest.canvas.project_id` 作续查键，画布 CLI 无删除命令、堆积在网页手动删。鉴权 = `dreamina-canvas auth login`（无 API key；CLI 找不到用 `DREAMINA_CLI` 指路径）；**子进程必须剥代理变量**（上传被劫持会卡死资源 id）。
  - 带参考图 = `i2i`（上限按模型），不带 = `t2i`（4.6/4.7/5.x 兼收参考图）；设置页/env 一组：`DREAMINA_IMAGE_MODEL`（默认 `seedream_4.7`，旧名 `3.0`–`5.0Pro` 自动映射）+ `DREAMINA_IMAGE_RESOLUTION`（1K/1.5K/2K/4K 按模型档位），同走 请求显式 > 设置页 > env > 缺省。
  - 即梦不暴露 seed：请求值只记 manifest，**绝不发送**。提示词上限按模型（2000/5000/1024，`validate_prompt` 提交前拦）；分辨率档大小写按模型目录字面值透传，别归一。
  - 目录真源 `dreamina-canvas model list`；CLI 升级后同步 `dreamina_canvas.py` 两张静态表 + `tables.js`（细见 docs/即梦视频.md）。
- 档案图片有三条生图通路：ComfyUI（`subject_images.generate_subject_image`）、OpenRouter（`generate_subject_image_openrouter`）与即梦（`generate_subject_image_dreamina`）。三者同语义：两步流程（character_sheet 先出，其余 4 种以它为参考图）、同槽位状态机、同落盘位置（`data/subjects/{id}/{kind}.{ext}`）。产出哪个后端记在 `subject_images.provider` 列（`comfyui` / `openrouter` / `dreamina` / 空=上传）。
- `web/static/style.css` 里 `label { display: flex }` 会盖掉浏览器默认的 `[hidden] { display: none }`，所以有 `[hidden] { display: none !important }` 这条兜底。新增按条件显隐的控件时，`<select>` 自身带 `hidden` 的话，JS 要同时清掉 select 和外层 label 的 `hidden`（`applyOpenRouterCapabilities` 同款）。
- `.env`（COMFYUI_HOST/PORT 等）不进 git；改 .env 后要重启 web 服务。
- 主体档案锁定项中英文皆可：`style_lock`/`identity_lock`/`outfit_lock` 每条拼成一句 `Maintain ...` 进提示词——classic **原样进**（中文进图，Qwen/OpenRouter 双语系没问题）；LLM 模式只作 LLM 输入、由 LLM 译成英文。要纯英文后端（SD 老模型）仍写英文。导入/校验工具不得把非 ASCII 锁定项当错误。
- **`body_lock`（主体档案可选字段）**：体形锚，专门给换装场景用。LLM 改写有参考图时逐条编成 `keep the figure exactly as shown in <imageN>: …` 分句追加进【参考图分工锚定块】（继承「逐字采用、全批相同」硬规则）；`identity_lock` 保持权威不动，classic 模式不用这个字段。建议写英文短句、1–2 条为宜（软上限 400 字符 ×2 条，写长了稀释动作段）。实测缺失时遮盖性服装会让整批胸部缩水（换装批的「身材没控制住」大多是这个）。Web 主体表单有「体型锁定」文本域；derive 有体形锚点时自动压缩成英文断言句入档（引用核对豁免等细则见 `docs/主体档案.md`），`subject export` 自动带出。
- 主体档案的 Markdown 模板上限 24,000 字符（`charvar.llm_prompts._TEMPLATE_MAX_CHARS`），超出尾部被静默截掉；交付文档按 ≤ 10,000 字符写（见「预设存储」）。
- **LLM 改写的输出语言**（`GenerateRequest.llm_language`，网页「生成参数 → LLM 优化 → 提示词语言」）：`zh`=强制中文 / `en`=强制英文 / `any`=**不做强制性限制（缺省）**。措辞差异集中在 `charvar/llm_prompts.py` 的 `_LANG_PHRASES`（锚定句/视角规范/全身句/framing_guard/背景光照）。**`en` 分支的系统提示词是冻结文本，不得改写**——改 `_LANG_PHRASES["en"]` 或 `_prompt_string_rule` 时要用旧文件做字节级对比（快照回归测试锁**无服饰组合**版，服饰组合另有分支）。
  - 改写管线注入的材料**全是英文**（视角规范句、背景/光照池、参考图锚定句），所以 `zh` 不是"禁止英文"而是"把这些英文材料译写成中文再采用"；`any` 不写语言规定，多数仍出英文（跟随注入材料）。
  - **即梦字数**：英文改写实测 1656–2538 字符，超即梦多数模型 2000 上限（5.x 是 5000）；中文改写实测 527–636 稳过。推即梦时选 `zh`。
  - **带字表情包预设强制英文**（`text_policy=required_label`）：中文文案由程序按 display_text 原文追加，LLM 段出中文会被 sticker 禁字规则判为不合格（补调也救不回来）。此时选「中文」会被忽略并在 run 的 `warnings` 声明——`api.py` 的 warnings 是**合并**不是覆盖。
- 图片页（`charvar/adhoc.py`）的红线：参考图槽位名从 mapping 读（`image`/`image2`/…），不许写死节点 id；ComfyUI 上传的 remote_name 必须带唯一前缀（`upload_image` 发 `overwrite: true`，同名会互相覆盖 → 队列里的旧 prompt 取到新图）；`--out` 指定的文件后缀与内容必须一致（不一致时转格式，别让后缀骗人）；adhoc 不读 `settings.image_sizes`（那是主体档案槽位的尺寸）；不引入随机源（seed 由调用方显式给）。
- 图片页的 run_id 直接拼进文件路径（`/adhoc/{run_id}/image` 直接 serve 磁盘文件）：`charvar.adhoc.run_dir()` 用自己的正则校验（`^adhoc_[A-Za-z0-9_.-]+$` 且不含 `..`），比 `assets.safe_run_id` 严 —— 后者放行 `..`。**别退回用 safe_run_id**。
- 上传的参考图按**实际图片格式**判后缀（用 PIL 读，不信文件名），落 `data/generated/adhoc/_refs/`；出图成功后自动清掉，失败时保留以便重试。
- **2K 必须用 Qwen-Image-2.1 官方像素表**（`charvar/exporters/comfyui.py` 的 `_QWEN_2K_SIZES`：1:1=2048×2048、4:3=2400×1792、3:4=1792×2400、3:2=2528×1696、2:3=1696×2528、16:9=2752×1536、9:16=1536×2752）。模型原生是**恒定 ~4.2MP 的 2K**（按面积定义，不是长边）——按长边归一算出的 2K 只有原生面积的 56%（16:9 才 2048×1152），模型被迫上采样 → 图糊。**别退回长边归一**。前端 `web/static/gen.js` 的 `QWEN_2K_SIZES` 同表，改一处同步另一处，否则预览与实际不符。
- **档位只有 `1k` / `2k`，没有 4K 档**。官方明说远超 2K 训练尺寸会丢提示词遵循度；实测 4096×4096 耗时 75s（2K 只要 10s）且细节崩坏。`settings_service.ImageSize` 有 validator 把存量的 "4k" 降级到 "1k"（别删，存量 DB 可能有）。
- 2K 官方表**只给 ComfyUI 通路**。OpenRouter 通路（muse/grok/gpt-image）传 `use_model_native=False` 走通用长边归一 —— 那边的模型不认 Qwen 的尺寸表。

## 导入主体档案（外部 Markdown → 系统）

存储位置、双向同步（DB ↔ 仓库）、sha256 溯源指纹、审计闸门与人工改 yaml 的坑见 `docs/主体档案.md`。

1. 在 `presets/subjects/<id>.yaml` 写档案（id/名/锁定项/extra），随仓库走、可复现。模板另存同名 `<id>.md`。
2. 建档＋模板一起入库：`python3 -m charvar.cli subject add presets/subjects/<id>.yaml --overwrite`。
3. 模板也可单独维护：`PUT /subjects/<id>/template`，或网页「主体档案 → 从 .md 文件载入」。
4. 锁定项与模板全文逐字保留原文，不做改写或摘要。
5. 导入后跑 `python3 -m pytest -q`，并用 `/subjects/<id>/images/<kind>/suggest-prompt` 验一次 LLM 起草能跑通。
6. 交付包的槽位图用 `python3 -m charvar.cli subject image import <目录> --subject <id>` 装进运行时：落盘 + WebP 缩略图 + 建 `subject_images` 行（也可 `subject add` 时加 `--images <目录>` 一次做完）。**手动把 PNG 拷进 `data/subjects/<id>/` 不会建槽位行**（网页仍显示空槽）；缩略图读取时自动补，槽位行只能由导入命令或网页上传产生。

**只有模板 .md、还没写档案时**：`charvar subject derive <template.md> --id <slug>` 从模板派生候选
（LLM 抽取 → 引用核对（zh 模式锁定项必须回指模板原文，防编造）→ 独立审计；默认只写 yaml 不入库，`--apply` 才入库，多版本模板必须 `--version <关键词>`）。
已入库配对的审计：`charvar subject verify <id>`（exit 0 通过 / 1 有问题单，`--json` 供 agent；**跑一次通过不算数**——每轮取样不同，要跑多次汇总去重）。
DB → 仓库对偶：`charvar subject export <id>` 快照成 `presets/subjects/<id>.yaml` + `<id>.md`。**DB 是运行时真源，仓库靠 export 保持镜像**——只改仓库文件不回灌，网页上看到的还是旧档案。

## 槽位图出图与编辑提示词起草

六张槽位图（设定板／front／headshot／portrait／side／behind）的出图顺序、体形锚写法、
「用 `charvar subject prompt` 起草但不当最终稿」等实测规则见 `docs/槽位图出图.md`。

kp/raw → 设定图提示词：`charvar subject sheet`，见 `docs/角色设定图提示词.md`。

## 服饰预设与贴字

字段与完整规则见 `docs/贴字与服饰预设.md`。

两者都是出图后的组合能力，服务于「视频配方」的合成流水线（出图批 → 贴字 → 本地合成 reel）。

- **服饰家族** = 服饰库 DB（`costume_items` studio 条目 + `costume_prompts` 文本层；`text` 文本层优先，**语言不限**不译写）+ 中文 `label` + 可选 `caption_tags`/`subject_policy`。独立家族，**不进主预设下拉**；yaml 预设退役，镜像 `presets/costumes/`（`costume export/import-studio`）。
- **服饰段排在提示词最前面**（换装图里服饰是主角）：classic 由 `composer` 拼装时拆出来放第一句，LLM 由系统规则要求写成第一句（在参考图锚定句之前）。**这跟 `outfit_order` 无关**——它管组合顺序（变体 id `{outfit_id}__{pose_id}`），不是 prompt 内各段的位置。
- **服饰段要短**：≤200 字符（稀释红线）。服饰段已改到最前，更别把动作段挤没。
- **换装要解掉主体的旧衣物锁**：条目可声明 `subject_policy`（`clothing: replace` 摘掉主体旧衣物；`accessories: remove` 摘掉鞋袜与配件）。摘的是**临时主体副本**（`charvar/subject_policy.py`），档案不动；identity_lock 只摘配件**子句**，脸/发型发色/体态保留。LLM 模式档案块整批共享 → 批内策略不一致时按并集摘并在 warnings 声明。
- **LLM 模式（mode=llm）下的服装是另一条通路，别退回合并文本的写法**：实测 LLM 会把服饰段当成「参考图自带服装」整段丢弃。三件事必须同时做，缺一件就复发——①动作段与服饰段分列（`action_text`/`outfit_text`）；②锚定句换服装版（`REFERENCE_ROLE_CLAUSES_OUTFIT`：参考图只提供身份/体型/画风，**不再**说「copy the complete outfit from <image1>」）；③丢了由程序按原文兜底补写到**最前面**（`outfit_covered` + `insert_outfit_sentence`）+ run 的 `warnings` 声明。细节见 `docs/贴字与服饰预设.md`。
- **覆盖度校验分语言**（`outfit_covered`）：拉丁词 ≥50%、中文二元组 ≥25%。中文服饰段用英文词校验会**恒判已覆盖** → 服装丢了都发现不了。
- **赤足服饰**：text 写了「赤足/barefoot」时，构图句里的「鞋底 / soles of the shoes」自动换成脚的措辞（`composer.barefootize`）。
- **贴字** = `presets/overlays/*.yaml`（`charvar/overlay.py`，PIL 确定性后处理，**不改原图**）：产物落 `<data>/generated/<run_id>/labeled/{index:06d}.png`。语义：`POST /runs/{id}/overlay` = `charvar overlay <run_id> --overlay <preset> [--text-from …] [--items 0,1]`。
- 字体解析顺序与「只放可再分发的开源字体」的约定见 `docs/贴字与服饰预设.md`。
- 与 **sticker（带字表情包）** 是两套机制：sticker 的字是提示词驱动（模型原生画字，`charvar/sticker_policy.py` 共享策略层）；贴字是确定性 PIL 后处理。**sticker 预设拒绝服饰/发型组合**（语义冲突，400）；schema 2 预设合同 / display_text 文字编译 / 冲突检测细则见 `docs/贴字与服饰预设.md` 的「sticker（带字表情包）」一节。

## 发型预设（presets/hairstyles/）

- **层级固定 服饰→发型→动作**（服饰段前置成第一句，发型句贴锚定句）；`text` 只写头发结构不写发色，≤200 字符。
- **LLM 模式**：意图字段 `hairstyle` 逐字原文、zh 例外；锚定句按 `reference_clause_table` 换发型版（不锚头发、锚发色/脸）。
- **锁冲突走约定**：identity_lock 只写发色；classic 不特判。字段细节见 `docs/贴字与服饰预设.md`。

## 视频配方

配方系统的 YAML 字段、步类型、素材声明详见 `docs/配方系统.md`。

- **配方定义** = `presets/recipes/<slug>.yaml` + `<slug>.md` 成对（`charvar/recipes.py`；文档 `doc:` 相对 recipes/ 目录，读不到不阻塞）。大类由末步推导（末步 video_synth=合成、video_model=生成）。YAML 严格模式：未知根/步字段显式报错。
- **线性步骤**：`images`（主体+预设建 run；`mode: llm`/`push: comfyui`/`run_id` 绑定/`fixed_background`+`fixed_lighting` 等字段级细节见 `docs/配方系统.md`）→ `overlay`（贴字，`input` 缺省最近一个）→ `video_synth`（本地合成，`use_labeled: true` 吃同源贴字产物）。消耗步统一 gate：来源 run 成品没齐停在 waiting，不算失败。
- **检查点**：step.manual 缺省 images=False、overlay/video_synth=True。执行到 pending 的 manual 步后停转 waiting；`--continue` / `POST /recipe-runs/{id}/continue` 批准当前 manual 步推进，之后的 manual 步再停；failed 步 continue 直接重试。
  **`--continue` 是「续跑已有运行」——首次必须不带它**（`charvar recipes run <名>` 建运行并停在首个检查点），否则报「没有可继续的运行」。
- **状态**：`data/generated/recipe_runs/<recipe_id>/manifest.json`（recipe_id 白名单 `^recipe_[A-Za-z0-9_.-]+$` 且无 `..`，同 adhoc 严格度），**不建 DB 表**、不落 runs 表；配方定义改版（步数不一致）时 continue 拒绝，要求重建。
- **入口三处同语义**：`charvar recipes list|run|status`（`--continue` 续最近一次）、`/recipes*` API、「配方」页签（`recipes.js`）。
- **生成参数是运行级**（backend/model/分辨率已从配方 YAML 摘除）：配方页「生成参数」面板或 CLI `--image-*/--video-*` flags 随 run 下发、锁进 manifest（continue 复用）；优先级 运行级 > 步级 > 设置页/env 默认链。细则见 `docs/配方系统.md`。
- 示例配方：`presets/recipes/stockings_showcase.yaml`（真出 27 张图，跑前想清楚）、`presets/recipes/random_cast_video.yaml`（随机选角 8 秒视频）。
- **随机三库配方**（`random_dance/mv/mv_up/absurd/cat/cat_skit/cat_naughty_video` 七种；池子与分工细则见 `docs/配方系统.md` 示例配方）：`pick` 随机选角 → 脚本/场景/首帧（猫系脚本先行）→ `video_model`。种子含 run_id：每跑换批。

### 生成步与参考视频

两类**生成步**：`adhoc_image`（单图，adhoc 通路）与 `video_model`（OpenRouter 视频异步作业）。字段表见 `docs/配方系统.md`：

- **`video_model` 异步语义**：提交 → 轮询到 ready/failed 或 `wait_s` 超时转 waiting（续查不重复提交）；作业 failed → 步 failed，continue **清掉死作业重新提交**（重新计费）；提交被拒（枚举/key 错）= PresetError → failed，先修配置再 continue。
- 两类生成步都 **retry 幂等**：产物在就复用，不重复生成。
- **参考视频不做图像预处理**（没有压缩逻辑，原样发），提交前 existence + 魔数双校验。暂存视频池 `data/generated/adhoc_video/_vrefs/` 与 `_refs` 图池分开，互不误删（24h 兜底）。
- 参考视频官方只收 mp4/mpeg/mov/webm（按 ftyp/EBML 魔数嗅探、原文件 base64 上限 48MB）；`input_references` 合计 ≤4 项；`last_frame_path` 要求模型声明 supported_frame_images 含 last_frame，否则 ParamError。
- **终态语义**：OpenRouter 官方 202 语义 cancelled/expired 也是终态——`openrouter_video._TERMINAL_FAIL`（wait_for_job）与 `adhoc_video.refresh` 都按 failed 收尾并记 error，不会无限轮询。
