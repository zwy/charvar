/* 全站共享的骨架（真多页版）：
   $/$$/api/apiUpload/setStatus/escapeHtml/SLOT_* 是各页 js 共同依赖的全局，
   全部集中这里定义 —— 页面 js 文件不再各自定义（真多页后同页不重名、跨页不共享，
   唯一例外都是「多页共用的东西」→ 归 core.js）。
   本文件的脚本标签在每页 script 清单里恒为第一位。 */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const data = await resp.json();
      detail = data.detail || JSON.stringify(data);
    } catch {}
    throw new Error(`${resp.status}: ${detail}`);
  }
  return resp.json();
}

/* 「最近生成」分页用：列表端点返回裸数组（老调用方兼容），总数在 X-Total-Count 响应头。 */
async function apiPaged(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const data = await resp.json();
      detail = data.detail || JSON.stringify(data);
    } catch {}
    throw new Error(`${resp.status}: ${detail}`);
  }
  return { items: await resp.json(), total: Number(resp.headers.get("X-Total-Count") || 0) };
}

/* 「最近生成」分页条（图片 / 视频 / 语音三页共用）。page 从 0 起，goto(newPage) 翻页，
   返回值插到产物 grid 之后（.card > * + * 的间距规则自动生效）。 */
function buildRecentPager({ page, pageSize, total, goto }) {
  const row = document.createElement("div");
  row.className = "pager-row";
  const pages = Math.ceil(total / pageSize) || 1;
  const prev = document.createElement("button");
  prev.type = "button";
  prev.className = "btn-icon";
  prev.title = "上一页";
  prev.setAttribute("aria-label", "上一页");
  prev.innerHTML = icon("chevron-left");
  prev.disabled = page <= 0;
  const info = document.createElement("span");
  info.className = "pager-info";
  info.textContent = `第 ${page + 1} / ${pages} 页 · 共 ${total} 条`;
  const next = document.createElement("button");
  next.type = "button";
  next.className = "btn-icon";
  next.title = "下一页";
  next.setAttribute("aria-label", "下一页");
  next.innerHTML = icon("chevron-right");
  next.disabled = page + 1 >= pages;
  prev.addEventListener("click", () => goto(page - 1));
  next.addEventListener("click", () => goto(page + 1));
  row.append(prev, info, next);
  return row;
}

/* 分页条替换式刷新：老条不在就插到 grid 之后（保持它在 card 里的最后一位）。 */
function refreshPager(grid, pagerId, payload) {
  const pager = buildRecentPager(payload);
  pager.id = pagerId;
  const old = document.getElementById(pagerId);
  if (old) old.replaceWith(pager);
  else grid.after(pager);
}

async function apiUpload(path, file) {
  const form = new FormData();
  form.append("file", file);
  const resp = await fetch(path, { method: "POST", body: form });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const data = await resp.json();
      detail = data.detail || JSON.stringify(data);
    } catch {}
    throw new Error(`${resp.status}: ${detail}`);
  }
  return resp.json();
}

function setStatus(el, text, isError = false) {
  el.textContent = text;
  el.classList.toggle("error", isError);
}

function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

/* 失败记录的错误摘要（图片/视频/放大最近生成共用）：剥掉 Adhoc*Error /
   「xx 失败」「API 返回 HTTP xxx」这类重复包装，留真正原因；完整原文由调用方挂 title。 */
function errorReason(raw) {
  let s = String(raw || "").trim();
  if (!s) return "未记录错误信息";
  s = s.replace(/^\w*Error:\s*/, "");
  s = s.replace(/^(?:OpenRouter|ComfyUI|即梦)?[^：:]{0,12}失败[：:]\s*/, "");
  s = s.replace(/^[^：:]{0,48}?返回\s*HTTP\s*\d{3}[：:]\s*/i, "");
  s = s.replace(/^(?:OpenRouter|ComfyUI|即梦)\s*(?:鉴权\/余额|限流|视频提交)?(?:失败)?（HTTP\s*\d{3}）[：:]\s*/i, "");
  return s.trim() || String(raw).trim();
}

