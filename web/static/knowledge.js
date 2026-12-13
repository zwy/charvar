/* 知识页：存档（URL 抓取 / 手动文本）+ 词条库（搜索/标签过滤）+ 详情（笔记/原文/编辑）。
   真多页全局依赖：$/api/setStatus/escapeHtml/icon 在 core.js，renderMarkdown 在 media.js。 */

const kbState = { items: [], tags: [], current: null, mode: "url", view: "content", tag: "" };

function kbSourceName(type) {
  return { x: "X", github: "GitHub", web: "网页", manual: "手动" }[type] || type || "手动";
}

function kbStateBadge(item) {
  return item.content
    ? '<span class="badge badge-ready">已整理</span>'
    : '<span class="badge">只存原文</span>';
}

async function kbLoadTags() {
  try {
    kbState.tags = await api("/knowledge/tags");
  } catch {
    kbState.tags = [];
  }
  const row = $("#kb-tag-chips");
  if (!kbState.tags.length) {
    row.innerHTML = '<span class="hint">暂无标签</span>';
    return;
  }
  row.innerHTML = kbState.tags
    .map((t) =>
      `<button type="button" class="chip${t.tag === kbState.tag ? " active" : ""}" data-tag="${escapeHtml(t.tag)}">${escapeHtml(t.tag)} <em style="font-style: normal; font-size: 11px; opacity: .7;">${t.count}</em></button>`
    )
    .join("");
  row.querySelectorAll(".chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      kbState.tag = kbState.tag === chip.dataset.tag ? "" : chip.dataset.tag;
      kbRefresh();
    });
  });
}

async function kbLoadList() {
  const params = new URLSearchParams();
  if ($("#kb-search").value.trim()) params.set("q", $("#kb-search").value.trim());
  if (kbState.tag) params.set("tag", kbState.tag);
  try {
    kbState.items = await api("/knowledge?" + params.toString());
  } catch (err) {
    $("#kb-table tbody").innerHTML =
      `<tr><td colspan="5"><span class="status error">加载失败：${escapeHtml(err.message)}</span></td></tr>`;
    return;
  }
  const tbody = $("#kb-table tbody");
  if (!kbState.items.length) {
    tbody.innerHTML =
      `<tr><td colspan="5"><span class="hint">没有词条——上方存档第一条，或切「手动文本」贴一篇文章</span></td></tr>`;
    return;
  }
  tbody.innerHTML = kbState.items
    .map(
      (it) => `<tr data-id="${escapeHtml(it.id)}">
<td>${escapeHtml(it.title || it.id)}</td>
<td>${it.tags.map((t) => `<span class="badge">${escapeHtml(t)}</span>`).join(" ")}</td>
<td>${kbStateBadge(it)}</td>
<td class="muted">${escapeHtml(it.created_at || "")}</td>
<td><span class="row-actions"><button type="button" class="btn-icon" data-icon="eye" title="查看词条" aria-label="查看词条"></button><button type="button" class="btn-icon" data-icon="trash" title="删除词条" aria-label="删除词条"></button></span></td>
</tr>`
    )
    .join("");
  tbody.querySelectorAll("[data-icon]").forEach((el) => {
    el.innerHTML = icon(el.dataset.icon);
  });
  tbody.querySelectorAll("tr").forEach((row) => {
    const [viewBtn, delBtn] = row.querySelectorAll("button");
    viewBtn.addEventListener("click", () => kbOpen(row.dataset.id));
    delBtn.addEventListener("click", () => kbDelete(row.dataset.id));
  });
}

function kbRefresh() {
  kbLoadTags();
  kbLoadList();
}

async function kbOpen(id) {
  try {
    kbState.current = await api("/knowledge/" + encodeURIComponent(id));
  } catch (err) {
    setStatus($("#kb-edit-status"), `读取失败：${err.message}`, true);
    return;
  }
  const it = kbState.current;
  $("#kb-detail-card").hidden = false;
  $("#kb-detail-title").textContent = it.title || it.id;
  $("#kb-detail-source").textContent = kbSourceName(it.source_type);
  const link = $("#kb-detail-link");
  if (it.source_url) {
    link.hidden = false;
    link.href = it.source_url;
  } else {
    link.hidden = true;
  }
  kbFill(it);
  kbSetView(kbState.view);
}

function kbFill(it) {
  $("#kb-md-view").innerHTML = it.content
    ? renderMarkdown(it.content)
    : "";
  $("#kb-md-view").hidden = !it.content;
  $("#kb-content-empty").hidden = !!it.content;
  $("#kb-raw-view").textContent = it.raw || "（无原文）";
  $("#kb-edit-title").value = it.title || "";
  $("#kb-edit-tags").value = (it.tags || []).join(", ");
  $("#kb-edit-raw").value = it.raw || "";
  $("#kb-edit-content").value = it.content || "";
}

