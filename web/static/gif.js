/* GIF 页（web 面板）：提示词 → 一张动画图（OpenRouter gpt-image-2.6 系 output_format=gif）。
   与音乐页同构（同步通路，无轮询）+ 视频页的参考图区（genrefs.js 弹层，spec 映射同款）。
   帧参数（frame_count 2-64 / frame_duration_ms 20-2000）留空 = 不发，跟随 provider 默认；
   画幅/质量按所选模型的目录枚举填下拉，空 = 不发送。参考图 = i2i（把已有图动画化），
   spec 解析与 /videos 同一套（staged/run_id/subject/pose/face/costume 六种来源，
   role 被忽略 —— GIF 没有锚定句）。 */

const GIF_RECENT_PAGE_SIZE = 24;

const gifState = {
  catalog: null,
  recentPage: 0,
  recentSeq: 0,
  references: [],
};

function currentGifModelId() {
  return $("#gif-model").value || "";
}

/* ---------- 模型目录 ---------- */

async function loadGifCatalog(refresh) {
  try {
    gifState.catalog = await api(`/gifs/models${refresh ? "?refresh=true" : ""}`);
  } catch (err) {
    gifState.catalog = { data: [], default_model: "" };
    setStatus($("#gif-status"), `模型目录加载失败：${err.message}`, true);
  }
  applyGifCatalog();
}

function applyGifCatalog() {
  const catalog = gifState.catalog || { data: [], default_model: "" };
  const models = catalog.data || [];
  const sel = $("#gif-model");
  const def = catalog.default_model || "";
  sel.innerHTML = [`<option value="">跟随默认（${escapeHtml(def || "未配置")}）</option>`]
    .concat(models.map((m) =>
      `<option value="${escapeHtml(m.id)}">${escapeHtml(m.name || m.id)}</option>`))
    .join("");
  sel.value = "";
  fillGifParamEnums();
}

function fillGifParamEnums() {
  // 跟随默认时用默认模型的枚举兜底（模型没选 = 生效的是默认模型）
  const catalog = gifState.catalog || { data: [], default_model: "" };
  const modelId = currentGifModelId() || catalog.default_model;
  const entry = (catalog.data || []).find((m) => m.id === modelId) || {};
  const optionHtml = (placeholder, values) =>
    [`<option value="">${escapeHtml(placeholder)}</option>`]
      .concat((values || []).map((v) => `<option value="${escapeHtml(v)}">${escapeHtml(v)}</option>`))
      .join("");
  const bgLabels = {
    auto: "auto（不发送）",
    transparent: "transparent（透明/无背景）",
    opaque: "opaque（不透明）",
  };
  $("#gif-aspect").innerHTML = optionHtml("跟随模型（auto）", entry.supported_aspect_ratios);
  $("#gif-quality").innerHTML = optionHtml("（不发送）", entry.supported_qualities);
  $("#gif-background").innerHTML = [`<option value="">跟随模型（auto）</option>`]
    .concat((entry.supported_backgrounds || []).map((v) =>
      `<option value="${escapeHtml(v)}">${escapeHtml(bgLabels[v] || v)}</option>`))
    .join("");
}

/* ---------- 参考图区（照 video.js 的三段式：state/render/wiring） ---------- */

function releaseGifRef(ref) {
  if (ref && ref.localUrl) URL.revokeObjectURL(ref.localUrl);
}

function updateGifRefCount() {
  $("#gif-ref-count").textContent = `已选 ${gifState.references.length} 张`;
}

function renderGifRefs() {
  const box = $("#gif-ref-list");
  box.innerHTML = "";
  box.setAttribute("data-lb-group", "");
  if (!gifState.references.length) {
    const empty = document.createElement("div");
    empty.className = "ref-empty";
    empty.textContent = "暂无参考图";
    box.appendChild(empty);
  }
  gifState.references.forEach((ref, index) => {
    const el = document.createElement("div");
    el.className = "ref-pick";
    el.innerHTML = `${ref.url ? `<img src="${ref.url}" alt="" data-lb-url="${escapeHtml(ref.url)}" data-lb-cap="${escapeHtml(ref.name || "")}">` : `<span class="ref-thumb-empty"></span>`}
      <span class="ref-name">${escapeHtml(ref.name || "参考图 " + (index + 1))}</span>
      <span class="badge">#${index + 1}</span>`;
    const img = el.querySelector("img");
    if (img) {
      img.title = "预览大图";
      img.addEventListener("click", (ev) => {
        ev.stopPropagation();
        Media.showGalleryFrom(img);
      });
    }
    const del = document.createElement("button");
    del.type = "button";
    del.className = "btn-icon";
    del.title = "移除";
    del.setAttribute("aria-label", "移除");
    del.innerHTML = icon("x");
    del.addEventListener("click", () => removeGifRef(index));
    el.appendChild(del);
    box.appendChild(el);
  });
  updateGifRefCount();
}

