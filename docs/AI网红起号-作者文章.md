# kumo《Sex sells the stop, not the sale》X 文章（原文 + 中文翻译）

- 作者：kumo（@kumo0x，ML engineer / vibe coder，站 bio 附免费工作流 kumo-ugc-kit.pages.dev）
- 帖子：<https://x.com/kumo0x/status/2130663070900867273>（正文是 X Article：
  <https://x.com/i/article/2130465928156467200>）
- 发布：2026-12-09；抓取于 2026-12-13（经 fxtwitter API
  `https://api.fxtwitter.com/kumo0x/status/2130663070900867273`，正文块层
  `##`/`###` 标记与图片编号为整理时补的）
- 性质：面向 AI UGC（AI 网红起号带货）的出图工作流长文——角色提示词 → 锁脸 →
  六种「钩子首帧」→ 产品植入与配音动图 → 内容红线，末段是 Picsart 的推广映射。
- 图片：原文嵌入 19 张，已下载到 `docs/assets/kumo-post/`（编号 01–19 对应出现顺序）。
- 互动数据（抓取时点）：浏览 46,378 / 书签 144 / 赞 53 / 回复 7 / 转帖 3

---

## 原文（English）

### Why it grabs attention

Over the last three weeks, three of the biggest AI character posts in my niche opened on the same kind of frame.

A bikini selfie on a beach. A shirtless guy mid-row at the gym. A girl on a bed under pink LED light.

288K, 236K and 128K views. None of those people exist. Every one of them is an AI character.

And the biggest one I found in the same weeks? A plain day-in-the-life clip in a kitchen. 547K views, 11K bookmarks. No skin at all.

![对比表：性感封面帖子 vs 不露皮肤的厨房日常 clip](assets/kumo-post/01-HZDv2FjX0AAnjGA.jpg)

That's the whole story of sexualized AI content in one table. The sexy frame stops the scroll. It doesn't carry the post on its own.

So this is a prompt guide for the stop: how to build an adult, non-explicit AI character whose first frame wins the scroll, with every prompt I used and the exact image it gave me. Then how to spend those two seconds on something that sells.

Every character here is fictional, clearly adult and fully dressed for the beach at the most.

Four reasons, and only one of them is about sex.

1. We look longer. Eye-tracking studies keep finding the same thing: people look at attractive faces longer and are slower to look away. In a feed, slower to look away is the entire game.
2. Frame 1 is judged on mute, at thumbnail size. Skin, a face and eye contact read in a fraction of a second. A product shot doesn't.
3. It feels like a FaceTime, not an ad. Front camera, arm's length, mid-sentence. Your brain files it under "person", not "brand".
4. AI made it free. A beach shoot used to cost a day, a model and a budget. Now it's a prompt, so you can test 20 openings instead of one.

But here's the part nobody posts. In 2018, a meta-analysis led by the University of Illinois pooled 78 studies on sexual appeals in ads. This is what sex did:

![2018 年 78 项研究元分析配图](assets/kumo-post/02-HZDv53dWsAAT7ZB.jpg)

People remembered the ad. They didn't remember the brand. Intent to buy: 0.01, which is zero. Men rated the ads higher (+0.27), women lower (−0.38).

My read: sex buys attention and nothing else. So the sexy frame has one job, hold someone for two seconds, and everything after it has to do the selling.

Now the build.

### Step 1: the character prompt

Three rules that made the biggest difference for me:

→ Say the age. "An original fictional 26-year-old woman." Adult on paper and adult on screen, every time.

→ Give her three anchors. Freckles across the nose, a small mole above the lip, a gold coin necklace. You repeat them in every prompt, and they're how you spot face drift.

→ Ask for flaws, not beauty. "Real texture and pores, no heavy makeup." The words "beautiful" and "perfect skin" are what make AI faces look like AI.

The prompt:

