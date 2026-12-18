/* 放大页脚本（upscale.js）：
   两种媒体（视频 / 图片）× 两条后端（SeedVR2 ComfyUI workflow / FFmpeg 本地插值）：
   - 视频把**短边**放大到 720p/1080p/4k；图片把**长边**放大到 2k/4k（后端按内置画幅表
     算 multiplier）；源已达标时后端原样复制返回（不跑放大）。
   - 媒体在后端按输入文件魔数自动判别；前端只按当前媒体切换输入 accept / 预览元素。
   与视频（video.js）同构的 adhoc 家族异步作业：提交 → POST /upscales/generate 返回
   run_id → 每 8s 轮询 /upscales/{run_id}/status 到 ready/failed；页面载入时从
   「最近生成」列表接上还在跑的作业（跨刷新不断线）。仅 1 条输入：上传暂存
   POST /upscales/upload（≤200MB，魔数判格式），ready 时后端已清暂存、前端摘条目。 */

"use strict";

const UP_STATUS_LABELS = {
  ready: "完成",
  failed: "失败",
  pending: "已入队",
  in_progress: "放大中",
};

const UP_DEFAULT_TARGETS = { video: "1080p", image: "2k" };
const UP_TARGET_OPTIONS = {
  video: [
    ["720p", "720p"],
    ["1080p", "1080p"],
    ["4k", "4K（短边 2160）"],
  ],
  image: [
    ["2k", "2K（长边 2048）"],
    ["4k", "4K（长边 4096）"],
  ],
};
const UP_MEDIA_HINT = {
  video: "按短边定档：720p / 1080p / 4K 短边 2160",
  image: "按长边定档：2K 长边 2048 / 4K 长边 4096（按画幅最近比例缩放）",
};
const UP_BACKEND_HINT = {
  video: {
    comfyui: "SeedVR2 3B int8 超分修复 · ComfyUI 队列 · 可能几分钟",
    ffmpeg: "本机 FFmpeg lanczos 插值重编码 · 秒级出片",
  },
  image: {
    comfyui: "SeedVR2 7B int8 超分修复 · ComfyUI 队列 · 几十秒到几分钟",
    ffmpeg: "本机 FFmpeg lanczos 插值 · PNG 无损 · 秒级出图",
  },
};
const UP_UPLOAD_ACCEPT = {
  video: "video/mp4,video/webm,video/quicktime,video/mpeg",
  image: "image/png,image/jpeg,image/webp",
};

const upsState = {
  media: "video",
  backend: "comfyui",
  targets: { ...UP_DEFAULT_TARGETS },
  // {type:"staged", id, name, localUrl} / {type:"recent", run_id, name}（视频最近生成）
  // / {type:"image_recent", run_id, name}（图片最近生成）
  input: null,
  activeRun: null,
  pollTimer: null,
  pollSince: null,
};

function upsSegToggle() {
  $$("#ups-media .seg").forEach((btn) =>
    btn.classList.toggle("active", btn.dataset.media === upsState.media)
  );
  $$("#ups-backend .seg").forEach((btn) =>
    btn.classList.toggle("active", btn.dataset.backend === upsState.backend)
  );
}

function makeUpsEmpty() {
  const box = document.createElement("div");
  box.className = "ref-empty";
  box.textContent = upsState.media === "image" ? "未选输入图片" : "未选输入视频";
  return box;
}

function renderUpsTargetOptions() {
  const sel = $("#ups-target");
  if (!sel) return;
  const options = UP_TARGET_OPTIONS[upsState.media] || [];
  sel.innerHTML = options
    .map(([value, label]) => `<option value="${escapeHtml(value)}">${escapeHtml(label)}</option>`)
    .join("");
  const wanted = upsState.targets[upsState.media];
  sel.value = options.some(([value]) => value === wanted) ? wanted : options[0][0];
  upsState.targets[upsState.media] = sel.value;
}