async function removeGifRef(index) {
  const ref = gifState.references[index];
  if (ref && ref.type === "staged") {
    try {
      await api(`/gifs/references/${encodeURIComponent(ref.id)}`, { method: "DELETE" });
    } catch {
      /* 暂存文件可能已被清理，忽略 */
    }
  }
  releaseGifRef(ref);
  gifState.references.splice(index, 1);
  renderGifRefs();
}

$("#gif-ref-file").addEventListener("change", async (ev) => {
  const files = Array.from(ev.target.files || []);
  ev.target.value = "";
  for (const file of files) {
    if (gifState.references.length >= 4) {
      setStatus($("#gif-status"), "参考图最多 4 张", true);
      break;
    }
    try {
      const out = await apiUpload("/gifs/references", file);
      gifState.references.push({
        type: "staged",
        id: out.id,
        name: out.name || file.name,
        url: URL.createObjectURL(file),
        localUrl: true,
      });
    } catch (err) {
      setStatus($("#gif-status"), `上传失败：${err.message}`, true);
    }
  }
  renderGifRefs();
});

$("#btn-gif-ref-clear").addEventListener("click", async () => {
  for (const ref of gifState.references.filter((r) => r.type === "staged")) {
    try {
      await api(`/gifs/references/${encodeURIComponent(ref.id)}`, { method: "DELETE" });
    } catch { /* 已清理 */ }
  }
  gifState.references.forEach(releaseGifRef);
  gifState.references = [];
  renderGifRefs();
  setStatus($("#gif-status"), "参考图已清空");
});

/* 参考图弹层选图（引擎在 genrefs.js —— 与图片页/视频页同一套弹层） */
$("#btn-gif-ref-subject").addEventListener("click", () => {
  if (gifState.references.length >= 4) return setStatus($("#gif-status"), "参考图最多 4 张", true);
  GenRefs.showSubjectBrowser((pick) => {
    gifState.references.push({
      type: "subject",
      subject_id: pick.subject_id,
      kind: pick.kind,
      name: pick.name || `${pick.subject_id} / ${pick.label || pick.kind}`,
      url: pick.url,
    });
    renderGifRefs();
    setStatus($("#gif-status"), "已加入参考图");
  });
});

/* 动作库（线稿/深度）：pick.source = 库 id，转成 ref.pose_source */
$("#btn-gif-ref-pose").addEventListener("click", () => {
  if (gifState.references.length >= 4) return setStatus($("#gif-status"), "参考图最多 4 张", true);
  GenRefs.showPoseBrowser((pick) => {
    gifState.references.push({
      type: "pose",
      pose_id: pick.pose_id,
      angle: pick.angle,
      pose_source: pick.source || "",
      name: pick.name || pick.pose_id,
      url: pick.url,
    });
    renderGifRefs();
    setStatus($("#gif-status"), "已加入参考图");
  });
});

/* 人脸库（AI 架构虚构人物） */
$("#btn-gif-ref-face").addEventListener("click", () => {
  if (gifState.references.length >= 4) return setStatus($("#gif-status"), "参考图最多 4 张", true);
  GenRefs.showFaceBrowser((pick) => {
    gifState.references.push({
      type: "face",
      face_id: pick.face_id,
      face_source: pick.source || "",
      name: pick.name || pick.face_id,
      url: pick.url,
    });
    renderGifRefs();
    setStatus($("#gif-status"), "已加入参考图");
  });
});

/* 服饰库（requireImage = 纯文本条目禁选 —— 参考图必须真有图可发） */
$("#btn-gif-ref-costume").addEventListener("click", () => {
  if (gifState.references.length >= 4) return setStatus($("#gif-status"), "参考图最多 4 张", true);
  GenRefs.showCostumeBrowser((pick) => {
    gifState.references.push({
      type: "costume",
      costume_id: pick.item_id,
      costume_source: pick.source_id || "",
      name: pick.name || pick.item_id,
      url: pick.url,
    });
    renderGifRefs();
    setStatus($("#gif-status"), "已加入参考图");
  }, { requireImage: true });
});