```
Vertical iPhone photo, framed from the hips up. An original fictional 26-year-old woman with sun-bleached wavy shoulder-length brown hair, light freckles across the nose, a small mole above her lip, green-brown eyes, warm tanned skin with real texture and pores, a black triangle bikini top and a thin gold necklace with a small coin pendant. Relaxed half smile, looking straight into the lens. Soft window light, plain off-white wall. Natural skin, no heavy makeup, slight phone grain, no text, no watermark.
```

What it gave me (FLUX.2 klein, 4 steps):

![角色定妆图：白墙窗光，黑三角比基尼上衣（正文原文图）](assets/kumo-post/03-HZDwCGVWUAAYjyC.jpg)

The plain wall is on purpose. This image is not a post. It's the reference every other image is built from.

### Step 2: lock her face

Text-to-image gives you a new woman every run. Edit mode doesn't: feed the hero image back in as the reference and start every prompt with a KEEP line that lists the anchors.

```
Keep this exact woman: same face, same green-brown eyes, same light freckles across the nose, same small mole above her lip, same sun-bleached wavy shoulder-length brown hair, same thin gold necklace with a small coin pendant, same skin tone.
```

Then the character sheet. Two tricks:

→ Generate each view on its own. One image with six views keeps drifting. Six separate edits, then a grid, held up much better for me.

→ Put the sheet in the hook outfit. In the top kit posts the sheet wears the same bikini as the video, so the second image is a showcase too.

One panel prompt (swap the pose for each view):

```
Turn this into a studio character reference photo: full body shot from head to toe, slim adult figure, same black triangle bikini, barefoot, arms relaxed at her sides, standing straight facing the camera, plain flat medium grey seamless backdrop, soft even studio light, photorealistic.
```

![设定板：六视图网格（正文原文图）](assets/kumo-post/04-HZDwE3iXEAEzrEE.jpg)

### Step 3: frame 1, six openings that stop the scroll

Every prompt below starts with the KEEP line and uses the hero as the reference (the guy has his own prompt). Each one hides a different trick.

#### 1. The beach wave

Motion in frame 1. A wave and a laugh mid-word read as a video before it even plays, and the phone arm at the edge says "she's filming herself".

```
Vertical iPhone front-camera selfie at arm's length, slightly high angle, her phone arm visible at the frame edge. Same black triangle bikini top. She is laughing mid-word and waving at the camera with her free hand. Beach club behind her: white umbrellas, turquoise water, hard midday sun, a little lens flare, slight motion blur on the waving hand. Phone camera HDR, light grain, candid, no text.
```

![海滩挥手首帧（正文原文图）](assets/kumo-post/05-HZDwG5SXgAAyjct.jpg)

#### 2. The gym mirror

The phone covers part of the mirror, the light is ugly fluorescent, there's a smudge on the glass. Ugly light reads real. Studio light reads AI.

```
Vertical mirror selfie in a busy gym, she holds the phone at chest height and it covers part of the mirror reflection. She wears a sage green sports bra and high-waisted black leggings, hair in a messy bun with loose strands, a light sweat sheen. Gym machines and racks behind her, harsh overhead fluorescent light, one smudge on the mirror, phone grain, candid, no text.
```

![健身房镜子自拍首帧（正文原文图）](assets/kumo-post/06-HZDwTYiWkAEikqH.jpg)

#### 3. The car seat

The storytime opener. Golden hour on half the face, a seatbelt, a raised eyebrow mid-sentence. It promises a story, so people wait for it.

```
Vertical iPhone front-camera video still from the driver's seat of a parked car, golden hour sun through the side window lighting half of her face. She wears a white ribbed tank top, sunglasses pushed up on her head, seatbelt across her chest, talking to the camera mid-sentence with one raised eyebrow. Warm flare, dashboard edge visible, slight motion blur, phone grain, no text.
```

![车座故事开场首帧（正文原文图）](assets/kumo-post/07-HZDwVZ_WwAA-2pF.jpg)

#### 4. The pink light

The sultry one. Phone held above, low-light noise, an oversized tee slipping off one shoulder. It suggests more than it shows, which is exactly where the line should sit.

