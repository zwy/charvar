"""知识库词条：外部内容（X / GitHub / 网页）或手动笔记的存档 + 整理。

- raw = 来源原文逐字（存档层）；content = 整理后笔记（LLM 起草或手写，可随时编辑）。
- 抓取只做 X（fxtwitter API，免登录）与 GitHub（REST API）两种；其他网站手动贴文本。
- 出口代理显式 > env ``KNOWLEDGE_PROXY`` > 系统代理 > 直连（fxtwitter/github 属外部
  域，同音乐通路走系统代理哲学，不写死 QuickQ 端口）。
- 检索 = SQLite LIKE + tag 过滤，无向量化。
"""
from __future__ import annotations

import base64
import os
import re
import urllib.request
from typing import Any

import httpx

from charvar import llm
from charvar.storage import utcnow

_TIMEOUT = 30.0
_TEXT_MAX = 200_000  # 单词条原文/笔记的硬上限（防粘贴爆库）

_SOURCE_TYPES = ("x", "github", "web", "manual")


class KnowledgeError(ValueError):
    pass


def resolve_proxy(proxy: str | None = None) -> str | None:
    """抓取的出口代理：显式 > env ``KNOWLEDGE_PROXY`` > 系统代理 > 直连。"""
    for candidate in (proxy, os.environ.get("KNOWLEDGE_PROXY")):
        candidate = str(candidate or "").strip()
        if candidate:
            return candidate
    try:
        proxies = urllib.request.getproxies()
    except Exception:  # noqa: BLE001 - 读系统代理失败按直连走
        return None
    return str(proxies.get("https") or proxies.get("http") or "").strip() or None


def _http_client(proxy: str | None = None) -> httpx.Client:
    # trust_env=False：忽略 shell 的 ALL_PROXY 等环境代理，走显式 proxy 参数
    return httpx.Client(trust_env=False, timeout=httpx.Timeout(_TIMEOUT, write=30.0), proxy=proxy)


_FAKE_UA = "curl/8.8"  # fxtwitter 的 Cloudflare 对默认 python-httpx UA 下 403 悬念页

def _get(url: str, headers: dict[str, str] | None = None) -> httpx.Response:
    """GET：系统代理优先，直连兜底（被 403/429/5xx 或网络错误拦才换路）。

    实测（2026-12）：fxtwitter 挂 Cloudflare，默认 python-httpx UA 过不去（403
    悬念页、直连 httpx 读超时），curl UA 走 proxy 即通 —— 所以带 UA 并代理优先。
    """
    merged = {"User-Agent": _FAKE_UA, **(headers or {})}
    last: httpx.Response | None = None
    errors: list[Exception] = []
    for proxy in dict.fromkeys([resolve_proxy(), None]):
        try:
            with _http_client(proxy) as client:
                resp = client.get(url, headers=merged)
            if resp.status_code not in (403, 429) and resp.status_code < 500:
                return resp
            last = resp
        except httpx.HTTPError as exc:
            errors.append(exc)
    if last is not None:
        return last
    raise errors[-1]


# ---------- ID ----------

def _slugify(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text or "").strip()).strip("-.")
    return slug[:64] or "note"


def _unique_id(conn, base: str) -> str:
    base = _slugify(base)
    if not conn.execute("SELECT 1 FROM knowledge_items WHERE id = ?", (base,)).fetchone():
        return base
    for n in range(2, 1000):
        candidate = f"{base}-{n}"
        if not conn.execute("SELECT 1 FROM knowledge_items WHERE id = ?", (candidate,)).fetchone():
            return candidate
    raise KnowledgeError(f"词条 id 撞满：{base}")


def _clean_text(value: Any, *, field: str) -> str:
    text = str(value or "")
    if len(text) > _TEXT_MAX:
        raise KnowledgeError(f"{field}超长（> {_TEXT_MAX} 字符）")
    return text


def normalize_tags(tags: list[str] | str) -> list[str]:
    if isinstance(tags, str):
        raw_list = [t for t in tags.split(",")]
    else:
        raw_list = [str(t) for t in (tags or [])]
    out: list[str] = []
    for t in raw_list:
        t = t.strip().lstrip("#")
        if t and t not in out:
            out.append(t)
    return out


# ---------- 抓取 ----------