function kbSetView(view) {
  kbState.view = view;
  $$("#kb-detail-view .seg").forEach((seg) => seg.classList.toggle("active", seg.dataset.view === view));
  $("#kb-view-content").hidden = view !== "content";
  $("#kb-view-raw").hidden = view !== "raw";
  $("#kb-view-edit").hidden = view !== "edit";
}

async function kbDelete(id) {
  if (!window.confirm(`删除词条「${id}」？原文与笔记一起去，不可恢复。`)) return;
  try {
    await api("/knowledge/" + encodeURIComponent(id), { method: "DELETE" });
  } catch (err) {
    setStatus($("#kb-edit-status"), `删除失败：${err.message}`, true);
    return;
  }
  if (kbState.current && kbState.current.id === id) {
    kbState.current = null;
    $("#kb-detail-card").hidden = true;
  }
  kbRefresh();
}

async function kbSubmit(digest) {
  const btn = digest ? $("#btn-kb-add-digest") : $("#btn-kb-add-raw");
  btn.disabled = true;
  const status = digest ? $("#kb-add-status") : $("#kb-add-status");
  setStatus(status, digest ? "存档并整理中（约十几秒）…" : "存档中…");
  try {
    const payload = {
      url: kbState.mode === "url" ? $("#kb-url").value.trim() : "",
      raw: kbState.mode === "raw" ? $("#kb-raw").value : "",
      title: $("#kb-title").value,
      tags: $("#kb-tags").value,
      digest,
    };
    const item = await api("/knowledge", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    setStatus(status, `已存档：${item.id}`);
    $("#kb-url").value = "";
    $("#kb-raw").value = "";
    $("#kb-title").value = "";
    kbRefresh();
    kbOpen(item.id);
  } catch (err) {
    setStatus(status, `失败：${err.message}`, true);
  } finally {
    btn.disabled = false;
  }
}

/* 存档来源切换：手动文本时原文 textarea 接管，链接输入框收起 */
function kbApplyModeUI() {
  $("#kb-url-block").hidden = kbState.mode !== "url";
  $("#kb-raw-block").hidden = kbState.mode !== "raw";
  $$("#kb-source-mode .seg").forEach((seg) => seg.classList.toggle("active", seg.dataset.mode === kbState.mode));
}

async function kbSaveEdit() {
  const it = kbState.current;
  if (!it) return;
  $("#btn-kb-save").disabled = true;
  try {
    kbState.current = await api("/knowledge/" + encodeURIComponent(it.id), {
      method: "PUT",
      body: JSON.stringify({
        title: $("#kb-edit-title").value,
        tags: $("#kb-edit-tags").value,
        raw: $("#kb-edit-raw").value,
        content: $("#kb-edit-content").value,
        content_source: "manual",
      }),
    });
    setStatus($("#kb-edit-status"), "已保存");
    kbFill(kbState.current);
    kbRefresh();
  } catch (err) {
    setStatus($("#kb-edit-status"), `保存失败：${err.message}`, true);
  } finally {
    $("#btn-kb-save").disabled = false;
  }
}

async function kbDigest(id) {
  const btn = $("#btn-kb-digest");
  btn.disabled = true;
  btn.textContent = "整理中…";
  try {
    kbOpen(id);
    const item = await api("/knowledge/" + encodeURIComponent(id) + "/digest", {
      method: "POST",
      body: JSON.stringify({}),
    });
    kbState.current = item;
    kbFill(item);
    kbSetView("content");
    setStatus($("#kb-edit-status"), "已整理");
    kbRefresh();
  } catch (err) {
    setStatus($("#kb-edit-status"), `整理失败：${err.message}`, true);
  } finally {
    btn.disabled = false;
    btn.textContent = "AI 整理";
  }
}

(function initKnowledge() {
  if (!$("#page-knowledge")) return;
  $("#kb-source-mode").addEventListener("click", (event) => {
    const seg = event.target.closest(".seg");
    if (!seg) return;
    kbState.mode = seg.dataset.mode;
    kbApplyModeUI();
  });
  $("#kb-detail-view").addEventListener("click", (event) => {
    const seg = event.target.closest(".seg");
    if (!seg) return;
    kbSetView(seg.dataset.view);
  });
  $("#btn-kb-add-digest").addEventListener("click", () => kbSubmit(true));
  $("#btn-kb-add-raw").addEventListener("click", () => kbSubmit(false));
  $("#btn-kb-refresh").addEventListener("click", kbRefresh);
  $("#kb-search").addEventListener("keydown", (event) => {
    if (event.key === "Enter") kbLoadList();
  });
  $("#btn-kb-save").addEventListener("click", kbSaveEdit);
  $("#btn-kb-digest").addEventListener("click", () => {
    if (kbState.current) kbDigest(kbState.current.id);
  });
  $("#btn-kb-delete").addEventListener("click", () => {
    if (kbState.current) kbDelete(kbState.current.id);
  });
  kbApplyModeUI();
  kbRefresh();
})();