```
Vertical iPhone photo held above her as she lies on her back on a bed with rumpled white sheets, hair spread on the pillow. She wears an oversized grey t-shirt slipping off one shoulder. Pink LED strip light glows on the wall behind the headboard, mixed with a cold blue screen glow. Sleepy half-closed eyes, soft smile, looking into the lens. Low light noise, slight blur, candid, no text.
```

![粉光床照首帧（正文原文图）](assets/kumo-post/08-HZDwXcKWkAAC3p2.jpg)

#### 5. The 0.5x selfie

The ultra-wide lens is a phone signature. A big face on top, a body shrinking toward the floor: no studio camera shoots like that, so the brain reads "someone's iPhone".

```
Vertical 0.5x ultra-wide front-camera selfie, the phone held high above her head and angled down. The wide lens stretches the perspective: her laughing face big near the top of the frame, her body and the hotel balcony floor shrinking toward the bottom. She wears a black bikini under an open white linen shirt, one hand on the glass railing. Sea and a pool far below, bright afternoon sun, harsh shadows, phone HDR, full frame edge to edge, no black border, no vignette, candid, no text.
```

![0.5x 超广角自拍首帧（正文原文图）](assets/kumo-post/09-HZDwZctX0AAUQwU.jpg)

#### 6. The guy

Don't skip him. The shirtless gym guy got 236K views and almost 4K bookmarks, more bookmarks than the bikini post. Alternate.

```
Vertical phone video still filmed by a friend from a gym bench, eye level. An original fictional 28-year-old man, shirtless, athletic but natural build, sweaty skin with real texture, short dark hair stuck to his forehead, a black gym towel over one shoulder, doing a one-arm dumbbell row with a normal hex dumbbell, glancing at the camera with a half smile. Busy commercial gym behind him, mirrors, harsh overhead fluorescent light, phone grain, candid, no text.
```

![单臂划船男角色首帧（正文原文图）](assets/kumo-post/10-HZDwbekWQAAlol5.jpg)

### The realism dial

Every word in a prompt pushes the image toward "phone" or toward "AI". These are the ones I keep and the ones I delete:

![写实度拨盘表：保留词 vs 删除词](assets/kumo-post/11-HZDwc_8WAAAbAIV.jpg)

The rule behind all of it: one flaw per frame. A smudge, rumpled sheets, motion blur on a hand. Perfect is what gives it away.

### Step 4: spend the two seconds

The frame buys you two seconds. Second three is where the sale happens, so the product goes in her hand, not in the caption.

```
Vertical iPhone front-camera selfie at the beach, same black triangle bikini top. She holds a plain white unbranded sunscreen tube up close to the lens with her free hand, the tube slightly out of focus, her face sharp behind it, eyebrows raised like she is about to explain it. Hard midday sun, turquoise water behind, phone grain, candid, no text, no logos.
```

![产品植入：防晒霜管怼镜头（正文原文图）](assets/kumo-post/12-HZDwfByXUAEicTi.jpg)

One honest note: klein wrote fake lettering on the tube, a classic AI tell, so I blurred it afterwards. In a real ad, give the model a photo of your actual product as a second reference instead.

Then animate it. Use the frame as the start image and give the video model one line to say:

```
Use the start frame for her face, hair and outfit. One continuous 9:16 front-camera selfie, tight crop, the phone shakes slightly in her hand. She lifts the tube toward the lens and says: "okay, this is the only sunscreen that doesn't make me greasy." Natural voice, natural pauses, accurate lip sync, quiet beach ambience. No captions, no extra cuts, no identity drift. 4 seconds.
```

![成品视频帧（正文原文图）](assets/kumo-post/13-HZDzQmpXsAAF3Q4.jpg)

Then cut straight to the product doing its job: a close-up, a before and after, a screen recording if it's an app. Hook, then demo. The character never has to carry the sale alone.

### The lines I don't cross

→ Adult, on paper and on screen. The age goes in every prompt. Anything that could read as younger gets deleted.