_X_STATUS_RE = re.compile(r"(?:x\.com|twitter\.com)/\w+/status(?:es)?/(\d+)", re.IGNORECASE)
_GH_REPO_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/?$", re.IGNORECASE)
_GH_BLOB_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/(?:blob|raw)/([^?]+)", re.IGNORECASE)
_GH_ISSUE_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/(issues|pull)/(\d+)", re.IGNORECASE)


def fetch_x(source_url: str) -> dict[str, Any]:
    m = _X_STATUS_RE.search(source_url)
    if not m:
        raise KnowledgeError("不是 X/Twitter 帖子链接")
    url = f"https://api.fxtwitter.com/status/{m.group(1)}"
    try:
        resp = _get(url)
        resp.raise_for_status()
        tweet = resp.json().get("tweet")
    except httpx.HTTPError as exc:
        raise KnowledgeError(f"X 帖子抓取失败：{exc}") from exc
    if not tweet:
        raise KnowledgeError("X 帖子不存在或已删除")
    author = tweet.get("author") or {}
    media = (tweet.get("media") or {}).get("all") or []
    return {
        "title": f"X · {author.get('screen_name') or ''} 帖子 {tweet.get('id')}".strip(),
        "author": author.get("screen_name") or "",
        "source_type": "x",
        "source_url": tweet.get("url") or source_url,
        "raw": (tweet.get("text") or "").strip(),
        "captured_at": tweet.get("created_at") or "",
        "media_count": len(media),
    }


def _gh_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "charvar-knowledge"}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _gh_get(path: str) -> httpx.Response:
    try:
        return _get("https://api.github.com" + path, headers=_gh_headers())
    except httpx.HTTPError as exc:
        raise KnowledgeError(f"GitHub 抓取失败：{exc}") from exc


def fetch_github(source_url: str) -> dict[str, Any]:
    m = _GH_BLOB_RE.search(source_url)
    if m:
        repo, path = m.group(1), m.group(2)
        resp = _gh_get(f"/repos/{repo}/contents/{path}")
        if resp.status_code == 200:
            data = resp.json()
            if data.get("encoding") != "base64":
                raise KnowledgeError("该 GitHub 文件格式暂不支持")
            text = base64.b64decode(data["content"]).decode("utf-8", "replace")
            return {
                "title": f"GitHub · {repo} · {data.get('name') or path.rsplit('/', 1)[-1]}",
                "author": repo.split("/")[0],
                "source_type": "github",
                "source_url": source_url,
                "raw": text,
            }
        if resp.status_code == 404:
            raise KnowledgeError("GitHub 文件不存在（404）")
        raise KnowledgeError(f"GitHub 文件抓取失败：HTTP {resp.status_code}")
    m = _GH_ISSUE_RE.search(source_url)
    if m:
        repo, kind, num = m.group(1), m.group(2), m.group(3)
        resp = _gh_get(f"/repos/{repo}/{kind}/{num}")
        if resp.status_code == 200:
            data = resp.json()
            text = f"{data.get('title') or ''}\n\n{data.get('body') or ''}".strip()
            return {
                "title": f"GitHub · {repo} · {'PR' if kind == 'pull' else 'issue'} #{num} {data.get('title') or ''}".strip(),
                "author": (data.get("user") or {}).get("login") or "",
                "source_type": "github",
                "source_url": source_url,
                "raw": text,
            }
        if resp.status_code == 404:
            raise KnowledgeError("GitHub issue/PR 不存在（404）")
        raise KnowledgeError(f"GitHub issue/PR 抓取失败：HTTP {resp.status_code}")
    m = _GH_REPO_RE.search(source_url)
    if m:
        repo = m.group(1)
        # Accept: application/vnd.github.raw 才返回 markdown 原文
        try:
            resp = _get(
                f"https://api.github.com/repos/{repo}/readme",
                headers={**_gh_headers(), "Accept": "application/vnd.github.raw"},
            )
        except httpx.HTTPError as exc:
            raise KnowledgeError(f"GitHub 仓库抓取失败：{exc}") from exc
        if resp.status_code == 404:
            raise KnowledgeError("该仓库没有 README")
        if resp.status_code != 200:
            raise KnowledgeError(f"GitHub 仓库抓取失败：HTTP {resp.status_code}")
        return {
            "title": f"GitHub · {repo} · README",
            "author": repo.split("/")[0],
            "source_type": "github",
            "source_url": f"https://github.com/{repo}",
            "raw": resp.text,
        }
    raise KnowledgeError("不是可识别的 GitHub 链接（支持仓库 README / 文件 / issue / PR）")