function renderUpsInput() {
  const box = $("#ups-input-list");
  if (!box) return;
  const isImage = upsState.media === "image";
  $("#ups-input-title").textContent = isImage ? "输入图片" : "输入视频";
  $("#ups-input-count").textContent = `已选 ${upsState.input ? 1 : 0} ${isImage ? "张" : "条"}`;
  $("#ups-input-upload-label").textContent = isImage ? "上传图片" : "上传视频";
  $("#ups-input-file").setAttribute("accept", UP_UPLOAD_ACCEPT[upsState.media]);
  box.innerHTML = "";
  if (!upsState.input) {
    box.appendChild(makeUpsEmpty());
    return;
  }
  const el = document.createElement("div");
  el.className = "ref-pick";
  if (isImage) {
    const preview = document.createElement("img");
    preview.alt = "";
    if (upsState.input.type === "image_recent") {
      preview.src = `/adhoc/${encodeURIComponent(upsState.input.run_id)}/thumb`;
    } else {
      preview.src = `/upscales/upload/${encodeURIComponent(upsState.input.id)}`;
    }
    el.appendChild(preview);
  } else {
    const preview = document.createElement("video");
    preview.muted = true;
    preview.preload = "metadata";
    if (upsState.input.type === "recent") {
      preview.poster = `/videos/${encodeURIComponent(upsState.input.run_id)}/poster`;
      preview.src = `/videos/${encodeURIComponent(upsState.input.run_id)}/video`;
    } else {
      preview.src = `/upscales/upload/${encodeURIComponent(upsState.input.id)}`;
    }
    el.appendChild(preview);
  }
  const name = document.createElement("span");
  name.className = "ref-name";
  name.textContent = upsState.input.name || (isImage ? "输入图片" : "输入视频");
  el.appendChild(name);
  box.appendChild(el);
}
/* ---------- 输入上传 / 移除 ---------- */

$("#ups-input-file").addEventListener("change", async (ev) => {
  const file = (ev.target.files || [])[0];
  ev.target.value = "";
  if (!file) return;
  const wanted = upsState.media;
  try {
    const out = await apiUpload("/upscales/upload", file);
    if (out.media && out.media !== wanted) {
      // 选错类型（视频/图片页签不对）：删掉暂存并提示切换
      try {
        await api(`/upscales/upload/${encodeURIComponent(out.id)}`, { method: "DELETE" });
      } catch { /* 暂存清理失败忽略 */ }
      setStatus($("#ups-status"), out.media === "image" ? "这是图片，请切到「图片」页签再上传" : "这是视频，请切到「视频」页签再上传", true);
      return;
    }
    if (upsState.input && upsState.input.localUrl) URL.revokeObjectURL(upsState.input.localUrl);
    upsState.input = {
      id: out.id,
      name: file.name || out.name || "",
      localUrl: URL.createObjectURL(file),
    };
    renderUpsInput();
  } catch (err) {
    setStatus($("#ups-status"), `上传失败：${err.message}`, true);
  }
});

$("#btn-ups-input-clear").addEventListener("click", async () => {
  const ref = upsState.input;
  if (ref && ref.type !== "recent" && ref.type !== "image_recent" && ref.id) {
    try {
      await api(`/upscales/upload/${encodeURIComponent(ref.id)}`, { method: "DELETE" });
    } catch { /* 暂存可能已被清理，忽略 */ }
  }
  if (ref && ref.localUrl) URL.revokeObjectURL(ref.localUrl);
  upsState.input = null;
  renderUpsInput();
});

/* 从最近生成加入：视频走 pickRecentVideo（/videos，发 video_run_id），
   图片走 pickRecentImage（/adhoc，发 image_run_id）。只认 run_id，服务端解析路径。 */