/* 最近生成（图片页出的图）：直接当参考图，不用先下载再上传 */
$("#btn-gif-ref-recent").addEventListener("click", () => {
  if (gifState.references.length >= 4) return setStatus($("#gif-status"), "参考图最多 4 张", true);
  Media.pickRecentImage((rec) => {
    gifState.references.push({
      type: "recent",
      run_id: rec.run_id,
      name: (rec.prompt || "").slice(0, 40) || rec.run_id,
      url: `/adhoc/${encodeURIComponent(rec.run_id)}/thumb`,
    });
    renderGifRefs();
    setStatus($("#gif-status"), "已加入参考图");
  }, { title: "GIF · 从最近生成选择参考图" });
});

/* ---------- 提交（同步通路，等响应再收） ---------- */

/* spec 映射与图片页/视频页同一套：后端只解析文件路径（role 被忽略） */
function gifRefsPayload() {
  return gifState.references.map((ref) =>
    ref.type === "staged"
      ? { staged_id: ref.id }
      : ref.type === "recent"
      ? { run_id: ref.run_id }
      : ref.type === "pose"
      ? {
          pose_id: ref.pose_id,
          angle: ref.angle || "",
          role: "pose",
          ...(ref.pose_source ? { source: ref.pose_source } : {}),
        }
      : ref.type === "face"
      ? {
          face_id: ref.face_id,
          role: "face",
          ...(ref.face_source ? { source: ref.face_source } : {}),
        }
      : ref.type === "costume"
      ? {
          costume_id: ref.costume_id,
          role: "costume",
          ...(ref.costume_source ? { source: ref.costume_source } : {}),
        }
      : { subject_id: ref.subject_id, kind: ref.kind });
}

function gifNumberOrNull(selector, low, high, label) {
  const raw = String($(selector).value || "").trim();
  if (raw === "") return null;
  const value = Number(raw);
  if (!Number.isFinite(value) || !Number.isInteger(value) || value < low || value > high) {
    throw new Error(`${label} 必须是 ${low}-${high} 的整数，收到：${raw || "空"}`);
  }
  return value;
}

$("#btn-gif-generate").addEventListener("click", async () => {
  const prompt = $("#gif-prompt").value.trim();
  if (!prompt) return setStatus($("#gif-status"), "提示词为空", true);
  let frames;
  let frameMs;
  let count;
  try {
    frames = gifNumberOrNull("#gif-frames", 2, 64, "帧数");
    frameMs = gifNumberOrNull("#gif-frame-ms", 20, 2000, "帧时长");
    count = gifNumberOrNull("#gif-n", 1, 10, "张数");
  } catch (err) {
    return setStatus($("#gif-status"), err.message, true);
  }
  const body = {
    prompt,
    frame_count: frames,
    frame_duration_ms: frameMs,
    aspect_ratio: $("#gif-aspect").value || "",
    background: $("#gif-background").value || "",
    n: count,
    quality: $("#gif-quality").value || null,
    seed: String($("#gif-seed").value || "").trim(),
    references: gifRefsPayload(),
  };
  const model = currentGifModelId();
  if (model) body.model = model;
  if (!body.frame_count) delete body.frame_count;
  if (!body.frame_duration_ms) delete body.frame_duration_ms;
  if (!body.n || body.n === 1) delete body.n;
  if (!body.background || body.background === "auto") delete body.background;
  if (!body.quality) delete body.quality;
  if (!body.seed) delete body.seed;

  const btn = $("#btn-gif-generate");
  btn.disabled = true;
  setStatus($("#gif-status"), "生成中…（多帧渲染比单张图慢，等响应返回）");
  try {
    const out = await api("/gifs/generate", { method: "POST", body: JSON.stringify(body) });
    renderGifResult(out);
    loadGifRecent(0); // 新 GIF 必然在最前，回到第一页看它
    setStatus($("#gif-status"),
      `完成：${out.frames_actual || "?"} 帧，用时 ${(out.duration_ms / 1000).toFixed(0)}s` +
      (out.cost_real != null ? `，实收 $${Number(out.cost_real).toFixed(4)}` : ""));
  } catch (err) {
    setStatus($("#gif-status"), `生成失败：${err.message}`, true);
  } finally {
    btn.disabled = false;
  }
});