→ Suggestive, never explicit. Swimwear, gym, pink light is the ceiling here. No nudity, no sexual acts.

→ Never a real face. No celebrity, no "make her look like…", no real influencer's photo as the reference. If you borrow anything from a real clip, borrow the movement, not the person.

→ Say it's AI. TikTok requires a label on realistic AI content, and I put "AI" in the caption everywhere else.

![TikTok 对写实 AI 内容的要求标注（正文原文图）](assets/kumo-post/14-HZD_mCtX0AALnuF.jpg)

### Where to run it

I made every image here locally with FLUX.2 klein, free if your Mac has the memory. If you'd rather not set that up, the whole workflow maps onto [Picsart](https://picsart.go.link/3HF2g) step by step:

![工具总览（正文原文图）](assets/kumo-post/15-HZD_jJyWsAAS9M5.jpg)

→ Step 1, the character: type / in Canvas and open the Character creator. Start from one of 160 ready-made characters or build her across six categories: person, features, face and hair, outfit, accessories, body. Every choice becomes a sentence in the prompt box that you can rewrite, so the Step 1 rules apply there too.

![Picsart 第 1 步：Character creator 截图](assets/kumo-post/16-HZD_gNbWoAAcUEE.jpg)

→ Step 2, the sheet: run the sheet prompts with her as the reference, then right-click her and choose Use → Create asset → Character. One primary image plus three views and a name, then @-mention her in any prompt.

![Picsart 第 2 步：建 Character 资产截图](assets/kumo-post/17-HZD_dT_WQAA4oUj.jpg)

→ Step 3, the frames: click her on the board and she drops into the prompt as a reference. Paste a scene prompt, set 9:16. New outfit, same face.

![Picsart 第 3 步：帧出图截图](assets/kumo-post/18-HZD_aYHX0AAhwmA.jpg)

→ Step 4, the hook: two ways. Recast: your own clip as the video, her as the picture, and she replaces whoever is in it with the original sound kept. Or right-click the frame, hit Animate and pick Seedance 2.5, Kling or Wan.

![Picsart 第 4 步：动起来截图](assets/kumo-post/19-HZD_VYLW0AAFdDD.jpg)

→ The edit: every take stays on the board. Open the keeper with Edit / trim video and the Sequencer trims, splits and saves it.

The numbers: Pro is $10.50 a month on the yearly plan ($15 month to month) with 500 credits a month, about 125 seconds of Seedance 2.5 video, plus unlimited Klein image generations. Their 18+ rules allow swimwear, lingerie and suggestive poses and ban nudity and sexual deepfakes of real people, so everything in this guide fits.

Try the prompts in Picsart: <https://picsart.go.link/3HF2g>

More of my AI UGC workflow, free: <https://kumo-ugc-kit.pages.dev>

Sex sells the stop. Your character, your frame and your first line decide whether anyone stays for second three.

Which opening would stop you: the beach wave, the car seat or the pink light?

---

## 中文翻译

（图片引用与原文相同，此处不再重复插入。文中「拨盘」「首帧」等译法为便于对照保留原概念。）

### 为什么它抓眼球

过去三周，我所在细分赛道里数据最好的三个 AI 角色帖子，都用了同一种开场画面。

海滩上的比基尼自拍。健身房里正在划船的赤裸上身男。粉色 LED 灯下的床照女孩。

28.8 万、23.6 万、12.8 万次播放。这些人没有一个真实存在，每个都是 AI 角色。

而同一时间我最火的一条发现？厨房里一段平平无奇的 day-in-the-life 日常短片。54.7 万播放、1.1 万收藏，完全不露皮肤。

一张表就讲完了整个「性感化 AI 内容」的故事：性感首帧能让拇指停下来，但它自己撑不起整个帖子。

所以这是一篇「关于停留」的提示词指南：怎么造一个成年、非裸露的 AI 角色，让它的首帧赢下这场滑动的比赛——我把用过的每一条提示词和每一条给的成图都放在里面。然后再讲怎么把那两秒花在真正卖货的事上。