$("#btn-ups-input-recent").addEventListener("click", () => {
  if (upsState.media === "image") {
    Media.pickRecentImage((rec) => {
      upsState.input = {
        type: "image_recent",
        run_id: rec.run_id,
        name: rec.run_id,
      };
      renderUpsInput();
      setStatus($("#ups-status"), "已加入最近生成的图片");
    }, { title: "放大 · 从最近生成选择输入图片" });
    return;
  }
  Media.pickRecentVideo((rec) => {
    upsState.input = {
      type: "recent",
      run_id: rec.run_id,
      name: rec.run_id,
    };
    renderUpsInput();
    setStatus($("#ups-status"), "已加入最近生成的视频");
  }, { title: "放大 · 从最近生成选择输入视频" });
});

/* ---------- 提交与轮询（异步作业，同 video.js 的节奏） ---------- */

$("#btn-ups-generate").addEventListener("click", async () => {
  const isImage = upsState.media === "image";
  if (!upsState.input) {
    return setStatus(
      $("#ups-status"),
      isImage ? "先上传一张图片，或从「最近生成」选一张图" : "先上传一段视频，或从「最近生成」选一段成片",
      true
    );
  }
  const body = {
    backend: upsState.backend, // 分段控件恒有显式值
    target: $("#ups-target").value || upsState.targets[upsState.media],
  };
  if (upsState.input.type === "recent") {
    body.video_run_id = upsState.input.run_id;
  } else if (upsState.input.type === "image_recent") {
    body.image_run_id = upsState.input.run_id;
  } else {
    body.staged_id = upsState.input.id;
  }
  const btn = $("#btn-ups-generate");
  btn.disabled = true;
  const costNote = upsState.backend === "comfyui"
    ? "SeedVR2 走 ComfyUI 队列，可能要几分钟"
    : (isImage ? "FFmpeg 本机放大，一般几秒内" : "FFmpeg 本机重编码，一般几十秒内");
  setStatus($("#ups-status"), `提交中…（${costNote}）`);
  try {
    const out = await api("/upscales/generate", { method: "POST", body: JSON.stringify(body) });
    renderUpsResult(out);
    startUpsPolling(out.run_id);
    loadUpsRecent();
  } catch (err) {
    setStatus($("#ups-status"), `提交失败：${err.message}`, true);
    btn.disabled = false;
  }
});

function startUpsPolling(runId) {
  stopUpsPolling();
  upsState.activeRun = runId;
  upsState.pollSince = Date.now();
  setStatus($("#ups-status"), "放大中…（可离开页面，历史列表会留着）");
  const tick = async () => {
    let s;
    try {
      s = await api(`/upscales/${encodeURIComponent(runId)}/status`);
    } catch (err) {
      setStatus($("#ups-status"), `查询失败重试中：${err.message}`, true);
      return;
    }
    if (s.poll_error) {
      setStatus($("#ups-status"), `查询重试中：${s.poll_error}`, true);
      return;
    }
    if (s.status === "ready") {
      stopUpsPolling();
      $("#btn-ups-generate").disabled = false;
      renderUpsResult(s);
      dropUpsInputSent();
      loadUpsRecent();
      const done = s.passthrough
        ? "源已达标，原样返回"
        : (s.media === "image"
          ? `${s.width || "?"}×${s.height || "?"} 已就绪`
          : `${s.target_short || "?"}p 短边已就绪`);
      setStatus($("#ups-status"), `完成：${done}，用时 ${(s.duration_ms / 1000).toFixed(0)}s`);
      return;
    }
    if (s.status === "failed") {
      stopUpsPolling();
      $("#btn-ups-generate").disabled = false;
      renderUpsResult(s);
      loadUpsRecent();
      setStatus($("#ups-status"), `失败：${s.error || "作业失败"}`, true);
      return;
    }
    const waited = Math.round((Date.now() - (upsState.pollSince || Date.now())) / 1000);
    setStatus($("#ups-status"), `放大中…（已等 ${waited}s，${UP_STATUS_LABELS[s.status] || s.status}）`);
  };
  tick();
  upsState.pollTimer = setInterval(tick, 8000);
}

