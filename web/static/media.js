/* 图片墙 / contact sheet / 大图查看 / 弹层面板 / markdown 展示。 */

/* 复制文本：clipboard API 优先，execCommand 兜底（返回是否成功）。 */
async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (err) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_err) {
      ok = false;
    }
    ta.remove();
    return ok;
  }
}

/* 轻量 markdown 渲染（转义后输出，不支持任意 HTML 注入）：
   标题 / hr / 引用 / 围栏代码 / 表格 / 列表 / 段落，行内 **加粗** `code` [链接](url)。 */
function renderMarkdown(src) {
  const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*]+)\*/g, "<em>$1</em>")
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  const lines = String(src || "").replace(/\r\n/g, "\n").split("\n");
  const out = [];
  let buf = [];
  const flush = () => {
    if (buf.length) out.push(`<p>${buf.map(inline).join("<br>")}</p>`);
    buf = [];
  };
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      flush();
      const body = [];
      i += 1;
      while (i < lines.length && !/^\s*```/.test(lines[i])) {
        body.push(lines[i]);
        i += 1;
      }
      i += 1; // 收尾围栏
      out.push(`<pre>${esc(body.join("\n"))}</pre>`);
      continue;
    }
    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      flush();
      const level = heading[1].length;
      out.push(`<h${level}>${inline(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      flush();
      out.push("<hr>");
      i += 1;
      continue;
    }
    if (/^\s*>\s?/.test(line)) {
      flush();
      const body = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        body.push(lines[i].replace(/^\s*>\s?/, ""));
        i += 1;
      }
      out.push(`<blockquote>${body.map(inline).join("<br>")}</blockquote>`);
      continue;
    }
    if (/^\s*\|.*\|\s*$/.test(line) && /^\s*\|[\s:|-]+\|\s*$/.test(lines[i + 1] || "")) {
      flush();
      const rows = [];
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
        rows.push(lines[i]);
        i += 1;
      }
      const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => inline(c.trim()));
      const [head, , ...rest] = rows;
      out.push(
        "<table><thead><tr>" + cells(head).map((c) => `<th>${c}</th>`).join("") + "</tr></thead><tbody>"
        + rest.map((r) => "<tr>" + cells(r).map((c) => `<td>${c}</td>`).join("") + "</tr>").join("")
        + "</tbody></table>"
      );
      continue;
    }
    if (/^\s*(?:[-*+]|\d+[.)])\s+/.test(line)) {
      flush();
      const ordered = /^\s*\d/.test(line);
      const items = [];
      while (i < lines.length) {
        const m = lines[i].match(/^\s*(?:[-*+]|\d+[.)])\s+(.*)$/);
        if (!m) break;
        items.push(`<li>${inline(m[1])}</li>`);
        i += 1;
      }
      out.push(ordered ? `<ol>${items.join("")}</ol>` : `<ul>${items.join("")}</ul>`);
      continue;
    }
    if (!line.trim()) {
      flush();
      i += 1;
      continue;
    }
    buf.push(line.trim());
    i += 1;
  }
  flush();
  return out.join("\n");
}