function renderGifResult(s) {
  $("#gif-result-card").hidden = false;
  const bits = [];
  if (s.model) bits.push(String(s.model));
  const ext = s.ext || "gif";
  bits.push(ext.toUpperCase());
  if (s.frames_actual) bits.push(`${s.frames_actual} 帧${s.frame_count && s.frames_actual !== s.frame_count ? `（请求 ${s.frame_count}）` : ""}`);
  if ((s.image_count || 1) > 1) bits.push(`×${s.image_count}`);
  $("#gif-result-summary").textContent = bits.join(" · ");
  // 多张（n>1）：全部产物进结果网格，点图弹层播动画、单独可下载
  const grid = $("#gif-result-grid");
  grid.innerHTML = "";
  grid.setAttribute("data-lb-group", "");
  const urls = s.image_urls && s.image_urls.length
    ? s.image_urls
    : [s.gif_url || `/gifs/${encodeURIComponent(s.run_id)}/image`];
  urls.forEach((imgUrl, i) => {
    const card = document.createElement("div");
    card.className = "image-card";
    const img = document.createElement("img");
    img.src = imgUrl;
    img.alt = `GIF ${i + 1}`;
    img.title = "点击放大";
    img.dataset.lbUrl = imgUrl;
    img.dataset.lbCap = urls.length > 1 ? `${s.run_id} · ${i + 1}/${urls.length}` : s.run_id;
    img.addEventListener("click", () => Media.showGalleryFrom(img));
    card.appendChild(img);
    const actions = document.createElement("div");
    actions.className = "image-actions";
    const dl = document.createElement("a");
    dl.className = "btn";
    dl.href = imgUrl;
    dl.download = `${s.run_id}${urls.length > 1 ? `_${String(i).padStart(2, "0")}` : ""}.${ext}`;
    dl.textContent = "下载";
    actions.appendChild(dl);
    card.appendChild(actions);
    grid.appendChild(card);
  });
  const meta = [];
  if (s.frame_duration_ms) meta.push(`帧 ${s.frame_duration_ms}ms`);
  if (s.aspect_ratio) meta.push(s.aspect_ratio);
  if (s.background) meta.push(`背景 ${s.background}`);
  if (s.seed_sent != null) meta.push(`seed ${String(s.seed_sent)}`);
  if (s.size_bytes) meta.push(`${(s.size_bytes / 1024).toFixed(0)} KB`);
  if (s.cost_real != null) meta.push(`实收 $${Number(s.cost_real).toFixed(4)}`);
  if (s.duration_ms) meta.push(`用时 ${(s.duration_ms / 1000).toFixed(0)}s`);
  $("#gif-result-meta").textContent = meta.join(" · ") || " ";
  const dl = $("#gif-dl-image");
  dl.hidden = false;
  dl.href = urls[0];
  dl.download = `${s.run_id}.${ext}`;
  const mf = $("#gif-dl-manifest");
  mf.hidden = false;
  mf.href = `/gifs/${encodeURIComponent(s.run_id)}/manifest`;
}

/* ---------- 最近生成（分页） ---------- */

const GIF_STATUS_LABELS = {
  ready: "完成",
  failed: "失败",
  in_progress: "生成中",
};

async function loadGifRecent(page = gifState.recentPage) {
  const seq = ++gifState.recentSeq; // 快速连点/并发的旧响应不回写新页
  gifState.recentPage = Math.max(0, page);
  const box = $("#gif-recent");
  try {
    const offset = gifState.recentPage * GIF_RECENT_PAGE_SIZE;
    const { items, total } = await apiPaged(
      `/gifs?limit=${GIF_RECENT_PAGE_SIZE}&offset=${offset}`
    );
    if (seq !== gifState.recentSeq) return;
    box.innerHTML = "";
    if (!items.length) {
      if (gifState.recentPage > 0) {
        box.innerHTML = `<span class="hint">这一页没有记录</span>`;
        refreshPager(box, "gif-recent-pager", {
          page: gifState.recentPage,
          pageSize: GIF_RECENT_PAGE_SIZE,
          total,
          goto: loadGifRecent,
        });
      } else {
        box.innerHTML = `<span class="hint">还没有 GIF 记录</span>`;
        document.getElementById("gif-recent-pager")?.remove();
      }
      return;
    }
    for (const rec of items) {
      box.appendChild(buildGifRecentCard(rec));
    }
    box.setAttribute("data-lb-group", ""); // 有图的卡片成一组，大图弹层里可左右切换
    refreshPager(box, "gif-recent-pager", {
      page: gifState.recentPage,
      pageSize: GIF_RECENT_PAGE_SIZE,
      total,
      goto: loadGifRecent,
    });
  } catch (err) {
    box.innerHTML = `<span class="hint">加载失败：${escapeHtml(err.message)}</span>`;
  }
}