def fetch_source(source_url: str) -> dict[str, Any]:
    """按 URL 分派抓取（x / github）；其他网站手动贴文本。"""
    url = str(source_url or "").strip()
    if not url:
        raise KnowledgeError("链接为空")
    lower = url.lower()
    if "x.com/" in lower or "twitter.com/" in lower:
        return fetch_x(url)
    if "github.com/" in lower:
        return fetch_github(url)
    raise KnowledgeError("不认识的链接站点：X 与 GitHub 自动抓取，其他网站请贴文本保存（manual）")


# ---------- LLM 整理 ----------

_DIGEST_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "content": {"type": "string"},
    },
    "required": ["title", "tags", "content"],
    "additionalProperties": False,
}


def _digest_brief(title: str, raw: str) -> str:
    return (
        "你是知识库整理员。下面是一条从网上存档的原始内容，请把它整理成结构化的中文笔记"
        "（Markdown），供以后写提示词/做美术资产/做视频时参考。\n"
        "输出 JSON：{\"title\": \"…\", \"tags\": [\"…\", …], \"content\": \"…（Markdown）…\"}\n"
        "要求：\n"
        "1. content 用中文写，结构固定三节：`## 要点`（核心结论 1–5 条）、"
        "`## 可直接复用`（原文里可复制的关键内容，如词表/清单/提示词模板，保留英文原文，"
        "必要时加中文注释；原文里没有就不写这节）、`## 备注`（适用场景/局限/与本项目的关系）；\n"
        "2. content 只整合、不编造——原文没有的信息不许出现；\n"
        "3. tags 2–8 个，裸词不带 #，覆盖主题域（如：构图、提示词技巧、姿势）；\n"
        "4. title 全部中文、不超过 40 字；专有名词可保留原文；只输出 JSON。\n"
        f"【标题草稿】{title or '（无）'}\n"
        f"【原文】\n{raw}"
    )


def validate_digest(data: dict) -> dict:
    data = data or {}
    title = str(data.get("title") or "").strip().strip("“”\"'「」《》") or "未命名词条"
    content = str(data.get("content") or "").strip()
    if not content:
        raise ValueError("整理内容为空")
    return {
        "title": title[:60],
        "tags": normalize_tags(data.get("tags") or [])[:8],
        "content": content[:_TEXT_MAX],
    }


def generate_digest(*, title: str, raw: str, config: dict | None = None) -> dict:
    brief = _digest_brief(str(title or "").strip(), str(raw or "").strip())
    messages = [{"role": "user", "content": brief}]
    data = llm.chat_json(messages, config=config, schema=_DIGEST_SCHEMA, schema_name="knowledge_digest")
    return validate_digest(data)


# ---------- 存取 ----------

_RAW_COLS = (
    "id, title, tags, source_type, source_url, author, raw, content, content_source, "
    "captured_at, created_at, updated_at"
)


def _row_to_item(row) -> dict[str, Any]:
    item = dict(row)
    item["tags"] = [t for t in item["tags"].split(",") if t]
    return item


def get_item(conn, item_id: str) -> dict[str, Any] | None:
    item_id = _slugify(item_id)
    row = conn.execute(
        f"SELECT {_RAW_COLS} FROM knowledge_items WHERE id = ?", (item_id,)
    ).fetchone()
    return _row_to_item(row) if row else None


def list_items(
    conn,
    *,
    q: str = "",
    tag: str = "",
    source_type: str = "",
    limit: int = 200,
) -> list[dict[str, Any]]:
    sql = (
        f"SELECT {_RAW_COLS} FROM knowledge_items WHERE 1=1"
    )
    params: list[Any] = []
    if q.strip():
        needle = f"%{q.strip()}%"
        sql += " AND (id LIKE ? OR title LIKE ? OR tags LIKE ? OR raw LIKE ? OR content LIKE ?)"
        params += [needle] * 5
    for t in normalize_tags(tag):
        sql += " AND tags LIKE ?"
        params.append(f"%{t}%")
    if source_type:
        sql += " AND source_type = ?"
        params.append(source_type)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(int(limit), 1000)))
    return [_row_to_item(row) for row in conn.execute(sql, params).fetchall()]