function stopUpsPolling() {
  if (upsState.pollTimer) clearInterval(upsState.pollTimer);
  upsState.pollTimer = null;
  upsState.activeRun = null;
  upsState.pollSince = null;
}

/* ready 时后端已清**暂存**输入（最近生成来源不是暂存，没什么可清）：前端同步摘条目 */
function dropUpsInputSent() {
  const ref = upsState.input;
  if (ref && ref.type !== "recent" && ref.type !== "image_recent" && ref.localUrl) URL.revokeObjectURL(ref.localUrl);
  if (ref && ref.type !== "recent" && ref.type !== "image_recent") {
    upsState.input = null;
    renderUpsInput();
  }
}
/* ---------- 结果卡 ---------- */

function renderUpsResult(s) {
  $("#ups-result-card").hidden = false;
  const runKey = String(s.run_id || "");
  // 图片 run 一律按图片渲染：media 字段缺失时用 upi_ 前缀兜底（防旧响应/混版本显示成视频）
  const isImage = s.media === "image" || runKey.startsWith("upi_") || !!s.image_url;
  const imageUrl = s.image_url || (isImage && runKey ? `/upscales/${encodeURIComponent(runKey)}/image` : "");
  const dims = s.width && s.height ? `${s.width}×${s.height}` : "";
  $("#ups-result-summary").textContent = [
    s.backend === "comfyui" ? "SeedVR2" : "FFmpeg",
    s.target || "",
    dims,
    s.passthrough ? "源已达标（未放大）" : (s.multiplier ? `×${Number(s.multiplier).toFixed(2)}` : ""),
  ].filter(Boolean).join(" · ");
  const player = $("#ups-result-player");
  const image = $("#ups-result-image");
  const dl = $("#ups-dl-video");
  const manifest = $("#ups-dl-manifest");
  if (s.status === "ready" && isImage && imageUrl) {
    player.removeAttribute("src");
    player.hidden = true;
    image.src = imageUrl;
    image.hidden = false;
    dl.href = imageUrl;
    dl.download = `${s.run_id}${s.image_ext || ".png"}`;
    dl.textContent = "下载图片";
    dl.hidden = false;
    manifest.href = `/upscales/${encodeURIComponent(s.run_id)}/manifest`;
    manifest.hidden = false;
    $("#ups-result-log").textContent =
      `run_id: ${s.run_id}\n后端: ${s.backend || ""}\n用时: ${(s.duration_ms / 1000).toFixed(1)}s` +
      `\n源图: ${s.source_width || "?"}×${s.source_height || "?"} → 输出: ${s.width || "?"}×${s.height || "?"}` +
      `\n目标档位: ${s.target || "?"}${s.seed != null ? `\nseed: ${s.seed}` : ""}` +
      (s.passthrough ? "\n源已达标：原样复制返回" : "");
    image.scrollIntoView({ block: "nearest" });
  } else if (s.status === "ready" && !isImage && s.video_url) {
    image.removeAttribute("src");
    image.hidden = true;
    player.hidden = false;
    player.src = s.video_url;
    player.poster = s.poster_url || "";
    dl.href = s.video_url;
    dl.download = `${s.run_id}.mp4`; // URL 末段是 "video"，不显式给名会存成无扩展名
    dl.textContent = "下载 MP4";
    dl.hidden = false;
    manifest.href = `/upscales/${encodeURIComponent(s.run_id)}/manifest`;
    manifest.hidden = false;
    $("#ups-result-log").textContent =
      `run_id: ${s.run_id}\n后端: ${s.backend || ""}\n用时: ${(s.duration_ms / 1000).toFixed(1)}s` +
      `\n源短边: ${s.source_short || "?"} → 目标: ${s.target_short || s.target || "?"}` +
      (s.passthrough ? "\n源已达标：原样复制返回" : "");
    player.scrollIntoView({ block: "nearest" });
  } else if (s.status === "failed") {
    player.removeAttribute("src");
    player.hidden = true;
    image.removeAttribute("src");
    image.hidden = true;
    dl.hidden = true;
    manifest.hidden = true;
    $("#ups-result-log").textContent = `run_id: ${s.run_id}\n失败原因：${s.error || ""}`;
  } else {
    player.removeAttribute("src");
    player.hidden = true;
    image.removeAttribute("src");
    image.hidden = true;
    dl.hidden = true;
    manifest.hidden = true;
    $("#ups-result-log").textContent =
      `run_id: ${s.run_id}\n状态: ${s.status || "pending"}（作业 ${s.job_id || ""}）`;
  }
}

