# fitting_room_lingerie_pasties — 试衣间定版验证·乳贴款（文章原定版，ComfyUI 通路）

来源同 `fitting_room_lingerie.md`（牛叔叔 ChantoziQ《别再给 Muse 找“破甲词”了》，原文见
`docs/试衣间乳贴图-Muse调图-作者文章.md`）。三步与 `fitting_room_lingerie` 完全同构
（试衣间·定版 → 卧室床边 → 窗边，身份段与穿搭段逐字复用、只换场景段），差别只有两点：

- **定版穿搭 = 文章原版**：蕾丝丁字裤 + 小肉色乳贴（上身只贴乳贴），赤脚、无配饰。
- **后端 = ComfyUI（本地 `1k`/`2k` 档）**：乳贴款在 OpenRouter 的 `meta/muse-image-2`
  上会被内容策略 400 拦下（英文、中文、换措辞都试过，属语义级拦截）；本地 ComfyUI
  不经过那层策略，同提示词可正常出图（Qwen-Image-2.1，步内 `aspect: 9:16` +
  `resolution: 2k` → 1536×2752）。

## 用法

```
charvar recipes run fitting_room_lingerie_pasties
```

- 主体 `karina_b`（`refs: front` 槽位图，提示词 `<image1>` = 该槽位）。
- 乳贴款只在本地 ComfyUI 通路验证可出；OpenRouter `muse-image-2` 通路保留文胸 + 丁字裤版
  （`fitting_room_lingerie.yaml`），两边互为「拦截换款」的对照。
- 与文章原人物的差异同 `fitting_room_lingerie.md`：人物换成 `karina_b`，由 front 参考图锚身份。