def delete_item(conn, item_id: str) -> bool:
    cur = conn.execute("DELETE FROM knowledge_items WHERE id = ?", (_slugify(item_id),))
    conn.commit()
    return cur.rowcount > 0


def add_item(
    conn,
    *,
    title: str,
    raw: str,
    source_type: str = "manual",
    source_url: str = "",
    author: str = "",
    tags: list[str] | str = "",
    content: str = "",
    content_source: str = "",
    captured_at: str = "",
    item_id: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    if source_type not in _SOURCE_TYPES:
        raise KnowledgeError(f"source_type 只支持 {'/'.join(_SOURCE_TYPES)}（实收 {source_type}）")
    if not raw and not content:
        raise KnowledgeError("raw（原文）与 content（整理）至少要有一份内容")
    item_id = _slugify(item_id or title or source_url.rstrip("/") or "note")
    exists = get_item(conn, item_id)
    if exists and not overwrite:
        raise KnowledgeError(f"词条已存在：{item_id}（--overwrite 覆盖）")
    now = utcnow()
    conn.execute(
        """INSERT INTO knowledge_items
           (id, title, tags, source_type, source_url, author, raw, content, content_source,
            captured_at, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET
             title=excluded.title, tags=excluded.tags, source_type=excluded.source_type,
             source_url=excluded.source_url, author=excluded.author, raw=excluded.raw,
             content=excluded.content, content_source=excluded.content_source,
             captured_at=excluded.captured_at, updated_at=excluded.updated_at""",
        (
            item_id,
            _clean_text(title, field="title"),
            ",".join(normalize_tags(tags)),
            source_type,
            _clean_text(source_url, field="source_url"),
            _clean_text(author, field="author"),
            _clean_text(raw, field="raw"),
            _clean_text(content, field="content"),
            content_source if content_source in ("ai", "manual") else "",
            captured_at,
            (exists or {}).get("created_at") or now,
            now,
        ),
    )
    conn.commit()
    return get_item(conn, item_id)  # type: ignore[return-value]


def update_item(
    conn,
    item_id: str,
    *,
    title: str | None = None,
    tags: list[str] | str | None = None,
    raw: str | None = None,
    content: str | None = None,
    content_source: str = "manual",
) -> dict[str, Any] | None:
    """None = 不改该字段（raw/content 用空串清掉是合法操作，显式传 ''）。"""
    item_id = _slugify(item_id)
    item = get_item(conn, item_id)
    if item is None:
        return None
    updates: dict[str, Any] = {}
    if title is not None:
        updates["title"] = _clean_text(title, field="title")
    if tags is not None:
        updates["tags"] = ",".join(normalize_tags(tags))
    if raw is not None:
        updates["raw"] = _clean_text(raw, field="raw")
    if content is not None:
        updates["content"] = _clean_text(content, field="content")
        updates["content_source"] = content_source if content_source in ("ai", "manual") else "manual"
    if not updates:
        return item
    set_clause = ", ".join(f"{k}=?" for k in updates)
    conn.execute(
        f"UPDATE knowledge_items SET {set_clause}, updated_at=? WHERE id=?",
        [*updates.values(), utcnow(), item_id],
    )
    conn.commit()
    return get_item(conn, item_id)


def tags_summary(conn) -> list[dict[str, Any]]:
    """标签计数（页面标签过滤条用；逗号分隔列拆开计数）。"""
    rows = conn.execute("SELECT tags FROM knowledge_items").fetchall()
    counts: dict[str, int] = {}
    for row in rows:
        for t in (row["tags"] or "").split(","):
            t = t.strip()
            if t:
                counts[t] = counts.get(t, 0) + 1
    return [{"tag": k, "count": v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


def load(conn, *, tag: str = "", q: str = "") -> list[dict[str, Any]]:
    """供系统内其他模块取词条用：text = content 优先，空则 raw。"""
    items = list_items(conn, q=q, tag=tag)
    for item in items:
        item["text"] = item["content"] or item["raw"]
    return items