/* ---------- 最近生成（分页，同 video.js 的分页器用法） ---------- */

const UPS_RECENT_PAGE_SIZE = 24;
const upsRecentState = { page: 0, seq: 0 };

async function loadUpsRecent(page = upsRecentState.page) {
  const seq = ++upsRecentState.seq; // 快速连点/并发的旧响应不回写新页
  upsRecentState.page = Math.max(0, page);
  const media = upsState.media;
  const box = $("#ups-recent");
  try {
    const offset = upsRecentState.page * UPS_RECENT_PAGE_SIZE;
    const { items, total } = await apiPaged(
      `/upscales?limit=${UPS_RECENT_PAGE_SIZE}&offset=${offset}&media=${encodeURIComponent(media)}`
    );
    if (seq !== upsRecentState.seq) return;
    box.innerHTML = "";
    if (!items.length) {
      if (upsRecentState.page > 0) {
        box.innerHTML = `<span class="hint">这一页没有记录</span>`;
        refreshPager(box, "ups-recent-pager", {
          page: upsRecentState.page,
          pageSize: UPS_RECENT_PAGE_SIZE,
          total,
          goto: loadUpsRecent,
        });
      } else {
        box.innerHTML = `<span class="hint">还没有放大记录</span>`;
      }
      return;
    }
    for (const rec of items) {
      box.appendChild(buildUpsRecentCard(rec));
    }
    box.setAttribute("data-lb-group", ""); // 有图的卡片成一组，大图弹层里可左右切换
    refreshPager(box, "ups-recent-pager", {
      page: upsRecentState.page,
      pageSize: UPS_RECENT_PAGE_SIZE,
      total,
      goto: loadUpsRecent,
    });
    // 页面刷新后接着盯还在跑的作业（跨刷新不断线）；只看当前页
    const pending = items.find((r) => r.status === "pending" || r.status === "in_progress");
    if (pending && upsState.activeRun !== pending.run_id) {
      startUpsPolling(pending.run_id);
    }
  } catch (err) {
    box.innerHTML = `<span class="hint">加载失败：${escapeHtml(err.message)}</span>`;
  }
}