const Media = {
  currentRunId: null,
  currentData: null,
  view: "images",

  async loadImages(runId) {
    this.currentRunId = runId;
    const data = await api(`/runs/${encodeURIComponent(runId)}/images`);
    this.currentData = data;
    this.renderImages(data);
    this.setStatus(`图片 ${data.completed}/${data.items.length} 完成${data.errors ? `，失败 ${data.errors}` : ""}`);
    // 生成页轮次条同步计数（app.js 提供，media.js 先加载、运行时才有）
    if (typeof updateRoundStatus === "function") updateRoundStatus(data);
    return data;
  },

  async syncImages(runId) {
    await api(`/runs/${encodeURIComponent(runId)}/sync-outputs`, {
      method: "POST",
      body: JSON.stringify({ build_sheets: true }),
    });
    await this.loadImages(runId);
    return this.currentData;
  },

  renderImages(data) {
    const grid = $("#result-images");
    if (!grid || !data) return;
    grid.innerHTML = "";
    grid.setAttribute("data-lb-group", "");
    if (data.contact_sheet) {
      const card = document.createElement("div");
      card.className = "image-card sheet-card";
      const sheetImageSrc = `/runs/${encodeURIComponent(data.run_id)}/sheets/contact`;
      card.innerHTML = `<img src="${sheetImageSrc}" loading="lazy" alt="contact sheet"><div class="image-meta"><span>Contact sheet</span><button class="btn-icon" data-sheet title="查看" aria-label="查看">${icon("eye")}</button></div>`;
      card.querySelector("img").addEventListener("click", () =>
        this.showImageModal(sheetImageSrc, "Contact sheet"));
      card.querySelector("button[data-sheet]").addEventListener("click", () =>
        this.showImageModal(`/runs/${encodeURIComponent(data.run_id)}/sheets/contact`, "Contact sheet"));
      grid.appendChild(card);
    }
    for (const item of data.items) {
      const card = document.createElement("div");
      card.className = "image-card";
      const imageSrc = item.thumb_url || item.primary_url;
      const promptText = String(item.text || "").trim();
      // 提示词 / 复制 / 重生成（与档案图片槽位同一套弹层：可滚动 pre + 复制全文）—— 常用动词走图标（design-system 图标按钮规范）
      let actionsHtml = promptText
        ? `<button class="btn-icon" data-prompt-view title="查看提示词" aria-label="查看提示词">${icon("eye")}</button><button class="btn-icon" data-prompt-copy title="复制提示词" aria-label="复制提示词">${icon("copy")}</button><button class="btn-icon" data-regen title="重生成（同一提示词换个随机种子重推）" aria-label="重生成">${icon("refresh")}</button>`
        : `<span class="hint">（无提示词记录）</span>`;
      if (item.labeled_url) {
        actionsHtml =
          `<button class="btn-icon" data-labeled title="贴字图（labeled/，原图不动）" aria-label="贴字图">${icon("eye")}</button>` +
          actionsHtml;
      }
      if (imageSrc) {
        const fullUrl = item.original_url || item.primary_url;
        const cap = `#${String(item.item_index).padStart(3, "0")} ${item.variant_id || ""}`.trim();
        card.innerHTML = `<img src="${imageSrc}" alt="${item.variant_id || `图片 ${item.item_index}`}" loading="lazy" data-lb-url="${escapeHtml(fullUrl || "")}" data-lb-cap="${escapeHtml(cap)}"><div class="image-meta"><strong>#${String(item.item_index).padStart(3, "0")}</strong><span>${item.variant_id}</span></div><div class="image-actions">${actionsHtml}</div>`;
        card.querySelector("img").addEventListener("click", (ev) =>
          this.showGalleryFrom(ev.currentTarget));
      } else {
        card.innerHTML = `<div class="image-placeholder"><strong>#${String(item.item_index).padStart(3, "0")}</strong><span>${item.variant_id}</span><span>${item.status}</span></div><div class="image-actions">${actionsHtml}</div>`;
      }
      const labeledBtn = card.querySelector("[data-labeled]");
      if (labeledBtn) {
        labeledBtn.addEventListener("click", () =>
          this.showImageModal(item.labeled_url, `#${String(item.item_index).padStart(3, "0")} ${item.variant_id} · 贴字`));
      }
      // labeled 按钮打开贴字原图（不进结果墙那组；组里只有原图/贴字混在一起会串）
      const viewBtn = card.querySelector("[data-prompt-view]");
      if (viewBtn) {
        viewBtn.addEventListener("click", () =>
          this.showTextModal(`#${String(item.item_index).padStart(3, "0")} ${item.variant_id} · 提示词`, promptText, { copyable: true }));
      }
      const copyBtn = card.querySelector("[data-prompt-copy]");
      if (copyBtn) {
        copyBtn.addEventListener("click", async () => {
          const ok = await copyText(promptText);
          copyBtn.innerHTML = icon(ok ? "check" : "refresh"); // 图标反馈，1.5s 后还原
          setTimeout(() => { copyBtn.innerHTML = icon("copy"); }, 1500);
        });
      }
      const regenBtn = card.querySelector("[data-regen]");
      if (regenBtn) {
        regenBtn.addEventListener("click", async () => {
          const label = `#${String(item.item_index).padStart(3, "0")}`;
          // 与「生成」按钮同一约定：点按钮时随机取一个采样种子（0–100000）；
          // 提示词/出图设置不变，由后端重放上批入队快照。
          const seed = Math.floor(Math.random() * 100001);
          regenBtn.disabled = true;
          Media.setStatus(`${label} 重新生成中…（种子 ${seed}）`);
          const runId = data.run_id;
          let out;
          try {
            out = await api(`/runs/${encodeURIComponent(runId)}/regenerate`, {
              method: "POST",
              body: JSON.stringify({ item_index: item.item_index, seed }),
            });
          } catch (err) {
            Media.setStatus(`${label} 重新生成失败：${err.message}`, true);
            regenBtn.disabled = false;
            return;
          }
          if (!out.ok) {
            // 已入队但等待超时：稍后同步取图，按钮恢复可点
            Media.setStatus(`${label} ${out.error || "已入队但出图超时"}`, true);
            regenBtn.disabled = false;
            return;
          }
          try {
            // wait=true 时服务端已等到该条出图；同步覆盖下载新图 + 重建 contact sheet + 刷墙
            await Media.syncImages(runId);
            Media.setStatus(`${label} 已重新生成（种子 ${out.seed}）`);
          } catch (err) {
            Media.setStatus(`${label} 已入队，同步失败：${err.message}（稍后点「同步图片」）`, true);
          }
        });
      }
      grid.appendChild(card);
    }
    for (const vid of data.videos || []) {
      const card = document.createElement("div");
      card.className = "image-card video-card";
      card.innerHTML = `<video controls preload="metadata" src="${vid.url}"></video><div class="image-meta"><strong>合成视频</strong><span>${vid.name}</span></div><div class="image-actions"><a class="btn btn-icon" href="${vid.url}" download title="下载 MP4" aria-label="下载 MP4">${icon("download")}</a></div>`;
      grid.appendChild(card);
    }
  },

  /* 弹层可能叠开（如选图里再确认）：按剩余的 .image-overlay 数量同步 body.modal-open，
     不能在关一层时无条件摘掉（底下那层还开着）。 */
  syncModalOpen() {
    document.body.classList.toggle("modal-open", !!document.querySelector(".image-overlay"));
  },

  /* 通用弹层：标题 + 自定义内容（Esc / 点遮罩 / 关闭按钮退出）。build(body, close)。 */
  showPanelModal(title, build) {
    const overlay = document.createElement("div");
    const close = () => {
      document.removeEventListener("keydown", handleKey);
      overlay.remove();
      Media.syncModalOpen();
    };
    const handleKey = (event) => {
      if (event.key === "Escape") close();
    };
    overlay.className = "image-overlay";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    overlay.innerHTML = `<div class="image-modal prompt-modal"><div class="modal-head"><strong></strong><button class="btn-icon" data-close title="关闭" aria-label="关闭">${icon("x")}</button></div><div class="modal-body"></div></div>`;
    overlay.querySelector(".modal-head strong").textContent = title || "";
    overlay.querySelector("[data-close]").addEventListener("click", close);
    overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
    document.addEventListener("keydown", handleKey);
    document.body.classList.add("modal-open");
    build(overlay.querySelector(".modal-body"), close);
    document.body.appendChild(overlay);
    overlay.querySelector("[data-close]")?.focus();
  },

  /* 只读文本弹层（长提示词查看）；copyable 时附一个复制按钮。 */
  showTextModal(title, text, { copyable = false } = {}) {
    this.showPanelModal(title, (body) => {
      const pre = document.createElement("pre");
      pre.className = "prompt-view";
      pre.textContent = text || "";
      body.appendChild(pre);
      if (copyable) {
        const btn = document.createElement("button");
        btn.className = "btn-icon";
        btn.title = "复制全文";
        btn.setAttribute("aria-label", "复制全文");
        btn.innerHTML = icon("copy");
        btn.addEventListener("click", async () => {
          const ok = await copyText(text);
          btn.innerHTML = icon(ok ? "check" : "refresh");
          setTimeout(() => { btn.innerHTML = icon("copy"); }, 1500);
        });
        body.appendChild(btn);
      }
    });
  },

  /* 大图弹层。第三个参数 { items, index } 传整组（[{ url, cap }]）时组内左右切换
     （按钮 / 键盘 ←→ 循环，带 1 / N 计数与预取）；不传即单图（旧调用兼容）。Esc / 点遮罩 / 关闭钮退出。 */
  showImageModal(url, caption, { items = null, index = 0 } = {}) {
    if (!url) return;
    let gallery = null;
    let cur = 0;
    if (Array.isArray(items)) {
      gallery = items
        .map((it) => ({ url: it && it.url, cap: (it && (it.cap ?? it.caption)) || "" }))
        .filter((it) => it.url);
      const found = gallery.findIndex((it) => it.url === url);
      if (found >= 0) cur = found;
      else if (!gallery.length) gallery = null;
      else {
        // 点开的图不在组里（比如传了缩略图而组里是原图）：保留它做首项，眼前这张不许换掉
        gallery = [{ url, cap: caption || "" }, ...gallery];
        cur = 0;
      }
    }
    if (!gallery) gallery = [{ url, cap: caption || "" }];
    const multi = gallery.length > 1;
    const overlay = document.createElement("div");
    const close = () => {
      document.removeEventListener("keydown", handleKey);
      overlay.remove();
      Media.syncModalOpen();
    };
    const paint = () => {
      const it = gallery[cur];
      img.src = it.url;
      pre.textContent = it.cap || "";
      pre.hidden = !it.cap;
      if (countEl) countEl.textContent = `${cur + 1} / ${gallery.length}`;
      if (multi) {
        // 预取相邻两张，翻页不用等加载
        [cur - 1, cur + 1].forEach((n) => {
          const neighbor = gallery[(n + gallery.length) % gallery.length];
          if (neighbor) new Image().src = neighbor.url;
        });
      }
    };
    const step = (delta) => {
      if (!multi) return;
      cur = (cur + delta + gallery.length) % gallery.length;
      paint();
    };
    const handleKey = (event) => {
      if (event.key === "Escape") { close(); return; }
      if (!multi) return;
      if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
      else if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
    };
    overlay.className = "image-overlay";
    overlay.setAttribute("role", "dialog");
    overlay.setAttribute("aria-modal", "true");
    // 与 showPanelModal 同一骨架：modal-head（右上是组切换计数 + 关闭钮）+ modal-body（图片 + 可选图注）
    overlay.innerHTML =
      `<div class="image-modal"><div class="modal-head"><strong></strong><div class="modal-head-tools">` +
      (multi
        ? `<button class="btn-icon" data-nav="prev" title="上一张（←）" aria-label="上一张">${icon("chevron-left")}</button>` +
          `<span class="modal-count"></span>` +
          `<button class="btn-icon" data-nav="next" title="下一张（→）" aria-label="下一张">${icon("chevron-right")}</button>`
        : "") +
      `<button class="btn-icon" data-close title="关闭" aria-label="关闭">${icon("x")}</button></div></div>` +
      `<div class="modal-body"><img alt="生成结果"><pre hidden></pre></div></div>`;
    const img = overlay.querySelector(".modal-body img");
    const pre = overlay.querySelector(".modal-body pre");
    const countEl = overlay.querySelector(".modal-count");
    const prevBtn = overlay.querySelector('[data-nav="prev"]');
    const nextBtn = overlay.querySelector('[data-nav="next"]');
    if (prevBtn) prevBtn.addEventListener("click", () => step(-1));
    if (nextBtn) nextBtn.addEventListener("click", () => step(1));
    paint();
    overlay.querySelector("[data-close]").addEventListener("click", close);
    overlay.addEventListener("click", (event) => { if (event.target === overlay) close(); });
    document.addEventListener("keydown", handleKey);
    document.body.classList.add("modal-open");
    document.body.appendChild(overlay);
    overlay.querySelector("[data-close]")?.focus();
  },

  /* 组内浏览入口：容器标 [data-lb-group]，其中带 [data-lb-url] 的元素按 DOM 顺序成组，
     图注取 data-lb-cap（可选）；点谁停在谁。 */
  showGalleryFrom(el) {
    if (!el) return;
    const box = el.closest("[data-lb-group]") || document;
    const nodes = Array.from(box.querySelectorAll("[data-lb-url]")).filter((n) => n.dataset.lbUrl);
    const items = nodes.map((n) => ({ url: n.dataset.lbUrl, cap: n.dataset.lbCap || "" }));
    const index = Math.max(0, nodes.indexOf(el));
    this.showImageModal(el.dataset.lbUrl, el.dataset.lbCap || "", { items, index });
  },

  /* 统一确认弹层（Promise<boolean>）：确认 = true；取消 / Esc / 点遮罩 / 关闭钮 = false。
     danger 时确认钮走红色（button.danger）。替代逐页的 window.confirm()。 */
  showConfirm({ title = "确认操作", message = "", confirmLabel = "删除", cancelLabel = "取消", danger = true } = {}) {
    return new Promise((resolve) => {
      const overlay = document.createElement("div");
      let settled = false;
      const settle = (value) => {
        if (settled) return;
        settled = true;
        document.removeEventListener("keydown", handleKey);
        overlay.remove();
        Media.syncModalOpen();
        resolve(value);
      };
      const handleKey = (event) => { if (event.key === "Escape") settle(false); };
      overlay.className = "image-overlay";
      overlay.setAttribute("role", "dialog");
      overlay.setAttribute("aria-modal", "true");
      // 与 showImageModal 同一骨架，只换了 body 内容；宽度用 .confirm-modal 收窄
      overlay.innerHTML =
        `<div class="image-modal confirm-modal"><div class="modal-head"><strong></strong><button class="btn-icon" data-close title="关闭" aria-label="关闭">${icon("x")}</button></div>` +
        `<div class="modal-body"><p class="confirm-message"></p><div class="confirm-actions"><button type="button" class="confirm-ok${danger ? " danger" : ""}" data-confirm></button><button type="button" data-cancel></button></div></div></div>`;
      overlay.querySelector(".modal-head strong").textContent = title || "";
      overlay.querySelector(".confirm-message").textContent = message || "";
      const okBtn = overlay.querySelector("[data-confirm]");
      okBtn.textContent = confirmLabel;
      overlay.querySelector("[data-cancel]").textContent = cancelLabel;
      okBtn.addEventListener("click", () => settle(true));
      overlay.querySelector("[data-cancel]").addEventListener("click", () => settle(false));
      overlay.querySelector("[data-close]").addEventListener("click", () => settle(false));
      overlay.addEventListener("click", (event) => { if (event.target === overlay) settle(false); });
      document.addEventListener("keydown", handleKey);
      document.body.classList.add("modal-open");
      document.body.appendChild(overlay);
      okBtn.focus();
    });
  },

  /* 「从最近生成」选图：列图片页最近的出图记录（只列有图的），点卡片即选定。
     带搜索框 + 全部/♥ 收藏筛选（与图片页「最近生成」同一个 /adhoc?q=&favorite= 接口）；
     卡片右上角收藏徽章点了不选卡（直接切换收藏）。
     onPick(rec) 收到 /adhoc 列表记录（含 run_id / prompt），由调用方决定装进首帧还是参考图。 */
  pickRecentImage(onPick, { title = "从最近生成选择" } = {}) {
    this.showPanelModal(title, (body, close) => {
      const filter = document.createElement("div");
      filter.className = "recent-filter";
      const input = document.createElement("input");
      input.type = "search";
      input.placeholder = "搜索提示词 / run_id / 种子 / 模型 / 日期";
      input.setAttribute("aria-label", "搜索最近生成");
      filter.appendChild(input);
      const favSeg = document.createElement("div");
      favSeg.className = "segmented seg-sm";
      favSeg.setAttribute("role", "group");
      favSeg.setAttribute("aria-label", "按收藏筛选");
      favSeg.innerHTML =
        `<button type="button" class="seg active" data-fav="">全部</button>` +
        `<button type="button" class="seg" data-fav="1">♥ 收藏</button>`;
      filter.appendChild(favSeg);
      const grid = document.createElement("div");
      grid.className = "image-grid ref-picker-grid";
      body.replaceChildren(filter, grid);
      let seq = 0;
      let timer = null;
      let favOnly = false;
      const emptyHint = (q) => {
        if (q) {
          return favOnly
            ? "没有匹配的收藏图 —— 换个关键词"
            : "没有匹配的图片记录 —— 换个关键词";
        }
        return favOnly
          ? "还没有收藏的图 —— 在图片页或这里点卡片右上角「收藏」"
          : "还没有可用的图 —— 先在图片页出几张图";
      };
      const load = (q) => {
        const mine = ++seq;
        const params = new URLSearchParams({ limit: "48" });
        if (q) params.set("q", q);
        if (favOnly) params.set("favorite", "1");
        grid.innerHTML = `<span class="hint">加载中…</span>`;
        api(`/adhoc?${params.toString()}`)
          .then((all) => {
            if (mine !== seq) return;
            const records = (all || []).filter((r) => r.has_image);
            grid.innerHTML = "";
            if (!records.length) {
              grid.innerHTML = `<span class="hint">${emptyHint(q)}</span>`;
              return;
            }
            for (const rec of records) {
              const card = document.createElement("div");
              card.className = "image-card";
              card.innerHTML =
                `<img src="/adhoc/${encodeURIComponent(rec.run_id)}/thumb" alt="" loading="lazy">` +
                `<div class="image-meta"><span>${escapeHtml(rec.backend || "")}</span>` +
                `<span>${escapeHtml((rec.created_at || "").slice(5, 16))}</span></div>`;
              card.title = rec.prompt || rec.run_id;
              card.addEventListener("click", () => {
                close();
                onPick(rec);
              });
              card.appendChild(adhocFavoriteBadge(rec, {
                onSettled: (val) => {
                  if (!favOnly || val) return;
                  card.remove();
                  if (!grid.querySelector(".image-card")) {
                    grid.innerHTML = `<span class="hint">${emptyHint(input.value.trim())}</span>`;
                  }
                },
              }));
              grid.appendChild(card);
            }
          })
          .catch((err) => {
            if (mine !== seq) return;
            grid.innerHTML = `<span class="hint">加载失败：${escapeHtml(err.message)}</span>`;
          });
      };
      input.addEventListener("input", () => {
        clearTimeout(timer);
        timer = setTimeout(() => load(input.value.trim()), 250);
      });
      input.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter") return;
        clearTimeout(timer);
        load(input.value.trim());
      });
      favSeg.querySelectorAll(".seg").forEach((btn) =>
        btn.addEventListener("click", () => {
          const next = !!btn.dataset.fav;
          if (favOnly === next) return;
          favOnly = next;
          favSeg.querySelectorAll(".seg").forEach((b) =>
            b.classList.toggle("active", (!!b.dataset.fav) === favOnly)
          );
          load(input.value.trim());
        })
      );
      load("");
    });
  },

  /* 「从最近生成」选视频：列图片页最近的视频记录（只列有成片的），点卡片即选定。
     与 pickRecentImage 同构 —— onPick(rec) 收到 /videos 列表记录（含 run_id），
     由调用方决定装进哪里；产物是 run 的落盘成片，run_id 由服务端解析回真实路径。 */
  pickRecentVideo(onPick, { title = "从最近生成选择" } = {}) {
    this.showPanelModal(title, (body, close) => {
      body.innerHTML = `<span class="hint">加载中…</span>`;
      api("/videos?limit=24")
        .then((all) => {
          const records = (all || []).filter((r) => r.has_video);
          const grid = document.createElement("div");
          grid.className = "image-grid ref-picker-grid";
          if (!records.length) {
            grid.innerHTML = `<span class="hint">还没有可用的视频 —— 先在「视频」页出几段片子</span>`;
          }
          for (const rec of records) {
            const card = document.createElement("div");
            card.className = "image-card video-card";
            const vid = document.createElement("video");
            vid.controls = true;
            vid.preload = "metadata";
            vid.poster = `/videos/${encodeURIComponent(rec.run_id)}/poster`;
            vid.src = `/videos/${encodeURIComponent(rec.run_id)}/video`;
            card.appendChild(vid);
            const meta = document.createElement("div");
            meta.className = "image-meta";
            meta.innerHTML = `<span>${escapeHtml(rec.backend === "dreamina" ? "即梦" : "OpenRouter")}</span>` +
              `<span>${escapeHtml((rec.created_at || "").slice(5, 16))}</span>`;
            card.appendChild(meta);
            card.title = rec.prompt || rec.run_id;
            card.addEventListener("click", () => {
              close();
              onPick(rec);
            });
            grid.appendChild(card);
          }
          body.replaceChildren(grid);
        })
        .catch((err) => {
          body.innerHTML = `<span class="hint">加载失败：${escapeHtml(err.message)}</span>`;
        });
    });
  },

  setView(view) {
    this.view = view;
    const grid = $("#result-images");
    const table = $("#result-table-wrap");
    if (!grid || !table) return;
    grid.hidden = view !== "images";
    table.hidden = view !== "table";
    $("#btn-view-images").classList.toggle("active", view === "images");
    $("#btn-view-table").classList.toggle("active", view === "table");
    $("#btn-view-images").setAttribute("aria-pressed", view === "images" ? "true" : "false");
    $("#btn-view-table").setAttribute("aria-pressed", view === "table" ? "true" : "false");
  },
  setStatus(text, isError = false) {
    const el = $("#image-status");
    if (!el) return;
    el.textContent = text;
    el.classList.toggle("error", isError);
  },
};