function buildGifRecentCard(rec) {
  const card = document.createElement("div");
  card.className = "image-card";
  card.dataset.runId = rec.run_id;
  if (rec.has_gif) {
    // 缩略图是首帧静态 WebP；点开弹层播原 GIF（<img src=.gif 自动循环动画）
    const img = document.createElement("img");
    img.src = `/gifs/${encodeURIComponent(rec.run_id)}/thumb`;
    img.loading = "lazy";
    img.alt = "";
    img.title = "点击播放动画";
    img.dataset.lbUrl = `/gifs/${encodeURIComponent(rec.run_id)}/image`;
    img.dataset.lbCap = rec.prompt || rec.run_id;
    img.addEventListener("click", () => Media.showGalleryFrom(img));
    card.appendChild(img);
  } else {
    card.insertAdjacentHTML(
      "beforeend",
      `<div class="image-placeholder">${escapeHtml(GIF_STATUS_LABELS[rec.status] || rec.status)}</div>`
    );
  }
  const meta = document.createElement("div");
  meta.className = "image-meta";
  meta.innerHTML = `<span>${escapeHtml(String(rec.model || ""))}${rec.image_count > 1 ? ` ×${rec.image_count}` : ""}</span>
    <span>${escapeHtml((rec.created_at || "").slice(5, 16))}</span>`;
  card.appendChild(meta);
  const p = document.createElement("p");
  p.textContent = rec.prompt || "";
  p.title = rec.prompt || "";
  card.appendChild(p);
  const actions = document.createElement("div");
  actions.className = "image-actions";
  if (rec.prompt && rec.prompt.trim()) {
    const textBtn = document.createElement("button");
    textBtn.textContent = "文本";
    textBtn.addEventListener("click", () =>
      Media.showTextModal("GIF · 提示词", rec.prompt || "", { copyable: true }));
    actions.appendChild(textBtn);
  }
  if (rec.has_gif) {
    const dl = document.createElement("a");
    dl.className = "btn btn-icon";
    dl.href = `/gifs/${encodeURIComponent(rec.run_id)}/image`;
    dl.download = `${rec.run_id}.gif`;
    dl.title = "下载 GIF";
    dl.setAttribute("aria-label", "下载 GIF");
    dl.innerHTML = icon("download");
    actions.appendChild(dl);
  }
  const reuseBtn = document.createElement("button");
  reuseBtn.textContent = "复用";
  reuseBtn.addEventListener("click", () => {
    $("#gif-prompt").value = rec.prompt || "";
    window.scrollTo({ top: 0, behavior: "smooth" });
  });
  actions.appendChild(reuseBtn);
  const delBtn = document.createElement("button");
  delBtn.className = "btn-icon danger";
  delBtn.title = "删除";
  delBtn.setAttribute("aria-label", "删除");
  delBtn.innerHTML = icon("trash");
  delBtn.addEventListener("click", async () => {
    if (!(await Media.showConfirm({
      title: "删除记录",
      message: `删除这条 GIF 记录（${rec.run_id}）？原图、缩略图与 manifest 一并删除，不可恢复。`,
    }))) return;
    try {
      await api(`/gifs/${encodeURIComponent(rec.run_id)}`, { method: "DELETE" });
      setStatus($("#gif-status"), `已删除：${rec.run_id}`);
      loadGifRecent(gifState.recentPage);
    } catch (err) {
      setStatus($("#gif-status"), `删除失败：${err.message}`, true);
    }
  });
  actions.appendChild(delBtn);
  card.appendChild(actions);
  const note = document.createElement("div");
  note.className = "image-meta";
  note.innerHTML = `<span>${escapeHtml([
    rec.frame_count ? `${rec.frame_count} 帧` : "",
    rec.size_bytes ? `${(rec.size_bytes / 1024).toFixed(0)} KB` : "",
    rec.cost_real != null ? `$${Number(rec.cost_real).toFixed(4)}` : "",
    GIF_STATUS_LABELS[rec.status] || rec.status,
  ].filter(Boolean).join(" · "))}</span>`;
  card.appendChild(note);
  if (rec.error) {
    const errLine = document.createElement("p");
    errLine.className = "hint";
    errLine.textContent = rec.error;
    card.appendChild(errLine);
    errLine.title = rec.error;
  }
  return card;
}

$("#btn-gif-recent-refresh").addEventListener("click", () => loadGifRecent());
$("#gif-model").addEventListener("change", () => fillGifParamEnums());

/* ---------- 初始化 ---------- */

function initGif() {
  loadGifCatalog().catch(() => {});
  renderGifRefs();
  loadGifRecent().catch(() => {});
}

initGif();