function buildUpsRecentCard(rec) {
  const isImage = rec.media === "image" || String(rec.run_id || "").startsWith("upi_") || !!rec.has_image;
  const card = document.createElement("div");
  card.className = "image-card video-card";
  card.dataset.runId = rec.run_id;
  const ru = encodeURIComponent(rec.run_id);
  const placeholderHtml = () => {
    if (rec.status === "failed") {
      card.classList.add("is-failed");
      const rawErr = String(rec.error || "").trim();
      return `<div class="image-placeholder placeholder-error"${rawErr ? ` title="${escapeHtml(rawErr)}"` : ""}>
        <span class="badge badge-error">放大失败</span>
        <span class="placeholder-reason">${escapeHtml(errorReason(rawErr))}</span>
      </div>`;
    }
    const label = UP_STATUS_LABELS[rec.status] || rec.status;
    return `<div class="image-placeholder placeholder-pending">
      <span class="badge badge-queued">${escapeHtml(label)}</span>
      <span class="placeholder-reason">等待处理…</span>
    </div>`;
  };
  if (isImage) {
    if (rec.has_image) {
      const imgUrl = `/upscales/${ru}/image`;
      const cap = rec.input_name || rec.run_id;
      card.innerHTML = `<img src="/upscales/${ru}/thumb" alt="" loading="lazy" data-lb-url="${escapeHtml(imgUrl)}" data-lb-cap="${escapeHtml(cap)}">`;
      const thumb = card.querySelector("img");
      thumb.title = "点击预览大图";
      thumb.addEventListener("click", () => Media.showGalleryFrom(thumb));
    } else {
      card.innerHTML = placeholderHtml();
    }
  } else if (rec.has_video) {
    card.innerHTML = `<video controls preload="metadata" poster="/upscales/${ru}/poster" src="/upscales/${ru}/video"></video>`;
  } else {
    card.innerHTML = placeholderHtml();
  }
  const meta = document.createElement("div");
  meta.className = "image-meta";
  const backendLabel = rec.backend === "comfyui" ? "SeedVR2" : (rec.backend === "ffmpeg" ? "FFmpeg" : (rec.backend || ""));
  meta.innerHTML = `<span>${escapeHtml(backendLabel)} · ${escapeHtml(rec.target || "")}</span>
    <span>${escapeHtml((rec.created_at || "").slice(5, 16))}</span>`;
  card.appendChild(meta);
  const p = document.createElement("p");
  p.textContent = rec.input_name || "";
  p.title = rec.input_name || "";
  card.appendChild(p);
  const actions = document.createElement("div");
  actions.className = "image-actions";
  if (isImage && rec.has_image) {
    const openBtn = document.createElement("button");
    openBtn.className = "btn-icon";
    openBtn.title = "查看大图";
    openBtn.setAttribute("aria-label", "查看大图");
    openBtn.innerHTML = icon("eye");
    openBtn.addEventListener("click", () => {
      const thumb = card.querySelector("img[data-lb-url]");
      if (thumb) Media.showGalleryFrom(thumb);
      else Media.showImageModal(`/upscales/${ru}/image`, rec.run_id);
    });
    actions.appendChild(openBtn);
    const dl = document.createElement("a");
    dl.className = "btn btn-icon";
    dl.href = `/upscales/${ru}/image`;
    dl.download = `${rec.run_id}${rec.image_ext || ".png"}`;
    dl.title = "下载图片";
    dl.setAttribute("aria-label", "下载图片");
    dl.innerHTML = icon("download");
    actions.appendChild(dl);
  } else if (!isImage && rec.has_video) {
    const openBtn = document.createElement("button");
    openBtn.className = "btn-icon";
    openBtn.title = "弹层播放";
    openBtn.setAttribute("aria-label", "弹层播放");
    openBtn.innerHTML = icon("play");
    openBtn.addEventListener("click", () => {
      Media.showPanelModal("放大 · " + rec.run_id, (body) => {
        const vid = document.createElement("video");
        vid.controls = true;
        vid.autoplay = true;
        vid.preload = "metadata";
        vid.poster = `/upscales/${ru}/poster`;
        vid.src = `/upscales/${ru}/video`;
        vid.style.maxWidth = "100%";
        body.appendChild(vid);
      });
    });
    actions.appendChild(openBtn);
    const dl = document.createElement("a");
    dl.className = "btn btn-icon";
    dl.href = `/upscales/${ru}/video`;
    dl.download = `${rec.run_id}.mp4`;
    dl.title = "下载 MP4";
    dl.setAttribute("aria-label", "下载 MP4");
    dl.innerHTML = icon("download");
    actions.appendChild(dl);
  }
  const delBtn = document.createElement("button");
  delBtn.className = "btn-icon danger";
  delBtn.title = "删除";
  delBtn.setAttribute("aria-label", "删除");
  delBtn.innerHTML = icon("trash");
  delBtn.addEventListener("click", async () => {
    if (!(await Media.showConfirm({
      title: "删除记录",
      message: `删除这条放大记录（${rec.run_id}）？${isImage ? "图片" : "成片"}与 manifest 一并删除，不可恢复。`,
    }))) return;
    if (upsState.activeRun === rec.run_id) stopUpsPolling();
    try {
      await api(`/upscales/${ru}`, { method: "DELETE" });
      setStatus($("#ups-status"), `已删除：${rec.run_id}`);
      loadUpsRecent(upsRecentState.page);
    } catch (err) {
      setStatus($("#ups-status"), `删除失败：${err.message}`, true);
    }
  });
  actions.appendChild(delBtn);
  card.appendChild(actions);
  const note = document.createElement("div");
  note.className = "image-meta";
  const mult = rec.multiplier ? `×${Number(rec.multiplier).toFixed(2)}` : (rec.status === "ready" ? "已达标" : "");
  const dimsText = isImage && rec.source_width && rec.source_height && rec.width && rec.height
    ? `${rec.source_width}×${rec.source_height} → ${rec.width}×${rec.height}`
    : (rec.width ? `${rec.width}×${rec.height}` : "");
  note.innerHTML = `<span>${escapeHtml([dimsText, mult, UP_STATUS_LABELS[rec.status] || rec.status].filter(Boolean).join(" · "))}</span>`;
  card.appendChild(note);
  if (rec.error && !card.classList.contains("is-failed")) {
    const errLine = document.createElement("p");
    errLine.className = "hint";
    errLine.textContent = rec.error;
    card.appendChild(errLine);
  }
  return card;
}