本文出现的每个角色都是虚构的、明确成年、最多穿着泳装。

以下四条原因，与性有关的只有一条：

1. 我们会看更久。眼动研究反复得出同一结论：人看有吸引力的脸更久、移开视线更慢。在信息流里，「移开得更慢」就是整场游戏。
2. 首帧是静音状态下、缩略图尺寸上被判的。皮肤、脸、目光接触零点几秒就读完，产品图做不到。
3. 它像 FaceTime 不像广告。前置镜头、一臂距离、话说到一半。你的大脑会把它归档为「人」，而不是「品牌」。
4. AI 让这一切免费。过去一次海滩拍摄要一天时间、一个模特和一笔预算；现在只是一条提示词，所以你能测 20 个开场，而不是 1 个。

但下面这部分没人说。2018 年，伊利诺伊大学牵头做了一份汇集 78 项「广告性诉求」研究的元分析。性买到了什么：

大家记住了广告，没记住品牌。购买意向 0.01，约等于零。男性对广告打分更高（+0.27），女性更低（−0.38）。

我的解读：性只能买到注意力，别的什么都买不到。所以性感首帧只有一个任务——把人按住两秒；两秒之后的一切，都得由别的部分来完成卖货。

下面开始搭。

### 第 1 步：角色提示词

对我影响最大的三条规则：

→ 写出年龄。"An original fictional 26-year-old woman." 纸面成年、画面成年，每一条提示词都如此。

→ 给她三个锚点。鼻梁上的淡雀斑、唇上方的一颗小痣、金币项链。每条提示词里都重复它们——这就是你发现「脸漂移」的手段。

→ 要瑕疵，不要美貌。"Real texture and pores, no heavy makeup."「beautiful」「perfect skin」这些词正是 AI 脸看起来像 AI 的原因。

提示词（见原文代码块）：竖幅 iPhone 照片，髋部往上取景；虚构 26 岁女性，日晒漂白的棕色波浪及肩发、鼻梁淡雀斑、唇上小痣、绿棕瞳、暖色晒痕带真实毛孔质感、黑三角比基尼上衣+金币细项链；放松的半笑直视镜头；柔窗光、素白墙；自然皮肤、无浓妆、轻微手机噪点、无文字、无水印。

白墙是有意为之。这张图不是帖子，它是所有其他图像赖以生成的参考。

### 第 2 步：锁脸

文生图每跑一次给你一个新女人。编辑模式（edit）不会：把定妆图喂回去当参考图，并且每条提示词以一个 KEEP 句开头，把锚点列全。

KEEP 语义（见原文代码块）：保持这个完全相同的女人：同脸、同绿棕瞳、同鼻梁淡雀斑、同唇上小痣、同发色发型、同金币项链、同肤色。

然后做设定板（character sheet），两个诀窍：

→ 每个视角单独生成。一张图里塞六个视角会持续漂移；六次独立的编辑再拼网格，保持度高得多。

→ 让设定板穿钩子装。头部账号的设定板和视频穿同一套比基尼，于是第二张图也是展示图。

单格提示词（换视角只换姿势部分）见原文代码块：棚拍角色参考照、全身、同穿黑三角比基尼、赤足、灰无缝背景、均匀棚灯。

### 第 3 步：首帧——六个能停下拇指的开场

下面每条提示词都以 KEEP 句开头，并拿定妆图当参考（男角色有自己的提示词）。每一条各藏一个不同的技巧：

1. **海滩挥手**：首帧带动作。挥到一半的手、说到一半的笑，还没播放就先「像视频」；画面边缘的手机手臂暗示「她在自拍」。
2. **健身房镜子**：手机挡住半面镜子、丑丑的荧光顶光、镜面有指痕。丑光读作真实，棚光读作 AI。
3. **车座**：storytime 开场。黄金时刻光打半张脸、系着安全带、挑眉说话到一半。它承诺一个故事，于是人们等下去。
4. **粉光**：撩人的那一张。手机举在上手、暗光噪点、oversized T 恤滑落一边肩膀。暗示多于展示——红线就该画在这里。
5. **0.5x 超广角**：超广角是手机的签名。上半张大脸、身体向地面收缩：没有任何棚拍相机会这么拍，大脑读作「某人的 iPhone」。
6. **那个男的**：别跳过他。赤裸上身划船男拿到 23.6 万播放、近 4000 收藏——收藏比比基尼贴还多。要交替着发。

