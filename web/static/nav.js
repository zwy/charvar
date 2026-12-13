/* 全站顶栏（真多页版单一来源）：所有页面的 topbar 都由这里渲染，
   链接是普通 <a>（默认同窗口切换；cmd-click / 右键 / 拖拽即可在新窗口打开另一页）。
   页面统一挂 /ui/ 前缀（根路径的 /subjects /runs 等已是数据 API,见 charvar/api.py _PAGE_ROUTES）。
   加新页面 = NAV_PAGES 加一项 + charvar/api.py _PAGE_ROUTES + web/static/<name>.html —— 三处同步。 */

const NAV_PAGES = [
  ["gen", "预设"], ["adhoc", "图片"], ["video", "视频"], ["upscale", "放大"],
  ["tts", "语音"], ["music", "音乐"], ["gif", "GIF"], ["recipes", "配方"], ["subjects", "主体"], ["faces", "人脸"],
  ["poses", "动作"], ["costumes", "服饰"], ["runs", "历史"], ["knowledge", "知识"], ["settings", "设置"],
];

(function initNav() {
  const header = $("header.topbar");
  if (!header) return;
  const m = location.pathname.match(/^\/ui\/([a-z]+)$/);
  const current = m ? m[1] : (location.pathname === "/" ? "gen" : "");
  header.innerHTML = `
    <div class="brand"><img class="brand-logo" src="/static/favicon.svg" alt="charvar logo" width="22" height="22">charvar</div>
    <nav>${NAV_PAGES.map(([page, label]) =>
      `<a class="tab${page === current ? " active" : ""}" href="/ui/${page}">${label}</a>`
    ).join("")}</nav>`;
})();