$("#btn-ups-recent-refresh").addEventListener("click", () => loadUpsRecent());

/* ---------- 媒体/后端切换与初始化 ---------- */

function applyUpsBackendUI() {
  upsSegToggle();
  const hints = UP_BACKEND_HINT[upsState.media] || UP_BACKEND_HINT.video;
  $("#ups-backend-hint").textContent = hints[upsState.backend] || "";
}

function applyUpsMediaUI() {
  upsSegToggle();
  $("#ups-media-hint").textContent = UP_MEDIA_HINT[upsState.media] || "";
  renderUpsTargetOptions();
  applyUpsBackendUI();
  renderUpsInput();
}

function setUpsMedia(media) {
  if (upsState.media === media) return;
  stopUpsPolling();
  const ref = upsState.input;
  if (ref && ref.type !== "recent" && ref.type !== "image_recent" && ref.id) {
    api(`/upscales/upload/${encodeURIComponent(ref.id)}`, { method: "DELETE" }).catch(() => {});
  }
  if (ref && ref.localUrl) URL.revokeObjectURL(ref.localUrl);
  upsState.input = null;
  $("#btn-ups-generate").disabled = false;
  upsState.media = media;
  $("#ups-result-card").hidden = true;
  setStatus($("#ups-status"), "");
  applyUpsMediaUI();
  upsRecentState.page = 0;
  loadUpsRecent(0).catch(() => {});
}

function initUps() {
  applyUpsMediaUI();
  $$("#ups-media .seg").forEach((btn) =>
    btn.addEventListener("click", () => setUpsMedia(btn.dataset.media))
  );
  $$("#ups-backend .seg").forEach((btn) =>
    btn.addEventListener("click", () => {
      if (upsState.backend === btn.dataset.backend) return;
      upsState.backend = btn.dataset.backend;
      applyUpsBackendUI();
    })
  );
  $("#ups-target").addEventListener("change", (ev) => {
    upsState.targets[upsState.media] = ev.target.value;
  });
  // 设置页存的默认偏好只做初始值（请求永远显式发送当前选中项；用户已动过就不回填）
  api("/settings").then((s) => {
    const up = s.upscale || {};
    if (upsState.activeRun === null && upsState.pollTimer === null) {
      if (["comfyui", "ffmpeg"].includes(up.backend)) upsState.backend = up.backend;
      if (["720p", "1080p", "4k"].includes(up.target)) upsState.targets.video = up.target;
      if (["2k", "4k"].includes(up.image_target)) upsState.targets.image = up.image_target;
      applyUpsMediaUI();
    }
  }).catch(() => {});
  loadUpsRecent().catch(() => {});
}

initUps();
