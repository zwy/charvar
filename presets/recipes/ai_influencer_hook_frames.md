# ai_influencer_hook_frames — AI 网红钩子首帧批

来源：kumo（@kumo0x）2026-12-09 X 文章《Sex sells the stop, not the sale:
how to create $0 AI influencers》的 Step 1–3，原文与中文翻译见
`docs/AI网红起号-作者文章.md`。核心思路：**性感/钩子首帧只负责把人按住两秒，
卖货的活交给后面的内容**——所以这一批只出「能停下拇指的首帧图」，不做视频
（视频步二期再接）。

## 配方结构

五步 `adhoc_image`，全 9:16 竖版、ComfyUI 免费、逐条固定 seed（可复现）：

| 步 | 开场 | 技巧（文章原文） | 参考图 |
|---|---|---|---|
| 海滩挥手 | beach wave | 首帧带动作，画面边缘的手机手臂=自拍暗示 | 定妆参考 |
| 健身房镜子 | gym mirror | 丑荧光顶光+镜面指痕读作真实，棚光读作 AI | 定妆参考 |
| 车座故事开场 | car seat | storytime：半脸黄金时刻光+挑眉说话到一半 | 定妆参考 |
| 粉光 | pink light | 暗示多于展示，红线画在这里（explicit 拦在负向） | 定妆参考 |
| 超广角自拍 | 0.5x selfie | 超广角畸变是手机签名，棚拍相机没有这种透视 | 定妆参考 |

- **锁脸语义**：文中每条提示词以 KEEP 句开头 + 定妆图做参考图（edit 模式）。
  本配方用 `refs: from: asset` 引用 `presets/recipes/assets/kumo_persona_front.png`
  （文章 Step 1 定妆图，ComfyUI Qwen 本地出，seed 20261213）；五步共用同一张，
  实现同一张脸跨帧一致。v2 起删了文章的男角色步（the guy）。
- **KEEP 句里写三个身份锚**：鼻梁淡雀斑、唇上小痣、金币项链——发现脸漂移
  靠对锚点，不靠肉眼。
- **每帧只留一个瑕疵**（文章写实拨盘的核心规则）：每条提示词末尾显式写
  "Only one flaw: …"，负向拦多人/文字/水印。
- **红线沿用文章**：全部成年（提示词写明 26 岁）、暗示不裸露
  （泳装/健身/粉光封顶，粉光步负向加 nudity）、不碰真脸、图发出去标 AI。
- 背景人物规避：原文 "busy gym" 改 "commercial gym" 并负向拦 gym-goers——
  本仓库实测多人是主要翻车点（见 docs/姿势库 相关实测记录）。

## 改人设 = 换素材

想换一个虚拟人设：用文章 Step 1 的提示词模板改锚点（发色/痣/项链换掉），
`charvar image comfyui` 重出一张，覆盖
`presets/recipes/assets/kumo_persona_front.png`，同时改六条 prompt 的 KEEP 句
锚点文字，然后**删掉旧配方运行重建**（产物复用按 run_id，素材变了要重跑）。

## 二期（未接）

- 首帧 → `video_model`（frame_from）配音动图：台词版走 OpenRouter 音频驱动
  avatar 通路（实收门槛见 docs/视频音频参考.md），普通动图可走即梦
  first_last_frame 或 Seedance。
- 产品植入步：防晒霜管怼镜头（文章 Step 4），真实产品照做第二参考图。
- 六开场的 LLM 派生版本（同机位换细节做 A/B）。