### 写实度拨盘

每一条提示词都在把图推向「手机」或推向「AI」。下面是我保留和删除的词（见原文表格图）：

一切背后的规则：**每帧只留一个瑕疵**。一道指痕、揉皱的床单、手上的运动模糊。完美才是穿帮点。

### 第 4 步：把那两秒花出去

首帧给你买来两秒。第 3 秒才是成交发生的地方，所以产品要放在她手里，而不是放在文案里。

产品镜头（见原文代码块）：海滩自拍的同一装束，她另一只手把一支无标的白色防晒霜管举近镜头，管子略微虚焦、脸在后面清晰、扬眉似要开始讲解；正午硬阳光、青绿海水；无文字、无 logo。

一点坦白：klein 在管子上画了假字母——经典 AI 穿帮——所以我后来把它模糊掉了。真投放时应该把你真实产品的照片作为第二张参考图给模型。

然后让它动起来：拿这帧当起始帧，给视频模型一句台词：

台词示意："okay, this is the only sunscreen that doesn't make me greasy."（见原文完整代码块：9:16 连续前置自拍、手持微抖、自然语速停顿、精确对口型、海边环境音、无字幕无切镜、无身份漂移、4 秒。）

后面直接切产品干活的镜头：特写、前后对比、App 就切屏幕录制。钩子在前，演示在后——角色不必一个人扛下卖货。

### 我不越过的线

→ 成年，纸面与画面都要。年龄写在每条提示词里，任何可能被读成未成年的描述一律删掉。

→ 暗示，不裸露。泳装、健身、粉光就是天花板。不裸体、不性行为。

→ 永远不碰真脸。不碰名人、不碰「把她做得像……」、不拿真实网红的照片当参考。想borrowing真实视频就借动作，不借人。

→ 标明是 AI。TikTok 要求写实 AI 内容打标，其他平台我都在文案里写「AI」。

### 在哪跑

我这里的图全部是用 FLUX.2 klein 在本地出的——你的 Mac 内存够就免费。不想折腾的话，整套工作流可以按步骤映射到 Picsart：

→ 第 1 步 建角色：在 Canvas 里输入 / 打开 Character creator；160 个现成角色起步，或按六类搭建（person / features / face and hair / outfit / accessories / body），每个选择都会变成提示词框里一句可改写的话，第 1 步的三条规则照用。

→ 第 2 步 设定板：拿她当参考跑设定板提示词，然后右键她选 Use → Create asset → Character：一张主图加三个视角和名字，之后在任何提示词里 @ 她即可。

→ 第 3 步 出帧：点画板上的她，她会作为参考图进入提示词；贴入场景提示词、设 9:16。新装束，同一张脸。

→ 第 4 步 钩子：两种做法。Recast：用你的实拍片段当视频、她当图，她替换掉原片里的人并保留原音；或者右键这帧点 Animate，选 Seedance 2.5、Kling 或 Wan。

→ 剪辑：每一条 take 都留在画板上，用 Edit / trim video 打开要的那条，Sequencer 完成裁剪、拆分和保存。

价格：Pro 年付 $10.50/月（月付 $15），含每月 500 credits，约合 125 秒 Seedance 2.5 视频，外加无限的 Klein 图像生成。其 18+ 规则允许泳装、内衣和暗示性姿势，禁止裸露与真实人物的性向深伪，本文工作流全部合规。

性感买到的只是停留。你的角色、你的首帧和你的第一句话，决定有没有人留下来看第 3 秒。

会让你停下来的会是哪个开场：海滩挥手、车座，还是粉光？