/* 图片页「最近生成」收藏徽章（图片页卡片 + 从最近生成选图弹层共用；三库收藏徽章同款）：
   卡片右上角小徽章，点击只切换收藏、不触发卡片本身的选图/预览；乐观更新、失败回滚。
   onChange(val) = 每次界面状态变化立即回调；onSettled(val) = 服务端确认后的终态回调
   （收藏筛选开着时要等确认再重载列表，避免乐观状态与服务端竞态）。 */
function adhocFavoriteBadge(rec, { onChange = null, onSettled = null } = {}) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "image-fav" + (rec.favorited ? " on" : "");
  btn.title = "收藏";
  btn.setAttribute("aria-label", "收藏");
  btn.textContent = rec.favorited ? "已收藏" : "收藏";
  const settle = (val) => {
    rec.favorited = val;
    btn.classList.toggle("on", val);
    btn.textContent = val ? "已收藏" : "收藏";
    if (onChange) onChange(val);
  };
  btn.addEventListener("click", async (event) => {
    event.stopPropagation();
    event.preventDefault();
    const want = !rec.favorited;
    settle(want);
    btn.disabled = true;
    let final = want;
    try {
      const res = await api(`/adhoc/${encodeURIComponent(rec.run_id)}/favorite`, { method: "POST" });
      final = !!res.favorited;
      settle(final);
    } catch {
      final = !want;
      settle(final);
    } finally {
      btn.disabled = false;
    }
    if (onSettled) onSettled(final);
  });
  return btn;
}

/* 模型下拉条目文案：id 优先（排序与选型都按 id），name 只在跟 id 不同时附带展示
   （gen.js/video.js/tts.js/recipes_genparams.js 共用）。调用方负责对返回值 escapeHtml。 */
function modelLabel(id, name) {
  const sid = String(id ?? "").trim();
  const sname = String(name ?? "").trim();
  return !sid || sname === sid ? (sid || sname || "") : `${sid} · ${sname}`;
}

/* 库浏览页共享的搜索命中（posegallery/costumegallery/facegallery 三处同一语义）：
   q 按空白切 token、全部 AND 子串命中 hay（大小写不敏感）。glossary 可选
   （日文词 → 英文关键词的映射，costume 库用）：token 未能直中时按词表扩写再试
   —— 词表键是词/短语都能对上，「黒」对上「黒ドレス」这种连写也走包含判断。 */
function matchesQuery(hay, q, glossary) {
  const hayLc = String(hay ?? "").toLowerCase();
  const toks = String(q ?? "").toLowerCase().split(/\s+/).filter(Boolean);
  for (const t of toks) {
    let ok = hayLc.indexOf(t) !== -1;
    if (!ok && glossary) {
      for (const ja in glossary) {
        if (t.indexOf(ja) !== -1 && hayLc.indexOf(glossary[ja].toLowerCase()) !== -1) {
          ok = true;
          break;
        }
      }
    }
    if (!ok) return false;
  }
  return true;
}

/* 卡片/行内小动作按钮的线性 SVG 图标（14px，stroke: currentColor；全站唯一图标来源，
   design-system.md 的图标按钮规范）。icon(name) 返回可直接 innerHTML 的 svg 字符串。
   图标只给「跨语言无歧义动词」：play/download/eye(查看)/refresh(刷新/重生成)/copy(复制)/
   edit(编辑)/trash(删除)/save(保存)/x(关闭/取消)/chevron-left/right(翻页)。
   语义含糊或带定语的动词（AI 起草、同步、加入参考图、重新生成参考图）保持文字。 */
const ICON_PATHS = {
  play: '<path d="M3 2.5l12 7.5-12 7.5z" fill="currentColor" stroke="none"/>',
  download: '<path d="M10 2v11m0 0l-4.5-4.5M10 13l4.5-4.5M3.5 18h13" fill="none"/>',
  eye: '<path d="M1.8 10s3.2-5.4 8.2-5.4S18.2 10 18.2 10 15 15.4 10 15.4 1.8 10 1.8 10z" fill="none"/><circle cx="10" cy="10" r="2.6" fill="none"/>',
  /* refresh（rotate-cw，feather 24 棒图按 10/12 缩放） */
  refresh: '<path d="M19.2 3.3v5h-5" fill="none"/><path d="M17.1 12.5a7.5 7.5 0 1 1-1.77-7.8L19.2 8.3" fill="none"/>',
  /* copy（feather copy，同比例缩放） */
  copy: '<rect x="7.5" y="7.5" width="10.8" height="10.8" rx="1.6" fill="none"/><path d="M4.2 12.5H3.3a1.6 1.6 0 0 1-1.6-1.6V3.3a1.6 1.6 0 0 1 1.6-1.6h7.6a1.6 1.6 0 0 1 1.6 1.6v.9" fill="none"/>',
  /* edit（feather edit-2 铅笔） */
  edit: '<path d="M14.17 2.5a2.36 2.36 0 1 1 3.33 3.33L6.25 17.08l-4.58 1.25 1.25-4.58L14.17 2.5z" fill="none"/>',
  /* trash（feather trash-2） */
  trash: '<path d="M2.5 5H17.5" fill="none"/><path d="M15.83 5v11.67a1.67 1.67 0 0 1-1.66 1.66H5.83a1.67 1.67 0 0 1-1.66-1.66V5m2.5 0V3.33a1.67 1.67 0 0 1 1.66-1.66h3.34a1.67 1.67 0 0 1 1.66 1.66V5" fill="none"/><path d="M8.33 9.17v5M11.67 9.17v5" fill="none"/>',
  /* save（feather save 软盘） */
  save: '<path d="M15.83 17.5H4.17a1.67 1.67 0 0 1-1.67-1.67V4.17a1.67 1.67 0 0 1 1.67-1.67h9.17l4.16 4.17v11.16a1.67 1.67 0 0 1-1.67 1.67z" fill="none"/><path d="M14.17 17.5v-6.67H5.83v6.67M5.83 2.5v4.17H12.5V2.5" fill="none"/>',
  /* x（feather x：关闭/取消/移除一行选中项） */
  x: '<path d="M15 5L5 15M5 5l10 10" fill="none"/>',
  /* chevron-left / right（分页条上一页/下一页） */
  "chevron-left": '<path d="M12.5 15l-5-5 5-5" fill="none"/>',
  "chevron-right": '<path d="M7.5 15l5-5-5-5" fill="none"/>',
  /* check（点击反馈：已复制/保存成功，替代文字反馈） */
  check: '<path d="M3.5 10.5l4.5 4.5L16.5 5.5" fill="none"/>',
};
const ICON_NAMES = Object.keys(ICON_PATHS);
function icon(name) {
  const body = ICON_PATHS[name];
  if (!body) return "";
  return `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;
}

/* 静态页里的图标按钮（如各卡「刷新」）：html 只写 `data-icon` 名，页面加载时
   由这里统一注入 icon() 的 svg —— 图标仍只有 core.js 这一份来源，设计系统
   「无第三方图标集」红线不变；图标名未知时保留原 innerHTML 兜底。 */
document.addEventListener("DOMContentLoaded", () => {
  for (const el of document.querySelectorAll("[data-icon]")) {
    const svg = icon(el.dataset.icon);
    if (svg) el.innerHTML = svg;
  }
});

/* 按 / 聚焦当前页可见的搜索框（输入框内不拦截；有弹层开着时不抢焦点）。 */
document.addEventListener("keydown", (event) => {
  if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
  const active = document.activeElement;
  if (active && (/^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName) || active.isContentEditable)) return;
  if (document.body.classList.contains("modal-open") || document.querySelector(".image-overlay")) return;
  const inputs = Array.from(document.querySelectorAll('input[type="search"], [data-search-hotkey]'));
  const target = inputs.find((el) => el.offsetParent !== null && !el.disabled);
  if (!target) return;
  event.preventDefault();
  target.focus();
  target.select();
});

/* 主体档案 6 种槽位的文案（gen 页 sticker 提示与主体页槽位共用） */
const SLOT_LABELS = {
  character_sheet: "人物半身像＋三视图",
  headshot: "人物半身像",
  portrait: "人脸头像",
  front: "全身正面",
  side: "全身侧面",
  behind: "全身背面",
};
const SLOT_HINTS = {
  character_sheet: "文生图，第一步",
  headshot: "基于三视图编辑",
  portrait: "基于三视图编辑",
  front: "基于三视图编辑",
  side: "基于三视图编辑",
  behind: "基于三视图编辑",
};